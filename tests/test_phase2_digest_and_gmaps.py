"""
Phase 2 Tests: Weekly WhatsApp Digest, Viral/Crisis Alerts, and Google Maps Review Agent.
Uses strictly isolated sqlite:///:memory: DB; never mutates social_intelligence.db.
"""

import datetime
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.run_ingestion_cron import ALL_CRON_PLATFORMS, build_cron_agents_map
from src.database.models import (
    Base,
    Comment,
    CommentAnalysis,
    MonitoredObject,
    Post,
    ProfileSnapshot,
    Workspace,
)
from src.engine.digest_alerts import (
    build_weekly_wa_digest,
    detect_viral_and_crisis_alerts,
    dispatch_alert_notification,
)
from src.engine.scheduler_service import run_workspace_ingestion_job, update_schedule_config
from src.engine.social_analytics import compute_workspace_analytics
from src.ingestion.agents.gmaps_agent import (
    GoogleMapsIngestionAgent,
    _detect_gmaps_block,
    _normalize_gmaps_place_and_reviews,
    _parse_gmaps_rating,
    _parse_gmaps_relative_time,
    _parse_gmaps_review_count,
)
from src.ingestion.oa_manager import (
    SUPPORTED_PLATFORMS,
    expand_multiplatform_inputs,
    normalize_oa_content,
)


def _make_mem_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionMem = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def _scope():
        s = SessionMem()
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise
        finally:
            s.close()

    return engine, SessionMem, _scope


class TestPhase2DigestAndGMaps(unittest.TestCase):
    def test_gmaps_parsers_and_block_detection(self):
        self.assertEqual(_parse_gmaps_rating("4,8"), 4.8)
        self.assertEqual(_parse_gmaps_rating("5 bintang"), 5.0)
        self.assertEqual(_parse_gmaps_rating("2 stars"), 2.0)
        self.assertIsNone(_parse_gmaps_rating("tidak ada rating"))

        self.assertEqual(_parse_gmaps_review_count("1.240 ulasan"), 1240)
        self.assertEqual(_parse_gmaps_review_count("(350)"), 350)
        self.assertEqual(_parse_gmaps_review_count("1,5 rb ulasan"), 1500)
        self.assertIsNone(_parse_gmaps_review_count(""))

        ref = datetime.datetime(2026, 12, 16, 10, 0, 0)
        self.assertEqual(_parse_gmaps_relative_time("2 hari lalu", ref), ref - datetime.timedelta(days=2))
        self.assertEqual(_parse_gmaps_relative_time("seminggu yang lalu", ref), ref - datetime.timedelta(days=7))
        self.assertEqual(_parse_gmaps_relative_time("3 weeks ago", ref), ref - datetime.timedelta(days=21))
        self.assertEqual(_parse_gmaps_relative_time("baru saja", ref), ref)

        self.assertEqual(_detect_gmaps_block("https://www.google.com/sorry/index", "unusual traffic")[0], "captcha_required")
        self.assertEqual(_detect_gmaps_block("https://consent.google.com/m", "Before you continue to Google")[0], "consent_blocked")
        self.assertIsNone(_detect_gmaps_block("https://www.google.com/maps/place/Kopi", "Ulasan 4,8")[0])

    def test_gmaps_oa_normalization_and_expansion(self):
        self.assertIn("gmaps", SUPPORTED_PLATFORMS)
        k1, _ = normalize_oa_content(
            "account",
            "https://www.google.com/maps/place/Maja+Koffie+Bandung/@-6.9,107.6,17z",
            "gmaps",
        )
        self.assertEqual(k1, "Maja Koffie Bandung")

        exp = expand_multiplatform_inputs(
            "gmaps:Kopi Senja Dago, https://www.google.com/maps/place/Kopi+Tuku/@-6.2,106.8",
            selected_platforms=["instagram"],
        )
        self.assertEqual(
            {(x["platform"], x["stream_type"], x["username"]) for x in exp},
            {
                ("gmaps", "account", "Kopi Senja Dago"),
                ("gmaps", "account", "Kopi Tuku"),
            },
        )

    def test_gmaps_normalization_zero_dummy_and_db_ingest(self):
        raw_place = {
            "place_name": "Kopi Maja",
            "rating_raw": "4,6",
            "reviews_count_raw": "210 ulasan",
            "category": "Kedai Kopi",
            "address": "Alamat: Jl. Riau No. 10, Bandung",
        }
        raw_reviews = [
            {
                "review_id": "rev_001",
                "author": "Budi",
                "rating_raw": "5 bintang",
                "relative_time": "2 hari lalu",
                "text": "Kopi aren enak banget dan tempatnya nyaman buat WFC!",
                "owner_reply": "Terima kasih kak Budi, ditunggu kedatangannya lagi!",
            },
            {
                "review_id": "rev_002",
                "author": "Sari",
                "rating_raw": "2 bintang",
                "relative_time": "4 hari lalu",
                "text": "Antrean lama banget dan harga agak mahal.",
                "owner_reply": None,
            },
            {
                "review_id": "rev_003",
                "author": "Deni",
                "rating_raw": "4 bintang",
                "relative_time": "seminggu lalu",
                "text": "",
                "owner_reply": None,
            },
        ]
        prof, items = _normalize_gmaps_place_and_reviews(raw_place, raw_reviews, "Kopi Maja", limit_reviews=10)
        self.assertIsNotNone(prof)
        self.assertIsNone(prof["followers_count"])
        self.assertEqual(prof["posts_count"], 210)
        self.assertEqual(len(items), 3)
        # Empty text review must NOT create fake comment text in extracted_comments
        self.assertEqual(len(items[2]["extracted_comments"]), 0)
        self.assertEqual(len(items[0]["extracted_comments"]), 2)
        self.assertTrue(items[0]["extracted_comments"][1]["is_brand_reply"])

        eng, _, scope = _make_mem_db()
        try:
            with scope() as db:
                ag = GoogleMapsIngestionAgent({"headless": True})

                async def _mock_scrape(*a, **kw):
                    ag.last_profile_data = prof
                    ag.last_run_status = {"account": "Kopi Maja", "status": "ok", "message": ""}
                    return items

                with patch.object(ag, "scrape_gmaps_playwright", _mock_scrape):
                    res = ag.ingest_account_to_db(db=db, workspace_id="ws_gm_test", target_account="Kopi Maja", brand_type="own")

                self.assertTrue(res["profile_saved"])
                self.assertEqual(res["posts_added"], 3)
                self.assertEqual(res["comments_added"], 3)

                ws = db.query(Workspace).filter(Workspace.workspace_id == "ws_gm_test").first()
                analytics = compute_workspace_analytics(db, ws.id, platform_filter="Google Maps")
                self.assertTrue(analytics["has_data"])
                gm = analytics["gmaps_summary"]
                self.assertTrue(gm["has_data"])
                self.assertEqual(gm["kpis"]["total_reviews"], 3)
                self.assertEqual(gm["kpis"]["low_rating_count"], 1)
                self.assertEqual(gm["kpis"]["avg_rating"], 3.67)

                # Zero-Dummy block test: gated Google Maps must add 0 posts & 0 comments
                async def _blocked_scrape(*a, **kw):
                    ag.last_profile_data = None
                    ag.last_run_status = {"account": "Blocked Place", "status": "captcha_required", "message": "CAPTCHA"}
                    return []

                with patch.object(ag, "scrape_gmaps_playwright", _blocked_scrape):
                    res_blk = ag.ingest_account_to_db(db=db, workspace_id="ws_gm_test", target_account="Blocked Place", brand_type="competitor")
                self.assertEqual(res_blk["posts_added"], 0)
                self.assertEqual(res_blk["comments_added"], 0)
                self.assertEqual(res_blk["status_info"]["status"], "captcha_required")
        finally:
            eng.dispose()

    def test_weekly_wa_digest_viral_crisis_alerts_and_dispatch(self):
        # Empty safe state
        empty_digest = build_weekly_wa_digest({"has_data": False}, "Kopi Maja", "7 Hari")
        self.assertFalse(empty_digest["has_data"])
        self.assertIn("Tarik Ulang Data", empty_digest["text"])

        eng, SessionMem, scope = _make_mem_db()
        try:
            with scope() as db:
                ws = Workspace(workspace_id="ws_digest_1", name="Maja Koffie", domain_type="fnb_retail")
                db.add(ws)
                db.flush()

                now = datetime.datetime.utcnow()
                # Own posts (median 10 eng)
                for idx in range(3):
                    p = Post(
                        workspace_id=ws.id,
                        post_id=f"IG_OWN_{idx}",
                        platform="instagram",
                        brand_name="majakoffie",
                        brand_type="own",
                        post_type="reel",
                        content_text="Promo kopi pagi yuk mampir!",
                        likes_count=8,
                        comments_count=2,
                        posted_at=now - datetime.timedelta(days=idx + 1),
                    )
                    db.add(p)
                    db.flush()
                    if idx == 0:
                        for c_i, txt in enumerate([
                            "Kak harga es kopi susu berapa?",
                            "Parkiran sempit banget dan kopi kemanisan parah",
                            "Pelayanannya lambat kecewa banget",
                        ]):
                            cm = Comment(
                                workspace_id=ws.id,
                                post_id=p.id,
                                comment_id=f"C_OWN_{c_i}",
                                author=f"user_{c_i}",
                                text_raw=txt,
                                is_brand_reply=False,
                                commented_at=now - datetime.timedelta(hours=4),
                            )
                            db.add(cm)
                            db.flush()
                            db.add(CommentAnalysis(
                                workspace_id=ws.id,
                                comment_id=cm.id,
                                sentiment="negative" if c_i > 0 else "neutral",
                                topic="Harga & Menu" if c_i == 0 else "Pelayanan & Tempat",
                                buying_intent=(c_i == 0),
                            ))

                # Competitor normal + 4x breakout post
                for idx, eng_likes in enumerate([20, 20, 90]):
                    cp = Post(
                        workspace_id=ws.id,
                        post_id=f"IG_COMP_{idx}",
                        platform="instagram",
                        brand_name="competitor_cafe",
                        brand_type="competitor",
                        post_type="reel",
                        post_url=f"https://www.instagram.com/reel/IG_COMP_{idx}/",
                        content_text="Menu matcha baru viral wajib coba!",
                        likes_count=eng_likes,
                        comments_count=10,
                        posted_at=now - datetime.timedelta(days=1),
                    )
                    db.add(cp)
                    db.flush()
                    if idx < 2:
                        cm_c = Comment(
                            workspace_id=ws.id,
                            post_id=cp.id,
                            comment_id=f"C_COMP_{idx}",
                            author=f"cust_{idx}",
                            text_raw="Kecewa antriannya lama banget",
                            is_brand_reply=False,
                            commented_at=now - datetime.timedelta(hours=3),
                        )
                        db.add(cm_c)
                        db.flush()
                        db.add(CommentAnalysis(
                            workspace_id=ws.id,
                            comment_id=cm_c.id,
                            sentiment="negative",
                            topic="Pelayanan & Tempat",
                        ))

                # Google Maps low rating review
                gp = Post(
                    workspace_id=ws.id,
                    post_id="GM_REV_1",
                    platform="gmaps",
                    brand_name="Maja Koffie",
                    author_username="Rina",
                    brand_type="own",
                    post_type="review",
                    rating_score=2.0,
                    content_text="WiFi putus-putus dan parkir susah",
                    posted_at=now - datetime.timedelta(days=1),
                )
                db.add(gp)
                db.commit()

                analytics = compute_workspace_analytics(db, ws.id)
                alerts = detect_viral_and_crisis_alerts(analytics)
                alert_types = {a["type"] for a in alerts}
                self.assertIn("VIRAL_COMPETITOR", alert_types)
                self.assertIn("SENTIMENT_CRISIS", alert_types)
                self.assertIn("UNANSWERED_LEADS", alert_types)
                self.assertIn("LOW_GMAPS_RATING", alert_types)

                digest = build_weekly_wa_digest(
                    analytics=analytics,
                    workspace_name="Maja Koffie",
                    period_label="7 Hari Terakhir",
                    client_wa="081234567890",
                    sender_brand="KopiRadar",
                )
                self.assertTrue(digest["has_data"])
                self.assertIn("wa.me/6281234567890", digest["whatsapp_url"])
                self.assertIn("Maja Koffie", digest["text"])
                self.assertIn("Google Maps", digest["text"])
                self.assertGreaterEqual(len(digest["top_3_topics"]), 1)
                self.assertTrue(bool(digest["action_suggestion"]))

                # Zero-config alert dispatch fails gracefully without credentials
                no_cfg = dispatch_alert_notification(
                    digest["text"],
                    alerts=alerts,
                    webhook_url="",
                    telegram_bot_token="",
                    telegram_chat_id="",
                )
                self.assertFalse(no_cfg["sent"])
                self.assertEqual(no_cfg["channel"], "none")

                # Mocked webhook + Telegram dispatch
                ok_resp = MagicMock(status_code=200)
                with patch("src.engine.digest_alerts.httpx.post", return_value=ok_resp) as m_post:
                    sent_cfg = dispatch_alert_notification(
                        digest["text"],
                        alerts=alerts,
                        webhook_url="https://hooks.example.com/wa",
                        telegram_bot_token="123:abc",
                        telegram_chat_id="999",
                    )
                    self.assertTrue(sent_cfg["sent"])
                    self.assertEqual(sent_cfg["channel"], "webhook+telegram")
                    self.assertEqual(m_post.call_count, 2)

                # Scheduler run integrates gmaps & returns alerts_count
                update_schedule_config(db, ws.id, enabled=True, interval_hours=24, platforms=["gmaps"])

            sched_res = run_workspace_ingestion_job(
                "ws_digest_1",
                trigger_type="manual",
                session_factory=SessionMem,
                agent_overrides={"gmaps": type("_StubGM", (), {"ingest_account_to_db": lambda *a, **k: {"posts_added": 0, "comments_added": 0, "profile_saved": False}})()},
            )
            self.assertTrue(sched_res["ok"])
            self.assertGreaterEqual(sched_res["alerts_count"], 1)
        finally:
            eng.dispose()

    def test_cron_and_dashboard_wire_gmaps_and_digest(self):
        self.assertIn("gmaps", ALL_CRON_PLATFORMS)
        cron_agents = build_cron_agents_map()
        self.assertIn("gmaps", cron_agents)
        app_src = (BASE_DIR / "src" / "dashboard" / "app.py").read_text(encoding="utf-8")
        self.assertIn("Weekly WhatsApp Digest & Alert Krisis/Viral", app_src)
        self.assertIn("Ringkasan Review Google Maps", app_src)
        self.assertIn("GoogleMapsIngestionAgent", app_src)


if __name__ == "__main__":
    unittest.main()
