"""
Tahap 1 Verification Test:
Validates Multi-Workspace Database Schema & Automated Ingestion Agents
(Instagram, TikTok, Shopee).
"""

import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.database.connection import init_db, get_db
from src.database.models import Workspace, Post, Comment, CommentAnalysis, PrescriptiveRecommendation
from src.ingestion.agents import InstagramIngestionAgent, TikTokIngestionAgent, ShopeeIngestionAgent
from src.nlp.aggregator import IntelligenceAggregator
from src.engine.recommender import PrescriptiveEngine

def test_tahap1():
    print("=" * 70)
    print("🚀 MEMULAI VERIFIKASI TAHAP 1: DATABASE & AUTOMATED INGESTION AGENTS")
    print("=" * 70)

    # 1. Init Database Schema with fresh multi-tenant structure
    print("\n[Step 1] Inisialisasi Skema Database Multi-Tenant...")
    init_db(drop_all=True)

    with get_db() as db:
        # 2. Buat Multi-Workspace
        print("\n[Step 2] Membuat Workspace Terisolasi...")
        ws_fashion = Workspace(
            workspace_id="ws_fashion_001",
            name="AeroCloth Fashion Studio",
            domain_type="fashion_konveksi",
            description="Tenant utama riset kompetitor konveksi & fashion"
        )
        ws_fnb = Workspace(
            workspace_id="ws_fnb_001",
            name="Kopi Senja Chain",
            domain_type="fnb_retail",
            description="Tenant sekunder uji isolasi multi-tenant"
        )
        db.add_all([ws_fashion, ws_fnb])
        db.commit()
        print(f"✓ Workspace dibuat: {ws_fashion.workspace_id} & {ws_fnb.workspace_id}")

        # 3. Uji Agen Instagram
        print("\n[Step 3] Menjalankan Instagram Ingestion Agent...")
        ig_agent = InstagramIngestionAgent({"rate_limit_sec": 0.05})
        ig_res = ig_agent.ingest_account_to_db(
            db=db,
            workspace_id="ws_fashion_001",
            target_account="aerocloth_official",
            brand_type="own",
            product_category="Oversized Heavyweight T-Shirt",
            price_mentioned=149000,
            limit_posts=3,
            limit_comments_per_post=6
        )
        print(f"✓ IG Result: {ig_res}")

        # 4. Uji Agen TikTok
        print("\n[Step 4] Menjalankan TikTok Ingestion Agent...")
        tt_agent = TikTokIngestionAgent({"rate_limit_sec": 0.05})
        tt_res = tt_agent.ingest_account_to_db(
            db=db,
            workspace_id="ws_fashion_001",
            target_account="koleksimode_store",
            brand_type="competitor",
            product_category="Gamis Linen Premium",
            price_mentioned=189000,
            limit_posts=3,
            limit_comments_per_post=6
        )
        print(f"✓ TikTok Result: {tt_res}")

        # 5. Uji Agen Shopee
        print("\n[Step 5] Menjalankan Shopee Marketplace Agent...")
        shopee_agent = ShopeeIngestionAgent({"rate_limit_sec": 0.05})
        shopee_res = shopee_agent.ingest_account_to_db(
            db=db,
            workspace_id="ws_fashion_001",
            target_account="urbanbasic_mall",
            brand_type="competitor",
            product_category="Kulot Crinkle Flowy",
            price_mentioned=99000,
            limit_posts=3,
            limit_comments_per_post=6
        )
        print(f"✓ Shopee Result: {shopee_res}")

        # 6. Verifikasi Isolasi Multi-Tenant & Data Integrity
        print("\n[Step 6] Memverifikasi Isolasi Data Antar-Workspace...")
        posts_fashion = db.query(Post).filter(Post.workspace_id == ws_fashion.id).count()
        comments_fashion = db.query(Comment).filter(Comment.workspace_id == ws_fashion.id).count()
        analyses_fashion = db.query(CommentAnalysis).filter(CommentAnalysis.workspace_id == ws_fashion.id).count()

        posts_fnb = db.query(Post).filter(Post.workspace_id == ws_fnb.id).count()

        print(f"✓ Fashion Workspace: {posts_fashion} posts, {comments_fashion} comments, {analyses_fashion} analyses")
        print(f"✓ FnB Workspace (harus 0): {posts_fnb} posts")

        assert posts_fashion == (ig_res["posts_added"] + tt_res["posts_added"] + shopee_res["posts_added"])
        assert posts_fnb == 0, "Data bocor ke workspace lain!"
        assert analyses_fashion == comments_fashion, "Analisis NLP tidak sinkron dengan komentar!"

        # 7. Uji Intelligence Aggregator & Prescriptive Engine per Workspace
        print("\n[Step 7] Evaluasi Prescriptive Recommendations untuk Workspace Fashion...")
        aggregator = IntelligenceAggregator(db, workspace_id="ws_fashion_001")
        summary = aggregator.get_summary_metrics()
        print(f"✓ Metrics: Buying Leads={summary['buying_leads_detected']}, Frictions={summary['friction_incidents']}")

        engine = PrescriptiveEngine(db, workspace_id="ws_fashion_001")
        recs = engine.generate_all_prescriptions()
        print(f"✓ Rekomendasi Terbit: {len(recs)} kartu preskriptif")
        for idx, r in enumerate(recs[:3], 1):
            print(f"   [{idx}] {r.pillar} | {r.title}")
            print(f"       Action: {r.action_recommendation.splitlines()[0]}")
            print(f"       Impact: {r.financial_impact_est}")

        print("\n" + "=" * 70)
        print("🎉 TAHAP 1 SELESAI DENGAN SUKSES: POSTGRESQL MULTI-WORKSPACE & AGENTS VALID!")
        print("=" * 70)

if __name__ == "__main__":
    test_tahap1()
