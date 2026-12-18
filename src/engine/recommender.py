"""
Prescriptive Recommendation Engine: Evaluates aggregated intelligence against
commercial logic to generate structured, measurable business action prescriptions.
Multi-workspace, Multi-domain, and XGBoost Forecast-Fused.
"""

from typing import List, Dict, Any, Optional
from sqlalchemy.orm import Session
from src.database.models import Workspace, PrescriptiveRecommendation, DemandForecast
from src.nlp.aggregator import IntelligenceAggregator
from src.domains import get_domain_config

class PrescriptiveEngine:
    def __init__(self, db_session: Session, workspace_id: Optional[str] = "ws_fashion_001"):
        self.session = db_session
        self.workspace_id = workspace_id
        self.ws = self._ensure_workspace(workspace_id)
        self.domain_config = get_domain_config(self.ws.domain_type)
        self.aggregator = IntelligenceAggregator(db_session, workspace_id=workspace_id)

    def _ensure_workspace(self, workspace_id: Optional[str]) -> Workspace:
        target_id = workspace_id or "ws_fashion_001"
        ws = self.session.query(Workspace).filter(Workspace.workspace_id == target_id).first()
        if not ws:
            ws = Workspace(
                workspace_id=target_id,
                name=f"Workspace {target_id}",
                domain_type="fashion_konveksi"
            )
            self.session.add(ws)
            self.session.flush()
        return ws

    def _get_latest_forecasts_from_db(self) -> Dict[str, Dict[str, Any]]:
        """Retrieves the latest XGBoost demand forecast per category for this workspace."""
        forecast_rows = (
            self.session.query(DemandForecast)
            .filter(DemandForecast.workspace_id == self.ws.id)
            .order_by(DemandForecast.created_at.desc())
            .all()
        )
        forecast_map = {}
        for f in forecast_rows:
            if f.product_category not in forecast_map:
                forecast_map[f.product_category] = {
                    "predicted_units": f.predicted_demand_units,
                    "predicted_growth_pct": f.predicted_growth_pct,
                    "confidence_interval_low": f.confidence_interval_low,
                    "confidence_interval_high": f.confidence_interval_high,
                    "model_version": f.model_version
                }
        return forecast_map

    def generate_all_prescriptions(
        self,
        forecast_map: Optional[Dict[str, Dict[str, Any]]] = None
    ) -> List[PrescriptiveRecommendation]:
        """
        Runs rule evaluation and saves generated recommendations to DB scoped to workspace.
        Fuses qualitative conversational intelligence with quantitative XGBoost forecasts.
        """
        # Clear existing active recommendations for this workspace
        self.session.query(PrescriptiveRecommendation).filter(
            PrescriptiveRecommendation.workspace_id == self.ws.id
        ).delete()

        aggregated_records = self.aggregator.aggregate_by_brand_and_category()
        recommendations = []

        # Load forecasts from DB if not supplied
        active_forecasts = forecast_map if forecast_map is not None else self._get_latest_forecasts_from_db()

        # Group records by category to compare Own Brand vs Competitors
        categories = set(r["category"] for r in aggregated_records)

        for cat in categories:
            own_records = [r for r in aggregated_records if r["category"] == cat and r["brand_type"] == "own"]
            comp_records = [r for r in aggregated_records if r["category"] == cat and r["brand_type"] == "competitor"]

            cat_forecast = active_forecasts.get(cat)

            # Delegate evaluation to the domain configuration with forecast data
            domain_recs = self.domain_config.evaluate_prescriptions(
                workspace_db_id=self.ws.id,
                category=cat,
                own_records=own_records,
                comp_records=comp_records,
                forecast_data=cat_forecast
            )
            recommendations.extend(domain_recs)

        # Batch insert into DB
        for rec in recommendations:
            self.session.add(rec)
        self.session.commit()

        return recommendations
