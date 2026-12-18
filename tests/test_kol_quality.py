import datetime
import sys
import unittest
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.database.models import Base, Comment, CommentAnalysis, Post, ProfileSnapshot, Workspace
from src.engine.kol_quality import (
    ACCOUNTS_DF_COLUMNS,
    POD_SUSPECTS_DF_COLUMNS,
    compute_kol_audience_quality,
)


def _make_orm_post(
    pk: int,
    post_id: str,
    brand_name: str,
    platform: str = "instagram",
    stream_type: str = "account",
    likes: int = 500,
    comments_metric: int = 25,
    posted_at: datetime.datetime = None,
) -> Post:
    return Post(
        id=pk,
        workspace_id=1,
        post_id=post_id,
        platform=platform,
        brand_name=brand_name,
        brand_type="competitor",
        source_stream_type=stream_type,
        post_type="post",
        content_text="Konten produk dan cerita brand.",
        likes_count=likes,
        comments_count=comments_metric,
        views_count=0,
        shares_count=10,
        saves_count=15,
        posted_at=posted_at or datetime.datetime(2026, 12, 1, 10, 0, 0),
    )


def _make_orm_comment_row(
    pk: int,
    post_obj: Post,
    author: str,
    text: str,
    commented_at: datetime.datetime,
    is_brand_reply: bool = False,
    sentiment: str = "positive",
):
    c = Comment(
        id=pk,
        workspace_id=1,
        post_id=post_obj.id,
        comment_id=f"c_{pk}",
        author=author,
        text_raw=text,
        text_clean=text.lower(),
        is_brand_reply=is_brand_reply,
        commented_at=commented_at,
    )
    ca = CommentAnalysis(
        workspace_id=1,
        comment_id=pk,
        sentiment=sentiment,
        topic="Obrolan Umum",
    )
    return (c, ca, post_obj)


class TestKolAudienceQuality(unittest.TestCase):
    def test_empty_posts_returns_insufficient_data_without_fabrication(self):
        res = compute_kol_audience_quality([], [], [])
        self.assertFalse(res["has_data"])
        self.assertEqual(res["summary_status"], "INSUFFICIENT_DATA")
        self.assertEqual(list(res["accounts_df"].columns), ACCOUNTS_DF_COLUMNS)
        self.assertTrue(res["accounts_df"].empty)
        self.assertEqual(list(res["pod_suspects_df"].columns), POD_SUSPECTS_DF_COLUMNS)
        self.assertTrue(res["pod_suspects_df"].empty)
        self.assertEqual(res["account_details"], [])
        self.assertTrue(len(res["notes"]) >= 1)

    def test_organic_creator_scores_high_and_low_pod_risk(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        snaps = [
            ProfileSnapshot(
                workspace_id=1,
                platform="instagram",
                username="organic_creator",
                followers_count=25_000,
                following_count=650,
                posts_count=120,
                captured_at=base_dt,
            )
        ]
        posts = [
            _make_orm_post(1, "ig_1", "organic_creator", likes=620, comments_metric=28, posted_at=base_dt),
            _make_orm_post(2, "ig_2", "organic_creator", likes=540, comments_metric=22, posted_at=base_dt + datetime.timedelta(days=1)),
            _make_orm_post(3, "ig_3", "organic_creator", likes=710, comments_metric=34, posted_at=base_dt + datetime.timedelta(days=2)),
        ]
        diverse_comments = [
            ("rina_sari", "Bahannya adem banget pas dipakai seharian di kantor, warna olive masih ready?", 18),
            ("budi_santoso", "Kemarin beli ukuran L pas banget di badan, jahitannya juga rapi banget.", 65),
            ("maya_putri", "Kak apakah cabang Bandung ada stok varian lengan panjangnya?", 140),
            ("dimas_pratama", "Suka banget sama potongan kerahnya, nggak gampang lecek setelah dicuci.", 45),
            ("tiara_w", "Harga segini dengan kualitas linen begini jujur worth it banget sih.", 190),
            ("andi_kurnia", "Pengiriman ke Surabaya kemarin cuma dua hari sudah sampai dengan aman.", 320),
            ("sinta_dewi", "Tolong restock warna cream ukuran M dong min, udah nunggu dari minggu lalu.", 80),
            ("eko_widodo", "Detail kancingnya kelihatan premium, cocok dipakai acara semi formal.", 240),
        ]
        comment_rows = []
        for idx, (auth, txt, mins) in enumerate(diverse_comments, start=1):
            p_obj = posts[(idx - 1) % len(posts)]
            comment_rows.append(
                _make_orm_comment_row(
                    idx,
                    p_obj,
                    auth,
                    txt,
                    p_obj.posted_at + datetime.timedelta(minutes=mins),
                )
            )

        res = compute_kol_audience_quality(posts, comment_rows, snaps)
        self.assertTrue(res["has_data"])
        self.assertEqual(res["summary_status"], "OK")
        self.assertEqual(list(res["accounts_df"].columns), ACCOUNTS_DF_COLUMNS)

        detail = res["account_details"][0]
        self.assertEqual(detail["account"], "@organic_creator")
        self.assertGreaterEqual(detail["follower_authenticity_score"], 80)
        self.assertGreaterEqual(detail["comment_authenticity_score"], 80)
        self.assertEqual(detail["pod_risk_label"], "Rendah (Dominan Organik)")
        self.assertEqual(detail["audience_quality_label"], "Baik (Audiens Sehat)")
        self.assertFalse(detail["like_inflation_flag"])
        self.assertTrue(res["pod_suspects_df"].empty)

    def test_fake_followers_dead_er_flagged_low(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        snaps = [
            {
                "platform": "instagram",
                "username": "ghost_kol",
                "followers_count": 100_000,
                "following_count": 1200,
                "captured_at": base_dt,
            }
        ]
        # 100K followers, avg engagement ~50 => 0.05% ER (benchmark Mid-Tier IG = 1.3%)
        posts = [
            {
                "id": 1,
                "post_id": "p1",
                "platform": "instagram",
                "brand_name": "ghost_kol",
                "source_stream_type": "account",
                "likes_count": 45,
                "comments_count": 5,
                "posted_at": base_dt,
            },
            {
                "id": 2,
                "post_id": "p2",
                "platform": "instagram",
                "brand_name": "ghost_kol",
                "source_stream_type": "account",
                "likes_count": 48,
                "comments_count": 2,
                "posted_at": base_dt + datetime.timedelta(days=1),
            },
        ]
        res = compute_kol_audience_quality(posts, [], snaps)
        detail = res["account_details"][0]
        self.assertIsNotNone(detail["follower_authenticity_score"])
        self.assertLess(detail["follower_authenticity_score"], 50)
        self.assertIn("Risiko Tinggi", detail["follower_status"])
        self.assertIsNone(detail["comment_authenticity_score"])
        self.assertEqual(res["summary_status"], "PARTIAL")

    def test_bought_likes_inflation_flagged(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        snaps = [
            {
                "platform": "instagram",
                "username": "bought_likes_kol",
                "followers_count": 50_000,
                "following_count": 400,
                "captured_at": base_dt,
            }
        ]
        # 5,000 likes vs 4 comments per post -> 0.08% comment-to-like ratio
        posts = [
            {
                "id": 10,
                "post_id": "bl1",
                "platform": "instagram",
                "brand_name": "bought_likes_kol",
                "likes_count": 5000,
                "comments_count": 4,
                "posted_at": base_dt,
            },
            {
                "id": 11,
                "post_id": "bl2",
                "platform": "instagram",
                "brand_name": "bought_likes_kol",
                "likes_count": 5200,
                "comments_count": 5,
                "posted_at": base_dt + datetime.timedelta(days=2),
            },
        ]
        res = compute_kol_audience_quality(posts, [], snaps)
        detail = res["account_details"][0]
        self.assertTrue(detail["like_inflation_flag"])
        self.assertLess(detail["follower_authenticity_score"], 50)
        self.assertIn("Risiko Tinggi", detail["audience_quality_label"])

    def test_mass_following_farming_penalized(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        snaps = [
            {
                "platform": "instagram",
                "username": "follow_farmer",
                "followers_count": 2000,
                "following_count": 4800,  # > 3500 and > 1.8x followers
                "captured_at": base_dt,
            }
        ]
        posts = [
            {
                "id": 1,
                "post_id": "ff1",
                "platform": "instagram",
                "brand_name": "follow_farmer",
                "likes_count": 10,
                "comments_count": 1,
                "posted_at": base_dt,
            }
        ]
        res = compute_kol_audience_quality(posts, [], snaps)
        detail = res["account_details"][0]
        self.assertLess(detail["follower_authenticity_score"], 60)
        self.assertTrue(any("Following" in f for f in detail["follower_flags"]))

    def test_engagement_pod_arisan_detected_and_suspects_populated(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        snaps = [
            ProfileSnapshot(
                workspace_id=1,
                platform="instagram",
                username="pod_kol",
                followers_count=20_000,
                following_count=900,
                captured_at=base_dt,
            )
        ]
        posts = [
            _make_orm_post(101, "pod_1", "pod_kol", likes=450, comments_metric=20, posted_at=base_dt),
            _make_orm_post(102, "pod_2", "pod_kol", likes=460, comments_metric=20, posted_at=base_dt + datetime.timedelta(days=1)),
            _make_orm_post(103, "pod_3", "pod_kol", likes=440, comments_metric=20, posted_at=base_dt + datetime.timedelta(days=2)),
            _make_orm_post(104, "pod_4", "pod_kol", likes=470, comments_metric=20, posted_at=base_dt + datetime.timedelta(days=3)),
        ]
        pod_handles = ["arisan_1", "arisan_2", "arisan_3", "arisan_4", "arisan_5"]
        pod_phrases = ["Keren kak", "Mantap", "Nice!", "Keren kak", "Semangat terus"]
        comment_rows = []
        cid = 1
        for p_obj in posts:
            for offset_idx, (handle, text) in enumerate(zip(pod_handles, pod_phrases)):
                comment_rows.append(
                    _make_orm_comment_row(
                        cid,
                        p_obj,
                        handle,
                        text,
                        p_obj.posted_at + datetime.timedelta(seconds=15 + offset_idx * 10),
                    )
                )
                cid += 1

        res = compute_kol_audience_quality(posts, comment_rows, snaps)
        detail = res["account_details"][0]
        self.assertEqual(detail["burst_timing"], "Tersedia")
        self.assertGreaterEqual(detail["synchronized_burst_ratio"], 0.8)
        self.assertGreaterEqual(detail["repeat_ring_ratio"], 0.8)
        self.assertGreaterEqual(detail["generic_comment_ratio"], 0.8)
        self.assertLess(detail["comment_authenticity_score"], 45)
        self.assertEqual(detail["pod_risk_label"], "Tinggi (Indikasi Engagement Pod / Arisan)")

        suspects_df = res["pod_suspects_df"]
        self.assertEqual(len(suspects_df), 5)
        self.assertEqual(list(suspects_df.columns), POD_SUSPECTS_DF_COLUMNS)
        self.assertTrue((suspects_df["Jumlah Post Dikomentari"] == 4).all())

    def test_scrape_time_uniform_timestamps_do_not_false_positive_burst(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        scrape_dt = datetime.datetime(2026, 12, 5, 14, 30, 0)
        snaps = [
            ProfileSnapshot(
                workspace_id=1,
                platform="instagram",
                username="uniform_ts_kol",
                followers_count=15_000,
                following_count=500,
                captured_at=base_dt,
            )
        ]
        p1 = _make_orm_post(201, "ut_1", "uniform_ts_kol", likes=420, comments_metric=18, posted_at=base_dt)
        p2 = _make_orm_post(202, "ut_2", "uniform_ts_kol", likes=390, comments_metric=15, posted_at=base_dt + datetime.timedelta(days=1))

        # Case 1: All comments on p1 share identical scrape_dt; p2 comments match posted_at within < 1s
        comment_rows = [
            _make_orm_comment_row(1, p1, "user_a", "Bahannya lembut banget, warna hitam masih ada kak?", scrape_dt),
            _make_orm_comment_row(2, p1, "user_b", "Kemarin order size XL pas banget buat dipakai jalan.", scrape_dt),
            _make_orm_comment_row(3, p1, "user_c", "Pengiriman ke Jogja aman dan packingnya rapi sekali.", scrape_dt),
            _make_orm_comment_row(4, p2, "user_d", "Kalau beli dua potong ada potongan harga ongkir nggak?", p2.posted_at),
            _make_orm_comment_row(5, p2, "user_e", "Model lengannya bagus, cocok buat dipakai ke kantor.", p2.posted_at + datetime.timedelta(milliseconds=400)),
            _make_orm_comment_row(6, p2, "user_f", "Kapan restock ukuran S buat warna broken white kak?", p2.posted_at + datetime.timedelta(milliseconds=900)),
        ]

        res = compute_kol_audience_quality([p1, p2], comment_rows, snaps)
        detail = res["account_details"][0]
        self.assertEqual(detail["burst_timing"], "N/A")
        self.assertIsNone(detail["synchronized_burst_ratio"])
        self.assertEqual(detail["burst_valid_posts"], 0)
        self.assertEqual(detail["burst_excluded_posts"], 2)
        self.assertGreaterEqual(detail["comment_authenticity_score"], 85)
        self.assertEqual(detail["pod_risk_label"], "Rendah (Dominan Organik)")
        self.assertTrue(any("N/A" in n for n in res["notes"]))

    def test_non_account_streams_and_onm_have_na_follower_score(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        snaps = [
            # Even if a bogus snapshot existed, ONM/hashtag/keyword MUST return None for follower score
            {"platform": "onm", "username": "berita_kopi", "followers_count": 99_999, "captured_at": base_dt},
        ]
        posts = [
            _make_orm_post(301, "onm_1", "berita_kopi", platform="onm", stream_type="account", likes=10, comments_metric=6, posted_at=base_dt),
            _make_orm_post(302, "kw_1", "kopi bandung", platform="tiktok", stream_type="keyword", likes=120, comments_metric=6, posted_at=base_dt),
            _make_orm_post(303, "ht_1", "#kopihits", platform="instagram", stream_type="hashtag", likes=250, comments_metric=2, posted_at=base_dt),
        ]
        comment_rows = []
        cid = 1
        for p_obj in [posts[0], posts[1]]:
            for i in range(5):
                comment_rows.append(
                    _make_orm_comment_row(
                        cid,
                        p_obj,
                        f"reader_{p_obj.id}_{i}",
                        f"Setuju banget dengan ulasan kopi di artikel nomor {i} ini, sangat informatif.",
                        base_dt + datetime.timedelta(minutes=20 * (i + 1)),
                    )
                )
                cid += 1

        res = compute_kol_audience_quality(posts, comment_rows, snaps)
        self.assertTrue(res["has_data"])
        for detail in res["account_details"]:
            self.assertIsNone(detail["follower_authenticity_score"])
            self.assertEqual(detail["follower_authenticity_display"], "N/A")
            self.assertIsNone(detail["benchmark_er"])

        by_acc = {d["account"]: d for d in res["account_details"]}
        self.assertIsNotNone(by_acc["@berita_kopi"]["comment_authenticity_score"])
        self.assertIsNotNone(by_acc["kopi bandung"]["comment_authenticity_score"])
        self.assertIsNone(by_acc["#kopihits"]["comment_authenticity_score"])
        self.assertEqual(by_acc["#kopihits"]["audience_quality_label"], "N/A")

    def test_missing_snapshot_and_under_5_audience_comments_returns_na(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        p1 = _make_orm_post(401, "na_1", "no_snap_brand", likes=150, comments_metric=10, posted_at=base_dt)
        # 4 audience comments + 3 brand replies = only 4 audience comments (< 5 threshold!)
        comment_rows = [
            _make_orm_comment_row(1, p1, "aud_1", "Kak lokasinya sebelah mana ya?", base_dt + datetime.timedelta(minutes=5), is_brand_reply=False),
            _make_orm_comment_row(2, p1, "aud_2", "Buka sampai jam berapa kak?", base_dt + datetime.timedelta(minutes=15), is_brand_reply=False),
            _make_orm_comment_row(3, p1, "aud_3", "Menu signature-nya apa aja?", base_dt + datetime.timedelta(minutes=25), is_brand_reply=False),
            _make_orm_comment_row(4, p1, "aud_4", "Parkiran mobilnya luas nggak min?", base_dt + datetime.timedelta(minutes=35), is_brand_reply=False),
            _make_orm_comment_row(5, p1, "no_snap_brand", "Halo kak, kami di Jl. Riau ya!", base_dt + datetime.timedelta(minutes=40), is_brand_reply=True),
            _make_orm_comment_row(6, p1, "no_snap_brand", "Buka sampai jam 22.00 WIB kak.", base_dt + datetime.timedelta(minutes=42), is_brand_reply=True),
            _make_orm_comment_row(7, p1, "no_snap_brand", "Parkiran aman dan luas kak!", base_dt + datetime.timedelta(minutes=45), is_brand_reply=True),
        ]
        # Snapshot with 0 followers must also be treated as missing
        snaps = [
            ProfileSnapshot(workspace_id=1, platform="instagram", username="no_snap_brand", followers_count=0, captured_at=base_dt)
        ]

        res = compute_kol_audience_quality([p1], comment_rows, snaps)
        self.assertTrue(res["has_data"])
        self.assertEqual(res["summary_status"], "INSUFFICIENT_DATA")

        detail = res["account_details"][0]
        self.assertIsNone(detail["follower_authenticity_score"])
        self.assertEqual(detail["follower_status"], "N/A (Snapshot followers belum tersedia)")
        self.assertIsNone(detail["comment_authenticity_score"])
        self.assertEqual(detail["audience_comment_count"], 4)
        self.assertEqual(detail["pod_risk_label"], "N/A (Data komentar < 5)")
        self.assertEqual(detail["audience_quality_label"], "N/A")

        row = res["accounts_df"].iloc[0]
        self.assertTrue(pd.isna(row["Skor Keaslian Followers"]))
        self.assertTrue(pd.isna(row["Skor Komentar Organik"]))
        self.assertEqual(row["Status Kualitas"], "N/A")

    def test_mixed_timestamp_resolution_excludes_only_uniform_post(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        scrape_dt = datetime.datetime(2026, 12, 5, 16, 0, 0)
        snaps = [
            {"platform": "instagram", "username": "mixed_ts_kol", "followers_count": 20_000, "captured_at": base_dt}
        ]
        p1 = _make_orm_post(501, "mx_1", "mixed_ts_kol", likes=300, comments_metric=12, posted_at=base_dt)
        p2 = _make_orm_post(502, "mx_2", "mixed_ts_kol", likes=320, comments_metric=12, posted_at=base_dt + datetime.timedelta(days=1))
        # p1 has uniform scrape-time timestamps (must be excluded); p2 has real 60s pod burst
        comment_rows = [
            _make_orm_comment_row(1, p1, "org_1", "Review bahannya lengkap banget kak, terima kasih!", scrape_dt),
            _make_orm_comment_row(2, p1, "org_2", "Ukuran M masih tersedia di katalog Shopee kah?", scrape_dt),
            _make_orm_comment_row(3, p1, "org_3", "Warnanya sesuai ekspektasi pas datang kemarin.", scrape_dt),
            _make_orm_comment_row(4, p2, "pod_a", "Keren kak", p2.posted_at + datetime.timedelta(seconds=15)),
            _make_orm_comment_row(5, p2, "pod_b", "Mantap", p2.posted_at + datetime.timedelta(seconds=28)),
            _make_orm_comment_row(6, p2, "pod_c", "Nice", p2.posted_at + datetime.timedelta(seconds=42)),
        ]
        res = compute_kol_audience_quality([p1, p2], comment_rows, snaps)
        detail = res["account_details"][0]
        self.assertEqual(detail["burst_timing"], "Tersedia")
        self.assertEqual(detail["burst_valid_posts"], 1)
        self.assertEqual(detail["burst_excluded_posts"], 1)
        self.assertEqual(detail["synchronized_burst_ratio"], 1.0)

    def test_engagement_spike_concentration_and_dict_inputs(self):
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        snaps = [
            {"platform": "tiktok", "username": "spike_creator", "followers_count": 12_000, "following_count": 300, "captured_at": base_dt}
        ]
        # Median eng = 120, spike post = 1800 (15x median)
        posts = [
            {"id": 1, "post_id": "sp1", "platform": "tiktok", "brand_name": "spike_creator", "likes_count": 100, "comments_count": 10, "posted_at": base_dt},
            {"id": 2, "post_id": "sp2", "platform": "tiktok", "brand_name": "spike_creator", "likes_count": 110, "comments_count": 10, "posted_at": base_dt + datetime.timedelta(days=1)},
            {"id": 3, "post_id": "sp3", "platform": "tiktok", "brand_name": "spike_creator", "likes_count": 1750, "comments_count": 50, "posted_at": base_dt + datetime.timedelta(days=2)},
        ]
        # Pass single dicts and 2-tuples to test flexible comment_rows normalization
        comment_rows = [
            {"post_id": 1, "author": "pembeli_1", "text_raw": "Kainnya adem pas dicoba kemarin sore.", "commented_at": base_dt + datetime.timedelta(hours=1)},
            {"post_id": 2, "author": "pembeli_2", "text_raw": "Ada warna abu tua untuk ukuran L nggak min?", "commented_at": base_dt + datetime.timedelta(days=1, hours=2)},
            ({"post_id": 3, "author": "pembeli_3", "text_raw": "Pengiriman ke Bekasi cepat banget sehari sampai.", "commented_at": base_dt + datetime.timedelta(days=2, hours=1)}, posts[2]),
            ({"post_id": 3, "author": "pembeli_4", "text_raw": "Jahitan pinggirnya rapi, bakal repeat order.", "commented_at": base_dt + datetime.timedelta(days=2, hours=3)}, posts[2]),
            ({"post_id": 3, "author": "pembeli_5", "text_raw": "Harga masih masuk akal buat kualitas bahan begini.", "commented_at": base_dt + datetime.timedelta(days=2, hours=5)}, posts[2]),
        ]
        res = compute_kol_audience_quality(posts, comment_rows, snaps)
        detail = res["account_details"][0]
        self.assertGreaterEqual(detail["spike_ratio"], 10.0)
        self.assertTrue(any("lonjakan" in f.lower() for f in detail["follower_flags"]))
        self.assertEqual(detail["audience_comment_count"], 5)
        self.assertGreaterEqual(detail["comment_authenticity_score"], 85)

    def test_sqlalchemy_row_results_from_db_query_supported(self):
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=engine)
        SessionLocal = sessionmaker(bind=engine)
        base_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)

        with SessionLocal() as db:
            ws = Workspace(workspace_id="ws_kol_row", name="KOL Row Test", domain_type="fashion_konveksi")
            db.add(ws)
            db.flush()

            snap = ProfileSnapshot(
                workspace_id=ws.id,
                platform="instagram",
                username="row_creator",
                followers_count=22_000,
                following_count=500,
                captured_at=base_dt,
            )
            db.add(snap)

            p1 = Post(
                workspace_id=ws.id,
                post_id="ig_row_1",
                platform="instagram",
                brand_name="row_creator",
                brand_type="own",
                source_stream_type="account",
                post_type="post",
                content_text="Kemeja linen baru.",
                likes_count=550,
                comments_count=22,
                posted_at=base_dt,
            )
            db.add(p1)
            db.flush()

            samples = [
                ("pembeli_a", "Bahannya adem dan jahitannya rapi banget kak."),
                ("pembeli_b", "Ukuran M masih ready untuk warna sage nggak min?"),
                ("pembeli_c", "Kemarin pesan dua potong, pengiriman cepat sampai."),
                ("pembeli_d", "Suka model kerahnya, cocok buat ke kantor tiap hari."),
                ("pembeli_e", "Apakah ada varian lengan pendeknya juga kak?"),
            ]
            for idx, (auth, txt) in enumerate(samples, start=1):
                c = Comment(
                    workspace_id=ws.id,
                    post_id=p1.id,
                    comment_id=f"rc_{idx}",
                    author=auth,
                    text_raw=txt,
                    text_clean=txt.lower(),
                    is_brand_reply=False,
                    commented_at=base_dt + datetime.timedelta(minutes=idx * 25),
                )
                db.add(c)
                db.flush()
                db.add(CommentAnalysis(workspace_id=ws.id, comment_id=c.id, sentiment="positive", topic="Produk"))
            db.commit()

            posts = db.query(Post).filter(Post.workspace_id == ws.id).all()
            snaps = db.query(ProfileSnapshot).filter(ProfileSnapshot.workspace_id == ws.id).all()
            comment_rows = (
                db.query(Comment, CommentAnalysis, Post)
                .join(Post, Comment.post_id == Post.id)
                .outerjoin(CommentAnalysis, Comment.id == CommentAnalysis.comment_id)
                .filter(Post.workspace_id == ws.id)
                .all()
            )
            # Confirm SQLAlchemy 2.x returns Row (not tuple/list)
            self.assertFalse(isinstance(comment_rows[0], (tuple, list)))

            res = compute_kol_audience_quality(posts, comment_rows, snaps)
            self.assertTrue(res["has_data"])
            self.assertEqual(res["summary_status"], "OK")
            detail = res["account_details"][0]
            self.assertEqual(detail["audience_comment_count"], 5)
            self.assertGreaterEqual(detail["comment_authenticity_score"], 85)
            self.assertGreaterEqual(detail["follower_authenticity_score"], 85)

    def test_paginated_scrape_timestamps_around_last_scraped_at_excluded(self):
        posted_dt = datetime.datetime(2026, 12, 1, 10, 0, 0)
        scrape_dt = datetime.datetime(2026, 12, 8, 12, 0, 0)
        snaps = [
            {
                "platform": "youtube",
                "username": "yt_paginated",
                "followers_count": 15_000,
                "following_count": 50,
                "captured_at": scrape_dt,
            }
        ]
        post_scraped = {
            "id": 1,
            "post_id": "yt_p1",
            "platform": "youtube",
            "brand_name": "yt_paginated",
            "source_stream_type": "account",
            "likes_count": 300,
            "comments_count": 20,
            "posted_at": posted_dt,
            "last_scraped_at": scrape_dt,
        }
        # Comments recorded across paginated scrape requests (~3s apart) around last_scraped_at
        comment_rows_scrape = [
            (
                {
                    "id": i,
                    "post_id": 1,
                    "author": f"viewer_{i}",
                    "text_raw": f"Penjelasan menit ke-{i} tentang bahan linen sangat informatif dan jelas.",
                    "is_brand_reply": False,
                    "commented_at": scrape_dt + datetime.timedelta(seconds=(0 if i <= 3 else 4)),
                },
                None,
                post_scraped,
            )
            for i in range(1, 7)
        ]
        res_scrape = compute_kol_audience_quality([post_scraped], comment_rows_scrape, snaps)
        det_scrape = res_scrape["account_details"][0]
        self.assertEqual(det_scrape["burst_timing"], "N/A")
        self.assertIsNone(det_scrape["synchronized_burst_ratio"])
        self.assertEqual(det_scrape["burst_excluded_posts"], 1)
        self.assertGreaterEqual(det_scrape["comment_authenticity_score"], 85)

        # Genuine pod burst near posted_at (7 days before last_scraped_at) MUST still trigger burst detection
        post_real_burst = dict(post_scraped, id=2, post_id="yt_p2", brand_name="yt_pod")
        snaps_pod = [
            {
                "platform": "youtube",
                "username": "yt_pod",
                "followers_count": 15_000,
                "following_count": 50,
                "captured_at": scrape_dt,
            }
        ]
        comment_rows_real = [
            (
                {
                    "id": 10 + i,
                    "post_id": 2,
                    "author": f"pod_user_{i}",
                    "text_raw": "Keren kak" if i % 2 == 0 else "Mantap",
                    "is_brand_reply": False,
                    "commented_at": posted_dt + datetime.timedelta(seconds=10 * i),
                },
                None,
                post_real_burst,
            )
            for i in range(1, 7)
        ]
        res_real = compute_kol_audience_quality([post_real_burst], comment_rows_real, snaps_pod)
        det_real = res_real["account_details"][0]
        self.assertEqual(det_real["burst_timing"], "Tersedia")
        self.assertGreaterEqual(det_real["synchronized_burst_ratio"], 0.8)


if __name__ == "__main__":
    unittest.main()
