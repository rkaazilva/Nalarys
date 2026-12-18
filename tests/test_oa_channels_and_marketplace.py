"""
Unit & Integration Tests for Milestone 5:
- OA Channel Expansion (Facebook, X, Threads, LinkedIn) & Shopee Marketplace Trends
- Pure parsers, block/login/authwall gate compliance (Zero-Dummy Policy)
- SessionProxyPool integration across all 5 agents
- oa_manager 9-platform normalization, alias resolution, multiplatform expansion, Excel roundtrip
- compute_marketplace_trends on populated & empty isolated SQLite in-memory DB
"""

import datetime
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import openpyxl
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BASE_DIR = Path(__file__).resolve().parent.parent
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
from src.engine.marketplace_trends import compute_marketplace_trends
from src.ingestion.agents import (
    FacebookIngestionAgent,
    LinkedInIngestionAgent,
    ShopeeIngestionAgent,
    ThreadsIngestionAgent,
    XIngestionAgent,
)
from src.ingestion.agents.fb_agent import (
    _detect_fb_block,
    _extract_fb_posts,
    _parse_fb_profile,
)
from src.ingestion.agents.linkedin_agent import (
    _detect_linkedin_block,
    _extract_linkedin_posts,
    _parse_linkedin_profile,
)
from src.ingestion.agents.shopee_agent import (
    _detect_shopee_block,
    _normalize_shopee_product,
    _parse_shopee_price,
    _parse_shopee_sold_count,
)
from src.ingestion.agents.threads_agent import (
    _detect_threads_block,
    _extract_threads_posts,
    _parse_threads_profile,
)
from src.ingestion.agents.x_agent import (
    _detect_x_block,
    _extract_x_posts,
    _parse_x_profile,
)
from src.ingestion.oa_manager import (
    OA_COLUMNS,
    SUPPORTED_PLATFORMS,
    expand_multiplatform_inputs,
    export_oa_excel_bytes,
    normalize_oa_content,
    normalize_platform_name,
    parse_oa_excel,
)
from src.ingestion.session_pool import SessionProxyPool


def _close_coro_and_return(val):
    def _runner(coro):
        try:
            coro.close()
        except Exception:
            pass
        return val
    return _runner


def _make_memory_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine)
    return SessionLocal(), engine


class TestOAChannelsAndMarketplace(unittest.TestCase):
    def test_oa_manager_9_platforms_urls_aliases_and_roundtrip(self):
        self.assertEqual(len(SUPPORTED_PLATFORMS), 10)
        self.assertEqual(normalize_platform_name("Google Maps"), "gmaps")
        self.assertEqual(normalize_platform_name("Twitter"), "x")
        self.assertEqual(normalize_platform_name("X (Twitter)"), "x")
        self.assertEqual(normalize_platform_name("FB"), "facebook")
        self.assertEqual(normalize_platform_name("Linked In"), "linkedin")
        self.assertEqual(normalize_platform_name("Shopee.co.id"), "shopee")

        # URL extraction with & without https://
        self.assertEqual(
            normalize_oa_content("account", "https://www.linkedin.com/in/budi-santoso/", "linkedin")[0],
            "budi-santoso",
        )
        self.assertEqual(
            normalize_oa_content("account", "linkedin.com/company/maja-koffie/posts/", "linkedin")[0],
            "maja-koffie",
        )
        self.assertEqual(
            normalize_oa_content("account", "x.com/majakoffie", "x")[0],
            "majakoffie",
        )
        self.assertEqual(
            normalize_oa_content("account", "https://twitter.com/@kopihits", "x")[0],
            "kopihits",
        )
        self.assertEqual(
            normalize_oa_content("account", "threads.net/@majakoffie", "threads")[0],
            "majakoffie",
        )
        self.assertEqual(
            normalize_oa_content("account", "https://www.threads.com/@kopikita", "threads")[0],
            "kopikita",
        )
        self.assertEqual(
            normalize_oa_content("account", "fb.com/majakoffie.id/", "facebook")[0],
            "majakoffie.id",
        )
        self.assertEqual(
            normalize_oa_content("account", "https://www.facebook.com/profile.php?id=10008899", "facebook")[0],
            "10008899",
        )
        self.assertEqual(
            normalize_oa_content("account", "shopee.co.id/linenstore.id", "shopee")[0],
            "linenstore.id",
        )

        # Multi-platform expansion across prefixes & URLs
        expanded = expand_multiplatform_inputs(
            "majakoffie, fb:maja_fb, x:maja_x, threads:maja_th, linkedin.com/in/ceo-maja, shopee:baju linen",
            selected_platforms=["instagram", "facebook", "x", "threads", "linkedin"],
            explicit_stream_type="account",
        )
        triples = {(it["platform"], it["stream_type"], it["username"]) for it in expanded}
        self.assertIn(("instagram", "account", "majakoffie"), triples)
        self.assertIn(("facebook", "account", "majakoffie"), triples)
        self.assertIn(("x", "account", "majakoffie"), triples)
        self.assertIn(("threads", "account", "majakoffie"), triples)
        self.assertIn(("linkedin", "account", "majakoffie"), triples)
        self.assertIn(("facebook", "account", "maja_fb"), triples)
        self.assertIn(("x", "account", "maja_x"), triples)
        self.assertIn(("threads", "account", "maja_th"), triples)
        self.assertIn(("linkedin", "account", "ceo-maja"), triples)
        self.assertIn(("shopee", "keyword", "baju linen"), triples)

        # Alias normalization BEFORE allowed_platforms filtering in parse_oa_excel
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(OA_COLUMNS)
        ws.append(["Brand Utama", "account", "Twitter", "https://twitter.com/brand_x", "", "", "Asia/Jakarta", "id", ""])
        ws.append(["Brand Utama", "account", "X (Twitter)", "x.com/brand_x2", "", "", "Asia/Jakarta", "id", ""])
        ws.append(["Kompetitor", "account", "FB", "fb.com/brand_fb", "", "", "Asia/Jakarta", "id", ""])
        ws.append(["Kompetitor", "keyword", "Shopee", '"baju linen"', "linen", "loker", "Asia/Jakarta", "id", ""])
        import io
        buf = io.BytesIO()
        wb.save(buf)
        parsed_x_fb = parse_oa_excel(buf.getvalue(), platform_filter=["x", "facebook", "shopee"])
        self.assertEqual(len(parsed_x_fb), 4)
        self.assertEqual([r["platform"] for r in parsed_x_fb], ["x", "x", "facebook", "shopee"])

        # Full 9-platform Excel export -> parse roundtrip
        all_objs = [
            SimpleNamespace(stream_type="account", username="maja_ig", content_value=None, brand_type="own", group_name="Brand Utama", platform="instagram", include_keywords=None, exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="account", username="maja_tt", content_value=None, brand_type="own", group_name="Brand Utama", platform="tiktok", include_keywords=None, exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="account", username="maja_yt", content_value=None, brand_type="own", group_name="Brand Utama", platform="youtube", include_keywords=None, exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="keyword", username="maja koffie", content_value='"maja koffie"', brand_type="own", group_name="Brand Utama", platform="onm", include_keywords="kopi", exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="account", username="maja_fb", content_value=None, brand_type="own", group_name="Brand Utama", platform="facebook", include_keywords=None, exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="account", username="maja_x", content_value=None, brand_type="own", group_name="Brand Utama", platform="x", include_keywords=None, exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="account", username="maja_th", content_value=None, brand_type="own", group_name="Brand Utama", platform="threads", include_keywords=None, exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="account", username="maja_li", content_value="https://www.linkedin.com/company/maja-li/", brand_type="own", group_name="Brand Utama", platform="linkedin", include_keywords=None, exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="keyword", username="baju linen", content_value='"baju linen"', brand_type="competitor", group_name="Marketplace", platform="shopee", include_keywords="linen", exclude_keywords="loker", note=None),
            SimpleNamespace(stream_type="account", username="Maja Koffie", content_value="Maja Koffie", brand_type="own", group_name="Brand Utama", platform="gmaps", include_keywords=None, exclude_keywords=None, note=None),
        ]
        xlsx_10 = export_oa_excel_bytes(all_objs)
        parsed_10 = parse_oa_excel(xlsx_10, platform_filter=list(SUPPORTED_PLATFORMS))
        self.assertEqual(len(parsed_10), 10)
        self.assertEqual({r["platform"] for r in parsed_10}, set(SUPPORTED_PLATFORMS))

    def test_fb_parsers_block_detection_and_zero_dummy_ingest(self):
        # 1. Block detection
        blk_login = _detect_fb_block("https://www.facebook.com/login/?next=...", "Masuk untuk melanjutkan")
        self.assertIsNotNone(blk_login)
        self.assertEqual(blk_login[0], "login_required")

        blk_cap = _detect_fb_block("https://www.facebook.com/checkpoint/", "Security Check required")
        self.assertIsNotNone(blk_cap)
        self.assertEqual(blk_cap[0], "login_required")

        # 2. Profile & Post parsing + OA filtering
        prof = _parse_fb_profile(
            {
                "og_title": "Maja Koffie | Facebook",
                "og_desc": "Specialty coffee in Bandung",
                "header_text": "Maja Koffie\n12,5 rb pengikut\n450 mengikuti",
            },
            "majakoffie",
            "https://www.facebook.com/majakoffie/",
        )
        self.assertIsNotNone(prof)
        self.assertEqual(prof["followers_count"], 12500)
        self.assertEqual(prof["following_count"], 450)

        posts, rej = _extract_fb_posts(
            [
                {
                    "post_id": "101",
                    "post_url": "https://www.facebook.com/majakoffie/posts/101",
                    "content_text": "Promo kopi linen batch baru #kopi",
                    "timestamp": "2026-11-25T09:00:00Z",
                    "raw_text": "150 Likes 12 Comments 5 Shares",
                    "comments": [{"author": "pembeli1", "text": "Harganya berapa min?"}],
                },
                {
                    "post_id": "102",
                    "content_text": "Info loker gudang slot",
                    "timestamp": "2026-11-25T10:00:00Z",
                },
            ],
            brand_name="majakoffie",
            include_rules="kopi",
            exclude_rules="loker; slot",
        )
        self.assertEqual(len(posts), 1)
        self.assertEqual(rej, 1)
        self.assertEqual(posts[0]["post_id"], "FB_101")
        self.assertEqual(posts[0]["metrics"]["likes"], 150)

        # 3. Ingest when blocked returns 0 rows (never dummy)
        db, engine = _make_memory_session()
        try:
            agent = FacebookIngestionAgent({"headless": True, "use_session_pool": False})
            with patch("src.ingestion.agents.fb_agent.run_async_on_windows", side_effect=_close_coro_and_return([])):
                agent.last_run_status = {"account": "majakoffie", "status": "login_required", "message": "Login needed"}
                agent.last_profile_data = None
                res = agent.ingest_account_to_db(db, "ws_fb", "majakoffie")
            self.assertEqual(res["posts_added"], 0)
            self.assertEqual(res["comments_added"], 0)
            self.assertFalse(res["profile_saved"])
            self.assertEqual(db.query(Post).count(), 0)

            # 4. Ingest with valid scraped data persists DB & CommentAnalysis.predicted_sentiment
            with patch("src.ingestion.agents.fb_agent.run_async_on_windows", side_effect=_close_coro_and_return(posts)):
                agent.last_run_status = {"account": "majakoffie", "status": "ok", "message": ""}
                agent.last_profile_data = prof
                res_ok = agent.ingest_account_to_db(db, "ws_fb", "majakoffie")
            self.assertEqual(res_ok["posts_added"], 1)
            self.assertEqual(res_ok["comments_added"], 1)
            self.assertTrue(res_ok["profile_saved"])
            ca = db.query(CommentAnalysis).first()
            self.assertIsNotNone(ca)
            self.assertIsNotNone(ca.predicted_sentiment)
            self.assertEqual(db.query(MonitoredObject).filter(MonitoredObject.platform == "facebook").count(), 1)
        finally:
            db.close()
            engine.dispose()

    def test_x_threads_linkedin_parsers_gates_and_ingest(self):
        # X GraphQL profile & tweets
        x_gql_prof = {
            "data": {
                "user": {
                    "result": {
                        "legacy": {
                            "screen_name": "kopikita_x",
                            "name": "Kopi Kita Official",
                            "description": "Kopi Nusantara",
                            "followers_count": 24500,
                            "friends_count": 120,
                            "statuses_count": 890,
                        }
                    }
                }
            }
        }
        xp = _parse_x_profile(x_gql_prof, "kopikita_x", "https://x.com/kopikita_x")
        self.assertEqual(xp["followers_count"], 24500)
        self.assertEqual(xp["posts_count"], 890)

        x_gql_tweets = {
            "instructions": [{
                "entries": [{
                    "tweet_results": {
                        "result": {
                            "rest_id": "1900112233",
                            "views": {"count": "15400"},
                            "core": {"user_results": {"result": {"legacy": {"screen_name": "kopikita_x"}}}},
                            "legacy": {
                                "full_text": "Promo kopi dingin hari ini #kopikita",
                                "created_at": "Wed Nov 26 10:15:00 +0000 2026",
                                "favorite_count": 320,
                                "reply_count": 18,
                                "retweet_count": 40,
                                "quote_count": 5,
                                "bookmark_count": 12,
                            },
                        }
                    }
                }]
            }]
        }
        x_posts, _ = _extract_x_posts(x_gql_tweets, "kopikita_x", include_rules="kopi")
        self.assertEqual(len(x_posts), 1)
        self.assertEqual(x_posts[0]["post_id"], "X_1900112233")
        self.assertEqual(x_posts[0]["metrics"]["shares"], 45)
        self.assertEqual(x_posts[0]["metrics"]["views"], 15400)
        self.assertEqual(_detect_x_block("https://x.com/i/flow/login", "Sign in to X")[0], "login_required")

        # Threads parsers & block
        th_prof = _parse_threads_profile(
            {"og_title": "Maja (@maja) on Threads", "header_text": "maja\n3,4 rb pengikut"},
            "maja",
            "https://www.threads.net/@maja",
        )
        self.assertEqual(th_prof["followers_count"], 3400)
        th_posts, _ = _extract_threads_posts(
            [{"post_code": "C8xyz12", "author_username": "maja", "content_text": "Outfit linen terbaru #ootd", "timestamp": "2026-11-26T08:00:00Z", "likes": 88, "comments_count": 6}],
            "maja",
        )
        self.assertEqual(len(th_posts), 1)
        self.assertEqual(th_posts[0]["post_id"], "TH_C8xyz12")
        self.assertEqual(_detect_threads_block("https://www.threads.net/login", "Log in to Threads")[0], "login_required")

        # LinkedIn /authwall detection & parsers
        li_blk = _detect_linkedin_block("https://www.linkedin.com/authwall?trk=...", "Join LinkedIn to view")
        self.assertIsNotNone(li_blk)
        self.assertEqual(li_blk[0], "login_required")
        self.assertEqual(_detect_linkedin_block("https://www.linkedin.com/uas/login", "Sign in")[0], "login_required")

        li_prof = _parse_linkedin_profile(
            {"h1_text": "PT Maja Tekstil", "header_text": "PT Maja Tekstil\n18,200 followers\nApparel"},
            "pt-maja-tekstil",
            "https://www.linkedin.com/company/pt-maja-tekstil/",
        )
        self.assertEqual(li_prof["followers_count"], 18200)
        li_posts, _ = _extract_linkedin_posts(
            [{"post_id": "7123456", "content_text": "Ekspansi pabrik garmen linen 2026 #tekstil", "likes_label": "240", "comments_label": "14 comments", "timestamp": "2026-11-26T09:00:00Z"}],
            "pt-maja-tekstil",
        )
        self.assertEqual(len(li_posts), 1)
        self.assertEqual(li_posts[0]["post_id"], "LI_7123456")
        self.assertEqual(li_posts[0]["metrics"]["likes"], 240)
        self.assertEqual(li_posts[0]["metrics"]["comments"], 14)

        li_agent = LinkedInIngestionAgent({"headless": True})
        self.assertEqual(
            li_agent._build_target_urls("budi-santoso", "account", "https://www.linkedin.com/in/budi-santoso/"),
            ("https://www.linkedin.com/in/budi-santoso/", "https://www.linkedin.com/in/budi-santoso/recent-activity/all/"),
        )

        # Blocked LinkedIn / X / Threads ingest writes 0 rows
        db, engine = _make_memory_session()
        try:
            for cls, mod_path, target in (
                (XIngestionAgent, "src.ingestion.agents.x_agent.run_async_on_windows", "kopikita_x"),
                (ThreadsIngestionAgent, "src.ingestion.agents.threads_agent.run_async_on_windows", "maja"),
                (LinkedInIngestionAgent, "src.ingestion.agents.linkedin_agent.run_async_on_windows", "pt-maja-tekstil"),
            ):
                ag = cls({"headless": True, "use_session_pool": False})
                with patch(mod_path, side_effect=_close_coro_and_return([])):
                    ag.last_run_status = {"account": target, "status": "login_required", "message": "Authwall"}
                    res = ag.ingest_account_to_db(db, "ws_oa", target)
                self.assertEqual(res["posts_added"], 0)
                self.assertFalse(res["profile_saved"])
            self.assertEqual(db.query(Post).count(), 0)
            self.assertEqual(db.query(ProfileSnapshot).count(), 0)
        finally:
            db.close()
            engine.dispose()

    def test_session_proxy_pool_integration_across_5_agents(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            cookies_dir = tmp_path / "cookies"
            pool_dir = tmp_path / "pool"
            cookies_dir.mkdir()
            pool_dir.mkdir()

            for plat in ("facebook", "x", "threads", "linkedin", "shopee"):
                (cookies_dir / f"{plat}_state.json").write_text('{"cookies": [], "origins": []}', encoding="utf-8")

            pool = SessionProxyPool(
                proxy_urls=["http://user:pass@10.0.0.1:8080"],
                cookies_dir=cookies_dir,
                pool_dir=pool_dir,
            )

            for cls, expected_plat in (
                (FacebookIngestionAgent, "facebook"),
                (XIngestionAgent, "x"),
                (ThreadsIngestionAgent, "threads"),
                (LinkedInIngestionAgent, "linkedin"),
                (ShopeeIngestionAgent, "shopee"),
            ):
                ag = cls({"headless": True, "session_pool": pool})
                proxy_url, state_path, cookies_path, slot = ag._resolve_session_config()
                self.assertEqual(proxy_url, "http://user:pass@10.0.0.1:8080")
                self.assertIsNotNone(state_path)
                self.assertTrue(state_path.endswith(f"{expected_plat}_state.json"))
                self.assertIsNone(cookies_path)
                self.assertIsNotNone(slot)
                self.assertTrue(ag.authenticate())

    def test_shopee_parsers_zero_placeholder_and_marketplace_trends(self):
        # 1. Shopee pure parsers
        self.assertEqual(_parse_shopee_sold_count("1,2RB Terjual"), 1200)
        self.assertEqual(_parse_shopee_sold_count("10RB+ Terjual"), 10000)
        self.assertEqual(_parse_shopee_sold_count("2.5K sold"), 2500)
        self.assertIsNone(_parse_shopee_sold_count(""))

        self.assertEqual(_parse_shopee_price("Rp189.000"), 189000.0)
        self.assertEqual(_parse_shopee_price("Rp 125.000 - Rp 199.000"), 125000.0)
        self.assertEqual(_parse_shopee_price(18900000000), 189000.0)  # Shopee API 1e5 scale

        self.assertEqual(
            _detect_shopee_block("https://shopee.co.id/verify/captcha", "Verify to continue")[0],
            "captcha_required",
        )
        self.assertEqual(
            _detect_shopee_block("https://shopee.co.id/buyer/login", "Login")[0],
            "login_required",
        )

        # Rejects legacy dummy/placeholder titles cleanly
        self.assertIsNone(_normalize_shopee_product({"title": "[GAGAL AMBIL DATA SHOPEE] timeout"}, "baju linen"))
        self.assertIsNone(_normalize_shopee_product({"title": "(Judul produk tidak terbaca / terhalang verifikasi Shopee)"}, "baju linen"))

        norm_prod = _normalize_shopee_product(
            {
                "itemid": 987654321,
                "shopid": 112233,
                "name": "Kemeja Baju Linen Oversize Wanita Adem",
                "price": 14900000000,
                "historical_sold": 2400,
                "item_rating": {"rating_star": 4.9},
                "image": "id-img-abc123",
                "shop_name": "linen_official",
                "reviews": [
                    {"comment_id": "SP_R1", "author": "sari", "text": "Bahannya adem tapi ukuran agak sempit"},
                    {"comment_id": "SP_R2", "author": "dina", "text": "Bagus banget dan jahitan rapi ❤️"},
                ],
            },
            target_label="baju linen",
            stream_type="keyword",
        )
        self.assertIsNotNone(norm_prod)
        self.assertEqual(norm_prod["post_id"], "SP_987654321")
        self.assertEqual(norm_prod["post_type"], "PRODUCT")
        self.assertEqual(norm_prod["price_mentioned"], 149000.0)
        self.assertEqual(norm_prod["sold_count"], 2400)
        self.assertEqual(norm_prod["rating_score"], 4.9)
        self.assertIn("susercontent.com", norm_prod["thumbnail_url"])

        # 2. Empty DB marketplace trends -> has_data=False & N/A-safe None KPIs
        db, engine = _make_memory_session()
        try:
            ws = Workspace(workspace_id="ws_mp", name="Marketplace WS", domain_type="fashion_konveksi")
            db.add(ws)
            db.commit()
            db.refresh(ws)

            empty_trends = compute_marketplace_trends(db, ws.id)
            self.assertFalse(empty_trends["has_data"])
            self.assertEqual(empty_trends["kpis"]["total_products"], 0)
            self.assertIsNone(empty_trends["kpis"]["avg_price"])
            self.assertIsNone(empty_trends["kpis"]["avg_rating"])
            self.assertIsNone(empty_trends["kpis"]["total_sold"])
            self.assertIn("Shopee", empty_trends["status_note"])

            # 3. Blocked Shopee ingest adds 0 rows
            sp_agent = ShopeeIngestionAgent({"headless": True, "use_session_pool": False})
            with patch("src.ingestion.agents.shopee_agent.run_async_on_windows", side_effect=_close_coro_and_return([])):
                sp_agent.last_run_status = {"account": "baju linen", "status": "captcha_required", "message": "Captcha"}
                res_blk = sp_agent.ingest_account_to_db(db, "ws_mp", "baju linen", stream_type="keyword")
            self.assertEqual(res_blk["posts_added"], 0)
            self.assertEqual(res_blk["products_added"], 0)
            self.assertEqual(res_blk["reviews_added"], 0)

            # 4. Populated Shopee ingest persists PRODUCT posts, sold_count, rating_score, CommentAnalysis & MonitoredObject
            prod_2 = _normalize_shopee_product(
                {
                    "itemid": 555666777,
                    "shopid": 445566,
                    "name": "Blouse Linen Korean Style",
                    "price": "Rp 99.000",
                    "sold_text": "850 Terjual",
                    "rating_score": 4.7,
                    "post_url": "https://shopee.co.id/Blouse-Linen-i.445566.555666777",
                    "reviews": [
                        {"comment_id": "SP_R3", "author": "ria", "text": "Harganya murah tapi bahannya tipis nerawang"}
                    ],
                },
                target_label="baju linen",
                stream_type="keyword",
            )
            with patch("src.ingestion.agents.shopee_agent.run_async_on_windows", side_effect=_close_coro_and_return([norm_prod, prod_2])):
                sp_agent.last_run_status = {"account": "baju linen", "status": "ok", "message": ""}
                res_ok = sp_agent.ingest_account_to_db(db, "ws_mp", "baju linen", stream_type="keyword")

            self.assertEqual(res_ok["posts_added"], 2)
            self.assertEqual(res_ok["products_added"], 2)
            self.assertEqual(res_ok["comments_added"], 3)
            self.assertEqual(res_ok["reviews_added"], 3)

            trends = compute_marketplace_trends(db, ws.id)
            self.assertTrue(trends["has_data"])
            self.assertEqual(trends["kpis"]["total_products"], 2)
            self.assertEqual(trends["kpis"]["total_sold"], 3250)
            self.assertEqual(trends["kpis"]["avg_price"], 124000.0)
            self.assertEqual(trends["kpis"]["min_price"], 99000.0)
            self.assertEqual(trends["kpis"]["max_price"], 149000.0)
            self.assertAlmostEqual(trends["kpis"]["avg_rating"], 4.8, places=2)
            self.assertEqual(trends["trending_products_df"].iloc[0]["Terjual"], 2400)
            self.assertFalse(trends["keyword_summary_df"].empty)
            self.assertFalse(trends["buyer_pain_points_df"].empty)

            # 5. Fallback sort by comments_count when sold_count is missing + ownership filter
            ws2 = Workspace(workspace_id="ws_mp_nosold", name="No Sold WS", domain_type="fashion_konveksi")
            db.add(ws2)
            db.flush()
            db.add_all([
                Post(
                    workspace_id=ws2.id, post_id="SP_NS1", platform="shopee",
                    brand_name="toko_a", brand_type="own", source_stream_type="account",
                    post_type="PRODUCT", content_text="Produk A", comments_count=5,
                    posted_at=datetime.datetime(2026, 11, 20),
                ),
                Post(
                    workspace_id=ws2.id, post_id="SP_NS2", platform="shopee",
                    brand_name="toko_b", brand_type="competitor", source_stream_type="account",
                    post_type="PRODUCT", content_text="Produk B", comments_count=42,
                    posted_at=datetime.datetime(2026, 11, 21),
                ),
            ])
            db.commit()
            tr_nosold = compute_marketplace_trends(db, ws2.id)
            self.assertTrue(tr_nosold["has_data"])
            self.assertIsNone(tr_nosold["kpis"]["total_sold"])
            self.assertIsNone(tr_nosold["kpis"]["avg_rating"])
            self.assertEqual(tr_nosold["trending_products_df"].iloc[0]["Produk"], "Produk B")

            tr_own = compute_marketplace_trends(db, ws2.id, ownership_filter="Milik Sendiri (Own)")
            self.assertEqual(tr_own["kpis"]["total_products"], 1)
            self.assertEqual(tr_own["trending_products_df"].iloc[0]["Produk"], "Produk A")

            tr_brand_sendiri = compute_marketplace_trends(db, ws2.id, ownership_filter="Brand Sendiri")
            self.assertEqual(tr_brand_sendiri["kpis"]["total_products"], 1)
            self.assertEqual(tr_brand_sendiri["trending_products_df"].iloc[0]["Produk"], "Produk A")

            tr_comp = compute_marketplace_trends(db, ws2.id, ownership_filter="Kompetitor")
            self.assertEqual(tr_comp["kpis"]["total_products"], 1)
            self.assertEqual(tr_comp["trending_products_df"].iloc[0]["Produk"], "Produk B")

            tr_comp_alias = compute_marketplace_trends(db, ws2.id, ownership_filter="Kompetitor (Competitor)")
            self.assertEqual(tr_comp_alias["kpis"]["total_products"], 1)
            self.assertEqual(tr_comp_alias["trending_products_df"].iloc[0]["Produk"], "Produk B")
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
