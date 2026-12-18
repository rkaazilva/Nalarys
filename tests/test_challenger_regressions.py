"""
Gate 2 Challenger Regression & Boundary Tests (R1-R6).
Uses strictly isolated sqlite:///:memory: and TemporaryDirectory DBs;
never mutates social_intelligence.db.
"""

import asyncio
import concurrent.futures
import datetime
import io
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pandas as pd
import pymupdf as fitz
import pypdf
from fastapi.testclient import TestClient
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
    PublicAuditCache,
    Workspace,
)
from src.engine.kol_quality import compute_kol_audience_quality
from src.engine.marketplace_trends import compute_marketplace_trends
from src.engine.report_exporter import build_pdf_report, build_pptx_report, validate_logo_bytes
from src.engine.scheduler_service import run_workspace_ingestion_job, update_schedule_config
from src.ingestion.agents.fb_agent import FacebookIngestionAgent, _detect_fb_block
from src.ingestion.agents.linkedin_agent import LinkedInIngestionAgent, _detect_linkedin_block
from src.ingestion.agents.shopee_agent import (
    ShopeeIngestionAgent,
    _detect_shopee_block,
    _normalize_shopee_product,
)
from src.ingestion.agents.threads_agent import ThreadsIngestionAgent, _detect_threads_block
from src.ingestion.agents.x_agent import XIngestionAgent, _detect_x_block
from src.ingestion.oa_manager import expand_multiplatform_inputs, normalize_oa_content
from src.ingestion.session_pool import SessionProxyPool, reset_default_session_pool
from src.nlp.classifiers import IntentClassifier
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


class TestChallengerRegressions(unittest.TestCase):
    def test_report_exporter_handles_nan_kpis_and_dataframe_cells(self):
        """R1 Bug: float('nan') in KPIs/sentiment/best_time_df/best_day_df must render N/A or 0, not raise ValueError."""
        analytics_nan = {
            "has_data": True,
            "kpis": {
                "total_posts": 2,
                "total_engagement": 50,
                "median_engagement": 25.0,
                "total_followers": float("nan"),
                "avg_engagement_rate": float("nan"),
                "total_talk_captured": 1,
                "admin_response_rate": 0.0,
                "post_per_week": 2.0,
            },
            "sentiment_counts": {"positive": float("nan"), "neutral": 0, "negative": 1},
            "best_time_df": pd.DataFrame(
                [{"Jam (WIB)": float("nan"), "Median Engagement": 10.0, "Jumlah Post": 1}]
            ),
            "best_day_df": pd.DataFrame(
                [{"Hari": "Senin", "Median Engagement": float("nan"), "Jumlah Post": float("nan")}]
            ),
            "topic_counts_df": pd.DataFrame([{"Topik": "Produk", "Jumlah": float("nan")}]),
            "top_keywords_df": pd.DataFrame([{"Kata Kunci": "linen", "Total": float("nan")}]),
        }

        pptx_bytes = build_pptx_report(analytics_nan, "WS NaN Test", "7 Hari")
        with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as zf:
            self.assertIn("ppt/slides/slide1.xml", zf.namelist())
            for nm in zf.namelist():
                if nm.endswith(".xml") or nm.endswith(".rels"):
                    ET.fromstring(zf.read(nm))

        pdf_bytes = build_pdf_report(analytics_nan, "WS NaN Test", "7 Hari")
        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 2)

    def test_report_exporter_xml_special_chars_control_bytes_and_cmyk_logo(self):
        """R1 Boundary: XML specials (&, <, >, \\x00), long emoji captions, and large CMYK JPEG logo."""
        logo_buf = io.BytesIO()
        Image.new("CMYK", (2400, 1600), (0, 120, 200, 15)).save(logo_buf, format="JPEG")
        caption = "Diskon & Promo <50%> \x00\x07 \"Mantap\" 'banget' 🔥🥳😍 " * 8
        analytics = {
            "has_data": True,
            "kpis": {"total_posts": 1, "total_followers": 0, "avg_engagement_rate": None},
            "top_posts_df": pd.DataFrame([
                {
                    "Akun": "@kafe_&_kopi <1>",
                    "Format": "REEL",
                    "Tanggal Jam (WIB)": "2026-12-08 10:00",
                    "Likes": 100,
                    "Komentar": 5,
                    "Engagement": 105,
                    "Caption": caption,
                }
            ]),
        }
        branding = {
            "agency_name": "Agensi & Mitra <ID> \x00",
            "client_name": "Klien > 1 & Co \x00",
            "primary_color": "not-hex",
            "accent_color": "#0E7490",
            "logo_bytes": logo_buf.getvalue(),
            "footer_text": "Rahasia & Terbatas <2026> \x00",
        }
        pptx_bytes = build_pptx_report(analytics, "WS", "7 Hari", branding=branding)
        with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as zf:
            for nm in zf.namelist():
                if nm.endswith(".xml") or nm.endswith(".rels"):
                    raw = zf.read(nm)
                    self.assertNotIn(b"\x00", raw)
                    ET.fromstring(raw)

        pdf_bytes = build_pdf_report(analytics, "WS", "7 Hari", branding=branding)
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        self.assertEqual(doc.page_count, 7)
        doc.close()

        with self.assertRaises(ValueError):
            validate_logo_bytes(b"corrupt-non-image-bytes")

    def test_kol_quality_youtube_paginated_scrape_timestamps_no_false_burst(self):
        """
        R2 Bug: youtube_agent sets commented_at=utcnow() per comment across continuation pages
        (~3s apart) while video posted_at is days earlier; span_sec >= 2.0 must NOT trigger
        a 100% false-positive synchronized burst.
        """
        posted_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        scrape_dt = datetime.datetime(2026, 12, 8, 12, 0, 0)
        post = SimpleNamespace(
            id=1,
            post_id="YT_PAG1",
            platform="youtube",
            brand_name="yt_creator",
            source_stream_type="account",
            likes_count=300,
            comments_count=20,
            shares_count=0,
            saves_count=0,
            posted_at=posted_dt,
            last_scraped_at=scrape_dt,
        )
        snaps = [
            SimpleNamespace(
                platform="youtube",
                username="yt_creator",
                followers_count=15_000,
                following_count=50,
                captured_at=scrape_dt,
            )
        ]
        # Page 1 comments scraped at scrape_dt, Page 2 comments scraped 3 seconds later
        comment_rows = [
            (
                SimpleNamespace(
                    id=i,
                    post_id=1,
                    author=f"viewer_{i}",
                    text_raw=f"Penjelasan menit ke-{i} tentang bahan linen sangat informatif dan jelas.",
                    is_brand_reply=False,
                    commented_at=scrape_dt + datetime.timedelta(seconds=(0 if i <= 3 else 3)),
                ),
                None,
                post,
            )
            for i in range(1, 7)
        ]

        res = compute_kol_audience_quality([post], comment_rows, snaps)
        det = res["account_details"][0]
        self.assertEqual(det["burst_timing"], "N/A")
        self.assertIsNone(det["synchronized_burst_ratio"])
        self.assertGreaterEqual(det["comment_authenticity_score"], 85)

    def test_negated_custom_positive_lexicon_flips_to_negative(self):
        """
        R3 Bug: Negating a workspace custom_positive_words entry ('tidak oke_banget') must flip
        polarity to negative instead of blindly adding +2.5 positive score and masking it out.
        """
        clf = IntentClassifier()
        res_pos = clf.classify_sentiment(
            "antri_panjang banget tp enak",
            custom_pos_words=["antri_panjang"],
            use_llm=False,
        )
        self.assertEqual(res_pos["label"], "positive")

        res_neg = clf.classify_sentiment(
            "pelayanannya tidak oke_banget",
            custom_pos_words=["oke_banget"],
            use_llm=False,
        )
        self.assertEqual(res_neg["label"], "negative", f"Negated custom_pos_words misclassified: {res_neg}")

    def test_r3_sarcasm_double_negation_concessive_and_llm_fallback(self):
        """R3 Boundary: double negation, concessive contrast, empty/emoji-only, and LLM timeout fallback."""
        clf = IntentClassifier()
        self.assertEqual(clf.classify_sentiment("", use_llm=False)["label"], "neutral")
        self.assertEqual(clf.classify_sentiment("😍😍🔥", use_llm=False)["label"], "positive")
        self.assertEqual(clf.classify_sentiment("😡👎", use_llm=False)["label"], "negative")
        self.assertEqual(clf.classify_sentiment("Nggak jelek kok, malah bagus banget", use_llm=False)["label"], "positive")
        self.assertEqual(clf.classify_sentiment("Bagus sih, cuma sayang pengirimannya lama banget", use_llm=False)["label"], "negative")

        with patch.dict(os.environ, {"SENTIMENT_LLM_ENABLED": "true", "SENTIMENT_LLM_PROVIDER": "openai", "SENTIMENT_LLM_API_KEY": "sk-test"}):
            with patch("src.nlp.classifiers.httpx.post", side_effect=httpx.TimeoutException("timeout")):
                res = clf.classify_sentiment("Bagus banget baru dicuci sobek", use_llm=True)
                self.assertEqual(res["method"], "llm_fallback_local")
                self.assertEqual(res["label"], "negative")

    def test_r4_server_post_failure_inflight_cleanup_and_100_concurrent_mix(self):
        """R4 Boundary: post-failure _INFLIGHT_JOBS cleanup allows retry; 100 parallel requests succeed."""
        eng, _, fake_get_db = _make_memory_session_factory()
        reset_default_session_pool()
        with pub_server._RATE_LOCK:
            pub_server._IP_SCAN_TIMESTAMPS.clear()
        pub_server._QUEUE_MANAGER.reconfigure(max_workers=4, max_queue_size=120, job_timeout_sec=10.0)

        attempts = {"n": 0}

        def _fail_first(db, platform, raw_username, force_refresh=False, use_ai=True, **kwargs):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("Transient scrape error")
            return {"ok": True, "cached": False, "data": {"profile": {"username": raw_username}}}

        try:
            with patch("src.public_web.server.init_db", lambda: None), \
                 patch("src.public_web.server.get_db", fake_get_db), \
                 patch("src.public_web.server.run_public_light_scan", _fail_first):
                client = TestClient(pub_server.app)
                r1 = client.post("/api/scan", json={"platform": "instagram", "username": "retry_target"})
                self.assertEqual(r1.status_code, 400)
                self.assertEqual(len(pub_server._INFLIGHT_JOBS), 0)

                r2 = client.post("/api/scan", json={"platform": "instagram", "username": "retry_target"})
                self.assertEqual(r2.status_code, 200)
                self.assertTrue(r2.json()["ok"])

            # 100 parallel requests (single-flight + distinct + pool stress)
            with pub_server._RATE_LOCK:
                pub_server._IP_SCAN_TIMESTAMPS.clear()
            lock = threading.Lock()
            live = {"n": 0}

            def _ok_scan(db, platform, raw_username, force_refresh=False, use_ai=True, **kwargs):
                clean = raw_username.strip().lstrip("@").lower()
                if clean == "sf_100":
                    time.sleep(0.35)
                else:
                    time.sleep(0.05)
                with lock:
                    live["n"] += 1
                    existing_cache = (
                        db.query(PublicAuditCache)
                        .filter(
                            PublicAuditCache.platform == platform,
                            PublicAuditCache.username == clean,
                        )
                        .first()
                    )
                    if existing_cache is None:
                        db.add(
                            PublicAuditCache(
                                platform=platform,
                                username=clean,
                                payload_json={"profile": {"username": clean}},
                                scanned_at=datetime.datetime.utcnow(),
                                hit_count=1,
                            )
                        )
                        db.commit()
                return {"ok": True, "cached": False, "data": {"profile": {"username": clean}}}

            with patch("src.public_web.server.init_db", lambda: None), \
                 patch("src.public_web.server.get_db", fake_get_db), \
                 patch.object(pub_server, "_RATE_MAX_LIVE_SCANS", 20), \
                 patch("src.public_web.server.run_public_light_scan", _ok_scan):
                client = TestClient(pub_server.app)
                targets = ["sf_100"] * 95 + [f"dist_{i}" for i in range(5)]
                with concurrent.futures.ThreadPoolExecutor(max_workers=100) as pool:
                    futs = [pool.submit(lambda u: client.post("/api/scan", json={"platform": "instagram", "username": u}).status_code, u) for u in targets]
                    codes = [f.result(timeout=20) for f in futs]
                self.assertEqual(len(codes), 100)
                self.assertTrue(all(c == 200 for c in codes), f"Unexpected codes: {set(codes)}")
                self.assertLessEqual(live["n"], 10)
                self.assertEqual(len(pub_server._INFLIGHT_JOBS), 0)
        finally:
            pub_server._QUEUE_MANAGER.reconfigure(max_workers=4, max_queue_size=120, job_timeout_sec=60.0)
            with pub_server._RATE_LOCK:
                pub_server._IP_SCAN_TIMESTAMPS.clear()
            reset_default_session_pool()
            eng.dispose()

    def test_r4_session_pool_threads_and_scheduler_overlap_guard(self):
        """R4 Boundary: concurrent SessionProxyPool cooldown/recovery & overlapping scheduler run guard."""
        with tempfile.TemporaryDirectory() as td:
            pool = SessionProxyPool(
                proxy_urls=["http://p1:80", "http://p2:80"],
                cookies_dir=Path(td) / "c",
                pool_dir=Path(td) / "p",
                cooldown_base_sec=30.0,
            )
            errs = []

            def _worker():
                try:
                    for i in range(40):
                        sl = pool.acquire_slot("instagram")
                        pool.report_slot_result(sl, "rate_limited" if i % 5 == 0 else "ok")
                except Exception as exc:
                    errs.append(exc)

            threads = [threading.Thread(target=_worker) for _ in range(16)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errs, [])

        eng, SessionMem, fake_get_db = _make_memory_session_factory()
        try:
            with fake_get_db() as db:
                ws = Workspace(workspace_id="ws_ov_guard", name="Overlap Guard", domain_type="fnb_retail")
                db.add(ws)
                db.flush()
                db.add(MonitoredObject(workspace_id=ws.id, platform="instagram", stream_type="account", username="acc_ov", brand_type="own", is_active=True))
                db.commit()
                update_schedule_config(db, ws.id, enabled=True, interval_hours=24, platforms=["instagram"])

            started_ev = threading.Event()
            release_ev = threading.Event()

            class _SlowAgent:
                def ingest_account_to_db(self, db, workspace_id, target_account, **kwargs):
                    started_ev.set()
                    release_ev.wait(timeout=3.0)
                    return {"profile_saved": False, "posts_added": 0, "posts_updated": 0, "comments_added": 0}

            out1 = {}

            def _r1():
                out1["res"] = run_workspace_ingestion_job("ws_ov_guard", trigger_type="manual", session_factory=SessionMem, agent_overrides={"instagram": _SlowAgent()})

            th = threading.Thread(target=_r1)
            th.start()
            started_ev.wait(timeout=2.0)
            r2 = run_workspace_ingestion_job("ws_ov_guard", trigger_type="manual", session_factory=SessionMem, agent_overrides={"instagram": _SlowAgent()})
            release_ev.set()
            th.join(timeout=5.0)
            self.assertEqual(r2["status"], "SKIPPED")
            self.assertEqual(out1["res"]["status"], "SUCCESS")
        finally:
            eng.dispose()

    def test_r5_r6_edge_urls_block_fixtures_and_zero_dummy_guards(self):
        """R5-R6 Boundary: edge OA URLs without scheme, block fixtures, and 0 fabricated DB rows."""
        self.assertEqual(normalize_oa_content("account", "linkedin.com/in/budi-santoso", "linkedin")[0], "budi-santoso")
        self.assertEqual(normalize_oa_content("account", "linkedin.com/company/pt-maju", "linkedin")[0], "pt-maju")
        self.assertEqual(normalize_oa_content("account", "shopee.co.id/tokobaju", "shopee")[0], "tokobaju")
        self.assertEqual(normalize_oa_content("account", "twitter.com/brandkita", "x")[0], "brandkita")

        exp = expand_multiplatform_inputs(
            "linkedin.com/in/budi-santoso, shopee.co.id/tokobaju, twitter.com/brandkita",
            selected_platforms=["instagram"],
        )
        self.assertEqual({(x["platform"], x["username"]) for x in exp}, {("linkedin", "budi-santoso"), ("shopee", "tokobaju"), ("x", "brandkita")})

        self.assertEqual(_detect_fb_block("https://www.facebook.com/login", "You must log in to continue")[0], "login_required")
        self.assertEqual(_detect_x_block("https://x.com/i/flow/login", "Sign in to X")[0], "login_required")
        self.assertEqual(_detect_threads_block("https://www.threads.net/login", "Log in to Threads")[0], "login_required")
        self.assertEqual(_detect_linkedin_block("https://www.linkedin.com/authwall", "Join LinkedIn")[0], "login_required")
        self.assertEqual(_detect_shopee_block("https://shopee.co.id/verify/captcha", "Geser untuk verifikasi")[0], "captcha_required")
        self.assertIsNone(_normalize_shopee_product({"title": "[GAGAL AMBIL DATA SHOPEE] X", "price_text": "Rp 50.000"}, "x"))

        eng, _, fake_get_db = _make_memory_session_factory()
        try:
            with fake_get_db() as db:
                ws = Workspace(workspace_id="ws_zd_edge", name="ZD Edge")
                db.add(ws)
                db.commit()

                for AgentCls, scrape_attr in [
                    (FacebookIngestionAgent, "scrape_facebook_playwright"),
                    (XIngestionAgent, "scrape_x_playwright"),
                    (ThreadsIngestionAgent, "scrape_threads_playwright"),
                    (LinkedInIngestionAgent, "scrape_linkedin_playwright"),
                    (ShopeeIngestionAgent, "scrape_shopee_playwright"),
                ]:
                    ag = AgentCls({"headless": True})

                    async def _blocked(*a, _ag=ag, **kw):
                        _ag.last_profile_data = None
                        _ag.last_run_status = {"account": "target", "status": "login_required", "message": "Login gate terdeteksi"}
                        return []

                    with patch.object(ag, scrape_attr, _blocked):
                        res = ag.ingest_account_to_db(db=db, workspace_id="ws_zd_edge", target_account="target")
                    self.assertEqual(res["posts_added"], 0)
                    self.assertEqual(res["comments_added"], 0)
                    self.assertFalse(res["profile_saved"])
                    self.assertEqual(res["status_info"]["status"], "login_required")

                mkt_empty = compute_marketplace_trends(db, ws.id)
                self.assertFalse(mkt_empty["has_data"])
                self.assertIsNone(mkt_empty["kpis"]["total_sold"])
        finally:
            eng.dispose()


if __name__ == "__main__":
    unittest.main()
