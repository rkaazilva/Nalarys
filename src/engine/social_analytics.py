"""
Real-Data Social Analytics, Executive Report Generator & Grounded AI Assistant.
Computes all NoLimit-style metrics (Engagement, Followers Growth, Talk vs Talker,
Engagement Rate, Best Time WIB, Format Breakdown, Sentiment & Topics, Breakout Anomalies)
strictly from captured database records — zero fabricated numbers.
"""

import os
import re
import json
import datetime
from typing import Dict, Any, List, Optional
from collections import Counter
import pandas as pd
from sqlalchemy.orm import Session
from dotenv import load_dotenv

from src.database.models import Workspace, MonitoredObject, ProfileSnapshot, Post, Comment, CommentAnalysis
from src.domains import get_domain_label
from src.nlp.classifiers import IntentClassifier
from src.ingestion.oa_manager import format_object_label, normalize_platform_name
from src.engine.brand_intelligence import (
    classify_content_pillar,
    compute_brand_intelligence,
    compute_overview_deep_insights,
)
from src.engine.kol_quality import compute_kol_audience_quality
from src.engine.marketplace_trends import (
    MARKETPLACE_PLATFORMS,
    _empty_marketplace_result,
    compute_marketplace_trends,
)

load_dotenv()

_DAY_NAMES_ID = {
    0: "Senin",
    1: "Selasa",
    2: "Rabu",
    3: "Kamis",
    4: "Jumat",
    5: "Sabtu",
    6: "Minggu"
}

_STOPWORDS_ID = {
    "yang", "yg", "dan", "di", "ke", "dari", "ini", "itu", "nya", "untuk", "buat",
    "dengan", "atau", "juga", "aja", "saja", "udah", "sudah", "belum", "blm", "ada",
    "tidak", "tak", "gak", "ga", "nggak", "enggak", "bukan", "kalo", "kalau", "bisa",
    "mau", "akan", "lagi", "sama", "pada", "dalam", "bgt", "banget", "sih", "deh",
    "dong", "nih", "tuh", "kok", "kan", "ya", "yah", "iya", "kak", "min", "mimin",
    "admin", "bro", "sis", "gan", "guys", "the", "and", "for", "this", "that", "with",
    "are", "you", "mas", "mba", "mbak", "bang", "apa", "gimana", "kapan", "dimana",
    "siapa", "kenapa", "berapa", "lebih", "sangat", "sekali", "pun", "lah", "kah",
    "jadi", "karena", "karna", "biar", "supaya", "terus", "trus", "kalopun", "atau"
}


def sync_monitored_objects_from_posts(db: Session, workspace_id: int) -> int:
    """Backfills MonitoredObject watchlist entries from existing scraped posts if not registered yet."""
    existing = {
        (m.platform.lower(), m.username.lower())
        for m in db.query(MonitoredObject).filter(MonitoredObject.workspace_id == workspace_id).all()
    }
    posts = db.query(Post.platform, Post.brand_name, Post.brand_type).filter(Post.workspace_id == workspace_id).distinct().all()
    added = 0
    for plat, bname, btype in posts:
        key = ((plat or "instagram").lower(), bname.lower())
        if key not in existing:
            inferred_st = "hashtag" if bname.startswith("#") else ("keyword" if " " in bname else "account")
            db.add(MonitoredObject(
                workspace_id=workspace_id,
                platform=(plat or "instagram").lower(),
                stream_type=inferred_st,
                username=bname,
                content_value=bname,
                brand_type=btype or "own",
                group_name="Brand Utama" if btype == "own" else "Kompetitor",
                is_active=True
            ))
            existing.add(key)
            added += 1
    if added > 0:
        db.commit()
    return added


def recalculate_workspace_sentiments(db: Session, workspace_id: int, overwrite_manual: bool = False) -> int:
    """
    Re-runs Indonesian sentiment & topic classification for all comments in a workspace
    using the workspace's custom positive/negative lexicon. Preserves manual overrides unless overwrite_manual=True.
    """
    ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    c_pos = (ws.custom_positive_words or []) if ws and isinstance(ws.custom_positive_words, list) else []
    c_neg = (ws.custom_negative_words or []) if ws and isinstance(ws.custom_negative_words, list) else []

    classifier = IntentClassifier()
    updated = 0
    rows = (
        db.query(Comment, CommentAnalysis)
        .outerjoin(CommentAnalysis, Comment.id == CommentAnalysis.comment_id)
        .filter(Comment.workspace_id == workspace_id)
        .all()
    )
    for c_obj, ca_obj in rows:
        if ca_obj is not None and ca_obj.is_manual_sentiment and not overwrite_manual:
            continue
        res = classifier.classify_all(
            c_obj.text_clean or c_obj.text_raw,
            raw_text=c_obj.text_raw,
            custom_pos_words=c_pos,
            custom_neg_words=c_neg
        )
        if ca_obj is None:
            db.add(CommentAnalysis(
                workspace_id=workspace_id,
                comment_id=c_obj.id,
                buying_intent=res["buying_intent"]["intent"],
                buying_intent_score=res["buying_intent"]["score"],
                price_sensitivity=res["price_sensitivity"]["sensitive"],
                price_sensitivity_type=res["price_sensitivity"]["type"],
                friction_detected=res["friction"]["detected"],
                friction_category=res["friction"]["category"],
                friction_score=res["friction"]["score"],
                extracted_attributes=res["attributes"],
                sentiment=res["sentiment"]["label"],
                predicted_sentiment=res["sentiment"]["label"],
                topic=res["topic"],
                is_manual_sentiment=False
            ))
        else:
            ca_obj.sentiment = res["sentiment"]["label"]
            ca_obj.predicted_sentiment = res["sentiment"]["label"]
            ca_obj.topic = res["topic"]
            if overwrite_manual:
                ca_obj.is_manual_sentiment = False
        updated += 1

    if updated > 0:
        db.commit()
    return updated


def set_manual_comment_sentiment(
    db: Session,
    workspace_id: int,
    comment_id_pk: int,
    new_sentiment: str,
    new_topic: Optional[str] = None
) -> bool:
    """Locks a human-adjusted sentiment (positive/neutral/negative) for a specific comment."""
    valid_sent = new_sentiment.lower().strip()
    if valid_sent not in ("positive", "neutral", "negative"):
        return False

    c_obj = db.query(Comment).filter(Comment.id == comment_id_pk, Comment.workspace_id == workspace_id).first()
    if not c_obj:
        return False

    ca_obj = db.query(CommentAnalysis).filter(CommentAnalysis.comment_id == c_obj.id).first()
    if ca_obj is None:
        ca_obj = CommentAnalysis(
            workspace_id=workspace_id,
            comment_id=c_obj.id,
            sentiment=valid_sent,
            predicted_sentiment=None,
            topic=new_topic or "Obrolan Umum",
            is_manual_sentiment=True
        )
        db.add(ca_obj)
    else:
        if not ca_obj.is_manual_sentiment and ca_obj.predicted_sentiment is None and ca_obj.sentiment:
            ca_obj.predicted_sentiment = ca_obj.sentiment
        ca_obj.sentiment = valid_sent
        if new_topic:
            ca_obj.topic = new_topic
        ca_obj.is_manual_sentiment = True

    db.commit()
    return True


def backfill_missing_sentiments(db: Session, workspace_id: int) -> int:
    """Populates sentiment and topic for older CommentAnalysis rows or unanalyzed comments."""
    ws = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    c_pos = (ws.custom_positive_words or []) if ws and isinstance(ws.custom_positive_words, list) else []
    c_neg = (ws.custom_negative_words or []) if ws and isinstance(ws.custom_negative_words, list) else []

    classifier = IntentClassifier()
    updated = 0

    rows = (
        db.query(Comment, CommentAnalysis)
        .outerjoin(CommentAnalysis, Comment.id == CommentAnalysis.comment_id)
        .filter(Comment.workspace_id == workspace_id)
        .all()
    )
    for c_obj, ca_obj in rows:
        if ca_obj is None:
            res = classifier.classify_all(
                c_obj.text_clean or c_obj.text_raw,
                raw_text=c_obj.text_raw,
                custom_pos_words=c_pos,
                custom_neg_words=c_neg
            )
            new_ca = CommentAnalysis(
                workspace_id=workspace_id,
                comment_id=c_obj.id,
                buying_intent=res["buying_intent"]["intent"],
                buying_intent_score=res["buying_intent"]["score"],
                price_sensitivity=res["price_sensitivity"]["sensitive"],
                price_sensitivity_type=res["price_sensitivity"]["type"],
                friction_detected=res["friction"]["detected"],
                friction_category=res["friction"]["category"],
                friction_score=res["friction"]["score"],
                extracted_attributes=res["attributes"],
                sentiment=res["sentiment"]["label"],
                predicted_sentiment=res["sentiment"]["label"],
                topic=res["topic"],
                is_manual_sentiment=False
            )
            db.add(new_ca)
            updated += 1
        elif not ca_obj.sentiment or not ca_obj.topic:
            sent = classifier.classify_sentiment(c_obj.text_raw, c_obj.text_clean or "", c_pos, c_neg)
            topic = classifier.classify_topic(
                c_obj.text_raw,
                c_obj.text_clean or "",
                sentiment_label=sent["label"],
            )
            if not ca_obj.is_manual_sentiment:
                ca_obj.sentiment = sent["label"]
                ca_obj.predicted_sentiment = sent["label"]
            elif ca_obj.predicted_sentiment is None:
                ca_obj.predicted_sentiment = sent["label"]
            if not ca_obj.topic:
                ca_obj.topic = topic
            updated += 1
        elif not ca_obj.is_manual_sentiment and ca_obj.predicted_sentiment is None:
            ca_obj.predicted_sentiment = ca_obj.sentiment
            updated += 1

    if updated > 0:
        db.commit()
    return updated


def _safe_median(values: List[float]) -> float:
    """Computes median cleanly without external dependencies."""
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return float(s[mid])
    return float((s[mid - 1] + s[mid]) / 2.0)


def resolve_post_url(
    platform: Optional[str],
    post_id: Optional[str],
    brand_name: Optional[str],
    post_type: Optional[str] = None,
    post_url: Optional[str] = None,
    author_username: Optional[str] = None,
) -> Optional[str]:
    """
    Returns explicit post_url when present, or constructs a strictly valid per-platform fallback URL.
    Never fabricates instagram.com/p/... URLs for non-Instagram platforms; returns None when
    no valid URL can be constructed.
    """
    if post_url and str(post_url).strip():
        return str(post_url).strip()

    plat_low = (platform or "instagram").strip().lower()
    pid = str(post_id or "").strip()
    handle = (author_username or brand_name or "").strip().lstrip("@")
    is_plain_handle = bool(handle and " " not in handle and not handle.startswith("#"))

    if plat_low == "instagram":
        short_id = pid[3:] if pid.upper().startswith("IG_") else pid
        if short_id:
            return f"https://www.instagram.com/{'reel' if post_type == 'reel' else 'p'}/{short_id}/"
        return None
    if plat_low == "tiktok":
        short_id = pid[3:] if pid.upper().startswith("TT_") else pid
        if short_id and is_plain_handle:
            return f"https://www.tiktok.com/@{handle}/video/{short_id}"
        return None
    if plat_low == "youtube":
        short_id = pid[3:] if pid.upper().startswith("YT_") else pid
        if short_id:
            return f"https://www.youtube.com/watch?v={short_id}"
        return None
    if plat_low == "facebook":
        short_id = pid[3:] if pid.upper().startswith("FB_") else pid
        if short_id.isdigit() and is_plain_handle:
            return f"https://www.facebook.com/{handle}/posts/{short_id}"
        return None
    if plat_low == "x":
        short_id = pid[2:] if pid.upper().startswith("X_") else (pid[3:] if pid.upper().startswith("TW_") else pid)
        if short_id.isdigit() and is_plain_handle:
            return f"https://x.com/{handle}/status/{short_id}"
        return None
    if plat_low == "threads":
        short_id = pid[3:] if pid.upper().startswith("TH_") else pid
        if (
            short_id
            and not short_id.lower().startswith("hash")
            and re.match(r"^[A-Za-z0-9_-]{6,35}$", short_id)
            and is_plain_handle
        ):
            return f"https://www.threads.net/@{handle}/post/{short_id}"
        return None
    if plat_low == "linkedin":
        short_id = pid[3:] if pid.upper().startswith("LI_") else pid
        if short_id.isdigit():
            return f"https://www.linkedin.com/feed/update/urn:li:activity:{short_id}/"
        return None
    if plat_low in ("shopee", "onm", "tokopedia", "lazada"):
        return None
    return None


def _compute_group_summary(
    group_posts_df: pd.DataFrame,
    group_comments: List[Any],
    followers_map: Dict[str, int],
    delta_map: Dict[str, int],
    span_days: int
) -> Dict[str, Any]:
    """Computes clean, unmixed KPI metrics for a single ownership group (own or competitor)."""
    if group_posts_df.empty:
        return {
            "total_posts": 0,
            "total_likes": 0,
            "total_comments_metric": 0,
            "total_views": 0,
            "total_engagement": 0,
            "avg_engagement": 0.0,
            "median_engagement": 0.0,
            "total_followers": 0,
            "followers_delta": 0,
            "has_followers_snapshot": False,
            "avg_engagement_rate": None,
            "post_per_week": 0.0,
            "total_talk_captured": 0,
            "unique_talkers": 0,
            "admin_replies_count": 0,
            "admin_response_rate": 0.0,
            "sentiment_counts": {"positive": 0, "negative": 0, "neutral": 0},
        }

    pairs = {
        ((str(row["platform"]).lower() if "platform" in row else "instagram"), str(row["username"]).lower())
        for _, row in group_posts_df.iterrows()
    }
    foll_vals = [followers_map[k] for k in pairs if followers_map.get(k, 0) > 0]
    total_foll = sum(foll_vals)
    foll_delta = sum(delta_map.get(k, 0) for k in pairs)

    er_valid = group_posts_df[group_posts_df["Has Followers"]]
    avg_er = round(float(er_valid["ER (%)"].mean()), 2) if not er_valid.empty else None

    aud_comms = [x for x in group_comments if not x[0].is_brand_reply]
    adm_comms = [x for x in group_comments if x[0].is_brand_reply]
    talkers = {x[0].author.lower() for x in aud_comms}
    sent_counts = {"positive": 0, "negative": 0, "neutral": 0}
    for _, ca_obj, _ in aud_comms:
        s_lbl = (ca_obj.sentiment if ca_obj and ca_obj.sentiment else "neutral")
        sent_counts[s_lbl] = sent_counts.get(s_lbl, 0) + 1

    post_count = len(group_posts_df)
    weeks = max(span_days / 7.0, 1.0)
    post_per_week = round(post_count / weeks, 1)
    eng_list = [float(v) for v in group_posts_df["Engagement"].tolist()]
    aud_count = len(aud_comms)
    adm_count = len(adm_comms)
    resp_rate = round(min(100.0, (adm_count / aud_count) * 100.0), 1) if aud_count > 0 else 0.0

    return {
        "total_posts": post_count,
        "total_likes": int(group_posts_df["Likes"].sum()),
        "total_comments_metric": int(group_posts_df["Komentar"].sum()),
        "total_views": int(group_posts_df["Views Reel"].sum()),
        "total_engagement": int(group_posts_df["Engagement"].sum()),
        "avg_engagement": round(float(group_posts_df["Engagement"].mean()), 1),
        "median_engagement": round(_safe_median(eng_list), 1),
        "total_followers": total_foll,
        "followers_delta": foll_delta,
        "has_followers_snapshot": len(foll_vals) == len(pairs) and len(pairs) > 0,
        "avg_engagement_rate": avg_er,
        "post_per_week": post_per_week,
        "total_talk_captured": aud_count,
        "unique_talkers": len(talkers),
        "admin_replies_count": adm_count,
        "admin_response_rate": resp_rate,
        "sentiment_counts": sent_counts,
    }


def compute_workspace_analytics(
    db: Session,
    workspace_id: int,
    ownership_filter: str = "Semua",
    account_filter: str = "Semua",
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    hashtag_filter: str = "Semua",
    format_filter: str = "Semua",
    exclude_outliers: bool = False,
    platform_filter: str = "Semua"
) -> Dict[str, Any]:
    """Computes complete real-data metrics and DataFrames for Overview, Stream, & AI Report pages."""
    # Ensure sentiments/topics exist for all saved comments
    backfill_missing_sentiments(db, workspace_id)

    plat_norm_filter = normalize_platform_name(platform_filter) if platform_filter != "Semua" else "Semua"

    posts_query = db.query(Post).filter(Post.workspace_id == workspace_id)
    if plat_norm_filter != "Semua":
        posts_query = posts_query.filter(Post.platform == plat_norm_filter)
    if ownership_filter == "Brand Sendiri":
        posts_query = posts_query.filter(Post.brand_type == "own")
    elif ownership_filter == "Kompetitor":
        posts_query = posts_query.filter(Post.brand_type == "competitor")

    if account_filter != "Semua":
        clean_acc = account_filter.lstrip("@")
        posts_query = posts_query.filter(Post.brand_name == clean_acc)

    if format_filter in ("POST", "CAROUSEL", "REEL", "VIDEO", "ARTICLE", "PRODUCT", "REVIEW"):
        posts_query = posts_query.filter(Post.post_type == format_filter.lower())

    # Convert WIB date boundaries to UTC (WIB = UTC+7) for accurate local day filtering
    if date_from:
        dt_start = datetime.datetime.combine(date_from, datetime.time.min) - datetime.timedelta(hours=7)
        posts_query = posts_query.filter(Post.posted_at >= dt_start)
    if date_to:
        dt_end = datetime.datetime.combine(date_to, datetime.time.max) - datetime.timedelta(hours=7)
        posts_query = posts_query.filter(Post.posted_at <= dt_end)

    posts = posts_query.order_by(Post.posted_at.desc()).all()

    if hashtag_filter != "Semua":
        target_tag = hashtag_filter.strip().lower()
        posts = [
            p for p in posts
            if isinstance(p.hashtags, list) and any(t.lower() == target_tag for t in p.hashtags)
        ]

    # Optional outlier / viral-pinned exclusion (> 3.5x median & >= 100 eng when >= 4 posts exist)
    excluded_outliers: List[Dict[str, Any]] = []
    if exclude_outliers and len(posts) >= 4:
        eng_vals = [int(p.likes_count or 0) + int(p.comments_count or 0) for p in posts]
        med_eng = _safe_median([float(v) for v in eng_vals])
        cutoff = max(med_eng * 3.5, 100.0) if med_eng > 0 else float("inf")
        kept_posts = []
        for p in posts:
            e_val = int(p.likes_count or 0) + int(p.comments_count or 0)
            if e_val > cutoff:
                dt_wib_o = (p.posted_at + datetime.timedelta(hours=7)) if p.posted_at else None
                excluded_outliers.append({
                    "Akun": f"@{p.brand_name}",
                    "Engagement": e_val,
                    "Tanggal": dt_wib_o.strftime("%Y-%m-%d") if dt_wib_o else "-"
                })
            else:
                kept_posts.append(p)
        if kept_posts:
            posts = kept_posts

    # Profile snapshots for followers & growth
    snaps_query = db.query(ProfileSnapshot).filter(ProfileSnapshot.workspace_id == workspace_id)
    if plat_norm_filter != "Semua":
        snaps_query = snaps_query.filter(ProfileSnapshot.platform == plat_norm_filter)
    if ownership_filter == "Brand Sendiri":
        snaps_query = snaps_query.filter(ProfileSnapshot.brand_type == "own")
    elif ownership_filter == "Kompetitor":
        snaps_query = snaps_query.filter(ProfileSnapshot.brand_type == "competitor")
    if account_filter != "Semua":
        snaps_query = snaps_query.filter(ProfileSnapshot.username == account_filter.lstrip("@"))
    snaps = snaps_query.order_by(ProfileSnapshot.captured_at.asc()).all()

    latest_followers_map: Dict[Any, int] = {}
    followers_delta_map: Dict[Any, int] = {}
    snaps_by_key: Dict[Any, List[ProfileSnapshot]] = {}
    for s in snaps:
        p_key = ((s.platform or "instagram").lower(), s.username.lower())
        snaps_by_key.setdefault(p_key, []).append(s)

    for p_key, user_snaps in snaps_by_key.items():
        valid = [s for s in user_snaps if s.followers_count is not None]
        if valid:
            latest_followers_map[p_key] = valid[-1].followers_count
            if len(valid) >= 2:
                followers_delta_map[p_key] = valid[-1].followers_count - valid[0].followers_count
            else:
                followers_delta_map[p_key] = 0

    plat_norm = plat_norm_filter.lower()
    marketplace_trends = (
        compute_marketplace_trends(
            db=db,
            workspace_id=workspace_id,
            ownership_filter=ownership_filter,
            account_filter=account_filter,
            date_from=date_from,
            date_to=date_to,
        )
        if plat_norm in ("semua", *MARKETPLACE_PLATFORMS)
        else _empty_marketplace_result(f"Filter platform aktif ({platform_filter}) bukan marketplace.")
    )

    if not posts:
        return {
            "has_data": False,
            "kpis": {},
            "brand_vs_competitor": {"own": {}, "competitor": {}, "missing_followers_accounts": []},
            "excluded_outliers": excluded_outliers,
            "account_comparison_df": pd.DataFrame(),
            "timeline_df": pd.DataFrame(),
            "timeline_by_group_df": pd.DataFrame(),
            "followers_history_df": pd.DataFrame(),
            "sentiment_counts": {"positive": 0, "negative": 0, "neutral": 0},
            "sentiment_by_group": {
                "own": {"positive": 0, "negative": 0, "neutral": 0},
                "competitor": {"positive": 0, "negative": 0, "neutral": 0},
            },
            "pov_sentiment_counts": {},
            "topic_counts_df": pd.DataFrame(),
            "top_keywords_df": pd.DataFrame(),
            "format_comparison_df": pd.DataFrame(),
            "best_time_df": pd.DataFrame(),
            "best_day_df": pd.DataFrame(),
            "best_time_heatmap_df": pd.DataFrame(),
            "top_hashtags_df": pd.DataFrame(),
            "top_mentions_df": pd.DataFrame(),
            "top_posts_df": pd.DataFrame(),
            "anomalies": [],
            "notable_comments": [],
            "brand_intelligence": {"has_data": False},
            "overview_insights": compute_overview_deep_insights([], pd.DataFrame(), []),
            "kol_quality": compute_kol_audience_quality([], [], snaps),
            "marketplace_trends": marketplace_trends,
            "gmaps_summary": _compute_gmaps_review_summary([], []),
        }

    post_ids = [p.id for p in posts]
    comment_rows = (
        db.query(Comment, CommentAnalysis, Post)
        .join(Post, Comment.post_id == Post.id)
        .outerjoin(CommentAnalysis, Comment.id == CommentAnalysis.comment_id)
        .filter(Comment.post_id.in_(post_ids))
        .all()
    )

    # Build post-level DataFrame
    post_records = []
    comments_by_post: Dict[int, List[Any]] = {}
    for c_obj, ca_obj, p_obj in comment_rows:
        comments_by_post.setdefault(p_obj.id, []).append((c_obj, ca_obj))

    hashtag_stats: Dict[str, Dict[str, Any]] = {}
    mention_stats: Dict[str, Dict[str, Any]] = {}

    for p in posts:
        likes = int(p.likes_count or 0)
        comms_metric = int(p.comments_count or 0)
        views = int(p.views_count or 0)
        shares = int(getattr(p, "shares_count", 0) or 0)
        saves = int(getattr(p, "saves_count", 0) or 0)
        eng = likes + comms_metric + shares + saves
        plat_low = (p.platform or "instagram").lower()
        foll = latest_followers_map.get((plat_low, p.brand_name.lower()), 0)
        er_pct = round((eng / foll) * 100.0, 2) if foll > 0 else None

        dt_wib = (p.posted_at + datetime.timedelta(hours=7)) if p.posted_at else None
        p_link = resolve_post_url(
            platform=plat_low,
            post_id=p.post_id,
            brand_name=p.brand_name,
            post_type=p.post_type,
            post_url=p.post_url,
            author_username=getattr(p, "author_username", None),
        )

        p_tags = p.hashtags if isinstance(p.hashtags, list) else []
        post_records.append({
            "id": p.id,
            "post_id": p.post_id,
            "platform": plat_low,
            "Akun": format_object_label(p.brand_name, getattr(p, "source_stream_type", None)),
            "username": p.brand_name,
            "Tipe": "Brand Sendiri" if p.brand_type == "own" else "Kompetitor",
            "Format": (p.post_type or "post").upper(),
            "Pilar": classify_content_pillar(p.content_text or "", p_tags),
            "Tanggal": dt_wib.date() if dt_wib else None,
            "Tanggal Jam (WIB)": dt_wib.strftime("%Y-%m-%d %H:%M") if dt_wib else "-",
            "Hari": _DAY_NAMES_ID.get(dt_wib.weekday(), "-") if dt_wib else "-",
            "Jam": dt_wib.hour if dt_wib else None,
            "Likes": likes,
            "Komentar": comms_metric,
            "Views Reel": views,
            "Shares": shares,
            "Saves": saves,
            "Durasi (dtk)": getattr(p, "duration_sec", None),
            "Cover": getattr(p, "thumbnail_url", None),
            "Audio": getattr(p, "audio_info", None),
            "Engagement": eng,
            "ER (%)": er_pct,
            "Has Followers": foll > 0,
            "Caption": p.content_text or "",
            "Link": p_link
        })

        for tag in (p.hashtags if isinstance(p.hashtags, list) else []):
            t_low = tag.lower()
            entry = hashtag_stats.setdefault(t_low, {"Hashtag": tag, "Jumlah Post": 0, "Total Engagement": 0})
            entry["Jumlah Post"] += 1
            entry["Total Engagement"] += eng

        for men in (p.mentions if isinstance(p.mentions, list) else []):
            m_low = men.lower()
            entry = mention_stats.setdefault(m_low, {"Akun Mention/Collab": men, "Jumlah Post": 0, "Total Engagement": 0})
            entry["Jumlah Post"] += 1
            entry["Total Engagement"] += eng

    posts_df = pd.DataFrame(post_records)

    # Audience comments metrics (exclude brand admin replies for talker analysis)
    sentiment_counts = {"positive": 0, "negative": 0, "neutral": 0}
    sentiment_by_group = {
        "own": {"positive": 0, "negative": 0, "neutral": 0},
        "competitor": {"positive": 0, "negative": 0, "neutral": 0},
    }
    pov_sentiment_counts = {
        "Brand Kita: Positif": 0,
        "Brand Kita: Keluhan/Risiko": 0,
        "Kompetitor Dikeluhkan (Peluang Kita)": 0,
        "Kompetitor Dipuji (Ancaman/Benchmark)": 0,
        "Netral / Umum": 0
    }
    topic_counter: Counter = Counter()
    kw_own: Counter = Counter()
    kw_comp: Counter = Counter()
    audience_talkers = set()
    audience_comments_count = 0
    admin_replies_count = 0
    talk_timeline_rows = []
    notable_comments = []

    for c_obj, ca_obj, p_obj in comment_rows:
        sent_label = (ca_obj.sentiment if ca_obj and ca_obj.sentiment else "neutral")
        topic_label = (ca_obj.topic if ca_obj and ca_obj.topic else "Obrolan Umum")
        grp_key = "own" if p_obj.brand_type == "own" else "competitor"
        if c_obj.is_brand_reply:
            admin_replies_count += 1
        else:
            audience_comments_count += 1
            audience_talkers.add(c_obj.author.lower())
            sentiment_counts[sent_label] = sentiment_counts.get(sent_label, 0) + 1
            sentiment_by_group[grp_key][sent_label] = sentiment_by_group[grp_key].get(sent_label, 0) + 1
            topic_counter[topic_label] += 1

            raw_tokens = re.findall(r"[a-zA-Z]{3,}", re.sub(r"@\w+|https?://\S+", " ", (c_obj.text_raw or "").lower()))
            target_kw = kw_own if grp_key == "own" else kw_comp
            for tok in raw_tokens:
                if tok not in _STOPWORDS_ID:
                    target_kw[tok] += 1

            if sent_label == "neutral":
                pov_sentiment_counts["Netral / Umum"] += 1
            elif p_obj.brand_type == "own":
                if sent_label == "positive":
                    pov_sentiment_counts["Brand Kita: Positif"] += 1
                else:
                    pov_sentiment_counts["Brand Kita: Keluhan/Risiko"] += 1
            else:
                if sent_label == "negative":
                    pov_sentiment_counts["Kompetitor Dikeluhkan (Peluang Kita)"] += 1
                else:
                    pov_sentiment_counts["Kompetitor Dipuji (Ancaman/Benchmark)"] += 1

            c_dt_wib = (c_obj.commented_at + datetime.timedelta(hours=7)) if c_obj.commented_at else None
            if c_dt_wib:
                talk_timeline_rows.append({"Tanggal": c_dt_wib.date(), "author": c_obj.author.lower()})

            if sent_label == "negative" or topic_label in ("Harga & Promo", "Pertanyaan & Info", "Keluhan & Risiko"):
                notable_comments.append({
                    "Akun Post": format_object_label(p_obj.brand_name, getattr(p_obj, "source_stream_type", None)),
                    "Tipe Akun": "Brand Sendiri" if p_obj.brand_type == "own" else "Kompetitor",
                    "Penulis": f"@{c_obj.author}",
                    "Sentimen": sent_label.capitalize(),
                    "Topik": topic_label,
                    "Komentar": c_obj.text_raw,
                    "Link Komentar": c_obj.comment_url or p_obj.post_url
                })

    # Span days for frequency calculation (Posts / Minggu)
    valid_dates = posts_df["Tanggal"].dropna().tolist()
    if date_from and date_to:
        span_days = max((date_to - date_from).days + 1, 1)
    elif len(valid_dates) >= 2:
        span_days = max((max(valid_dates) - min(valid_dates)).days + 1, 1)
    else:
        span_days = 7

    # KPI summary
    total_likes = int(posts_df["Likes"].sum())
    total_comments_metric = int(posts_df["Komentar"].sum())
    total_views = int(posts_df["Views Reel"].sum())
    total_shares = int(posts_df["Shares"].sum())
    total_saves = int(posts_df["Saves"].sum())
    total_engagement = int(posts_df["Engagement"].sum())
    median_engagement = round(_safe_median([float(v) for v in posts_df["Engagement"].tolist()]), 1)

    er_valid_df = posts_df[posts_df["Has Followers"]]
    avg_er = round(float(er_valid_df["ER (%)"].mean()), 2) if not er_valid_df.empty else 0.0

    # Separate own vs competitor follower snapshots cleanly by (platform, username)
    active_keys = {((p.platform or "instagram").lower(), p.brand_name.lower()) for p in posts} | set(latest_followers_map.keys())
    total_followers = sum(latest_followers_map.get(k_pair, 0) for k_pair in active_keys)
    followers_delta = sum(followers_delta_map.get(k_pair, 0) for k_pair in active_keys)

    own_posts_df = posts_df[posts_df["Tipe"] == "Brand Sendiri"]
    comp_posts_df = posts_df[posts_df["Tipe"] == "Kompetitor"]
    own_comments = [x for x in comment_rows if x[2].brand_type == "own"]
    comp_comments = [x for x in comment_rows if x[2].brand_type != "own"]

    own_summary = _compute_group_summary(own_posts_df, own_comments, latest_followers_map, followers_delta_map, span_days)
    comp_summary = _compute_group_summary(comp_posts_df, comp_comments, latest_followers_map, followers_delta_map, span_days)

    eng_denom = max(total_engagement, 1)
    talk_denom = max(audience_comments_count, 1)
    own_summary["share_of_engagement"] = round((own_summary["total_engagement"] / eng_denom) * 100.0, 1) if total_engagement > 0 else 0.0
    comp_summary["share_of_engagement"] = round((comp_summary["total_engagement"] / eng_denom) * 100.0, 1) if total_engagement > 0 else 0.0
    own_summary["share_of_voice"] = round((own_summary["total_talk_captured"] / talk_denom) * 100.0, 1) if audience_comments_count > 0 else 0.0
    comp_summary["share_of_voice"] = round((comp_summary["total_talk_captured"] / talk_denom) * 100.0, 1) if audience_comments_count > 0 else 0.0

    missing_followers_accounts = sorted([
        f"@{u}" for (plat_k, u) in {
            ((p.platform or "instagram").lower(), p.brand_name) for p in posts
            if (getattr(p, "source_stream_type", "account") or "account") == "account"
            and (p.platform or "instagram").lower() not in ("onm", "shopee")
            and not p.brand_name.startswith("#") and " " not in p.brand_name
        }
        if latest_followers_map.get((plat_k, u.lower()), 0) <= 0
    ])

    weeks = max(span_days / 7.0, 1.0)
    kpis = {
        "total_posts": len(posts),
        "total_likes": total_likes,
        "total_comments_metric": total_comments_metric,
        "total_views": total_views,
        "total_shares": total_shares,
        "total_saves": total_saves,
        "total_engagement": total_engagement,
        "median_engagement": median_engagement,
        "post_per_week": round(len(posts) / weeks, 1),
        "total_followers": total_followers,
        "followers_delta": followers_delta,
        "own_followers": own_summary["total_followers"],
        "competitor_followers": comp_summary["total_followers"],
        "total_talk_captured": audience_comments_count,
        "unique_talkers": len(audience_talkers),
        "admin_replies_count": admin_replies_count,
        "admin_response_rate": round(min(100.0, (admin_replies_count / audience_comments_count) * 100.0), 1) if audience_comments_count > 0 else 0.0,
        "avg_engagement_rate": avg_er
    }

    # Account Comparison Table (grouped by Platform + Object to prevent cross-platform handle collisions)
    acc_rows = []
    multi_plat = posts_df["platform"].nunique() > 1
    for (plat_k, acc_display), grp in posts_df.groupby(["platform", "Akun"]):
        uname = str(grp["username"].iloc[0]).lower()
        acc_post_ids = set(grp["id"].tolist())
        acc_all_comms = [x for x in comment_rows if x[2].id in acc_post_ids]
        acc_comms = [x for x in acc_all_comms if not x[0].is_brand_reply]
        acc_adm = [x for x in acc_all_comms if x[0].is_brand_reply]
        acc_talkers = {x[0].author.lower() for x in acc_comms}
        pos_c = sum(1 for x in acc_comms if x[1] and x[1].sentiment == "positive")
        neg_c = sum(1 for x in acc_comms if x[1] and x[1].sentiment == "negative")
        tot_c = len(acc_comms)
        foll = latest_followers_map.get((plat_k, uname), 0)
        acc_er = round(float(grp[grp["Has Followers"]]["ER (%)"].mean()), 2) if foll > 0 else None
        acc_eng = int(grp["Engagement"].sum())
        acc_med_eng = round(_safe_median([float(v) for v in grp["Engagement"].tolist()]), 1)
        row_dict = {
            "Akun": acc_display,
            "Platform": plat_k.upper() if plat_k == "onm" else plat_k.capitalize(),
            "Tipe": grp["Tipe"].iloc[0],
            "Followers": foll if foll > 0 else None,
            "Jumlah Post": len(grp),
            "Post / Minggu": round(len(grp) / weeks, 1),
            "Total Likes": int(grp["Likes"].sum()),
            "Total Komentar": int(grp["Komentar"].sum()),
            "Total Views Reel": int(grp["Views Reel"].sum()),
            "Median Eng": acc_med_eng,
            "Share of Eng (%)": round((acc_eng / eng_denom) * 100.0, 1) if total_engagement > 0 else 0.0,
            "Share of Voice (%)": round((tot_c / talk_denom) * 100.0, 1) if audience_comments_count > 0 else 0.0,
            "Avg ER (%)": acc_er,
            "Unique Talkers": len(acc_talkers),
            "Response Rate (%)": round(min(100.0, (len(acc_adm) / tot_c) * 100.0), 1) if tot_c > 0 else 0.0,
            "Sentimen Positif (%)": round((pos_c / tot_c) * 100, 1) if tot_c > 0 else 0.0,
            "Sentimen Negatif (%)": round((neg_c / tot_c) * 100, 1) if tot_c > 0 else 0.0
        }
        if not multi_plat:
            row_dict.pop("Platform", None)
        acc_rows.append(row_dict)
    account_comparison_df = (
        pd.DataFrame(acc_rows).sort_values(by=["Avg ER (%)", "Median Eng"], ascending=[False, False], na_position="last")
        if acc_rows else pd.DataFrame()
    )

    # Daily Timeline DataFrame (Overall + Unmixed Brand vs Competitor Multi-Series)
    timeline_posts = (
        posts_df.dropna(subset=["Tanggal"])
        .groupby("Tanggal", as_index=False)
        .agg({
            "post_id": "count",
            "Likes": "sum",
            "Komentar": "sum",
            "Views Reel": "sum",
            "Engagement": "sum",
            "ER (%)": "mean"
        })
        .rename(columns={"post_id": "Post Made", "ER (%)": "Avg ER (%)"})
    )
    timeline_by_group_df = (
        posts_df.dropna(subset=["Tanggal"])
        .groupby(["Tanggal", "Tipe"], as_index=False)
        .agg({
            "post_id": "count",
            "Likes": "sum",
            "Komentar": "sum",
            "Views Reel": "sum",
            "Engagement": "sum"
        })
        .rename(columns={"post_id": "Post Made"})
        .sort_values(["Tanggal", "Tipe"])
    )
    if talk_timeline_rows:
        t_df = pd.DataFrame(talk_timeline_rows)
        t_agg = t_df.groupby("Tanggal", as_index=False).agg(
            Talk=("author", "count"),
            Unique_Talkers=("author", "nunique")
        )
        timeline_df = pd.merge(timeline_posts, t_agg, on="Tanggal", how="outer")
        for num_col in ["Post Made", "Likes", "Komentar", "Views Reel", "Engagement", "Avg ER (%)", "Talk", "Unique_Talkers"]:
            if num_col in timeline_df.columns:
                timeline_df[num_col] = pd.to_numeric(timeline_df[num_col], errors="coerce").fillna(0)
    else:
        timeline_df = timeline_posts.copy()
        timeline_df["Talk"] = 0
        timeline_df["Unique_Talkers"] = 0
    timeline_df = timeline_df.sort_values("Tanggal")

    # Followers History DataFrame
    foll_hist_rows = []
    for s in snaps:
        if s.followers_count is not None:
            dt_wib = s.captured_at + datetime.timedelta(hours=7)
            foll_hist_rows.append({
                "Waktu (WIB)": dt_wib.strftime("%Y-%m-%d %H:%M"),
                "Akun": f"@{s.username}",
                "Followers": s.followers_count
            })
    followers_history_df = pd.DataFrame(foll_hist_rows)

    # Format Comparison (REEL vs POST) with both Mean & Median
    format_comparison_df = (
        posts_df.groupby("Format", as_index=False)
        .agg({
            "post_id": "count",
            "Likes": "mean",
            "Komentar": "mean",
            "Views Reel": "mean",
            "Engagement": ["mean", "median"],
            "ER (%)": "mean"
        })
    )
    format_comparison_df.columns = [
        "Format", "Jumlah Post", "Rata-rata Likes", "Rata-rata Komentar",
        "Rata-rata Views", "Rata-rata Engagement", "Median Engagement", "Rata-rata ER (%)"
    ]
    format_comparison_df = format_comparison_df.round(2)

    # Best Time to Post (WIB Hour, Day, & Day x Hour Heatmap) with Mean & Median
    valid_time_df = posts_df.dropna(subset=["Jam"])
    if not valid_time_df.empty:
        best_time_df = (
            valid_time_df.groupby(["Jam"], as_index=False)
            .agg({"post_id": "count", "Engagement": ["mean", "median"], "Likes": "mean", "Komentar": "mean"})
        )
        best_time_df.columns = [
            "Jam (WIB)", "Jumlah Post", "Rata-rata Engagement", "Median Engagement", "Likes", "Komentar"
        ]
        best_time_df = best_time_df.sort_values("Jam (WIB)").round(1)
    else:
        best_time_df = pd.DataFrame()

    day_order = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
    if not valid_time_df.empty:
        best_day_df = (
            valid_time_df.groupby("Hari", as_index=False)
            .agg({"post_id": "count", "Engagement": ["mean", "median"], "Likes": "mean", "Komentar": "mean"})
        )
        best_day_df.columns = [
            "Hari", "Jumlah Post", "Rata-rata Engagement", "Median Engagement", "Likes", "Komentar"
        ]
        best_day_df = best_day_df.round(1)
        best_day_df["Hari"] = pd.Categorical(best_day_df["Hari"], categories=day_order, ordered=True)
        best_day_df = best_day_df.sort_values("Hari")

        hm_raw = (
            valid_time_df.groupby(["Hari", "Jam"], as_index=False)["Engagement"]
            .median()
            .round(1)
        )
        best_time_heatmap_df = hm_raw.pivot(index="Hari", columns="Jam", values="Engagement").reindex(
            [d for d in day_order if d in hm_raw["Hari"].values]
        )
    else:
        best_day_df = pd.DataFrame()
        best_time_heatmap_df = pd.DataFrame()

    # Hashtags & Mentions
    top_hashtags_df = (
        pd.DataFrame(list(hashtag_stats.values()))
        .sort_values(by=["Jumlah Post", "Total Engagement"], ascending=False)
        .head(15)
        if hashtag_stats else pd.DataFrame()
    )
    top_mentions_df = (
        pd.DataFrame(list(mention_stats.values()))
        .sort_values(by=["Jumlah Post", "Total Engagement"], ascending=False)
        .head(15)
        if mention_stats else pd.DataFrame()
    )

    # Top Posts & Anomaly / Breakout Detection (using Median per account for stability)
    top_posts_df = posts_df.sort_values(by="Engagement", ascending=False).head(8)
    anomalies = []
    acc_base_eng = posts_df.groupby("Akun")["Engagement"].median().to_dict()
    for _, row in posts_df.iterrows():
        base_e = acc_base_eng.get(row["Akun"], 0)
        if base_e > 0 and row["Engagement"] >= base_e * 2.0 and row["Engagement"] >= 20:
            mult = round(row["Engagement"] / base_e, 1)
            anomalies.append({
                "Akun": row["Akun"],
                "Tanggal": row["Tanggal Jam (WIB)"],
                "Format": row["Format"],
                "Engagement": row["Engagement"],
                "Multiplier": mult,
                "Caption": (row["Caption"] or "")[:140],
                "Link": row["Link"]
            })
    anomalies = sorted(anomalies, key=lambda x: x["Multiplier"], reverse=True)[:5]

    topic_counts_df = (
        pd.DataFrame([{"Topik": k, "Jumlah": v} for k, v in topic_counter.most_common()])
        if topic_counter else pd.DataFrame()
    )

    all_kw = kw_own + kw_comp
    top_keywords_df = (
        pd.DataFrame([
            {
                "Kata Kunci": w,
                "Total": tot,
                "Brand Sendiri": kw_own.get(w, 0),
                "Kompetitor": kw_comp.get(w, 0)
            }
            for w, tot in all_kw.most_common(20)
        ])
        if all_kw else pd.DataFrame()
    )

    result_payload = {
        "has_data": True,
        "kpis": kpis,
        "brand_vs_competitor": {
            "own": own_summary,
            "competitor": comp_summary,
            "missing_followers_accounts": missing_followers_accounts,
        },
        "excluded_outliers": excluded_outliers,
        "account_comparison_df": account_comparison_df,
        "timeline_df": timeline_df,
        "timeline_by_group_df": timeline_by_group_df,
        "followers_history_df": followers_history_df,
        "sentiment_counts": sentiment_counts,
        "sentiment_by_group": sentiment_by_group,
        "pov_sentiment_counts": pov_sentiment_counts,
        "topic_counts_df": topic_counts_df,
        "top_keywords_df": top_keywords_df,
        "format_comparison_df": format_comparison_df,
        "best_time_df": best_time_df,
        "best_day_df": best_day_df,
        "best_time_heatmap_df": best_time_heatmap_df,
        "top_hashtags_df": top_hashtags_df,
        "top_mentions_df": top_mentions_df,
        "top_posts_df": top_posts_df,
        "anomalies": anomalies,
        "notable_comments": notable_comments[:25],
    }

    ws_row = db.query(Workspace).filter(Workspace.id == workspace_id).first()
    dom_lbl = get_domain_label(ws_row.domain_type if ws_row else None)
    result_payload["overview_insights"] = compute_overview_deep_insights(
        posts=posts,
        posts_df=posts_df,
        comment_rows=comment_rows,
    )
    result_payload["brand_intelligence"] = compute_brand_intelligence(
        posts=posts,
        comment_rows=comment_rows,
        snaps=snaps,
        analytics=result_payload,
        domain_label=dom_lbl,
    )
    result_payload["kol_quality"] = compute_kol_audience_quality(
        posts=posts,
        comment_rows=[(c_obj, ca_obj, p_obj) for c_obj, ca_obj, p_obj in comment_rows],
        snaps=snaps,
    )
    result_payload["marketplace_trends"] = marketplace_trends
    result_payload["gmaps_summary"] = _compute_gmaps_review_summary(posts, comment_rows)
    return result_payload


def _compute_gmaps_review_summary(posts: List[Post], comment_rows: List[Any]) -> Dict[str, Any]:
    """Aggregates real Google Maps reviews into rating KPIs, place comparison, and low-rating alerts."""
    gm_posts = [p for p in posts if (p.platform or "").lower() == "gmaps"]
    if not gm_posts:
        return {
            "has_data": False,
            "kpis": {
                "total_reviews": 0,
                "avg_rating": None,
                "low_rating_count": 0,
                "owner_reply_rate": None,
            },
            "places_df": pd.DataFrame(),
            "reviews_df": pd.DataFrame(),
            "low_rating_samples": [],
        }

    owner_replied_pids = set()
    for c_obj, _, p_obj in comment_rows:
        if (p_obj.platform or "").lower() == "gmaps" and getattr(c_obj, "is_brand_reply", False):
            owner_replied_pids.add(p_obj.id)

    ratings = [float(p.rating_score) for p in gm_posts if getattr(p, "rating_score", None) is not None]
    avg_rating = round(sum(ratings) / len(ratings), 2) if ratings else None
    low_posts = [p for p in gm_posts if getattr(p, "rating_score", None) is not None and float(p.rating_score) <= 3.0]
    owner_reply_rate = round((len(owner_replied_pids) / len(gm_posts)) * 100.0, 1)

    place_buckets: Dict[str, Dict[str, Any]] = {}
    review_rows = []
    low_rating_samples = []

    for p in sorted(gm_posts, key=lambda x: x.posted_at or datetime.datetime.min, reverse=True):
        key = p.brand_name or "-"
        b = place_buckets.setdefault(key, {
            "Lokasi / Tempat": key,
            "Tipe": "Brand Sendiri" if p.brand_type == "own" else "Kompetitor",
            "reviews": 0,
            "ratings": [],
            "low": 0,
            "replied": 0,
        })
        b["reviews"] += 1
        r_val = float(p.rating_score) if getattr(p, "rating_score", None) is not None else None
        if r_val is not None:
            b["ratings"].append(r_val)
            if r_val <= 3.0:
                b["low"] += 1
        replied = p.id in owner_replied_pids
        if replied:
            b["replied"] += 1

        dt_wib = (p.posted_at + datetime.timedelta(hours=7)) if p.posted_at else None
        review_rows.append({
            "Lokasi": key,
            "Tipe": b["Tipe"],
            "Pengulas": p.author_username or "-",
            "Rating": r_val,
            "Tanggal (WIB)": dt_wib.strftime("%Y-%m-%d %H:%M") if dt_wib else "-",
            "Ulasan": (p.content_text or "")[:180],
            "Respon Pemilik": "Sudah" if replied else "Belum",
            "Link": p.post_url or "",
        })
        if r_val is not None and r_val <= 3.0 and len(low_rating_samples) < 5:
            low_rating_samples.append({
                "place": key,
                "rating": r_val,
                "author": p.author_username or "-",
                "text": (p.content_text or "")[:140],
                "url": p.post_url or "",
            })

    places_list = []
    for b in place_buckets.values():
        places_list.append({
            "Lokasi / Tempat": b["Lokasi / Tempat"],
            "Tipe": b["Tipe"],
            "Jumlah Ulasan": b["reviews"],
            "Rata-rata Rating": round(sum(b["ratings"]) / len(b["ratings"]), 2) if b["ratings"] else None,
            "Ulasan <=3 Bintang": b["low"],
            "Admin Reply (%)": round((b["replied"] / b["reviews"]) * 100.0, 1) if b["reviews"] else 0.0,
        })

    return {
        "has_data": True,
        "kpis": {
            "total_reviews": len(gm_posts),
            "avg_rating": avg_rating,
            "low_rating_count": len(low_posts),
            "owner_reply_rate": owner_reply_rate,
        },
        "places_df": pd.DataFrame(places_list),
        "reviews_df": pd.DataFrame(review_rows),
        "low_rating_samples": low_rating_samples,
    }


def _fmt_num_or_na(val: Any, suffix: str = "") -> str:
    """Safely formats numbers or returns N/A when None/NaN."""
    if val is None or pd.isna(val):
        return "N/A"
    if isinstance(val, (int,)) or (isinstance(val, float) and val.is_integer() and not suffix):
        return f"{int(val):,}{suffix}"
    return f"{val}{suffix}"


def build_markdown_report(analytics: Dict[str, Any], workspace_name: str, period_label: str) -> str:
    """Builds a structured, actionable Brand Content, Identity & Strategy Report purely from real DB data."""
    if not analytics.get("has_data"):
        return f"# Brand Content & Identity Report — {workspace_name}\n\nBelum ada data postingan pada filter yang dipilih."

    k = analytics["kpis"]
    sent = analytics["sentiment_counts"]
    tot_sent = max(sum(sent.values()), 1)
    bvc = analytics.get("brand_vs_competitor", {})
    own_s = bvc.get("own", {})
    comp_s = bvc.get("competitor", {})
    bi = analytics.get("brand_intelligence") or {}

    lines = [
        f"# Brand Content & Identity Report — {workspace_name}",
        f"**Scope / Filter Aktif:** {period_label}",
        f"**Dibuat pada:** {(datetime.datetime.utcnow() + datetime.timedelta(hours=7)).strftime('%Y-%m-%d %H:%M')} WIB",
    ]

    if bi.get("has_data"):
        arch = bi["archetype"]
        lines.extend([
            f"**Fokus Analisis Utama:** {', '.join(bi['focus_accounts'])} ({bi['focus_label']} · Industri: {bi['domain_label']})",
            f"**Karakter Branding Saat Ini:** **{arch['title']}** — {arch['reason']}",
        ])

    lines.extend([
        "",
        "## 1. Ringkasan Performa & Posisi Kompetitif",
        f"- **Total Konten Dianalisis:** {k['total_posts']} konten ({k.get('post_per_week', 0)} post/minggu)",
        f"- **Total Engagement:** {k['total_engagement']:,} ({k['total_likes']:,} likes, {k['total_comments_metric']:,} komentar) · **Median Engagement/Post:** {k.get('median_engagement', 0)}",
        f"- **Total Views Terpantau:** {k['total_views']:,} · **Rata-rata ER:** {_fmt_num_or_na(k['avg_engagement_rate'], '%')}",
        f"- **Percakapan Audiens:** {k['total_talk_captured']} komentar publik dari {k['unique_talkers']} akun unik · **Balasan Admin:** {k['admin_replies_count']} ({k.get('admin_response_rate', 0)}% response rate)",
    ])

    if own_s.get("total_posts", 0) > 0 and comp_s.get("total_posts", 0) > 0:
        lines.extend([
            "",
            "### Head-to-Head: Brand Sendiri vs Kompetitor",
            f"- **Brand Sendiri:** {own_s['total_posts']} post ({own_s['post_per_week']}/mgg) · SOE **{own_s['share_of_engagement']}%** (Median {own_s['median_engagement']}) · Avg ER **{_fmt_num_or_na(own_s['avg_engagement_rate'], '%')}** · SOV **{own_s['share_of_voice']}%** · Response Rate **{own_s['admin_response_rate']}%**",
            f"- **Kompetitor:** {comp_s['total_posts']} post ({comp_s['post_per_week']}/mgg) · SOE **{comp_s['share_of_engagement']}%** (Median {comp_s['median_engagement']}) · Avg ER **{_fmt_num_or_na(comp_s['avg_engagement_rate'], '%')}** · SOV **{comp_s['share_of_voice']}%** · Response Rate **{comp_s['admin_response_rate']}%**",
        ])

    missing_f = bvc.get("missing_followers_accounts", [])
    if missing_f:
        lines.append(f"- **Catatan Validitas Data:** Snapshot followers belum tersedia untuk {', '.join(missing_f)} sehingga ER akun tersebut ditandai N/A.")

    if bi.get("has_data"):
        cs = bi["content_strategy"]
        bid = bi["brand_identity"]
        perc = bid["audience_perception"]

        gap_info = (
            f" · Jeda antar post rata-rata **{cs['avg_gap_days']} hari** (vakum terlama **{cs['max_gap_days']} hari**)"
            if cs.get("avg_gap_days") is not None else ""
        )
        lines.extend([
            "",
            f"## 2. Cara {bi['focus_label']} Membuat Konten",
            f"- **Ritme & Konsistensi Upload:** {cs['rhythm_label']}{gap_info}",
            f"- **Bauran Format:** Rasio Video/Reels **{cs['video_share_pct']}%** · Format paling efektif: **{cs['best_format']}**",
            f"- **Gaya Caption & Tone of Voice:** **{cs['tone_of_voice']}** · Panjang caption **{cs['caption_length_style']}** (rata-rata {cs['avg_words']} kata, {cs['avg_emojis']} emoji, {cs['avg_hashtags']} hashtag/post)",
            f"- **Kekuatan Hook & CTA:** **{cs['hook_pct']}%** memakai hook pembuka kuat · **{cs['action_cta_pct']}%** memuat CTA Aksi/Konversi · **{cs['engage_cta_pct']}%** memuat CTA Pemicu Diskusi · **{cs['collab_pct']}%** kolaborasi/mention akun lain",
            f"- **Pilar Dominan vs Paling Efektif:** Paling sering upload **{cs['dominant_pillar']}** ({cs['dominant_pillar_pct']}%), sedangkan engagement tertinggi ada di **{cs['best_engagement_pillar']}** (median {cs['best_engagement_pillar_median']} eng/post)",
        ])
        if cs["missing_pillars"]:
            lines.append(f"- **Pilar yang Belum Digarap (0 Post):** {', '.join(cs['missing_pillars'])}")

        pil_df = cs["pillar_df"]
        if not pil_df.empty:
            lines.append("- **Rincian Performa Content Pillar:**")
            for _, pr in pil_df.iterrows():
                lines.append(
                    f"  - **{pr['Content Pillar']}**: {int(pr['Jumlah Post'])} post ({pr['Porsi (%)']}%) · "
                    f"Median **{pr['Median Engagement']}** eng · Contoh: *\"{pr['Contoh Konten Terbaik']}\"* "
                )

        lines.extend([
            "",
            "## 3. Audit Citra & Tampilan Branding di Media Sosial",
        ])
        for ba in bid["bio_audits"]:
            lines.append(f"- **Profil {ba['username']} ({ba['platform']} · Skor Kelengkapan Bio {ba['completeness_score']}/100):**")
            lines.append(f"  - *Teks Bio Saat Ini:* `{ba['bio_text'].replace(chr(10), ' | ')}`")
            for chk in ba["checks"]:
                lines.append(f"  - **{chk['elemen']} [{chk['status']}]:** {chk['bukti']} -> *{chk['saran']}*")

        if bid["top_hashtags"]:
            ht_str = ", ".join([f"`{x['hashtag']}` ({x['count']}x)" for x in bid["top_hashtags"]])
            lines.append(f"- **Konsistensi Hashtag Identitas:** {ht_str}")

        lines.append(
            f"- **Persepsi & Respons Audiens ({bi['focus_label']}):** {perc['total_comments']} komentar publik "
            f"(**{perc['positive_pct']}% Positif**, **{perc['neutral_pct']}% Netral**, **{perc['negative_pct']}% Negatif**) · "
            f" Kedalaman diskusi **{perc['comment_to_like_pct']} komentar per 100 likes** · **Admin Response Rate {perc['admin_response_rate']}%**"
        )
        if perc["top_topics"]:
            lines.append("- **Topik yang Menempel di Audiens:** " + ", ".join([f"{t['topic']} ({t['count']})" for t in perc["top_topics"]]))
        kw_df = analytics.get("top_keywords_df", pd.DataFrame())
        if not kw_df.empty:
            lines.append("- **Kata Kunci Dominan Komentar:** " + ", ".join([f"{r['Kata Kunci']} ({r['Total']})" for _, r in kw_df.head(8).iterrows()]))

        if bi["competitor_gaps"]:
            lines.extend(["", "## 4. Analisis Celah Kompetitor (Competitor Gap)"])
            for cg in bi["competitor_gaps"]:
                lines.append(f"- **{cg['kategori']}:** {cg['temuan']}")

        if bi["recommendations"]:
            lines.extend(["", "## 5. Saran Konten Konkret & Rencana Eksekusi"])
            for rec in bi["recommendations"]:
                lines.extend([
                    f"### [{rec['prioritas']}] {rec['judul']}",
                    f"- **Alasan Data:** {rec['alasan_data']}",
                    f"- **Saran Eksekusi:** {rec['eksekusi']}",
                    f"- **Waktu Tayang Optimal:** {rec['waktu_tayang']}",
                ])

    acc_df = analytics["account_comparison_df"]
    if not acc_df.empty:
        lines.extend(["", "## 6. Lampiran Perbandingan Akun & Waktu Terbaik"])
        for _, r in acc_df.iterrows():
            foll_s = _fmt_num_or_na(r["Followers"])
            er_s = _fmt_num_or_na(r["Avg ER (%)"], "%")
            lines.append(
                f"- **{r['Akun']} ({r['Tipe']}):** {foll_s} followers | "
                f"{r['Jumlah Post']} post ({r['Post / Minggu']}/mgg) | Median Eng {r['Median Eng']} | SOE {r['Share of Eng (%)']}% | Avg ER {er_s} | Response Rate {r['Response Rate (%)']}%"
            )

    bt_df = analytics["best_time_df"]
    if not bt_df.empty:
        sort_col = "Median Engagement" if "Median Engagement" in bt_df.columns else "Rata-rata Engagement"
        top_hours = bt_df.sort_values(sort_col, ascending=False).head(3)
        lines.append(
            "- **Jam Posting Terbaik (WIB):** "
            + ", ".join([f"**{int(r['Jam (WIB)']):02d}:00 WIB** (median {r[sort_col]} eng dari {int(r['Jumlah Post'])} post)" for _, r in top_hours.iterrows()])
        )

    if analytics["anomalies"]:
        lines.extend(["", "## 7. Konten Breakout (Lonjakan >= 2x Median Akun)"])
        for a in analytics["anomalies"]:
            link_part = f" — [Lihat Post]({a['Link']})" if a.get("Link") else ""
            lines.append(
                f"- **{a['Akun']}** ({a['Format']}, {a['Tanggal']}): **{a['Engagement']:,} engagement ({a['Multiplier']}x median)**{link_part}"
            )

    if analytics["notable_comments"]:
        lines.extend(["", "## 8. Sorotan Komentar Penting Audiens"])
        for nc in analytics["notable_comments"][:8]:
            c_link_part = f" — [Link]({nc['Link Komentar']})" if nc.get("Link Komentar") else ""
            lines.append(f"- **{nc['Penulis']}** ({nc['Topik']} · {nc['Sentimen']}): \"{nc['Komentar']}\"{c_link_part}")

    kol = analytics.get("kol_quality") or {}
    lines.extend(["", "## 9. Kualitas Audiens & Deteksi Fake Engagement (KOL)"])
    kol_df = kol.get("accounts_df")
    if kol.get("has_data") and isinstance(kol_df, pd.DataFrame) and not kol_df.empty:
        lines.append(f"- **Status Evaluasi KOL:** {kol.get('summary_status', 'N/A')}")
        for _, kr in kol_df.iterrows():
            f_sc = _fmt_num_or_na(kr.get("Skor Keaslian Followers"))
            c_sc = _fmt_num_or_na(kr.get("Skor Komentar Organik"))
            er_s = _fmt_num_or_na(kr.get("Avg ER (%)"), "%")
            lines.append(
                f"- **{kr.get('Akun')} ({kr.get('Platform')})**: "
                f"Skor Followers **{f_sc}**, Skor Komentar Organik **{c_sc}**, "
                f"ER **{er_s}**, Indikasi Pod: **{kr.get('Indikasi Pod', 'N/A')}**, "
                f"Kualitas: **{kr.get('Status Kualitas', 'N/A')}**"
            )
        pod_df = kol.get("pod_suspects_df")
        if isinstance(pod_df, pd.DataFrame) and not pod_df.empty:
            top_sus = ", ".join([
                f"{sr['Akun Komentator']} ({int(sr['Jumlah Post Dikomentari'])} post, skor {sr['Skor Risiko Pod']})"
                for _, sr in pod_df.head(5).iterrows()
            ])
            lines.append(f"- **Suspek Engagement Pod / Arisan Teratas:** {top_sus}")
    else:
        lines.append("- **Kualitas Audiens KOL:** N/A (Snapshot followers atau jumlah komentar audiens belum mencukupi).")

    mkt = analytics.get("marketplace_trends") or {}
    lines.extend(["", "## 10. Tren Produk Marketplace (Shopee)"])
    if mkt.get("has_data"):
        mk = mkt.get("kpis") or {}
        lines.append(
            f"- **Ringkasan Produk:** {mk.get('total_products', 0)} produk · "
            f"Total Terjual **{_fmt_num_or_na(mk.get('total_sold'))}** · "
            f"Rata-rata Harga **Rp {_fmt_num_or_na(mk.get('avg_price'))}** "
            f"(Median Rp {_fmt_num_or_na(mk.get('median_price'))}) · "
            f"Rata-rata Rating **{_fmt_num_or_na(mk.get('avg_rating'))}** · "
            f"Total Ulasan **{mk.get('total_reviews', 0):,}**"
        )
        tp_mkt = mkt.get("trending_products_df")
        if isinstance(tp_mkt, pd.DataFrame) and not tp_mkt.empty:
            for _, mr in tp_mkt.head(5).iterrows():
                lines.append(
                    f"  - **{mr.get('Produk')}** ({mr.get('Kata Kunci / Toko')}): "
                    f"Rp {_fmt_num_or_na(mr.get('Harga (Rp)'))} · "
                    f"Terjual {_fmt_num_or_na(mr.get('Terjual'))} · "
                    f"Rating {_fmt_num_or_na(mr.get('Rating'))}"
                )
    else:
        lines.append(f"- **Tren Produk Marketplace:** N/A ({mkt.get('status_note', 'Belum ada data Shopee pada filter aktif.')})")

    gm = analytics.get("gmaps_summary") or {}
    lines.extend(["", "## 11. Ringkasan Review Google Maps"])
    if gm.get("has_data"):
        gk = gm.get("kpis") or {}
        lines.append(
            f"- **Ringkasan Lokasi:** {gk.get('total_reviews', 0)} ulasan · "
            f"Rata-rata Rating **{_fmt_num_or_na(gk.get('avg_rating'))}/5** · "
            f"Ulasan <=3 Bintang **{gk.get('low_rating_count', 0)}** · "
            f"Admin Reply Rate **{_fmt_num_or_na(gk.get('owner_reply_rate'), '%')}**"
        )
    else:
        lines.append("- **Review Google Maps:** N/A (Belum ada objek Google Maps pada filter aktif.)")

    return "\n".join(lines)


def answer_ai_assistant_question(
    question: str,
    analytics: Dict[str, Any],
    workspace_name: str,
    chat_history: Optional[List[Dict[str, str]]] = None
) -> Dict[str, str]:
    """
    Answers user questions strictly grounded in real DB analytics with multi-turn memory.
    Uses Gemini API when GEMINI_API_KEY is configured, otherwise runs deterministic Data-Grounded Analyst.
    """
    if not analytics.get("has_data"):
        return {
            "mode": "local_data_engine",
            "answer": "Belum ada data Instagram di project ini. Silakan tarik data melalui Manage Objects atau Tarik Ulang Data."
        }

    report_context = build_markdown_report(analytics, workspace_name, "Data Terpilih")
    history_text = ""
    if chat_history:
        recent_turns = chat_history[-6:]
        history_text = "\n".join([f"{t.get('role', 'user').upper()}: {t.get('content', '')}" for t in recent_turns])

    api_key = os.getenv("GEMINI_API_KEY", "").strip()

    if api_key:
        try:
            from google import genai
            client = genai.Client(api_key=api_key)
            prompt = (
                "Kamu adalah AI Brand Assistant berbahasa Indonesia yang membantu pemilik kafe/UMKM atau analis sosmed.\n"
                "ATURAN MUTLAK: Hanya gunakan angka, nama akun, topik, hashtag, dan kutipan komentar dari DATA FAKTUAL di bawah ini. "
                "Dilarang keras mengarang angka atau fakta di luar konteks. Jawab ringkas, tajam, dan praktis.\n\n"
                f"=== DATA FAKTUAL DATABASE ===\n{report_context}\n\n"
                + (f"=== RIWAYAT CHAT SEBELUMNYA ===\n{history_text}\n\n" if history_text else "")
                + f"=== PERTANYAAN PENGGUNA ===\n{question}"
            )
            resp = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
            if resp and resp.text:
                return {"mode": "gemini_llm", "answer": resp.text.strip()}
        except Exception as e:
            fallback_note = f"*(Catatan: Gemini API tidak merespons [{e}], dialihkan ke Mesin Analisis Data Lokal)*\n\n"
            local_ans = _deterministic_grounded_answer(question, analytics)
            return {"mode": "local_data_engine", "answer": fallback_note + local_ans}

    return {
        "mode": "local_data_engine",
        "answer": _deterministic_grounded_answer(question, analytics)
    }


def _deterministic_grounded_answer(question: str, analytics: Dict[str, Any]) -> str:
    """Data-grounded deterministic analyst responding strictly from computed DB stats."""
    q = (question or "").lower()
    k = analytics["kpis"]
    acc_df = analytics["account_comparison_df"]
    fmt_df = analytics["format_comparison_df"]
    bt_df = analytics["best_time_df"]
    bd_df = analytics.get("best_day_df", pd.DataFrame())
    top_df = analytics["top_posts_df"]
    sent = analytics["sentiment_counts"]
    notable = analytics["notable_comments"]
    bi = analytics.get("brand_intelligence") or {}

    sections = []

    if bi.get("has_data") and any(w in q for w in ["branding", "citra", "identitas", "bio", "tampilan", "pillar", "pilar", "cara", "gaya", "konten", "saran", "rekomendasi", "ide", "strategi", "campaign"]):
        arch = bi["archetype"]
        cs = bi["content_strategy"]
        sections.append(
            f"**Karakter & Cara Brand Membuat Konten ({', '.join(bi['focus_accounts'])}):**\n"
            f"- **Persona Saat Ini:** **{arch['title']}** — {arch['reason']}\n"
            f"- **Pilar Dominan:** **{cs['dominant_pillar']}** ({cs['dominant_pillar_pct']}%), sedangkan median engagement tertinggi ada di **{cs['best_engagement_pillar']}** (**{cs['best_engagement_pillar_median']}** eng/post).\n"
            f"- **Gaya Caption & CTA:** {cs['tone_of_voice']} · {cs['caption_length_style']} · Hook kuat **{cs['hook_pct']}%** · CTA Konversi **{cs['action_cta_pct']}%** · CTA Diskusi **{cs['engage_cta_pct']}%**."
        )
        if bi["brand_identity"]["bio_audits"]:
            ba0 = bi["brand_identity"]["bio_audits"][0]
            weak_checks = [f"**{c['elemen']}** ({c['saran']})" for c in ba0["checks"] if c["status"] not in ("Ada", "Lengkap")]
            bio_summary = f"Skor kelengkapan Bio **{ba0['completeness_score']}/100**."
            if weak_checks:
                bio_summary += " Perlu dilengkapi: " + "; ".join(weak_checks[:3])
            sections.append(f"**Audit Tampilan Profil & Bio ({ba0['username']}):** {bio_summary}")
        if bi["recommendations"]:
            rec_bullets = "\n".join([
                f"- **[{r['prioritas']}] {r['judul']}** — *{r['alasan_data']}* -> **Aksi:** {r['eksekusi']} (*{r['waktu_tayang']}*)"
                for r in bi["recommendations"][:4]
            ])
            sections.append(f"**Saran Konten Konkret Berbasis Data:**\n{rec_bullets}")

    if any(w in q for w in ["komen", "sentimen", "keluhan", "negatif", "tanya", "harga", "audiens", "pembeli"]):
        tot_s = max(sum(sent.values()), 1)
        sections.append(
            f"**Ringkasan Sentimen Komentar:**\n"
            f"Dari **{k['total_talk_captured']}** komentar audiens (**{k['unique_talkers']}** akun unik): "
            f"**{round(sent['positive']/tot_s*100, 1)}% Positif**, **{round(sent['neutral']/tot_s*100, 1)}% Netral**, "
            f"dan **{round(sent['negative']/tot_s*100, 1)}% Negatif**."
        )
        if not analytics["topic_counts_df"].empty:
            top_topics = ", ".join([f"{r['Topik']} ({r['Jumlah']})" for _, r in analytics["topic_counts_df"].head(4).iterrows()])
            sections.append(f"**Topik Dominan:** {top_topics}")
        if notable:
            ex = "\n".join([
                f"- `{nc['Penulis']}` ({nc['Topik']}): *\"{nc['Komentar']}\"* " + (f"([Lihat]({nc['Link Komentar']}))" if nc.get("Link Komentar") else "")
                for nc in notable[:5]
            ])
            sections.append(f"**Contoh Komentar Relevan:**\n{ex}")

    if any(w in q for w in ["jam", "hari", "waktu", "kapan", "jadwal", "format", "reel", "post", "posting", "campaign", "ide", "saran"]):
        best_fmt = None
        if not fmt_df.empty:
            fmt_col = "Median Engagement" if "Median Engagement" in fmt_df.columns else "Rata-rata Engagement"
            fmt_sorted = fmt_df.sort_values(fmt_col, ascending=False)
            best_fmt = fmt_sorted.iloc[0]["Format"]
            fmt_lines = "\n".join([
                f"- **{r['Format']}** ({int(r['Jumlah Post'])} konten): median **{r.get('Median Engagement', r['Rata-rata Engagement'])} eng**, rata-rata **{r['Rata-rata Likes']} likes**, **{r['Rata-rata Komentar']} komen**, ER **{_fmt_num_or_na(r['Rata-rata ER (%)'], '%')}**"
                for _, r in fmt_df.iterrows()
            ])
            sections.append(f"**Performa Format Konten:**\n{fmt_lines}")

        best_hour_str = None
        if not bt_df.empty:
            bt_col = "Median Engagement" if "Median Engagement" in bt_df.columns else "Rata-rata Engagement"
            top_h = bt_df.sort_values(bt_col, ascending=False).head(3)
            best_hour_str = f"{int(top_h.iloc[0]['Jam (WIB)']):02d}:00 WIB"
            h_lines = ", ".join([f"**{int(r['Jam (WIB)']):02d}:00 WIB** (median {r[bt_col]} eng)" for _, r in top_h.iterrows()])
            sections.append(f"**Jam Posting Terbaik:** {h_lines}")

        best_day_str = None
        if not bd_df.empty:
            bd_col = "Median Engagement" if "Median Engagement" in bd_df.columns else "Rata-rata Engagement"
            top_d = bd_df.sort_values(bd_col, ascending=False).head(2)
            best_day_str = str(top_d.iloc[0]["Hari"])
            d_lines = ", ".join([f"**{r['Hari']}** (median {r[bd_col]} eng)" for _, r in top_d.iterrows()])
            sections.append(f"**Hari Posting Terbaik:** {d_lines}")

        if not analytics["top_hashtags_df"].empty:
            tags = ", ".join([f"`{r['Hashtag']}` ({int(r['Total Engagement'])} eng)" for _, r in analytics["top_hashtags_df"].head(5).iterrows()])
            sections.append(f"**Hashtag Campaign Terkuat:** {tags}")

        # Grounded Concrete Campaign Recommendation
        action_bullets = []
        if best_fmt:
            action_bullets.append(f"Prioritaskan format **{best_fmt}** karena median engagement paling tinggi.")
        if best_day_str and best_hour_str:
            action_bullets.append(f"Jadwalkan publikasi utama pada hari **{best_day_str}** sekitar pukul **{best_hour_str}**.")
        if notable:
            first_topic = notable[0]["Topik"]
            action_bullets.append(f"Siapkan materi yang menjawab topik **{first_topic}** yang banyak muncul di komentar.")
        if action_bullets:
            sections.append("**Rekomendasi Aksi Campaign:**\n" + "\n".join([f"- {b}" for b in action_bullets]))

    if any(w in q for w in ["kompetitor", "saingan", "menang", "top", "ramai", "viral", "breakout", "unggul"]) or not sections:
        if not acc_df.empty:
            acc_lines = "\n".join([
                f"- **{r['Akun']} ({r['Tipe']})**: {_fmt_num_or_na(r['Followers'])} followers · Avg ER **{_fmt_num_or_na(r['Avg ER (%)'], '%')}** · SOE **{r.get('Share of Eng (%)', 0)}%** · Median Eng **{r.get('Median Eng', 0)}** · {r['Total Likes']:,} likes · {r['Total Komentar']:,} komen"
                for _, r in acc_df.iterrows()
            ])
            sections.append(f"**Perbandingan Akun:**\n{acc_lines}")
        if not top_df.empty:
            tp_lines = "\n".join([
                f"- **{r['Akun']}** [{r['Format']} · {r['Tanggal Jam (WIB)']}]: **{r['Engagement']:,} engagement** ({r['Likes']} likes, {r['Komentar']} komen) — \"{str(r['Caption'])[:80]}...\""
                + (f" ([Buka]({r['Link']}))" if r.get("Link") else "")
                for _, r in top_df.head(3).iterrows()
            ])
            sections.append(f"**Top 3 Konten:**\n{tp_lines}")
        if analytics["anomalies"]:
            a0 = analytics["anomalies"][0]
            sections.append(
                f"**Lonjakan Breakout:** `{a0['Akun']}` meraih **{a0['Engagement']:,} engagement ({a0['Multiplier']}x median akun)** pada {a0['Tanggal']}."
            )

    return "\n\n".join(sections)
