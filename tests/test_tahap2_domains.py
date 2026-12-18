"""
Tahap 2 Verification Test:
Validates Multi-Domain Architecture (Fashion Konveksi vs FnB Retail).
Proves dynamic NLP classification, domain attribute extraction,
and specialized 3-pillar prescriptive recommendations per industry.
"""

import sys
import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.database.connection import init_db, get_db
from src.database.models import Workspace, Post, Comment, CommentAnalysis, PrescriptiveRecommendation
from src.domains import get_domain_config, FashionKonveksiDomain, FnBRetailDomain
from src.nlp.classifiers import IntentClassifier
from src.nlp.preprocessor import TextPreprocessor
from src.nlp.aggregator import IntelligenceAggregator
from src.engine.recommender import PrescriptiveEngine

def test_tahap2():
    print("=" * 75)
    print("🚀 MEMULAI VERIFIKASI TAHAP 2: MULTI-VERTICAL DOMAIN INTELLIGENCE")
    print("=" * 75)

    # 1. Reset DB Schema
    print("\n[Step 1] Reset & Inisialisasi Database...")
    init_db(drop_all=True)

    with get_db() as db:
        # 2. Setup Dua Workspace Berbeda Domain
        print("\n[Step 2] Membuat Dua Tenant Workspace Berbeda Vertikal...")
        ws_fashion = Workspace(
            workspace_id="ws_fashion_001",
            name="AeroCloth Konveksi & Brand",
            domain_type="fashion_konveksi",
            description="Tenant spesialis fashion konveksi"
        )
        ws_fnb = Workspace(
            workspace_id="ws_fnb_001",
            name="Kopi Senja Cafe & Eatery",
            domain_type="fnb_retail",
            description="Tenant spesialis kafe & kuliner"
        )
        db.add_all([ws_fashion, ws_fnb])
        db.commit()
        print(f"✓ Workspace 1: {ws_fashion.workspace_id} (Domain: {ws_fashion.domain_type})")
        print(f"✓ Workspace 2: {ws_fnb.workspace_id} (Domain: {ws_fnb.domain_type})")

        # 3. Validasi Resolusi Domain Config
        cfg_fashion = get_domain_config(ws_fashion.domain_type)
        cfg_fnb = get_domain_config(ws_fnb.domain_type)
        assert isinstance(cfg_fashion, FashionKonveksiDomain), "Domain fashion tidak sesuai"
        assert isinstance(cfg_fnb, FnBRetailDomain), "Domain F&B tidak sesuai"
        print(f"✓ Factory resolusi domain: {cfg_fashion.domain_name} & {cfg_fnb.domain_name}")

        preprocessor = TextPreprocessor()

        # 4. Ingest & Analisis Data Fashion
        print("\n[Step 3] Memproses Percakapan Domain FASHION & KONVEKSI...")
        classifier_fashion = IntentClassifier(cfg_fashion)

        post_fashion_own = Post(
            workspace_id=ws_fashion.id,
            post_id="POST_FASHION_01",
            platform="instagram",
            brand_name="AeroCloth",
            brand_type="own",
            product_category="Gamis Linen Premium",
            price_mentioned=199000,
            content_text="New Arrival Gamis Linen Premium warna Sage Green & Broken White!",
            posted_at=datetime.datetime.utcnow()
        )
        post_fashion_comp = Post(
            workspace_id=ws_fashion.id,
            post_id="POST_FASHION_02",
            platform="instagram",
            brand_name="KompetitorGamis",
            brand_type="competitor",
            product_category="Gamis Linen Premium",
            price_mentioned=149000,
            content_text="Gamis murah meriah cuma 140 ribuan!",
            posted_at=datetime.datetime.utcnow()
        )
        db.add_all([post_fashion_own, post_fashion_comp])
        db.flush()

        fashion_comments = [
            # Own: High Buying intent + Request Size XXL & Sage Green
            (post_fashion_own, "Min, berapa harganya? Ready size XXL warna Sage Green ga? Mau langsung checkout link bio", "c_fsh_01"),
            (post_fashion_own, "Ada ukuran XXL ga min? Kalo ada warna Sage Green mau beli 2 pcs buat seragam", "c_fsh_02"),
            (post_fashion_own, "Berapa min? Spill harga size XXL warna Sage Green dong", "c_fsh_03"),
            # Comp: Quality Friction (bahan menerawang & tipis)
            (post_fashion_comp, "Zonk beli di sini, bahannya nerawang parah dan tipis banget kayak saringan tahu!", "c_fsh_04"),
            (post_fashion_comp, "Kecewa bahannya nerawang tembus pandang, jahitan brodol miring!", "c_fsh_05"),
            (post_fashion_comp, "Kain tipis banget nerawang, nyesel beli di lapak ini", "c_fsh_06")
        ]

        for p, raw_text, cid in fashion_comments:
            clean, _ = preprocessor.process(raw_text)
            c = Comment(
                workspace_id=ws_fashion.id,
                post_id=p.id,
                comment_id=cid,
                author="buyer_fsh",
                text_raw=raw_text,
                text_clean=clean
            )
            db.add(c)
            db.flush()

            analysis = CommentAnalysis(
                workspace_id=ws_fashion.id,
                comment_id=c.id,
                buying_intent=classifier_fashion.classify_buying_intent(clean)["has_intent"],
                buying_intent_score=classifier_fashion.classify_buying_intent(clean)["score"],
                price_sensitivity=classifier_fashion.classify_price_sensitivity(clean)["sensitive"],
                friction_detected=classifier_fashion.classify_friction(clean)["friction_detected"],
                friction_category=classifier_fashion.classify_friction(clean)["category"],
                extracted_attributes=classifier_fashion.extract_attributes(raw_text, clean)
            )
            db.add(analysis)

        # 5. Ingest & Analisis Data F&B (Kafe)
        print("\n[Step 4] Memproses Percakapan Domain F&B / KAFE...")
        classifier_fnb = IntentClassifier(cfg_fnb)

        post_fnb_own = Post(
            workspace_id=ws_fnb.id,
            post_id="POST_FNB_01",
            platform="instagram",
            brand_name="Kopi Senja",
            brand_type="own",
            product_category="Kopi Susu Gula Aren",
            price_mentioned=25000,
            content_text="Kopi Susu favorit buat nemenin kerja sore ini di Kopi Senja!",
            posted_at=datetime.datetime.utcnow()
        )
        post_fnb_comp = Post(
            workspace_id=ws_fnb.id,
            post_id="POST_FNB_02",
            platform="instagram",
            brand_name="KedaiSebelah",
            brand_type="competitor",
            product_category="Kopi Susu Gula Aren",
            price_mentioned=20000,
            content_text="Kopi murah meriah se-Jabodetabek!",
            posted_at=datetime.datetime.utcnow()
        )
        db.add_all([post_fnb_own, post_fnb_comp])
        db.flush()

        fnb_comments = [
            # Own: Buying intent + Request Oat Milk & Less Sugar
            (post_fnb_own, "Bisa reservasi meja kafe buat 4 orang? Ada opsi oat milk less sugar ga buat kopi susu?", "c_fnb_01"),
            (post_fnb_own, "Min daftar menu dan harga berapa? Ada opsi oat milk less sugar?", "c_fnb_02"),
            (post_fnb_own, "Mau order katering kantor dong, ada varian oat milk less sugar?", "c_fnb_03"),
            # Comp: Quality Friction (slow service & porsi pelit)
            (post_fnb_comp, "Pelayanan lelet banget parah, nunggu 45 menit pesanan belum datang juga!", "c_fnb_04"),
            (post_fnb_comp, "Lelet banget pelayanannya, kasir tidak ramah dan pesanan salah!", "c_fnb_05"),
            (post_fnb_comp, "Porsi pelit banget dagingnya seuprit tidak kenyang!", "c_fnb_06")
        ]

        for p, raw_text, cid in fnb_comments:
            clean, _ = preprocessor.process(raw_text)
            c = Comment(
                workspace_id=ws_fnb.id,
                post_id=p.id,
                comment_id=cid,
                author="visitor_fnb",
                text_raw=raw_text,
                text_clean=clean
            )
            db.add(c)
            db.flush()

            analysis = CommentAnalysis(
                workspace_id=ws_fnb.id,
                comment_id=c.id,
                buying_intent=classifier_fnb.classify_buying_intent(clean)["has_intent"],
                buying_intent_score=classifier_fnb.classify_buying_intent(clean)["score"],
                price_sensitivity=classifier_fnb.classify_price_sensitivity(clean)["sensitive"],
                friction_detected=classifier_fnb.classify_friction(clean)["friction_detected"],
                friction_category=classifier_fnb.classify_friction(clean)["category"],
                extracted_attributes=classifier_fnb.extract_attributes(raw_text, clean)
            )
            db.add(analysis)

        db.commit()

        # 6. Verifikasi Ekstraksi Atribut Spesifik Vertikal
        print("\n[Step 5] Memverifikasi Hasil Ekstraksi Atribut NLP Berdasarkan Domain...")
        c1_fashion_analysis = db.query(CommentAnalysis).filter(CommentAnalysis.workspace_id == ws_fashion.id).first()
        fsh_attrs = c1_fashion_analysis.extracted_attributes
        print(f"✓ Fashion Atribut Terdeteksi: {fsh_attrs}")
        assert "sizes" in fsh_attrs and "XXL" in fsh_attrs["sizes"], "Gagal ekstrak ukuran XXL pada fashion"
        assert "colors" in fsh_attrs and "Sage Green" in fsh_attrs["colors"], "Gagal ekstrak warna Sage Green"

        c1_fnb_analysis = db.query(CommentAnalysis).filter(CommentAnalysis.workspace_id == ws_fnb.id).first()
        fnb_attrs = c1_fnb_analysis.extracted_attributes
        print(f"✓ F&B Atribut Terdeteksi: {fnb_attrs}")
        assert "tastes" in fnb_attrs and "Oat Milk" in fnb_attrs["tastes"], "Gagal ekstrak Oat Milk pada F&B"
        assert "tastes" in fnb_attrs and "Less Sugar" in fnb_attrs["tastes"], "Gagal ekstrak Less Sugar pada F&B"

        # 7. Evaluasi Prescriptive Recommendations per Domain
        print("\n[Step 6] Evaluasi Rekomendasi Preskriptif untuk Fashion Workspace...")
        engine_fashion = PrescriptiveEngine(db, workspace_id="ws_fashion_001")
        recs_fashion = engine_fashion.generate_all_prescriptions()
        print(f"✓ Rekomendasi Fashion Terbit ({len(recs_fashion)} kartu):")
        for r in recs_fashion:
            print(f"   - [{r.pillar}] {r.title}")
            print(f"     Action: {r.action_recommendation.splitlines()[0]}")

        # Pastikan rekomendasi fashion spesifik kain/nerawang/size
        fashion_titles = " ".join([r.title for r in recs_fashion])
        assert "Premium" in fashion_titles or "Size" in fashion_titles
        assert "Oat Milk" not in fashion_titles, "Kontaminasi domain F&B ke Fashion!"

        print("\n[Step 7] Evaluasi Rekomendasi Preskriptif untuk F&B Workspace...")
        engine_fnb = PrescriptiveEngine(db, workspace_id="ws_fnb_001")
        recs_fnb = engine_fnb.generate_all_prescriptions()
        print(f"✓ Rekomendasi F&B Terbit ({len(recs_fnb)} kartu):")
        for r in recs_fnb:
            print(f"   - [{r.pillar}] {r.title}")
            print(f"     Action: {r.action_recommendation.splitlines()[0]}")

        # Pastikan rekomendasi F&B spesifik layanan/oat milk/paket puas
        fnb_titles = " ".join([r.title for r in recs_fnb])
        assert "Oat Milk" in fnb_titles or "F&B" in fnb_titles or "Paket Puas" in fnb_titles
        assert "Gamis" not in fnb_titles, "Kontaminasi domain Fashion ke F&B!"

        print("\n" + "=" * 75)
        print("🎉 TAHAP 2 BERHASIL: MULTI-VERTICAL DOMAIN CONFIG & NLP TERBUKTI ADAPTIF!")
        print("=" * 75)

if __name__ == "__main__":
    test_tahap2()
