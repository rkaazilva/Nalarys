"""
KOL Fake Engagement & Audience Quality Module (R2, R6).

Evaluates creator/brand account authenticity strictly from captured DB records
(posts, comments, profile snapshots) with a strict Zero-Dummy Policy:
- Returns None ("N/A") whenever follower snapshots, stream types, or comment counts
  are insufficient or inapplicable (e.g. non-account streams, ONM, < 5 audience comments).
- Guards against false-positive burst detection when comment timestamps lack per-comment
  resolution (scrape-time uniform timestamps).
"""

import datetime
import math
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Set, Tuple
import pandas as pd

from src.engine.public_persona import get_follower_tier_benchmark
from src.ingestion.oa_manager import format_object_label


ACCOUNTS_DF_COLUMNS = [
    "Akun",
    "Platform",
    "Followers",
    "Following",
    "Rasio F/F",
    "Avg ER (%)",
    "Benchmark ER (%)",
    "Skor Keaslian Followers",
    "Skor Komentar Organik",
    "Indikasi Pod",
    "Status Kualitas",
]

POD_SUSPECTS_DF_COLUMNS = [
    "Akun Komentator",
    "Target Akun",
    "Platform",
    "Jumlah Post Dikomentari",
    "Total Komentar",
    "Rasio Generik (%)",
    "Burst Hits",
    "Skor Risiko Pod",
]

_NON_ACCOUNT_PLATFORMS = {"onm", "shopee"}

_GENERIC_POD_PHRASES = {
    "keren",
    "keren kak",
    "keren banget",
    "keren bgt",
    "mantap",
    "mantap kak",
    "mantap jiwa",
    "mantul",
    "nice",
    "nice post",
    "nice pict",
    "nice pic",
    "cakep",
    "cakep kak",
    "kece",
    "bagus",
    "bagus banget",
    "bagus bgt",
    "lucu",
    "cantik",
    "ganteng",
    "folback",
    "follback",
    "folbek",
    "done",
    "done kak",
    "mampir",
    "mampir balik",
    "izin mampir",
    "auto like",
    "autolike",
    "saling support",
    "support terus",
    "semangat",
    "semangat terus",
    "semangat kak",
    "gaskeun",
    "lanjut",
    "lanjutkan",
    "top",
    "good",
    "good job",
    "great",
    "amazing",
    "awesome",
    "cool",
    "wow",
    "love it",
    "love this",
    "lfl",
    "fff",
    "hadir",
    "nyimak",
    "ikut nyimak",
    "sukses terus",
    "sukses selalu",
    "terbaik",
    "panutan",
    "setuju",
}

_HONORIFIC_SUFFIXES = {"kak", "min", "mimin", "bang", "bro", "sis", "gan", "mas", "mbak", "mba", "ya", "nih", "deh", "dong", "lah"}

_SUBSTANTIVE_SHORT_RE = re.compile(
    r"(\?|\b(?:harga|berapa|pricelist|lokasi|alamat|dimana|ready|stok|stock|size|ukuran|"
    r"warna|bahan|ongkir|order|pesan|beli|buka|jam|menu|promo|diskon|link|wa)\b)",
    re.IGNORECASE,
)

_EMOJI_STRIP_RE = re.compile(
    "["
    "\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U00002702-\U000027B0"
    "\U0000FE00-\U0000FE0F"
    "\U0000200D"
    "]+",
    flags=re.UNICODE,
)


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _to_utc_naive(val: Any) -> Optional[datetime.datetime]:
    if val is None:
        return None
    if isinstance(val, datetime.datetime):
        if val.tzinfo is not None:
            return val.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
            return dt
        except Exception:
            return None
    return None


def _safe_median(values: List[float]) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return float(s[mid])
    return float((s[mid - 1] + s[mid]) / 2.0)


def _infer_stream_type(brand_name: str, explicit_stream: Optional[str]) -> str:
    st = (explicit_stream or "").strip().lower()
    if st in ("account", "hashtag", "keyword"):
        return st
    bn = (brand_name or "").strip()
    if bn.startswith("#"):
        return "hashtag"
    if " " in bn:
        return "keyword"
    return "account"


def _normalize_handle(name: str, stream_type: str) -> str:
    clean = (name or "").strip()
    if stream_type == "account":
        clean = clean.lstrip("@")
    return clean.lower()


def _format_platform_label(plat_low: str) -> str:
    if plat_low == "onm":
        return "ONM"
    if plat_low == "x":
        return "X"
    return plat_low.capitalize()


def _normalize_comment_text(raw_text: str) -> str:
    txt = (raw_text or "").strip().lower()
    txt = re.sub(r"https?://\S+|@\w+", " ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _is_generic_pod_comment(raw_text: str) -> bool:
    """Detects emoji-only, <=2 word low-substance, or generic engagement-pod/arisan phrases."""
    norm = _normalize_comment_text(raw_text)
    if not norm:
        return True

    no_emoji = _EMOJI_STRIP_RE.sub(" ", norm)
    alnum_tokens = re.findall(r"[a-z0-9]+", no_emoji.lower())
    if not alnum_tokens:
        # Emoji/punctuation-only comment
        return True

    # Strip repeated trailing honorifics for phrase matching (e.g. "keren kak", "mantap min")
    phrase_no_punct = " ".join(alnum_tokens)
    if phrase_no_punct in _GENERIC_POD_PHRASES:
        return True

    trimmed_tokens = [t for t in alnum_tokens if t not in _HONORIFIC_SUFFIXES]
    if trimmed_tokens and " ".join(trimmed_tokens) in _GENERIC_POD_PHRASES:
        return True

    # Short <= 2 word comments unless they are real buyer/product questions
    if len(alnum_tokens) <= 2:
        if _SUBSTANTIVE_SHORT_RE.search(norm):
            return False
        return True

    # Slightly longer pure-pod phrases (e.g. "keren banget kak saling support ya")
    if len(alnum_tokens) <= 5:
        for phrase in _GENERIC_POD_PHRASES:
            if " " in phrase and phrase in phrase_no_punct:
                return True

    return False


def _normalize_comment_rows(
    comment_rows: List[Any],
    posts: List[Any],
) -> List[Tuple[Any, Any, Any]]:
    """
    Normalizes comment_rows into (comment_obj, analysis_obj, post_obj) tuples.
    Supports:
    - (Comment, CommentAnalysis, Post) 3-tuples (social_analytics.py standard)
    - (Comment, Post) or (Comment, CommentAnalysis) 2-tuples
    - Single Comment ORM/dict objects linked via post_id -> posts
    """
    posts_by_pk: Dict[Any, Any] = {}
    posts_by_ext_id: Dict[str, Any] = {}
    for p in posts or []:
        pk = _get_field(p, "id")
        ext_id = _get_field(p, "post_id")
        if pk is not None:
            posts_by_pk[pk] = p
        if ext_id is not None:
            posts_by_ext_id[str(ext_id)] = p

    def _find_post_for_comment(c_obj: Any) -> Any:
        pid = _get_field(c_obj, "post_id")
        if pid is not None:
            if pid in posts_by_pk:
                return posts_by_pk[pid]
            if str(pid) in posts_by_ext_id:
                return posts_by_ext_id[str(pid)]
        plat = _get_field(c_obj, "platform")
        bname = _get_field(c_obj, "brand_name") or _get_field(c_obj, "username")
        if plat or bname:
            return {
                "id": pid,
                "post_id": pid or "",
                "platform": plat or "instagram",
                "brand_name": bname or "",
                "source_stream_type": _get_field(c_obj, "source_stream_type"),
                "posted_at": _get_field(c_obj, "posted_at"),
            }
        return None

    normalized: List[Tuple[Any, Any, Any]] = []
    for item in comment_rows or []:
        is_seq_or_row = isinstance(item, (tuple, list)) or (
            hasattr(item, "_fields")
            or (
                hasattr(item, "__len__")
                and hasattr(item, "__getitem__")
                and not isinstance(item, (dict, str, bytes))
            )
        )
        if is_seq_or_row:
            seq_len = len(item)
            if seq_len >= 3:
                c_obj, ca_obj, p_obj = item[0], item[1], item[2]
                if p_obj is None:
                    p_obj = _find_post_for_comment(c_obj)
                normalized.append((c_obj, ca_obj, p_obj))
            elif seq_len == 2:
                c_obj, second = item[0], item[1]
                # Disambiguate whether second element is Post or CommentAnalysis
                if second is not None and (
                    _get_field(second, "brand_name") is not None
                    or _get_field(second, "post_type") is not None
                    or _get_field(second, "likes_count") is not None
                ):
                    normalized.append((c_obj, None, second))
                else:
                    normalized.append((c_obj, second, _find_post_for_comment(c_obj)))
            elif seq_len == 1:
                c_obj = item[0]
                normalized.append((c_obj, None, _find_post_for_comment(c_obj)))
        else:
            normalized.append((item, None, _find_post_for_comment(item)))
    return normalized


def _score_follower_authenticity(
    plat_low: str,
    stream_type: str,
    acc_posts: List[Any],
    latest_snap: Optional[Any],
) -> Dict[str, Any]:
    """Computes Follower Authenticity Score (0-100) or None ('N/A') when inapplicable/missing."""
    if stream_type != "account" or plat_low in _NON_ACCOUNT_PLATFORMS:
        return {
            "score": None,
            "status": "N/A (Stream non-akun / media)",
            "followers": None,
            "following": None,
            "ff_ratio": None,
            "avg_er": None,
            "benchmark_er": None,
            "tier_label": None,
            "spike_ratio": None,
            "comment_to_like_pct": None,
            "like_inflation_flag": False,
            "flags": [],
        }

    followers = _get_field(latest_snap, "followers_count")
    following = _get_field(latest_snap, "following_count")
    try:
        followers_int = int(followers) if followers is not None else 0
    except (TypeError, ValueError):
        followers_int = 0
    try:
        following_int = int(following) if following is not None else None
    except (TypeError, ValueError):
        following_int = None

    if followers_int <= 0 or not acc_posts:
        return {
            "score": None,
            "status": "N/A (Snapshot followers belum tersedia)",
            "followers": followers_int if followers_int > 0 else None,
            "following": following_int,
            "ff_ratio": None,
            "avg_er": None,
            "benchmark_er": None,
            "tier_label": None,
            "spike_ratio": None,
            "comment_to_like_pct": None,
            "like_inflation_flag": False,
            "flags": [],
        }

    tier_info = get_follower_tier_benchmark(plat_low, followers_int)
    bench_er = float(tier_info["benchmark_er"])
    tier_label = tier_info["tier_label"]

    eng_list: List[float] = []
    er_list: List[float] = []
    total_likes = 0
    total_comments = 0
    for p in acc_posts:
        likes = int(_get_field(p, "likes_count", 0) or 0)
        comms = int(_get_field(p, "comments_count", 0) or 0)
        shares = int(_get_field(p, "shares_count", 0) or 0)
        saves = int(_get_field(p, "saves_count", 0) or 0)
        eng = likes + comms + shares + saves
        total_likes += likes
        total_comments += comms
        eng_list.append(float(eng))
        er_list.append((eng / followers_int) * 100.0)

    avg_er = round(sum(er_list) / len(er_list), 2)
    ff_ratio = round(followers_int / following_int, 2) if (following_int is not None and following_int > 0) else None
    c2l_pct = round((total_comments / total_likes) * 100.0, 2) if total_likes > 0 else None
    med_eng = _safe_median(eng_list)
    max_eng = max(eng_list) if eng_list else 0.0
    spike_ratio = round(max_eng / max(med_eng, 1.0), 2) if len(eng_list) >= 3 else None

    score = 100.0
    flags: List[str] = []

    # 1. ER vs Tier Benchmark
    if followers_int >= 5000:
        if avg_er < 0.10 * bench_er:
            score -= 55.0
            flags.append(f"ER sangat rendah ({avg_er}% vs benchmark tier {bench_er}% — indikasi ghost/bot followers)")
        elif avg_er < 0.25 * bench_er:
            score -= 38.0
            flags.append(f"ER jauh di bawah benchmark tier ({avg_er}% vs {bench_er}%)")
        elif avg_er < 0.50 * bench_er:
            score -= 18.0
            flags.append(f"ER di bawah rata-rata tier ({avg_er}% vs {bench_er}%)")
    elif followers_int >= 1000 and avg_er < 0.20 * bench_er:
        score -= 18.0
        flags.append(f"ER rendah untuk tier {tier_label} ({avg_er}% vs {bench_er}%)")

    if avg_er > 6.0 * bench_er:
        if c2l_pct is not None and c2l_pct < 0.5:
            score -= 35.0
            flags.append(f"Lonjakan ER ekstrem ({avg_er}%) tanpa dukungan diskusi komentar ({c2l_pct}%)")
        else:
            score -= 10.0
            flags.append(f"Lonjakan ER sangat tinggi ({avg_er}% vs {bench_er}% — cek potensi konten viral/iklan)")

    # 2. Follower / Following ratio (mass-follow / follow-back farming)
    follow_penalty = 0.0
    if following_int is not None:
        if following_int > 3500:
            follow_penalty = max(follow_penalty, 22.0)
            flags.append(f"Following sangat tinggi ({following_int:,} — indikasi mass-follow)")
        if followers_int > 500 and following_int > followers_int * 1.8:
            follow_penalty = max(follow_penalty, 28.0)
            flags.append(f"Following melebihi 1.8x followers ({following_int:,} vs {followers_int:,} — pola follow-back)")
        elif followers_int >= 10000 and following_int > followers_int * 0.9:
            follow_penalty = max(follow_penalty, 12.0)
            flags.append(f"Rasio F/F mendekati 1:1 pada skala {followers_int:,} followers")
    score -= follow_penalty

    # 3. Engagement spike concentration
    if spike_ratio is not None and spike_ratio >= 6.0 and max_eng >= 200:
        score -= 18.0
        flags.append(f"Konsentrasi lonjakan engagement ekstrem ({spike_ratio}x median)")
    elif spike_ratio is not None and spike_ratio >= 4.0 and max_eng >= 200:
        score -= 8.0

    # 4. Likes-to-Comment inflation (bought likes signal)
    like_inflation_flag = False
    if total_likes >= 200 and c2l_pct is not None and c2l_pct < 0.3:
        like_inflation_flag = True
        if total_likes >= 500 and c2l_pct < 0.15:
            score -= 55.0
            flags.append(f"Indikasi kuat likes tidak organik ({total_likes:,} likes vs {total_comments:,} komentar / {c2l_pct}%)")
        else:
            score -= 38.0
            flags.append(f"Rasio komentar-ke-likes sangat timpang ({c2l_pct}% dari {total_likes:,} likes)")

    final_score = int(max(0, min(100, round(score))))
    if final_score >= 70:
        status = "Sehat / Organik"
    elif final_score >= 50:
        status = "Perlu Verifikasi"
    else:
        status = "Risiko Tinggi (Indikasi Fake Followers / Likes)"

    return {
        "score": final_score,
        "status": status,
        "followers": followers_int,
        "following": following_int,
        "ff_ratio": ff_ratio,
        "avg_er": avg_er,
        "benchmark_er": bench_er,
        "tier_label": tier_label,
        "spike_ratio": spike_ratio,
        "comment_to_like_pct": c2l_pct,
        "like_inflation_flag": like_inflation_flag,
        "flags": flags,
    }


def _score_comment_authenticity(
    acc_display: str,
    plat_low: str,
    acc_posts: List[Any],
    acc_comments: List[Tuple[Any, Any, Any]],
) -> Dict[str, Any]:
    """
    Computes Comment Authenticity / Engagement Pod Score (0-100) or None ('N/A')
    when audience comments < 5.
    Applies strict timestamp guard so scrape-time uniform timestamps never trigger false bursts.
    """
    audience_items = [
        (c_obj, ca_obj, p_obj)
        for (c_obj, ca_obj, p_obj) in acc_comments
        if not bool(_get_field(c_obj, "is_brand_reply", False))
    ]
    aud_count = len(audience_items)

    if aud_count < 5:
        return {
            "score": None,
            "pod_risk_label": "N/A (Data komentar < 5)",
            "audience_comment_count": aud_count,
            "unique_commenters": len({
                str(_get_field(c_obj, "author", "") or "").strip().lstrip("@").lower()
                for c_obj, _, _ in audience_items
                if str(_get_field(c_obj, "author", "") or "").strip()
            }),
            "repeat_ring_ratio": None,
            "generic_comment_ratio": None,
            "duplicate_comment_ratio": None,
            "synchronized_burst_ratio": None,
            "burst_timing": "N/A",
            "burst_valid_posts": 0,
            "burst_excluded_posts": 0,
            "flags": [],
            "suspects": [],
        }

    # Build per-post groupings and normalized comment records
    records: List[Dict[str, Any]] = []
    posts_seen_by_author: Dict[str, Set[Any]] = {}
    comments_by_author: Dict[str, List[Dict[str, Any]]] = {}
    norm_text_counter: Counter = Counter()
    post_comment_map: Dict[Any, List[Dict[str, Any]]] = {}
    post_obj_map: Dict[Any, Any] = {}

    for idx, (c_obj, _ca_obj, p_obj) in enumerate(audience_items):
        author_raw = str(_get_field(c_obj, "author", "anonymous") or "anonymous").strip()
        author_key = author_raw.lstrip("@").lower() or f"anon_{idx}"
        text_raw = str(_get_field(c_obj, "text_raw", "") or "")
        norm_text = _normalize_comment_text(text_raw)
        is_generic = _is_generic_pod_comment(text_raw)
        c_dt = _to_utc_naive(_get_field(c_obj, "commented_at"))

        if p_obj is not None:
            p_key = _get_field(p_obj, "id") or _get_field(p_obj, "post_id") or id(p_obj)
            post_obj_map[p_key] = p_obj
        else:
            p_key = _get_field(c_obj, "post_id") or f"unknown_post_{idx}"

        rec = {
            "idx": idx,
            "author_raw": author_raw,
            "author_key": author_key,
            "text_raw": text_raw,
            "norm_text": norm_text,
            "is_generic": is_generic,
            "commented_at": c_dt,
            "post_key": p_key,
            "is_burst": False,
        }
        records.append(rec)
        posts_seen_by_author.setdefault(author_key, set()).add(p_key)
        comments_by_author.setdefault(author_key, []).append(rec)
        post_comment_map.setdefault(p_key, []).append(rec)
        if norm_text:
            norm_text_counter[norm_text] += 1

    total_acc_posts = max(len(acc_posts), len(post_comment_map))

    # 1. Repeat ring ratio: commenters appearing across >= 3 distinct posts
    #    (or >= 50% of posts when posts >= 3) with low-substance/generic praise
    repeat_ring_authors: Set[str] = set()
    repeat_commenters: Set[str] = set()
    min_posts_for_ring = 3
    if total_acc_posts >= 3:
        min_posts_for_ring = min(3, max(2, math.ceil(total_acc_posts * 0.5)))

    for author_key, p_set in posts_seen_by_author.items():
        if len(p_set) >= 2:
            repeat_commenters.add(author_key)
        if len(p_set) >= min_posts_for_ring:
            a_recs = comments_by_author[author_key]
            a_gen_ratio = sum(1 for r in a_recs if r["is_generic"]) / max(len(a_recs), 1)
            if a_gen_ratio >= 0.5:
                repeat_ring_authors.add(author_key)

    repeat_ring_hits = sum(1 for r in records if r["author_key"] in repeat_ring_authors)
    repeat_ring_ratio = round(repeat_ring_hits / aud_count, 3)

    # 2. Generic comment ratio
    generic_hits = sum(1 for r in records if r["is_generic"])
    generic_comment_ratio = round(generic_hits / aud_count, 3)

    # 3. Duplicate comment ratio (identical normalized text repeated across >= 2 comments)
    duplicate_hits = sum(1 for r in records if r["norm_text"] and norm_text_counter[r["norm_text"]] >= 2)
    duplicate_comment_ratio = round(duplicate_hits / aud_count, 3)

    # 4. Synchronized burst ratio WITH critical timestamp guard
    valid_burst_posts = 0
    excluded_burst_posts = 0
    valid_burst_total_comments = 0
    valid_burst_hits = 0

    for p_key, p_recs in post_comment_map.items():
        dts = [r["commented_at"] for r in p_recs if r["commented_at"] is not None]
        if len(dts) < 2:
            excluded_burst_posts += 1
            continue

        unique_ts = len(set(dts))
        span_sec = (max(dts) - min(dts)).total_seconds()
        p_obj = post_obj_map.get(p_key)
        posted_dt = _to_utc_naive(_get_field(p_obj, "posted_at")) if p_obj is not None else None
        last_scraped_dt = _to_utc_naive(_get_field(p_obj, "last_scraped_at")) if p_obj is not None else None
        all_match_posted_at = (
            posted_dt is not None
            and all(abs((dt - posted_dt).total_seconds()) < 2.0 for dt in dts)
        )
        is_scrape_time_artifact = (
            last_scraped_dt is not None
            and posted_dt is not None
            and abs((last_scraped_dt - posted_dt).total_seconds()) > 300.0
            and span_sec <= 180.0
            and all(-60.0 <= (dt - last_scraped_dt).total_seconds() <= 300.0 for dt in dts)
        )

        # Critical timestamp guard: exclude posts lacking per-comment resolution or scrape-time artifacts
        if unique_ts <= 1 or span_sec < 2.0 or all_match_posted_at or is_scrape_time_artifact:
            excluded_burst_posts += 1
            continue

        valid_burst_posts += 1
        ts_recs = sorted([r for r in p_recs if r["commented_at"] is not None], key=lambda x: x["commented_at"])
        valid_burst_total_comments += len(ts_recs)

        for i, rec in enumerate(ts_recs):
            t_i = rec["commented_at"]
            window_authors: Set[str] = set()
            for other in ts_recs:
                if abs((other["commented_at"] - t_i).total_seconds()) <= 120.0:
                    window_authors.add(other["author_key"])

            cond_cluster = len(window_authors) >= 3 or (
                len(window_authors) >= 2 and any(a in repeat_commenters for a in window_authors)
            )
            cond_early_repeat = (
                posted_dt is not None
                and rec["author_key"] in repeat_commenters
                and 0.0 <= (t_i - posted_dt).total_seconds() <= 300.0
            )
            if cond_cluster or cond_early_repeat:
                rec["is_burst"] = True
                valid_burst_hits += 1

    if valid_burst_posts > 0 and valid_burst_total_comments > 0:
        synchronized_burst_ratio: Optional[float] = round(valid_burst_hits / valid_burst_total_comments, 3)
        burst_timing = "Tersedia"
    else:
        synchronized_burst_ratio = None
        burst_timing = "N/A"

    # Combine penalties cleanly
    penalty = 0.0
    flags: List[str] = []

    penalty += repeat_ring_ratio * 38.0
    if repeat_ring_ratio >= 0.25:
        flags.append(f"Lingkaran komentator berulang terdeteksi ({int(round(repeat_ring_ratio * 100))}% komentar dari akun yang sama)")

    # Allow up to 15% natural short comments without penalizing organic creators
    penalty += max(0.0, generic_comment_ratio - 0.15) * 35.0
    if generic_comment_ratio >= 0.55:
        flags.append(f"Dominasi komentar generik/emoji ({int(round(generic_comment_ratio * 100))}%)")

    penalty += duplicate_comment_ratio * 24.0
    if duplicate_comment_ratio >= 0.25:
        flags.append(f"Komentar duplikat/copy-paste tinggi ({int(round(duplicate_comment_ratio * 100))}%)")

    if synchronized_burst_ratio is not None:
        penalty += synchronized_burst_ratio * 28.0
        if synchronized_burst_ratio >= 0.35:
            flags.append(f"Burst komentar serentak <=120 dtk ({int(round(synchronized_burst_ratio * 100))}% pada post bertimestamp valid)")

    final_score = int(max(0, min(100, round(100.0 - penalty))))
    if final_score >= 70:
        pod_risk_label = "Rendah (Dominan Organik)"
    elif final_score >= 45:
        pod_risk_label = "Sedang (Perlu Verifikasi)"
    else:
        pod_risk_label = "Tinggi (Indikasi Engagement Pod / Arisan)"

    # Identify top suspected pod/arisan commenter handles
    suspects: List[Dict[str, Any]] = []
    for author_key, a_recs in comments_by_author.items():
        distinct_posts = len(posts_seen_by_author[author_key])
        tot_c = len(a_recs)
        gen_c = sum(1 for r in a_recs if r["is_generic"])
        gen_pct = round((gen_c / tot_c) * 100.0, 1)
        dup_c = sum(1 for r in a_recs if r["norm_text"] and norm_text_counter[r["norm_text"]] >= 2)
        burst_c = sum(1 for r in a_recs if r["is_burst"])

        is_suspect = (
            author_key in repeat_ring_authors
            or (distinct_posts >= 2 and (gen_pct >= 50.0 or dup_c >= 2 or burst_c >= 2))
            or (tot_c >= 3 and gen_pct >= 80.0 and burst_c >= 2)
        )
        if is_suspect:
            risk_pts = min(
                100,
                int(round(
                    min(40, distinct_posts * 12)
                    + (gen_pct * 0.30)
                    + min(20, burst_c * 7)
                    + min(15, dup_c * 6)
                ))
            )
            sample_handle = a_recs[0]["author_raw"]
            disp_handle = f"@{sample_handle.lstrip('@')}"
            suspects.append({
                "Akun Komentator": disp_handle,
                "Target Akun": acc_display,
                "Platform": _format_platform_label(plat_low),
                "Jumlah Post Dikomentari": distinct_posts,
                "Total Komentar": tot_c,
                "Rasio Generik (%)": gen_pct,
                "Burst Hits": burst_c,
                "Skor Risiko Pod": risk_pts,
            })

    return {
        "score": final_score,
        "pod_risk_label": pod_risk_label,
        "audience_comment_count": aud_count,
        "unique_commenters": len(comments_by_author),
        "repeat_ring_ratio": repeat_ring_ratio,
        "generic_comment_ratio": generic_comment_ratio,
        "duplicate_comment_ratio": duplicate_comment_ratio,
        "synchronized_burst_ratio": synchronized_burst_ratio,
        "burst_timing": burst_timing,
        "burst_valid_posts": valid_burst_posts,
        "burst_excluded_posts": excluded_burst_posts,
        "flags": flags,
        "suspects": suspects,
    }


def _combine_audience_quality(
    f_score: Optional[int],
    c_score: Optional[int],
) -> Tuple[Optional[int], str]:
    """Combines available follower & comment scores into overall label (or 'N/A' when both missing)."""
    if f_score is None and c_score is None:
        return None, "N/A"
    if f_score is not None and c_score is not None:
        combined = int(round(0.5 * f_score + 0.5 * c_score))
        min_comp = min(f_score, c_score)
    else:
        combined = int(f_score if f_score is not None else c_score)
        min_comp = combined

    if combined >= 75 and min_comp >= 45:
        label = "Baik (Audiens Sehat)"
    elif combined >= 50 and min_comp >= 35:
        label = "Sedang (Perlu Audit)"
    else:
        label = "Risiko Tinggi (Indikasi Fake / Pod)"
    return combined, label


def compute_kol_audience_quality(
    posts: List[Any],
    comment_rows: List[Any],
    snaps: List[Any],
) -> Dict[str, Any]:
    """
    Computes KOL Fake Engagement & Audience Quality audit purely from real DB/input data.

    Returns:
        {
            "has_data": bool,
            "summary_status": "OK" | "PARTIAL" | "INSUFFICIENT_DATA",
            "accounts_df": pd.DataFrame,
            "account_details": List[Dict[str, Any]],
            "pod_suspects_df": pd.DataFrame,
            "notes": List[str],
        }
    """
    if not posts:
        return {
            "has_data": False,
            "summary_status": "INSUFFICIENT_DATA",
            "accounts_df": pd.DataFrame(columns=ACCOUNTS_DF_COLUMNS),
            "account_details": [],
            "pod_suspects_df": pd.DataFrame(columns=POD_SUSPECTS_DF_COLUMNS),
            "notes": ["Belum ada data postingan untuk audit kualitas audiens KOL."],
        }

    # Index latest valid snapshot per (platform, username)
    snaps_sorted = sorted(
        list(snaps or []),
        key=lambda s: _to_utc_naive(_get_field(s, "captured_at")) or datetime.datetime.min,
    )
    latest_snap_map: Dict[Tuple[str, str], Any] = {}
    for s in snaps_sorted:
        s_plat = str(_get_field(s, "platform", "instagram") or "instagram").strip().lower()
        s_user = str(_get_field(s, "username", "") or "").strip().lstrip("@").lower()
        if not s_user:
            continue
        f_cnt = _get_field(s, "followers_count")
        if f_cnt is not None or (s_plat, s_user) not in latest_snap_map:
            latest_snap_map[(s_plat, s_user)] = s

    # Group posts by (platform, normalized_handle, stream_type)
    posts_by_acc: Dict[Tuple[str, str, str], List[Any]] = {}
    display_name_map: Dict[Tuple[str, str, str], str] = {}
    post_to_acc_key: Dict[Any, Tuple[str, str, str]] = {}

    for idx, p in enumerate(posts):
        plat_low = str(_get_field(p, "platform", "instagram") or "instagram").strip().lower()
        bname = str(_get_field(p, "brand_name") or _get_field(p, "username") or "").strip()
        if not bname:
            continue
        stream_type = _infer_stream_type(bname, _get_field(p, "source_stream_type"))
        clean_handle = _normalize_handle(bname, stream_type)
        acc_key = (plat_low, clean_handle, stream_type)
        posts_by_acc.setdefault(acc_key, []).append(p)
        if acc_key not in display_name_map:
            display_name_map[acc_key] = format_object_label(bname, stream_type)

        p_pk = _get_field(p, "id")
        p_ext = _get_field(p, "post_id")
        if p_pk is not None:
            post_to_acc_key[("pk", p_pk)] = acc_key
        if p_ext is not None:
            post_to_acc_key[("ext", str(p_ext))] = acc_key
        post_to_acc_key[("obj", id(p))] = acc_key

    if not posts_by_acc:
        return {
            "has_data": False,
            "summary_status": "INSUFFICIENT_DATA",
            "accounts_df": pd.DataFrame(columns=ACCOUNTS_DF_COLUMNS),
            "account_details": [],
            "pod_suspects_df": pd.DataFrame(columns=POD_SUSPECTS_DF_COLUMNS),
            "notes": ["Data postingan tidak memiliki identitas akun/objek yang valid."],
        }

    # Group normalized comments by account key
    normalized_comments = _normalize_comment_rows(comment_rows, posts)
    comments_by_acc: Dict[Tuple[str, str, str], List[Tuple[Any, Any, Any]]] = {}
    for c_obj, ca_obj, p_obj in normalized_comments:
        acc_key = None
        if p_obj is not None:
            acc_key = post_to_acc_key.get(("obj", id(p_obj)))
            if acc_key is None and _get_field(p_obj, "id") is not None:
                acc_key = post_to_acc_key.get(("pk", _get_field(p_obj, "id")))
            if acc_key is None and _get_field(p_obj, "post_id") is not None:
                acc_key = post_to_acc_key.get(("ext", str(_get_field(p_obj, "post_id"))))
            if acc_key is None:
                p_plat = str(_get_field(p_obj, "platform", "instagram") or "instagram").strip().lower()
                p_bname = str(_get_field(p_obj, "brand_name") or _get_field(p_obj, "username") or "").strip()
                if p_bname:
                    p_st = _infer_stream_type(p_bname, _get_field(p_obj, "source_stream_type"))
                    cand = (p_plat, _normalize_handle(p_bname, p_st), p_st)
                    if cand in posts_by_acc:
                        acc_key = cand
        if acc_key is not None:
            comments_by_acc.setdefault(acc_key, []).append((c_obj, ca_obj, p_obj))

    account_rows_df: List[Dict[str, Any]] = []
    account_details: List[Dict[str, Any]] = []
    all_suspects: List[Dict[str, Any]] = []
    notes: List[str] = []

    any_score_available = False
    all_applicable_complete = True
    burst_na_accounts: List[str] = []

    for acc_key, acc_posts in posts_by_acc.items():
        plat_low, clean_handle, stream_type = acc_key
        acc_display = display_name_map[acc_key]
        plat_disp = _format_platform_label(plat_low)

        latest_snap = latest_snap_map.get((plat_low, clean_handle)) if stream_type == "account" else None
        f_res = _score_follower_authenticity(plat_low, stream_type, acc_posts, latest_snap)
        c_res = _score_comment_authenticity(acc_display, plat_low, acc_posts, comments_by_acc.get(acc_key, []))

        f_score = f_res["score"]
        c_score = c_res["score"]
        combined_score, quality_label = _combine_audience_quality(f_score, c_score)

        if f_score is not None or c_score is not None:
            any_score_available = True

        expects_follower_score = stream_type == "account" and plat_low not in _NON_ACCOUNT_PLATFORMS
        if expects_follower_score and f_score is None:
            all_applicable_complete = False
        if c_score is None:
            all_applicable_complete = False

        if c_score is not None and c_res["burst_timing"] == "N/A":
            burst_na_accounts.append(acc_display)

        all_suspects.extend(c_res["suspects"])

        account_rows_df.append({
            "Akun": acc_display,
            "Platform": plat_disp,
            "Followers": f_res["followers"],
            "Following": f_res["following"],
            "Rasio F/F": f_res["ff_ratio"],
            "Avg ER (%)": f_res["avg_er"],
            "Benchmark ER (%)": f_res["benchmark_er"],
            "Skor Keaslian Followers": f_score,
            "Skor Komentar Organik": c_score,
            "Indikasi Pod": c_res["pod_risk_label"],
            "Status Kualitas": quality_label,
        })

        account_details.append({
            "account": acc_display,
            "username": clean_handle,
            "platform": plat_low,
            "stream_type": stream_type,
            "posts_count": len(acc_posts),
            "followers": f_res["followers"],
            "following": f_res["following"],
            "ff_ratio": f_res["ff_ratio"],
            "avg_er": f_res["avg_er"],
            "benchmark_er": f_res["benchmark_er"],
            "tier_label": f_res["tier_label"],
            "spike_ratio": f_res["spike_ratio"],
            "comment_to_like_pct": f_res["comment_to_like_pct"],
            "like_inflation_flag": f_res["like_inflation_flag"],
            "follower_authenticity_score": f_score,
            "follower_authenticity_display": str(f_score) if f_score is not None else "N/A",
            "follower_status": f_res["status"],
            "follower_flags": f_res["flags"],
            "audience_comment_count": c_res["audience_comment_count"],
            "unique_commenters": c_res["unique_commenters"],
            "comment_authenticity_score": c_score,
            "comment_authenticity_display": str(c_score) if c_score is not None else "N/A",
            "pod_risk_label": c_res["pod_risk_label"],
            "repeat_ring_ratio": c_res["repeat_ring_ratio"],
            "generic_comment_ratio": c_res["generic_comment_ratio"],
            "duplicate_comment_ratio": c_res["duplicate_comment_ratio"],
            "synchronized_burst_ratio": c_res["synchronized_burst_ratio"],
            "burst_timing": c_res["burst_timing"],
            "burst_valid_posts": c_res["burst_valid_posts"],
            "burst_excluded_posts": c_res["burst_excluded_posts"],
            "comment_flags": c_res["flags"],
            "audience_quality_score": combined_score,
            "audience_quality_label": quality_label,
        })

    if not any_score_available:
        summary_status = "INSUFFICIENT_DATA"
        notes.append(
            "Data tidak mencukupi untuk menghitung skor keaslian followers maupun komentar organik "
            "(butuh snapshot followers > 0 untuk akun dan minimal 5 komentar audiens)."
        )
    elif all_applicable_complete:
        summary_status = "OK"
    else:
        summary_status = "PARTIAL"
        notes.append(
            "Sebagian metrik KOL ditandai N/A karena snapshot followers belum tersedia atau komentar audiens < 5."
        )

    if burst_na_accounts:
        notes.append(
            f"Burst timing ditandai N/A untuk {', '.join(burst_na_accounts)} karena timestamp komentar seragam / tidak memiliki resolusi per-komentar."
        )

    accounts_df = pd.DataFrame(account_rows_df, columns=ACCOUNTS_DF_COLUMNS)
    if all_suspects:
        pod_suspects_df = (
            pd.DataFrame(all_suspects, columns=POD_SUSPECTS_DF_COLUMNS)
            .sort_values(
                by=["Skor Risiko Pod", "Jumlah Post Dikomentari", "Burst Hits"],
                ascending=[False, False, False],
            )
            .reset_index(drop=True)
        )
    else:
        pod_suspects_df = pd.DataFrame(columns=POD_SUSPECTS_DF_COLUMNS)

    return {
        "has_data": True,
        "summary_status": summary_status,
        "accounts_df": accounts_df,
        "account_details": account_details,
        "pod_suspects_df": pod_suspects_df,
        "notes": notes,
    }
