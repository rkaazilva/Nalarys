"""
Black-box Acceptance Test Suite for R1–R6 (`ORIGINAL_REQUEST.md`).
Uses strictly isolated `sqlite:///:memory:` (`StaticPool`) and temporary directories —
never touches or mutates live `social_intelligence.db`.
"""

import concurrent.futures
import datetime
import io
import os
import sys
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pypdf
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.database.models import (
    Base,
    Comment,
    CommentAnalysis,
    MonitoredObject,
    Post,
    ProfileSnapshot,
    SchedulerRunLog,
    Workspace,
)
from src.engine.marketplace_trends import compute_marketplace_trends
from src.engine.public_persona import build_public_audit_payload
from src.engine.report_exporter import build_pdf_report, build_pptx_report
from src.engine.scheduler_service import (
    list_run_logs,
    run_workspace_ingestion_job,
    update_schedule_config,
)
from src.engine.social_analytics import (
    compute_workspace_analytics,
    set_manual_comment_sentiment,
)
from src.ingestion.agents import (
    FacebookIngestionAgent,
    LinkedInIngestionAgent,
    ShopeeIngestionAgent,
    ThreadsIngestionAgent,
    XIngestionAgent,
)
from src.ingestion.session_pool import SessionProxyPool, reset_default_session_pool
from src.nlp.classifiers import IntentClassifier
from src.nlp.sentiment_eval import evaluate_workspace_manual_sentiment
import src.public_web.server as pub_server
from fastapi.testclient import TestClient


def _make_memory_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def _ctx():
        db = SessionLocal()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    return engine, SessionLocal, _ctx


def _make_png_logo() -> bytes:
    img = Image.new("RGB", (160, 60), (11, 34, 48))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestAcceptanceR1ToR6(unittest.TestCase):
    def tearDown(self):
        reset_default_session_pool()
        with pub_server._RATE_LOCK:
            pub_server._IP_SCAN_TIMESTAMPS.clear()
        pub_server._QUEUE_MANAGER.reconfigure(
            max_workers=4,
            max_queue_size=120,
            job_timeout_sec=60.0,
        )

    def test_ac1_r1_whitelabel_exports_valid_no_placeholder(self):
        engine, SessionLocal, _ = _make_memory_db()
        db = SessionLocal()
        try:
            ws = Workspace(workspace_id="ac1_ws", name="Klien Batik Solo", domain_type="fashion_konveksi")
            db.add(ws)
            db.commit()
            db.refresh(ws)

            now = datetime.datetime(2026, 12, 9, 9, 0, 0)
            # Deliberately omit ProfileSnapshot so ER shows N/A without fabrication
            p1 = Post(
                workspace_id=ws.id,
                post_id="IG_AC1_1",
                platform="instagram",
                brand_name="batiksolo_id",
                author_username="batiksolo_id",
                brand_type="own",
                post_type="reel",
                content_text="Koleksi kemeja batik tulis terbaru! #batiksolo",
                hashtags=["#batiksolo"],
                likes_count=240,
                comments_count=15,
                views_count=3100,
                posted_at=now - datetime.timedelta(days=1),
            )
            db.add(p1)
            db.commit()

            analytics = compute_workspace_analytics(db, ws.id)
            branding = {
                "agency_name": "Garuda Social Analytics",
                "client_name": "PT Batik Solo",
                "primary_color": "#0B2230",
                "accent_color": "#0E7490",
                "logo_bytes": _make_png_logo(),
                "footer_text": "Confidential Client Deck",
            }
            pptx_bytes = build_pptx_report(analytics, ws.name, "7 Hari", branding=branding)
            pdf_bytes = build_pdf_report(analytics, ws.name, "7 Hari", branding=branding)

            with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as zf:
                slide_xmls = [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
                self.assertGreaterEqual(len(slide_xmls), 6)
                all_slide_text = "\n".join(zf.read(n).decode("utf-8", errors="ignore") for n in slide_xmls)
                self.assertIn("Garuda Social Analytics", all_slide_text)
                self.assertIn("PT Batik Solo", all_slide_text)
                self.assertIn("N/A", all_slide_text)
                self.assertNotIn("lorem ipsum", all_slide_text.lower())

            reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
            self.assertGreaterEqual(len(reader.pages), 6)
            pdf_text = "\n".join(p.extract_text() or "" for p in reader.pages)
            self.assertIn("GARUDA SOCIAL ANALYTICS", pdf_text.upper())
            self.assertIn("PT Batik Solo", pdf_text)
            self.assertIn("N/A", pdf_text)
            self.assertNotIn("lorem ipsum", pdf_text.lower())
        finally:
            db.close()
            engine.dispose()

    def test_ac2_r2_kol_quality_organic_vs_pod_and_insufficient_na(self):
        engine, SessionLocal, _ = _make_memory_db()
        db = SessionLocal()
        try:
            ws = Workspace(workspace_id="ac2_ws", name="KOL Audit WS", domain_type="fnb_retail")
            db.add(ws)
            db.commit()
            db.refresh(ws)

            base_dt = datetime.datetime(2026, 12, 8, 10, 0, 0)
            db.add(ProfileSnapshot(
                workspace_id=ws.id,
                platform="instagram",
                username="kol_arisan",
                brand_type="competitor",
                followers_count=30000,
                following_count=500,
                captured_at=base_dt,
            ))
            posts = []
            for idx in range(3):
                p = Post(
                    workspace_id=ws.id,
                    post_id=f"IG_POD_{idx}",
                    platform="instagram",
                    brand_name="kol_arisan",
                    author_username="kol_arisan",
                    brand_type="competitor",
                    source_stream_type="account",
                    post_type="post",
                    content_text=f"Promo menu ke-{idx}",
                    likes_count=400,
                    comments_count=10,
                    posted_at=base_dt + datetime.timedelta(days=idx),
                )
                posts.append(p)
            # Second account with no snapshot & <5 comments -> N/A
            p_sparse = Post(
                workspace_id=ws.id,
                post_id="IG_SPARSE_1",
                platform="instagram",
                brand_name="kol_baru",
                author_username="kol_baru",
                brand_type="competitor",
                source_stream_type="account",
                post_type="post",
                content_text="Post perdana",
                likes_count=20,
                comments_count=1,
                posted_at=base_dt,
            )
            db.add_all(posts + [p_sparse])
            db.flush()

            ring_authors = ["ring_1", "ring_2", "ring_3"]
            for p in posts:
                for i, auth in enumerate(ring_authors):
                    db.add(Comment(
                        workspace_id=ws.id,
                        post_id=p.id,
                        comment_id=f"AC2_{p.post_id}_{i}",
                        author=auth,
                        text_raw="keren kak",
                        text_clean="keren kak",
                        is_brand_reply=False,
                        commented_at=p.posted_at + datetime.timedelta(seconds=20 + i * 10),
                    ))
            db.commit()

            an = compute_workspace_analytics(db, ws.id)
            kol = an["kol_quality"]
            self.assertTrue(kol["has_data"])
            by_acc = {d["account"]: d for d in kol["account_details"]}
            self.assertEqual(by_acc["@kol_arisan"]["pod_risk_label"], "Tinggi (Indikasi Engagement Pod / Arisan)")
            self.assertIsNone(by_acc["@kol_baru"]["follower_authenticity_score"])
            self.assertIsNone(by_acc["@kol_baru"]["comment_authenticity_score"])
            self.assertEqual(by_acc["@kol_baru"]["follower_authenticity_display"], "N/A")
        finally:
            db.close()
            engine.dispose()

    def test_ac3_ac4_r3_manual_eval_and_llm_fallback_local(self):
        engine, SessionLocal, _ = _make_memory_db()
        db = SessionLocal()
        try:
            ws = Workspace(workspace_id="ac3_ws", name="Sentimen WS", domain_type="fnb_retail")
            db.add(ws)
            db.commit()
            db.refresh(ws)

            p = Post(
                workspace_id=ws.id,
                post_id="IG_S_1",
                platform="instagram",
                brand_name="kopisatu",
                brand_type="own",
                content_text="Promo pengiriman kilat",
                posted_at=datetime.datetime(2026, 12, 9, 10, 0, 0),
            )
            db.add(p)
            db.flush()

            c1 = Comment(workspace_id=ws.id, post_id=p.id, comment_id="CS1", author="u1", text_raw="Cepat banget nyampenya cuma sebulan")
            c2 = Comment(workspace_id=ws.id, post_id=p.id, comment_id="CS2", author="u2", text_raw="Rasanya tidak mengecewakan sama sekali")
            db.add_all([c1, c2])
            db.flush()

            db.add_all([
                CommentAnalysis(workspace_id=ws.id, comment_id=c1.id, sentiment="positive", is_manual_sentiment=False),
                CommentAnalysis(workspace_id=ws.id, comment_id=c2.id, sentiment="neutral", is_manual_sentiment=False),
            ])
            db.commit()

            # Human overrides via set_manual_comment_sentiment
            self.assertTrue(set_manual_comment_sentiment(db, ws.id, c1.id, "negative"))
            self.assertTrue(set_manual_comment_sentiment(db, ws.id, c2.id, "positive"))

            # Verify fallback when LLM keys absent
            with patch.dict(os.environ, {}, clear=False):
                for k in ("SENTIMENT_LLM_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "SENTIMENT_LLM_ENABLED"):
                    os.environ.pop(k, None)
                clf = IntentClassifier()
                s_res = clf.classify_sentiment("Cepat banget nyampenya cuma sebulan", use_llm=True)
                self.assertEqual(s_res["method"], "llm_fallback_local")
                self.assertEqual(s_res["label"], "negative")
                self.assertTrue(s_res["sarcasm_detected"])

                ev = evaluate_workspace_manual_sentiment(db, ws.id, use_llm=True)
                self.assertTrue(ev["has_samples"])
                self.assertEqual(ev["total_manual_samples"], 2)
                self.assertEqual(ev["accuracy_pct"], 100.0)
                self.assertEqual(ev["sarcasm_flagged_count"], 1)
        finally:
            db.close()
            engine.dispose()

    def test_ac5_ac6_r4_server_session_pool_rotation_and_scheduler_sla(self):
        # 1. Verify server.py worker queue rotates multiple session/proxy slots under parallel load
        with tempfile.TemporaryDirectory() as tmpdir:
            cdir = Path(tmpdir) / "cookies"
            pdir = Path(tmpdir) / "pool" / "instagram"
            cdir.mkdir(parents=True, exist_ok=True)
            pdir.mkdir(parents=True, exist_ok=True)
            (cdir / "instagram_state.json").write_text('{"cookies": []}', encoding="utf-8")
            (pdir / "slot2_state.json").write_text('{"cookies": []}', encoding="utf-8")

            custom_pool = SessionProxyPool(
                proxy_urls=["http://proxy-a.local:8001", "http://proxy-b.local:8002"],
                cookies_dir=cdir,
                pool_dir=Path(tmpdir) / "pool",
            )
            _, _, fake_get_db = _make_memory_db()
            seen_slots = []
            seen_lock = __import__("threading").Lock()

            def _mock_scan(db, platform, raw_username, force_refresh=False, use_ai=True, session_slot=None, proxy_url=None, **kwargs):
                with seen_lock:
                    seen_slots.append((session_slot.slot_id if session_slot else None, proxy_url))
                payload = build_public_audit_payload(
                    platform=platform,
                    username=raw_username,
                    profile_data={"username": raw_username, "followers_count": 3200, "bio_text": "Test"},
                    posts=[{
                        "post_id": f"P_{raw_username}",
                        "post_type": "post",
                        "post_url": "https://www.instagram.com/p/1/",
                        "hashtags": [],
                        "content_text": "Konten tes",
                        "timestamp": "2026-12-08T10:00:00",
                        "metrics": {"likes": 50, "comments": 4, "views": 0},
                    }],
                    use_ai=False,
                )
                return {"ok": True, "cached": False, "data": payload}

            pub_server._QUEUE_MANAGER.reconfigure(max_workers=4, max_queue_size=100, job_timeout_sec=15.0)
            with patch("src.public_web.server.init_db", lambda: None), \
                 patch("src.public_web.server.get_db", fake_get_db), \
                 patch("src.public_web.server.get_default_session_pool", return_value=custom_pool), \
                 patch("src.public_web.server._RATE_MAX_LIVE_SCANS", 100), \
                 patch("src.public_web.server.run_public_light_scan", _mock_scan):
                client = TestClient(pub_server.app)

                def _call(idx: int):
                    r = client.post("/api/scan", json={"platform": "instagram", "username": f"parallel_brand_{idx}"})
                    return r.status_code, r.json()

                with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
                    res_list = [f.result(timeout=15) for f in [ex.submit(_call, i) for i in range(12)]]

                self.assertEqual(len(res_list), 12)
                self.assertTrue(all(code == 200 and body["ok"] for code, body in res_list))
                unique_slot_ids = {sid for sid, _ in seen_slots}
                unique_proxies = {px for _, px in seen_slots}
                self.assertGreaterEqual(len(unique_slot_ids), 2)
                self.assertEqual(unique_proxies, {"http://proxy-a.local:8001", "http://proxy-b.local:8002"})

        # 2. Verify manual trigger via scheduler_service populates snapshots + SLA without cron script
        engine, SessionMem, fake_get_db = _make_memory_db()
        try:
            with fake_get_db() as db:
                ws = Workspace(workspace_id="ac6_ws", name="Auto Sched WS", domain_type="fnb_retail")
                db.add(ws)
                db.flush()
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="instagram",
                    stream_type="account",
                    username="brand_auto",
                    brand_type="own",
                    is_active=True,
                ))
                update_schedule_config(db, ws.id, enabled=True, interval_hours=12, platforms=["instagram"])
                ws_id = ws.id

            class _FakeAgent:
                def ingest_account_to_db(self, db, workspace_id, target_account, brand_type="own", **kwargs):
                    ws_row = db.query(Workspace).filter(Workspace.workspace_id == workspace_id).first()
                    now = datetime.datetime.utcnow()
                    db.add(ProfileSnapshot(
                        workspace_id=ws_row.id,
                        platform="instagram",
                        username=target_account,
                        brand_type=brand_type,
                        followers_count=7777,
                        captured_at=now,
                    ))
                    return {"posts_added": 0, "posts_updated": 0, "comments_added": 0}

            run_res = run_workspace_ingestion_job(
                "ac6_ws",
                trigger_type="manual",
                session_factory=SessionMem,
                agent_overrides={"instagram": _FakeAgent()},
            )
            self.assertTrue(run_res["ok"])
            self.assertEqual(run_res["snapshots_saved"], 1)
            with fake_get_db() as db:
                logs = list_run_logs(db, ws_id, limit=5)
                self.assertEqual(len(logs), 1)
                self.assertEqual(logs[0].trigger_type, "manual")
                self.assertEqual(logs[0].snapshots_saved, 1)
        finally:
            engine.dispose()

    def test_ac7_ac8_r5_r6_conftest_isolation_and_zero_dummy_channels(self):
        # 1. Verify tests/conftest.py hooks isolate DATABASE_URL & DB_BACKEND cleanly
        import importlib.util

        conftest_path = BASE_DIR / "tests" / "conftest.py"
        spec = importlib.util.spec_from_file_location("saingan_conftest", conftest_path)
        conftest_mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(conftest_mod)

        saved_db_url = os.environ.get("DATABASE_URL")
        saved_backend = os.environ.get("DB_BACKEND")
        dummy_cfg = SimpleNamespace()
        try:
            conftest_mod.pytest_configure(dummy_cfg)
            self.assertEqual(os.environ.get("DB_BACKEND"), "sqlite")
            self.assertIn("pytest_isolated.db", os.environ.get("DATABASE_URL", ""))
            self.assertNotIn("social_intelligence.db", os.environ.get("DATABASE_URL", ""))
            self.assertIn("test_tahap1_ingestion.py", conftest_mod.collect_ignore)
        finally:
            conftest_mod.pytest_unconfigure(dummy_cfg)
            if saved_db_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = saved_db_url
            if saved_backend is None:
                os.environ.pop("DB_BACKEND", None)
            else:
                os.environ["DB_BACKEND"] = saved_backend

        # 2. Verify fb_agent.py no longer has random/dummy generators
        fb_src = (BASE_DIR / "src" / "ingestion" / "agents" / "fb_agent.py").read_text(encoding="utf-8")
        self.assertNotIn("sample_fb_posts", fb_src)
        self.assertNotIn("sample_fb_comments", fb_src)
        self.assertNotIn("random.choice", fb_src)

        # 3. Verify all 5 R5 agents fail safely without fabricating rows when blocked/unconfigured
        engine, SessionLocal, _ = _make_memory_db()
        db = SessionLocal()
        try:
            agents_and_patches = [
                (FacebookIngestionAgent, "src.ingestion.agents.fb_agent.run_async_on_windows", "account"),
                (XIngestionAgent, "src.ingestion.agents.x_agent.run_async_on_windows", "account"),
                (ThreadsIngestionAgent, "src.ingestion.agents.threads_agent.run_async_on_windows", "account"),
                (LinkedInIngestionAgent, "src.ingestion.agents.linkedin_agent.run_async_on_windows", "account"),
                (ShopeeIngestionAgent, "src.ingestion.agents.shopee_agent.run_async_on_windows", "keyword"),
            ]
            for cls, patch_target, stype in agents_and_patches:
                ag = cls({"headless": True, "use_session_pool": False})
                with patch(patch_target, side_effect=lambda coro: (coro.close(), [])[1]):
                    ag.last_run_status = {
                        "account": "test_target",
                        "status": "login_required",
                        "message": "Sesi login belum dikonfigurasi.",
                    }
                    res = ag.ingest_account_to_db(db, "ac7_ws", "test_target", stream_type=stype)
                self.assertEqual(res["posts_added"], 0)
                self.assertFalse(res["profile_saved"])
                self.assertEqual(res["status_info"]["status"], "login_required")
            self.assertEqual(db.query(Post).count(), 0)
            self.assertEqual(db.query(ProfileSnapshot).count(), 0)

            ws = Workspace(workspace_id="ac7_ws_empty", name="AC7 WS", domain_type="fashion_konveksi")
            db.add(ws)
            db.commit()
            db.refresh(ws)
            trends = compute_marketplace_trends(db, ws.id)
            self.assertFalse(trends["has_data"])
            self.assertIsNone(trends["kpis"]["avg_price"])
            self.assertIn("Shopee", trends["status_note"])
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
