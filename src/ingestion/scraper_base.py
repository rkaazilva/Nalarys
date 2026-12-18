"""
Modular Scraper Runner Base & Interface
Defines the architectural contract for web scrapers (Playwright) and third-party API runners.
"""

from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional

class BaseScraperRunner(ABC):
    """
    Abstract base class for modular scrapers (Instagram, TikTok, Marketplace).
    Any custom scraper plugin implements `fetch_brand_posts` and `fetch_post_comments`.
    """

    def __init__(self, platform_name: str, config: Optional[Dict[str, Any]] = None):
        self.platform_name = platform_name
        self.config = config or {}

    @abstractmethod
    def authenticate(self) -> bool:
        """Handles session cookie injection, proxy connection, or OAuth token refresh."""
        pass

    @abstractmethod
    def fetch_brand_posts(self, target_account: str, limit: int = 20) -> List[Dict[str, Any]]:
        """
        Retrieves recent posts for a brand or competitor account.
        Standard Output format:
        [
          {
             "post_id": str,
             "platform": str,
             "brand_name": str,
             "brand_type": "own" | "competitor",
             "product_category": str,
             "price_mentioned": Optional[float],
             "content_text": str,
             "timestamp": str (ISO),
             "metrics": {"likes": int, "comments": int}
          }
        ]
        """
        pass

    @abstractmethod
    def fetch_post_comments(self, post_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        """
        Retrieves comments for a specific post.
        Standard Output format:
        [
          {
             "comment_id": str,
             "author": str,
             "text": str,
             "timestamp": str (ISO)
          }
        ]
        """
        pass

