from collections import Counter, defaultdict
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session
from src.database.models import Workspace, Post, Comment, CommentAnalysis
from src.domains import get_domain_config

class IntelligenceAggregator:
    def __init__(self, db_session: Session, workspace_id: Optional[str] = None):
        self.session = db_session
        self.workspace_id = workspace_id
        self._workspace = None
        self.domain_type = "fashion_konveksi"

        if workspace_id:
            self._workspace = self.session.query(Workspace).filter(Workspace.workspace_id == workspace_id).first()
            if self._workspace:
                self.domain_type = self._workspace.domain_type or "fashion_konveksi"

        self.domain_config = get_domain_config(self.domain_type)

    def _filter_by_workspace(self, query, model):
        if self._workspace:
            return query.filter(model.workspace_id == self._workspace.id)
        return query

    def get_summary_metrics(self) -> Dict[str, Any]:
        """Calculates global or workspace-scoped executive metrics."""
        posts_q = self._filter_by_workspace(self.session.query(Post), Post)
        comments_q = self._filter_by_workspace(self.session.query(Comment), Comment)
        analyses_q = self._filter_by_workspace(self.session.query(CommentAnalysis), CommentAnalysis)

        total_posts = posts_q.count()
        total_comments = comments_q.count()
        total_analyses = analyses_q.count()

        buying_leads = analyses_q.filter(CommentAnalysis.buying_intent == True).count()
        total_frictions = analyses_q.filter(CommentAnalysis.friction_detected == True).count()
        price_sensitives = analyses_q.filter(CommentAnalysis.price_sensitivity == True).count()

        return {
            "workspace_id": self.workspace_id or "all",
            "domain_type": self.domain_type,
            "total_posts": total_posts,
            "total_comments": total_comments,
            "total_analyzed": total_analyses,
            "buying_leads_detected": buying_leads,
            "buying_lead_rate": round(buying_leads / max(total_comments, 1) * 100, 1),
            "friction_incidents": total_frictions,
            "friction_rate": round(total_frictions / max(total_comments, 1) * 100, 1),
            "price_resistance_incidents": price_sensitives,
            "price_resistance_rate": round(price_sensitives / max(total_comments, 1) * 100, 1),
        }

    def aggregate_by_brand_and_category(self) -> List[Dict[str, Any]]:
        """
        Deep analysis comparing Own Brand vs Competitors across categories for a workspace.
        Dynamically collects attributes based on domain.
        """
        posts_q = self._filter_by_workspace(self.session.query(Post), Post)
        posts = posts_q.all()

        data_tree = defaultdict(lambda: {
            "post_count": 0,
            "comment_count": 0,
            "likes_sum": 0,
            "buying_intent_count": 0,
            "price_sensitivity_count": 0,
            "price_types": Counter(),
            "friction_count": 0,
            "friction_categories": Counter(),
            "dynamic_attributes": defaultdict(Counter),
            "avg_price": []
        })

        for p in posts:
            key = (p.brand_type, p.brand_name, p.product_category or "Uncategorized")
            entry = data_tree[key]
            entry["post_count"] += 1
            entry["likes_sum"] += p.likes_count or 0
            if p.price_mentioned:
                entry["avg_price"].append(p.price_mentioned)

            for c in p.comments:
                entry["comment_count"] += 1
                analysis = c.analysis
                if not analysis:
                    continue

                if analysis.buying_intent:
                    entry["buying_intent_count"] += 1

                if analysis.price_sensitivity:
                    entry["price_sensitivity_count"] += 1
                    if analysis.price_sensitivity_type:
                        entry["price_types"][analysis.price_sensitivity_type] += 1

                if analysis.friction_detected:
                    entry["friction_count"] += 1
                    if analysis.friction_category:
                        entry["friction_categories"][analysis.friction_category] += 1

                # Dynamically collect attributes (sizes, colors, tastes, portions, etc.)
                attrs = analysis.extracted_attributes or {}
                for attr_key, attr_list in attrs.items():
                    for val in attr_list:
                        entry["dynamic_attributes"][attr_key][val] += 1

        formatted = []
        for (brand_type, brand_name, category), stats in data_tree.items():
            total_c = max(stats["comment_count"], 1)
            prices = stats["avg_price"]

            item_dict = {
                "brand_type": brand_type,
                "brand_name": brand_name,
                "category": category,
                "post_count": stats["post_count"],
                "comment_count": stats["comment_count"],
                "avg_price": round(sum(prices) / len(prices), 0) if prices else None,
                "buying_intent_rate": round(stats["buying_intent_count"] / total_c, 3),
                "buying_intent_count": stats["buying_intent_count"],
                "price_resistance_rate": round(stats["price_sensitivity_count"] / total_c, 3),
                "friction_rate": round(stats["friction_count"] / total_c, 3),
                "friction_categories": dict(stats["friction_categories"]),
                "price_types": dict(stats["price_types"]),
            }

            # Unpack dynamic attributes e.g. requested_sizes, requested_colors, requested_tastes
            for attr_name, attr_counter in stats["dynamic_attributes"].items():
                item_dict[f"requested_{attr_name}"] = dict(attr_counter)

            # Ensure backward compatibility keys exist
            for fallback_key in ["requested_sizes", "requested_colors", "requested_fabrics"]:
                if fallback_key not in item_dict:
                    item_dict[fallback_key] = {}

            formatted.append(item_dict)

        return formatted
