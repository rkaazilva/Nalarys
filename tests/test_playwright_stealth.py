"""
Verification Test for Playwright Stealth Ingestion Agents, Strict Zero-Dummy Parser & Session Handling
"""

import sys
import datetime
import unittest
from pathlib import Path

# Add project root to path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.ingestion.playwright_utils import load_cookies_for_platform, get_session_status
from src.ingestion.agents.ig_agent import (
    InstagramIngestionAgent,
    _parse_compact_number,
    _parse_og_description,
    _parse_profile_data,
    _extract_hashtags_and_mentions,
    _parse_iso_dt,
    _evaluate_date_filter,
    _build_comment_id,
    _detect_ig_private_profile,
    _extract_ig_post_author
)
from src.ingestion.agents.shopee_agent import ShopeeIngestionAgent
from src.ingestion.agents.tiktok_agent import (
    TikTokIngestionAgent,
    _parse_tiktok_profile_from_universal,
    _extract_items_from_api_payload,
    _normalize_tiktok_item,
    _normalize_tiktok_comment,
    _detect_tiktok_block
)
from src.ingestion.agents.youtube_agent import (
    YouTubeIngestionAgent,
    _parse_yt_compact_number,
    _parse_yt_channel_profile,
    _extract_yt_video_items,
    _parse_yt_watch_metadata,
    _parse_yt_comments_from_next,
    _parse_human_yt_date
)
from src.ingestion.agents.onm_agent import (
    ONMIngestionAgent,
    parse_google_news_rss,
    _parse_rss_pubdate
)
from src.ingestion.oa_manager import expand_multiplatform_inputs
from src.engine.brand_intelligence import classify_content_pillar
from src.engine.public_persona import (
    get_follower_tier_benchmark,
    compute_social_mbti,
    build_public_audit_payload,
    run_public_light_scan,
    SOCIAL_MBTI_CATALOG,
)
from src.database.models import PublicAuditCache, PublicLead
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from src.database.models import Base, Workspace, Post, ProfileSnapshot
from src.domains import get_available_industries, get_domain_label, get_domain_config
from src.engine.social_analytics import compute_workspace_analytics
from src.database.connection import init_db, get_db
from src.database.models import Workspace, MonitoredObject, ProfileSnapshot, Post, Comment, CommentAnalysis
from src.nlp.classifiers import IntentClassifier
from src.engine.social_analytics import (
    compute_workspace_analytics,
    build_markdown_report,
    answer_ai_assistant_question,
    sync_monitored_objects_from_posts,
    recalculate_workspace_sentiments,
    set_manual_comment_sentiment
)
from src.ingestion.oa_manager import (
    format_object_label,
    parse_oa_terms,
    evaluate_oa_filter,
    normalize_oa_content,
    build_keyword_tag_candidates,
    parse_oa_excel,
    export_oa_excel_bytes
)


class TestPlaywrightIngestion(unittest.TestCase):
    TEST_WS_ID = "__test_ws_playwright__"

    def setUp(self):
        init_db()

    def tearDown(self):
        with get_db() as db:
            ws = db.query(Workspace).filter(Workspace.workspace_id == self.TEST_WS_ID).first()
            if ws:
                db.delete(ws)
                db.commit()

    def test_cookies_finder_and_session_status(self):
        ig_cookies = load_cookies_for_platform("instagram")
        self.assertIsInstance(ig_cookies, list)
        status = get_session_status("instagram")
        self.assertIn("authenticated", status)

    def test_ig_agent_and_shopee_initialization(self):
        ig = InstagramIngestionAgent({"headless": True, "rate_limit_sec": 1.0})
        self.assertEqual(ig.platform_name, "instagram")
        self.assertTrue(ig.headless)
        sp = ShopeeIngestionAgent({"headless": True, "rate_limit_sec": 1.0})
        self.assertEqual(sp.platform_name, "shopee")

    def test_og_description_and_number_parsing(self):
        self.assertEqual(_parse_compact_number("142"), 142)
        self.assertEqual(_parse_compact_number("1.5K"), 1500)
        self.assertEqual(_parse_compact_number("2,3 rb"), 2300)

        og = '142 likes, 0 comments - majakoffie pada November 28, 2026: "See you tommorow for 120KM & 60KM". '
        likes, comms, cap = _parse_og_description(og)
        self.assertEqual(likes, 142)
        self.assertEqual(comms, 0)
        self.assertEqual(cap, "See you tommorow for 120KM & 60KM")

        dt = _parse_iso_dt("2026-11-28T13:54:50.000Z")
        self.assertEqual(dt.year, 2026)
        self.assertEqual(dt.month, 11)
        self.assertEqual(dt.day, 28)

    def test_profile_and_hashtags_parsing(self):
        raw_prof = {
            "og_title": "Maja Koffie (@majakoffie) • Foto dan video Instagram",
            "meta_desc": '5,781 Pengikut, 689 Mengikuti, 724 Postingan - Maja Koffie (@majakoffie) di Instagram: "Coffee Place"',
            "og_desc": "",
            "header_text": "majakoffie\n5.787 pengikut\n666 diikuti"
        }
        prof = _parse_profile_data(raw_prof, "majakoffie", "https://www.instagram.com/majakoffie/")
        self.assertEqual(prof["full_name"], "Maja Koffie")
        self.assertEqual(prof["followers_count"], 5787)
        self.assertEqual(prof["following_count"], 666)
        self.assertEqual(prof["posts_count"], 724)
        self.assertEqual(prof["bio_text"], "Coffee Place")

        tags, mentions = _extract_hashtags_and_mentions(
            "Promo kopi #majakoffie #granfondo bareng @salasaan_sumedang",
            "https://www.instagram.com/allroundereur/p/DgJ9Pcox622/",
            "majakoffie"
        )
        self.assertEqual(tags, ["#majakoffie", "#granfondo"])
        self.assertIn("@allroundereur", mentions)
        self.assertIn("@salasaan_sumedang", mentions)

    def test_date_range_filter_with_pinned_defense_and_comment_id(self):
        d_from = datetime.date(2026, 11, 15)
        d_to = datetime.date(2026, 11, 30)

        # Pinned old post at position 1 must NOT trigger stop
        inc, consec, stop = _evaluate_date_filter(datetime.date(2025, 5, 1), d_from, d_to, True, 1, 0)
        self.assertFalse(inc)
        self.assertEqual(consec, 0)
        self.assertFalse(stop)

        # Post inside range
        inc, consec, stop = _evaluate_date_filter(datetime.date(2026, 11, 20), d_from, d_to, False, 4, 1)
        self.assertTrue(inc)
        self.assertEqual(consec, 0)
        self.assertFalse(stop)

        # 3 consecutive non-pinned older posts after position 3 trigger stop
        inc, consec, stop = _evaluate_date_filter(datetime.date(2026, 11, 10), d_from, d_to, False, 5, 0)
        self.assertFalse(inc)
        self.assertEqual(consec, 1)
        self.assertFalse(stop)

        inc, consec, stop = _evaluate_date_filter(datetime.date(2026, 11, 8), d_from, d_to, False, 6, consec)
        self.assertFalse(stop)
        inc, consec, stop = _evaluate_date_filter(datetime.date(2026, 11, 5), d_from, d_to, False, 7, consec)
        self.assertEqual(consec, 3)
        self.assertTrue(stop)

        # Comment ID extraction
        cid1 = _build_comment_id("DgSVSSiBqrS", "user1", "hi", "2026-11-28", "/p/DgSVSSiBqrS/c/17993461242065218/")
        self.assertEqual(cid1, "IG_DgSVSSiBqrS_17993461242065218")
        cid2 = _build_comment_id("DgSVSSiBqrS", "user1", "hi", "2026-11-28", None)
        self.assertTrue(cid2.startswith("IG_DgSVSSiBqrS_"))

    def test_legacy_comment_deduplication_inplace_upgrade(self):
        with get_db() as db:
            ws = Workspace(workspace_id=self.TEST_WS_ID, name="Test Dedup", domain_type="fnb_retail")
            db.add(ws)
            db.flush()
            post = Post(
                workspace_id=ws.id,
                post_id="IG_DgSVSSiBqrS",
                platform="instagram",
                brand_name="majakoffie",
                brand_type="own",
                content_text="Test"
            )
            db.add(post)
            db.flush()
            legacy = Comment(
                workspace_id=ws.id,
                post_id=post.id,
                comment_id="IG_DgSVSSiBqrS_bbdef8a8",
                author="uncle_hedy",
                text_raw="Semangat ketu",
                comment_url=None
            )
            db.add(legacy)
            db.commit()

            # Simulate matching fallback check in ingest_account_to_db
            existing = db.query(Comment).filter(
                Comment.workspace_id == ws.id,
                Comment.post_id == post.id,
                Comment.author == "uncle_hedy",
                Comment.text_raw == "Semangat ketu"
            ).first()
            self.assertIsNotNone(existing)
            existing.comment_id = "IG_DgSVSSiBqrS_17993461242065218"
            existing.comment_url = "https://www.instagram.com/p/DgSVSSiBqrS/c/17993461242065218/"
            db.commit()

            total = db.query(Comment).filter(Comment.post_id == post.id).count()
            self.assertEqual(total, 1)

    def test_sentiment_compact_views_and_analytics_engine(self):
        self.assertEqual(_parse_compact_number("20,8\xa0rb"), 20800)
        self.assertEqual(_parse_compact_number("2,4\xa0jt"), 2400000)

        clf = IntentClassifier()
        self.assertEqual(clf.classify_sentiment("Mantap banget kopinya 🔥🥳")["label"], "positive")
        self.assertEqual(clf.classify_sentiment("Kecewa pelayanannya lama dan mahal 😡")["label"], "negative")
        self.assertEqual(clf.classify_topic("Berapa harga kopinya min?"), "Harga & Promo")

        with get_db() as db:
            ws = Workspace(workspace_id=self.TEST_WS_ID, name="Kafe Test", domain_type="fnb_retail")
            db.add(ws)
            db.flush()
            db.add(ProfileSnapshot(
                workspace_id=ws.id, platform="instagram", username="kafe_kita",
                brand_type="own", followers_count=1000, posts_count=10
            ))
            post = Post(
                workspace_id=ws.id, post_id="IG_TEST1", platform="instagram",
                brand_name="kafe_kita", brand_type="own", post_type="reel",
                hashtags=["#promo"], mentions=["@partner"],
                content_text="Promo kopi baru #promo", likes_count=150, comments_count=2, views_count=3500
            )
            db.add(post)
            db.flush()
            db.add(Comment(
                workspace_id=ws.id, post_id=post.id, comment_id="IG_TEST1_1",
                author="pembeli_1", text_raw="Mantap banget kopinya 🔥", is_brand_reply=False
            ))
            db.add(Comment(
                workspace_id=ws.id, post_id=post.id, comment_id="IG_TEST1_2",
                author="kafe_kita", text_raw="Makasih kak!", is_brand_reply=True
            ))
            db.commit()

            analytics = compute_workspace_analytics(db, ws.id)
            self.assertTrue(analytics["has_data"])
            self.assertEqual(analytics["kpis"]["total_engagement"], 152)
            self.assertEqual(analytics["kpis"]["total_views"], 3500)
            self.assertEqual(analytics["kpis"]["unique_talkers"], 1)
            self.assertEqual(analytics["kpis"]["admin_replies_count"], 1)
            self.assertEqual(analytics["sentiment_counts"]["positive"], 1)

            rep = build_markdown_report(analytics, "Kafe Test", "7 Hari")
            self.assertIn("Kafe Test", rep)
            ans = answer_ai_assistant_question("Bagaimana sentimen komentar?", analytics, "Kafe Test")
            self.assertIn("100.0% Positif", ans["answer"])

            # Verify hashtag campaign tracker filter & best day/heatmap + multi-turn AI
            self.assertFalse(analytics["best_day_df"].empty)
            self.assertFalse(analytics["best_time_heatmap_df"].empty)

            camp_analytics = compute_workspace_analytics(db, ws.id, hashtag_filter="#promo")
            self.assertTrue(camp_analytics["has_data"])
            self.assertEqual(camp_analytics["kpis"]["total_posts"], 1)

            empty_camp = compute_workspace_analytics(db, ws.id, hashtag_filter="#nonexistent_tag")
            self.assertFalse(empty_camp["has_data"])

            adv_ans = answer_ai_assistant_question(
                "Saran campaign dan jadwal posting terbaik?",
                analytics,
                "Kafe Test",
                chat_history=[{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Halo"}]
            )
            self.assertIn("Rekomendasi Aksi Campaign", adv_ans["answer"])

    def test_watchlist_custom_lexicon_manual_override_and_pov(self):
        with get_db() as db:
            ws = Workspace(
                workspace_id=self.TEST_WS_ID,
                name="Kafe POV Test",
                domain_type="fnb_retail",
                custom_positive_words=["antri_panjang"],
                custom_negative_words=["gaskeun_bangkrut"]
            )
            db.add(ws)
            db.flush()
            p_own = Post(
                workspace_id=ws.id, post_id="IG_OWN1", platform="instagram",
                brand_name="kafe_sendiri", brand_type="own", content_text="Own post"
            )
            p_comp = Post(
                workspace_id=ws.id, post_id="IG_COMP1", platform="instagram",
                brand_name="kafe_saingan", brand_type="competitor", content_text="Comp post"
            )
            db.add_all([p_own, p_comp])
            db.flush()

            c1 = Comment(workspace_id=ws.id, post_id=p_own.id, comment_id="C_OWN_1", author="u1", text_raw="antri_panjang banget tp enak", is_brand_reply=False)
            c2 = Comment(workspace_id=ws.id, post_id=p_comp.id, comment_id="C_COMP_1", author="u2", text_raw="mahal dan kecewa pelayanannya", is_brand_reply=False)
            db.add_all([c1, c2])
            db.commit()

            # 1. Watchlist backfill from posts
            added_mon = sync_monitored_objects_from_posts(db, ws.id)
            self.assertEqual(added_mon, 2)

            # 2. Compute analytics & POV breakdown
            res = compute_workspace_analytics(db, ws.id)
            self.assertEqual(res["pov_sentiment_counts"]["Brand Kita: Positif"], 1)
            self.assertEqual(res["pov_sentiment_counts"]["Kompetitor Dikeluhkan (Peluang Kita)"], 1)

            # 3. Manual override preserved across recalculate
            ok = set_manual_comment_sentiment(db, ws.id, c1.id, "negative")
            self.assertTrue(ok)
            recalculate_workspace_sentiments(db, ws.id, overwrite_manual=False)
            ca1 = db.query(CommentAnalysis).filter(CommentAnalysis.comment_id == c1.id).first()
            self.assertEqual(ca1.sentiment, "negative")
            self.assertTrue(ca1.is_manual_sentiment)

    def test_benchmark_separation_er_na_and_outliers(self):
        with get_db() as db:
            ws = Workspace(workspace_id=self.TEST_WS_ID, name="Benchmark Precision Test", domain_type="fnb_retail")
            db.add(ws)
            db.flush()
            # Only own brand has followers snapshot; competitor has None -> ER must be NaN/None, NOT 0.0
            db.add(ProfileSnapshot(
                workspace_id=ws.id, platform="instagram", username="own_cafe",
                brand_type="own", followers_count=1000, posts_count=20
            ))
            now = datetime.datetime.utcnow()
            p1 = Post(workspace_id=ws.id, post_id="IG_B1", platform="instagram", brand_name="own_cafe", brand_type="own", post_type="reel", content_text="Own reel", likes_count=90, comments_count=10, posted_at=now - datetime.timedelta(days=2))
            p2 = Post(workspace_id=ws.id, post_id="IG_B2", platform="instagram", brand_name="own_cafe", brand_type="own", post_type="post", content_text="Own post", likes_count=90, comments_count=10, posted_at=now - datetime.timedelta(days=5))
            p3 = Post(workspace_id=ws.id, post_id="IG_C1", platform="instagram", brand_name="comp_cafe", brand_type="competitor", post_type="post", content_text="Comp post", likes_count=180, comments_count=20, posted_at=now - datetime.timedelta(days=3))
            p4 = Post(workspace_id=ws.id, post_id="IG_C2", platform="instagram", brand_name="comp_cafe", brand_type="competitor", post_type="post", content_text="Comp outlier", likes_count=4900, comments_count=100, posted_at=now - datetime.timedelta(days=4))
            db.add_all([p1, p2, p3, p4])
            db.flush()
            db.add(Comment(workspace_id=ws.id, post_id=p1.id, comment_id="CB_1", author="cust1", text_raw="Enak banget!", is_brand_reply=False))
            db.add(Comment(workspace_id=ws.id, post_id=p1.id, comment_id="CB_2", author="own_cafe", text_raw="Makasih!", is_brand_reply=True))
            db.add(Comment(workspace_id=ws.id, post_id=p3.id, comment_id="CB_3", author="cust2", text_raw="Antri lama nih", is_brand_reply=False))
            db.commit()

            import pandas as pd
            res = compute_workspace_analytics(db, ws.id, format_filter="Semua", exclude_outliers=True)
            self.assertEqual(len(res["excluded_outliers"]), 1)
            self.assertEqual(res["excluded_outliers"][0]["Engagement"], 5000)

            bvc = res["brand_vs_competitor"]
            self.assertEqual(bvc["own"]["total_engagement"], 200)
            self.assertEqual(bvc["competitor"]["total_engagement"], 200)
            self.assertEqual(bvc["own"]["share_of_engagement"], 50.0)
            self.assertEqual(bvc["own"]["share_of_voice"], 50.0)
            self.assertEqual(bvc["own"]["admin_response_rate"], 100.0)
            self.assertEqual(bvc["own"]["avg_engagement_rate"], 10.0)
            self.assertIsNone(bvc["competitor"]["avg_engagement_rate"])
            self.assertIn("@comp_cafe", bvc["missing_followers_accounts"])

            comp_row = res["account_comparison_df"][res["account_comparison_df"]["Akun"] == "@comp_cafe"].iloc[0]
            self.assertTrue(pd.isna(comp_row["Avg ER (%)"]))
            self.assertTrue(pd.isna(comp_row["Followers"]))

            reel_only = compute_workspace_analytics(db, ws.id, format_filter="REEL")
            self.assertEqual(reel_only["kpis"]["total_posts"], 1)
            self.assertEqual(reel_only["kpis"]["total_engagement"], 100)

            rep = build_markdown_report(res, "Benchmark Precision Test", "30 Hari Terakhir")
            self.assertIn("Head-to-Head: Brand Sendiri vs Kompetitor", rep)
            self.assertIn("N/A", rep)
            self.assertFalse(res["top_keywords_df"].empty)
            self.assertIn("enak", res["top_keywords_df"]["Kata Kunci"].tolist())

    def test_ingest_account_isolated_no_dummy_pollute(self):
        agent = InstagramIngestionAgent({"headless": True, "rate_limit_sec": 0.5})
        with get_db() as db:
            res = agent.ingest_account_to_db(
                db=db,
                workspace_id=self.TEST_WS_ID,
                target_account="nonexistent_account_xyz_999999",
                brand_type="own",
                limit_posts=1,
                limit_comments_per_post=2,
            )
            self.assertIn("posts_added", res)
            self.assertIn("comments_added", res)
            # Zero-Dummy Policy: unreachable/nonexistent account must yield 0 posts
            self.assertEqual(res["posts_added"], 0)
            self.assertEqual(res["comments_added"], 0)

    def test_oa_manager_rules_normalization_and_excel_roundtrip(self):
        # 1. Normalize account URL, #hashtag, and quoted keyword
        acc_key, _ = normalize_oa_content("account", "https://www.instagram.com/handalenergyberhad/?hl=id")
        self.assertEqual(acc_key, "handalenergyberhad")
        tag_key, _ = normalize_oa_content("hashtag", "TrenBaju 2025")
        self.assertEqual(tag_key, "#TrenBaju2025")
        kw_key, _ = normalize_oa_content("keyword", '"tren baju 2025"')
        self.assertEqual(kw_key, "tren baju 2025")

        self.assertEqual(format_object_label("majakoffie", "account"), "@majakoffie")
        self.assertEqual(format_object_label("#TrenBaju2025", "hashtag"), "#TrenBaju2025")
        self.assertEqual(format_object_label("tren baju 2025", "keyword"), "tren baju 2025")
        self.assertIn("trenbaju2025", build_keyword_tag_candidates("tren baju 2025"))

        # 2. OA Include & Exclude evaluation
        inc_rule = 'baju; "linen katun"; gamis'
        exc_rule = "loker; slot; judi"
        self.assertEqual(parse_oa_terms(inc_rule), ["baju", "linen katun", "gamis"])

        ok_pass, reason_pass = evaluate_oa_filter("Koleksi baju terbaru bahan adem #ootd", inc_rule, exc_rule)
        self.assertTrue(ok_pass)
        self.assertEqual(reason_pass, "passed")

        ok_miss, reason_miss = evaluate_oa_filter("Promo kopi susu gula aren enak", inc_rule, exc_rule)
        self.assertFalse(ok_miss)
        self.assertEqual(reason_miss, "missing_include")

        ok_exc, reason_exc = evaluate_oa_filter("Promo baju murah plus info loker part time", inc_rule, exc_rule)
        self.assertFalse(ok_exc)
        self.assertEqual(reason_exc, "exclude:loker")

        # 3. Excel OA Export + Import roundtrip
        from types import SimpleNamespace
        objs = [
            SimpleNamespace(stream_type="account", username="kopikita", content_value="https://www.instagram.com/kopikita/", brand_type="own", group_name="Brand Utama", platform="instagram", include_keywords=None, exclude_keywords=None, note="Own IG"),
            SimpleNamespace(stream_type="hashtag", username="#trenbaju2025", content_value="#trenbaju2025", brand_type="competitor", group_name="Tren Fashion", platform="instagram", include_keywords="baju; dress", exclude_keywords="loker", note="Trend")
        ]
        xlsx_bytes = export_oa_excel_bytes(objs)
        parsed = parse_oa_excel(xlsx_bytes, platform_filter="instagram", default_workspace_name="Brand Utama")
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["stream_type"], "account")
        self.assertEqual(parsed[0]["username"], "kopikita")
        self.assertEqual(parsed[0]["brand_type"], "own")
        self.assertEqual(parsed[1]["stream_type"], "hashtag")
        self.assertEqual(parsed[1]["username"], "#trenbaju2025")
        self.assertEqual(parsed[1]["include_keywords"], "baju; dress")
        self.assertEqual(parsed[1]["exclude_keywords"], "loker")

    def test_tiktok_parsers_block_detection_and_multiplatform_oa(self):
        # 1. Universal profile extraction
        ud = {
            "__DEFAULT_SCOPE__": {
                "webapp.user-detail": {
                    "userInfo": {
                        "user": {"uniqueId": "kopikita_tt", "nickname": "Kopi Kita", "signature": "Specialty coffee"},
                        "stats": {"followerCount": 12500, "followingCount": 15, "videoCount": 42}
                    }
                }
            }
        }
        prof = _parse_tiktok_profile_from_universal(ud, "kopikita_tt", "https://www.tiktok.com/@kopikita_tt")
        self.assertIsNotNone(prof)
        self.assertEqual(prof["followers_count"], 12500)
        self.assertEqual(prof["posts_count"], 42)
        self.assertEqual(prof["full_name"], "Kopi Kita")

        # 2. Extract search & feed payload items cleanly
        payload = {
            "data": [{
                "item": {
                    "id": "7412345678901234567",
                    "desc": "Tren baju lebaran linen oversize 2025 #trenbaju2025 @partnerku",
                    "createTime": 1764500000,
                    "author": {"uniqueId": "fashion_kreator"},
                    "stats": {"diggCount": 4200, "commentCount": 180, "playCount": 95000},
                    "challenges": [{"title": "ootd2025"}]
                }
            }]
        }
        raw_items = _extract_items_from_api_payload(payload)
        self.assertEqual(len(raw_items), 1)
        norm_item = _normalize_tiktok_item(raw_items[0], "tren baju 2025", stream_type="keyword")
        self.assertEqual(norm_item["post_id"], "TT_7412345678901234567")
        self.assertEqual(norm_item["platform"], "tiktok")
        self.assertEqual(norm_item["post_type"], "video")
        self.assertEqual(norm_item["metrics"]["views"], 95000)
        self.assertEqual(norm_item["metrics"]["likes"], 4200)
        self.assertIn("#ootd2025", norm_item["hashtags"])
        self.assertIn("#trenbaju2025", norm_item["hashtags"])
        self.assertIn("@partnerku", norm_item["mentions"])

        # 3. Comment normalization & brand reply flag
        nc = _normalize_tiktok_comment(
            {"cid": "999111", "text": "Bahannya adem kak?", "create_time": 1764500500, "user": {"unique_id": "pembeli_tt"}},
            "7412345678901234567",
            norm_item["post_url"],
            "fashion_kreator"
        )
        self.assertEqual(nc["comment_id"], "TT_7412345678901234567_999111")
        self.assertFalse(nc["is_brand_reply"])

        # 4. Captcha/block detection (never bypasses)
        blk = _detect_tiktok_block("https://www.tiktok.com/search", "Verify to continue - slide to fit puzzle", "Security Check")
        self.assertIsNotNone(blk)
        self.assertEqual(blk[0], "captcha_required")

        # 5. Multi-platform OA Excel & analytics platform_filter
        from types import SimpleNamespace
        objs = [
            SimpleNamespace(stream_type="account", username="maja", content_value=None, brand_type="own", group_name="Brand Utama", platform="instagram", include_keywords=None, exclude_keywords=None, note=None),
            SimpleNamespace(stream_type="keyword", username="tren baju 2025", content_value='"tren baju 2025"', brand_type="competitor", group_name="Riset Tren", platform="tiktok", include_keywords="linen; baju", exclude_keywords="loker", note=None),
        ]
        xlsx_multi = export_oa_excel_bytes(objs)
        parsed_multi = parse_oa_excel(xlsx_multi, platform_filter=["instagram", "tiktok"])
        self.assertEqual(len(parsed_multi), 2)
        self.assertEqual({p["platform"] for p in parsed_multi}, {"instagram", "tiktok"})
        self.assertEqual(parsed_multi[1]["username"], "tren baju 2025")

        with get_db() as db:
            ws = Workspace(workspace_id=self.TEST_WS_ID, name="Multi Plat Test", domain_type="fashion_konveksi")
            db.add(ws)
            db.flush()
            db.add(Post(workspace_id=ws.id, post_id="IG_M1", platform="instagram", brand_name="maja", brand_type="own", post_type="post", content_text="IG post", likes_count=50, comments_count=2))
            db.add(Post(workspace_id=ws.id, post_id="TT_M1", platform="tiktok", brand_name="tren baju 2025", brand_type="competitor", source_stream_type="keyword", post_type="video", content_text="TikTok tren linen", likes_count=300, comments_count=10, views_count=5000))
            db.commit()

            tt_only = compute_workspace_analytics(db, ws.id, platform_filter="TikTok")
            self.assertEqual(tt_only["kpis"]["total_posts"], 1)
            self.assertEqual(tt_only["kpis"]["total_views"], 5000)

        tt_agent = TikTokIngestionAgent({"headless": True})
        self.assertEqual(tt_agent.platform_name, "tiktok")

    def test_youtube_onm_parsers_and_url_normalization(self):
        # 1. URL normalization for YouTube
        yt_acc, _ = normalize_oa_content("account", "https://www.youtube.com/@majachannel/videos", "youtube")
        self.assertEqual(yt_acc, "majachannel")
        yt_c, _ = normalize_oa_content("account", "https://www.youtube.com/c/KopiNusantara", "youtube")
        self.assertEqual(yt_c, "KopiNusantara")

        self.assertEqual(_parse_yt_compact_number("1,5 rb"), 1500)
        self.assertEqual(_parse_yt_compact_number("2.4M"), 2400000)

        # 2. YouTube channel profile & videoRenderer parsing
        yt_init = {
            "metadata": {"channelMetadataRenderer": {"title": "Fashion Studio", "description": "Review OOTD", "channelUrl": "https://www.youtube.com/@fashionstudio"}},
            "header": {"text": "45 rb subscriber"},
            "contents": [{"videoRenderer": {"videoId": "abc12345678", "title": {"runs": [{"text": "Tren Baju 2025"}]}, "viewCountText": {"simpleText": "12.500 x ditonton"}, "ownerText": {"runs": [{"text": "Fashion Studio"}]}}}]
        }
        prof = _parse_yt_channel_profile(yt_init, "fashionstudio", "https://www.youtube.com/@fashionstudio/videos")
        self.assertIsNotNone(prof)
        self.assertEqual(prof["followers_count"], 45000)

        vids = _extract_yt_video_items(yt_init, "fashionstudio", "account")
        self.assertEqual(len(vids), 1)
        self.assertEqual(vids[0]["post_id"], "YT_abc12345678")
        self.assertEqual(vids[0]["views"], 12500)

        # 3. YouTube watch metadata & Innertube comment payload
        watch_html = '''
        <html><head>
        <meta name="title" content="Tren Baju Linen 2025 #ootd">
        <meta name="description" content="Review gamis katun @tokobaju">
        <meta itemprop="interactionCount" content="98000">
        <meta itemprop="datePublished" content="2026-11-25T10:00:00Z">
        </head><script>"INNERTUBE_API_KEY":"TESTKEY123","accessibilityText":"412 suka"</script></html>
        '''
        meta = _parse_yt_watch_metadata(watch_html)
        self.assertEqual(meta["views"], 98000)
        self.assertEqual(meta["likes"], 412)
        self.assertIn("#ootd", meta["hashtags"])
        self.assertIn("@tokobaju", meta["mentions"])
        self.assertEqual(meta["api_key"], "TESTKEY123")

        next_payload = {
            "frameworkUpdates": {
                "entityBatchUpdate": {
                    "mutations": [{
                        "payload": {
                            "commentEntityPayload": {
                                "properties": {"commentId": "Ugx111", "content": {"content": "Bahannya adem banget!"}},
                                "author": {"displayName": "@rara_id"}
                            }
                        }
                    }]
                }
            }
        }
        cmts, _ = _parse_yt_comments_from_next(next_payload, "abc12345678", "https://www.youtube.com/watch?v=abc12345678", "Fashion Studio")
        self.assertEqual(len(cmts), 1)
        self.assertEqual(cmts[0]["comment_id"], "YT_abc12345678_Ugx111")
        self.assertEqual(cmts[0]["author"], "rara_id")

        # 4. ONM Google News RSS parser + OA filter
        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>Tren Baju Lebaran 2025 Bahan Linen Melejit - Kompas</title>
            <link>https://news.google.com/rss/articles/111</link>
            <pubDate>Sun, 23 Nov 2026 07:00:00 GMT</pubDate>
            <source>Kompas.com</source>
            <description>Model gamis katun linen mendominasi pasar fashion 2025.</description>
          </item>
          <item>
            <title>Lowongan Kerja Gudang Baju - MediaX</title>
            <link>https://news.google.com/rss/articles/222</link>
            <pubDate>Sun, 23 Nov 2026 08:00:00 GMT</pubDate>
            <source>MediaX</source>
            <description>Info loker terbaru bagian packing.</description>
          </item>
        </channel></rss>"""
        articles, rej = parse_google_news_rss(
            rss_xml, target_query="tren baju 2025", stream_type="keyword",
            include_rules="linen; baju", exclude_rules="loker; lowongan"
        )
        self.assertEqual(len(articles), 1)
        self.assertEqual(rej, 1)
        self.assertEqual(articles[0]["platform"], "onm")
        self.assertEqual(articles[0]["post_type"], "article")

        self.assertEqual(YouTubeIngestionAgent().platform_name, "youtube")
        self.assertEqual(ONMIngestionAgent().platform_name, "onm")

    def test_custom_industries_and_cross_platform_snapshots(self):
        industries = get_available_industries()
        self.assertIn("beauty_skincare", industries)
        self.assertIn("education_community", industries)
        self.assertIn("fashion_konveksi", industries)
        self.assertIn("fnb_retail", industries)

        self.assertEqual(get_domain_label("custom:Klinik Kecantikan"), "Klinik Kecantikan")
        self.assertEqual(get_domain_config("beauty_skincare").domain_name, "Beauty, Skincare & Kosmetik")

        custom_cfg = get_domain_config("custom:Klinik Kecantikan")
        self.assertEqual(custom_cfg.domain_name, "Klinik Kecantikan")

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        SessionLocalTest = sessionmaker(bind=engine)
        db = SessionLocalTest()
        try:
            ws = Workspace(
                workspace_id="test_ws",
                name="Test Brand",
                domain_type="custom:Klinik Kecantikan",
            )
            db.add(ws)
            db.commit()
            db.refresh(ws)

            now = datetime.datetime.utcnow()
            db.add_all([
                ProfileSnapshot(
                    workspace_id=ws.id, platform="instagram", username="brand_same",
                    brand_type="own", followers_count=12000, captured_at=now
                ),
                ProfileSnapshot(
                    workspace_id=ws.id, platform="tiktok", username="brand_same",
                    brand_type="own", followers_count=55000, captured_at=now
                ),
                Post(
                    workspace_id=ws.id, post_id="ig_1", platform="instagram",
                    brand_name="brand_same", brand_type="own", content_text="IG post",
                    likes_count=120, comments_count=15, views_count=0,
                    posted_at=now - datetime.timedelta(days=1),
                ),
                Post(
                    workspace_id=ws.id, post_id="tt_1", platform="tiktok",
                    brand_name="brand_same", brand_type="own", content_text="TikTok video",
                    likes_count=550, comments_count=40, views_count=15000,
                    posted_at=now - datetime.timedelta(days=1),
                ),
            ])
            db.commit()

            analytics = compute_workspace_analytics(db, ws.id)
            comp_df = analytics["account_comparison_df"]
            self.assertEqual(len(comp_df), 2)
            self.assertIn("Platform", comp_df.columns)

            ig_row = comp_df[comp_df["Platform"] == "Instagram"].iloc[0]
            tt_row = comp_df[comp_df["Platform"] == "Tiktok"].iloc[0]
            self.assertEqual(int(ig_row["Followers"]), 12000)
            self.assertEqual(int(tt_row["Followers"]), 55000)
            self.assertEqual(int(analytics["kpis"]["total_followers"]), 67000)
        finally:
            db.close()

        self.assertTrue(_detect_ig_private_profile("fajaaa.r\n414 pengikut\nProfil ini privat"))
        self.assertTrue(_detect_ig_private_profile("This account is private"))
        self.assertFalse(_detect_ig_private_profile("1134 posts 20.6K followers"))

    def test_multiplatform_expansion_yt_likes_and_ownership_protection(self):
        # 1. Multi-platform target expansion (plain + prefix + URL + ONM auto-keyword)
        expanded = expand_multiplatform_inputs(
            "majakoffie, tt:majakoffie.id, https://www.youtube.com/@kopichannel, #kopibandung",
            selected_platforms=["instagram", "onm"],
            explicit_stream_type="account"
        )
        triples = [(x["platform"], x["stream_type"], x["username"]) for x in expanded]
        self.assertIn(("instagram", "account", "majakoffie"), triples)
        self.assertIn(("onm", "keyword", "majakoffie"), triples)  # ONM auto-converts account -> keyword
        self.assertIn(("tiktok", "account", "majakoffie.id"), triples)
        self.assertIn(("youtube", "account", "kopichannel"), triples)
        self.assertIn(("instagram", "hashtag", "#kopibandung"), triples)
        self.assertIn(("onm", "hashtag", "#kopibandung"), triples)

        # 2. YouTube buttonViewModel LIKE + human dateText & missing date returns None (no fake utcnow)
        yt_html = '''
        <html><head><meta name="title" content="Review Kopi"><meta itemprop="interactionCount" content="468400"></head>
        <body><script>var ytInitialData = {"contents": {"likeButtonViewModel": {"buttonViewModel": {"iconName": "LIKE", "title": "6,3\\u00a0rb"}}, "dateText": {"simpleText": "15 Apr 2025"}}};</script></body></html>
        '''
        meta = _parse_yt_watch_metadata(yt_html)
        self.assertEqual(meta["likes"], 6300)
        self.assertEqual(meta["views"], 468400)
        self.assertEqual(meta["published_dt"], datetime.datetime(2025, 4, 15))

        meta_no_date = _parse_yt_watch_metadata("<html><head><meta name='title' content='No Date'></head></html>")
        self.assertIsNone(meta_no_date["published_dt"])
        self.assertEqual(_parse_human_yt_date("Ditayangkan 3 Agu 2024"), datetime.datetime(2024, 8, 3))

        # 3. ONM missing pubDate returns None & skips when date_from filter is active; captures media author_username
        self.assertIsNone(_parse_rss_pubdate(None))
        rss_nodate = """<?xml version="1.0"?><rss version="2.0"><channel>
          <item><title>Berita Tanpa Tanggal</title><link>https://news.example/1</link><source>Tirto.id</source></item>
          <item><title>Berita Valid Kopi</title><link>https://news.example/2</link><pubDate>Sun, 23 Nov 2026 07:00:00 GMT</pubDate><source>Kompas.com</source></item>
        </channel></rss>"""
        arts_filtered, _ = parse_google_news_rss(
            rss_nodate, "kopi", date_from=datetime.date(2026, 11, 1), date_to=datetime.date(2026, 11, 30)
        )
        self.assertEqual(len(arts_filtered), 1)
        self.assertEqual(arts_filtered[0]["author_username"], "Kompas.com")

        # 4. IG author extraction & official account ownership protection against hashtag hijack
        self.assertEqual(
            _extract_ig_post_author('120 likes, 4 comments - kreator_kopi on Nov 10, 2026: "Mantap"', "https://www.instagram.com/p/ABC/", None, "#kopibandung"),
            "kreator_kopi"
        )

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        SessionT = sessionmaker(bind=engine)
        db = SessionT()
        try:
            ws = Workspace(workspace_id="ws_guard", name="Guard WS", domain_type="fnb_retail")
            db.add(ws)
            db.commit()
            db.refresh(ws)

            ag_ig = InstagramIngestionAgent()
            # First: saved as official brand account post ('own', 'account')
            ag_ig.scrape_account_playwright = lambda *a, **kw: None  # not called directly below
            p_official = Post(
                workspace_id=ws.id, post_id="IG_SAME123", platform="instagram",
                brand_name="majakoffie", author_username="majakoffie",
                brand_type="own", source_stream_type="account",
                content_text="Menu baru Maja", likes_count=50, comments_count=5,
                posted_at=datetime.datetime(2026, 11, 20, 9, 0)
            )
            db.add(p_official)
            db.commit()

            # Simulate hashtag stream encountering the exact same post_id with higher updated likes
            from unittest.mock import patch
            fake_hashtag_scrape = [{
                "post_id": "IG_SAME123",
                "post_type": "post",
                "post_url": "https://www.instagram.com/p/SAME123/",
                "author_username": "majakoffie",
                "hashtags": ["#kopibandung"],
                "mentions": [],
                "platform": "instagram",
                "brand_name": "#kopibandung",
                "source_stream_type": "hashtag",
                "content_text": "Menu baru Maja #kopibandung",
                "timestamp": "2026-11-20T09:00:00",
                "metrics": {"likes": 88, "comments": 9, "views": 0},
                "extracted_comments": []
            }]
            with patch("src.ingestion.agents.ig_agent.run_async_on_windows", return_value=fake_hashtag_scrape):
                ag_ig.last_profile_data = None
                ag_ig.last_rejected_by_oa = 0
                ag_ig.last_run_status = {"status": "ok", "message": ""}
                ag_ig.ingest_account_to_db(
                    db=db, workspace_id="ws_guard", target_account="#kopibandung",
                    brand_type="competitor", stream_type="hashtag"
                )

            refreshed = db.query(Post).filter(Post.post_id == "IG_SAME123").first()
            self.assertEqual(refreshed.brand_name, "majakoffie")
            self.assertEqual(refreshed.brand_type, "own")
            self.assertEqual(refreshed.source_stream_type, "account")
            self.assertEqual(refreshed.likes_count, 88)
            self.assertEqual(refreshed.author_username, "majakoffie")
        finally:
            db.close()

    def test_brand_content_identity_report_and_recommendations(self):
        self.assertEqual(
            classify_content_pillar("Coffee Ride H-1 GranFondo! See you tomorrow", ["#GranFondoSumedang"]),
            "Event, Aktivasi & Komunitas"
        )
        self.assertEqual(
            classify_content_pillar("Promo diskon 30% paket hemat hari ini!", ["#promo"]),
            "Promo & Penawaran"
        )
        self.assertEqual(
            classify_content_pillar("Menu signature espresso & manual brew terbaru kami", ["#kopi"]),
            "Produk, Menu & Showcase"
        )

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        SessionB = sessionmaker(bind=engine)
        db = SessionB()
        try:
            ws = Workspace(workspace_id="ws_brand_rep", name="Kopi Test", domain_type="fnb_retail")
            db.add(ws)
            db.commit()
            db.refresh(ws)

            now = datetime.datetime(2026, 12, 5, 7, 0)
            db.add(ProfileSnapshot(
                workspace_id=ws.id,
                platform="instagram",
                username="kopitest",
                brand_type="own",
                full_name="Kopi Test",
                bio_text="Your Favourite Warm Place\nOperational Hours : 07.30 - 23.00\nWhatsapp : +62812-3456-7890",
                followers_count=5000,
                captured_at=now,
            ))
            p1 = Post(
                workspace_id=ws.id, post_id="IG_B1", platform="instagram",
                brand_name="kopitest", brand_type="own", post_type="post",
                content_text="See you tomorrow for Coffee Ride H-1 GranFondo! #kopitest #granfondo",
                hashtags=["#kopitest", "#granfondo"], mentions=[],
                likes_count=220, comments_count=12, views_count=0,
                posted_at=now - datetime.timedelta(days=2),
            )
            p2 = Post(
                workspace_id=ws.id, post_id="IG_B2", platform="instagram",
                brand_name="kopitest", brand_type="own", post_type="reel",
                content_text="Rute 120KM siap gaskeun guys! Who's Ready?! #kopitest #granfondo",
                hashtags=["#kopitest", "#granfondo"], mentions=[],
                likes_count=150, comments_count=6, views_count=3200,
                posted_at=now - datetime.timedelta(days=1),
            )
            pc = Post(
                workspace_id=ws.id, post_id="IG_C1", platform="instagram",
                brand_name="saingancafe", brand_type="competitor", post_type="post",
                content_text="Menu latte baru & promo diskon spesial! @partner_lokal #cafebandung",
                hashtags=["#saingancafe", "#cafebandung"], mentions=["@partner_lokal"],
                likes_count=190, comments_count=10, views_count=0,
                posted_at=now - datetime.timedelta(days=1),
            )
            db.add_all([p1, p2, pc])
            db.commit()
            db.refresh(p1)

            c1 = Comment(
                workspace_id=ws.id, post_id=p1.id, comment_id="C_1",
                author="pembeli1", text_raw="Kak harga menu kopinya berapa dan lokasi dimana?",
                text_clean="harga menu kopi berapa lokasi dimana", is_brand_reply=False,
                commented_at=now
            )
            db.add(c1)
            db.commit()

            analytics = compute_workspace_analytics(db, ws.id)
            bi = analytics["brand_intelligence"]
            self.assertTrue(bi["has_data"])
            self.assertEqual(bi["content_strategy"]["dominant_pillar"], "Event, Aktivasi & Komunitas")
            self.assertTrue(len(bi["brand_identity"]["bio_audits"]) == 1)
            self.assertGreaterEqual(bi["brand_identity"]["bio_audits"][0]["completeness_score"], 50)
            self.assertTrue(len(bi["competitor_gaps"]) >= 1)
            self.assertTrue(len(bi["recommendations"]) >= 3)

            md = build_markdown_report(analytics, "Kopi Test", "30 Hari Terakhir")
            self.assertIn("Brand Content & Identity Report — Kopi Test", md)
            self.assertIn("Cara Brand Sendiri Membuat Konten", md)
            self.assertIn("Audit Citra & Tampilan Branding", md)
            self.assertIn("Saran Konten Konkret", md)
            self.assertIn("#cafebandung", md)

            ans = answer_ai_assistant_question("Bagaimana cara brand membuat konten dan saran konten?", analytics, "Kopi Test")
            self.assertIn("Persona Saat Ini", ans["answer"])
            self.assertIn("Saran Konten Konkret", ans["answer"])
        finally:
            db.close()

    def test_overview_deep_insights_saves_shares_overlap_and_sla(self):
        # 1. TikTok normalization captures shares, saves, duration, cover, and audio
        tt_raw = {
            "id": "99887766",
            "desc": "Review menu kopi latte terenak? #kopi",
            "createTime": 1764000000,
            "author": {"uniqueId": "kopihits"},
            "stats": {"diggCount": 400, "commentCount": 25, "playCount": 12000, "shareCount": 35, "collectCount": 80},
            "video": {"duration": 28, "cover": "https://cdn.example/cover.jpg"},
            "music": {"title": "Lagu Santai Sore", "authorName": "Indie Band"},
        }
        tt_norm = _normalize_tiktok_item(tt_raw, "kopihits", "account")
        self.assertEqual(tt_norm["metrics"]["shares"], 35)
        self.assertEqual(tt_norm["metrics"]["saves"], 80)
        self.assertEqual(tt_norm["duration_sec"], 28)
        self.assertEqual(tt_norm["thumbnail_url"], "https://cdn.example/cover.jpg")
        self.assertIn("Lagu Santai Sore", tt_norm["audio_info"])

        # 2. YouTube watch metadata captures duration_sec and og:image thumbnail
        yt_h = '<html><head><meta name="title" content="Tes"><meta property="og:image" content="https://i.ytimg.com/vi/abc/hq.jpg"></head><body>"lengthSeconds":"145"</body></html>'
        yt_m = _parse_yt_watch_metadata(yt_h)
        self.assertEqual(yt_m["duration_sec"], 145)
        self.assertEqual(yt_m["thumbnail_url"], "https://i.ytimg.com/vi/abc/hq.jpg")

        # 3. Overview Deep Insights: Unanswered Leads, Reply SLA, Superfans, Audience Overlap, Formula & Duration
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        SessionO = sessionmaker(bind=engine)
        db = SessionO()
        try:
            ws = Workspace(workspace_id="ws_ov_deep", name="Deep Overview WS", domain_type="fnb_retail")
            db.add(ws)
            db.commit()
            db.refresh(ws)

            t0 = datetime.datetime(2026, 12, 5, 8, 0)
            p_unans = Post(
                workspace_id=ws.id, post_id="TT_1", platform="tiktok",
                brand_name="kopikita", brand_type="own", post_type="video",
                content_text="Menu kopi baru siapa yang mau coba? @partner_kolab #kopikita",
                hashtags=["#kopikita"], mentions=["@partner_kolab"],
                likes_count=200, comments_count=10, views_count=5000,
                shares_count=15, saves_count=45, duration_sec=25,
                thumbnail_url="https://cdn.example/c1.jpg", audio_info="Sound Viral A",
                posted_at=t0,
            )
            p_ans = Post(
                workspace_id=ws.id, post_id="IG_2", platform="instagram",
                brand_name="kopikita", brand_type="own", post_type="carousel",
                content_text="Promo paket hemat akhir pekan",
                hashtags=["#promo"], mentions=[],
                likes_count=100, comments_count=4, views_count=0,
                posted_at=t0 + datetime.timedelta(hours=1),
            )
            p_comp = Post(
                workspace_id=ws.id, post_id="IG_3", platform="instagram",
                brand_name="kopisaingan", brand_type="competitor", post_type="post",
                content_text="Vibes sore di kafe",
                hashtags=["#kafe"], mentions=[],
                likes_count=80, comments_count=3, views_count=0,
                posted_at=t0 + datetime.timedelta(hours=2),
            )
            db.add_all([p_unans, p_ans, p_comp])
            db.commit()
            db.refresh(p_unans)
            db.refresh(p_ans)
            db.refresh(p_comp)

            db.add_all([
                # Unanswered lead on p_unans by @netizen_irisan
                Comment(
                    workspace_id=ws.id, post_id=p_unans.id, comment_id="CM_1",
                    author="netizen_irisan", text_raw="Kak harga menu kopinya berapa dan lokasi dimana?",
                    text_clean="harga menu kopi berapa lokasi dimana", is_brand_reply=False,
                    commented_at=t0 + datetime.timedelta(minutes=30),
                ),
                # Answered question on p_ans + admin reply 2 hours later
                Comment(
                    workspace_id=ws.id, post_id=p_ans.id, comment_id="CM_2",
                    author="pelanggan_setia", text_raw="Jam buka hari minggu jam berapa min?",
                    text_clean="jam buka minggu jam berapa", is_brand_reply=False,
                    commented_at=t0 + datetime.timedelta(hours=2),
                ),
                Comment(
                    workspace_id=ws.id, post_id=p_ans.id, comment_id="CM_3",
                    author="kopikita", text_raw="Halo kak, kami buka jam 08.00 WIB ya!",
                    text_clean="halo buka jam", is_brand_reply=True,
                    commented_at=t0 + datetime.timedelta(hours=4),
                ),
                # Same @netizen_irisan also comments on competitor post -> Audience Overlap!
                Comment(
                    workspace_id=ws.id, post_id=p_comp.id, comment_id="CM_4",
                    author="netizen_irisan", text_raw="Tempatnya lumayan enak",
                    text_clean="tempatnya lumayan enak", is_brand_reply=False,
                    commented_at=t0 + datetime.timedelta(hours=3),
                ),
            ])
            db.commit()

            an = compute_workspace_analytics(db, ws.id)
            self.assertEqual(an["kpis"]["total_saves"], 45)
            self.assertEqual(an["kpis"]["total_shares"], 15)

            ov = an["overview_insights"]
            self.assertEqual(ov["response_sla"]["avg_reply_hours"], 2.0)
            self.assertEqual(ov["response_sla"]["unanswered_own_count"], 1)
            self.assertEqual(len(ov["unanswered_leads_df"]), 1)
            self.assertEqual(ov["unanswered_leads_df"].iloc[0]["Penulis"], "@netizen_irisan")

            self.assertEqual(len(ov["audience_overlap_df"]), 1)
            self.assertEqual(ov["audience_overlap_df"].iloc[0]["Akun Audiens"], "@netizen_irisan")
            self.assertFalse(ov["pillar_comparison_df"].empty)
            self.assertFalse(ov["content_formula_df"].empty)
            self.assertFalse(ov["duration_insights_df"].empty)
            self.assertFalse(ov["top_audio_df"].empty)

            # Verify CAROUSEL format filter works cleanly
            an_car = compute_workspace_analytics(db, ws.id, format_filter="CAROUSEL")
            self.assertEqual(an_car["kpis"]["total_posts"], 1)
        finally:
            db.close()

    def test_public_persona_mbti_cache_leads_and_fastapi(self):
        from contextlib import contextmanager
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from sqlalchemy.pool import StaticPool
        import src.public_web.server as pub_server

        # 1. Verify all 16 MBTI codes exist + benchmark tier values
        self.assertEqual(len(SOCIAL_MBTI_CATALOG), 16)
        self.assertEqual(get_follower_tier_benchmark("instagram", 5000)["tier_label"], "Nano (<10K)")
        self.assertEqual(get_follower_tier_benchmark("tiktok", 45000)["benchmark_er"], 4.5)

        mbti = compute_social_mbti({
            "platform": "instagram",
            "video_pct": 66.7,
            "comment_to_like_pct": 6.5,
            "engage_cta_pct": 50.0,
            "commercial_pillar_pct": 20.0,
            "action_cta_pct": 10.0,
            "posts_per_week": 4.0,
            "spike_ratio": 1.3,
        })
        self.assertEqual(mbti["code"], "VESR")
        self.assertEqual(len(mbti["axes"]), 4)
        self.assertEqual(mbti["theme"]["family"], "ES")
        self.assertIn("#1D4446", mbti["theme"]["band_bg"])
        cisx_theme = compute_social_mbti({"platform": "instagram", "video_pct": 20.0})["theme"]
        self.assertNotEqual(mbti["theme"]["card_grad_start"], cisx_theme["card_grad_start"])

        # 2. Verify build_public_audit_payload from realistic scraped records (Zero-Dummy, use_ai=False)
        prof_sample = {
            "username": "kopisenja_pub",
            "full_name": "Kopi Senja",
            "bio_text": "Warm Coffee & Community\nBandung 08.00 - 22.00\nWA: +628123456789\nCek menu 👇 #kopisenja",
            "followers_count": 8500,
            "following_count": 210,
            "posts_count": 48,
        }
        posts_sample = [
            {
                "post_id": "IG_P1",
                "post_type": "reel",
                "post_url": "https://www.instagram.com/reel/P1/",
                "hashtags": ["#kopisenja", "#bandung"],
                "content_text": "Menu signature es kopi susu gula aren! Kalian tim less sugar?",
                "timestamp": "2026-12-07T07:00:00",
                "metrics": {"likes": 320, "comments": 24, "views": 4500},
            },
            {
                "post_id": "IG_P2",
                "post_type": "carousel",
                "post_url": "https://www.instagram.com/p/P2/",
                "hashtags": ["#kopisenja", "#promo"],
                "content_text": "Promo paket hemat bundling pagi! Klik link di bio buat reservasi.",
                "timestamp": "2026-12-08T11:00:00",
                "metrics": {"likes": 180, "comments": 10, "views": 0},
            },
        ]
        payload = build_public_audit_payload("instagram", "kopisenja_pub", prof_sample, posts_sample, use_ai=False)
        self.assertEqual(payload["profile"]["username"], "kopisenja_pub")
        self.assertIn(payload["mbti"]["code"], SOCIAL_MBTI_CATALOG)
        self.assertEqual(payload["metrics"]["tier_label"], "Nano (<10K)")
        self.assertGreater(payload["metrics"]["er_pct"], 0)
        self.assertGreaterEqual(payload["bio_audit"]["completeness_score"], 80)
        self.assertEqual(len(payload["top_posts"]), 2)
        self.assertEqual(len(payload["pro_teasers"]), 3)

        # 3. Verify 24h Cache hit + FastAPI endpoints (/api/health, /, /api/scan, /api/leads)
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        SessionMem = sessionmaker(bind=engine, expire_on_commit=False)

        @contextmanager
        def _fake_get_db():
            s = SessionMem()
            try:
                yield s
                s.commit()
            except Exception:
                s.rollback()
                raise
            finally:
                s.close()

        # Pre-seed 1 cache row directly to verify zero-scrape cache hit
        with _fake_get_db() as db_seed:
            db_seed.add(PublicAuditCache(
                platform="instagram",
                username="kopisenja_pub",
                payload_json=payload,
                scanned_at=datetime.datetime.utcnow(),
                hit_count=1,
            ))

        with patch("src.public_web.server.init_db", lambda: None), \
             patch("src.public_web.server.get_db", _fake_get_db):
            client = TestClient(pub_server.app)

            r_home = client.get("/")
            self.assertEqual(r_home.status_code, 200)
            self.assertIn("Social MBTI DNA", r_home.text)

            r_health = client.get("/api/health")
            self.assertEqual(r_health.status_code, 200)
            self.assertEqual(r_health.json()["status"], "ok")

            # Cache hit test via /api/scan
            r_scan = client.post("/api/scan", json={"platform": "instagram", "username": "@kopisenja_pub"})
            self.assertEqual(r_scan.status_code, 200)
            body_scan = r_scan.json()
            self.assertTrue(body_scan["ok"])
            self.assertTrue(body_scan["cached"])
            self.assertEqual(body_scan["data"]["mbti"]["code"], payload["mbti"]["code"])

            # Verify hit_count incremented
            with _fake_get_db() as db_chk:
                row_c = db_chk.query(PublicAuditCache).filter(PublicAuditCache.username == "kopisenja_pub").first()
                self.assertEqual(row_c.hit_count, 2)

            # Test private account friendly error mapping (mocked agent)
            async def _mock_private(self_ag, *a, **kw):
                self_ag.last_run_status = {"account": "akun_privat", "status": "private", "message": "Profil ini privat"}
                return []

            with patch.object(InstagramIngestionAgent, "scrape_account_playwright", new=_mock_private):
                with _fake_get_db() as db_priv:
                    res_priv = run_public_light_scan(db_priv, "instagram", "akun_privat", force_refresh=True, use_ai=False)
                    self.assertFalse(res_priv["ok"])
                    self.assertEqual(res_priv["error_code"], "private")
                    self.assertIn("PRIVAT", res_priv["message"])

            # Test Lead Capture -> DB + WhatsApp redirect URL
            r_lead = client.post("/api/leads", json={
                "name": "Raka Owner",
                "contact_wa": "081234567890",
                "brand_or_account": "@kopisenja_pub",
                "platform": "instagram",
                "scanned_username": "kopisenja_pub",
                "package_interest": "Beli Laporan Brand Lengkap (Sekali Bayar)",
                "notes": "Bandingkan dengan 2 kafe kompetitor"
            })
            self.assertEqual(r_lead.status_code, 200)
            l_json = r_lead.json()
            self.assertTrue(l_json["ok"])
            self.assertIn("https://wa.me/", l_json["whatsapp_url"])
            self.assertIn("kopisenja_pub", l_json["whatsapp_url"])

            with _fake_get_db() as db_l:
                leads = db_l.query(PublicLead).all()
                self.assertEqual(len(leads), 1)
                self.assertEqual(leads[0].name, "Raka Owner")


if __name__ == "__main__":
    unittest.main()
