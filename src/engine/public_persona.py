"""
Public Viral Campaign Engine ("Social MBTI DNA & Mini-Dashboard Audit").
Combines Hybrid Fast Light-Scan (public IG/TikTok profile + 6-9 recent posts without deep
comment crawling, cached 24h) with data-grounded analytics, 16-type Social MBTI Archetypes,
tier ER benchmarks, best posting hours/days (WIB), content pillars, audience response profile,
bio scorecard, optional Gemini narrative synthesis, and Pro teaser unlocks.
Strict Zero-Dummy Policy: zero fabricated numbers or accounts.
"""

import os
import re
import json
import statistics
import datetime
from collections import Counter
from typing import Any, Dict, List, Optional
import pandas as pd
from sqlalchemy import func
from sqlalchemy.orm import Session

from src.config import PUBLIC_CACHE_TTL_HOURS
from src.database.models import PublicAuditCache
from src.engine.brand_intelligence import (
    classify_content_pillar,
    _audit_single_profile_bio,
    _CTA_ACTION_RE,
    _CTA_ENGAGE_RE,
    _EMOJI_RE,
    _FORMAL_MARKERS_RE,
    _CASUAL_MARKERS_RE,
)
from src.ingestion.oa_manager import normalize_oa_content
from src.ingestion.agents.ig_agent import InstagramIngestionAgent
from src.ingestion.agents.tiktok_agent import TikTokIngestionAgent


_DAY_NAMES_ID = {
    0: "Senin",
    1: "Selasa",
    2: "Rabu",
    3: "Kamis",
    4: "Jumat",
    5: "Sabtu",
    6: "Minggu",
}
_DAY_ORDER_ID = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]

_ALL_PILLARS = [
    "Promo & Penawaran",
    "Event, Aktivasi & Komunitas",
    "Edukasi, Tips & Informasi",
    "Testimoni, Bukti Sosial & Kolaborasi",
    "Produk, Menu & Showcase",
    "Lifestyle, Vibes & Umum",
]

# Complete 16-Archetype Social MBTI Catalog: (V/C) x (E/I) x (P/S) x (R/X)
SOCIAL_MBTI_CATALOG: Dict[str, Dict[str, str]] = {
    "VEPR": {
        "title": "The Video Merchandiser",
        "tagline": "Agresif jualan lewat video/Reels terjadwal sambil aktif membalas audiens.",
        "gradient": "linear-gradient(135deg, #0B2230 0%, #0E7490 100%)",
    },
    "VEPX": {
        "title": "The Viral Closer",
        "tagline": "Mengandalkan momentum video viral untuk mendorong promo & konversi cepat.",
        "gradient": "linear-gradient(135deg, #0F172A 0%, #0284C7 100%)",
    },
    "VESR": {
        "title": "The Community Storyteller",
        "tagline": "Konsisten merawat kedekatan audiens lewat cerita video & obrolan dua arah.",
        "gradient": "linear-gradient(135deg, #0B2230 0%, #0D9488 100%)",
    },
    "VESX": {
        "title": "The Trend Animator",
        "tagline": "Lincah menangkap tren video segar lalu mengubahnya jadi percakapan ramai.",
        "gradient": "linear-gradient(135deg, #1E293B 0%, #0EA5E9 100%)",
    },
    "VIPR": {
        "title": "The Reels Showrunner",
        "tagline": "Rajin memamerkan katalog produk lewat video pendek rapi bergaya showcase.",
        "gradient": "linear-gradient(135deg, #0B2230 0%, #1D4ED8 100%)",
    },
    "VIPX": {
        "title": "The Flash Creator",
        "tagline": "Fokus memicu lonjakan views & jangkauan cepat saat mendorong penawaran.",
        "gradient": "linear-gradient(135deg, #0F172A 0%, #4338CA 100%)",
    },
    "VISR": {
        "title": "The Visual Director",
        "tagline": "Rutin membangun citra visual & cerita brand lewat video yang terkonsep.",
        "gradient": "linear-gradient(135deg, #0B2230 0%, #0369A1 100%)",
    },
    "VISX": {
        "title": "The Momentum Cinematographer",
        "tagline": "Mengandalkan ledakan kreativitas video di momen-momen kunci untuk mencuri perhatian.",
        "gradient": "linear-gradient(135deg, #1E1B4B 0%, #0E7490 100%)",
    },
    "CEPR": {
        "title": "The Catalog Host",
        "tagline": "Memadukan feed/carousel produk yang rutin dengan ajakan diskusi di komentar.",
        "gradient": "linear-gradient(135deg, #0B2230 0%, #059669 100%)",
    },
    "CEPX": {
        "title": "The Drop Strategist",
        "tagline": "Cepat memicu antusiasme & interaksi tinggi setiap kali merilis promo atau koleksi baru.",
        "gradient": "linear-gradient(135deg, #1E293B 0%, #D97706 100%)",
    },
    "CESR": {
        "title": "The Community Barista",
        "tagline": "Hangat, konsisten di feed/carousel, dan kuat menjaga obrolan komunitas.",
        "gradient": "linear-gradient(135deg, #0B2230 0%, #0F766E 100%)",
    },
    "CESX": {
        "title": "The Social Catalyst",
        "tagline": "Memicu obrolan hangat & partisipasi audiens lewat momen aktivasi atau cerita spontan.",
        "gradient": "linear-gradient(135deg, #0F172A 0%, #EA580C 100%)",
    },
    "CIPR": {
        "title": "The Boutique Curator",
        "tagline": "Rapi menampilkan menu/produk secara terjadwal seperti etalase digital premium.",
        "gradient": "linear-gradient(135deg, #0B2230 0%, #334155 100%)",
    },
    "CIPX": {
        "title": "The Campaign Broadcaster",
        "tagline": "Menggunakan feed terkurasi untuk mengumumkan kampanye atau penawaran besar berkala.",
        "gradient": "linear-gradient(135deg, #1E293B 0%, #B45309 100%)",
    },
    "CISR": {
        "title": "The Brand Archivist",
        "tagline": "Konsisten menjaga identitas & dokumentasi cerita brand secara terstruktur dan elegan.",
        "gradient": "linear-gradient(135deg, #0B2230 0%, #475569 100%)",
    },
    "CISX": {
        "title": "The Event Amplifier",
        "tagline": "Fokus mendokumentasikan momen besar & vibes brand dengan lonjakan engagement saat event.",
        "gradient": "linear-gradient(135deg, #2B3642 0%, #4A7D80 100%)",
    },
}

# 4 Signature Nalarys Mood Themes keyed by Social MBTI Behavioral Quadrant (Ax2 + Ax3)
SOCIAL_MBTI_THEMES: Dict[str, Dict[str, str]] = {
    "ES": {
        "family": "ES",
        "family_label": "Keluarga Komunitas & Interaksi",
        "band_bg": "radial-gradient(640px 420px at 82% 20%, rgba(118, 171, 174, 0.28), transparent 68%), radial-gradient(480px 320px at 12% 85%, rgba(239, 232, 221, 0.14), transparent 70%), #1D4446",
        "card_grad_start": "#183B3D",
        "card_grad_mid": "#3C7A7B",
        "card_grad_end": "#222D32",
        "accent": "#FF6D3F",
        "code_color": "#EFE8DD",
    },
    "EP": {
        "family": "EP",
        "family_label": "Keluarga Konversi & Promo",
        "band_bg": "radial-gradient(640px 420px at 82% 20%, rgba(255, 87, 34, 0.24), transparent 68%), radial-gradient(480px 320px at 12% 85%, rgba(239, 232, 221, 0.14), transparent 70%), #3B262B",
        "card_grad_start": "#3B262B",
        "card_grad_mid": "#7A3E36",
        "card_grad_end": "#24171A",
        "accent": "#FF5722",
        "code_color": "#F5E6D3",
    },
    "IS": {
        "family": "IS",
        "family_label": "Keluarga Kurator Visual",
        "band_bg": "radial-gradient(640px 420px at 82% 20%, rgba(118, 171, 174, 0.24), transparent 68%), radial-gradient(480px 320px at 12% 85%, rgba(255, 87, 34, 0.14), transparent 70%), #2B3642",
        "card_grad_start": "#2B3642",
        "card_grad_mid": "#4A7D80",
        "card_grad_end": "#1E252D",
        "accent": "#76ABAE",
        "code_color": "#EFE8DD",
    },
    "IP": {
        "family": "IP",
        "family_label": "Keluarga Etalase & Kampanye",
        "band_bg": "radial-gradient(640px 420px at 82% 20%, rgba(217, 119, 6, 0.20), transparent 68%), radial-gradient(480px 320px at 12% 85%, rgba(118, 171, 174, 0.16), transparent 70%), #332B26",
        "card_grad_start": "#332B26",
        "card_grad_mid": "#5D4B3E",
        "card_grad_end": "#211C19",
        "accent": "#E06D3B",
        "code_color": "#EFE8DD",
    },
}


def get_mbti_theme(code: str) -> Dict[str, str]:
    quad = (code or "CISR")[1:3].upper()
    return dict(SOCIAL_MBTI_THEMES.get(quad, SOCIAL_MBTI_THEMES["IS"]))


def get_follower_tier_benchmark(platform: str, followers: Optional[int]) -> Dict[str, Any]:
    """Returns industry-standard Engagement Rate (%) benchmark by follower tier and platform."""
    plat = (platform or "instagram").lower()
    if followers is None or followers <= 0:
        return {
            "tier_label": "Followers Belum Terekam",
            "benchmark_er": 2.5 if plat == "instagram" else 4.5,
        }
    if followers < 10_000:
        return {"tier_label": "Nano (<10K)", "benchmark_er": 3.5 if plat == "instagram" else 6.0}
    if followers < 100_000:
        return {"tier_label": "Micro (10K–100K)", "benchmark_er": 2.0 if plat == "instagram" else 4.5}
    if followers < 500_000:
        return {"tier_label": "Mid-Tier (100K–500K)", "benchmark_er": 1.3 if plat == "instagram" else 3.5}
    return {"tier_label": "Macro (500K+)", "benchmark_er": 0.9 if plat == "instagram" else 2.5}


def compute_social_mbti(stats: Dict[str, Any]) -> Dict[str, Any]:
    """
    Computes a 4-letter Social MBTI DNA profile strictly from real numerical signals:
    - Axis 1 (V/C): Video/Reels share vs Curated Feed/Carousel share
    - Axis 2 (E/I): Engaging Two-Way (comment-to-like + question CTA) vs Broadcast
    - Axis 3 (P/S): Promotional/Commercial (promo/product pillars + action CTA) vs Storytelling/Community
    - Axis 4 (R/X): Consistent Routine (upload cadence & low variance) vs Trend/Breakout Spike
    """
    video_pct = int(round(max(0.0, min(100.0, float(stats.get("video_pct", 0.0))))))
    if video_pct == 50:
        video_pct = 51 if stats.get("platform") == "tiktok" else 49
    ax1_code = "V" if video_pct >= 50 else "C"

    c2l_pct = float(stats.get("comment_to_like_pct", 0.0))
    eng_cta_pct = float(stats.get("engage_cta_pct", 0.0))
    engage_score = int(round(max(8.0, min(96.0, c2l_pct * 9.5 + eng_cta_pct * 0.45 + 12.0))))
    ax2_code = "E" if engage_score >= 48 else "I"

    commercial_share = float(stats.get("commercial_pillar_pct", 0.0))
    act_cta_pct = float(stats.get("action_cta_pct", 0.0))
    promo_score = int(round(max(8.0, min(95.0, commercial_share * 0.72 + act_cta_pct * 0.35 + 8.0))))
    ax3_code = "P" if promo_score >= 48 else "S"

    ppw = float(stats.get("posts_per_week", 1.0))
    spike_ratio = float(stats.get("spike_ratio", 1.5))
    # Regular cadence pushes R up; big breakout spikes (>2.2x median) push toward X
    raw_routine = 52.0 + min(30.0, ppw * 6.5) - max(0.0, (spike_ratio - 1.5) * 18.0)
    routine_score = int(round(max(12.0, min(92.0, raw_routine))))
    ax4_code = "R" if routine_score >= 52 else "X"

    code = f"{ax1_code}{ax2_code}{ax3_code}{ax4_code}"
    meta = SOCIAL_MBTI_CATALOG.get(code, SOCIAL_MBTI_CATALOG["CISR"])
    theme = get_mbti_theme(code)

    axes = [
        {
            "key": "format",
            "title": "Gaya Visual & Format",
            "code_left": "V",
            "code_right": "C",
            "label_left": "Video / Reels",
            "label_right": "Curated Feed",
            "pct_left": video_pct,
            "pct_right": 100 - video_pct,
            "winner": ax1_code,
        },
        {
            "key": "interaction",
            "title": "Pola Interaksi Audiens",
            "code_left": "E",
            "code_right": "I",
            "label_left": "Engaging Two-Way",
            "label_right": "Broadcast / Visual",
            "pct_left": engage_score,
            "pct_right": 100 - engage_score,
            "winner": ax2_code,
        },
        {
            "key": "intent",
            "title": "Fokus Pesan Konten",
            "code_left": "P",
            "code_right": "S",
            "label_left": "Promo & Produk",
            "label_right": "Story & Komunitas",
            "pct_left": promo_score,
            "pct_right": 100 - promo_score,
            "winner": ax3_code,
        },
        {
            "key": "rhythm",
            "title": "Ritme Publikasi",
            "code_left": "R",
            "code_right": "X",
            "label_left": "Rutin Terjadwal",
            "label_right": "Momentum / Spike",
            "pct_left": routine_score,
            "pct_right": 100 - routine_score,
            "winner": ax4_code,
        },
    ]

    return {
        "code": code,
        "title": meta["title"],
        "tagline": meta["tagline"],
        "gradient": f"linear-gradient(135deg, {theme['card_grad_start']} 0%, {theme['card_grad_mid']} 100%)",
        "theme": theme,
        "axes": axes,
    }


def _parse_iso_dt_safe(ts: Optional[str]) -> Optional[datetime.datetime]:
    if not ts:
        return None
    try:
        cleaned = str(ts).strip().replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(cleaned)
        if dt.tzinfo is not None:
            dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _deterministic_ai_narrative(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Generates crisp, factual Indonesian personality & recommendation text strictly from real stats."""
    uname = ctx["profile"]["username"]
    mbti = ctx["mbti"]
    m = ctx["metrics"]
    bt = ctx["best_time"]
    pil = ctx["pillars"]
    fmt = ctx["formats"]
    bio_score = ctx["bio_audit"]["completeness_score"]

    er_txt = f"{m['er_pct']}% ({m['er_verdict']} standar tier {m['tier_label']} di {m['tier_benchmark_er']}%)" if m["er_pct"] is not None else "belum terhitung"
    headline = f"@{uname} adalah {mbti['code']} — {mbti['title']}"
    persona_story = (
        f"Dari {m['sample_posts_count']} konten terbaru, @{uname} paling sering mengangkat pilar "
        f"{pil['dominant_pillar']} dengan gaya bahasa {m['tone_of_voice'].lower()} dan median {m['median_engagement']:g} interaksi/post. "
        f"Engagement Rate berada di angka {er_txt}, dengan respons terkuat saat mengunggah format {fmt['best_format']} "
        f"pada hari {bt['best_day_id']} sekitar {bt['best_hour_wib']}."
    )

    strengths = [
        f"Format andalan {fmt['best_format']} menghasilkan median engagement tertinggi dibanding format lain.",
        f"Topik {pil['best_eng_pillar']} paling memancing respons audiens dari sampel konten terbaru.",
    ]
    if m["er_pct"] is not None and m["er_pct"] >= m["tier_benchmark_er"]:
        strengths.append(f"ER {m['er_pct']}% melampaui rata-rata standar tier {m['tier_label']} ({m['tier_benchmark_er']}%).")
    elif m["posts_per_week"] >= 2.5:
        strengths.append(f"Ritme upload terjaga aktif di kisaran {m['posts_per_week']} konten/minggu.")

    blind_spots = []
    if m["comment_to_like_pct"] < 3.5:
        blind_spots.append(
            f"Rasio diskusi masih {m['comment_to_like_pct']} komentar per 100 likes — perlu pancingan pertanyaan yang lebih eksplisit."
        )
    if bio_score < 80:
        blind_spots.append(
            f"Skor kelengkapan Bio masih {bio_score}/100, berpotensi membuat pengunjung profil ragu mengambil langkah lanjut."
        )
    if pil["missing_pillars"]:
        blind_spots.append(
            f"Belum menyentuh pilar {pil['missing_pillars'][0]} yang penting untuk menyeimbangkan awareness dan konversi."
        )
    if not blind_spots:
        blind_spots.append("Belum terlihat pemetaan posisi terhadap kompetitor langsung di niche yang sama.")

    quick_tip = (
        f"Untuk upload berikutnya di hari {bt['best_day_id']} sekitar {bt['best_hour_wib']}, "
        f"buat konten {fmt['best_format']} bertema {pil['best_eng_pillar']} "
        f"dengan hook angka/kejadian di baris pertama dan akhiri dengan 1 pertanyaan pilihan agar kolom komentar langsung hidup."
    )

    return {
        "mode": "local_analyst",
        "headline": headline,
        "persona_story": persona_story,
        "strengths": strengths[:3],
        "blind_spots": blind_spots[:2],
        "quick_tip": quick_tip,
    }


def _maybe_gemini_narrative(ctx: Dict[str, Any], use_ai: bool = True) -> Dict[str, Any]:
    """Enriches narrative text with Gemini 2.5 Flash strictly grounded on real stats when API key exists."""
    fallback = _deterministic_ai_narrative(ctx)
    api_key = os.getenv("GEMINI_API_KEY", "").strip() if use_ai else ""
    if not api_key:
        return fallback

    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        fact_summary = {
            "account": f"@{ctx['profile']['username']}",
            "platform": ctx["profile"]["platform"],
            "mbti_code": ctx["mbti"]["code"],
            "archetype": ctx["mbti"]["title"],
            "followers": ctx["profile"].get("followers"),
            "bio_text": (ctx["profile"].get("bio_text") or "")[:240],
            "metrics": ctx["metrics"],
            "best_time": {
                "best_hour_wib": ctx["best_time"]["best_hour_wib"],
                "best_day_id": ctx["best_time"]["best_day_id"],
            },
            "best_format": ctx["formats"]["best_format"],
            "dominant_pillar": ctx["pillars"]["dominant_pillar"],
            "best_eng_pillar": ctx["pillars"]["best_eng_pillar"],
            "missing_pillars": ctx["pillars"]["missing_pillars"][:3],
            "bio_score": ctx["bio_audit"]["completeness_score"],
            "top_captions": [tp["caption_snippet"] for tp in ctx["top_posts"][:3]],
        }
        prompt = (
            "Kamu adalah Social Media Strategist Indonesia yang tajam, seru ala tes MBTI, dan 100% jujur pada data.\n"
            "ATURAN MUTLAK: Hanya sebutkan angka, akun, topik, jam, dan fakta dari JSON DATA FAKTUAL di bawah ini. "
            "Jangan mengarang angka atau informasi baru. Balas HANYA valid JSON dengan key:\n"
            '{"headline": str, "persona_story": str, "strengths": [str, str], "blind_spots": [str, str], "quick_tip": str}\n\n'
            f"DATA FAKTUAL:\n{json.dumps(fact_summary, ensure_ascii=False)}"
        )
        resp = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        raw_txt = (resp.text or "").strip() if resp else ""
        if raw_txt:
            m_json = re.search(r"\{.*\}", raw_txt, re.DOTALL)
            if m_json:
                parsed = json.loads(m_json.group(0))
                if isinstance(parsed, dict) and parsed.get("persona_story"):
                    return {
                        "mode": "gemini_llm",
                        "headline": str(parsed.get("headline") or fallback["headline"]),
                        "persona_story": str(parsed.get("persona_story") or fallback["persona_story"]),
                        "strengths": [str(x) for x in (parsed.get("strengths") or fallback["strengths"])][:3],
                        "blind_spots": [str(x) for x in (parsed.get("blind_spots") or fallback["blind_spots"])][:2],
                        "quick_tip": str(parsed.get("quick_tip") or fallback["quick_tip"]),
                    }
    except Exception:
        pass
    return fallback


def build_public_audit_payload(
    platform: str,
    username: str,
    profile_data: Optional[Dict[str, Any]],
    posts: List[Dict[str, Any]],
    use_ai: bool = True
) -> Dict[str, Any]:
    """
    Transforms real scraped profile snapshot & recent posts into a complete JSON payload
    powering the public Mini-Dashboard & Social MBTI DNA Card.
    """
    plat = (platform or "instagram").lower()
    clean_user = (username or "").strip().lstrip("@")
    prof = profile_data or {}
    followers = prof.get("followers_count")

    # Build enriched rows per post
    rows = []
    for p in posts:
        cap = (p.get("content_text") or "").strip()
        clean_cap = "" if cap.startswith("(Postingan tanpa caption") else cap
        tags = p.get("hashtags") if isinstance(p.get("hashtags"), list) else []
        metrics = p.get("metrics") or {}
        likes = int(metrics.get("likes", 0) or 0)
        comms = int(metrics.get("comments", 0) or 0)
        views = int(metrics.get("views", 0) or 0)
        shares = int(metrics.get("shares", 0) or 0)
        saves = int(metrics.get("saves", 0) or 0)
        eng = likes + comms + shares + saves

        dt_utc = _parse_iso_dt_safe(p.get("timestamp"))
        dt_wib = (dt_utc + datetime.timedelta(hours=7)) if dt_utc else None
        words = [w for w in re.split(r"\s+", clean_cap) if w]
        pillar = classify_content_pillar(clean_cap, tags)

        rows.append({
            "post_id": p.get("post_id"),
            "post_url": p.get("post_url") or "",
            "thumbnail_url": p.get("thumbnail_url") or "",
            "format": (p.get("post_type") or ("video" if plat == "tiktok" else "post")).upper(),
            "pillar": pillar,
            "dt_wib": dt_wib,
            "date_wib_str": dt_wib.strftime("%Y-%m-%d %H:%M") if dt_wib else "-",
            "hour_wib": dt_wib.hour if dt_wib else None,
            "day_id": _DAY_NAMES_ID.get(dt_wib.weekday(), "-") if dt_wib else None,
            "caption": clean_cap,
            "hashtags_list": tags,
            "word_count": len(words),
            "emoji_count": sum(len(m) for m in _EMOJI_RE.findall(clean_cap)),
            "has_action_cta": bool(_CTA_ACTION_RE.search(clean_cap)),
            "has_engage_cta": bool(_CTA_ENGAGE_RE.search(clean_cap)),
            "likes": likes,
            "comments": comms,
            "views": views,
            "shares": shares,
            "saves": saves,
            "engagement": eng,
        })

    df = pd.DataFrame(rows)
    n_posts = len(df)
    avg_likes = round(float(df["likes"].mean()), 1) if n_posts else 0.0
    avg_comms = round(float(df["comments"].mean()), 1) if n_posts else 0.0
    avg_views = round(float(df["views"].mean()), 1) if n_posts else 0.0
    avg_saves = round(float(df["saves"].mean()), 1) if n_posts else 0.0
    avg_shares = round(float(df["shares"].mean()), 1) if n_posts else 0.0
    med_eng = round(float(df["engagement"].median()), 1) if n_posts else 0.0
    max_eng = float(df["engagement"].max()) if n_posts else 0.0
    tot_eng = int(df["engagement"].sum()) if n_posts else 0
    tot_likes = int(df["likes"].sum()) if n_posts else 0
    tot_comms_metric = int(df["comments"].sum()) if n_posts else 0
    c2l_pct = round((tot_comms_metric / max(tot_likes, 1)) * 100.0, 2)

    er_pct: Optional[float] = None
    if followers and followers > 0 and n_posts > 0:
        er_pct = round(((tot_eng / n_posts) / followers) * 100.0, 2)

    tier_info = get_follower_tier_benchmark(plat, followers)
    bench_er = tier_info["benchmark_er"]
    if er_pct is None:
        er_verdict = "Followers tidak tersedia"
    elif er_pct >= bench_er * 1.25:
        er_verdict = "Di Atas Rata-rata (Kuat)"
    elif er_pct >= bench_er * 0.8:
        er_verdict = "Sehat / Sesuai Standar"
    else:
        er_verdict = "Di Bawah Rata-rata Tier"

    # Upload frequency
    valid_dts = sorted([d for d in df["dt_wib"].dropna().tolist()]) if n_posts else []
    if len(valid_dts) >= 2:
        span_days = max((valid_dts[-1].date() - valid_dts[0].date()).days + 1, 1)
    else:
        span_days = 7
    posts_per_week = round(n_posts / max(span_days / 7.0, 1.0), 1) if n_posts else 0.0

    # Caption tone & style
    all_caps = " ".join(df["caption"].tolist()) if n_posts else ""
    formal_hits = len(_FORMAL_MARKERS_RE.findall(all_caps))
    casual_hits = len(_CASUAL_MARKERS_RE.findall(all_caps))
    avg_words = round(float(df["word_count"].mean()), 1) if n_posts else 0.0
    avg_emojis = round(float(df["emoji_count"].mean()), 1) if n_posts else 0.0
    if casual_hits > formal_hits * 1.3 or (avg_emojis >= 2.5 and formal_hits == 0):
        tone_of_voice = "Santai & Akrab"
    elif formal_hits > casual_hits * 1.3:
        tone_of_voice = "Formal & Informatif"
    else:
        tone_of_voice = "Semi-Kasual"
    caption_style = "Singkat" if avg_words < 18 else ("Storytelling" if avg_words <= 55 else "Informatif Detail")

    # Best Hour & Day (WIB)
    by_hour = []
    valid_h = df.dropna(subset=["hour_wib"]) if n_posts else pd.DataFrame()
    if not valid_h.empty:
        for h_val, grp_h in valid_h.groupby("hour_wib"):
            by_hour.append({
                "hour_num": int(h_val),
                "hour_label": f"{int(h_val):02d}:00",
                "median_eng": round(float(grp_h["engagement"].median()), 1),
                "count": int(len(grp_h)),
            })
        by_hour = sorted(by_hour, key=lambda x: x["hour_num"])
        best_h_item = max(by_hour, key=lambda x: (x["median_eng"], x["count"]))
        best_hour_wib = f"{best_h_item['hour_label']} WIB"
    else:
        best_hour_wib = "Data jam belum cukup"

    by_day = []
    valid_d = df.dropna(subset=["day_id"]) if n_posts else pd.DataFrame()
    if not valid_d.empty:
        for d_name in _DAY_ORDER_ID:
            sub_d = valid_d[valid_d["day_id"] == d_name]
            if not sub_d.empty:
                by_day.append({
                    "day": d_name,
                    "median_eng": round(float(sub_d["engagement"].median()), 1),
                    "count": int(len(sub_d)),
                })
        best_d_item = max(by_day, key=lambda x: (x["median_eng"], x["count"]))
        best_day_id = best_d_item["day"]
    else:
        best_day_id = "-"

    # Format Breakdown
    fmt_rows = []
    if n_posts:
        for f_name, grp_f in df.groupby("format"):
            fmt_rows.append({
                "format": f_name,
                "count": int(len(grp_f)),
                "share_pct": round(len(grp_f) / n_posts * 100.0, 1),
                "median_eng": round(float(grp_f["engagement"].median()), 1),
                "avg_views": round(float(grp_f["views"].mean()), 1),
            })
        fmt_rows = sorted(fmt_rows, key=lambda x: (x["median_eng"], x["count"]), reverse=True)
    best_format = fmt_rows[0]["format"] if fmt_rows else ("VIDEO" if plat == "tiktok" else "POST")
    video_pct = round(float(df["format"].isin(["REEL", "VIDEO"]).mean()) * 100.0, 1) if n_posts else 0.0

    # Content Pillar Breakdown
    pil_rows = []
    if n_posts:
        for p_name, grp_p in df.groupby("pillar"):
            pil_rows.append({
                "pillar": p_name,
                "count": int(len(grp_p)),
                "share_pct": round(len(grp_p) / n_posts * 100.0, 1),
                "median_eng": round(float(grp_p["engagement"].median()), 1),
            })
        pil_by_count = sorted(pil_rows, key=lambda x: (x["count"], x["median_eng"]), reverse=True)
        pil_by_eng = sorted(pil_rows, key=lambda x: (x["median_eng"], x["count"]), reverse=True)
        dominant_pillar = pil_by_count[0]["pillar"]
        best_eng_pillar = pil_by_eng[0]["pillar"]
        pil_rows = pil_by_count
    else:
        dominant_pillar = "Lifestyle, Vibes & Umum"
        best_eng_pillar = "Lifestyle, Vibes & Umum"
    present_pils = {r["pillar"] for r in pil_rows}
    missing_pillars = [p for p in _ALL_PILLARS if p not in present_pils]

    # Commercial share for MBTI P/S axis
    comm_pils_pct = round(
        sum(r["share_pct"] for r in pil_rows if r["pillar"] in ("Promo & Penawaran", "Produk, Menu & Showcase")), 1
    )
    act_cta_pct = round(float(df["has_action_cta"].mean()) * 100.0, 1) if n_posts else 0.0
    eng_cta_pct = round(float(df["has_engage_cta"].mean()) * 100.0, 1) if n_posts else 0.0
    spike_ratio = round(max_eng / max(med_eng, 1.0), 2) if n_posts else 1.0

    # Hashtags & Bio Audit
    tag_c: Counter = Counter()
    if n_posts:
        for tl in df["hashtags_list"]:
            for t in (tl or []):
                tag_c[t.lower()] += 1
    top_hashtags = [{"hashtag": t, "count": c} for t, c in tag_c.most_common(6)]

    snap_obj = type("PublicSnapObj", (), {
        "username": clean_user,
        "platform": plat,
        "full_name": prof.get("full_name") or clean_user,
        "bio_text": prof.get("bio_text"),
        "followers_count": followers,
    })()
    bio_audit_full = _audit_single_profile_bio(snap_obj, df)

    # Account Health Score (0-100) grounded on ER vs tier, bio completeness, cadence, & interaction ratio
    er_pts = 20 if er_pct is None else min(40, int(round((er_pct / max(bench_er, 0.5)) * 28)))
    bio_pts = int(round(bio_audit_full["completeness_score"] * 0.25))
    cadence_pts = min(20, int(round(posts_per_week * 5)))
    disc_pts = min(15, int(round(c2l_pct * 2.5)))
    health_score = max(15, min(98, er_pts + bio_pts + cadence_pts + disc_pts))

    mbti = compute_social_mbti({
        "platform": plat,
        "video_pct": video_pct,
        "comment_to_like_pct": c2l_pct,
        "engage_cta_pct": eng_cta_pct,
        "commercial_pillar_pct": comm_pils_pct,
        "action_cta_pct": act_cta_pct,
        "posts_per_week": posts_per_week,
        "spike_ratio": spike_ratio,
    })

    # Top 3 Posts
    top_posts = []
    if n_posts:
        for _, tr in df.sort_values("engagement", ascending=False).head(3).iterrows():
            top_posts.append({
                "post_url": tr["post_url"],
                "thumbnail_url": tr["thumbnail_url"],
                "format": tr["format"],
                "pillar": tr["pillar"],
                "posted_at_wib": tr["date_wib_str"],
                "likes": int(tr["likes"]),
                "comments": int(tr["comments"]),
                "views": int(tr["views"]),
                "saves": int(tr["saves"]),
                "shares": int(tr["shares"]),
                "engagement": int(tr["engagement"]),
                "caption_snippet": (tr["caption"][:115] + ("..." if len(tr["caption"]) > 115 else "")) or "(Tanpa caption)",
            })

    # Audience Response Profile
    if c2l_pct >= 5.0:
        conv_style = "Tinggi — Audiens aktif berdiskusi & merespons"
    elif c2l_pct >= 2.0:
        conv_style = "Moderat — Audiens sesekali bertanya di komentar"
    else:
        conv_style = "Pasif / Apresiasi Visual — Dominan Likes dibanding komentar"
    aud_summary = (
        f"Audiens @{clean_user} paling responsif terhadap format {best_format} bertopik {best_eng_pillar} "
        f"(puncak interaksi di hari {best_day_id} sekitar {best_hour_wib}), dengan kedalaman diskusi "
        f"{c2l_pct} komentar per 100 likes."
    )

    core_payload: Dict[str, Any] = {
        "profile": {
            "username": clean_user,
            "platform": plat,
            "full_name": prof.get("full_name") or clean_user,
            "bio_text": prof.get("bio_text") or "(Bio tidak tersedia di halaman publik)",
            "followers": followers,
            "following": prof.get("following_count"),
            "posts_count": prof.get("posts_count"),
            "profile_url": prof.get("profile_url") or (
                f"https://www.tiktok.com/@{clean_user}" if plat == "tiktok" else f"https://www.instagram.com/{clean_user}/"
            ),
        },
        "mbti": mbti,
        "metrics": {
            "sample_posts_count": n_posts,
            "health_score": health_score,
            "er_pct": er_pct,
            "tier_label": tier_info["tier_label"],
            "tier_benchmark_er": bench_er,
            "er_verdict": er_verdict,
            "avg_likes": avg_likes,
            "avg_comments": avg_comms,
            "avg_views": avg_views,
            "avg_saves": avg_saves,
            "avg_shares": avg_shares,
            "median_engagement": med_eng,
            "total_engagement": tot_eng,
            "total_comments_metric": tot_comms_metric,
            "posts_per_week": posts_per_week,
            "comment_to_like_pct": c2l_pct,
            "caption_style": caption_style,
            "tone_of_voice": tone_of_voice,
        },
        "best_time": {
            "best_hour_wib": best_hour_wib,
            "best_day_id": best_day_id,
            "by_hour": by_hour,
            "by_day": by_day,
        },
        "formats": {
            "best_format": best_format,
            "video_pct": video_pct,
            "breakdown": fmt_rows,
        },
        "pillars": {
            "dominant_pillar": dominant_pillar,
            "best_eng_pillar": best_eng_pillar,
            "missing_pillars": missing_pillars,
            "breakdown": pil_rows,
        },
        "audience_response": {
            "summary": aud_summary,
            "conversation_style": conv_style,
            "top_hashtags": top_hashtags,
        },
        "top_posts": top_posts,
        "bio_audit": {
            "completeness_score": bio_audit_full["completeness_score"],
            "checks_preview": [
                {"elemen": c["elemen"], "status": c["status"]}
                for c in bio_audit_full["checks"]
            ],
        },
    }

    core_payload["ai_narrative"] = _maybe_gemini_narrative(core_payload, use_ai=use_ai)
    core_payload["pro_teasers"] = [
        {
            "badge": "TERKUNCI · PRO BENCHMARK",
            "title": "Adu Performa & Celah 3 Kompetitor Langsung",
            "desc": f"Bandingkan Share of Engagement, frekuensi upload, dan hashtag penemuan kompetitor yang belum dipakai @{clean_user}.",
        },
        {
            "badge": "TERKUNCI · PRO AUDIENCE AI",
            "title": f"Bedah Sentimen {tot_comms_metric:,} Komentar, Superfans & Leads",
            "desc": "Ekstrak komentar prospek (tanya harga/lokasi/order), keluhan audiens, irisan audiens kompetitor, serta deteksi komentar negatif.",
        },
        {
            "badge": "TERKUNCI · PRO PLAYBOOK",
            "title": f"Playbook 5+ Ide Konten, Solusi Bio ({bio_audit_full['completeness_score']}/100) & Export Laporan",
            "desc": "Dapatkan skrip hook/CTA siap pakai, perbaikan bio detail per elemen, dan laporan klien siap kirim.",
        },
    ]
    return core_payload


def run_public_light_scan(
    db: Session,
    platform: str,
    raw_username: str,
    force_refresh: bool = False,
    use_ai: bool = True,
    session_slot: Optional[Any] = None,
    proxy_url: Optional[str] = None,
    cookies_path: Optional[Any] = None,
    state_path: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Runs Hybrid Fast Light-Scan on public Instagram or TikTok accounts:
    - Reuses 24h DB cache when available (fast <0.1s response, protects IP/cookies).
    - Scrapes profile + up to 9 recent posts WITHOUT opening comment pagination.
    - Returns friendly error codes for private / missing / blocked accounts (never fabricates data).
    - Optionally accepts a SessionSlot or explicit proxy/cookies/state overrides.
    """
    plat = (platform or "instagram").strip().lower()
    if plat not in ("instagram", "tiktok"):
        return {
            "ok": False,
            "error_code": "unsupported_platform",
            "message": "Untuk versi publik ini, silakan pilih Instagram atau TikTok.",
        }

    clean_user, _ = normalize_oa_content("account", raw_username, plat)
    clean_user = (clean_user or "").strip().lstrip("@").lower()
    if not clean_user or " " in clean_user:
        return {
            "ok": False,
            "error_code": "invalid_username",
            "message": "Masukkan username yang valid (tanpa spasi), misalnya `majakoffie` atau `@username`.",
        }

    ttl_cutoff = datetime.datetime.utcnow() - datetime.timedelta(hours=max(1, PUBLIC_CACHE_TTL_HOURS))
    if not force_refresh:
        cached_row = (
            db.query(PublicAuditCache)
            .filter(
                PublicAuditCache.platform == plat,
                PublicAuditCache.username == clean_user,
                PublicAuditCache.scanned_at >= ttl_cutoff,
            )
            .order_by(PublicAuditCache.scanned_at.desc())
            .first()
        )
        if cached_row and isinstance(cached_row.payload_json, dict):
            payload_copy = cached_row.payload_json
            scanned_iso = cached_row.scanned_at.isoformat() if cached_row.scanned_at else None
            try:
                db.query(PublicAuditCache).filter(PublicAuditCache.id == cached_row.id).update(
                    {PublicAuditCache.hit_count: func.coalesce(PublicAuditCache.hit_count, 0) + 1},
                    synchronize_session=False,
                )
                db.commit()
            except Exception:
                db.rollback()
            return {
                "ok": True,
                "cached": True,
                "scanned_at": scanned_iso,
                "data": payload_copy,
            }

    eff_proxy = proxy_url if proxy_url is not None else getattr(session_slot, "proxy_url", None)
    eff_cookies = cookies_path if cookies_path is not None else getattr(session_slot, "cookies_path", None)
    eff_state = state_path if state_path is not None else getattr(session_slot, "state_path", None)

    agent_cfg: Dict[str, Any] = {"rate_limit_sec": 0.5, "headless": True}
    if session_slot is not None or any(x is not None for x in (proxy_url, cookies_path, state_path)):
        agent_cfg["use_session_pool"] = False
    if eff_proxy:
        agent_cfg["proxy_url"] = eff_proxy
    if eff_cookies:
        agent_cfg["cookies_path"] = str(eff_cookies)
    if eff_state:
        agent_cfg["state_path"] = str(eff_state)

    if plat == "instagram":
        agent = InstagramIngestionAgent(agent_cfg)
        posts = agent.fetch_brand_posts_light(clean_user, limit=6) if hasattr(agent, "fetch_brand_posts_light") else []
        if not posts and not hasattr(agent, "fetch_brand_posts_light"):
            from src.ingestion.playwright_utils import run_async_on_windows
            posts = run_async_on_windows(
                agent.scrape_account_playwright(
                    clean_user, limit_posts=6, limit_comments_per_post=0, fetch_all_comments=False, stream_type="account"
                )
            )
    else:
        agent = TikTokIngestionAgent(agent_cfg)
        from src.ingestion.playwright_utils import run_async_on_windows
        posts = run_async_on_windows(
            agent.scrape_tiktok_playwright(
                clean_user, limit_posts=9, limit_comments_per_post=0, fetch_all_comments=False, stream_type="account"
            )
        )

    status_info = getattr(agent, "last_run_status", {}) or {}
    st_code = status_info.get("status", "ok")
    if st_code == "private":
        return {
            "ok": False,
            "error_code": "private",
            "message": f"Akun @{clean_user} di {plat.capitalize()} bersifat PRIVAT. Untuk mode publik gratis ini, silakan coba akun kreator, brand, atau kafe yang bersifat publik.",
        }
    if st_code in ("not_found",):
        return {
            "ok": False,
            "error_code": "not_found",
            "message": f"Akun @{clean_user} di {plat.capitalize()} tidak ditemukan. Cek kembali penulisan username-nya.",
        }
    if st_code in ("login_required", "captcha_blocked", "captcha_required", "rate_limited"):
        return {
            "ok": False,
            "error_code": st_code,
            "message": status_info.get("message") or f"Akses ke @{clean_user} sedang dibatasi sementara oleh {plat.capitalize()}. Silakan coba beberapa menit lagi atau coba platform lain.",
        }
    if not posts:
        return {
            "ok": False,
            "error_code": "empty",
            "message": status_info.get("message") or f"Belum ada postingan publik yang terbaca dari @{clean_user} di {plat.capitalize()}. Coba akun publik lain ya!",
        }

    payload = build_public_audit_payload(
        platform=plat,
        username=clean_user,
        profile_data=getattr(agent, "last_profile_data", None),
        posts=posts,
        use_ai=use_ai,
    )

    # Save / update 24h cache strictly on successful non-empty scan
    existing_cache = (
        db.query(PublicAuditCache)
        .filter(PublicAuditCache.platform == plat, PublicAuditCache.username == clean_user)
        .first()
    )
    now_utc = datetime.datetime.utcnow()
    if existing_cache:
        existing_cache.payload_json = payload
        existing_cache.scanned_at = now_utc
        existing_cache.hit_count = int(existing_cache.hit_count or 0) + 1
    else:
        db.add(PublicAuditCache(
            platform=plat,
            username=clean_user,
            payload_json=payload,
            scanned_at=now_utc,
            hit_count=1,
        ))
    db.commit()

    return {
        "ok": True,
        "cached": False,
        "scanned_at": now_utc.isoformat(),
        "data": payload,
    }
