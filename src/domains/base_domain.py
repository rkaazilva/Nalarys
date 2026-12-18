"""
Base Domain Configuration
Abstract base class defining domain-specific attribute extraction,
friction detection, buying intent rules, and prescriptive recommendations
with quantitative XGBoost forecast integration.
"""

from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
from src.database.models import PrescriptiveRecommendation

class BaseDomainConfig(ABC):
    domain_type: str = "generic"
    domain_name: str = "Generic Industry"

    @abstractmethod
    def get_buying_patterns(self) -> List[str]:
        """Returns regex patterns indicating customer buying intent in this industry."""
        pass

    @abstractmethod
    def get_price_friction_patterns(self) -> Dict[str, List[str]]:
        """Returns regex patterns for price sensitivity (expensive, comparison, bargain)."""
        pass

    @abstractmethod
    def get_quality_friction_patterns(self) -> Dict[str, List[str]]:
        """Returns dictionary mapping quality friction categories to regex patterns."""
        pass

    @abstractmethod
    def extract_attributes(self, raw_text: str, clean_text: str) -> Dict[str, List[str]]:
        """Extracts domain-specific product attributes (e.g. sizes/fabrics vs taste/portion)."""
        pass

    @abstractmethod
    def evaluate_prescriptions(
        self,
        workspace_db_id: int,
        category: str,
        own_records: List[Dict[str, Any]],
        comp_records: List[Dict[str, Any]],
        forecast_data: Optional[Dict[str, Any]] = None
    ) -> List[PrescriptiveRecommendation]:
        """
        Evaluates business intelligence records combined with quantitative XGBoost forecasts
        to generate actionable 3-pillar prescriptions.
        """
        pass
