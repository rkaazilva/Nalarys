"""
Tests for Milestone 4:
- SQLite WAL & DB_BACKEND=sqlite + Additive Schema Migrations
- SessionProxyPool rotation, cooldown, zero-config fallback & cookie domain mapping
- FastAPI server.py concurrent queue (80 parallel requests), single-flight coalescing,
  cache-first bypass of rate limit, 503 saturation, 504 timeout, /api/scan/async & /api/queue/stats
- WorkspaceSchedule + tick_due_schedules + run_workspace_ingestion_job (snapshots & Reply SLA)
"""

import os
import sys
import json
import time
import shutil
import datetime
import tempfile
import threading
import concurrent.futures
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.database.models import (
    Base,
    Workspace,
    MonitoredObject,
    ProfileSnapshot,
    Post,
    Comment,
    CommentAnalysis,
    PublicAuditCache,
    WorkspaceSchedule,
    SchedulerRunLog,
)
from src.database.connection import _ensure_schema_columns, create_configured_engine
from src.ingestion.session_pool import (
    SessionProxyPool,
    playwright_proxy_dict,
    reset_default_session_pool,
)
from src.ingestion.playwright_utils import load_cookies_for_platform
from src.engine.public_persona import build_public_audit_payload, run_public_light_scan
from src.engine.scheduler_service import (
    get_or_create_schedule,
    update_schedule_config,
    list_run_logs,
    run_workspace_ingestion_job,
    tick_due_schedules,
    ensure_background_scheduler_started,
    stop_background_scheduler,
)
import src.public_web.server as pub_server


def _make_memory_session_factory():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionMem = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def _get_mem_db():
        s = SessionMem()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    return engine, SessionMem, _get_mem_db


class TestDatabaseMigrationsAndSQLiteWAL(unittest.TestCase):
    def test_ensure_schema_columns_additive_migration(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "legacy.db"
            eng = create_engine(f"sqlite:///{db_path}")
            with eng.begin() as conn:
                conn.execute(text(
                    "CREATE TABLE posts (id INTEGER PRIMARY KEY, workspace_id INTEGER, post_id VARCHAR(100), "
                    "platform VARCHAR(50), brand_name VARCHAR(150), brand_type VARCHAR(20), content_text TEXT)"
                ))
                conn.execute(text(
                    "CREATE TABLE comment_analyses (id INTEGER PRIMARY KEY, workspace_id INTEGER, "
                    "comment_id INTEGER, sentiment VARCHAR(20))"
                ))
                conn.execute(text(
                    "INSERT INTO posts (id, workspace_id, post_id, platform, brand_name, brand_type, content_text) "
                    "VALUES (1, 1, 'IG_1', 'instagram', 'kopitest', 'own', 'hello')"
                ))

            _ensure_schema_columns(eng)
            Base.metadata.create_all(eng)
            _ensure_schema_columns(eng)

            insp = inspect(eng)
            post_cols = {c["name"] for c in insp.get_columns("posts")}
            ca_cols = {c["name"] for c in insp.get_columns("comment_analyses")}
            tables = set(insp.get_table_names())

            self.assertIn("sold_count", post_cols)
            self.assertIn("rating_score", post_cols)
            self.assertIn("predicted_sentiment", ca_cols)
            self.assertIn("workspace_schedules", tables)
            self.assertIn("scheduler_run_logs", tables)

            with eng.connect() as conn:
                cnt = conn.execute(text("SELECT COUNT(*) FROM posts")).scalar()
                self.assertEqual(cnt, 1)
            eng.dispose()

    def test_db_backend_sqlite_wal_pragmas(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "wal_test.db"
            with patch.dict(os.environ, {"DB_BACKEND": "sqlite"}):
                eng = create_configured_engine(f"sqlite:///{db_path}")
                with eng.connect() as conn:
                    jm = conn.execute(text("PRAGMA journal_mode;")).scalar()
                    bt = conn.execute(text("PRAGMA busy_timeout;")).scalar()
                    self.assertEqual(str(jm).lower(), "wal")
                    self.assertEqual(int(bt), 30000)
                eng.dispose()


class TestSessionProxyPoolAndPlaywrightUtils(unittest.TestCase):
    def test_playwright_proxy_dict_parsing(self):
        self.assertIsNone(playwright_proxy_dict(None))
        self.assertIsNone(playwright_proxy_dict("   "))
        d1 = playwright_proxy_dict("http://alice:s3cr3t@10.0.0.1:8080")
        self.assertEqual(d1, {"server": "http://10.0.0.1:8080", "username": "alice", "password": "s3cr3t"})
        d2 = playwright_proxy_dict("socks5://127.0.0.1:9050")
        self.assertEqual(d2, {"server": "socks5://127.0.0.1:9050"})

    def test_zero_config_fallback_slot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pool = SessionProxyPool(
                proxy_urls=[],
                cookies_dir=Path(tmpdir) / "cookies",
                pool_dir=Path(tmpdir) / "pool",
            )
            slot = pool.acquire_slot("instagram")
            self.assertIsNone(slot.proxy_url)
            self.assertIsNone(slot.cookies_path)
            self.assertIsNone(slot.state_path)
            summary = pool.get_pool_summary("instagram")
            self.assertEqual(summary["total_slots"], 1)
            self.assertEqual(summary["active_slots"], 1)

    def test_round_robin_cooldown_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cdir = Path(tmpdir) / "cookies"
            pdir = Path(tmpdir) / "pool" / "instagram"
            cdir.mkdir(parents=True, exist_ok=True)
            pdir.mkdir(parents=True, exist_ok=True)
            (cdir / "instagram_state.json").write_text(json.dumps({"cookies": []}), encoding="utf-8")
            (pdir / "acc2_cookies.json").write_text(json.dumps([{"name": "sessionid", "value": "x"}]), encoding="utf-8")

            pool = SessionProxyPool(
                proxy_urls=["http://p1:8000", "http://p2:8000"],
                cookies_dir=cdir,
                pool_dir=Path(tmpdir) / "pool",
                cooldown_base_sec=60.0,
            )

            s1 = pool.acquire_slot("instagram")
            s2 = pool.acquire_slot("instagram")
            self.assertNotEqual(s1.slot_id, s2.slot_id)
            self.assertNotEqual(s1.proxy_url, s2.proxy_url)

            # Put s1 into cooldown
            pool.report_slot_result(s1, "rate_limited")
            summary = pool.get_pool_summary("instagram")
            self.assertEqual(summary["cooled_down_slots"], 1)
            self.assertEqual(summary["active_slots"], 1)

            # Subsequent acquisitions must skip s1 and keep returning s2
            for _ in range(3):
                chosen = pool.acquire_slot("instagram")
                self.assertEqual(chosen.slot_id, s2.slot_id)

            # Recover s1
            pool.report_slot_result(s1, "ok")
            summary_ok = pool.get_pool_summary("instagram")
            self.assertEqual(summary_ok["cooled_down_slots"], 0)
            self.assertEqual(summary_ok["active_slots"], 2)

    def test_cookie_domain_defaults_for_new_channels(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            expected = {
                "shopee": ".shopee.co.id",
                "threads": ".threads.net",
                "x": ".x.com",
                "facebook": ".facebook.com",
                "linkedin": ".linkedin.com",
            }
            for plat, dom in expected.items():
                cf = Path(tmpdir) / f"{plat}_cookies.json"
                cf.write_text(json.dumps([{"name": "sid", "value": "abc"}]), encoding="utf-8")
                loaded = load_cookies_for_platform(plat, str(cf))
                self.assertEqual(len(loaded), 1)
                self.assertEqual(loaded[0]["domain"], dom)


class TestPublicServerConcurrency(unittest.TestCase):
    def setUp(self):
        reset_default_session_pool()
        with pub_server._RATE_LOCK:
            pub_server._IP_SCAN_TIMESTAMPS.clear()
        pub_server._QUEUE_MANAGER.reconfigure(
            max_workers=4,
            max_queue_size=120,
            job_timeout_sec=15.0,
        )

    def tearDown(self):
        pub_server._QUEUE_MANAGER.reconfigure(
            max_workers=4,
            max_queue_size=120,
            job_timeout_sec=60.0,
        )
        with pub_server._RATE_LOCK:
            pub_server._IP_SCAN_TIMESTAMPS.clear()
        reset_default_session_pool()

    def _sample_payload(self, username: str):
        return build_public_audit_payload(
            platform="instagram",
            username=username,
            profile_data={"username": username, "followers_count": 5000, "bio_text": "Kopi enak"},
            posts=[
                {
                    "post_id": f"IG_{username}_1",
                    "post_type": "reel",
                    "post_url": "https://www.instagram.com/reel/P1/",
                    "hashtags": ["#kopi"],
                    "content_text": "Menu kopi baru! Tanya di komentar ya",
                    "timestamp": "2026-12-08T08:00:00",
                    "metrics": {"likes": 120, "comments": 10, "views": 1200},
                }
            ],
            use_ai=False,
        )

    def test_80_parallel_requests_single_flight_and_cache_bypass_ratelimit(self):
        _, _, fake_get_db = _make_memory_session_factory()
        cached_payload = self._sample_payload("cached_brand")

        with fake_get_db() as db_seed:
            db_seed.add(PublicAuditCache(
                platform="instagram",
                username="cached_brand",
                payload_json=cached_payload,
                scanned_at=datetime.datetime.utcnow(),
                hit_count=1,
            ))

        call_lock = threading.Lock()
        live_calls = {"count": 0}

        def _fake_light_scan(db, platform, raw_username, force_refresh=False, use_ai=True, **kwargs):
            time.sleep(0.25)
            clean = raw_username.strip().lstrip("@").lower()
            with call_lock:
                live_calls["count"] += 1
            return {
                "ok": True,
                "cached": False,
                "scanned_at": datetime.datetime.utcnow().isoformat(),
                "data": self._sample_payload(clean),
            }

        with patch("src.public_web.server.init_db", lambda: None), \
             patch("src.public_web.server.get_db", fake_get_db), \
             patch("src.public_web.server.run_public_light_scan", _fake_light_scan):
            client = TestClient(pub_server.app)

            # 40 parallel hits on cached account (must bypass IP rate limit of 8!)
            # + 40 parallel hits on the SAME uncached account (must coalesce to 1 live scrape!)
            tasks = (
                [("cached_brand", i) for i in range(40)]
                + [("coalesce_target", i) for i in range(40)]
            )

            def _hit(target_user: str):
                r = client.post("/api/scan", json={"platform": "instagram", "username": target_user})
                return r.status_code, r.json()

            with concurrent.futures.ThreadPoolExecutor(max_workers=80) as pool:
                futs = [pool.submit(_hit, u) for u, _ in tasks]
                results = [f.result(timeout=15) for f in futs]

            self.assertEqual(len(results), 80)
            for status_code, body in results:
                self.assertEqual(status_code, 200, f"Unexpected status {status_code}: {body}")
                self.assertTrue(body["ok"])

            # Single-flight deduplication guarantee: 40 identical uncached requests -> 1 live scan!
            self.assertEqual(live_calls["count"], 1)
            self.assertEqual(len(pub_server._INFLIGHT_JOBS), 0)

    def test_queue_saturation_returns_503_and_timeout_returns_504(self):
        _, _, fake_get_db = _make_memory_session_factory()
        pub_server._QUEUE_MANAGER.reconfigure(
            max_workers=1,
            max_queue_size=2,
            job_timeout_sec=5.0,
        )

        gate = threading.Event()

        def _blocking_scan(db, platform, raw_username, force_refresh=False, use_ai=True, **kwargs):
            gate.wait(timeout=3.0)
            return {
                "ok": True,
                "cached": False,
                "scanned_at": datetime.datetime.utcnow().isoformat(),
                "data": self._sample_payload(raw_username),
            }

        with patch("src.public_web.server.init_db", lambda: None), \
             patch("src.public_web.server.get_db", fake_get_db), \
             patch("src.public_web.server.run_public_light_scan", _blocking_scan):
            client = TestClient(pub_server.app)

            r1 = client.post("/api/scan/async", json={"platform": "instagram", "username": "acct_1"})
            r2 = client.post("/api/scan/async", json={"platform": "instagram", "username": "acct_2"})
            r3 = client.post("/api/scan/async", json={"platform": "instagram", "username": "acct_3"})

            self.assertEqual(r1.status_code, 202)
            self.assertEqual(r2.status_code, 202)
            self.assertEqual(r3.status_code, 503)
            self.assertEqual(r3.json()["error_code"], "busy")

            gate.set()
            # Poll until acct_1 finishes
            jid = r1.json()["job_id"]
            for _ in range(30):
                st_r = client.get(f"/api/scan/status/{jid}")
                if st_r.json().get("status") == "completed":
                    break
                time.sleep(0.05)
            st_final = client.get(f"/api/scan/status/{jid}").json()
            self.assertEqual(st_final["status"], "completed")

            stats = client.get("/api/queue/stats").json()
            self.assertEqual(stats["max_queue"], 2)
            self.assertIn("pool_summary", stats)

        # Now test 504 timeout JSON
        pub_server._QUEUE_MANAGER.reconfigure(
            max_workers=2,
            max_queue_size=10,
            job_timeout_sec=0.12,
        )

        def _slow_scan(db, platform, raw_username, force_refresh=False, use_ai=True, **kwargs):
            time.sleep(0.45)
            return {"ok": True, "cached": False, "data": self._sample_payload(raw_username)}

        with patch("src.public_web.server.init_db", lambda: None), \
             patch("src.public_web.server.get_db", fake_get_db), \
             patch("src.public_web.server.run_public_light_scan", _slow_scan):
            client = TestClient(pub_server.app)
            r_to = client.post("/api/scan", json={"platform": "instagram", "username": "slow_acct"})
            self.assertEqual(r_to.status_code, 504)
            body_to = r_to.json()
            self.assertFalse(body_to["ok"])
            self.assertEqual(body_to["error_code"], "timeout")
            time.sleep(0.5)

    def test_rate_limit_applies_to_distinct_live_scans_not_cache(self):
        _, _, fake_get_db = _make_memory_session_factory()
        with fake_get_db() as db_seed:
            db_seed.add(PublicAuditCache(
                platform="instagram",
                username="always_cached",
                payload_json=self._sample_payload("always_cached"),
                scanned_at=datetime.datetime.utcnow(),
                hit_count=1,
            ))

        def _fast_live(db, platform, raw_username, force_refresh=False, use_ai=True, **kwargs):
            return {"ok": True, "cached": False, "data": self._sample_payload(raw_username)}

        with patch("src.public_web.server.init_db", lambda: None), \
             patch("src.public_web.server.get_db", fake_get_db), \
             patch("src.public_web.server._RATE_MAX_LIVE_SCANS", 2), \
             patch("src.public_web.server.run_public_light_scan", _fast_live):
            client = TestClient(pub_server.app)

            self.assertEqual(client.post("/api/scan", json={"platform": "instagram", "username": "live_1"}).status_code, 200)
            self.assertEqual(client.post("/api/scan", json={"platform": "instagram", "username": "live_2"}).status_code, 200)
            r3 = client.post("/api/scan", json={"platform": "instagram", "username": "live_3"})
            self.assertEqual(r3.status_code, 429)
            self.assertEqual(r3.json()["error_code"], "rate_limited")

            # Cached account still returns 200 even after IP live quota is exhausted!
            r_cache = client.post("/api/scan", json={"platform": "instagram", "username": "always_cached"})
            self.assertEqual(r_cache.status_code, 200)
            self.assertTrue(r_cache.json()["cached"])


class TestWorkspaceAutoScheduler(unittest.TestCase):
    def tearDown(self):
        stop_background_scheduler(timeout=1.5)

    def test_schedule_tick_saves_snapshots_sla_and_run_logs(self):
        _, SessionMem, fake_get_db = _make_memory_session_factory()

        with fake_get_db() as db:
            ws = Workspace(workspace_id="ws_sched_test", name="Kopi Otomatis", domain_type="fnb_retail")
            db.add(ws)
            db.flush()
            db.add(MonitoredObject(
                workspace_id=ws.id,
                platform="instagram",
                stream_type="account",
                username="kopiotomatis",
                brand_type="own",
                is_active=True,
            ))
            db.commit()
            ws_db_id = ws.id

            sched = get_or_create_schedule(db, ws_db_id)
            self.assertFalse(sched.enabled)
            sched = update_schedule_config(
                db,
                ws_db_id,
                enabled=True,
                interval_hours=24,
                cron_hour_wib=7,
                days_lookback=7,
                max_posts=20,
                platforms=["instagram"],
            )
            self.assertTrue(sched.enabled)
            self.assertIsNotNone(sched.next_run_at)

            # Force schedule to be due now
            sched.next_run_at = datetime.datetime.utcnow() - datetime.timedelta(minutes=5)
            db.commit()

        class _MockIGAgent:
            def ingest_account_to_db(self, db, workspace_id, target_account, brand_type="own", **kwargs):
                ws_row = db.query(Workspace).filter(Workspace.workspace_id == workspace_id).first()
                now_utc = datetime.datetime.utcnow()
                db.add(ProfileSnapshot(
                    workspace_id=ws_row.id,
                    platform="instagram",
                    username=target_account,
                    brand_type=brand_type,
                    followers_count=9450,
                    posts_count=55,
                    captured_at=now_utc,
                ))
                post = Post(
                    workspace_id=ws_row.id,
                    post_id="IG_AUTO_1",
                    platform="instagram",
                    brand_name=target_account,
                    brand_type=brand_type,
                    post_type="reel",
                    content_text="Menu kopi terbaru hari ini!",
                    likes_count=180,
                    comments_count=3,
                    posted_at=now_utc - datetime.timedelta(hours=5),
                )
                db.add(post)
                db.flush()
                # 1 answered question (2h reply SLA) + 1 unanswered question
                db.add_all([
                    Comment(
                        workspace_id=ws_row.id,
                        post_id=post.id,
                        comment_id="C_AUTO_1",
                        author="pembeli_a",
                        text_raw="Harga es kopi berapa kak?",
                        text_clean="harga es kopi berapa",
                        is_brand_reply=False,
                        commented_at=now_utc - datetime.timedelta(hours=4),
                    ),
                    Comment(
                        workspace_id=ws_row.id,
                        post_id=post.id,
                        comment_id="C_AUTO_2",
                        author=target_account,
                        text_raw="Halo kak 25rb ya!",
                        text_clean="halo 25rb",
                        is_brand_reply=True,
                        commented_at=now_utc - datetime.timedelta(hours=2),
                    ),
                    Comment(
                        workspace_id=ws_row.id,
                        post_id=post.id,
                        comment_id="C_AUTO_3",
                        author="pembeli_b",
                        text_raw="Lokasi cabang Bandung dimana min?",
                        text_clean="lokasi cabang bandung dimana",
                        is_brand_reply=False,
                        commented_at=now_utc - datetime.timedelta(hours=1),
                    ),
                ])
                db.commit()
                return {
                    "platform": "instagram",
                    "workspace_id": workspace_id,
                    "account": target_account,
                    "profile_saved": True,
                    "posts_added": 1,
                    "posts_updated": 0,
                    "comments_added": 3,
                }

        results = tick_due_schedules(
            session_factory=SessionMem,
            agent_overrides={"instagram": _MockIGAgent()},
        )
        self.assertEqual(len(results), 1)
        res0 = results[0]
        self.assertTrue(res0["ok"])
        self.assertEqual(res0["status"], "SUCCESS")
        self.assertEqual(res0["posts_added"], 1)
        self.assertEqual(res0["comments_added"], 3)
        self.assertEqual(res0["snapshots_saved"], 1)
        self.assertEqual(res0["sla_unanswered_count"], 1)
        self.assertEqual(res0["sla_avg_reply_hours"], 2.0)

        with fake_get_db() as db:
            snaps = db.query(ProfileSnapshot).filter(ProfileSnapshot.workspace_id == ws_db_id).all()
            self.assertEqual(len(snaps), 1)
            self.assertEqual(snaps[0].followers_count, 9450)

            logs = list_run_logs(db, ws_db_id, limit=10)
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0].status, "SUCCESS")
            self.assertEqual(logs[0].snapshots_saved, 1)
            self.assertEqual(logs[0].sla_unanswered_count, 1)
            self.assertEqual(logs[0].sla_avg_reply_hours, 2.0)

            sched_after = get_or_create_schedule(db, ws_db_id)
            self.assertEqual(sched_after.last_status, "SUCCESS")
            self.assertGreater(sched_after.next_run_at, datetime.datetime.utcnow())

        # Second immediate tick must skip because next_run_at was pushed forward
        results2 = tick_due_schedules(session_factory=SessionMem)
        self.assertEqual(len(results2), 0)

    def test_background_scheduler_start_stop_idempotent(self):
        _, SessionMem, _ = _make_memory_session_factory()
        started_first = ensure_background_scheduler_started(poll_seconds=1, session_factory=SessionMem)
        started_second = ensure_background_scheduler_started(poll_seconds=1, session_factory=SessionMem)
        self.assertTrue(started_first)
        self.assertFalse(started_second)
        stop_background_scheduler(timeout=1.5)


if __name__ == "__main__":
    unittest.main()
