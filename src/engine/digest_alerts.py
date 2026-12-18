"""
Weekly WhatsApp Digest Builder & Crisis / Viral Breakout Alert Engine.
Designed for SME / UMKM / Cafe owners who need concise weekly actionable updates via WhatsApp
without logging into complex dashboards.
Strict Zero-Dummy Policy: builds summaries & alerts strictly from real computed workspace analytics.
"""

import os
import re
import urllib.parse
from typing import Any, Dict, List, Optional

import httpx
import pandas as pd

from src.config import ALERT_WEBHOOK_URL, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID


def _clean_wa_digits(raw_wa: str) -> str:
    digits = re.sub(r"\D", "", raw_wa or "")
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    return digits


def build_whatsapp_share_url(message_text: str, phone_number: str = "") -> str:
    """Encodes a digest/alert text into a ready-to-click https://wa.me/ URL."""
    encoded = urllib.parse.quote(message_text or "")
    digits = _clean_wa_digits(phone_number)
    if digits:
        return f"https://wa.me/{digits}?text={encoded}"
    return f"https://wa.me/?text={encoded}"


def detect_viral_and_crisis_alerts(
    analytics: Dict[str, Any],
    viral_multiplier_threshold: float = 3.0,
    negative_pct_threshold: float = 35.0,
) -> List[Dict[str, Any]]:
    """
    Scans real workspace analytics for actionable alert conditions:
    1. Viral Competitor Breakout (>= 3x median engagement) or Own Viral Spike
    2. Negative Sentiment Crisis (>= 35% negative with >= 5 audience comments)
    3. Unanswered Hot Leads / Customer Complaints waiting for Admin Reply
    4. Low Google Maps Rating Reviews (<= 3.0 stars)
    """
    if not analytics or not analytics.get("has_data"):
        return []

    alerts: List[Dict[str, Any]] = []

    # 1. Viral Breakout Alerts (from anomalies + posts_df if competitor)
    anomalies = analytics.get("anomalies") or []
    posts_df = analytics.get("top_posts_df")
    account_type_map: Dict[str, str] = {}
    if isinstance(posts_df, pd.DataFrame) and not posts_df.empty and "Akun" in posts_df.columns and "Tipe" in posts_df.columns:
        for _, pr in posts_df.iterrows():
            account_type_map[str(pr["Akun"]).lower()] = str(pr["Tipe"])

    for an in anomalies:
        mult = float(an.get("Multiplier") or 0.0)
        if mult >= viral_multiplier_threshold:
            acc = str(an.get("Akun") or "-")
            is_comp = account_type_map.get(acc.lower(), "") == "Kompetitor"
            alerts.append({
                "type": "VIRAL_COMPETITOR" if is_comp else "VIRAL_BREAKOUT",
                "severity": "HIGH",
                "title": (
                    f"Post Kompetitor Viral ({mult}x Median): {acc}"
                    if is_comp else f"Lonjakan Konten Breakout ({mult}x Median): {acc}"
                ),
                "detail": (
                    f"{acc} ({an.get('Format', '-')}, {an.get('Tanggal', '-')}) meraih "
                    f"{int(an.get('Engagement', 0) or 0):,} engagement — \"{str(an.get('Caption', ''))[:90]}\""
                ),
                "link": an.get("Link") or "",
            })

    # 2. Negative Sentiment Surge / Crisis
    sent = analytics.get("sentiment_counts") or {}
    tot_sent = int(sent.get("positive", 0) or 0) + int(sent.get("neutral", 0) or 0) + int(sent.get("negative", 0) or 0)
    neg_cnt = int(sent.get("negative", 0) or 0)
    if tot_sent >= 5:
        neg_pct = round((neg_cnt / tot_sent) * 100.0, 1)
        if neg_pct >= negative_pct_threshold:
            sample_neg = ""
            for nc in (analytics.get("notable_comments") or []):
                if str(nc.get("Sentimen", "")).lower() == "negative":
                    sample_neg = f" Contoh: \"{str(nc.get('Komentar', ''))[:85]}\""
                    break
            alerts.append({
                "type": "SENTIMENT_CRISIS",
                "severity": "HIGH",
                "title": f"Lonjakan Komentar Negatif ({neg_pct}% dari {tot_sent} komen)",
                "detail": f"Terdapat {neg_cnt} komentar/ulasan bernada negatif.{sample_neg}",
                "link": "",
            })

    # 3. Unanswered Customer Leads & Complaints
    ov_ins = analytics.get("overview_insights") or {}
    sla = ov_ins.get("response_sla") or {}
    unans_own = int(sla.get("unanswered_own_count", 0) or 0)
    unans_act = int(sla.get("unanswered_actionable_count", 0) or 0)
    if unans_own > 0 or unans_act > 0:
        cnt_show = unans_own if unans_own > 0 else unans_act
        alerts.append({
            "type": "UNANSWERED_LEADS",
            "severity": "MEDIUM",
            "title": f"{cnt_show} Komentar / Tanya Pelanggan Belum Dibalas Admin",
            "detail": (
                f"Segera respons komentar ber-intent tanya harga/lokasi atau keluhan agar tidak kehilangan konversi."
            ),
            "link": "",
        })

    # 4. Low Google Maps Rating Alert
    gm = analytics.get("gmaps_summary") or {}
    if gm.get("has_data"):
        low_reviews = gm.get("low_rating_samples") or []
        if low_reviews:
            lr0 = low_reviews[0]
            alerts.append({
                "type": "LOW_GMAPS_RATING",
                "severity": "MEDIUM",
                "title": f"{len(low_reviews)} Ulasan Google Maps Bintang <= 3 Terdeteksi",
                "detail": (
                    f"{lr0.get('place', '-')} ({lr0.get('rating', '-')}/5 oleh {lr0.get('author', '-')}) — "
                    f"\"{str(lr0.get('text', ''))[:90]}\""
                ),
                "link": lr0.get("url") or "",
            })

    return alerts


def build_weekly_wa_digest(
    analytics: Dict[str, Any],
    workspace_name: str,
    period_label: str = "7 Hari Terakhir",
    client_wa: str = "",
    sender_brand: str = "Nalarys",
) -> Dict[str, Any]:
    """
    Builds a crisp, UMKM-friendly Weekly WhatsApp Digest strictly from real computed workspace analytics:
    - Real KPI snapshot (posts, median engagement, ER, sentiment split)
    - Top 3 customer discussion topics / keywords / Google Maps highlights
    - Viral / crisis / unanswered lead alerts
    - 1 concrete action suggestion for the upcoming week
    """
    if not analytics or not analytics.get("has_data"):
        msg = (
            f"*[Ringkasan Mingguan - {workspace_name}]*\n"
            f"Periode: {period_label}\n\n"
            "Belum ada data postingan, komentar, atau ulasan Google Maps yang masuk pada periode ini.\n"
            "Silakan jalankan *Tarik Ulang Data* atau *Auto-Scheduler* terlebih dahulu agar laporan terisi data asli."
        )
        return {
            "has_data": False,
            "text": msg,
            "whatsapp_url": build_whatsapp_share_url(msg, client_wa),
            "top_3_topics": [],
            "alerts": [],
            "action_suggestion": "Tarik batch data awal melalui Manage Objects / Tarik Ulang Data.",
        }

    k = analytics.get("kpis") or {}
    sent = analytics.get("sentiment_counts") or {}
    tot_s = int(sent.get("positive", 0) or 0) + int(sent.get("neutral", 0) or 0) + int(sent.get("negative", 0) or 0)
    pos_pct = round((int(sent.get("positive", 0) or 0) / tot_s) * 100.0, 1) if tot_s > 0 else None
    neg_pct = round((int(sent.get("negative", 0) or 0) / tot_s) * 100.0, 1) if tot_s > 0 else None

    er_val = k.get("avg_engagement_rate")
    er_str = f"{er_val}%" if er_val is not None and not pd.isna(er_val) else "N/A"
    med_eng = k.get("median_engagement", 0)

    # Extract Top 3 customer discussion points (topics + dominant comment keywords)
    top_3_topics: List[str] = []
    topic_df = analytics.get("topic_counts_df")
    kw_df = analytics.get("top_keywords_df")
    if isinstance(topic_df, pd.DataFrame) and not topic_df.empty:
        for _, tr in topic_df.head(3).iterrows():
            t_name = str(tr.get("Topik") or "").strip()
            t_cnt = int(tr.get("Jumlah") or 0)
            if t_name and t_name.lower() != "general":
                top_3_topics.append(f"Topik *{t_name}* ({t_cnt} bahasan)")
    if len(top_3_topics) < 3 and isinstance(kw_df, pd.DataFrame) and not kw_df.empty:
        for _, kr in kw_df.head(6).iterrows():
            w = str(kr.get("Kata Kunci") or "").strip()
            w_cnt = int(kr.get("Total") or 0)
            label = f"Kata kunci *\"{w}\"* ({w_cnt}x disebut audiens)"
            if w and not any(w.lower() in x.lower() for x in top_3_topics):
                top_3_topics.append(label)
            if len(top_3_topics) >= 3:
                break

    # Add 1 notable customer voice quote if still short
    notable = analytics.get("notable_comments") or []
    if len(top_3_topics) < 3 and notable:
        for nc in notable:
            snippet = str(nc.get("Komentar") or "").strip()[:75]
            if snippet:
                top_3_topics.append(f"Suara pelanggan ({nc.get('Sentimen', 'neutral')}): _\"{snippet}\"_")
            if len(top_3_topics) >= 3:
                break

    # Alerts
    alerts = detect_viral_and_crisis_alerts(analytics)

    # Google Maps highlight (if present)
    gm = analytics.get("gmaps_summary") or {}
    gm_line = ""
    if gm.get("has_data"):
        gk = gm.get("kpis") or {}
        avg_r = gk.get("avg_rating")
        tot_r = int(gk.get("total_reviews", 0) or 0)
        low_cnt = int(gk.get("low_rating_count", 0) or 0)
        gm_line = (
            f"Google Maps: Rating rata-rata *{avg_r if avg_r is not None else 'N/A'}/5* "
            f"dari {tot_r} ulasan" + (f" (*{low_cnt}* ulasan bintang <=3)" if low_cnt else " (aman)")
        )

    # 1 Concrete Action Suggestion
    action_suggestion = ""
    bi = analytics.get("brand_intelligence") or {}
    recs = bi.get("recommendations") or []
    if recs:
        r0 = recs[0]
        action_suggestion = f"{r0.get('judul', '')}: {r0.get('eksekusi', '')}".strip(": ")
    if not action_suggestion:
        bt_df = analytics.get("best_time_df")
        if isinstance(bt_df, pd.DataFrame) and not bt_df.empty and "Median Engagement" in bt_df.columns:
            best_h = bt_df.sort_values("Median Engagement", ascending=False).iloc[0]
            action_suggestion = (
                f"Jadwalkan konten utama di sekitar pukul *{int(best_h['Jam (WIB)']):02d}:00 WIB* "
                f"(median {best_h['Median Engagement']} engagement) dan balas cepat komentar yang belum terjawab."
            )
        else:
            action_suggestion = "Pertahankan ritme upload rutin dan balas seluruh pertanyaan pelanggan dalam <2 jam."

    lines = [
        f"*Laporan Singkat Mingguan — {workspace_name}*",
        f"Periode: {period_label} | Via _{sender_brand}_",
        "",
        "*1. Rapor Performa Akun*",
        f"- Konten/Ulasan dipantau: *{int(k.get('total_posts', 0) or 0)}* · Median Eng: *{med_eng}* · Avg ER: *{er_str}*",
    ]
    if pos_pct is not None:
        lines.append(
            f"- Sentimen Audiens ({tot_s} komen/ulasan): *{pos_pct}% Positif* · *{neg_pct}% Negatif* "
            f"(Admin Reply Rate: *{k.get('admin_response_rate', 0)}%*, Unanswered: *{k.get('unanswered_own_count', (analytics.get('overview_insights') or {}).get('response_sla', {}).get('unanswered_own_count', 0))}*)"
        )
    else:
        lines.append("- Sentimen Audiens: *N/A* (belum ada komentar/ulasan pada periode ini)")

    if gm_line:
        lines.append(f"- {gm_line}")

    lines.extend(["", "*2. 3 Hal Paling Banyak Dibahas Pelanggan*"])
    if top_3_topics:
        for idx, tp in enumerate(top_3_topics[:3], 1):
            lines.append(f"{idx}. {tp}")
    else:
        lines.append("- Belum ada komentar/ulasan pelanggan yang cukup pada periode ini.")

    lines.extend(["", "*3. Radar Alert Kompetitor & Krisis*"])
    if alerts:
        for al in alerts[:3]:
            lines.append(f"- [{al['severity']}] {al['title']} — {al['detail']}")
    else:
        lines.append("- Kondisi aman: belum ada lonjakan komplain atau konten kompetitor >3x median.")

    lines.extend([
        "",
        "*4. 1 Saran Aksi Minggu Depan*",
        f"-> {action_suggestion}",
    ])

    digest_text = "\n".join(lines)
    return {
        "has_data": True,
        "text": digest_text,
        "whatsapp_url": build_whatsapp_share_url(digest_text, client_wa),
        "top_3_topics": top_3_topics[:3],
        "alerts": alerts,
        "gmaps_line": gm_line,
        "action_suggestion": action_suggestion,
    }


def dispatch_alert_notification(
    digest_text: str,
    alerts: Optional[List[Dict[str, Any]]] = None,
    webhook_url: Optional[str] = None,
    telegram_bot_token: Optional[str] = None,
    telegram_chat_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Optionally dispatches Weekly Digest / Viral & Crisis Alerts to an external
    Webhook URL (e.g. Fonnte/Wablas/n8n/Slack) or Telegram Bot when configured.
    Never fails loudly or fakes delivery when credentials are absent.
    """
    eff_webhook = (webhook_url if webhook_url is not None else os.getenv("ALERT_WEBHOOK_URL", ALERT_WEBHOOK_URL)).strip()
    eff_tg_tok = (telegram_bot_token if telegram_bot_token is not None else os.getenv("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN)).strip()
    eff_tg_chat = (telegram_chat_id if telegram_chat_id is not None else os.getenv("TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID)).strip()

    alert_list = alerts or []
    results: List[Dict[str, Any]] = []

    if eff_webhook:
        try:
            resp = httpx.post(
                eff_webhook,
                json={
                    "text": digest_text,
                    "message": digest_text,
                    "alerts": alert_list,
                    "alert_count": len(alert_list),
                },
                timeout=8.0,
            )
            results.append({"channel": "webhook", "ok": 200 <= resp.status_code < 300, "status_code": resp.status_code})
        except Exception as exc:
            results.append({"channel": "webhook", "ok": False, "error": str(exc)})

    if eff_tg_tok and eff_tg_chat:
        try:
            tg_url = f"https://api.telegram.org/bot{eff_tg_tok}/sendMessage"
            resp = httpx.post(
                tg_url,
                json={"chat_id": eff_tg_chat, "text": digest_text[:4000]},
                timeout=8.0,
            )
            results.append({"channel": "telegram", "ok": 200 <= resp.status_code < 300, "status_code": resp.status_code})
        except Exception as exc:
            results.append({"channel": "telegram", "ok": False, "error": str(exc)})

    if not results:
        return {
            "sent": False,
            "channel": "none",
            "results": [],
            "reason": "ALERT_WEBHOOK_URL / TELEGRAM_BOT_TOKEN belum dikonfigurasi (pesan siap dikirim lewat tautan WhatsApp).",
        }

    any_ok = any(r.get("ok") for r in results)
    return {
        "sent": any_ok,
        "channel": "+".join(r["channel"] for r in results),
        "results": results,
        "reason": "Terkirim" if any_ok else "Semua kanal notifikasi gagal merespons.",
    }
