"""
Unit & Integration Tests for White-Label Client Deck Export (.pptx & .pdf) — Milestone 1.
Uses isolated in-memory SQLite DB (StaticPool) and never touches social_intelligence.db.
"""

import datetime
import io
import sys
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pandas as pd
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.database.models import Base, Comment, CommentAnalysis, Post, ProfileSnapshot, Workspace
from src.engine.report_exporter import (
    DEFAULT_BRANDING,
    build_pdf_report,
    build_pptx_report,
    validate_branding,
    validate_logo_bytes,
)
from src.engine.social_analytics import compute_workspace_analytics


def _make_sample_logo_bytes(fmt: str = "PNG", size=(240, 90), color=(14, 116, 144)) -> bytes:
    img = Image.new("RGB", size, color=color)
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _extract_pptx_all_text(pptx_bytes: bytes) -> str:
    texts = []
    with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as zf:
        slide_names = sorted(
            [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")],
            key=lambda s: int(s.replace("ppt/slides/slide", "").replace(".xml", "")),
        )
        for name in slide_names:
            root = ET.fromstring(zf.read(name))
            for elem in root.iter():
                if elem.tag.endswith("}t") and elem.text:
                    texts.append(elem.text)
    return "\n".join(texts)


class TestReportExporter(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(bind=self.engine)

    def tearDown(self):
        self.engine.dispose()

    def _build_populated_analytics(self, include_comp_followers: bool = False):
        db = self.SessionLocal()
        try:
            ws = Workspace(
                workspace_id="ws_export_test",
                name="Kopi Nusantara & Co",
                domain_type="fnb_retail",
            )
            db.add(ws)
            db.flush()

            now = datetime.datetime(2026, 12, 8, 10, 0, 0)
            # Own brand has followers snapshot; competitor intentionally missing if include_comp_followers=False
            db.add(
                ProfileSnapshot(
                    workspace_id=ws.id,
                    platform="instagram",
                    username="kopi_nusantara",
                    brand_type="own",
                    followers_count=12500,
                    following_count=210,
                    posts_count=85,
                    bio_text="Specialty Coffee Bandung & Jakarta | Open 08.00-22.00 | Order WA 08123456789 #kopinusantara",
                    captured_at=now,
                )
            )
            if include_comp_followers:
                db.add(
                    ProfileSnapshot(
                        workspace_id=ws.id,
                        platform="instagram",
                        username="kompetitor_kopi",
                        brand_type="competitor",
                        followers_count=25000,
                        captured_at=now,
                    )
                )

            p1 = Post(
                workspace_id=ws.id,
                post_id="IG_EXP_1",
                platform="instagram",
                brand_name="kopi_nusantara",
                author_username="kopi_nusantara",
                brand_type="own",
                post_type="reel",
                hashtags=["#kopinusantara", "#promo"],
                mentions=["@komunitas_kopi"],
                content_text="Promo kopi & teh spesial <Weekend> 50% off! Klik link di bio sekarang?",
                likes_count=320,
                comments_count=24,
                views_count=8900,
                posted_at=now - datetime.timedelta(days=2),
            )
            p2 = Post(
                workspace_id=ws.id,
                post_id="IG_EXP_2",
                platform="instagram",
                brand_name="kopi_nusantara",
                author_username="kopi_nusantara",
                brand_type="own",
                post_type="post",
                hashtags=["#kopinusantara"],
                content_text="Cerita biji arabika Gayo terbaru kami.",
                likes_count=110,
                comments_count=6,
                views_count=0,
                posted_at=now - datetime.timedelta(days=4),
            )
            p3 = Post(
                workspace_id=ws.id,
                post_id="IG_EXP_3",
                platform="instagram",
                brand_name="kopi_nusantara",
                author_username="kopi_nusantara",
                brand_type="own",
                post_type="carousel",
                hashtags=["#edukasi"],
                content_text="Tips menyeduh V60 di rumah tanpa alat mahal!",
                likes_count=95,
                comments_count=5,
                views_count=0,
                posted_at=now - datetime.timedelta(days=6),
            )
            p4 = Post(
                workspace_id=ws.id,
                post_id="IG_COMP_1",
                platform="instagram",
                brand_name="kompetitor_kopi",
                author_username="kompetitor_kopi",
                brand_type="competitor",
                post_type="post",
                hashtags=["#ngopibandung"],
                mentions=["@guest_barista"],
                content_text="Grand opening cabang baru di Bandung!",
                likes_count=210,
                comments_count=18,
                views_count=0,
                posted_at=now - datetime.timedelta(days=3),
            )
            db.add_all([p1, p2, p3, p4])
            db.flush()

            comments = [
                Comment(
                    workspace_id=ws.id,
                    post_id=p1.id,
                    comment_id="C_EXP_1",
                    author="pembeli_setia",
                    text_raw="Mantap banget rasanya, promo berlaku sampai kapan kak?",
                    is_brand_reply=False,
                    commented_at=now - datetime.timedelta(days=2),
                ),
                Comment(
                    workspace_id=ws.id,
                    post_id=p1.id,
                    comment_id="C_EXP_2",
                    author="kopi_nusantara",
                    text_raw="Berlaku sampai Minggu ya kak!",
                    is_brand_reply=True,
                    commented_at=now - datetime.timedelta(days=2),
                ),
                Comment(
                    workspace_id=ws.id,
                    post_id=p4.id,
                    comment_id="C_EXP_3",
                    author="pengunjung_2",
                    text_raw="Antriannya lama dan harganya mahal banget kecewa",
                    is_brand_reply=False,
                    commented_at=now - datetime.timedelta(days=3),
                ),
            ]
            db.add_all(comments)
            db.commit()

            analytics = compute_workspace_analytics(db, ws.id)
            return analytics
        finally:
            db.close()

    def test_branding_and_logo_validation(self):
        # Default fallback
        b_def = validate_branding(None)
        self.assertEqual(b_def["agency_name"], DEFAULT_BRANDING["agency_name"])
        self.assertEqual(b_def["primary_color"], "#303841")
        self.assertEqual(b_def["accent_color"], "#FF5722")
        self.assertIsNone(b_def["logo_bytes"])

        # Normalization of valid hex without '#' and JPEG -> PNG conversion
        jpeg_bytes = _make_sample_logo_bytes(fmt="JPEG", size=(1200, 600))
        b_custom = validate_branding(
            {
                "agency_name": "PT Analitika Agency",
                "client_name": "Kopi Nusantara",
                "primary_color": "1a2b3c",
                "accent_color": "BAD_HEX",
                "logo_bytes": jpeg_bytes,
                "footer_text": "Private Client Brief",
            }
        )
        self.assertEqual(b_custom["primary_color"], "#1A2B3C")
        self.assertEqual(b_custom["accent_color"], DEFAULT_BRANDING["accent_color"])
        self.assertEqual(b_custom["client_name"], "Kopi Nusantara")
        self.assertIsNotNone(b_custom["logo_bytes"])
        with Image.open(io.BytesIO(b_custom["logo_bytes"])) as norm_im:
            self.assertEqual(norm_im.format, "PNG")
            self.assertLessEqual(norm_im.width, 480)
            self.assertLessEqual(norm_im.height, 180)

        # Empty/None logo -> None
        self.assertIsNone(validate_logo_bytes(None))
        self.assertIsNone(validate_logo_bytes(b""))

        # Corrupt bytes -> ValueError
        with self.assertRaises(ValueError):
            validate_logo_bytes(b"not-an-image-at-all-12345")

    def test_pptx_generation_populated_with_logo_and_na(self):
        analytics = self._build_populated_analytics(include_comp_followers=False)
        logo_png = _make_sample_logo_bytes(fmt="PNG")
        branding = {
            "agency_name": "NoLimit Agency Pro",
            "client_name": "Kopi Nusantara Client",
            "primary_color": "#102A43",
            "accent_color": "#0284C7",
            "logo_bytes": logo_png,
            "footer_text": "Confidential Deck 2026",
        }

        pptx_bytes = build_pptx_report(
            analytics,
            workspace_name="Kopi Nusantara & Co",
            period_label="7 Hari Terakhir",
            branding=branding,
            _force_pure_ooxml=True,
        )
        self.assertIsInstance(pptx_bytes, bytes)
        self.assertGreater(len(pptx_bytes), 5000)

        # Verify ZIP & OOXML structure
        with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as zf:
            names = set(zf.namelist())
            required_parts = {
                "[Content_Types].xml",
                "_rels/.rels",
                "ppt/presentation.xml",
                "ppt/_rels/presentation.xml.rels",
                "ppt/slideMasters/slideMaster1.xml",
                "ppt/slideMasters/_rels/slideMaster1.xml.rels",
                "ppt/slideLayouts/slideLayout1.xml",
                "ppt/slideLayouts/_rels/slideLayout1.xml.rels",
                "ppt/theme/theme1.xml",
            }
            for req in required_parts:
                self.assertIn(req, names, f"Missing OOXML part: {req}")

            slide_files = [n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
            self.assertEqual(len(slide_files), 7)

            media_files = [n for n in names if n.startswith("ppt/media/image") and n.endswith(".png")]
            self.assertGreaterEqual(len(media_files), 3)  # Logo + charts

            # Every XML and .rels file must parse cleanly
            for n in names:
                if n.endswith(".xml") or n.endswith(".rels"):
                    ET.fromstring(zf.read(n))

        extracted_text = _extract_pptx_all_text(pptx_bytes)
        self.assertIn("NOLIMIT AGENCY PRO", extracted_text.upper())
        self.assertIn("Kopi Nusantara Client", extracted_text)
        self.assertIn("7 Hari Terakhir", extracted_text)
        self.assertIn("N/A", extracted_text)  # missing competitor followers & absent KOL quality
        self.assertNotIn("**", extracted_text)  # markdown bold stripped cleanly

        # If python-pptx is installed in an external env, verify it opens cleanly too
        try:
            from pptx import Presentation

            prs = Presentation(io.BytesIO(pptx_bytes))
            self.assertEqual(len(prs.slides), 7)
        except ImportError:
            pass

    def test_pptx_and_pdf_with_kol_quality_populated(self):
        analytics = self._build_populated_analytics(include_comp_followers=False)
        analytics["kol_quality"] = {
            "has_data": True,
            "summary_status": "PARTIAL",
            "accounts_df": pd.DataFrame(
                [
                    {
                        "Akun": "@kopi_nusantara",
                        "Platform": "instagram",
                        "Followers": 12500,
                        "Avg ER (%)": 1.48,
                        "Skor Keaslian Followers": 88,
                        "Skor Komentar Organik": None,
                        "Indikasi Pod": "N/A (Data komentar < 5)",
                        "Status Kualitas": "Perlu Sampel Komentar",
                    }
                ]
            ),
            "notes": ["Jumlah komentar publik masih < 5 sehingga deteksi pod ditandai N/A."],
        }

        pptx_bytes = build_pptx_report(analytics, "Kopi Nusantara & Co", "30 Hari", branding={"agency_name": "Agency X"})
        pptx_text = _extract_pptx_all_text(pptx_bytes)
        self.assertIn("PARTIAL", pptx_text)
        self.assertIn("88/100", pptx_text)

        pdf_bytes = build_pdf_report(analytics, "Kopi Nusantara & Co", "30 Hari", branding={"agency_name": "Agency X"})
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 7)
        pdf_text = "\n".join(p.extract_text() or "" for p in reader.pages)
        self.assertIn("PARTIAL", pdf_text)
        self.assertIn("88/100", pdf_text)

    def test_pdf_generation_populated_with_logo_and_na(self):
        analytics = self._build_populated_analytics(include_comp_followers=False)
        logo_png = _make_sample_logo_bytes(fmt="PNG")
        branding = {
            "agency_name": "Agency Digital Nusantara",
            "client_name": "Brand Klien Kopi",
            "primary_color": "#0F172A",
            "accent_color": "#0E7490",
            "logo_bytes": logo_png,
            "footer_text": "Confidential Report",
        }

        pdf_bytes = build_pdf_report(
            analytics,
            workspace_name="Kopi Nusantara & Co",
            period_label="Semua Periode",
            branding=branding,
        )
        self.assertIsInstance(pdf_bytes, bytes)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))

        # Parse via pypdf
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 7)
        full_text_pypdf = "\n".join(p.extract_text() or "" for p in reader.pages)
        self.assertIn("AGENCY DIGITAL NUSANTARA", full_text_pypdf.upper())
        self.assertIn("Brand Klien Kopi", full_text_pypdf)
        self.assertIn("N/A", full_text_pypdf)
        self.assertNotIn("**", full_text_pypdf)

        # Parse via PyMuPDF (fitz) to check landscape A4 dimensions & embedded images
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            self.assertEqual(len(doc), 7)
            rect0 = doc[0].rect
            self.assertAlmostEqual(rect0.width, 842.0, delta=1.0)
            self.assertAlmostEqual(rect0.height, 595.0, delta=1.0)
            total_images = sum(len(doc[i].get_images()) for i in range(len(doc)))
            self.assertGreaterEqual(total_images, 4)  # logos + charts
        finally:
            doc.close()

    def test_empty_has_data_false_zero_dummy_policy(self):
        empty_analytics = {"has_data": False, "kpis": {}}
        branding = {"agency_name": "Clean Agency", "client_name": "Empty Client"}

        pptx_bytes = build_pptx_report(empty_analytics, "Empty WS", "7 Hari", branding=branding)
        with zipfile.ZipFile(io.BytesIO(pptx_bytes), "r") as zf:
            slide_files = [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
            self.assertEqual(len(slide_files), 1)
        pptx_txt = _extract_pptx_all_text(pptx_bytes)
        self.assertIn("Belum Ada Data Postingan", pptx_txt)
        self.assertIn("Empty Client", pptx_txt)
        self.assertIn("Strict Zero-Dummy Policy", pptx_txt)

        pdf_bytes = build_pdf_report(empty_analytics, "Empty WS", "7 Hari", branding=branding)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 1)
        pdf_txt = reader.pages[0].extract_text() or ""
        self.assertIn("Belum Ada Data Postingan", pdf_txt)
        self.assertIn("Empty Client", pdf_txt)
        self.assertIn("Strict Zero-Dummy Policy", pdf_txt)

    def test_invalid_logo_raises_value_error_in_builders(self):
        empty_analytics = {"has_data": False}
        bad_branding = {"logo_bytes": b"corrupt_not_an_image"}
        with self.assertRaises(ValueError):
            build_pptx_report(empty_analytics, "WS", "7 Hari", branding=bad_branding)
        with self.assertRaises(ValueError):
            build_pdf_report(empty_analytics, "WS", "7 Hari", branding=bad_branding)

    def test_nan_and_inf_metrics_render_na_without_crashing(self):
        analytics_nan = {
            "has_data": True,
            "kpis": {
                "total_posts": 2,
                "total_engagement": float("nan"),
                "median_engagement": float("inf"),
                "total_followers": float("nan"),
                "avg_engagement_rate": float("nan"),
                "total_talk_captured": 1,
                "admin_response_rate": 0.0,
                "post_per_week": 2.0,
            },
            "sentiment_counts": {"positive": float("nan"), "neutral": 0, "negative": 1},
            "pov_sentiment_counts": {"Netral / Umum": float("nan"), "Brand Kita: Positif": 1},
            "best_time_df": pd.DataFrame(
                [{"Jam (WIB)": float("nan"), "Median Engagement": 10.0, "Jumlah Post": float("nan")}]
            ),
            "best_day_df": pd.DataFrame(
                [{"Hari": float("nan"), "Median Engagement": float("nan"), "Jumlah Post": float("nan")}]
            ),
            "topic_counts_df": pd.DataFrame([{"Topik": "Produk", "Jumlah": float("nan")}]),
            "top_keywords_df": pd.DataFrame([{"Kata Kunci": "kopi", "Total": float("nan")}]),
        }
        pptx_bytes = build_pptx_report(analytics_nan, "WS Edge Metrics", "7 Hari", _force_pure_ooxml=True)
        pptx_txt = _extract_pptx_all_text(pptx_bytes)
        self.assertIn("N/A", pptx_txt)
        self.assertNotRegex(pptx_txt.lower(), r"\bnan\b")

        pdf_bytes = build_pdf_report(analytics_nan, "WS Edge Metrics", "7 Hari")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 7)
        pdf_txt = "\n".join(p.extract_text() or "" for p in reader.pages)
        self.assertIn("N/A", pdf_txt)


if __name__ == "__main__":
    unittest.main()
