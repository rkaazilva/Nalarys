"""
Milestone 6 End-to-End Integration & Regression Test Suite.
Uses strictly isolated sqlite:///:memory: (StaticPool) — never touches live social_intelligence.db.
"""

import datetime
import io
import os
import py_compile
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch
import xml.etree.ElementTree as ET

import pymupdf as fitz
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
    Workspace,
)
from src.engine.report_exporter import (
    build_pdf_report,
    build_pptx_report,
    validate_branding,
)
from src.engine.social_analytics import (
    backfill_missing_sentiments,
    build_markdown_report,
    compute_workspace_analytics,
    recalculate_workspace_sentiments,
    resolve_post_url,
    set_manual_comment_sentiment,
)
from src.nlp.sentiment_eval import evaluate_workspace_manual_sentiment
import scripts.run_ingestion_cron as cron_mod


def _make_memory_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
    return engine, SessionLocal


def _make_test_logo_png() -> bytes:
    img = Image.new("RGBA", (120, 48), (14, 116, 144, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestE2EExpansionIntegration(unittest.TestCase):
    def setUp(self):
        self.engine, self.SessionLocal = _make_memory_db()
        self.db = self.SessionLocal()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _seed_full_workspace(self) -> Workspace:
        ws = Workspace(
            workspace_id="ws_e2e_prod",
            name="Linen Studio Nusantara",
            domain_type="fashion_konveksi",
        )
        self.db.add(ws)
        self.db.commit()
        self.db.refresh(ws)

        now = datetime.datetime(2026, 12, 8, 5, 0, 0)

        # Snapshots for IG own & FB competitor; Shopee & ONM intentionally have no snapshots
        self.db.add_all([
            ProfileSnapshot(
                workspace_id=ws.id,
                platform="instagram",
                username="linenstudio",
                brand_type="own",
                full_name="Linen Studio",
                bio_text="Baju Linen Premium Indonesia\nOrder WA: +62811223344\nBuka 09.00-21.00 #linenstudio",
                followers_count=15000,
                following_count=420,
                posts_count=120,
                captured_at=now - datetime.timedelta(days=2),
            ),
            ProfileSnapshot(
                workspace_id=ws.id,
                platform="instagram",
                username="linenstudio",
                brand_type="own",
                full_name="Linen Studio",
                bio_text="Baju Linen Premium Indonesia\nOrder WA: +62811223344\nBuka 09.00-21.00 #linenstudio",
                followers_count=15450,
                following_count=420,
                posts_count=123,
                captured_at=now,
            ),
            ProfileSnapshot(
                workspace_id=ws.id,
                platform="facebook",
                username="competitorfb",
                brand_type="competitor",
                followers_count=8000,
                following_count=100,
                captured_at=now,
            ),
        ])

        # Multi-platform posts (IG, FB, X, Threads, LinkedIn, Shopee PRODUCT)
        p_ig1 = Post(
            workspace_id=ws.id,
            post_id="IG_L101",
            platform="instagram",
            brand_name="linenstudio",
            author_username="linenstudio",
            brand_type="own",
            source_stream_type="account",
            post_type="reel",
            post_url="https://www.instagram.com/reel/L101/",
            content_text="Koleksi kemeja linen adem untuk kerja harian! #linenstudio #ootd",
            hashtags=["#linenstudio", "#ootd"],
            mentions=[],
            likes_count=420,
            comments_count=22,
            views_count=6500,
            posted_at=now - datetime.timedelta(days=3),
        )
        p_ig2 = Post(
            workspace_id=ws.id,
            post_id="IG_L102",
            platform="instagram",
            brand_name="linenstudio",
            author_username="linenstudio",
            brand_type="own",
            source_stream_type="account",
            post_type="post",
            post_url="https://www.instagram.com/p/L102/",
            content_text="Tips merawat bahan linen agar tetap awet dan rapi.",
            hashtags=["#linenstudio"],
            mentions=[],
            likes_count=260,
            comments_count=14,
            views_count=0,
            posted_at=now - datetime.timedelta(days=2),
        )
        p_ig3 = Post(
            workspace_id=ws.id,
            post_id="IG_L103",
            platform="instagram",
            brand_name="linenstudio",
            author_username="linenstudio",
            brand_type="own",
            source_stream_type="account",
            post_type="carousel",
            post_url="https://www.instagram.com/p/L103/",
            content_text="Restock warna earth tone size S sampai XXL!",
            hashtags=["#linenstudio"],
            mentions=[],
            likes_count=310,
            comments_count=18,
            views_count=0,
            posted_at=now - datetime.timedelta(days=1),
        )
        # FB with no explicit post_url & non-numeric id -> must NOT fabricate IG URL
        p_fb = Post(
            workspace_id=ws.id,
            post_id="FB_pfbid099abc",
            platform="facebook",
            brand_name="competitorfb",
            author_username="competitorfb",
            brand_type="competitor",
            source_stream_type="account",
            post_type="post",
            post_url=None,
            content_text="Promo weekend diskon baju katun!",
            hashtags=["#promo"],
            mentions=[],
            likes_count=90,
            comments_count=6,
            posted_at=now - datetime.timedelta(days=1),
        )
        # X post with numeric id & no explicit post_url -> constructs https://x.com/.../status/...
        p_x = Post(
            workspace_id=ws.id,
            post_id="X_188811223344",
            platform="x",
            brand_name="brandx",
            author_username="brandx",
            brand_type="competitor",
            source_stream_type="account",
            post_type="post",
            post_url=None,
            content_text="Thread bahan linen lokal yang nyaman dipakai seharian.",
            hashtags=["#linen"],
            mentions=[],
            likes_count=45,
            comments_count=4,
            posted_at=now - datetime.timedelta(hours=18),
        )
        # Threads & LinkedIn posts
        p_th = Post(
            workspace_id=ws.id,
            post_id="TH_C9xYzAb12",
            platform="threads",
            brand_name="linenstudio",
            author_username="linenstudio",
            brand_type="own",
            source_stream_type="account",
            post_type="post",
            post_url=None,
            content_text="Menurut kalian warna sage atau ivory lebih cocok untuk acara santai?",
            hashtags=[],
            mentions=[],
            likes_count=55,
            comments_count=8,
            posted_at=now - datetime.timedelta(hours=12),
        )
        p_li = Post(
            workspace_id=ws.id,
            post_id="LI_726000112233",
            platform="linkedin",
            brand_name="linenstudio",
            author_username="linenstudio",
            brand_type="own",
            source_stream_type="account",
            post_type="post",
            post_url=None,
            content_text="Behind the scenes produksi konveksi lokal berstandar ekspor.",
            hashtags=[],
            mentions=[],
            likes_count=120,
            comments_count=5,
            posted_at=now - datetime.timedelta(hours=8),
        )
        # Shopee marketplace PRODUCT posts (no explicit post_url on one to test zero fake IG link)
        p_sp1 = Post(
            workspace_id=ws.id,
            post_id="SP_1001",
            platform="shopee",
            brand_name="baju linen",
            brand_type="competitor",
            source_stream_type="keyword",
            post_type="product",
            post_url="https://shopee.co.id/Kemeja-Linen-Oversize-i.11.1001",
            content_text="Kemeja Linen Oversize Wanita Premium",
            price_mentioned=125000.0,
            sold_count=1100,
            rating_score=4.9,
            likes_count=500,
            comments_count=85,
            posted_at=now - datetime.timedelta(hours=6),
        )
        p_sp2 = Post(
            workspace_id=ws.id,
            post_id="SP_1002",
            platform="shopee",
            brand_name="baju linen",
            brand_type="competitor",
            source_stream_type="keyword",
            post_type="product",
            post_url=None,
            content_text="Blouse Linen Kerah Shanghai",
            price_mentioned=95000.0,
            sold_count=400,
            rating_score=4.7,
            likes_count=180,
            comments_count=30,
            posted_at=now - datetime.timedelta(hours=4),
        )

        self.db.add_all([p_ig1, p_ig2, p_ig3, p_fb, p_x, p_th, p_li, p_sp1, p_sp2])
        self.db.commit()
        for p in (p_ig1, p_ig2, p_ig3, p_fb, p_x, p_th, p_li, p_sp1, p_sp2):
            self.db.refresh(p)

        # Pod/arisan comments across p_ig1, p_ig2, p_ig3 + genuine comments + sarcasm + Shopee buyer review
        pod_handles = ["pod_alpha", "pod_beta", "pod_gamma"]
        pod_phrases = ["keren kak", "mantap kak", "cakep"]
        comments_to_add = []
        cid = 1
        for p_idx, post_obj in enumerate([p_ig1, p_ig2, p_ig3]):
            base_t = post_obj.posted_at + datetime.timedelta(minutes=2)
            for h_idx, handle in enumerate(pod_handles):
                comments_to_add.append(
                    Comment(
                        workspace_id=ws.id,
                        post_id=post_obj.id,
                        comment_id=f"C_POD_{cid}",
                        author=handle,
                        text_raw=pod_phrases[(p_idx + h_idx) % len(pod_phrases)],
                        text_clean=pod_phrases[(p_idx + h_idx) % len(pod_phrases)],
                        is_brand_reply=False,
                        commented_at=base_t + datetime.timedelta(seconds=15 * h_idx),
                    )
                )
                cid += 1

        # Add genuine & sarcastic & buyer comments
        c_sarc = Comment(
            workspace_id=ws.id,
            post_id=p_ig1.id,
            comment_id="C_SARC_1",
            author="pembeli_jujur",
            text_raw="Bagus banget bahannya, baru dicuci langsung sobek semua 😒",
            text_clean="bagus banget bahannya baru dicuci langsung sobek semua",
            is_brand_reply=False,
            commented_at=now - datetime.timedelta(days=2, hours=20),
        )
        c_gen = Comment(
            workspace_id=ws.id,
            post_id=p_ig1.id,
            comment_id="C_GEN_1",
            author="rachel_real",
            text_raw="Kak harga size XL berapa dan pengirimannya dari mana?",
            text_clean="kak harga size xl berapa dan pengirimannya dari mana",
            is_brand_reply=False,
            commented_at=now - datetime.timedelta(days=2, hours=18),
        )
        c_sp_rev = Comment(
            workspace_id=ws.id,
            post_id=p_sp1.id,
            comment_id="C_SP_1",
            author="buyer_shopee",
            text_raw="Bahannya agak tipis nerawang tapi jahitannya lumayan rapi, pengiriman lama.",
            text_clean="bahan tipis nerawang jahitan rapi pengiriman lama",
            is_brand_reply=False,
            commented_at=now - datetime.timedelta(hours=3),
        )
        self.db.add_all(comments_to_add + [c_sarc, c_gen, c_sp_rev])
        self.db.commit()
        self.db.refresh(c_sarc)
        self.db.refresh(c_gen)
        self.db.refresh(c_sp_rev)

        # Pre-seed manual sentiment on c_sarc and auto sentiment on c_gen
        self.db.add(
            CommentAnalysis(
                workspace_id=ws.id,
                comment_id=c_sarc.id,
                sentiment="negative",
                predicted_sentiment="negative",
                topic="Keluhan & Risiko",
                is_manual_sentiment=True,
            )
        )
        self.db.add(
            CommentAnalysis(
                workspace_id=ws.id,
                comment_id=c_gen.id,
                sentiment="neutral",
                predicted_sentiment=None,
                topic="Harga & Promo",
                is_manual_sentiment=False,
            )
        )
        self.db.commit()

        return ws

    def test_e2e_analytics_kol_marketplace_urls_and_exports(self):
        ws = self._seed_full_workspace()

        # 1. Test set_manual_comment_sentiment snapshots predicted_sentiment before overwriting
        c_gen = self.db.query(Comment).filter(Comment.comment_id == "C_GEN_1").first()
        ok_set = set_manual_comment_sentiment(self.db, ws.id, c_gen.id, "positive")
        self.assertTrue(ok_set)
        ca_gen = self.db.query(CommentAnalysis).filter(CommentAnalysis.comment_id == c_gen.id).first()
        self.assertTrue(ca_gen.is_manual_sentiment)
        self.assertEqual(ca_gen.sentiment, "positive")
        self.assertEqual(ca_gen.predicted_sentiment, "neutral")

        # 2. Run compute_workspace_analytics (triggers backfill_missing_sentiments too)
        analytics = compute_workspace_analytics(self.db, ws.id)
        self.assertTrue(analytics["has_data"])
        self.assertIn("kol_quality", analytics)
        self.assertIn("marketplace_trends", analytics)

        # Verify KOL quality detected pod suspects
        kol = analytics["kol_quality"]
        self.assertTrue(kol["has_data"])
        self.assertFalse(kol["accounts_df"].empty)
        self.assertFalse(kol["pod_suspects_df"].empty)
        suspect_handles = set(kol["pod_suspects_df"]["Akun Komentator"].tolist())
        self.assertTrue(any("pod_alpha" in h for h in suspect_handles))

        # Verify Marketplace trends aggregated Shopee products
        mkt = analytics["marketplace_trends"]
        self.assertTrue(mkt["has_data"])
        self.assertEqual(mkt["kpis"]["total_products"], 2)
        self.assertEqual(mkt["kpis"]["total_sold"], 1500)
        self.assertEqual(mkt["kpis"]["avg_price"], 110000.0)
        self.assertFalse(mkt["trending_products_df"].empty)
        self.assertFalse(mkt["buyer_pain_points_df"].empty)

        # Verify Shopee excluded from missing_followers_accounts, while X/Threads/LinkedIn without snapshots are listed
        missing_f = analytics["brand_vs_competitor"]["missing_followers_accounts"]
        self.assertNotIn("@baju linen", missing_f)
        self.assertIn("@brandx", missing_f)

        # Verify PRODUCT format filter
        an_prod = compute_workspace_analytics(self.db, ws.id, format_filter="PRODUCT")
        self.assertTrue(an_prod["has_data"])
        self.assertEqual(an_prod["kpis"]["total_posts"], 2)

        # Verify ownership_filter="Brand Sendiri" excludes competitor Shopee posts from marketplace_trends
        an_own = compute_workspace_analytics(self.db, ws.id, ownership_filter="Brand Sendiri")
        self.assertTrue(an_own["has_data"])
        self.assertFalse(an_own["marketplace_trends"]["has_data"])
        self.assertEqual(an_own["marketplace_trends"]["kpis"]["total_products"], 0)

        # Verify per-platform URL fallbacks (NEVER fake instagram.com/p/... for Shopee/FB/X/Threads/LinkedIn/ONM)
        self.assertIsNone(resolve_post_url("shopee", "SP_1002", "baju linen", "product", None))
        self.assertIsNone(resolve_post_url("facebook", "FB_pfbid099abc", "competitorfb", "post", None))
        self.assertIsNone(resolve_post_url("onm", "ONM_123", "kopi", "article", None))
        self.assertEqual(
            resolve_post_url("x", "X_188811223344", "brandx", "post", None),
            "https://x.com/brandx/status/188811223344",
        )
        self.assertEqual(
            resolve_post_url("threads", "TH_C9xYzAb12", "linenstudio", "post", None),
            "https://www.threads.net/@linenstudio/post/C9xYzAb12",
        )
        self.assertEqual(
            resolve_post_url("linkedin", "LI_726000112233", "linenstudio", "post", None),
            "https://www.linkedin.com/feed/update/urn:li:activity:726000112233/",
        )

        # Verify recalculate preserves manual overrides & populates predicted_sentiment on auto rows
        recalc_cnt = recalculate_workspace_sentiments(self.db, ws.id, overwrite_manual=False)
        self.assertGreater(recalc_cnt, 0)
        self.db.refresh(ca_gen)
        self.assertEqual(ca_gen.sentiment, "positive")
        self.assertTrue(ca_gen.is_manual_sentiment)

        c_sp = self.db.query(Comment).filter(Comment.comment_id == "C_SP_1").first()
        ca_sp = self.db.query(CommentAnalysis).filter(CommentAnalysis.comment_id == c_sp.id).first()
        self.assertIsNotNone(ca_sp.predicted_sentiment)

        # 3. Sentiment evaluation against manual ground truth
        eval_res = evaluate_workspace_manual_sentiment(self.db, ws.id, use_llm=False)
        self.assertTrue(eval_res["has_samples"])
        self.assertEqual(eval_res["total_manual_samples"], 2)
        self.assertIsNotNone(eval_res["accuracy_pct"])
        self.assertEqual(eval_res["confusion_matrix_df"].shape, (3, 3))
        self.assertGreaterEqual(eval_res["sarcasm_flagged_count"], 1)

        # 4. Markdown report includes KOL Quality & Marketplace Trends
        md_rep = build_markdown_report(analytics, ws.name, "Semua Waktu")
        self.assertIn("Kualitas Audiens & Deteksi Fake Engagement (KOL)", md_rep)
        self.assertIn("Tren Produk Marketplace (Shopee)", md_rep)
        self.assertIn("Kemeja Linen Oversize", md_rep)

        # 5. White-label .pptx & .pdf exports on full analytics output + logo
        branding = validate_branding({
            "agency_name": "Nusantara Social Agency",
            "client_name": "Linen Studio Client",
            "primary_color": "#0B2230",
            "accent_color": "#0E7490",
            "logo_bytes": _make_test_logo_png(),
            "footer_text": "Laporan Resmi Klien",
        })
        pptx_bytes = build_pptx_report(analytics, ws.name, "Semua Waktu", branding=branding)
        pdf_bytes = build_pdf_report(analytics, ws.name, "Semua Waktu", branding=branding)

        with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as zf:
            names = zf.namelist()
            self.assertIn("ppt/presentation.xml", names)
            self.assertIn("ppt/slides/slide1.xml", names)
            self.assertTrue(any(n.startswith("ppt/media/") for n in names))
            slide1_root = ET.fromstring(zf.read("ppt/slides/slide1.xml"))
            slide1_txt = "".join(slide1_root.itertext())
            self.assertIn("Nusantara Social Agency", slide1_txt)
            self.assertIn("Linen Studio Client", slide1_txt)

        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 6)
        pdf_txt = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertIn("Nusantara Social Agency", pdf_txt)
        self.assertIn("Linen Studio Client", pdf_txt)
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        self.assertEqual(doc.page_count, len(reader.pages))
        doc.close()

        # 6. Empty branch safety (has_data=False -> no dummy numbers)
        empty_an = compute_workspace_analytics(self.db, ws.id, platform_filter="youtube")
        self.assertFalse(empty_an["has_data"])
        self.assertIn("kol_quality", empty_an)
        self.assertIn("marketplace_trends", empty_an)
        empty_pptx = build_pptx_report(empty_an, ws.name, "YouTube", branding=branding)
        empty_pdf = build_pdf_report(empty_an, ws.name, "YouTube", branding=branding)
        self.assertGreater(len(empty_pptx), 1000)
        self.assertGreater(len(empty_pdf), 1000)

    def test_cron_supports_all_9_platforms(self):
        expected = {
            "instagram", "tiktok", "youtube", "onm",
            "facebook", "x", "threads", "linkedin", "shopee", "gmaps",
        }
        self.assertEqual(set(cron_mod.ALL_CRON_PLATFORMS), expected)
        agents = cron_mod.build_cron_agents_map()
        self.assertEqual(set(agents.keys()), expected)

        ws = Workspace(workspace_id="ws_cron_9", name="Cron 9", domain_type="fnb_retail")
        self.db.add(ws)
        self.db.commit()
        self.db.refresh(ws)

        for plat in expected:
            self.db.add(MonitoredObject(
                workspace_id=ws.id,
                platform=plat,
                stream_type="keyword" if plat in ("onm", "shopee") else "account",
                username=f"target_{plat}",
                brand_type="own",
                is_active=True,
            ))
        self.db.commit()

        called_plats = []

        def _make_fake_agent(plat_name):
            mock_ag = MagicMock()

            def _ingest(**kwargs):
                called_plats.append(plat_name)
                return {"posts_added": 1, "posts_updated": 0, "comments_added": 0}

            mock_ag.ingest_account_to_db.side_effect = _ingest
            return mock_ag

        fake_map = {p: _make_fake_agent(p) for p in expected}
        with patch.object(cron_mod, "build_cron_agents_map", return_value=fake_map):
            cron_mod.run_cron_for_workspace(self.db, ws, days=7, platforms=list(expected))

        self.assertEqual(set(called_plats), expected)

    def test_dashboard_app_compiles_and_wires_all_features(self):
        app_path = BASE_DIR / "src" / "dashboard" / "app.py"
        py_compile.compile(str(app_path), doraise=True)
        src_text = app_path.read_text(encoding="utf-8")

        required_symbols = [
            "ensure_background_scheduler_started",
            "Auto-Scheduler & Snapshot Harian",
            "get_default_session_pool",
            "Kualitas Audiens & Deteksi Fake Engagement (KOL)",
            "Tren Produk Marketplace (Shopee)",
            "Marketplace Trends",
            "Evaluasi Akurasi Sentimen vs Koreksi Manual",
            "Export White-Label Client Deck (.pptx & .pdf)",
            "build_pptx_report",
            "build_pdf_report",
            "resolve_post_url",
            '"PRODUCT"',
            '"facebook"',
            '"x"',
            '"threads"',
            '"linkedin"',
            '"shopee"',
        ]
        for sym in required_symbols:
            self.assertIn(sym, src_text, f"Missing expected integration symbol in app.py: {sym}")

        # Verify conftest.py exists and enforces R6 Zero-Dummy isolation
        conftest_path = BASE_DIR / "tests" / "conftest.py"
        self.assertTrue(conftest_path.is_file())
        py_compile.compile(str(conftest_path), doraise=True)
        conftest_txt = conftest_path.read_text(encoding="utf-8")
        self.assertIn("test_tahap1_ingestion.py", conftest_txt)
        self.assertIn("pytest_configure", conftest_txt)


if __name__ == "__main__":
    unittest.main()
