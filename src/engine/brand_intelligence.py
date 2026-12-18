"""
Brand Content Strategy, Social Media Identity Auditor & Actionable Content Recommendation Engine.
100% Data-Grounded (Zero-Dummy Policy): derives content pillars, caption/CTA/hook anatomy,
upload rhythm, profile/bio completeness scorecard, audience perception, competitor gaps,
and concrete next-post recommendations strictly from real database records.
"""

import re
import datetime
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd


# Ordered rules for classifying posts into practical social media Content Pillars
_PILLAR_PATTERNS: List[Tuple[str, re.Pattern]] = [
    (
        "Promo & Penawaran",
        re.compile(
            r"\b(promo|diskon|discount|cashback|voucher|gratis|free\b|bundle|bundling|paket hemat|"
            r"flash\s*sale|presale|early\s*bird|harga\s*spesial|tebus\s*murah|buy\s*1|b1g1|open\s*order)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Event, Aktivasi & Komunitas",
        re.compile(
            r"\b(event|gran\s*fondo|granfondo|coffee\s*ride|ride\b|party|halloween|guest\s*star|"
            r"live\s*music|technical\s*meeting|recap|gathering|komunitas|lomba|kompetisi|challenge|strava|webinar|"
            r"seminar|workshop|oprec|open\s*recruitment|kabinet|pelantikan|agenda|turnamen|festival|"
            r"h-\d+|see\s*you|sampai\s*jumpa)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Edukasi, Tips & Informasi",
        re.compile(
            r"\b(tips|tutorial|cara\s+|panduan|edukasi|tahukah|fakta|informasi|pengumuman|"
            r"syarat|ketentuan|jadwal\s+|jam\s*operasional|rute\b|alur\s+|registrasi|pendaftaran)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Testimoni, Bukti Sosial & Kolaborasi",
        re.compile(
            r"\b(testimoni|review|kata\s*mereka|big\s*thanks|terima\s*kasih|thank\s*you|"
            r"sold\s*out|pelanggan\s*setia|repost|juara|prestasi|apresiasi)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "Produk, Menu & Showcase",
        re.compile(
            r"\b(menu|signature|best\s*seller|new\s*arrival|koleksi|produk|varian|rasa\b|"
            r"kopi|coffee|latte|espresso|matcha|manual\s*brew|makanan|delicious|bahan|linen|"
            r"kualitas|fitur|rilis|launching|launch)\b",
            re.IGNORECASE,
        ),
    ),
]

_CTA_ACTION_RE = re.compile(
    r"\b(klik\s*link|link\s*di\s*bio|link\s*in\s*bio|cek\s*bio|daftar\s*sekarang|pesan\s*sekarang|"
    r"order\s*sekarang|hubungi|whatsapp|\bwa\b|dm\s*kami|reservasi|scan\s*the\s*qr|scan\s*qr|"
    r"kunjungi|mampir|catat\s*tanggalnya|jangan\s*lewatkan)\b",
    re.IGNORECASE,
)

_CTA_ENGAGE_RE = re.compile(
    r"(\?|siapa\s*yang|mana\s*favorit|komen\s*di\s*bawah|tulis\s*di\s*komentar|tag\s*teman|"
    r"setuju\s*gak|pilih\s*mana|who['’]s\s*ready|ready\s*\?|gimana\s*menurut)",
    re.IGNORECASE,
)

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U00002702-\U000027B0"
    "]+",
    flags=re.UNICODE,
)

_FORMAL_MARKERS_RE = re.compile(
    r"\b(kami|anda|periode|universitas|himpunan|mahasiswa|resmi|melalui|berikut|dalam\s*rangka|hormat)\b",
    re.IGNORECASE,
)
_CASUAL_MARKERS_RE = re.compile(
    r"\b(guys|gaes|gaskeun+|nih|yuk|banget|biar|nongkrong|seru|bareng|om\b|bro\b|kak|kuy|asik|gacor)\b",
    re.IGNORECASE,
)


def classify_content_pillar(caption: str, hashtags: Optional[List[str]] = None) -> str:
    """Classifies a single post into 1 of 6 practical content pillars from its real text & hashtags."""
    clean_cap = (caption or "").strip()
    if clean_cap.startswith("(Postingan tanpa caption"):
        clean_cap = ""
    tag_str = " ".join(hashtags or [])
    text = f"{clean_cap} {tag_str}".strip()
    if not text:
        return "Lifestyle, Vibes & Umum"

    scores: Dict[str, int] = {}
    for pillar_name, pattern in _PILLAR_PATTERNS:
        matches = pattern.findall(text)
        if matches:
            scores[pillar_name] = len(matches)

    if not scores:
        return "Lifestyle, Vibes & Umum"
    # Pick pillar with most keyword hits; tie-break follows _PILLAR_PATTERNS priority order
    best_pillar = max(scores.items(), key=lambda kv: kv[1])[0]
    return best_pillar


def _audit_single_profile_bio(snap: Any, brand_posts_df: pd.DataFrame) -> Dict[str, Any]:
    """Audits bio completeness & clarity on 5 concrete social branding elements."""
    uname = getattr(snap, "username", "-")
    plat = (getattr(snap, "platform", "instagram") or "instagram").capitalize()
    full_name = getattr(snap, "full_name", None) or uname
    bio = (getattr(snap, "bio_text", None) or "").strip()
    followers = getattr(snap, "followers_count", None)

    has_bio_text = len(bio) >= 8

    # 1. Positioning / Value Proposition (non-empty descriptive line beyond just phone/hours)
    bio_lines = [ln.strip() for ln in bio.splitlines() if ln.strip()]
    positioning_lines = [
        ln for ln in bio_lines
        if not re.search(r"^(operational|jam\s*buka|open|wa\b|whatsapp|telp|cp\b|\+?\d[\d\s-]{6,})", ln, re.I)
    ]
    has_positioning = len(positioning_lines) > 0 and len(" ".join(positioning_lines)) >= 10

    # 2. Operational Hours or Location / City cue
    has_hours = bool(re.search(r"(\d{1,2}[:.]\d{2}\s*-\s*\d{1,2}[:.]\d{2}|open\s*daily|every\s*day|jam\s*buka|operational)", bio, re.I))
    has_location = bool(
        re.search(
            r"\b(jl\.?|jalan|kota|bandung|jakarta|sumedang|surabaya|jogja|yogyakarta|bali|medan|semarang|"
            r"bogor|depok|tangerang|bekasi|malang|indonesia|kampus|lantai|ruko|cabang)\b",
            bio,
            re.I,
        )
    )

    # 3. Direct Contact / Channel / Link Mention
    has_contact = bool(
        re.search(
            r"(\+?\d[\d\s-]{7,}|whatsapp|\bwa\b|line\b|email|@[\w.]+\.[\w.]+|http|bit\.ly|linktr\.ee|"
            r"desty|lynk\.id|\.id\b|\.com\b|link\s*berikut|link\s*di\s*bawah)",
            bio,
            re.I,
        )
    )

    # 4. Actionable CTA in Bio
    has_bio_cta = bool(
        re.search(
            r"(daftar|order|pesan|klik|reservasi|booking|hubungi|chat|visit|mampir|beli|cek\s*menu|👇🏻|👇)",
            bio,
            re.I,
        )
    )

    # 5. Ecosystem / Signature Tag in Bio or Consistent Signature Hashtag in Posts
    bio_tags = re.findall(r"#[\w.]+", bio)
    bio_mentions = re.findall(r"@[\w.]+", bio)
    top_post_tag = None
    if not brand_posts_df.empty and "hashtags_list" in brand_posts_df.columns:
        tag_c: Counter = Counter()
        for tl in brand_posts_df["hashtags_list"]:
            for t in (tl or []):
                tag_c[t] += 1
        if tag_c:
            top_t, top_cnt = tag_c.most_common(1)[0]
            if top_cnt >= max(2, int(len(brand_posts_df) * 0.3)):
                top_post_tag = f"{top_t} ({top_cnt}/{len(brand_posts_df)} post)"

    has_signature = bool(bio_tags or bio_mentions or top_post_tag)

    checks = [
        {
            "elemen": "Identitas & Value Proposition",
            "status": "Ada" if has_positioning else "Belum Ada",
            "bukti": positioning_lines[0][:80] if has_positioning else "Bio kosong / belum memuat kalimat positioning siapa & keunggulan brand.",
            "saran": "Pertahankan kalimat pembeda utama di baris pertama bio." if has_positioning else "Tambahkan 1 baris jelas tentang identitas brand & nilai utamanya bagi audiens.",
        },
        {
            "elemen": "Info Lokasi / Jam Operasional",
            "status": "Lengkap" if (has_hours and has_location) else ("Sebagian" if (has_hours or has_location) else "Belum Ada"),
            "bukti": (
                f"Jam buka: {'Ada' if has_hours else 'Belum'} · Lokasi/Area: {'Ada' if has_location else 'Belum'}"
            ),
            "saran": (
                "Info dasar sudah lengkap."
                if (has_hours and has_location)
                else (
                    "Tambahkan kota/alamat singkat di bio agar mudah ditemukan pencarian lokal."
                    if has_hours and not has_location
                    else "Cantumkan kota/lokasi atau jam layanan aktif bila relevan."
                )
            ),
        },
        {
            "elemen": "Jalur Kontak / Link Akses",
            "status": "Ada" if has_contact else "Belum Ada",
            "bukti": "Tercantum kontak/WA/domain/arahan link di bio." if has_contact else "Tidak terdeteksi nomor kontak, WA, atau rujukan link di teks bio.",
            "saran": "Pastikan link/nomor aktif & cepat merespons." if has_contact else "Sertakan kontak WA, CP, atau linktree/menu agar pengunjung yang tertarik tidak bingung harus ke mana.",
        },
        {
            "elemen": "Call-to-Action (CTA) di Bio",
            "status": "Ada" if has_bio_cta else "Belum Ada",
            "bukti": "Ada kata ajakan bertindak di bio." if has_bio_cta else "Bio bersifat informatif pasif (belum ada kalimat ajakan klik/order/daftar).",
            "saran": "CTA bio sudah mengarahkan aksi pengunjung." if has_bio_cta else "Tambahkan 1 kalimat ajakan singkat di baris akhir bio (misal: 'Cek Menu & Reservasi 👇').",
        },
        {
            "elemen": "Signature Hashtag / Ekosistem Brand",
            "status": "Ada" if has_signature else "Belum Ada",
            "bukti": (
                ", ".join(bio_tags + bio_mentions)[:70]
                if (bio_tags or bio_mentions)
                else (f"Konsisten di caption: {top_post_tag}" if top_post_tag else "Belum ada hashtag identitas khusus atau tag ekosistem di bio/post.")
            ),
            "saran": "Gunakan terus tag identitas tersebut di setiap kampanye." if has_signature else "Buat 1 signature hashtag brand agar konten & UGC audiens terkumpul rapi.",
        },
    ]

    score_pts = (
        (20 if has_positioning else 0)
        + (20 if (has_hours and has_location) else (12 if (has_hours or has_location) else 0))
        + (25 if has_contact else 0)
        + (15 if has_bio_cta else 0)
        + (20 if has_signature else 0)
    )

    return {
        "username": f"@{uname}",
        "platform": plat,
        "full_name": full_name,
        "followers": followers,
        "bio_text": bio if has_bio_text else "(Bio kosong atau belum terekam pada snapshot profil)",
        "has_bio_snapshot": snap is not None,
        "completeness_score": score_pts,
        "checks": checks,
    }


def compute_brand_intelligence(
    posts: List[Any],
    comment_rows: List[Any],
    snaps: List[Any],
    analytics: Dict[str, Any],
    domain_label: str = "Umum"
) -> Dict[str, Any]:
    """
    Produces a complete, actionable Brand Content, Identity & Content Playbook dictionary
    from the filtered workspace posts, comments, profile snapshots, and base analytics.
    """
    if not posts:
        return {"has_data": False}

    # Decide primary focus: prefer 'own' brand if present in filtered posts; otherwise analyze active posts
    own_posts = [p for p in posts if getattr(p, "brand_type", "own") == "own"]
    comp_posts = [p for p in posts if getattr(p, "brand_type", "own") != "own"]
    focus_is_own = len(own_posts) > 0
    focus_posts = own_posts if focus_is_own else posts
    focus_label = "Brand Sendiri" if focus_is_own else "Akun / Objek Terpilih"
    focus_accounts = sorted({p.brand_name for p in focus_posts})

    # Helper to convert Post ORM objects to enriched records
    def _build_enriched_df(p_list: List[Any]) -> pd.DataFrame:
        rows = []
        for p in p_list:
            cap = (p.content_text or "").strip()
            clean_cap = "" if cap.startswith("(Postingan tanpa caption") else cap
            tags = p.hashtags if isinstance(p.hashtags, list) else []
            ments = p.mentions if isinstance(p.mentions, list) else []
            likes = int(p.likes_count or 0)
            comms = int(p.comments_count or 0)
            views = int(p.views_count or 0)
            eng = likes + comms
            dt_wib = (p.posted_at + datetime.timedelta(hours=7)) if p.posted_at else None
            first_line = clean_cap.splitlines()[0].strip() if clean_cap else ""
            words = [w for w in re.split(r"\s+", clean_cap) if w]

            has_strong_hook = bool(
                first_line
                and (
                    "?" in first_line
                    or "!" in first_line
                    or re.search(r"(\[.+?\]|\b\d+\s*(?:km|%|rb|jt|hari)\b|\bh-\d+\b)", first_line, re.I)
                )
            )
            rows.append({
                "post_id": p.post_id,
                "platform": (p.platform or "instagram").lower(),
                "brand_name": p.brand_name,
                "format": (p.post_type or "post").upper(),
                "posted_at_wib": dt_wib,
                "caption": clean_cap,
                "first_line": first_line,
                "word_count": len(words),
                "emoji_count": sum(len(m) for m in _EMOJI_RE.findall(clean_cap)),
                "hashtags_list": tags,
                "hashtag_count": len(tags),
                "mentions_list": ments,
                "has_collab_mention": len(ments) > 0,
                "has_action_cta": bool(_CTA_ACTION_RE.search(clean_cap)),
                "has_engage_cta": bool(_CTA_ENGAGE_RE.search(clean_cap)),
                "has_strong_hook": has_strong_hook,
                "pillar": classify_content_pillar(clean_cap, tags),
                "likes": likes,
                "comments": comms,
                "views": views,
                "engagement": eng,
                "post_url": p.post_url or "",
            })
        return pd.DataFrame(rows)

    focus_df = _build_enriched_df(focus_posts)
    comp_df = _build_enriched_df(comp_posts) if comp_posts else pd.DataFrame()

    # =========================================================================
    # 1. CARA BRAND MEMBUAT KONTEN (CONTENT STRATEGY & ANATOMY)
    # =========================================================================
    total_f_posts = len(focus_df)
    pillar_rows = []
    for pil, grp in focus_df.groupby("pillar"):
        top_ex = grp.sort_values("engagement", ascending=False).iloc[0]
        ex_snippet = (top_ex["first_line"] or top_ex["caption"] or "(Tanpa teks)")[:70]
        pillar_rows.append({
            "Content Pillar": pil,
            "Jumlah Post": len(grp),
            "Porsi (%)": round(len(grp) / total_f_posts * 100.0, 1),
            "Median Engagement": round(float(grp["engagement"].median()), 1),
            "Rata-rata Likes": round(float(grp["likes"].mean()), 1),
            "Rata-rata Komentar": round(float(grp["comments"].mean()), 1),
            "Contoh Konten Terbaik": ex_snippet,
        })
    pillar_df = pd.DataFrame(pillar_rows).sort_values(
        by=["Jumlah Post", "Median Engagement"], ascending=[False, False]
    ).reset_index(drop=True)

    dominant_pillar = pillar_df.iloc[0]["Content Pillar"]
    dominant_pillar_pct = pillar_df.iloc[0]["Porsi (%)"]
    best_eng_pillar_row = pillar_df.sort_values("Median Engagement", ascending=False).iloc[0]
    best_eng_pillar = best_eng_pillar_row["Content Pillar"]
    best_eng_pillar_med = best_eng_pillar_row["Median Engagement"]

    all_known_pillars = [p[0] for p in _PILLAR_PATTERNS] + ["Lifestyle, Vibes & Umum"]
    present_pillars = set(pillar_df["Content Pillar"].tolist())
    missing_pillars = [p for p in all_known_pillars if p not in present_pillars]

    # Caption, Hook & CTA Anatomy
    avg_words = round(float(focus_df["word_count"].mean()), 1)
    if avg_words < 18:
        caption_length_style = "Singkat & Punchy (<18 kata)"
    elif avg_words <= 55:
        caption_length_style = "Medium Storytelling (18–55 kata)"
    else:
        caption_length_style = "Panjang / Informatif Detail (>55 kata)"

    all_caps_blob = " ".join(focus_df["caption"].tolist())
    formal_hits = len(_FORMAL_MARKERS_RE.findall(all_caps_blob))
    casual_hits = len(_CASUAL_MARKERS_RE.findall(all_caps_blob))
    avg_emojis = round(float(focus_df["emoji_count"].mean()), 1)
    if casual_hits > formal_hits * 1.3 or (avg_emojis >= 2.5 and formal_hits == 0):
        tone_of_voice = "Santai, Akrab & Komunitas (Casual-Energetic)"
    elif formal_hits > casual_hits * 1.3:
        tone_of_voice = "Formal, Rapi & Institusional"
    else:
        tone_of_voice = "Semi-Kasual & Informatif"

    action_cta_pct = round(float(focus_df["has_action_cta"].mean()) * 100.0, 1)
    engage_cta_pct = round(float(focus_df["has_engage_cta"].mean()) * 100.0, 1)
    hook_pct = round(float(focus_df["has_strong_hook"].mean()) * 100.0, 1)
    collab_pct = round(float(focus_df["has_collab_mention"].mean()) * 100.0, 1)
    avg_hashtags = round(float(focus_df["hashtag_count"].mean()), 1)

    # Upload Rhythm & Consistency Gaps
    valid_dts = sorted([d for d in focus_df["posted_at_wib"].dropna().tolist()])
    if len(valid_dts) >= 2:
        gaps_days = [
            max(0.0, (valid_dts[i] - valid_dts[i - 1]).total_seconds() / 86400.0)
            for i in range(1, len(valid_dts))
        ]
        avg_gap_days = round(sum(gaps_days) / len(gaps_days), 1)
        max_gap_days = round(max(gaps_days), 1)
        span_days = max((valid_dts[-1].date() - valid_dts[0].date()).days + 1, 1)
    else:
        avg_gap_days = None
        max_gap_days = None
        span_days = 7

    posts_per_week = round(total_f_posts / max(span_days / 7.0, 1.0), 1)
    span_note = f" dalam {span_days} hari aktif" if len(valid_dts) >= 2 else ""
    if posts_per_week >= 4.0:
        rhythm_label = f"Aktif Tinggi ({posts_per_week} post/minggu{span_note})"
    elif posts_per_week >= 2.0:
        rhythm_label = f"Rutin Terjaga ({posts_per_week} post/minggu{span_note})"
    else:
        rhythm_label = f"Jarang / Sporadis ({posts_per_week} post/minggu{span_note})"

    # Format Mix for Focus Brand
    fmt_mix_rows = []
    for fmt, grp in focus_df.groupby("format"):
        fmt_mix_rows.append({
            "Format": fmt,
            "Jumlah": len(grp),
            "Porsi (%)": round(len(grp) / total_f_posts * 100.0, 1),
            "Median Engagement": round(float(grp["engagement"].median()), 1),
            "Rata-rata Views": round(float(grp["views"].mean()), 1),
        })
    focus_format_df = pd.DataFrame(fmt_mix_rows).sort_values("Jumlah", ascending=False).reset_index(drop=True)
    video_share_pct = round(
        float(focus_df["format"].isin(["REEL", "VIDEO"]).mean()) * 100.0, 1
    )
    best_focus_format = focus_format_df.sort_values("Median Engagement", ascending=False).iloc[0]["Format"]

    # =========================================================================
    # 2. CITRA & TAMPILAN BRANDING DI MEDIA SOSIAL (BRAND IDENTITY & PERCEPTION)
    # =========================================================================
    latest_snap_by_acc: Dict[str, Any] = {}
    for s in sorted(snaps, key=lambda x: getattr(x, "captured_at", datetime.datetime.min), reverse=True):
        ukey = (getattr(s, "username", "") or "").lower()
        if ukey and ukey not in latest_snap_by_acc:
            latest_snap_by_acc[ukey] = s

    bio_audits = []
    for acc_u in focus_accounts:
        snap_obj = latest_snap_by_acc.get(acc_u.lower())
        acc_posts_sub = focus_df[focus_df["brand_name"].str.lower() == acc_u.lower()]
        if snap_obj is not None:
            bio_audits.append(_audit_single_profile_bio(snap_obj, acc_posts_sub))
        elif not acc_u.startswith("#") and " " not in acc_u:
            # Account without captured snapshot yet
            dummy_ns = type("SnapStub", (), {
                "username": acc_u, "platform": acc_posts_sub["platform"].iloc[0] if not acc_posts_sub.empty else "instagram",
                "full_name": acc_u, "bio_text": None, "followers_count": None
            })()
            aud = _audit_single_profile_bio(dummy_ns, acc_posts_sub)
            aud["has_bio_snapshot"] = False
            bio_audits.append(aud)

    # Hashtag Consistency & Local/Category Discovery Check
    focus_tag_counter: Counter = Counter()
    for tl in focus_df["hashtags_list"]:
        for t in (tl or []):
            focus_tag_counter[t.lower()] += 1
    top_focus_tags = [{"hashtag": t, "count": c} for t, c in focus_tag_counter.most_common(6)]

    # Audience Comments & Perception specifically on Focus Posts
    focus_post_ids = {p.id for p in focus_posts}
    focus_comm_rows = [x for x in comment_rows if x[2].id in focus_post_ids]
    focus_aud_comms = [x for x in focus_comm_rows if not x[0].is_brand_reply]
    focus_adm_comms = [x for x in focus_comm_rows if x[0].is_brand_reply]

    f_pos = sum(1 for _, ca, _ in focus_aud_comms if ca and ca.sentiment == "positive")
    f_neg = sum(1 for _, ca, _ in focus_aud_comms if ca and ca.sentiment == "negative")
    f_neu = max(0, len(focus_aud_comms) - f_pos - f_neg)
    f_tot_c = len(focus_aud_comms)
    f_resp_rate = round(min(100.0, (len(focus_adm_comms) / f_tot_c) * 100.0), 1) if f_tot_c > 0 else 0.0

    total_f_likes = int(focus_df["likes"].sum())
    total_f_comm_metric = int(focus_df["comments"].sum())
    comment_to_like_pct = round((total_f_comm_metric / max(total_f_likes, 1)) * 100.0, 2)

    focus_topics_c: Counter = Counter()
    question_or_complaint_samples: List[Dict[str, str]] = []
    for c_obj, ca_obj, p_obj in focus_aud_comms:
        t_lbl = (ca_obj.topic if ca_obj and ca_obj.topic else "Obrolan Umum")
        focus_topics_c[t_lbl] += 1
        sent_lbl = (ca_obj.sentiment if ca_obj and ca_obj.sentiment else "neutral")
        if sent_lbl == "negative" or t_lbl != "Obrolan Umum" or "?" in (c_obj.text_raw or ""):
            if len(question_or_complaint_samples) < 5:
                question_or_complaint_samples.append({
                    "author": f"@{c_obj.author}",
                    "topic": t_lbl,
                    "sentiment": sent_lbl,
                    "text": (c_obj.text_raw or "")[:130],
                })

    # Determine Honest Data-Backed Brand Archetype / Social Persona Summary
    is_two_way = (f_resp_rate >= 25.0) or (comment_to_like_pct >= 4.0 and engage_cta_pct >= 25.0)
    comm_mode_str = "Interaktif Dua Arah" if is_two_way else "Komunikasi Satu Arah / Broadcast"
    if "Event" in dominant_pillar:
        archetype_title = f"Penggerak Komunitas & Event ({comm_mode_str})"
    elif "Promo" in dominant_pillar:
        archetype_title = f"Campaign & Promo Driven ({comm_mode_str})"
    elif "Edukasi" in dominant_pillar:
        archetype_title = f"Edukator & Sumber Informasi ({comm_mode_str})"
    elif "Produk" in dominant_pillar:
        archetype_title = f"Showcase Produk & Kualitas ({comm_mode_str})"
    else:
        archetype_title = f"Storyteller Lifestyle & Vibes ({comm_mode_str})"

    archetype_reason = (
        f"{dominant_pillar_pct}% konten berfokus pada pilar '{dominant_pillar}' dengan gaya bahasa "
        f"{tone_of_voice.lower()}, rasio video/Reels {video_share_pct}%, dan admin response rate {f_resp_rate}%."
    )

    # =========================================================================
    # 3. CELAH KOMPETITOR & SARAN KONTEN KONKRET (ACTIONABLE PLAYBOOK)
    # =========================================================================
    competitor_gaps: List[Dict[str, str]] = []
    comp_winning_tags: List[str] = []
    comp_top_pillar = None
    comp_complaint_samples: List[Dict[str, str]] = []

    if not comp_df.empty:
        # Gap A: Competitor pillars with strong engagement that Focus Brand hasn't tapped or under-uses
        comp_pil_grp = (
            comp_df.groupby("pillar", as_index=False)
            .agg(cnt=("post_id", "count"), med_eng=("engagement", "median"), max_eng=("engagement", "max"))
            .sort_values(["med_eng", "max_eng"], ascending=False)
        )
        comp_top_pillar = comp_pil_grp.iloc[0]["pillar"]
        for _, cpr in comp_pil_grp.iterrows():
            c_pil = cpr["pillar"]
            own_cnt_in_pil = int((focus_df["pillar"] == c_pil).sum())
            if own_cnt_in_pil == 0 and cpr["cnt"] >= 1:
                competitor_gaps.append({
                    "kategori": "Celah Pilar Konten",
                    "temuan": f"Kompetitor aktif memainkan pilar **{c_pil}** ({int(cpr['cnt'])} post, puncak {int(cpr['max_eng']):,} engagement), sedangkan {focus_label} belum memiliki konten di pilar ini (0 post).",
                })

        # Gap B: Discovery / Category / Local Hashtags used by Competitor (excluding competitor brand name)
        comp_names_clean = {re.sub(r"[^a-z0-9]", "", b.lower()) for b in comp_df["brand_name"].unique()}
        comp_tag_eng: Dict[str, List[int]] = {}
        for _, crow in comp_df.iterrows():
            for tg in (crow["hashtags_list"] or []):
                tg_low = tg.lower()
                tg_alnum = re.sub(r"[^a-z0-9]", "", tg_low)
                if any(cn and cn in tg_alnum for cn in comp_names_clean):
                    continue  # Skip competitor's own brand hashtag
                if tg_low not in focus_tag_counter:
                    comp_tag_eng.setdefault(tg, []).append(int(crow["engagement"]))

        if comp_tag_eng:
            ranked_ctags = sorted(
                comp_tag_eng.items(),
                key=lambda kv: (len(kv[1]), sum(kv[1])),
                reverse=True,
            )
            comp_winning_tags = [k for k, _ in ranked_ctags[:4]]
            competitor_gaps.append({
                "kategori": "Celah Hashtag Jangkauan Lokal / Kategori",
                "temuan": f"Kompetitor menjangkau audiens baru lewat hashtag **{', '.join(comp_winning_tags)}** yang belum dipakai sama sekali oleh {focus_label}.",
            })

        # Gap C: Collaboration / Tagging leverage
        comp_collab_pct = round(float(comp_df["has_collab_mention"].mean()) * 100.0, 1)
        if comp_collab_pct > collab_pct + 15.0:
            competitor_gaps.append({
                "kategori": "Strategi Kolaborasi & Mention",
                "temuan": f"**{comp_collab_pct}%** postingan kompetitor me-mention partner/guest/komunitas (vs **{collab_pct}%** di {focus_label}) untuk memperluas distribusi organik.",
            })

        # Gap D: Competitor audience complaints / questions (POV Peluang Bisnis)
        comp_post_ids = {p.id for p in comp_posts}
        for c_obj, ca_obj, p_obj in comment_rows:
            if p_obj.id in comp_post_ids and not c_obj.is_brand_reply:
                if ca_obj and (ca_obj.sentiment == "negative" or (ca_obj.topic and ca_obj.topic != "Obrolan Umum")):
                    if len(comp_complaint_samples) < 3:
                        comp_complaint_samples.append({
                            "brand": f"@{p_obj.brand_name}",
                            "topic": ca_obj.topic or "Keluhan/Pertanyaan",
                            "text": (c_obj.text_raw or "")[:110],
                        })
        if comp_complaint_samples:
            ex_cc = comp_complaint_samples[0]
            competitor_gaps.append({
                "kategori": "Celah dari Komentar Audiens Kompetitor",
                "temuan": f"Audiens di {ex_cc['brand']} menyoroti topik **{ex_cc['topic']}** (*\"{ex_cc['text']}\"*). Ini bisa dijawab langsung lewat konten keunggulan {focus_label}.",
            })

    # Determine Best Day & Best Hour WIB for Scheduling Concrete Recommendations
    bt_df = analytics.get("best_time_df", pd.DataFrame())
    bd_df = analytics.get("best_day_df", pd.DataFrame())
    best_hour_lbl = "18:00–20:00 WIB"
    if not bt_df.empty:
        col_h = "Median Engagement" if "Median Engagement" in bt_df.columns else "Rata-rata Engagement"
        top_h_row = bt_df.sort_values(col_h, ascending=False).iloc[0]
        best_hour_lbl = f"Pukul {int(top_h_row['Jam (WIB)']):02d}:00 WIB (median {top_h_row[col_h]} eng)"
    best_day_lbl = "Akhir Pekan / Hari Aktif"
    if not bd_df.empty:
        col_d = "Median Engagement" if "Median Engagement" in bd_df.columns else "Rata-rata Engagement"
        top_d_row = bd_df.sort_values(col_d, ascending=False).iloc[0]
        best_day_lbl = f"Hari {top_d_row['Hari']}"

    recommendations: List[Dict[str, str]] = []

    # REC 1: Scale-up proven winning pillar & format
    top_focus_post = focus_df.sort_values("engagement", ascending=False).iloc[0]
    top_snip = (top_focus_post["first_line"] or top_focus_post["caption"] or "konten unggulan")[:65]
    recommendations.append({
        "prioritas": "1 · Gandakan Formula Juara",
        "judul": f"Seri Konten '{best_eng_pillar}' dalam Format {best_focus_format}",
        "alasan_data": (
            f"Pilar **{best_eng_pillar}** mencetak median engagement tertinggi (**{best_eng_pillar_med}**/post), "
            f"dengan bukti nyata post puncak meraih **{int(top_focus_post['engagement']):,} engagement** (*\"{top_snip}\"*)."
        ),
        "eksekusi": (
            f"Buat konten lanjutan bertema **{best_eng_pillar}** menggunakan format **{best_focus_format}**. "
            f"Buka 3 detik/baris pertama dengan hook momentum atau angka spesifik, lalu tutup dengan pertanyaan singkat agar penonton ikut berkomentar."
        ),
        "waktu_tayang": f"{best_day_lbl} · {best_hour_lbl}",
    })

    # REC 2: Balance missing commercial / product / proof pillar
    priority_missing = [
        p for p in ["Produk, Menu & Showcase", "Testimoni, Bukti Sosial & Kolaborasi", "Promo & Penawaran", "Edukasi, Tips & Informasi"]
        if p in missing_pillars
    ]
    if priority_missing or dominant_pillar_pct >= 65.0:
        target_fill_pillar = priority_missing[0] if priority_missing else (
            "Produk, Menu & Showcase" if dominant_pillar != "Produk, Menu & Showcase" else "Testimoni, Bukti Sosial & Kolaborasi"
        )
        recommendations.append({
            "prioritas": "2 · Seimbangkan Porsi Konten",
            "judul": f"Isi Kekosongan Pilar '{target_fill_pillar}' (Jembatan Konversi)",
            "alasan_data": (
                f"Saat ini **{dominant_pillar_pct}%** konten menumpuk di **{dominant_pillar}**, sementara pilar **{target_fill_pillar}** "
                + ("masih **0 post** pada periode ini." if target_fill_pillar in missing_pillars else "porsinya masih sangat kecil.")
            ),
            "eksekusi": (
                f"Hubungkan audiens dari konten *{dominant_pillar}* ke nilai jual utama lewat 1–2 post **{target_fill_pillar}** per minggu "
                f"(misal: highlight produk/menu paling dicari, behind-the-scenes kualitas, atau testimoni nyata pengunjung/peserta) + sertakan CTA konversi jelas (WA / link bio / lokasi)."
            ),
            "waktu_tayang": f"{best_day_lbl} · {best_hour_lbl}",
        })

    # REC 3: Answer Real Audience Questions / Keywords / Complaints
    kw_df = analytics.get("top_keywords_df", pd.DataFrame())
    top_kws = [str(r["Kata Kunci"]) for _, r in kw_df.head(4).iterrows()] if not kw_df.empty else []
    if question_or_complaint_samples or top_kws:
        if question_or_complaint_samples:
            q_ex = question_or_complaint_samples[0]
            alasan_aud = (
                f"Ditemukan komentar audiens bertopik **{q_ex['topic']}** dari `{q_ex['author']}`: *\"{q_ex['text']}\"*."
            )
            fokus_topik = q_ex["topic"]
        else:
            alasan_aud = f"Kata yang paling sering diulang audiens di kolom komentar adalah: **{', '.join(top_kws)}**."
            fokus_topik = f"kata kunci '{top_kws[0]}'"

        recommendations.append({
            "prioritas": "3 · Konten dari Suara Audiens",
            "judul": f"Konten Jawaban Langsung / Sorotan '{fokus_topik}'",
            "alasan_data": alasan_aud,
            "eksekusi": (
                f"Angkat pertanyaan/kata kunci asli komentar tersebut menjadi hook visual di awal konten "
                f"(contoh: tampilkan cuplikan pertanyaan audiens lalu jawab tuntas dalam 30–45 detik atau carousel ringkas)."
            ),
            "waktu_tayang": best_hour_lbl,
        })

    # REC 4: Competitor Gap Counter-Move (if competitor exists)
    if competitor_gaps:
        tag_advice = (
            f" Tambahkan hashtag penemuan **{', '.join(comp_winning_tags[:3])}** dan kolaborasi mention (`@partner` / komunitas lokal)."
            if comp_winning_tags
            else ""
        )
        recommendations.append({
            "prioritas": "4 · Rebut Celah Kompetitor",
            "judul": "Perluas Jangkauan Non-Followers & Tangkap Audiens Kompetitor",
            "alasan_data": competitor_gaps[0]["temuan"],
            "eksekusi": (
                "Jangan hanya menjangkau followers lama: buat konten discovery yang ramah orang baru (pengenalan pengalaman utama brand dalam 1x lihat)."
                + tag_advice
            ),
            "waktu_tayang": f"{best_day_lbl} · {best_hour_lbl}",
        })

    # REC 5: Engagement & Bio Conversion Hygiene (if response rate / CTA / bio is weak)
    hygiene_reasons = []
    hygiene_actions = []
    if f_tot_c > 0 and f_resp_rate < 25.0:
        hygiene_reasons.append(f"Admin Response Rate baru **{f_resp_rate}%** dari {f_tot_c} komentar publik")
        hygiene_actions.append("balas komentar yang masuk (terutama 1 jam pertama setelah upload) untuk melipatgandakan sinyal algoritma")
    if engage_cta_pct < 25.0:
        hygiene_reasons.append(f"hanya **{engage_cta_pct}%** caption yang memancing pertanyaan/diskusi")
        hygiene_actions.append("akhiri caption dengan CTA pertanyaan pilihan (misal: 'Tim datang pagi atau malam nih?')")
    if bio_audits and bio_audits[0]["completeness_score"] < 80:
        missing_bio_items = [c["elemen"] for c in bio_audits[0]["checks"] if c["status"] != "Ada" and c["status"] != "Lengkap"]
        if missing_bio_items:
            hygiene_reasons.append(f"elemen Bio belum lengkap ({', '.join(missing_bio_items[:2])})")
            hygiene_actions.append(f"lengkapi **{', '.join(missing_bio_items[:2])}** pada profil bio")

    if hygiene_reasons:
        recommendations.append({
            "prioritas": f"{len(recommendations) + 1} · Optimasi Interaksi & Konversi Profil",
            "judul": "Naikkan Rasio Diskusi Komentar & Konversi Pengunjung Profil",
            "alasan_data": "; ".join(hygiene_reasons).capitalize() + ".",
            "eksekusi": "Segera " + ", serta ".join(hygiene_actions) + ".",
            "waktu_tayang": "Berlaku pada setiap upload berikutnya",
        })

    return {
        "has_data": True,
        "focus_label": focus_label,
        "focus_accounts": [f"@{a}" if not a.startswith("#") and " " not in a else a for a in focus_accounts],
        "domain_label": domain_label,
        "archetype": {
            "title": archetype_title,
            "reason": archetype_reason,
        },
        "content_strategy": {
            "total_posts": total_f_posts,
            "dominant_pillar": dominant_pillar,
            "dominant_pillar_pct": dominant_pillar_pct,
            "best_engagement_pillar": best_eng_pillar,
            "best_engagement_pillar_median": best_eng_pillar_med,
            "missing_pillars": missing_pillars,
            "pillar_df": pillar_df,
            "format_df": focus_format_df,
            "video_share_pct": video_share_pct,
            "best_format": best_focus_format,
            "rhythm_label": rhythm_label,
            "posts_per_week": posts_per_week,
            "avg_gap_days": avg_gap_days,
            "max_gap_days": max_gap_days,
            "avg_words": avg_words,
            "caption_length_style": caption_length_style,
            "tone_of_voice": tone_of_voice,
            "avg_emojis": avg_emojis,
            "avg_hashtags": avg_hashtags,
            "hook_pct": hook_pct,
            "action_cta_pct": action_cta_pct,
            "engage_cta_pct": engage_cta_pct,
            "collab_pct": collab_pct,
        },
        "brand_identity": {
            "bio_audits": bio_audits,
            "top_hashtags": top_focus_tags,
            "audience_perception": {
                "total_comments": f_tot_c,
                "positive_pct": round(f_pos / max(f_tot_c, 1) * 100.0, 1) if f_tot_c > 0 else 0.0,
                "neutral_pct": round(f_neu / max(f_tot_c, 1) * 100.0, 1) if f_tot_c > 0 else 0.0,
                "negative_pct": round(f_neg / max(f_tot_c, 1) * 100.0, 1) if f_tot_c > 0 else 0.0,
                "admin_response_rate": f_resp_rate,
                "comment_to_like_pct": comment_to_like_pct,
                "top_topics": [{"topic": k, "count": v} for k, v in focus_topics_c.most_common(5)],
                "sample_questions_or_complaints": question_or_complaint_samples,
            },
        },
        "competitor_gaps": competitor_gaps,
        "recommendations": recommendations,
    }


_LEAD_INTENT_RE = re.compile(
    r"(\?|\b(?:berapa|harga|price|pricelist|lokasi|alamat|dimana|di\s*mana|jam\s*buka|open|"
    r"daftar|registrasi|order|pesan|beli|stok|ready|menu|katalog| cabang|reservasi|booking|cp|wa|link)\b)",
    re.IGNORECASE,
)


def compute_overview_deep_insights(
    posts: List[Any],
    posts_df: pd.DataFrame,
    comment_rows: List[Any],
) -> Dict[str, Any]:
    """
    Computes deep, decision-ready Overview widgets purely from real DB posts & comments:
    1. Side-by-side Content Pillar benchmark (Brand vs Kompetitor)
    2. Content Formula multipliers (CTA Diskusi, Kolaborasi @mention, Panjang Caption)
    3. Video Duration buckets & Top Audio/Sound (when captured) + Multi-platform breakdown
    4. Unanswered Leads / Priority Comments inbox + Admin Reply SLA (hours)
    5. Top Commenters (Superfans) + Brand-Competitor Audience Overlap
    """
    if posts_df.empty:
        return {
            "pillar_comparison_df": pd.DataFrame(),
            "content_formula_df": pd.DataFrame(),
            "duration_insights_df": pd.DataFrame(),
            "top_audio_df": pd.DataFrame(),
            "platform_breakdown_df": pd.DataFrame(),
            "unanswered_leads_df": pd.DataFrame(),
            "response_sla": {
                "unanswered_actionable_count": 0,
                "unanswered_own_count": 0,
                "avg_reply_hours": None,
                "replied_posts_count": 0,
                "posts_with_comments_count": 0,
            },
            "superfans_df": pd.DataFrame(),
            "audience_overlap_df": pd.DataFrame(),
        }

    # 1. Content Pillar Comparison (Brand Sendiri vs Kompetitor)
    pil_rows = []
    group_totals = posts_df.groupby("Tipe")["post_id"].count().to_dict()
    for (tipe, pil), grp in posts_df.groupby(["Tipe", "Pilar"]):
        denom = max(int(group_totals.get(tipe, len(grp))), 1)
        pil_rows.append({
            "Tipe": tipe,
            "Content Pillar": pil,
            "Jumlah Post": len(grp),
            "Porsi (%)": round(len(grp) / denom * 100.0, 1),
            "Median Engagement": round(float(grp["Engagement"].median()), 1),
            "Rata-rata Komentar": round(float(grp["Komentar"].mean()), 1),
        })
    pillar_comparison_df = (
        pd.DataFrame(pil_rows)
        .sort_values(["Tipe", "Jumlah Post", "Median Engagement"], ascending=[True, False, False])
        .reset_index(drop=True)
        if pil_rows else pd.DataFrame()
    )

    # 2. Content Formula Multipliers (CTA Diskusi, Kolaborasi, Panjang Caption)
    work_df = posts_df.copy()
    clean_caps = work_df["Caption"].fillna("").apply(
        lambda c: "" if str(c).strip().startswith("(Postingan tanpa caption") else str(c).strip()
    )
    work_df["_has_cta_q"] = clean_caps.apply(lambda c: bool(_CTA_ENGAGE_RE.search(c)))
    work_df["_word_cnt"] = clean_caps.apply(lambda c: len([w for w in re.split(r"\s+", c) if w]))
    post_mentions_map = {p.id: bool(isinstance(p.mentions, list) and len(p.mentions) > 0) for p in posts}
    work_df["_has_collab"] = work_df["id"].map(lambda pid: post_mentions_map.get(pid, False))

    def _len_bucket(wc: int) -> str:
        if wc < 18:
            return "Singkat (<18 kata)"
        if wc <= 55:
            return "Medium (18–55 kata)"
        return "Panjang (>55 kata)"

    work_df["_len_bucket"] = work_df["_word_cnt"].apply(_len_bucket)

    formula_rows = []
    for flag_val, lbl in [(True, "Pakai CTA Tanya/Diskusi"), (False, "Tanpa CTA Diskusi")]:
        sub = work_df[work_df["_has_cta_q"] == flag_val]
        if not sub.empty:
            formula_rows.append({
                "Faktor Konten": "CTA Diskusi",
                "Kategori": lbl,
                "Jumlah Post": len(sub),
                "Median Engagement": round(float(sub["Engagement"].median()), 1),
                "Rata-rata Komentar": round(float(sub["Komentar"].mean()), 1),
            })

    for flag_val, lbl in [(True, "Kolaborasi (@mention)"), (False, "Post Mandiri")]:
        sub = work_df[work_df["_has_collab"] == flag_val]
        if not sub.empty:
            formula_rows.append({
                "Faktor Konten": "Kolaborasi",
                "Kategori": lbl,
                "Jumlah Post": len(sub),
                "Median Engagement": round(float(sub["Engagement"].median()), 1),
                "Rata-rata Komentar": round(float(sub["Komentar"].mean()), 1),
            })

    for b_lbl in ["Singkat (<18 kata)", "Medium (18–55 kata)", "Panjang (>55 kata)"]:
        sub = work_df[work_df["_len_bucket"] == b_lbl]
        if not sub.empty:
            formula_rows.append({
                "Faktor Konten": "Panjang Caption",
                "Kategori": b_lbl,
                "Jumlah Post": len(sub),
                "Median Engagement": round(float(sub["Engagement"].median()), 1),
                "Rata-rata Komentar": round(float(sub["Komentar"].mean()), 1),
            })

    content_formula_df = pd.DataFrame(formula_rows)

    # 3. Video Duration Insights, Top Audio, & Platform Breakdown
    dur_rows = []
    if "Durasi (dtk)" in work_df.columns:
        valid_dur = work_df[pd.to_numeric(work_df["Durasi (dtk)"], errors="coerce") > 0].copy()
        if not valid_dur.empty:
            valid_dur["_dur_num"] = pd.to_numeric(valid_dur["Durasi (dtk)"], errors="coerce")

            def _dur_bucket(d: float) -> str:
                if d <= 15:
                    return "<= 15 detik (Singkat)"
                if d <= 45:
                    return "16–45 detik (Menengah)"
                if d <= 90:
                    return "46–90 detik (Storytelling)"
                return "> 90 detik (Panjang)"

            valid_dur["_dbucket"] = valid_dur["_dur_num"].apply(_dur_bucket)
            for db_lbl in ["<= 15 detik (Singkat)", "16–45 detik (Menengah)", "46–90 detik (Storytelling)", "> 90 detik (Panjang)"]:
                sub_d = valid_dur[valid_dur["_dbucket"] == db_lbl]
                if not sub_d.empty:
                    dur_rows.append({
                        "Rentang Durasi": db_lbl,
                        "Jumlah Video": len(sub_d),
                        "Median Engagement": round(float(sub_d["Engagement"].median()), 1),
                        "Median Views": round(float(sub_d["Views Reel"].median()), 1),
                    })
    duration_insights_df = pd.DataFrame(dur_rows)

    audio_rows = []
    if "Audio" in work_df.columns:
        aud_valid = work_df[work_df["Audio"].notna() & (work_df["Audio"].astype(str).str.strip() != "")]
        if not aud_valid.empty:
            for a_name, grp_a in aud_valid.groupby("Audio"):
                audio_rows.append({
                    "Audio / Musik": str(a_name),
                    "Jumlah Konten": len(grp_a),
                    "Total Views": int(grp_a["Views Reel"].sum()),
                    "Median Engagement": round(float(grp_a["Engagement"].median()), 1),
                })
    top_audio_df = (
        pd.DataFrame(audio_rows).sort_values(["Jumlah Konten", "Median Engagement"], ascending=[False, False]).head(10).reset_index(drop=True)
        if audio_rows else pd.DataFrame()
    )

    plat_rows = []
    for pl, grp_p in work_df.groupby("platform"):
        saves_shares = int(grp_p["Saves"].sum() + grp_p["Shares"].sum()) if ("Saves" in grp_p.columns and "Shares" in grp_p.columns) else 0
        plat_rows.append({
            "Platform": str(pl).upper() if str(pl).lower() == "onm" else str(pl).capitalize(),
            "Jumlah Konten": len(grp_p),
            "Total Engagement": int(grp_p["Engagement"].sum()),
            "Median Engagement": round(float(grp_p["Engagement"].median()), 1),
            "Total Views": int(grp_p["Views Reel"].sum()),
            "Saves + Shares": saves_shares,
        })
    platform_breakdown_df = pd.DataFrame(plat_rows).sort_values("Total Engagement", ascending=False).reset_index(drop=True)

    # 4. Unanswered Leads / Priority Comments & Admin Response Turnaround (SLA)
    post_link_map = dict(zip(work_df["id"], work_df["Link"]))
    post_acc_map = dict(zip(work_df["id"], work_df["Akun"]))
    post_tipe_map = dict(zip(work_df["id"], work_df["Tipe"]))

    comms_by_pid: Dict[int, List[Tuple[Any, Any, Any]]] = {}
    for c_obj, ca_obj, p_obj in comment_rows:
        comms_by_pid.setdefault(p_obj.id, []).append((c_obj, ca_obj, p_obj))

    reply_deltas_hours: List[float] = []
    unanswered_items: List[Dict[str, Any]] = []
    replied_posts_cnt = 0
    posts_with_aud_comms_cnt = 0

    for pid, c_list in comms_by_pid.items():
        aud_c = [(c, ca, p) for c, ca, p in c_list if not c.is_brand_reply]
        adm_c = [(c, ca, p) for c, ca, p in c_list if c.is_brand_reply]
        if not aud_c:
            continue
        posts_with_aud_comms_cnt += 1
        if adm_c:
            replied_posts_cnt += 1

        adm_dts = sorted([c.commented_at for c, _, _ in adm_c if c.commented_at])
        latest_adm_dt = adm_dts[-1] if adm_dts else None

        # Estimate reply turnaround when valid timestamps exist
        aud_dts = sorted([c.commented_at for c, _, _ in aud_c if c.commented_at])
        if adm_dts and aud_dts:
            earliest_aud = aud_dts[0]
            first_adm_after = next((ad for ad in adm_dts if ad >= earliest_aud), None)
            if first_adm_after:
                diff_h = (first_adm_after - earliest_aud).total_seconds() / 3600.0
                if 0.0 < diff_h <= 720.0:
                    reply_deltas_hours.append(diff_h)

        # Detect unanswered actionable comments on this post
        for c_obj, ca_obj, p_obj in aud_c:
            is_answered = bool(
                adm_c and (
                    latest_adm_dt is None
                    or (c_obj.commented_at and latest_adm_dt >= c_obj.commented_at)
                )
            )
            if is_answered:
                continue

            txt = (c_obj.text_raw or "").strip()
            sent_l = (ca_obj.sentiment if ca_obj and ca_obj.sentiment else "neutral")
            top_l = (ca_obj.topic if ca_obj and ca_obj.topic else "Obrolan Umum")
            has_lead_signal = bool(_LEAD_INTENT_RE.search(txt))
            is_actionable = (
                sent_l == "negative"
                or has_lead_signal
                or any(kw in top_l.lower() for kw in ("harga", "keluhan", "risiko", "tanya", "pertanyaan", "stok", "lokasi"))
            )
            if not is_actionable:
                continue

            tipe_lbl = post_tipe_map.get(pid, "Brand Sendiri" if p_obj.brand_type == "own" else "Kompetitor")
            if sent_l == "negative":
                prio_tag = "Keluhan Belum Dibalas" if tipe_lbl == "Brand Sendiri" else "Keluhan di Kompetitor"
                prio_rank = 0 if tipe_lbl == "Brand Sendiri" else 2
            else:
                prio_tag = "Prospek / Tanya Belum Dibalas" if tipe_lbl == "Brand Sendiri" else "Prospek di Kompetitor"
                prio_rank = 1 if tipe_lbl == "Brand Sendiri" else 3

            dt_c_wib = (c_obj.commented_at + datetime.timedelta(hours=7)).strftime("%Y-%m-%d %H:%M") if c_obj.commented_at else "-"
            unanswered_items.append({
                "_rank": prio_rank,
                "_ts": c_obj.commented_at.timestamp() if c_obj.commented_at else 0.0,
                "Prioritas": prio_tag,
                "Akun Post": post_acc_map.get(pid, f"@{p_obj.brand_name}"),
                "Tipe Akun": tipe_lbl,
                "Penulis": f"@{c_obj.author}",
                "Topik": top_l,
                "Sentimen": sent_l.capitalize(),
                "Komentar": txt[:140],
                "Waktu (WIB)": dt_c_wib,
                "Link": c_obj.comment_url or post_link_map.get(pid) or p_obj.post_url,
            })

    unanswered_sorted = sorted(unanswered_items, key=lambda x: (x["_rank"], -x["_ts"]))
    unanswered_own_cnt = sum(1 for x in unanswered_sorted if x["Tipe Akun"] == "Brand Sendiri")
    unanswered_leads_df = (
        pd.DataFrame(unanswered_sorted).drop(columns=["_rank", "_ts"]).head(20)
        if unanswered_sorted else pd.DataFrame()
    )
    avg_reply_hours = round(sum(reply_deltas_hours) / len(reply_deltas_hours), 1) if reply_deltas_hours else None

    # 5. Superfans (Top Active Audience Commenters) & Audience Overlap
    author_stats: Dict[str, Dict[str, Any]] = {}
    for c_obj, ca_obj, p_obj in comment_rows:
        if c_obj.is_brand_reply:
            continue
        au_raw = (c_obj.author or "").strip().lstrip("@")
        if not au_raw:
            continue
        au_key = au_raw.lower()
        st_a = author_stats.setdefault(au_key, {
            "display": f"@{au_raw}",
            "total": 0,
            "posts": set(),
            "own_cnt": 0,
            "comp_cnt": 0,
            "sent": Counter(),
            "targets": set(),
        })
        st_a["total"] += 1
        st_a["posts"].add(p_obj.id)
        if p_obj.brand_type == "own":
            st_a["own_cnt"] += 1
        else:
            st_a["comp_cnt"] += 1
        s_lbl = (ca_obj.sentiment if ca_obj and ca_obj.sentiment else "neutral").capitalize()
        st_a["sent"][s_lbl] += 1
        st_a["targets"].add(f"@{p_obj.brand_name}" if not p_obj.brand_name.startswith("#") else p_obj.brand_name)

    sf_rows = []
    overlap_rows = []
    for _, st_a in sorted(author_stats.items(), key=lambda kv: (kv[1]["total"], len(kv[1]["posts"])), reverse=True):
        dom_sent = st_a["sent"].most_common(1)[0][0] if st_a["sent"] else "Neutral"
        sf_rows.append({
            "Akun Audiens": st_a["display"],
            "Total Komen": st_a["total"],
            "Post Dikomentari": len(st_a["posts"]),
            "Interaksi Di": ", ".join(sorted(st_a["targets"])[:3]),
            "Sentimen Dominan": dom_sent,
        })
        if st_a["own_cnt"] > 0 and st_a["comp_cnt"] > 0:
            overlap_rows.append({
                "Akun Audiens": st_a["display"],
                "Komen di Brand Kita": st_a["own_cnt"],
                "Komen di Kompetitor": st_a["comp_cnt"],
                "Total Interaksi": st_a["total"],
            })

    superfans_df = pd.DataFrame(sf_rows[:12]) if sf_rows else pd.DataFrame()
    audience_overlap_df = pd.DataFrame(overlap_rows[:12]) if overlap_rows else pd.DataFrame()

    return {
        "pillar_comparison_df": pillar_comparison_df,
        "content_formula_df": content_formula_df,
        "duration_insights_df": duration_insights_df,
        "top_audio_df": top_audio_df,
        "platform_breakdown_df": platform_breakdown_df,
        "unanswered_leads_df": unanswered_leads_df,
        "response_sla": {
            "unanswered_actionable_count": len(unanswered_sorted),
            "unanswered_own_count": unanswered_own_cnt,
            "avg_reply_hours": avg_reply_hours,
            "replied_posts_count": replied_posts_cnt,
            "posts_with_comments_count": posts_with_aud_comms_cnt,
        },
        "superfans_df": superfans_df,
        "audience_overlap_df": audience_overlap_df,
    }

