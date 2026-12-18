"""
Comprehensive End-to-End Pipeline Verification Test
Tests DB initialization, Mock data generation, Ingestion, NLP classification,
and Prescriptive Recommendation Engine under Multi-Workspace.
"""

import sys
from pathlib import Path

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.database.connection import init_db, get_db
from src.database.models import Workspace, Post, Comment, CommentAnalysis, PrescriptiveRecommendation
from src.ingestion.mock_generator import save_mock_files
from src.ingestion.file_loader import DataIngestionService
from src.nlp.aggregator import IntelligenceAggregator
from src.engine.recommender import PrescriptiveEngine

def test_full_pipeline():
    print("--- 1. Initializing Database Schema (Multi-Workspace) ---")
    init_db(drop_all=True)

    with get_db() as db:
        ws = Workspace(
            workspace_id="ws_fashion_001",
            name="AeroCloth Studio",
            domain_type="fashion_konveksi"
        )
        db.add(ws)
        db.commit()

        print("\n--- 2. Generating Synthetic Mock Data ---")
        json_path, csv_path = save_mock_files()
        assert json_path.exists(), "Mock JSON file not created"
        assert csv_path.exists(), "Mock CSV file not created"

        print("\n--- 3. Ingesting & Running NLP Intelligence Pipeline ---")
        service = DataIngestionService(db)
        ingest_stats = service.ingest_from_json(json_path, workspace_id="ws_fashion_001")
        print(f"Ingested: {ingest_stats}")
        assert ingest_stats["posts_added"] > 0, "No posts ingested"
        assert ingest_stats["comments_added"] > 0, "No comments ingested"
        assert ingest_stats["analyses_added"] > 0, "No analyses produced"

        print("\n--- 4. Running Intelligence Aggregator ---")
        aggregator = IntelligenceAggregator(db, workspace_id="ws_fashion_001")
        summary = aggregator.get_summary_metrics()
        print(f"Global Metrics: {summary}")
        assert summary["buying_leads_detected"] > 0, "Expected buying leads"
        assert summary["friction_incidents"] > 0, "Expected friction incidents"

        print("\n--- 5. Generating Prescriptive Recommendations ---")
        engine = PrescriptiveEngine(db, workspace_id="ws_fashion_001")
        recommendations = engine.generate_all_prescriptions()
        print(f"Generated {len(recommendations)} Prescriptive Recommendations:\n")

        pillars_found = set()
        for idx, rec in enumerate(recommendations, 1):
            pillars_found.add(rec.pillar)
            print(f"[{idx}] Pillar: {rec.pillar} | Urgency: {rec.urgency}")
            print(f"    Title: {rec.title}")
            print(f"    Target: {rec.target_brand} ({rec.target_category})")
            print(f"    Impact: {rec.financial_impact_est}")
            print(f"    Action: {rec.action_recommendation.splitlines()[0]}")
            print("-" * 60)

        print(f"\nPillars covered: {pillars_found}")
        assert len(recommendations) > 0, "Expected at least 1 recommendation"
        print("\n[SUCCESS] Entire Multi-Workspace Pipeline is fully functional and validated!")

if __name__ == "__main__":
    test_full_pipeline()
