"""
Marketplace Product Trends & Buyer Pain-Points Engine (Shopee & E-Commerce)
Strict Zero-Dummy Policy: aggregates strictly real captured marketplace Post & CommentAnalysis rows,
returning None / N/A safely when pricing, sold counts, or ratings are missing.
"""

import datetime
import statistics
from typing import Any, Dict, List, Optional, Tuple
from collections import Counter

import pandas as pd
from sqlalchemy import func
from sqlalchemy.orm import Session

from src.database.models import Comment, CommentAnalysis, Post

MARKETPLACE_PLATFORMS = ("shopee", "tokopedia", "lazada")

_FRICTION_LABELS = {
    "material_thin": "Bahan Tipis / Nerawang",
    "sizing_issue": "Ukuran / Sizing Tidak Sesuai",
    "stitching": "Jahitan / Kualitas Finishing",
    "shipping_delay": "Pengiriman Lambat / Packing",
    "taste_issue": "Keluhan Rasa / Produk",
    "portion_stingy": "Porsi / Isi Kurang",
    "price:expensive": "Harga Dinilai Mahal",
    "price:competitor_comparison": "Bandingkan Harga Kompetitor",
    "price:bargain": "Minta Diskon / Promo / Ongkir",
}


def _empty_marketplace_result(status_note: str) -> Dict[str, Any]:
    return {
        "has_data": False,
        "kpis": {
            "total_products": 0,
            "total_sold": None,
            "avg_price": None,
            "median_price": None,
            "min_price": None,
            "max_price": None,
            "avg_rating": None,
            "total_reviews": 0,
        },
        "trending_products_df": pd.DataFrame(
            columns=[
                "Produk",
                "Kata Kunci / Toko",
                "Harga (Rp)",
                "Terjual",
                "Rating",
                "Ulasan",
                "Sentimen Positif (%)",
                "Link",
            ]
        ),
        "keyword_summary_df": pd.DataFrame(
            columns=[
                "Kata Kunci / Toko",
                "Tipe",
                "Jumlah Produk",
                "Total Terjual",
                "Rata-rata Harga (Rp)",
                "Rata-rata Rating",
                "Total Ulasan",
            ]
        ),
        "buyer_pain_points_df": pd.DataFrame(
            columns=[
                "Kategori Friksi / Harga",
                "Jumlah Ulasan",
                "Persentase (%)",
                "Contoh Keluhan",
            ]
        ),
        "status_note": status_note,
    }


def compute_marketplace_trends(
    db: Session,
    workspace_id: int,
    ownership_filter: str = "Semua",
    account_filter: str = "Semua",
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
) -> Dict[str, Any]:
    """
    Aggregates real marketplace product listings (Shopee) and buyer reviews into KPIs,
    trending product rankings, keyword/shop comparisons, and buyer pain-point insights.
    """
    q = (
        db.query(Post)
        .filter(
            Post.workspace_id == workspace_id,
            func.lower(Post.platform).in_(MARKETPLACE_PLATFORMS),
        )
    )

    own_norm = (ownership_filter or "Semua").strip().lower()
    if own_norm in ("brand sendiri", "milik sendiri (own)", "own"):
        q = q.filter(Post.brand_type == "own")
    elif own_norm in ("kompetitor", "competitor", "kompetitor (competitor)"):
        q = q.filter(Post.brand_type == "competitor")

    acc_norm = (account_filter or "Semua").strip()
    if acc_norm and acc_norm.lower() != "semua":
        clean_acc = acc_norm.lstrip("@").strip().lower()
        q = q.filter(func.lower(Post.brand_name) == clean_acc)

    posts: List[Post] = q.all()

    if date_from or date_to:
        filtered_posts: List[Post] = []
        for p in posts:
            ref_dt = p.posted_at or p.created_at
            if ref_dt is None:
                continue
            p_date = ref_dt.date()
            if date_from and p_date < date_from:
                continue
            if date_to and p_date > date_to:
                continue
            filtered_posts.append(p)
        posts = filtered_posts

    if not posts:
        return _empty_marketplace_result(
            "Belum ada data tren produk marketplace (Shopee) untuk filter aktif. "
            "Konfigurasikan cookies/proxy Shopee opsional di sidebar lalu tambahkan kata kunci produk "
            "(mis. 'baju linen') atau nama toko di OA Watchlist."
        )

    post_ids = [p.id for p in posts]
    comment_rows = (
        db.query(Comment, CommentAnalysis)
        .outerjoin(CommentAnalysis, Comment.id == CommentAnalysis.comment_id)
        .filter(
            Comment.workspace_id == workspace_id,
            Comment.post_id.in_(post_ids),
        )
        .all()
    )

    comments_by_post: Dict[int, List[Tuple[Comment, Optional[CommentAnalysis]]]] = {}
    for c_obj, ca_obj in comment_rows:
        comments_by_post.setdefault(c_obj.post_id, []).append((c_obj, ca_obj))

    prices = [float(p.price_mentioned) for p in posts if p.price_mentioned is not None and float(p.price_mentioned) > 0]
    sold_vals = [int(p.sold_count) for p in posts if p.sold_count is not None and int(p.sold_count) >= 0]
    rating_vals = [float(p.rating_score) for p in posts if p.rating_score is not None and float(p.rating_score) > 0]

    total_reviews_sum = 0
    product_rows: List[Dict[str, Any]] = []
    kw_buckets: Dict[Tuple[str, str], Dict[str, Any]] = {}

    pain_counter: Counter = Counter()
    pain_examples: Dict[str, str] = {}
    total_pain_mentions = 0

    for p in posts:
        p_comms = comments_by_post.get(p.id, [])
        rev_count = max(int(p.comments_count or 0), len(p_comms))
        total_reviews_sum += rev_count

        pos_count = 0
        analyzed_count = 0
        for c_obj, ca_obj in p_comms:
            if ca_obj is not None:
                if ca_obj.sentiment in ("positive", "neutral", "negative"):
                    analyzed_count += 1
                    if ca_obj.sentiment == "positive":
                        pos_count += 1
                if ca_obj.friction_detected:
                    cat = ca_obj.friction_category or "kualitas_lainnya"
                    pain_counter[cat] += 1
                    total_pain_mentions += 1
                    if cat not in pain_examples and c_obj.text_raw:
                        pain_examples[cat] = c_obj.text_raw.strip()[:140]
                if ca_obj.price_sensitivity:
                    pcat = f"price:{ca_obj.price_sensitivity_type or 'expensive'}"
                    pain_counter[pcat] += 1
                    total_pain_mentions += 1
                    if pcat not in pain_examples and c_obj.text_raw:
                        pain_examples[pcat] = c_obj.text_raw.strip()[:140]

        pos_pct = round((pos_count / analyzed_count) * 100.0, 1) if analyzed_count > 0 else None
        price_val = float(p.price_mentioned) if (p.price_mentioned is not None and float(p.price_mentioned) > 0) else None
        sold_val = int(p.sold_count) if (p.sold_count is not None and int(p.sold_count) >= 0) else None
        rating_val = round(float(p.rating_score), 2) if (p.rating_score is not None and float(p.rating_score) > 0) else None
        st_type = (p.source_stream_type or "account").lower()

        product_rows.append({
            "Produk": (p.content_text or "").strip() or f"Produk {p.post_id}",
            "Kata Kunci / Toko": p.brand_name,
            "Harga (Rp)": price_val,
            "Terjual": sold_val,
            "Rating": rating_val,
            "Ulasan": rev_count,
            "Sentimen Positif (%)": pos_pct,
            "Link": p.post_url or "",
            "_sort_sold": sold_val if sold_val is not None else -1,
            "_sort_comments": rev_count,
        })

        bk_key = (p.brand_name, st_type)
        bucket = kw_buckets.setdefault(
            bk_key,
            {
                "Kata Kunci / Toko": p.brand_name,
                "Tipe": "Keyword Tren" if st_type in ("keyword", "hashtag") else "Toko",
                "count": 0,
                "sold_list": [],
                "price_list": [],
                "rating_list": [],
                "reviews": 0,
            },
        )
        bucket["count"] += 1
        if sold_val is not None:
            bucket["sold_list"].append(sold_val)
        if price_val is not None:
            bucket["price_list"].append(price_val)
        if rating_val is not None:
            bucket["rating_list"].append(rating_val)
        bucket["reviews"] += rev_count

    product_rows.sort(key=lambda r: (r["_sort_sold"], r["_sort_comments"]), reverse=True)
    for r in product_rows:
        r.pop("_sort_sold", None)
        r.pop("_sort_comments", None)

    trending_products_df = pd.DataFrame(product_rows)

    kw_rows: List[Dict[str, Any]] = []
    for bk in kw_buckets.values():
        kw_rows.append({
            "Kata Kunci / Toko": bk["Kata Kunci / Toko"],
            "Tipe": bk["Tipe"],
            "Jumlah Produk": bk["count"],
            "Total Terjual": sum(bk["sold_list"]) if bk["sold_list"] else None,
            "Rata-rata Harga (Rp)": round(statistics.mean(bk["price_list"]), 0) if bk["price_list"] else None,
            "Rata-rata Rating": round(statistics.mean(bk["rating_list"]), 2) if bk["rating_list"] else None,
            "Total Ulasan": bk["reviews"],
        })
    kw_rows.sort(
        key=lambda r: (
            r["Total Terjual"] if r["Total Terjual"] is not None else -1,
            r["Total Ulasan"],
            r["Jumlah Produk"],
        ),
        reverse=True,
    )
    keyword_summary_df = pd.DataFrame(kw_rows)

    pain_rows: List[Dict[str, Any]] = []
    for cat_key, cnt in pain_counter.most_common():
        label = _FRICTION_LABELS.get(cat_key, cat_key.replace("_", " ").title())
        pct = round((cnt / total_pain_mentions) * 100.0, 1) if total_pain_mentions > 0 else 0.0
        pain_rows.append({
            "Kategori Friksi / Harga": label,
            "Jumlah Ulasan": cnt,
            "Persentase (%)": pct,
            "Contoh Keluhan": pain_examples.get(cat_key, ""),
        })
    buyer_pain_points_df = (
        pd.DataFrame(pain_rows)
        if pain_rows
        else pd.DataFrame(
            columns=["Kategori Friksi / Harga", "Jumlah Ulasan", "Persentase (%)", "Contoh Keluhan"]
        )
    )

    kpis = {
        "total_products": len(posts),
        "total_sold": sum(sold_vals) if sold_vals else None,
        "avg_price": round(statistics.mean(prices), 0) if prices else None,
        "median_price": round(statistics.median(prices), 0) if prices else None,
        "min_price": round(min(prices), 0) if prices else None,
        "max_price": round(max(prices), 0) if prices else None,
        "avg_rating": round(statistics.mean(rating_vals), 2) if rating_vals else None,
        "total_reviews": total_reviews_sum,
    }

    return {
        "has_data": True,
        "kpis": kpis,
        "trending_products_df": trending_products_df,
        "keyword_summary_df": keyword_summary_df,
        "buyer_pain_points_df": buyer_pain_points_df,
        "status_note": f"Menampilkan {len(posts)} produk marketplace nyata dari {len(kw_buckets)} kata kunci/toko.",
    }
