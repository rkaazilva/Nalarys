"""
ONM (Online News Media) Real Ingestion Agent (Google News RSS + OA Filtering)
Matches NoLimit's 'ONM' OA channel: collects real Indonesian / global news articles
by keyword/brand/hashtag and filters them via OA Include / Exclude rules.
Strict Zero-Dummy Policy: strictly real RSS/Atom items, zero fabricated articles.
"""

import re
import hashlib
import urllib.parse
import datetime
import email.utils
import xml.etree.ElementTree as ET
from typing import List, Dict, Any, Optional, Tuple
import requests
from bs4 import BeautifulSoup
from sqlalchemy.orm import Session
from sqlalchemy import func

from src.ingestion.scraper_base import BaseScraperRunner
from src.ingestion.oa_manager import evaluate_oa_filter, normalize_oa_content
from src.database.models import Workspace, MonitoredObject, Post
from src.nlp.classifiers import IntentClassifier
from src.domains import get_domain_config


def _parse_rss_pubdate(raw_date: Optional[str]) -> Optional[datetime.datetime]:
    """Converts RFC 2822 RSS pubDate into naive UTC datetime, or None if invalid/missing."""
    if not raw_date:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(raw_date.strip())
        if dt.tzinfo is not None:
            dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def parse_google_news_rss(
    xml_text: str,
    target_query: str,
    stream_type: str = "keyword",
    limit_posts: int = 30,
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    include_rules: Optional[str] = None,
    exclude_rules: Optional[str] = None
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Pure XML parser for Google News RSS search results with OA Include/Exclude evaluation.
    Returns (accepted_articles, rejected_by_oa_count).
    """
    if not xml_text or not xml_text.strip():
        return [], 0

    root = ET.fromstring(xml_text)
    channel = root.find("channel")
    if channel is None:
        return [], 0

    accepted: List[Dict[str, Any]] = []
    rejected_oa = 0

    for item in channel.findall("item"):
        if len(accepted) >= limit_posts:
            break

        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_dt = _parse_rss_pubdate(item.findtext("pubDate"))
        if pub_dt is None:
            if date_from or date_to:
                continue
            pub_dt = datetime.datetime.utcnow()
        pub_date = pub_dt.date()

        if date_from and pub_date < date_from:
            continue
        if date_to and pub_date > date_to:
            continue

        source_el = item.find("source")
        media_name = (source_el.text or "").strip() if source_el is not None else ""
        desc_raw = item.findtext("description") or ""
        desc_clean = BeautifulSoup(desc_raw, "html.parser").get_text(" ", strip=True) if desc_raw else ""

        content_text = f"[{media_name}] {title}".strip() if media_name else title
        if desc_clean and desc_clean.lower() not in title.lower():
            content_text = f"{content_text} — {desc_clean}"

        oa_ok, _ = evaluate_oa_filter(
            content_text=content_text,
            include_rules=include_rules,
            exclude_rules=exclude_rules
        )
        if not oa_ok:
            rejected_oa += 1
            continue

        pid_hash = hashlib.md5((link or title).encode("utf-8")).hexdigest()[:16]
        hashtags = list(dict.fromkeys(re.findall(r"#[A-Za-z0-9_.]+", content_text)))

        accepted.append({
            "post_id": f"ONM_{pid_hash}",
            "post_type": "article",
            "post_url": link or None,
            "author_username": media_name or None,
            "hashtags": hashtags,
            "mentions": [f"@{re.sub(r'[^a-zA-Z0-9_.]', '', media_name)}"] if media_name else [],
            "platform": "onm",
            "brand_name": target_query,
            "source_stream_type": stream_type,
            "content_text": content_text,
            "timestamp": pub_dt.isoformat(),
            "metrics": {"likes": 0, "comments": 0, "views": 0},
            "extracted_comments": [],
        })

    return accepted, rejected_oa


class ONMIngestionAgent(BaseScraperRunner):
    """Ingests Online News Media (ONM) articles via Google News RSS."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(platform_name="onm", config=config)
        self.classifier = IntentClassifier()
        self.last_run_status: Dict[str, Any] = {"status": "ok", "message": ""}
        self.last_rejected_by_oa: int = 0

    def authenticate(self) -> bool:
        return True

    def scrape_onm_rss(
        self,
        target_query: str,
        limit_posts: int = 30,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        progress_callback: Optional[Any] = None,
        stream_type: str = "keyword",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        clean_q, _ = normalize_oa_content(stream_type, target_query, "onm")
        if not clean_q:
            clean_q = target_query.strip()

        q_term = clean_q.lstrip("@").lstrip("#")
        q_parts = [q_term]
        if date_from:
            q_parts.append(f"after:{(date_from - datetime.timedelta(days=1)).isoformat()}")
        if date_to:
            q_parts.append(f"before:{(date_to + datetime.timedelta(days=1)).isoformat()}")
        full_query = " ".join(q_parts)
        rss_url = f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(full_query)}&hl=id&gl=ID&ceid=ID:id"
        self.last_run_status = {"account": clean_q, "status": "ok", "message": ""}
        self.last_rejected_by_oa = 0

        try:
            if progress_callback:
                progress_callback(f"[ONM NEWS] Mengambil berita media online untuk '{clean_q}'...")
            resp = requests.get(rss_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            resp.raise_for_status()
            articles, rej = parse_google_news_rss(
                xml_text=resp.text,
                target_query=clean_q,
                stream_type=stream_type,
                limit_posts=limit_posts,
                date_from=date_from,
                date_to=date_to,
                include_rules=include_rules,
                exclude_rules=exclude_rules
            )
            self.last_rejected_by_oa = rej
            if not articles:
                msg = f"Tidak ada artikel berita relevan untuk '{clean_q}'."
                self.last_run_status = {"account": clean_q, "status": "empty", "message": msg}
            elif progress_callback:
                progress_callback(f"[ONM NEWS] {len(articles)} artikel berita lolos OA (ditolak: {rej}).")
            return articles
        except Exception as e:
            err_msg = f"Gagal mengambil berita ONM RSS: {e}"
            self.last_run_status = {"account": clean_q, "status": "error", "message": err_msg}
            if progress_callback:
                progress_callback(f"[ONM ERROR] {err_msg}")
            return []

    def fetch_brand_posts(self, target_account: str, limit: int = 10) -> List[Dict[str, Any]]:
        return self.scrape_onm_rss(target_account, limit_posts=limit)

    def fetch_post_comments(self, post_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        return []

    def ingest_account_to_db(
        self,
        db: Session,
        workspace_id: str,
        target_account: str,
        brand_type: str = "competitor",
        product_category: str = "",
        price_mentioned: Optional[float] = None,
        limit_posts: int = 30,
        limit_comments_per_post: int = 0,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 0,
        progress_callback: Optional[Any] = None,
        stream_type: str = "keyword",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None,
        group_name: Optional[str] = None,
        content_value: Optional[str] = None
    ) -> Dict[str, Any]:
        st_type = (stream_type or "keyword").strip().lower()
        clean_brand, norm_orig = normalize_oa_content(st_type, target_account, "onm")
        if not clean_brand:
            clean_brand = target_account.strip()
        orig_content = content_value or norm_orig or target_account

        ws = db.query(Workspace).filter(Workspace.workspace_id == workspace_id).first()
        if not ws:
            ws = Workspace(workspace_id=workspace_id, name=f"Workspace {workspace_id}", domain_type="fashion_konveksi")
            db.add(ws)
            db.flush()

        articles = self.scrape_onm_rss(
            target_query=clean_brand,
            limit_posts=limit_posts,
            date_from=date_from,
            date_to=date_to,
            progress_callback=progress_callback,
            stream_type=st_type,
            include_rules=include_rules,
            exclude_rules=exclude_rules
        )

        posts_added = 0
        posts_updated = 0
        for p_data in articles:
            post_id = p_data["post_id"]
            existing_post = db.query(Post).filter(Post.workspace_id == ws.id, Post.post_id == post_id).first()
            parsed_dt = datetime.datetime.fromisoformat(p_data["timestamp"])
            if not existing_post:
                db.add(Post(
                    workspace_id=ws.id,
                    post_id=post_id,
                    platform="onm",
                    brand_name=clean_brand,
                    author_username=p_data.get("author_username"),
                    brand_type=brand_type,
                    source_stream_type=st_type,
                    post_type="article",
                    post_url=p_data.get("post_url"),
                    hashtags=p_data.get("hashtags", []),
                    mentions=p_data.get("mentions", []),
                    product_category=product_category or None,
                    price_mentioned=price_mentioned,
                    content_text=p_data["content_text"],
                    likes_count=0,
                    comments_count=0,
                    views_count=0,
                    posted_at=parsed_dt,
                    last_scraped_at=datetime.datetime.utcnow()
                ))
                posts_added += 1
            else:
                if existing_post.source_stream_type != "account":
                    existing_post.brand_name = clean_brand
                    existing_post.brand_type = brand_type
                existing_post.author_username = existing_post.author_username or p_data.get("author_username")
                existing_post.content_text = p_data["content_text"]
                existing_post.posted_at = parsed_dt
                existing_post.last_scraped_at = datetime.datetime.utcnow()
                posts_updated += 1

        if articles:
            mon_obj = (
                db.query(MonitoredObject)
                .filter(
                    MonitoredObject.workspace_id == ws.id,
                    MonitoredObject.platform == "onm",
                    func.lower(MonitoredObject.username) == clean_brand.lower()
                )
                .first()
            )
            now_utc = datetime.datetime.utcnow()
            if not mon_obj:
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="onm",
                    stream_type=st_type,
                    username=clean_brand,
                    content_value=orig_content,
                    brand_type=brand_type,
                    group_name=group_name or "Media Online (ONM)",
                    include_keywords=include_rules,
                    exclude_keywords=exclude_rules,
                    is_active=True,
                    last_synced_at=now_utc
                ))
            else:
                mon_obj.last_synced_at = now_utc
                mon_obj.brand_type = brand_type
                mon_obj.stream_type = st_type

        db.commit()
        return {
            "platform": "onm",
            "workspace_id": workspace_id,
            "stream_type": st_type,
            "account": clean_brand,
            "profile_saved": False,
            "profile_data": None,
            "posts_added": posts_added,
            "posts_updated": posts_updated,
            "comments_added": 0,
            "rejected_by_oa": self.last_rejected_by_oa,
            "status_info": self.last_run_status
        }
