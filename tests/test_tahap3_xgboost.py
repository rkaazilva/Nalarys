"""
Tahap 3 Verification Test:
Validates XGBoost Demand Forecasting & Prescriptive Recommendation Fusion.
Demonstrates training, metric evaluation, feature importance, DB persistence,
and qualitative + quantitative fusion in 3-Pillar action cards.
"""

import sys
import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.database.connection import init_db, get_db
from src.database.models import Workspace, Post, Comment, CommentAnalysis, DemandForecast, PrescriptiveRecommendation
from src.engine.forecaster import DemandForecaster
from src.engine.recommender import PrescriptiveEngine
from src.nlp.classifiers import IntentClassifier
from src.domains import get_domain_config

def test_tahap3_xgboost():
    print("=" * 80)
    print("🚀 MEMULAI VERIFIKASI TAHAP 3: XGBOOST DEMAND FORECASTING & FUSION")
    print("=" * 80)

    # 1. Reset Database Schema
    print("\n[Step 1] Inisialisasi Database...")
    init_db(drop_all=True)

    with get_db() as db:
        # 2. Setup Workspace
        print("\n[Step 2] Setup Workspace Fashion & F&B...")
        ws_fashion = Workspace(
            workspace_id="ws_fashion_001",
            name="AeroCloth Studio",
            domain_type="fashion_konveksi"
        )
        ws_fnb = Workspace(
            workspace_id="ws_fnb_001",
            name="Kopi Senja Cafe",
            domain_type="fnb_retail"
        )
        db.add_all([ws_fashion, ws_fnb])
        db.commit()

        # 3. Test Model XGBoost pada Fashion
        print("\n[Step 3] Melatih Model XGBoost untuk Kategori Fashion ('Gamis Linen Premium')...")
        forecaster = DemandForecaster()
        
        # Skenario 1: Surge / Lonjakan Permintaan
        res_surge = forecaster.run_forecast_pipeline(
            db=db,
            workspace_id="ws_fashion_001",
            category="Gamis Linen Premium",
            trend="surge",
            days=120,
            baseline_orders=40
        )
        print(f"✓ XGBoost Surge Pipeline Selesai:")
        print(f"   - Target Kategori      : {res_surge['category']}")
        print(f"   - Proyeksi Permintaan  : {res_surge['predicted_units']} pcs (14 hari ke depan)")
        print(f"   - Proyeksi Pertumbuhan : +{res_surge['predicted_growth_pct']}%")
        print(f"   - Rentang Kepercayaan  : {res_surge['confidence_interval']}")
        print(f"   - Metrik Model         : MAE={res_surge['metrics']['mae']}, RMSE={res_surge['metrics']['rmse']}, R²={res_surge['metrics']['r2_score']}")
        print(f"   - Top Fitur Berpengaruh: {res_surge['top_features']}")

        assert res_surge["metrics"]["r2_score"] >= 0.0, "R2 score tidak valid"
        assert res_surge["predicted_units"] > 0, "Prediksi units harus positif"

        # Skenario 2: Drop / Deadstock Risk
        print("\n[Step 4] Melatih Model XGBoost untuk Kategori Deadstock Risk ('Vest Rajut Vintage')...")
        res_drop = forecaster.run_forecast_pipeline(
            db=db,
            workspace_id="ws_fashion_001",
            category="Vest Rajut Vintage",
            trend="drop",
            days=120,
            baseline_orders=35
        )
        print(f"✓ XGBoost Drop Pipeline Selesai:")
        print(f"   - Target Kategori      : {res_drop['category']}")
        print(f"   - Proyeksi Permintaan  : {res_drop['predicted_units']} pcs")
        print(f"   - Proyeksi Pertumbuhan : {res_drop['predicted_growth_pct']}% (Kontraksi)")
        print(f"   - Metrik Model         : MAE={res_drop['metrics']['mae']}, R²={res_drop['metrics']['r2_score']}")

        # Skenario 3: F&B Surge
        print("\n[Step 5] Melatih Model XGBoost untuk Kategori F&B ('Kopi Susu Gula Aren')...")
        res_fnb = forecaster.run_forecast_pipeline(
            db=db,
            workspace_id="ws_fnb_001",
            category="Kopi Susu Gula Aren",
            trend="surge",
            days=120,
            baseline_orders=85
        )
        print(f"✓ F&B Forecast: {res_fnb['predicted_units']} cup (+{res_fnb['predicted_growth_pct']}%)")

        # 4. Verifikasi Database Persistence
        print("\n[Step 6] Verifikasi Tabel Database 'demand_forecasts'...")
        forecast_count_fashion = db.query(DemandForecast).filter(DemandForecast.workspace_id == ws_fashion.id).count()
        forecast_count_fnb = db.query(DemandForecast).filter(DemandForecast.workspace_id == ws_fnb.id).count()
        print(f"✓ Record tersimpan di DB: Fashion={forecast_count_fashion}, F&B={forecast_count_fnb}")
        assert forecast_count_fashion == 2, "Expected 2 forecasts for fashion"
        assert forecast_count_fnb == 1, "Expected 1 forecast for F&B"

        # 5. Ingest Minimal Social Conversations agar Prescriptive Engine bisa mengawinkan NLP + XGBoost
        print("\n[Step 7] Ingest Sinyal Medsos & Jalankan Prescriptive Fusion Engine...")
        cfg_fsh = get_domain_config("fashion_konveksi")
        clf_fsh = IntentClassifier(cfg_fsh)

        post_gamis = Post(
            workspace_id=ws_fashion.id,
            post_id="POST_FUSION_01",
            platform="instagram",
            brand_name="AeroCloth",
            brand_type="own",
            product_category="Gamis Linen Premium",
            price_mentioned=199000,
            content_text="Restock Gamis Linen!",
            posted_at=datetime.datetime.utcnow()
        )
        post_vest = Post(
            workspace_id=ws_fashion.id,
            post_id="POST_FUSION_02",
            platform="instagram",
            brand_name="AeroCloth",
            brand_type="own",
            product_category="Vest Rajut Vintage",
            price_mentioned=119000,
            content_text="Vest Rajut Vintage!",
            posted_at=datetime.datetime.utcnow()
        )
        db.add_all([post_gamis, post_vest])
        db.flush()

        # Add comments with buying intent & size request for Gamis
        for i in range(5):
            c_text = "Min ready size XXL warna Sage Green? Mau checkout sekarang juga!"
            c = Comment(workspace_id=ws_fashion.id, post_id=post_gamis.id, comment_id=f"CG_{i}", author="u", text_raw=c_text, text_clean=c_text.lower())
            db.add(c)
            db.flush()
            db.add(CommentAnalysis(
                workspace_id=ws_fashion.id,
                comment_id=c.id,
                buying_intent=True,
                buying_intent_score=0.9,
                extracted_attributes={"sizes": ["XXL"], "colors": ["Sage Green"]}
            ))

        # Add complaints for Vest Rajut
        for i in range(6):
            c_text = "Bahan panas gerah bgt dan jahitannya brodol miring, nyesel beli"
            c = Comment(workspace_id=ws_fashion.id, post_id=post_vest.id, comment_id=f"CV_{i}", author="u", text_raw=c_text, text_clean=c_text.lower())
            db.add(c)
            db.flush()
            db.add(CommentAnalysis(
                workspace_id=ws_fashion.id,
                comment_id=c.id,
                buying_intent=False,
                friction_detected=True,
                friction_category="stitching",
                extracted_attributes={}
            ))

        db.commit()

        # Run Prescriptive Engine with auto-fetched XGBoost forecasts
        engine = PrescriptiveEngine(db, workspace_id="ws_fashion_001")
        recs = engine.generate_all_prescriptions()
        print(f"\n✓ Terbit {len(recs)} Rekomendasi Preskriptif Terpadu (NLP + XGBoost):")
        
        found_fused_surge = False
        found_fused_drop = False

        for idx, r in enumerate(recs, 1):
            print(f"\n[{idx}] {r.pillar} | {r.title}")
            print(f"    Target : {r.target_brand} ({r.target_category})")
            print(f"    Fakta  : {r.what_happened}")
            print(f"    Aksi   : {r.action_recommendation.splitlines()[0]}")
            print(f"    Dampak : {r.financial_impact_est}")

            if "XGBoost" in r.what_happened and r.pillar == "UNMET_DEMAND":
                found_fused_surge = True
            if "XGBoost" in r.what_happened and r.pillar == "DEADSTOCK_MITIGATION":
                found_fused_drop = True

        assert found_fused_surge, "Pillar 2 harus memuat angka lonjakan kuantitatif XGBoost!"
        assert found_fused_drop, "Pillar 3 harus memuat angka kontraksi kuantitatif XGBoost!"

        print("\n" + "=" * 80)
        print("🎉 TAHAP 3 SUKSES: XGBOOST DEMAND FORECASTER & PRESCRIPTIVE FUSION TERVERIFIKASI!")
        print("=" * 80)

if __name__ == "__main__":
    test_tahap3_xgboost()
