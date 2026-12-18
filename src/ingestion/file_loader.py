import json
import csv
import datetime
from pathlib import Path
from typing import Union, Dict, Any, List, Optional
from sqlalchemy.orm import Session
from src.database.models import Workspace, Post, Comment, CommentAnalysis
from src.nlp.preprocessor import TextPreprocessor
from src.nlp.classifiers import IntentClassifier
from src.domains import get_domain_config

class DataIngestionService:
    def __init__(self, db_session: Session):
        self.session = db_session
        self.preprocessor = TextPreprocessor()

    def _ensure_workspace(self, workspace_id: str, name: str = None, domain: str = "fashion_konveksi") -> Workspace:
        """Finds or creates the target workspace."""
        ws = self.session.query(Workspace).filter(Workspace.workspace_id == workspace_id).first()
        if not ws:
            ws = Workspace(
                workspace_id=workspace_id,
                name=name or f"Workspace {workspace_id}",
                domain_type=domain
            )
            self.session.add(ws)
            self.session.flush()
        return ws

    def ingest_from_json(
        self,
        file_path_or_data: Union[str, Path, List[Dict[str, Any]]],
        workspace_id: str = "ws_fashion_001"
    ) -> Dict[str, int]:
        """Loads and processes hierarchical JSON containing posts and comments into a workspace."""
        if isinstance(file_path_or_data, (str, Path)):
            with open(file_path_or_data, "r", encoding="utf-8") as f:
                data = json.load(f)
        else:
            data = file_path_or_data

        ws = self._ensure_workspace(workspace_id)
        domain_config = get_domain_config(ws.domain_type)
        classifier = IntentClassifier(domain_config)

        posts_added = 0
        comments_added = 0
        analyses_added = 0

        for post_item in data:
            post_id = post_item["post_id"]
            existing_post = self.session.query(Post).filter(
                Post.workspace_id == ws.id,
                Post.post_id == post_id
            ).first()

            posted_at = datetime.datetime.fromisoformat(post_item.get("timestamp", datetime.datetime.utcnow().isoformat()))
            if not existing_post:
                existing_post = Post(
                    workspace_id=ws.id,
                    post_id=post_id,
                    platform=post_item.get("platform", "instagram"),
                    brand_name=post_item.get("brand_name", "Unknown"),
                    brand_type=post_item.get("brand_type", "own"),
                    product_category=post_item.get("product_category", "Fashion"),
                    price_mentioned=post_item.get("price_mentioned"),
                    content_text=post_item.get("content_text", ""),
                    likes_count=post_item.get("metrics", {}).get("likes", 0),
                    comments_count=post_item.get("metrics", {}).get("comments", 0),
                    posted_at=posted_at
                )
                self.session.add(existing_post)
                self.session.flush()
                posts_added += 1

            for c_item in post_item.get("comment_list", []):
                comment_id = c_item["comment_id"]
                existing_comment = self.session.query(Comment).filter(
                    Comment.workspace_id == ws.id,
                    Comment.comment_id == comment_id
                ).first()

                raw_text = c_item.get("text", "")
                clean_text, is_spam = self.preprocessor.process(raw_text)

                if is_spam or not clean_text:
                    continue  # Skip bot spam / empty comments

                if not existing_comment:
                    commented_at = datetime.datetime.fromisoformat(c_item.get("timestamp", datetime.datetime.utcnow().isoformat()))
                    existing_comment = Comment(
                        workspace_id=ws.id,
                        post_id=existing_post.id,
                        comment_id=comment_id,
                        author=c_item.get("author", "anonymous"),
                        text_raw=raw_text,
                        text_clean=clean_text,
                        commented_at=commented_at
                    )
                    self.session.add(existing_comment)
                    self.session.flush()
                    comments_added += 1

                    # Run Domain-Specific NLP Intelligence Classification
                    buying_res = classifier.classify_buying_intent(clean_text)
                    price_res = classifier.classify_price_sensitivity(clean_text)
                    friction_res = classifier.classify_friction(clean_text)
                    attr_res = classifier.extract_attributes(raw_text, clean_text)

                    analysis = CommentAnalysis(
                        workspace_id=ws.id,
                        comment_id=existing_comment.id,
                        buying_intent=buying_res["has_intent"],
                        buying_intent_score=buying_res["score"],
                        price_sensitivity=price_res["sensitive"],
                        price_sensitivity_type=price_res["type"],
                        friction_detected=friction_res["friction_detected"],
                        friction_category=friction_res["category"],
                        friction_score=friction_res["score"],
                        extracted_attributes=attr_res
                    )
                    self.session.add(analysis)
                    analyses_added += 1

        self.session.commit()
        return {
            "workspace_id": workspace_id,
            "posts_added": posts_added,
            "comments_added": comments_added,
            "analyses_added": analyses_added
        }

    def ingest_from_csv(
        self,
        file_path: Union[str, Path],
        workspace_id: str = "ws_fashion_001"
    ) -> Dict[str, int]:
        """Loads flattened CSV format with post and comment columns into a workspace."""
        with open(file_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        ws = self._ensure_workspace(workspace_id)
        domain_config = get_domain_config(ws.domain_type)
        classifier = IntentClassifier(domain_config)

        posts_added = 0
        comments_added = 0
        analyses_added = 0
        post_cache = {}

        for row in rows:
            post_id = row.get("post_id")
            if not post_id:
                continue

            if post_id not in post_cache:
                existing_post = self.session.query(Post).filter(
                    Post.workspace_id == ws.id,
                    Post.post_id == post_id
                ).first()

                if not existing_post:
                    existing_post = Post(
                        workspace_id=ws.id,
                        post_id=post_id,
                        platform=row.get("platform", "instagram"),
                        brand_name=row.get("brand_name", "Unknown"),
                        brand_type=row.get("brand_type", "own"),
                        product_category=row.get("product_category", "Fashion"),
                        price_mentioned=float(row["price_mentioned"]) if row.get("price_mentioned") else None,
                        content_text=row.get("post_text", ""),
                        likes_count=int(row.get("likes", 0)) if row.get("likes") else 0,
                        comments_count=0
                    )
                    self.session.add(existing_post)
                    self.session.flush()
                    posts_added += 1
                post_cache[post_id] = existing_post

            current_post = post_cache[post_id]
            comment_id = row.get("comment_id", f"{post_id}_C{comments_added+1:04d}")

            existing_comment = self.session.query(Comment).filter(
                Comment.workspace_id == ws.id,
                Comment.comment_id == comment_id
            ).first()

            raw_text = row.get("comment_text", "")
            clean_text, is_spam = self.preprocessor.process(raw_text)

            if is_spam or not clean_text:
                continue

            if not existing_comment:
                comment_time = datetime.datetime.utcnow()
                if row.get("comment_timestamp"):
                    try:
                        comment_time = datetime.datetime.fromisoformat(row["comment_timestamp"])
                    except Exception:
                        pass

                existing_comment = Comment(
                    workspace_id=ws.id,
                    post_id=current_post.id,
                    comment_id=comment_id,
                    author=row.get("comment_author", "anonymous"),
                    text_raw=raw_text,
                    text_clean=clean_text,
                    commented_at=comment_time
                )
                self.session.add(existing_comment)
                self.session.flush()
                comments_added += 1

                # Classify
                buying_res = classifier.classify_buying_intent(clean_text)
                price_res = classifier.classify_price_sensitivity(clean_text)
                friction_res = classifier.classify_friction(clean_text)
                attr_res = classifier.extract_attributes(raw_text, clean_text)

                analysis = CommentAnalysis(
                    workspace_id=ws.id,
                    comment_id=existing_comment.id,
                    buying_intent=buying_res["has_intent"],
                    buying_intent_score=buying_res["score"],
                    price_sensitivity=price_res["sensitive"],
                    price_sensitivity_type=price_res["type"],
                    friction_detected=friction_res["friction_detected"],
                    friction_category=friction_res["category"],
                    friction_score=friction_res["score"],
                    extracted_attributes=attr_res
                )
                self.session.add(analysis)
                analyses_added += 1

        self.session.commit()
        return {
            "workspace_id": workspace_id,
            "posts_added": posts_added,
            "comments_added": comments_added,
            "analyses_added": analyses_added
        }
