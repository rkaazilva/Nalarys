"""
White-Label Client Deck Exporter (.pptx & .pdf) — Milestone 1 (R1, R6).

Generates agency-branded executive presentations (.pptx) and landscape A4 vector
reports (.pdf) strictly from real workspace analytics (Strict Zero-Dummy Policy):
- Missing followers / ER / KOL quality / metrics are rendered as "N/A".
- Empty datasets (has_data=False) render a clean 1-slide / 1-page notice without
  fabricating numbers.
- Supports python-pptx when installed and includes a complete pure-Python
  ECMA-376 OOXML ZIP/XML generator fallback so .pptx export works offline.
"""

from __future__ import annotations

import datetime
import io
import math
import os
import re
import textwrap
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as _xml_escape

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from PIL import Image, UnidentifiedImageError

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24 preferred import
except ImportError:  # pragma: no cover
    import fitz  # type: ignore

try:
    from pptx import Presentation as _PptxPresentation  # type: ignore
    from pptx.dml.color import RGBColor as _PptxRGBColor  # type: ignore
    from pptx.enum.text import PP_ALIGN as _PptxAlign  # type: ignore
    from pptx.util import Inches as _PptxInches, Pt as _PptxPt  # type: ignore

    _HAS_PYTHON_PPTX = True
except ImportError:
    _HAS_PYTHON_PPTX = False


DEFAULT_BRANDING: Dict[str, Any] = {
    "agency_name": "Nalarys Intelligence",
    "client_name": "",
    "primary_color": "#303841",
    "accent_color": "#FF5722",
    "logo_bytes": None,
    "footer_text": "nalarys.web.id · Confidential Client Report",
}

_HEX_COLOR_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")
_XML_CTRL_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")
_MD_BOLD_RE = re.compile(r"\*\*(.*?)\*\*")
_MD_ITALIC_RE = re.compile(r"\*(.*?)\*")
_ASTRAL_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U00002600-\U000027BF"
    "]+",
    flags=re.UNICODE,
)


def _normalize_hex_color(value: Any, fallback: str) -> str:
    """Validates and normalizes a #RRGGBB hex color string with safe fallback."""
    if not isinstance(value, str):
        return fallback.upper()
    m = _HEX_COLOR_RE.match(value.strip())
    if not m:
        return fallback.upper()
    return f"#{m.group(1).upper()}"


def _hex_to_rgb_tuple(hex_color: str) -> Tuple[int, int, int]:
    clean = _normalize_hex_color(hex_color, "#0B2230").lstrip("#")
    return (int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))


def _hex_to_fitz_rgb(hex_color: str) -> Tuple[float, float, float]:
    r, g, b = _hex_to_rgb_tuple(hex_color)
    return (r / 255.0, g / 255.0, b / 255.0)


def _blend_hex(hex_color: str, factor: float = 0.88) -> str:
    """Blends a hex color toward white (factor in 0..1) for soft card backgrounds."""
    r, g, b = _hex_to_rgb_tuple(hex_color)
    nr = int(r + (255 - r) * factor)
    ng = int(g + (255 - g) * factor)
    nb = int(b + (255 - b) * factor)
    return f"#{nr:02X}{ng:02X}{nb:02X}"


def validate_logo_bytes(logo_bytes: Optional[bytes]) -> Optional[bytes]:
    """
    Validates PNG/JPEG logo bytes via PIL, bounds dimensions for crisp deck
    embedding, and normalizes to PNG bytes.

    Returns None when logo_bytes is None or empty.
    Raises ValueError on corrupt/unreadable/non-image bytes.
    """
    if logo_bytes is None or logo_bytes == b"":
        return None
    if not isinstance(logo_bytes, (bytes, bytearray)):
        raise ValueError("Logo harus berupa bytes gambar PNG atau JPEG yang valid.")

    raw_bytes = bytes(logo_bytes)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img2:
            fmt = (img2.format or "").upper()
            if fmt not in ("PNG", "JPEG", "JPG", "WEBP", "BMP", "GIF"):
                raise ValueError(f"Format logo tidak didukung: {fmt or 'unknown'}")
            img2.load()
            if img2.mode not in ("RGB", "RGBA"):
                converted = img2.convert("RGBA")
            else:
                converted = img2.copy()
            converted.thumbnail((480, 180), Image.Resampling.LANCZOS)
            out_buf = io.BytesIO()
            converted.save(out_buf, format="PNG", optimize=True)
            return out_buf.getvalue()
    except ValueError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError, Exception) as exc:
        raise ValueError(f"File logo rusak atau bukan gambar PNG/JPEG yang valid: {exc}") from exc


from src.engine.logo_utils import get_default_nalarys_logo_bytes


def validate_branding(branding: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    Merges user branding configuration with DEFAULT_BRANDING, validates #RRGGBB
    colors with safe defaults, and normalizes optional logo bytes via PIL.
    """
    src = branding if isinstance(branding, dict) else {}
    agency_name = str(src.get("agency_name") or "").strip() or DEFAULT_BRANDING["agency_name"]
    client_name = str(src.get("client_name") or "").strip()
    footer_text = str(src.get("footer_text") or "").strip() or DEFAULT_BRANDING["footer_text"]
    primary_color = _normalize_hex_color(src.get("primary_color"), DEFAULT_BRANDING["primary_color"])
    accent_color = _normalize_hex_color(src.get("accent_color"), DEFAULT_BRANDING["accent_color"])
    logo_png = validate_logo_bytes(src.get("logo_bytes"))

    return {
        "agency_name": agency_name,
        "client_name": client_name,
        "primary_color": primary_color,
        "accent_color": accent_color,
        "logo_bytes": logo_png,
        "footer_text": footer_text,
    }


def _is_na(val: Any) -> bool:
    """Returns True when val is None, NaN, or non-finite float without crashing on containers."""
    if val is None:
        return True
    if isinstance(val, (list, dict, tuple, set)):
        return False
    if isinstance(val, float):
        return math.isnan(val) or math.isinf(val)
    try:
        res = pd.isna(val)
        if isinstance(res, bool):
            return res
    except Exception:
        pass
    return False


def _safe_optional_int(val: Any) -> Optional[int]:
    """Safely converts numeric scalar to int, returning None for None/NaN/inf/invalid."""
    if _is_na(val):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return int(round(num))


def _safe_int(val: Any, default: int = 0) -> int:
    """Safely converts numeric scalar to int with fallback default for None/NaN/inf."""
    res = _safe_optional_int(val)
    return default if res is None else res


def _safe_float(val: Any, default: float = 0.0) -> float:
    """Safely converts numeric scalar to finite float with fallback default."""
    if _is_na(val):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _clean_text(text: Any, max_len: Optional[int] = None) -> str:
    """Strips markdown emphasis and XML-invalid control characters cleanly."""
    if _is_na(text):
        return ""
    s = str(text)
    s = _XML_CTRL_RE.sub("", s)
    s = _MD_BOLD_RE.sub(r"\1", s)
    s = _MD_ITALIC_RE.sub(r"\1", s)
    s = re.sub(r"[ \t]+", " ", s).strip()
    if max_len and len(s) > max_len:
        return s[: max_len - 3].rstrip() + "..."
    return s


def _pdf_safe_text(text: Any, max_len: Optional[int] = None) -> str:
    """Normalizes text for PyMuPDF base-14 PDF fonts so extracted text stays clean."""
    s = _clean_text(text, max_len=None)
    replacements = {
        "\u2013": "-",
        "\u2014": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2265": ">=",
        "\u2264": "<=",
        "\u2022": "-",
        "\u00b7": "|",
        "\u2192": "->",
        "\u2026": "...",
    }
    for src, dst in replacements.items():
        s = s.replace(src, dst)
    s = _ASTRAL_EMOJI_RE.sub("", s)
    # Collapse excess whitespace after emoji removal
    s = re.sub(r" {2,}", " ", s).strip()
    if max_len and len(s) > max_len:
        return s[: max_len - 3].rstrip() + "..."
    return s


def _fmt_num_or_na(val: Any, suffix: str = "", decimals: Optional[int] = None) -> str:
    """Strictly formats numeric values or returns 'N/A' when None/NaN/non-finite."""
    if _is_na(val):
        return "N/A"
    if isinstance(val, str):
        s = val.strip()
        return s if s else "N/A"
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val) if str(val).strip() else "N/A"
    if not math.isfinite(num):
        return "N/A"
    if decimals is not None:
        return f"{num:,.{decimals}f}{suffix}"
    if num.is_integer():
        return f"{int(num):,}{suffix}"
    return f"{num:,.2f}{suffix}".rstrip("0").rstrip(".") if "." in f"{num:,.2f}" else f"{num:,.2f}{suffix}"


def _resolve_er_display(analytics: Dict[str, Any], er_val: Any, followers_val: Any = None) -> str:
    """Ensures ER shows N/A whenever followers snapshots are missing or er_val is None/NaN."""
    if _is_na(er_val):
        return "N/A"
    kpis = analytics.get("kpis") or {}
    if followers_val is not None and (_is_na(followers_val) or _safe_float(followers_val, 0.0) <= 0.0):
        return "N/A"
    if followers_val is None and _safe_int(kpis.get("total_followers"), 0) <= 0:
        return "N/A"
    return _fmt_num_or_na(er_val, "%", decimals=2)


def _wib_timestamp_str() -> str:
    return (datetime.datetime.utcnow() + datetime.timedelta(hours=7)).strftime("%Y-%m-%d %H:%M WIB")


def _get_png_size(png_bytes: bytes) -> Tuple[int, int]:
    with Image.open(io.BytesIO(png_bytes)) as im:
        return im.size


def _fit_box(img_w: int, img_h: int, max_w: float, max_h: float) -> Tuple[float, float]:
    """Scales (img_w, img_h) proportionally inside (max_w, max_h)."""
    if img_w <= 0 or img_h <= 0:
        return (max_w, max_h)
    scale = min(max_w / float(img_w), max_h / float(img_h))
    return (img_w * scale, img_h * scale)


# =============================================================================
# MATPLOTLIB CHART GENERATORS (HIGH-DPI PNG BYTES)
# =============================================================================

def _make_trend_chart_png(timeline_df: pd.DataFrame, primary_color: str, accent_color: str) -> Optional[bytes]:
    if timeline_df is None or timeline_df.empty or "Tanggal" not in timeline_df.columns:
        return None
    df = timeline_df.copy().sort_values("Tanggal")
    if df.empty:
        return None
    if len(df) > 25:
        df = df.tail(25)

    dates = [str(d)[-5:] if len(str(d)) >= 5 else str(d) for d in df["Tanggal"].tolist()]
    eng = pd.to_numeric(df.get("Engagement", pd.Series([0] * len(df))), errors="coerce").fillna(0).tolist()
    posts = pd.to_numeric(df.get("Post Made", pd.Series([0] * len(df))), errors="coerce").fillna(0).tolist()

    fig, ax1 = plt.subplots(figsize=(6.4, 2.9), dpi=180)
    try:
        fig.patch.set_facecolor("#FFFFFF")
        ax1.set_facecolor("#F8FAFC")
        x = list(range(len(dates)))
        bars = ax1.bar(x, eng, width=0.55, color=accent_color, alpha=0.85, label="Engagement")
        ax1.set_ylabel("Engagement", fontsize=8.5, color=primary_color, fontweight="bold")
        ax1.tick_params(axis="y", labelsize=8, colors="#334155")
        ax1.set_xticks(x)
        step = max(1, len(dates) // 8)
        ax1.set_xticklabels(
            [d if idx % step == 0 or idx == len(dates) - 1 else "" for idx, d in enumerate(dates)],
            fontsize=7.5,
            color="#334155",
            rotation=20,
        )
        ax1.grid(axis="y", linestyle="--", alpha=0.35, color="#94A3B8")
        ax1.spines["top"].set_visible(False)
        ax1.spines["right"].set_visible(False)

        ax2 = ax1.twinx()
        ax2.plot(x, posts, color=primary_color, marker="o", linewidth=1.8, markersize=4, label="Jumlah Post")
        ax2.set_ylabel("Post", fontsize=8.5, color=primary_color)
        ax2.tick_params(axis="y", labelsize=8, colors="#475569")
        ax2.spines["top"].set_visible(False)
        if max(posts or [0]) <= 3:
            ax2.set_ylim(0, 4)

        ax1.set_title("Tren Engagement & Aktivitas Post Harian", fontsize=9.5, fontweight="bold", color=primary_color, pad=8)
        h1, l1 = ax1.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax1.legend(h1 + h2, l1 + l2, loc="upper left", fontsize=7.5, frameon=False)
        plt.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=180)
        return buf.getvalue()
    finally:
        plt.close(fig)


def _make_sentiment_chart_png(sentiment_counts: Dict[str, Any], primary_color: str, accent_color: str) -> Optional[bytes]:
    pos = _safe_int((sentiment_counts or {}).get("positive"), 0)
    neu = _safe_int((sentiment_counts or {}).get("neutral"), 0)
    neg = _safe_int((sentiment_counts or {}).get("negative"), 0)
    tot = pos + neu + neg
    if tot <= 0:
        return None

    labels = ["Positif", "Netral", "Negatif"]
    vals = [pos, neu, neg]
    pcts = [round(v / tot * 100.0, 1) for v in vals]
    colors = ["#16A34A", accent_color, "#DC2626"]

    fig, ax = plt.subplots(figsize=(4.6, 2.5), dpi=180)
    try:
        fig.patch.set_facecolor("#FFFFFF")
        ax.set_facecolor("#F8FAFC")
        y_pos = [2, 1, 0]
        ax.barh(y_pos, pcts, height=0.52, color=colors, alpha=0.9)
        ax.set_yticks(y_pos)
        ax.set_yticklabels(labels, fontsize=8.5, fontweight="bold", color="#1E293B")
        ax.set_xlim(0, 115)
        ax.set_xlabel("Persentase (%)", fontsize=8, color="#475569")
        ax.grid(axis="x", linestyle="--", alpha=0.35, color="#94A3B8")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        for y, pct, cnt in zip(y_pos, pcts, vals):
            ax.text(pct + 2.0, y, f"{pct:.1f}% ({cnt})", va="center", fontsize=8, fontweight="bold", color="#1E293B")
        ax.set_title(f"Distribusi Sentimen Audiens (n={tot})", fontsize=9.5, fontweight="bold", color=primary_color, pad=8)
        plt.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=180)
        return buf.getvalue()
    finally:
        plt.close(fig)


def _make_pillar_chart_png(pillar_df: pd.DataFrame, primary_color: str, accent_color: str) -> Optional[bytes]:
    if pillar_df is None or pillar_df.empty or "Content Pillar" not in pillar_df.columns:
        return None
    df = pillar_df.head(6).copy()
    names = [_pdf_safe_text(x, max_len=28) for x in df["Content Pillar"].tolist()]
    shares = pd.to_numeric(df.get("Porsi (%)", pd.Series([0] * len(df))), errors="coerce").fillna(0).tolist()
    meds = pd.to_numeric(df.get("Median Engagement", pd.Series([0] * len(df))), errors="coerce").fillna(0).tolist()

    fig, ax = plt.subplots(figsize=(4.8, 2.5), dpi=180)
    try:
        fig.patch.set_facecolor("#FFFFFF")
        ax.set_facecolor("#F8FAFC")
        y_pos = list(range(len(names) - 1, -1, -1))
        ax.barh(y_pos, shares, height=0.55, color=primary_color, alpha=0.88)
        ax.set_yticks(y_pos)
        ax.set_yticklabels(names, fontsize=7.8, color="#1E293B")
        max_x = max(shares + [10]) * 1.32
        ax.set_xlim(0, max_x)
        ax.set_xlabel("Porsi Konten (%)", fontsize=8, color="#475569")
        ax.grid(axis="x", linestyle="--", alpha=0.35, color="#94A3B8")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        for y, sh, md in zip(y_pos, shares, meds):
            ax.text(sh + max_x * 0.02, y, f"{sh:.1f}% (Med {md:.0f})", va="center", fontsize=7.2, color=accent_color, fontweight="bold")
        ax.set_title("Porsi Content Pillar & Median Engagement", fontsize=9.2, fontweight="bold", color=primary_color, pad=8)
        plt.tight_layout()
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=180)
        return buf.getvalue()
    finally:
        plt.close(fig)


# =============================================================================
# SHARED REPORT DATA EXTRACTION (STRICT ZERO-DUMMY)
# =============================================================================

def _extract_deck_context(
    analytics: Dict[str, Any],
    workspace_name: str,
    period_label: str,
    branding: Dict[str, Any],
) -> Dict[str, Any]:
    """Prepares normalized display fields from analytics without fabricating missing values."""
    client_display = branding["client_name"] or str(workspace_name or "Workspace").strip()
    agency_name = branding["agency_name"]
    generated_at = _wib_timestamp_str()
    has_data = bool(analytics and analytics.get("has_data"))

    bi = (analytics or {}).get("brand_intelligence") or {}
    bi_ok = bool(bi.get("has_data"))
    arch = bi.get("archetype") if bi_ok else None
    archetype_title = _clean_text(arch.get("title")) if isinstance(arch, dict) and arch.get("title") else "Belum Ada Data"
    archetype_reason = _clean_text(arch.get("reason"), max_len=240) if isinstance(arch, dict) and arch.get("reason") else ""

    kpis = (analytics or {}).get("kpis") or {}
    bvc = (analytics or {}).get("brand_vs_competitor") or {}
    own_s = bvc.get("own") or {}
    comp_s = bvc.get("competitor") or {}
    missing_followers = bvc.get("missing_followers_accounts") or []

    kol = (analytics or {}).get("kol_quality") or {}
    marketplace = (analytics or {}).get("marketplace_trends") or {}

    return {
        "has_data": has_data,
        "client_display": client_display,
        "workspace_name": str(workspace_name or client_display),
        "period_label": str(period_label or "Semua Data"),
        "agency_name": agency_name,
        "footer_text": branding["footer_text"],
        "generated_at": generated_at,
        "archetype_title": archetype_title,
        "archetype_reason": archetype_reason,
        "bi": bi if bi_ok else {},
        "bi_ok": bi_ok,
        "kpis": kpis,
        "own_s": own_s,
        "comp_s": comp_s,
        "missing_followers": missing_followers,
        "kol": kol,
        "marketplace": marketplace,
    }


def _kol_summary_rows(kol: Dict[str, Any]) -> Tuple[str, List[List[str]], List[str]]:
    """Extracts KOL Audience Quality status, table rows, and notes (or N/A when unavailable)."""
    if not kol or not kol.get("has_data"):
        status = _clean_text((kol or {}).get("summary_status") or "N/A")
        notes = [_clean_text(n) for n in ((kol or {}).get("notes") or []) if _clean_text(n)]
        if not notes:
            notes = ["Data kualitas audiens KOL belum tersedia atau belum mencukupi (N/A)."]
        return (status if status else "N/A", [], notes)

    status = _clean_text(kol.get("summary_status") or "OK")
    acc_df = kol.get("accounts_df")
    rows: List[List[str]] = []
    if isinstance(acc_df, pd.DataFrame) and not acc_df.empty:
        for _, r in acc_df.head(6).iterrows():
            rows.append([
                _clean_text(r.get("Akun"), 24),
                _clean_text(r.get("Platform"), 12),
                _fmt_num_or_na(r.get("Followers")),
                _fmt_num_or_na(r.get("Avg ER (%)"), "%", decimals=2),
                _fmt_num_or_na(r.get("Skor Keaslian Followers"), "/100", decimals=0),
                _fmt_num_or_na(r.get("Skor Komentar Organik"), "/100", decimals=0),
                _clean_text(r.get("Indikasi Pod") or r.get("Status Kualitas") or "N/A", 30),
            ])
    notes = [_clean_text(n, 150) for n in (kol.get("notes") or []) if _clean_text(n)]
    return (status, rows, notes)


# =============================================================================
# PURE-PYTHON ECMA-376 OOXML PPTX GENERATOR (FALLBACK & DIRECT ENGINE)
# =============================================================================

_SLIDE_W_EMU = 12192000  # 13.333 in (16:9)
_SLIDE_H_EMU = 6858000   # 7.500 in
_EMU_PER_INCH = 914400
_EMU_PER_PT = 12700


def _in(inches: float) -> int:
    return int(round(inches * _EMU_PER_INCH))


class _PureOoxmlSlide:
    """Collects DrawingML shapes, pictures, and tables for one OOXML slide."""

    def __init__(self, slide_num: int, bg_hex: str = "#FFFFFF"):
        self.slide_num = slide_num
        self.bg_hex = bg_hex.lstrip("#").upper()
        self._shape_id = 2
        self._rel_id = 2  # rId1 is reserved for slideLayout1.xml
        self._elements_xml: List[str] = []
        self._image_rels: List[Tuple[str, str]] = []  # (rId, media_filename)

    def _next_id(self) -> int:
        val = self._shape_id
        self._shape_id += 1
        return val

    def add_rect(
        self,
        x_in: float,
        y_in: float,
        w_in: float,
        h_in: float,
        fill_hex: Optional[str] = None,
        line_hex: Optional[str] = None,
        line_pt: float = 0.75,
    ) -> None:
        sid = self._next_id()
        fill_xml = (
            f'<a:solidFill><a:srgbClr val="{fill_hex.lstrip("#").upper()}"/></a:solidFill>'
            if fill_hex
            else "<a:noFill/>"
        )
        if line_hex:
            lw = int(round(line_pt * _EMU_PER_PT))
            ln_xml = f'<a:ln w="{lw}"><a:solidFill><a:srgbClr val="{line_hex.lstrip("#").upper()}"/></a:solidFill></a:ln>'
        else:
            ln_xml = "<a:ln><a:noFill/></a:ln>"

        self._elements_xml.append(
            f'<p:sp>'
            f'<p:nvSpPr><p:cNvPr id="{sid}" name="Rect {sid}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr>'
            f'<a:xfrm><a:off x="{_in(x_in)}" y="{_in(y_in)}"/><a:ext cx="{_in(w_in)}" cy="{_in(h_in)}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            f'{fill_xml}{ln_xml}'
            f'</p:spPr>'
            f'<p:txBody><a:bodyPr rtlCol="0" anchor="ctr"/><a:lstStyle/><a:p><a:endParaRPr lang="id-ID"/></a:p></p:txBody>'
            f'</p:sp>'
        )

    def add_textbox(
        self,
        x_in: float,
        y_in: float,
        w_in: float,
        h_in: float,
        paragraphs: List[Dict[str, Any]],
        fill_hex: Optional[str] = None,
        line_hex: Optional[str] = None,
        valign: str = "t",
        pad_lr_in: float = 0.08,
        pad_tb_in: float = 0.05,
    ) -> None:
        sid = self._next_id()
        fill_xml = (
            f'<a:solidFill><a:srgbClr val="{fill_hex.lstrip("#").upper()}"/></a:solidFill>'
            if fill_hex
            else "<a:noFill/>"
        )
        ln_xml = (
            f'<a:ln w="{int(0.75 * _EMU_PER_PT)}"><a:solidFill><a:srgbClr val="{line_hex.lstrip("#").upper()}"/></a:solidFill></a:ln>'
            if line_hex
            else "<a:ln><a:noFill/></a:ln>"
        )

        p_xml_parts: List[str] = []
        for p in paragraphs or [{"text": ""}]:
            txt = _clean_text(p.get("text", ""))
            sz = int(round(float(p.get("size_pt", 11.0)) * 100))
            bold = "1" if p.get("bold") else "0"
            italic = "1" if p.get("italic") else "0"
            col = _normalize_hex_color(p.get("color"), "#1E293B").lstrip("#")
            algn = p.get("align", "l")
            spc_after = int(round(float(p.get("space_after_pt", 2.5)) * 100))
            escaped = _xml_escape(txt)
            p_xml_parts.append(
                f'<a:p>'
                f'<a:pPr algn="{algn}"><a:spcAft><a:spcPts val="{spc_after}"/></a:spcAft></a:pPr>'
                f'<a:r><a:rPr lang="id-ID" sz="{sz}" b="{bold}" i="{italic}" dirty="0">'
                f'<a:solidFill><a:srgbClr val="{col}"/></a:solidFill>'
                f'<a:latin typeface="Calibri"/><a:ea typeface="Calibri"/><a:cs typeface="Calibri"/>'
                f'</a:rPr><a:t>{escaped}</a:t></a:r>'
                f'<a:endParaRPr lang="id-ID" sz="{sz}"/>'
                f'</a:p>'
            )

        l_ins = _in(pad_lr_in)
        t_ins = _in(pad_tb_in)
        self._elements_xml.append(
            f'<p:sp>'
            f'<p:nvSpPr><p:cNvPr id="{sid}" name="TextBox {sid}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr>'
            f'<a:xfrm><a:off x="{_in(x_in)}" y="{_in(y_in)}"/><a:ext cx="{_in(w_in)}" cy="{_in(h_in)}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            f'{fill_xml}{ln_xml}'
            f'</p:spPr>'
            f'<p:txBody>'
            f'<a:bodyPr wrap="square" lIns="{l_ins}" rIns="{l_ins}" tIns="{t_ins}" bIns="{t_ins}" anchor="{valign}"/>'
            f'<a:lstStyle/>'
            f'{"".join(p_xml_parts)}'
            f'</p:txBody>'
            f'</p:sp>'
        )

    def add_image(self, png_bytes: bytes, media_name: str, x_in: float, y_in: float, w_in: float, h_in: float) -> None:
        sid = self._next_id()
        rid = f"rId{self._rel_id}"
        self._rel_id += 1
        self._image_rels.append((rid, media_name))
        self._elements_xml.append(
            f'<p:pic>'
            f'<p:nvPicPr><p:cNvPr id="{sid}" name="{_xml_escape(media_name)}"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
            f'<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
            f'<p:spPr>'
            f'<a:xfrm><a:off x="{_in(x_in)}" y="{_in(y_in)}"/><a:ext cx="{_in(w_in)}" cy="{_in(h_in)}"/></a:xfrm>'
            f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            f'</p:spPr>'
            f'</p:pic>'
        )

    def add_table(
        self,
        x_in: float,
        y_in: float,
        w_in: float,
        h_in: float,
        headers: List[str],
        rows: List[List[str]],
        col_widths_in: List[float],
        header_hex: str,
        zebra_hex: str = "#F8FAFC",
        font_pt: float = 9.0,
    ) -> None:
        sid = self._next_id()
        n_rows = 1 + len(rows)
        row_h_emu = max(_in(h_in / max(n_rows, 1)), int(0.24 * _EMU_PER_INCH))
        grid_cols = "".join(f'<a:gridCol w="{_in(cw)}"/>' for cw in col_widths_in)

        def _cell_xml(text: str, fill: str, txt_hex: str, bold: bool, align: str = "l") -> str:
            sz = int(round(font_pt * 100))
            b_flag = "1" if bold else "0"
            esc = _xml_escape(_clean_text(text))
            return (
                f'<a:tc>'
                f'<a:txBody><a:bodyPr wrap="square" lIns="54000" rIns="54000" tIns="32000" bIns="32000" anchor="ctr"/>'
                f'<a:lstStyle/>'
                f'<a:p><a:pPr algn="{align}"/>'
                f'<a:r><a:rPr lang="id-ID" sz="{sz}" b="{b_flag}" dirty="0">'
                f'<a:solidFill><a:srgbClr val="{txt_hex}"/></a:solidFill>'
                f'<a:latin typeface="Calibri"/>'
                f'</a:rPr><a:t>{esc}</a:t></a:r>'
                f'</a:p></a:txBody>'
                f'<a:tcPr anchor="ctr">'
                f'<a:lnL w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:lnL>'
                f'<a:lnR w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:lnR>'
                f'<a:lnT w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:lnT>'
                f'<a:lnB w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:lnB>'
                f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>'
                f'</a:tcPr>'
                f'</a:tc>'
            )

        hdr_clean = header_hex.lstrip("#").upper()
        zeb_clean = zebra_hex.lstrip("#").upper()

        tr_xml_list: List[str] = []
        hdr_cells = "".join(_cell_xml(h, hdr_clean, "FFFFFF", True, "l") for h in headers)
        tr_xml_list.append(f'<a:tr h="{row_h_emu}">{hdr_cells}</a:tr>')

        for idx, row in enumerate(rows):
            bg = zeb_clean if idx % 2 == 1 else "FFFFFF"
            cells = "".join(_cell_xml(row[c_i] if c_i < len(row) else "", bg, "1E293B", False, "l") for c_i in range(len(headers)))
            tr_xml_list.append(f'<a:tr h="{row_h_emu}">{cells}</a:tr>')

        self._elements_xml.append(
            f'<p:graphicFrame>'
            f'<p:nvGraphicFramePr><p:cNvPr id="{sid}" name="Table {sid}"/><p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
            f'<p:xfrm><a:off x="{_in(x_in)}" y="{_in(y_in)}"/><a:ext cx="{_in(w_in)}" cy="{_in(h_in)}"/></p:xfrm>'
            f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
            f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid_cols}</a:tblGrid>'
            f'{"".join(tr_xml_list)}'
            f'</a:tbl></a:graphicData></a:graphic>'
            f'</p:graphicFrame>'
        )

    def to_slide_xml(self) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:cSld>'
            f'<p:bg><p:bgPr><a:solidFill><a:srgbClr val="{self.bg_hex}"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
            '<p:spTree>'
            '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            f'{"".join(self._elements_xml)}'
            '</p:spTree></p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
            '</p:sld>'
        )

    def to_rels_xml(self) -> str:
        rels = [
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        ]
        for rid, fname in self._image_rels:
            rels.append(
                f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/{_xml_escape(fname)}"/>'
            )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{"".join(rels)}'
            '</Relationships>'
        )


class _PureOoxmlPptxBuilder:
    """Pure-Python ECMA-376 OOXML .pptx ZIP builder (requires only Python stdlib)."""

    def __init__(self, primary_color: str, accent_color: str):
        self.primary_color = primary_color.lstrip("#").upper()
        self.accent_color = accent_color.lstrip("#").upper()
        self.slides: List[_PureOoxmlSlide] = []
        self.media_files: Dict[str, bytes] = {}
        self._img_counter = 0

    def add_slide(self, bg_hex: str = "#FFFFFF") -> _PureOoxmlSlide:
        sl = _PureOoxmlSlide(len(self.slides) + 1, bg_hex=bg_hex)
        self.slides.append(sl)
        return sl

    def register_image(self, png_bytes: bytes) -> str:
        self._img_counter += 1
        fname = f"image{self._img_counter}.png"
        self.media_files[fname] = png_bytes
        return fname

    def to_bytes(self) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # 1. [Content_Types].xml
            slide_overrides = "".join(
                f'<Override PartName="/ppt/slides/slide{s.slide_num}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
                for s in self.slides
            )
            content_types = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Default Extension="png" ContentType="image/png"/>'
                '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
                '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
                '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
                '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
                f"{slide_overrides}"
                "</Types>"
            )
            zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))

            # 2. _rels/.rels
            root_rels = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
                "</Relationships>"
            )
            zf.writestr("_rels/.rels", root_rels.encode("utf-8"))

            # 3. ppt/presentation.xml & ppt/_rels/presentation.xml.rels
            sld_ids = "".join(
                f'<p:sldId id="{255 + s.slide_num}" r:id="rId{s.slide_num + 1}"/>'
                for s in self.slides
            )
            presentation_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
                f"<p:sldIdLst>{sld_ids}</p:sldIdLst>"
                f'<p:sldSz cx="{_SLIDE_W_EMU}" cy="{_SLIDE_H_EMU}"/>'
                '<p:notesSz cx="6858000" cy="9144000"/>'
                "</p:presentation>"
            )
            zf.writestr("ppt/presentation.xml", presentation_xml.encode("utf-8"))

            pres_rels_items = [
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
            ]
            for s in self.slides:
                pres_rels_items.append(
                    f'<Relationship Id="rId{s.slide_num + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{s.slide_num}.xml"/>'
                )
            pres_rels = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'{"".join(pres_rels_items)}'
                "</Relationships>"
            )
            zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels.encode("utf-8"))

            # 4. ppt/theme/theme1.xml
            theme_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="WhiteLabelTheme">'
                "<a:themeElements>"
                '<a:clrScheme name="WhiteLabelColors">'
                '<a:dk1><a:srgbClr val="0F172A"/></a:dk1>'
                '<a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
                f'<a:dk2><a:srgbClr val="{self.primary_color}"/></a:dk2>'
                '<a:lt2><a:srgbClr val="F1F5F9"/></a:lt2>'
                f'<a:accent1><a:srgbClr val="{self.accent_color}"/></a:accent1>'
                '<a:accent2><a:srgbClr val="16A34A"/></a:accent2>'
                '<a:accent3><a:srgbClr val="D97706"/></a:accent3>'
                '<a:accent4><a:srgbClr val="DC2626"/></a:accent4>'
                '<a:accent5><a:srgbClr val="2563EB"/></a:accent5>'
                '<a:accent6><a:srgbClr val="64748B"/></a:accent6>'
                '<a:hlink><a:srgbClr val="0284C7"/></a:hlink>'
                '<a:folHlink><a:srgbClr val="7C3AED"/></a:folHlink>'
                "</a:clrScheme>"
                '<a:fontScheme name="Calibri">'
                '<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
                '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
                "</a:fontScheme>"
                '<a:fmtScheme name="Office">'
                '<a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
                '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
                '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
                '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
                "</a:fmtScheme>"
                "</a:themeElements>"
                "</a:theme>"
            )
            zf.writestr("ppt/theme/theme1.xml", theme_xml.encode("utf-8"))

            # 5. slideMaster1.xml & .rels
            master_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                "<p:cSld><p:bg><p:bgRef idx=\"1001\"><a:schemeClr val=\"bg1\"/></p:bgRef></p:bg>"
                "<p:spTree><p:nvGrpSpPr><p:cNvPr id=\"1\" name=\"\"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>"
                "<p:grpSpPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"0\" cy=\"0\"/><a:chOff x=\"0\" y=\"0\"/><a:chExt cx=\"0\" cy=\"0\"/></a:xfrm></p:grpSpPr>"
                "</p:spTree></p:cSld>"
                '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
                '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
                "</p:sldMaster>"
            )
            zf.writestr("ppt/slideMasters/slideMaster1.xml", master_xml.encode("utf-8"))
            master_rels = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
                '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
                "</Relationships>"
            )
            zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", master_rels.encode("utf-8"))

            # 6. slideLayout1.xml & .rels
            layout_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank" preserve="1">'
                '<p:cSld name="Blank"><p:spTree>'
                '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
                '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
                "</p:spTree></p:cSld>"
                "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>"
                "</p:sldLayout>"
            )
            zf.writestr("ppt/slideLayouts/slideLayout1.xml", layout_xml.encode("utf-8"))
            layout_rels = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
                "</Relationships>"
            )
            zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", layout_rels.encode("utf-8"))

            # 7. Slides & Media
            for s in self.slides:
                zf.writestr(f"ppt/slides/slide{s.slide_num}.xml", s.to_slide_xml().encode("utf-8"))
                zf.writestr(f"ppt/slides/_rels/slide{s.slide_num}.xml.rels", s.to_rels_xml().encode("utf-8"))
            for fname, data in self.media_files.items():
                zf.writestr(f"ppt/media/{fname}", data)

        return buf.getvalue()


def _pptx_add_chrome_pure(
    slide: _PureOoxmlSlide,
    builder: _PureOoxmlPptxBuilder,
    title: str,
    subtitle: str,
    ctx: Dict[str, Any],
    branding: Dict[str, Any],
    page_num: int,
    total_pages: int,
) -> None:
    prim = branding["primary_color"]
    acc = branding["accent_color"]
    slide.add_rect(0.0, 0.0, 13.333, 0.88, fill_hex=prim)
    slide.add_rect(0.0, 0.88, 13.333, 0.05, fill_hex=acc)
    slide.add_textbox(
        0.45,
        0.10,
        10.2,
        0.72,
        [
            {"text": title, "size_pt": 18, "bold": True, "color": "#FFFFFF", "space_after_pt": 1},
            {"text": subtitle, "size_pt": 10, "color": "#CBD5E1", "space_after_pt": 0},
        ],
        valign="ctr",
    )
    if branding["logo_bytes"]:
        lw, lh = _get_png_size(branding["logo_bytes"])
        fw, fh = _fit_box(lw, lh, 1.75, 0.65)
        fname = builder.register_image(branding["logo_bytes"])
        slide.add_image(branding["logo_bytes"], fname, 13.05 - fw, 0.11 + (0.65 - fh) / 2.0, fw, fh)

    # Footer
    slide.add_rect(0.0, 7.12, 13.333, 0.38, fill_hex="#F1F5F9")
    slide.add_textbox(
        0.45,
        7.14,
        8.5,
        0.32,
        [{"text": f"{ctx['agency_name']}  |  {ctx['footer_text']}", "size_pt": 8.5, "color": "#475569"}],
        valign="ctr",
    )
    slide.add_textbox(
        9.2,
        7.14,
        3.75,
        0.32,
        [{"text": f"{ctx['client_display']}  |  Halaman {page_num}/{total_pages}", "size_pt": 8.5, "color": "#475569", "align": "r"}],
        valign="ctr",
    )


def _build_pptx_pure_ooxml(
    analytics: Dict[str, Any],
    ctx: Dict[str, Any],
    branding: Dict[str, Any],
) -> bytes:
    prim = branding["primary_color"]
    acc = branding["accent_color"]
    soft_bg = _blend_hex(acc, 0.90)
    builder = _PureOoxmlPptxBuilder(prim, acc)

    if not ctx["has_data"]:
        s1 = builder.add_slide(bg_hex="#F8FAFC")
        _pptx_add_chrome_pure(
            s1,
            builder,
            f"Laporan Analitik Media Sosial - {ctx['client_display']}",
            f"Scope: {ctx['period_label']}  |  {ctx['generated_at']}",
            ctx,
            branding,
            1,
            1,
        )
        s1.add_rect(1.1, 2.0, 11.1, 3.3, fill_hex="#FFFFFF", line_hex=acc, line_pt=1.5)
        s1.add_textbox(
            1.4,
            2.3,
            10.5,
            2.7,
            [
                {"text": "Belum Ada Data Postingan pada Filter Aktif", "size_pt": 20, "bold": True, "color": prim, "space_after_pt": 10},
                {
                    "text": (
                        f"Tidak ditemukan postingan nyata untuk workspace '{ctx['workspace_name']}' "
                        f"pada cakupan filter '{ctx['period_label']}'."
                    ),
                    "size_pt": 12.5,
                    "color": "#334155",
                    "space_after_pt": 8,
                },
                {
                    "text": (
                        "Sesuai Strict Zero-Dummy Policy, laporan tidak menampilkan metrik placeholder atau angka rekayasa. "
                        "Silakan tarik data melalui Manage Objects / Tarik Ulang Data atau perluas rentang filter."
                    ),
                    "size_pt": 11,
                    "color": "#64748B",
                    "space_after_pt": 0,
                },
            ],
            valign="ctr",
        )
        return builder.to_bytes()

    total_pages = 7
    k = ctx["kpis"]
    own_s = ctx["own_s"]
    comp_s = ctx["comp_s"]
    bi = ctx["bi"]

    # -------------------------------------------------------------------------
    # SLIDE 1: Cover Slide
    # -------------------------------------------------------------------------
    s1 = builder.add_slide(bg_hex=prim)
    s1.add_rect(0.0, 0.0, 0.32, 7.5, fill_hex=acc)
    s1.add_rect(0.32, 5.55, 13.013, 0.06, fill_hex=acc)
    if branding["logo_bytes"]:
        s1.add_rect(0.85, 0.65, 2.7, 1.05, fill_hex="#FFFFFF")
        lw, lh = _get_png_size(branding["logo_bytes"])
        fw, fh = _fit_box(lw, lh, 2.45, 0.85)
        fname = builder.register_image(branding["logo_bytes"])
        s1.add_image(branding["logo_bytes"], fname, 0.85 + (2.7 - fw) / 2.0, 0.65 + (1.05 - fh) / 2.0, fw, fh)

    s1.add_textbox(
        0.85,
        2.0,
        11.5,
        2.4,
        [
            {"text": ctx["agency_name"].upper(), "size_pt": 12, "bold": True, "color": "#7DD3FC", "space_after_pt": 8},
            {"text": "Social Intelligence & Brand Strategy Deck", "size_pt": 30, "bold": True, "color": "#FFFFFF", "space_after_pt": 8},
            {"text": f"Klien / Workspace: {ctx['client_display']}", "size_pt": 18, "bold": True, "color": "#E2E8F0", "space_after_pt": 4},
            {"text": f"Cakupan / Periode: {ctx['period_label']}  |  Dibuat: {ctx['generated_at']}", "size_pt": 11.5, "color": "#CBD5E1"},
        ],
    )
    s1.add_textbox(
        0.85,
        5.82,
        11.6,
        1.15,
        [
            {"text": f"KARAKTER BRANDING: {ctx['archetype_title']}", "size_pt": 13, "bold": True, "color": "#FFFFFF", "space_after_pt": 4},
            {"text": ctx["archetype_reason"] or "Analisis berbasis data nyata database workspace.", "size_pt": 10.5, "color": "#CBD5E1"},
        ],
    )
    s1.add_textbox(
        0.85,
        7.05,
        11.6,
        0.35,
        [{"text": f"{ctx['agency_name']}  |  {ctx['footer_text']}", "size_pt": 9, "color": "#94A3B8"}],
    )

    # -------------------------------------------------------------------------
    # SLIDE 2: Executive KPI & Benchmark Summary
    # -------------------------------------------------------------------------
    s2 = builder.add_slide(bg_hex="#FFFFFF")
    _pptx_add_chrome_pure(
        s2, builder,
        "1. Ringkasan KPI Eksekutif & Benchmark Kompetitif",
        f"Klien: {ctx['client_display']}  |  {ctx['period_label']}",
        ctx, branding, 2, total_pages,
    )
    er_disp = _resolve_er_display(analytics, k.get("avg_engagement_rate"))
    kpi_cards = [
        ("Total Konten", _fmt_num_or_na(k.get("total_posts")), f"{_fmt_num_or_na(k.get('post_per_week'))} post/minggu"),
        ("Total Engagement", _fmt_num_or_na(k.get("total_engagement")), f"Median: {_fmt_num_or_na(k.get('median_engagement'))}/post"),
        ("Avg Engagement Rate", er_disp, f"Followers: {_fmt_num_or_na(k.get('total_followers'))}" if _safe_int(k.get("total_followers"), 0) > 0 else "Followers: N/A"),
        ("Percakapan & SLA", _fmt_num_or_na(k.get("total_talk_captured")), f"Response Rate: {_fmt_num_or_na(k.get('admin_response_rate'), '%', decimals=1)}"),
    ]
    for idx, (lbl, val, sub) in enumerate(kpi_cards):
        cx = 0.45 + idx * 3.15
        s2.add_rect(cx, 1.15, 2.98, 1.32, fill_hex=soft_bg, line_hex=acc, line_pt=1.0)
        s2.add_textbox(
            cx + 0.12,
            1.22,
            2.74,
            1.18,
            [
                {"text": lbl, "size_pt": 10, "bold": True, "color": "#475569", "space_after_pt": 3},
                {"text": val, "size_pt": 22, "bold": True, "color": prim, "space_after_pt": 3},
                {"text": sub, "size_pt": 9, "color": "#334155"},
            ],
            valign="ctr",
        )

    # Brand vs Competitor Benchmark Table
    bvc_headers = ["Grup Akun", "Post", "SOE (%)", "SOV (%)", "Median Eng", "Avg ER (%)", "Response Rate"]
    bvc_rows = [
        [
            "Brand Sendiri",
            _fmt_num_or_na(own_s.get("total_posts")),
            _fmt_num_or_na(own_s.get("share_of_engagement"), "%", decimals=1),
            _fmt_num_or_na(own_s.get("share_of_voice"), "%", decimals=1),
            _fmt_num_or_na(own_s.get("median_engagement")),
            _fmt_num_or_na(own_s.get("avg_engagement_rate"), "%", decimals=2),
            _fmt_num_or_na(own_s.get("admin_response_rate"), "%", decimals=1),
        ],
        [
            "Kompetitor",
            _fmt_num_or_na(comp_s.get("total_posts")),
            _fmt_num_or_na(comp_s.get("share_of_engagement"), "%", decimals=1),
            _fmt_num_or_na(comp_s.get("share_of_voice"), "%", decimals=1),
            _fmt_num_or_na(comp_s.get("median_engagement")),
            _fmt_num_or_na(comp_s.get("avg_engagement_rate"), "%", decimals=2),
            _fmt_num_or_na(comp_s.get("admin_response_rate"), "%", decimals=1),
        ],
    ]
    s2.add_table(0.45, 2.68, 12.43, 1.35, bvc_headers, bvc_rows, [2.43, 1.2, 1.5, 1.5, 1.8, 1.9, 2.1], prim, font_pt=9.5)

    # Account Comparison Table (Top 6)
    acc_df = analytics.get("account_comparison_df")
    if isinstance(acc_df, pd.DataFrame) and not acc_df.empty:
        acc_headers = ["Akun", "Tipe", "Followers", "Post", "Median Eng", "SOE (%)", "Avg ER (%)", "Resp Rate"]
        acc_rows = []
        for _, r in acc_df.head(5).iterrows():
            foll_v = r.get("Followers")
            er_v = r.get("Avg ER (%)")
            acc_rows.append([
                _clean_text(r.get("Akun"), 24),
                _clean_text(r.get("Tipe"), 14),
                _fmt_num_or_na(foll_v),
                _fmt_num_or_na(r.get("Jumlah Post")),
                _fmt_num_or_na(r.get("Median Eng")),
                _fmt_num_or_na(r.get("Share of Eng (%)"), "%", decimals=1),
                _resolve_er_display(analytics, er_v, followers_val=foll_v),
                _fmt_num_or_na(r.get("Response Rate (%)"), "%", decimals=1),
            ])
        s2.add_table(0.45, 4.18, 12.43, 2.35, acc_headers, acc_rows, [2.5, 1.6, 1.4, 0.9, 1.5, 1.4, 1.5, 1.63], acc, font_pt=8.5)

    if ctx["missing_followers"]:
        s2.add_textbox(
            0.45,
            6.64,
            12.43,
            0.42,
            [{
                "text": f"Catatan Validitas Data: Snapshot followers belum tersedia untuk {', '.join(ctx['missing_followers'])} -> Avg ER ditandai N/A.",
                "size_pt": 9,
                "italic": True,
                "color": "#B45309",
            }],
        )

    # -------------------------------------------------------------------------
    # SLIDE 3: Performance Trend, Format & Optimal Timing (WIB)
    # -------------------------------------------------------------------------
    s3 = builder.add_slide(bg_hex="#FFFFFF")
    _pptx_add_chrome_pure(
        s3, builder,
        "2. Tren Performa, Bauran Format & Waktu Terbaik (WIB)",
        f"Klien: {ctx['client_display']}  |  {ctx['period_label']}",
        ctx, branding, 3, total_pages,
    )
    trend_png = _make_trend_chart_png(analytics.get("timeline_df"), prim, acc)
    if trend_png:
        fname = builder.register_image(trend_png)
        s3.add_image(trend_png, fname, 0.45, 1.15, 7.1, 3.25)
    else:
        s3.add_textbox(0.45, 1.15, 7.1, 3.25, [{"text": "Data timeline harian belum tersedia (N/A).", "size_pt": 11, "color": "#64748B"}], fill_hex="#F8FAFC", line_hex="#CBD5E1")

    fmt_df = analytics.get("format_comparison_df")
    if isinstance(fmt_df, pd.DataFrame) and not fmt_df.empty:
        fmt_headers = ["Format", "Post", "Med Eng", "Avg Views", "Avg ER (%)"]
        fmt_rows = []
        for _, r in fmt_df.head(6).iterrows():
            fmt_rows.append([
                _clean_text(r.get("Format"), 14),
                _fmt_num_or_na(r.get("Jumlah Post")),
                _fmt_num_or_na(r.get("Median Engagement", r.get("Rata-rata Engagement"))),
                _fmt_num_or_na(r.get("Rata-rata Views")),
                _resolve_er_display(analytics, r.get("Rata-rata ER (%)")),
            ])
        s3.add_table(7.75, 1.15, 5.13, 3.25, fmt_headers, fmt_rows, [1.15, 0.75, 1.05, 1.15, 1.03], prim, font_pt=8.5)
    else:
        s3.add_textbox(7.75, 1.15, 5.13, 3.25, [{"text": "Ringkasan format konten belum tersedia (N/A).", "size_pt": 11, "color": "#64748B"}], fill_hex="#F8FAFC", line_hex="#CBD5E1")

    # Best Hours & Best Days
    bt_df = analytics.get("best_time_df")
    bd_df = analytics.get("best_day_df")
    hour_lines = [{"text": "Jam Tayang Terbaik (WIB)", "size_pt": 11.5, "bold": True, "color": prim, "space_after_pt": 4}]
    if isinstance(bt_df, pd.DataFrame) and not bt_df.empty:
        col_h = "Median Engagement" if "Median Engagement" in bt_df.columns else "Rata-rata Engagement"
        bt_sorted = bt_df.sort_values(col_h, ascending=False, na_position="last") if col_h in bt_df.columns else bt_df
        for _, r in bt_sorted.head(4).iterrows():
            jam_v = _safe_optional_int(r.get("Jam (WIB)"))
            jam_s = f"{jam_v:02d}:00 WIB" if jam_v is not None else "N/A"
            med_s = _fmt_num_or_na(r.get(col_h)) if col_h in r else "N/A"
            cnt_s = _fmt_num_or_na(_safe_optional_int(r.get("Jumlah Post")))
            hour_lines.append({
                "text": f"- {jam_s} : Median {med_s} eng ({cnt_s} post)",
                "size_pt": 10,
                "color": "#334155",
            })
    else:
        hour_lines.append({"text": "- Data jam tayang belum tersedia (N/A).", "size_pt": 10, "color": "#64748B"})
    s3.add_textbox(0.45, 4.62, 6.1, 2.2, hour_lines, fill_hex="#F8FAFC", line_hex="#CBD5E1")

    day_lines = [{"text": "Hari Tayang Terbaik & Ritme Konten", "size_pt": 11.5, "bold": True, "color": prim, "space_after_pt": 4}]
    if isinstance(bd_df, pd.DataFrame) and not bd_df.empty:
        col_d = "Median Engagement" if "Median Engagement" in bd_df.columns else "Rata-rata Engagement"
        bd_sorted = bd_df.sort_values(col_d, ascending=False, na_position="last") if col_d in bd_df.columns else bd_df
        for _, r in bd_sorted.head(4).iterrows():
            hari_s = _clean_text(r.get("Hari")) or "N/A"
            med_s = _fmt_num_or_na(r.get(col_d)) if col_d in r else "N/A"
            cnt_s = _fmt_num_or_na(_safe_optional_int(r.get("Jumlah Post")))
            day_lines.append({
                "text": f"- {hari_s} : Median {med_s} eng ({cnt_s} post)",
                "size_pt": 10,
                "color": "#334155",
            })
    else:
        day_lines.append({"text": "- Data hari tayang belum tersedia (N/A).", "size_pt": 10, "color": "#64748B"})
    if ctx["bi_ok"]:
        cs = bi["content_strategy"]
        day_lines.append({
            "text": f"Ritme: {cs.get('rhythm_label', 'N/A')} | Tone: {cs.get('tone_of_voice', 'N/A')}",
            "size_pt": 9.5,
            "bold": True,
            "color": acc,
        })
    s3.add_textbox(6.78, 4.62, 6.1, 2.2, day_lines, fill_hex="#F8FAFC", line_hex="#CBD5E1")

    # -------------------------------------------------------------------------
    # SLIDE 4: Sentiment, POV & Audience Topics
    # -------------------------------------------------------------------------
    s4 = builder.add_slide(bg_hex="#FFFFFF")
    _pptx_add_chrome_pure(
        s4, builder,
        "3. Sentimen, POV Peluang Bisnis & Topik Audiens",
        f"Klien: {ctx['client_display']}  |  {ctx['period_label']}",
        ctx, branding, 4, total_pages,
    )
    sent_png = _make_sentiment_chart_png(analytics.get("sentiment_counts") or {}, prim, acc)
    if sent_png:
        fname = builder.register_image(sent_png)
        s4.add_image(sent_png, fname, 0.45, 1.15, 5.95, 2.8)
    else:
        s4.add_textbox(0.45, 1.15, 5.95, 2.8, [{"text": "Belum ada komentar audiens untuk analisis sentimen (N/A).", "size_pt": 11, "color": "#64748B"}], fill_hex="#F8FAFC", line_hex="#CBD5E1")

    pillar_df = (bi.get("content_strategy") or {}).get("pillar_df") if ctx["bi_ok"] else None
    pil_png = _make_pillar_chart_png(pillar_df, prim, acc)
    if pil_png:
        fname = builder.register_image(pil_png)
        s4.add_image(pil_png, fname, 6.65, 1.15, 6.23, 2.8)
    else:
        s4.add_textbox(6.65, 1.15, 6.23, 2.8, [{"text": "Distribusi Content Pillar belum tersedia (N/A).", "size_pt": 11, "color": "#64748B"}], fill_hex="#F8FAFC", line_hex="#CBD5E1")

    pov = analytics.get("pov_sentiment_counts") or {}
    pov_clean = {pk: _safe_int(pv, 0) for pk, pv in pov.items()}
    pov_lines = [{"text": "POV Peluang Bisnis & Persepsi Kompetitif", "size_pt": 11.5, "bold": True, "color": prim, "space_after_pt": 4}]
    if pov_clean and sum(pov_clean.values()) > 0:
        for pk, pv in pov_clean.items():
            pov_lines.append({"text": f"- {pk}: {pv} komentar", "size_pt": 10, "color": "#334155"})
    else:
        pov_lines.append({"text": "- Belum ada klasifikasi POV komentar audiens (N/A).", "size_pt": 10, "color": "#64748B"})
    s4.add_textbox(0.45, 4.15, 5.95, 2.75, pov_lines, fill_hex="#F8FAFC", line_hex="#CBD5E1")

    topic_df = analytics.get("topic_counts_df")
    kw_df = analytics.get("top_keywords_df")
    tk_lines = [{"text": "Topik & Kata Kunci Dominan Komentar", "size_pt": 11.5, "bold": True, "color": prim, "space_after_pt": 4}]
    if isinstance(topic_df, pd.DataFrame) and not topic_df.empty:
        top_t = ", ".join([
            f"{_clean_text(r.get('Topik')) or 'N/A'} ({_fmt_num_or_na(_safe_optional_int(r.get('Jumlah')))})"
            for _, r in topic_df.head(5).iterrows()
        ])
        tk_lines.append({"text": f"Topik: {top_t}", "size_pt": 10, "bold": True, "color": "#1E293B", "space_after_pt": 5})
    else:
        tk_lines.append({"text": "Topik: N/A", "size_pt": 10, "color": "#64748B", "space_after_pt": 5})
    if isinstance(kw_df, pd.DataFrame) and not kw_df.empty:
        kw_s = ", ".join([
            f"{_clean_text(r.get('Kata Kunci')) or 'N/A'} ({_fmt_num_or_na(_safe_optional_int(r.get('Total')))})"
            for _, r in kw_df.head(10).iterrows()
        ])
        tk_lines.append({"text": f"Kata Kunci: {kw_s}", "size_pt": 10, "color": "#334155"})
    else:
        tk_lines.append({"text": "Kata Kunci: N/A", "size_pt": 10, "color": "#64748B"})
    s4.add_textbox(6.65, 4.15, 6.23, 2.75, tk_lines, fill_hex="#F8FAFC", line_hex="#CBD5E1")

    # -------------------------------------------------------------------------
    # SLIDE 5: Top Content & Breakout Anomalies
    # -------------------------------------------------------------------------
    s5 = builder.add_slide(bg_hex="#FFFFFF")
    _pptx_add_chrome_pure(
        s5, builder,
        "4. Top Konten & Lonjakan Breakout (>= 2x Median)",
        f"Klien: {ctx['client_display']}  |  {ctx['period_label']}",
        ctx, branding, 5, total_pages,
    )
    top_df = analytics.get("top_posts_df")
    if isinstance(top_df, pd.DataFrame) and not top_df.empty:
        tp_headers = ["Akun", "Format", "Tanggal (WIB)", "Likes", "Komen", "Engagement", "Cuplikan Caption"]
        tp_rows = []
        for _, r in top_df.head(6).iterrows():
            tp_rows.append([
                _clean_text(r.get("Akun"), 20),
                _clean_text(r.get("Format"), 10),
                _clean_text(r.get("Tanggal Jam (WIB)"), 16),
                _fmt_num_or_na(r.get("Likes")),
                _fmt_num_or_na(r.get("Komentar")),
                _fmt_num_or_na(r.get("Engagement")),
                _clean_text(r.get("Caption"), 48),
            ])
        s5.add_table(0.45, 1.15, 12.43, 3.4, tp_headers, tp_rows, [1.8, 0.9, 1.5, 0.9, 0.9, 1.2, 5.23], prim, font_pt=8.5)
    else:
        s5.add_textbox(0.45, 1.15, 12.43, 3.4, [{"text": "Belum ada daftar top konten (N/A).", "size_pt": 11, "color": "#64748B"}], fill_hex="#F8FAFC", line_hex="#CBD5E1")

    anomalies = analytics.get("anomalies") or []
    anom_lines = [{"text": "Konten Breakout (Lonjakan >= 2x Median Akun)", "size_pt": 11.5, "bold": True, "color": prim, "space_after_pt": 4}]
    if anomalies:
        for a in anomalies[:4]:
            anom_lines.append({
                "text": f"- {a.get('Akun', '-')} [{a.get('Format', '-')} | {a.get('Tanggal', '-')}]: {_fmt_num_or_na(a.get('Engagement'))} eng ({a.get('Multiplier', '-')}x median) - {_clean_text(a.get('Caption'), 65)}",
                "size_pt": 9.5,
                "color": "#334155",
            })
    else:
        anom_lines.append({"text": "- Tidak terdeteksi konten breakout >= 2x median pada periode ini.", "size_pt": 10, "color": "#64748B"})
    s5.add_textbox(0.45, 4.72, 12.43, 2.15, anom_lines, fill_hex=soft_bg, line_hex=acc)

    # -------------------------------------------------------------------------
    # SLIDE 6: Brand Identity, Bio Audit & KOL Audience Quality
    # -------------------------------------------------------------------------
    s6 = builder.add_slide(bg_hex="#FFFFFF")
    _pptx_add_chrome_pure(
        s6, builder,
        "5. Audit Identitas Bio & Kualitas Audiens KOL",
        f"Klien: {ctx['client_display']}  |  {ctx['period_label']}",
        ctx, branding, 6, total_pages,
    )
    bio_lines = [{"text": "Audit Kelengkapan Profil & Bio (0-100)", "size_pt": 11.5, "bold": True, "color": prim, "space_after_pt": 4}]
    bio_audits = ((bi.get("brand_identity") or {}).get("bio_audits") or []) if ctx["bi_ok"] else []
    if bio_audits:
        ba0 = bio_audits[0]
        bio_lines.append({
            "text": f"Profil {ba0.get('username', '-')} ({ba0.get('platform', '-')}) - Skor: {_fmt_num_or_na(ba0.get('completeness_score'))}/100",
            "size_pt": 10.5,
            "bold": True,
            "color": acc,
            "space_after_pt": 4,
        })
        for chk in (ba0.get("checks") or [])[:5]:
            bio_lines.append({
                "text": f"- {chk.get('elemen')}: [{chk.get('status')}] {_clean_text(chk.get('saran'), 75)}",
                "size_pt": 9.2,
                "color": "#334155",
            })
    else:
        bio_lines.append({"text": "Snapshot profil/bio belum tersedia (N/A).", "size_pt": 10, "color": "#64748B"})
    s6.add_textbox(0.45, 1.15, 5.75, 5.7, bio_lines, fill_hex="#F8FAFC", line_hex="#CBD5E1")

    kol_status, kol_rows, kol_notes = _kol_summary_rows(ctx["kol"])
    s6.add_textbox(
        6.4,
        1.15,
        6.48,
        0.55,
        [{
            "text": f"Deteksi Fake Engagement & Kualitas Audiens KOL (Status: {kol_status})",
            "size_pt": 11.5,
            "bold": True,
            "color": prim,
        }],
        fill_hex=soft_bg,
        line_hex=acc,
        valign="ctr",
    )
    if kol_rows:
        kol_headers = ["Akun", "Plat", "Foll", "ER", "Foll Skor", "Org Skor", "Indikasi Pod"]
        s6.add_table(6.4, 1.82, 6.48, 3.6, kol_headers, kol_rows, [1.2, 0.65, 0.75, 0.68, 0.75, 0.75, 1.7], prim, font_pt=8.0)
        if kol_notes:
            s6.add_textbox(6.4, 5.55, 6.48, 1.3, [{"text": f"Catatan: {n}", "size_pt": 9, "color": "#334155"} for n in kol_notes[:3]], fill_hex="#F8FAFC", line_hex="#CBD5E1")
    else:
        s6.add_textbox(
            6.4,
            1.82,
            6.48,
            5.03,
            [
                {"text": "Kualitas Audiens KOL: N/A", "size_pt": 13, "bold": True, "color": "#475569", "space_after_pt": 6},
            ] + [{"text": f"- {n}", "size_pt": 10, "color": "#64748B"} for n in kol_notes[:5]],
            fill_hex="#F8FAFC",
            line_hex="#CBD5E1",
        )

    # -------------------------------------------------------------------------
    # SLIDE 7: Competitor Gaps & Concrete Action Plan
    # -------------------------------------------------------------------------
    s7 = builder.add_slide(bg_hex="#FFFFFF")
    _pptx_add_chrome_pure(
        s7, builder,
        "6. Celah Kompetitor & Rencana Eksekusi Konkret",
        f"Klien: {ctx['client_display']}  |  {ctx['period_label']}",
        ctx, branding, 7, total_pages,
    )
    gaps = bi.get("competitor_gaps") or [] if ctx["bi_ok"] else []
    gap_lines = [{"text": "Celah Kompetitor (Competitor Gaps)", "size_pt": 11.5, "bold": True, "color": prim, "space_after_pt": 5}]
    if gaps:
        for g in gaps[:5]:
            gap_lines.append({
                "text": f"- [{g.get('kategori', 'Celah')}] {_clean_text(g.get('temuan'), 145)}",
                "size_pt": 9.5,
                "color": "#334155",
                "space_after_pt": 4,
            })
    else:
        gap_lines.append({"text": "- Belum ada pembanding kompetitor atau celah terdeteksi pada filter ini (N/A).", "size_pt": 10, "color": "#64748B"})
    s7.add_textbox(0.45, 1.15, 4.45, 5.7, gap_lines, fill_hex="#F8FAFC", line_hex="#CBD5E1")

    recs = bi.get("recommendations") or [] if ctx["bi_ok"] else []
    if recs:
        for idx, rec in enumerate(recs[:4]):
            ry = 1.15 + idx * 1.44
            s7.add_rect(5.1, ry, 7.78, 1.32, fill_hex="#FFFFFF", line_hex=acc, line_pt=1.0)
            s7.add_textbox(
                5.2,
                ry + 0.04,
                7.58,
                1.24,
                [
                    {"text": f"[{rec.get('prioritas', idx+1)}] {_clean_text(rec.get('judul'), 85)}", "size_pt": 10.5, "bold": True, "color": prim, "space_after_pt": 2},
                    {"text": f"Alasan: {_clean_text(rec.get('alasan_data'), 135)}", "size_pt": 8.8, "color": "#334155", "space_after_pt": 1.5},
                    {"text": f"Eksekusi: {_clean_text(rec.get('eksekusi'), 145)}", "size_pt": 8.8, "color": "#1E293B", "space_after_pt": 1.5},
                    {"text": f"Waktu Tayang: {_clean_text(rec.get('waktu_tayang'), 70)}", "size_pt": 8.5, "bold": True, "color": acc, "space_after_pt": 0},
                ],
            )
    else:
        s7.add_textbox(
            5.1, 1.15, 7.78, 5.7,
            [{"text": "Rekomendasi konten konkret belum tersedia untuk filter saat ini (N/A).", "size_pt": 11, "color": "#64748B"}],
            fill_hex="#F8FAFC", line_hex="#CBD5E1",
        )

    return builder.to_bytes()


def _build_pptx_python_pptx(
    analytics: Dict[str, Any],
    ctx: Dict[str, Any],
    branding: Dict[str, Any],
) -> bytes:
    """
    Renders the deck via python-pptx when installed, keeping identical structure
    and Zero-Dummy guarantees as the pure-Python OOXML fallback.
    """
    prs = _PptxPresentation()
    prs.slide_width = _PptxInches(13.333)
    prs.slide_height = _PptxInches(7.5)
    blank_layout = prs.slide_layouts[6] if len(prs.slide_layouts) > 6 else prs.slide_layouts[0]

    prim_rgb = _PptxRGBColor(*_hex_to_rgb_tuple(branding["primary_color"]))
    acc_rgb = _PptxRGBColor(*_hex_to_rgb_tuple(branding["accent_color"]))
    soft_rgb = _PptxRGBColor(*_hex_to_rgb_tuple(_blend_hex(branding["accent_color"], 0.90)))
    white_rgb = _PptxRGBColor(255, 255, 255)
    dark_rgb = _PptxRGBColor(30, 41, 59)
    muted_rgb = _PptxRGBColor(100, 116, 139)

    def _add_rect(slide, x, y, w, h, fill_rgb=None, line_rgb=None):
        shp = slide.shapes.add_shape(1, _PptxInches(x), _PptxInches(y), _PptxInches(w), _PptxInches(h))
        if fill_rgb:
            shp.fill.solid()
            shp.fill.fore_color.rgb = fill_rgb
        else:
            shp.fill.background()
        if line_rgb:
            shp.line.color.rgb = line_rgb
        else:
            shp.line.fill.background()
        return shp

    def _add_tb(slide, x, y, w, h, lines, fill_rgb=None, line_rgb=None):
        if fill_rgb or line_rgb:
            _add_rect(slide, x, y, w, h, fill_rgb=fill_rgb, line_rgb=line_rgb)
        tb = slide.shapes.add_textbox(_PptxInches(x + 0.06), _PptxInches(y + 0.04), _PptxInches(w - 0.12), _PptxInches(h - 0.08))
        tf = tb.text_frame
        tf.word_wrap = True
        for i, item in enumerate(lines):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.text = _clean_text(item.get("text", ""))
            p.font.size = _PptxPt(float(item.get("size_pt", 10.5)))
            p.font.bold = bool(item.get("bold", False))
            p.font.italic = bool(item.get("italic", False))
            if item.get("rgb"):
                p.font.color.rgb = item["rgb"]
            else:
                p.font.color.rgb = dark_rgb
            if item.get("align") == "r":
                p.alignment = _PptxAlign.RIGHT
        return tb

    def _add_chrome(slide, title, subtitle, page_num, total_pages):
        _add_rect(slide, 0, 0, 13.333, 0.88, fill_rgb=prim_rgb)
        _add_rect(slide, 0, 0.88, 13.333, 0.05, fill_rgb=acc_rgb)
        _add_tb(
            slide, 0.45, 0.10, 10.2, 0.72,
            [
                {"text": title, "size_pt": 18, "bold": True, "rgb": white_rgb},
                {"text": subtitle, "size_pt": 10, "rgb": _PptxRGBColor(203, 213, 225)},
            ],
        )
        if branding["logo_bytes"]:
            lw, lh = _get_png_size(branding["logo_bytes"])
            fw, fh = _fit_box(lw, lh, 1.75, 0.65)
            slide.shapes.add_picture(
                io.BytesIO(branding["logo_bytes"]),
                _PptxInches(13.05 - fw),
                _PptxInches(0.11 + (0.65 - fh) / 2.0),
                width=_PptxInches(fw),
                height=_PptxInches(fh),
            )
        _add_rect(slide, 0, 7.12, 13.333, 0.38, fill_rgb=_PptxRGBColor(241, 245, 249))
        _add_tb(slide, 0.45, 7.14, 8.5, 0.32, [{"text": f"{ctx['agency_name']}  |  {ctx['footer_text']}", "size_pt": 8.5, "rgb": muted_rgb}])
        _add_tb(slide, 9.2, 7.14, 3.75, 0.32, [{"text": f"{ctx['client_display']}  |  Halaman {page_num}/{total_pages}", "size_pt": 8.5, "rgb": muted_rgb, "align": "r"}])

    def _add_tbl(slide, x, y, w, h, headers, rows, widths):
        tbl_shape = slide.shapes.add_table(1 + len(rows), len(headers), _PptxInches(x), _PptxInches(y), _PptxInches(w), _PptxInches(h))
        tbl = tbl_shape.table
        for ci, cw in enumerate(widths):
            tbl.columns[ci].width = _PptxInches(cw)
        for ci, h_txt in enumerate(headers):
            c = tbl.cell(0, ci)
            c.text = _clean_text(h_txt)
            c.fill.solid()
            c.fill.fore_color.rgb = prim_rgb
            for p in c.text_frame.paragraphs:
                p.font.size = _PptxPt(9)
                p.font.bold = True
                p.font.color.rgb = white_rgb
        for ri, r in enumerate(rows, start=1):
            for ci in range(len(headers)):
                c = tbl.cell(ri, ci)
                c.text = _clean_text(r[ci] if ci < len(r) else "")
                for p in c.text_frame.paragraphs:
                    p.font.size = _PptxPt(8.5)
                    p.font.color.rgb = dark_rgb

    if not ctx["has_data"]:
        s1 = prs.slides.add_slide(blank_layout)
        _add_chrome(s1, f"Laporan Analitik Media Sosial - {ctx['client_display']}", f"Scope: {ctx['period_label']}  |  {ctx['generated_at']}", 1, 1)
        _add_tb(
            s1, 1.1, 2.0, 11.1, 3.3,
            [
                {"text": "Belum Ada Data Postingan pada Filter Aktif", "size_pt": 20, "bold": True, "rgb": prim_rgb},
                {"text": f"Tidak ditemukan postingan nyata untuk workspace '{ctx['workspace_name']}' pada filter '{ctx['period_label']}'.", "size_pt": 12.5, "rgb": dark_rgb},
                {"text": "Strict Zero-Dummy Policy: laporan tidak memalsukan angka placeholder.", "size_pt": 11, "rgb": muted_rgb},
            ],
            fill_rgb=white_rgb, line_rgb=acc_rgb,
        )
        out = io.BytesIO()
        prs.save(out)
        return out.getvalue()

    total_pages = 7
    k = ctx["kpis"]
    own_s = ctx["own_s"]
    comp_s = ctx["comp_s"]
    bi = ctx["bi"]

    # Slide 1
    s1 = prs.slides.add_slide(blank_layout)
    _add_rect(s1, 0, 0, 13.333, 7.5, fill_rgb=prim_rgb)
    _add_rect(s1, 0, 0, 0.32, 7.5, fill_rgb=acc_rgb)
    if branding["logo_bytes"]:
        _add_rect(s1, 0.85, 0.65, 2.7, 1.05, fill_rgb=white_rgb)
        lw, lh = _get_png_size(branding["logo_bytes"])
        fw, fh = _fit_box(lw, lh, 2.45, 0.85)
        s1.shapes.add_picture(io.BytesIO(branding["logo_bytes"]), _PptxInches(0.85 + (2.7 - fw) / 2.0), _PptxInches(0.65 + (1.05 - fh) / 2.0), width=_PptxInches(fw), height=_PptxInches(fh))
    _add_tb(
        s1, 0.85, 2.0, 11.5, 2.5,
        [
            {"text": ctx["agency_name"].upper(), "size_pt": 12, "bold": True, "rgb": _PptxRGBColor(125, 211, 252)},
            {"text": "Social Intelligence & Brand Strategy Deck", "size_pt": 28, "bold": True, "rgb": white_rgb},
            {"text": f"Klien / Workspace: {ctx['client_display']}", "size_pt": 17, "bold": True, "rgb": _PptxRGBColor(226, 232, 240)},
            {"text": f"Cakupan / Periode: {ctx['period_label']}  |  Dibuat: {ctx['generated_at']}", "size_pt": 11, "rgb": _PptxRGBColor(203, 213, 225)},
        ],
    )
    _add_tb(
        s1, 0.85, 5.75, 11.6, 1.1,
        [
            {"text": f"KARAKTER BRANDING: {ctx['archetype_title']}", "size_pt": 13, "bold": True, "rgb": white_rgb},
            {"text": ctx["archetype_reason"] or "Analisis berbasis data nyata database workspace.", "size_pt": 10.5, "rgb": _PptxRGBColor(203, 213, 225)},
        ],
    )

    # Slide 2
    s2 = prs.slides.add_slide(blank_layout)
    _add_chrome(s2, "1. Ringkasan KPI Eksekutif & Benchmark Kompetitif", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", 2, total_pages)
    er_disp = _resolve_er_display(analytics, k.get("avg_engagement_rate"))
    for idx, (lbl, val, sub) in enumerate([
        ("Total Konten", _fmt_num_or_na(k.get("total_posts")), f"{_fmt_num_or_na(k.get('post_per_week'))} post/minggu"),
        ("Total Engagement", _fmt_num_or_na(k.get("total_engagement")), f"Median: {_fmt_num_or_na(k.get('median_engagement'))}/post"),
        ("Avg Engagement Rate", er_disp, f"Followers: {_fmt_num_or_na(k.get('total_followers'))}" if _safe_int(k.get("total_followers"), 0) > 0 else "Followers: N/A"),
        ("Percakapan & SLA", _fmt_num_or_na(k.get("total_talk_captured")), f"Response Rate: {_fmt_num_or_na(k.get('admin_response_rate'), '%', decimals=1)}"),
    ]):
        _add_tb(s2, 0.45 + idx * 3.15, 1.15, 2.98, 1.32, [
            {"text": lbl, "size_pt": 10, "bold": True, "rgb": muted_rgb},
            {"text": val, "size_pt": 21, "bold": True, "rgb": prim_rgb},
            {"text": sub, "size_pt": 9, "rgb": dark_rgb},
        ], fill_rgb=soft_rgb, line_rgb=acc_rgb)
    _add_tbl(
        s2, 0.45, 2.68, 12.43, 1.35,
        ["Grup Akun", "Post", "SOE (%)", "SOV (%)", "Median Eng", "Avg ER (%)", "Response Rate"],
        [
            ["Brand Sendiri", _fmt_num_or_na(own_s.get("total_posts")), _fmt_num_or_na(own_s.get("share_of_engagement"), "%", 1), _fmt_num_or_na(own_s.get("share_of_voice"), "%", 1), _fmt_num_or_na(own_s.get("median_engagement")), _fmt_num_or_na(own_s.get("avg_engagement_rate"), "%", 2), _fmt_num_or_na(own_s.get("admin_response_rate"), "%", 1)],
            ["Kompetitor", _fmt_num_or_na(comp_s.get("total_posts")), _fmt_num_or_na(comp_s.get("share_of_engagement"), "%", 1), _fmt_num_or_na(comp_s.get("share_of_voice"), "%", 1), _fmt_num_or_na(comp_s.get("median_engagement")), _fmt_num_or_na(comp_s.get("avg_engagement_rate"), "%", 2), _fmt_num_or_na(comp_s.get("admin_response_rate"), "%", 1)],
        ],
        [2.43, 1.2, 1.5, 1.5, 1.8, 1.9, 2.1],
    )
    acc_df = analytics.get("account_comparison_df")
    if isinstance(acc_df, pd.DataFrame) and not acc_df.empty:
        acc_rows = []
        for _, r in acc_df.head(5).iterrows():
            foll_v = r.get("Followers")
            acc_rows.append([
                _clean_text(r.get("Akun"), 24), _clean_text(r.get("Tipe"), 14), _fmt_num_or_na(foll_v),
                _fmt_num_or_na(r.get("Jumlah Post")), _fmt_num_or_na(r.get("Median Eng")),
                _fmt_num_or_na(r.get("Share of Eng (%)"), "%", 1),
                _resolve_er_display(analytics, r.get("Avg ER (%)"), followers_val=foll_v),
                _fmt_num_or_na(r.get("Response Rate (%)"), "%", 1),
            ])
        _add_tbl(s2, 0.45, 4.18, 12.43, 2.35, ["Akun", "Tipe", "Followers", "Post", "Median Eng", "SOE (%)", "Avg ER (%)", "Resp Rate"], acc_rows, [2.5, 1.6, 1.4, 0.9, 1.5, 1.4, 1.5, 1.63])
    if ctx["missing_followers"]:
        _add_tb(s2, 0.45, 6.64, 12.43, 0.4, [{"text": f"Catatan Validitas Data: Snapshot followers belum tersedia untuk {', '.join(ctx['missing_followers'])} -> Avg ER ditandai N/A.", "size_pt": 9, "italic": True, "rgb": _PptxRGBColor(180, 83, 9)}])

    # Slide 3
    s3 = prs.slides.add_slide(blank_layout)
    _add_chrome(s3, "2. Tren Performa, Bauran Format & Waktu Terbaik (WIB)", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", 3, total_pages)
    trend_png = _make_trend_chart_png(analytics.get("timeline_df"), branding["primary_color"], branding["accent_color"])
    if trend_png:
        s3.shapes.add_picture(io.BytesIO(trend_png), _PptxInches(0.45), _PptxInches(1.15), width=_PptxInches(7.1), height=_PptxInches(3.25))
    else:
        _add_tb(s3, 0.45, 1.15, 7.1, 3.25, [{"text": "Data timeline harian belum tersedia (N/A).", "size_pt": 11, "rgb": muted_rgb}], fill_rgb=_PptxRGBColor(248, 250, 252))
    fmt_df = analytics.get("format_comparison_df")
    if isinstance(fmt_df, pd.DataFrame) and not fmt_df.empty:
        fmt_rows = [[_clean_text(r.get("Format"), 14), _fmt_num_or_na(r.get("Jumlah Post")), _fmt_num_or_na(r.get("Median Engagement", r.get("Rata-rata Engagement"))), _fmt_num_or_na(r.get("Rata-rata Views")), _resolve_er_display(analytics, r.get("Rata-rata ER (%)"))] for _, r in fmt_df.head(6).iterrows()]
        _add_tbl(s3, 7.75, 1.15, 5.13, 3.25, ["Format", "Post", "Med Eng", "Avg Views", "Avg ER (%)"], fmt_rows, [1.15, 0.75, 1.05, 1.15, 1.03])
    else:
        _add_tb(s3, 7.75, 1.15, 5.13, 3.25, [{"text": "Ringkasan format konten belum tersedia (N/A).", "size_pt": 11, "rgb": muted_rgb}], fill_rgb=_PptxRGBColor(248, 250, 252))
    bt_df = analytics.get("best_time_df")
    bd_df = analytics.get("best_day_df")
    h_lines = [{"text": "Jam Tayang Terbaik (WIB)", "size_pt": 11.5, "bold": True, "rgb": prim_rgb}]
    if isinstance(bt_df, pd.DataFrame) and not bt_df.empty:
        col_h = "Median Engagement" if "Median Engagement" in bt_df.columns else "Rata-rata Engagement"
        bt_sorted = bt_df.sort_values(col_h, ascending=False, na_position="last") if col_h in bt_df.columns else bt_df
        for _, r in bt_sorted.head(4).iterrows():
            jam_v = _safe_optional_int(r.get("Jam (WIB)"))
            jam_s = f"{jam_v:02d}:00 WIB" if jam_v is not None else "N/A"
            med_s = _fmt_num_or_na(r.get(col_h)) if col_h in r else "N/A"
            cnt_s = _fmt_num_or_na(_safe_optional_int(r.get("Jumlah Post")))
            h_lines.append({"text": f"- {jam_s} : Median {med_s} eng ({cnt_s} post)", "size_pt": 10})
    else:
        h_lines.append({"text": "- Data jam tayang belum tersedia (N/A).", "size_pt": 10, "rgb": muted_rgb})
    _add_tb(s3, 0.45, 4.62, 6.1, 2.2, h_lines, fill_rgb=_PptxRGBColor(248, 250, 252))
    d_lines = [{"text": "Hari Tayang Terbaik & Ritme Konten", "size_pt": 11.5, "bold": True, "rgb": prim_rgb}]
    if isinstance(bd_df, pd.DataFrame) and not bd_df.empty:
        col_d = "Median Engagement" if "Median Engagement" in bd_df.columns else "Rata-rata Engagement"
        bd_sorted = bd_df.sort_values(col_d, ascending=False, na_position="last") if col_d in bd_df.columns else bd_df
        for _, r in bd_sorted.head(4).iterrows():
            hari_s = _clean_text(r.get("Hari")) or "N/A"
            med_s = _fmt_num_or_na(r.get(col_d)) if col_d in r else "N/A"
            cnt_s = _fmt_num_or_na(_safe_optional_int(r.get("Jumlah Post")))
            d_lines.append({"text": f"- {hari_s} : Median {med_s} eng ({cnt_s} post)", "size_pt": 10})
    else:
        d_lines.append({"text": "- Data hari tayang belum tersedia (N/A).", "size_pt": 10, "rgb": muted_rgb})
    if ctx["bi_ok"]:
        cs = bi["content_strategy"]
        d_lines.append({"text": f"Ritme: {cs.get('rhythm_label', 'N/A')} | Tone: {cs.get('tone_of_voice', 'N/A')}", "size_pt": 9.5, "bold": True, "rgb": acc_rgb})
    _add_tb(s3, 6.78, 4.62, 6.1, 2.2, d_lines, fill_rgb=_PptxRGBColor(248, 250, 252))

    # Slide 4
    s4 = prs.slides.add_slide(blank_layout)
    _add_chrome(s4, "3. Sentimen, POV Peluang Bisnis & Topik Audiens", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", 4, total_pages)
    sent_png = _make_sentiment_chart_png(analytics.get("sentiment_counts") or {}, branding["primary_color"], branding["accent_color"])
    if sent_png:
        s4.shapes.add_picture(io.BytesIO(sent_png), _PptxInches(0.45), _PptxInches(1.15), width=_PptxInches(5.95), height=_PptxInches(2.8))
    else:
        _add_tb(s4, 0.45, 1.15, 5.95, 2.8, [{"text": "Belum ada komentar audiens (N/A).", "size_pt": 11, "rgb": muted_rgb}], fill_rgb=_PptxRGBColor(248, 250, 252))
    pillar_df = (bi.get("content_strategy") or {}).get("pillar_df") if ctx["bi_ok"] else None
    pil_png = _make_pillar_chart_png(pillar_df, branding["primary_color"], branding["accent_color"])
    if pil_png:
        s4.shapes.add_picture(io.BytesIO(pil_png), _PptxInches(6.65), _PptxInches(1.15), width=_PptxInches(6.23), height=_PptxInches(2.8))
    else:
        _add_tb(s4, 6.65, 1.15, 6.23, 2.8, [{"text": "Distribusi Content Pillar belum tersedia (N/A).", "size_pt": 11, "rgb": muted_rgb}], fill_rgb=_PptxRGBColor(248, 250, 252))
    pov = analytics.get("pov_sentiment_counts") or {}
    pov_clean = {pk: _safe_int(pv, 0) for pk, pv in pov.items()}
    pov_lines = [{"text": "POV Peluang Bisnis & Persepsi Kompetitif", "size_pt": 11.5, "bold": True, "rgb": prim_rgb}]
    if pov_clean and sum(pov_clean.values()) > 0:
        for pk, pv in pov_clean.items():
            pov_lines.append({"text": f"- {pk}: {pv} komentar", "size_pt": 10})
    else:
        pov_lines.append({"text": "- Belum ada klasifikasi POV komentar audiens (N/A).", "size_pt": 10, "rgb": muted_rgb})
    _add_tb(s4, 0.45, 4.15, 5.95, 2.75, pov_lines, fill_rgb=_PptxRGBColor(248, 250, 252))
    topic_df = analytics.get("topic_counts_df")
    kw_df = analytics.get("top_keywords_df")
    tk_lines = [{"text": "Topik & Kata Kunci Dominan Komentar", "size_pt": 11.5, "bold": True, "rgb": prim_rgb}]
    tk_lines.append({"text": "Topik: " + (", ".join([f"{_clean_text(r.get('Topik')) or 'N/A'} ({_fmt_num_or_na(_safe_optional_int(r.get('Jumlah')))})" for _, r in topic_df.head(5).iterrows()]) if isinstance(topic_df, pd.DataFrame) and not topic_df.empty else "N/A"), "size_pt": 10, "bold": True})
    tk_lines.append({"text": "Kata Kunci: " + (", ".join([f"{_clean_text(r.get('Kata Kunci')) or 'N/A'} ({_fmt_num_or_na(_safe_optional_int(r.get('Total')))})" for _, r in kw_df.head(10).iterrows()]) if isinstance(kw_df, pd.DataFrame) and not kw_df.empty else "N/A"), "size_pt": 10})
    _add_tb(s4, 6.65, 4.15, 6.23, 2.75, tk_lines, fill_rgb=_PptxRGBColor(248, 250, 252))

    # Slide 5
    s5 = prs.slides.add_slide(blank_layout)
    _add_chrome(s5, "4. Top Konten & Lonjakan Breakout (>= 2x Median)", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", 5, total_pages)
    top_df = analytics.get("top_posts_df")
    if isinstance(top_df, pd.DataFrame) and not top_df.empty:
        tp_rows = [[_clean_text(r.get("Akun"), 20), _clean_text(r.get("Format"), 10), _clean_text(r.get("Tanggal Jam (WIB)"), 16), _fmt_num_or_na(r.get("Likes")), _fmt_num_or_na(r.get("Komentar")), _fmt_num_or_na(r.get("Engagement")), _clean_text(r.get("Caption"), 48)] for _, r in top_df.head(6).iterrows()]
        _add_tbl(s5, 0.45, 1.15, 12.43, 3.4, ["Akun", "Format", "Tanggal (WIB)", "Likes", "Komen", "Engagement", "Cuplikan Caption"], tp_rows, [1.8, 0.9, 1.5, 0.9, 0.9, 1.2, 5.23])
    else:
        _add_tb(s5, 0.45, 1.15, 12.43, 3.4, [{"text": "Belum ada daftar top konten (N/A).", "size_pt": 11, "rgb": muted_rgb}], fill_rgb=_PptxRGBColor(248, 250, 252))
    anomalies = analytics.get("anomalies") or []
    anom_lines = [{"text": "Konten Breakout (Lonjakan >= 2x Median Akun)", "size_pt": 11.5, "bold": True, "rgb": prim_rgb}]
    if anomalies:
        for a in anomalies[:4]:
            anom_lines.append({"text": f"- {a.get('Akun', '-')} [{a.get('Format', '-')} | {a.get('Tanggal', '-')}]: {_fmt_num_or_na(a.get('Engagement'))} eng ({a.get('Multiplier', '-')}x median) - {_clean_text(a.get('Caption'), 65)}", "size_pt": 9.5})
    else:
        anom_lines.append({"text": "- Tidak terdeteksi konten breakout >= 2x median pada periode ini.", "size_pt": 10, "rgb": muted_rgb})
    _add_tb(s5, 0.45, 4.72, 12.43, 2.15, anom_lines, fill_rgb=soft_rgb, line_rgb=acc_rgb)

    # Slide 6
    s6 = prs.slides.add_slide(blank_layout)
    _add_chrome(s6, "5. Audit Identitas Bio & Kualitas Audiens KOL", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", 6, total_pages)
    bio_lines = [{"text": "Audit Kelengkapan Profil & Bio (0-100)", "size_pt": 11.5, "bold": True, "rgb": prim_rgb}]
    bio_audits = ((bi.get("brand_identity") or {}).get("bio_audits") or []) if ctx["bi_ok"] else []
    if bio_audits:
        ba0 = bio_audits[0]
        bio_lines.append({"text": f"Profil {ba0.get('username', '-')} ({ba0.get('platform', '-')}) - Skor: {_fmt_num_or_na(ba0.get('completeness_score'))}/100", "size_pt": 10.5, "bold": True, "rgb": acc_rgb})
        for chk in (ba0.get("checks") or [])[:5]:
            bio_lines.append({"text": f"- {chk.get('elemen')}: [{chk.get('status')}] {_clean_text(chk.get('saran'), 75)}", "size_pt": 9.2})
    else:
        bio_lines.append({"text": "Snapshot profil/bio belum tersedia (N/A).", "size_pt": 10, "rgb": muted_rgb})
    _add_tb(s6, 0.45, 1.15, 5.75, 5.7, bio_lines, fill_rgb=_PptxRGBColor(248, 250, 252))
    kol_status, kol_rows, kol_notes = _kol_summary_rows(ctx["kol"])
    _add_tb(s6, 6.4, 1.15, 6.48, 0.55, [{"text": f"Deteksi Fake Engagement & Kualitas Audiens KOL (Status: {kol_status})", "size_pt": 11.5, "bold": True, "rgb": prim_rgb}], fill_rgb=soft_rgb, line_rgb=acc_rgb)
    if kol_rows:
        _add_tbl(s6, 6.4, 1.82, 6.48, 3.6, ["Akun", "Plat", "Foll", "ER", "Foll Skor", "Org Skor", "Indikasi Pod"], kol_rows, [1.2, 0.65, 0.75, 0.68, 0.75, 0.75, 1.7])
        if kol_notes:
            _add_tb(s6, 6.4, 5.55, 6.48, 1.3, [{"text": f"Catatan: {n}", "size_pt": 9} for n in kol_notes[:3]], fill_rgb=_PptxRGBColor(248, 250, 252))
    else:
        _add_tb(s6, 6.4, 1.82, 6.48, 5.03, [{"text": "Kualitas Audiens KOL: N/A", "size_pt": 13, "bold": True, "rgb": muted_rgb}] + [{"text": f"- {n}", "size_pt": 10, "rgb": muted_rgb} for n in kol_notes[:5]], fill_rgb=_PptxRGBColor(248, 250, 252))

    # Slide 7
    s7 = prs.slides.add_slide(blank_layout)
    _add_chrome(s7, "6. Celah Kompetitor & Rencana Eksekusi Konkret", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", 7, total_pages)
    gaps = bi.get("competitor_gaps") or [] if ctx["bi_ok"] else []
    g_lines = [{"text": "Celah Kompetitor (Competitor Gaps)", "size_pt": 11.5, "bold": True, "rgb": prim_rgb}]
    if gaps:
        for g in gaps[:5]:
            g_lines.append({"text": f"- [{g.get('kategori', 'Celah')}] {_clean_text(g.get('temuan'), 145)}", "size_pt": 9.5})
    else:
        g_lines.append({"text": "- Belum ada pembanding kompetitor pada filter ini (N/A).", "size_pt": 10, "rgb": muted_rgb})
    _add_tb(s7, 0.45, 1.15, 4.45, 5.7, g_lines, fill_rgb=_PptxRGBColor(248, 250, 252))
    recs = bi.get("recommendations") or [] if ctx["bi_ok"] else []
    if recs:
        for idx, rec in enumerate(recs[:4]):
            ry = 1.15 + idx * 1.44
            _add_tb(s7, 5.1, ry, 7.78, 1.32, [
                {"text": f"[{rec.get('prioritas', idx+1)}] {_clean_text(rec.get('judul'), 85)}", "size_pt": 10.5, "bold": True, "rgb": prim_rgb},
                {"text": f"Alasan: {_clean_text(rec.get('alasan_data'), 135)}", "size_pt": 8.8},
                {"text": f"Eksekusi: {_clean_text(rec.get('eksekusi'), 145)}", "size_pt": 8.8},
                {"text": f"Waktu Tayang: {_clean_text(rec.get('waktu_tayang'), 70)}", "size_pt": 8.5, "bold": True, "rgb": acc_rgb},
            ], fill_rgb=white_rgb, line_rgb=acc_rgb)
    else:
        _add_tb(s7, 5.1, 1.15, 7.78, 5.7, [{"text": "Rekomendasi konten konkret belum tersedia (N/A).", "size_pt": 11, "rgb": muted_rgb}], fill_rgb=_PptxRGBColor(248, 250, 252))

    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def build_pptx_report(
    analytics: Dict[str, Any],
    workspace_name: str,
    period_label: str,
    branding: Optional[Dict[str, Any]] = None,
    _force_pure_ooxml: bool = False,
) -> bytes:
    """
    Builds a white-label PowerPoint (.pptx) executive deck strictly from real
    analytics. Uses python-pptx when installed unless _force_pure_ooxml=True,
    and falls back cleanly to the pure-Python ECMA-376 OOXML ZIP generator.
    """
    clean_brand = validate_branding(branding)
    ctx = _extract_deck_context(analytics or {}, workspace_name, period_label, clean_brand)
    if _HAS_PYTHON_PPTX and not _force_pure_ooxml:
        return _build_pptx_python_pptx(analytics or {}, ctx, clean_brand)
    return _build_pptx_pure_ooxml(analytics or {}, ctx, clean_brand)


# =============================================================================
# LANDSCAPE A4 VECTOR PDF GENERATOR (PYMUPDF / FITZ)
# =============================================================================

_PDF_W = 842.0  # Landscape A4 width (pt)
_PDF_H = 595.0  # Landscape A4 height (pt)


def _pdf_draw_chrome(
    page: fitz.Page,
    title: str,
    subtitle: str,
    ctx: Dict[str, Any],
    branding: Dict[str, Any],
    page_num: int,
    total_pages: int,
) -> None:
    prim = _hex_to_fitz_rgb(branding["primary_color"])
    acc = _hex_to_fitz_rgb(branding["accent_color"])

    # Header bar + accent strip
    page.draw_rect(fitz.Rect(0, 0, _PDF_W, 60), color=prim, fill=prim)
    page.draw_rect(fitz.Rect(0, 60, _PDF_W, 64), color=acc, fill=acc)

    page.insert_textbox(
        fitz.Rect(28, 10, 660, 34),
        _pdf_safe_text(title, 95),
        fontsize=14.5,
        fontname="hebo",
        color=(1, 1, 1),
    )
    page.insert_textbox(
        fitz.Rect(28, 34, 660, 54),
        _pdf_safe_text(subtitle, 115),
        fontsize=9.0,
        fontname="helv",
        color=(0.82, 0.88, 0.94),
    )

    if branding["logo_bytes"]:
        lw, lh = _get_png_size(branding["logo_bytes"])
        fw, fh = _fit_box(lw, lh, 120.0, 44.0)
        x0 = _PDF_W - 24.0 - fw
        y0 = 8.0 + (44.0 - fh) / 2.0
        page.insert_image(fitz.Rect(x0, y0, x0 + fw, y0 + fh), stream=branding["logo_bytes"])

    # Footer bar
    page.draw_rect(fitz.Rect(0, _PDF_H - 28, _PDF_W, _PDF_H), color=(0.95, 0.97, 0.98), fill=(0.95, 0.97, 0.98))
    page.insert_text(
        fitz.Point(28, _PDF_H - 10),
        _pdf_safe_text(f"{ctx['agency_name']}  |  {ctx['footer_text']}", 95),
        fontsize=8.0,
        fontname="helv",
        color=(0.35, 0.42, 0.50),
    )
    page.insert_textbox(
        fitz.Rect(520, _PDF_H - 24, _PDF_W - 28, _PDF_H - 4),
        _pdf_safe_text(f"{ctx['client_display']}  |  Halaman {page_num}/{total_pages}", 70),
        fontsize=8.0,
        fontname="helv",
        color=(0.35, 0.42, 0.50),
        align=fitz.TEXT_ALIGN_RIGHT,
    )


def _pdf_draw_box(
    page: fitz.Page,
    rect: fitz.Rect,
    fill_rgb: Tuple[float, float, float] = (0.97, 0.98, 0.99),
    border_rgb: Tuple[float, float, float] = (0.80, 0.84, 0.89),
    width: float = 0.8,
) -> None:
    page.draw_rect(rect, color=border_rgb, fill=fill_rgb, width=width)


def _pdf_draw_wrapped_lines(
    page: fitz.Page,
    x: float,
    y_start: float,
    max_w: float,
    max_y: float,
    items: List[Tuple[str, float, bool, Tuple[float, float, float]]],
    line_gap: float = 3.0,
) -> float:
    """Draws wrapped paragraphs cleanly inside [x, x+max_w] up to max_y."""
    y = y_start
    for text, fsize, is_bold, color in items:
        safe = _pdf_safe_text(text)
        if not safe:
            y += fsize * 0.6
            continue
        approx_chars = max(18, int(max_w / (fsize * 0.50)))
        wrapped = textwrap.wrap(safe, width=approx_chars, break_long_words=True) or [safe]
        fname = "hebo" if is_bold else "helv"
        for ln in wrapped:
            if y + fsize + 2 > max_y:
                return y
            page.insert_text(fitz.Point(x, y + fsize), ln, fontsize=fsize, fontname=fname, color=color)
            y += fsize + line_gap
        y += 2.0
    return y


def _pdf_draw_table(
    page: fitz.Page,
    x: float,
    y: float,
    col_widths: List[float],
    headers: List[str],
    rows: List[List[str]],
    header_rgb: Tuple[float, float, float],
    row_h: float = 20.0,
    font_size: float = 7.8,
) -> float:
    total_w = sum(col_widths)
    # Header
    page.draw_rect(fitz.Rect(x, y, x + total_w, y + row_h), color=header_rgb, fill=header_rgb)
    cx = x
    for ci, h_txt in enumerate(headers):
        cw = col_widths[ci]
        max_ch = max(6, int((cw - 8) / (font_size * 0.52)))
        page.insert_textbox(
            fitz.Rect(cx + 4, y + 4, cx + cw - 4, y + row_h - 2),
            _pdf_safe_text(h_txt, max_ch),
            fontsize=font_size,
            fontname="hebo",
            color=(1, 1, 1),
        )
        cx += cw

    cur_y = y + row_h
    for r_idx, row in enumerate(rows):
        bg = (0.97, 0.98, 0.99) if r_idx % 2 == 1 else (1, 1, 1)
        page.draw_rect(fitz.Rect(x, cur_y, x + total_w, cur_y + row_h), color=(0.82, 0.85, 0.89), fill=bg, width=0.5)
        cx = x
        for ci in range(len(headers)):
            cw = col_widths[ci]
            val = row[ci] if ci < len(row) else ""
            max_ch = max(6, int((cw - 8) / (font_size * 0.52)))
            page.insert_textbox(
                fitz.Rect(cx + 4, cur_y + 4, cx + cw - 4, cur_y + row_h - 2),
                _pdf_safe_text(val, max_ch),
                fontsize=font_size,
                fontname="helv",
                color=(0.12, 0.16, 0.23),
            )
            cx += cw
        cur_y += row_h
    return cur_y


def build_pdf_report(
    analytics: Dict[str, Any],
    workspace_name: str,
    period_label: str,
    branding: Optional[Dict[str, Any]] = None,
) -> bytes:
    """
    Builds a landscape A4 (842x595) multi-page white-label vector PDF report
    using PyMuPDF (fitz) and matplotlib charts, strictly grounded in real data.
    """
    clean_brand = validate_branding(branding)
    ctx = _extract_deck_context(analytics or {}, workspace_name, period_label, clean_brand)
    prim = _hex_to_fitz_rgb(clean_brand["primary_color"])
    acc = _hex_to_fitz_rgb(clean_brand["accent_color"])
    soft_bg = _hex_to_fitz_rgb(_blend_hex(clean_brand["accent_color"], 0.90))
    dark = (0.12, 0.16, 0.23)
    muted = (0.39, 0.45, 0.55)

    doc = fitz.open()
    try:
        if not ctx["has_data"]:
            p1 = doc.new_page(width=_PDF_W, height=_PDF_H)
            _pdf_draw_chrome(
                p1,
                f"Laporan Analitik Media Sosial - {ctx['client_display']}",
                f"Scope: {ctx['period_label']}  |  {ctx['generated_at']}",
                ctx,
                clean_brand,
                1,
                1,
            )
            box = fitz.Rect(65, 160, _PDF_W - 65, 410)
            _pdf_draw_box(p1, box, fill_rgb=(1, 1, 1), border_rgb=acc, width=1.4)
            _pdf_draw_wrapped_lines(
                p1,
                88,
                195,
                _PDF_W - 176,
                390,
                [
                    ("Belum Ada Data Postingan pada Filter Aktif", 18.0, True, prim),
                    (
                        f"Tidak ditemukan postingan nyata untuk workspace '{ctx['workspace_name']}' "
                        f"pada cakupan filter '{ctx['period_label']}'.",
                        11.5,
                        False,
                        dark,
                    ),
                    (
                        "Sesuai Strict Zero-Dummy Policy, laporan tidak menampilkan metrik placeholder atau angka rekayasa. "
                        "Silakan tarik data melalui Manage Objects / Tarik Ulang Data atau perluas rentang filter.",
                        10.5,
                        False,
                        muted,
                    ),
                ],
                line_gap=5.0,
            )
            return doc.tobytes(deflate=True)

        total_pages = 7
        k = ctx["kpis"]
        own_s = ctx["own_s"]
        comp_s = ctx["comp_s"]
        bi = ctx["bi"]

        # ---------------------------------------------------------------------
        # PAGE 1: Cover Page
        # ---------------------------------------------------------------------
        p1 = doc.new_page(width=_PDF_W, height=_PDF_H)
        p1.draw_rect(fitz.Rect(0, 0, _PDF_W, _PDF_H), color=prim, fill=prim)
        p1.draw_rect(fitz.Rect(0, 0, 22, _PDF_H), color=acc, fill=acc)
        p1.draw_rect(fitz.Rect(22, 425, _PDF_W, 430), color=acc, fill=acc)

        if clean_brand["logo_bytes"]:
            p1.draw_rect(fitz.Rect(55, 48, 225, 118), color=(1, 1, 1), fill=(1, 1, 1))
            lw, lh = _get_png_size(clean_brand["logo_bytes"])
            fw, fh = _fit_box(lw, lh, 152.0, 56.0)
            x0 = 55.0 + (170.0 - fw) / 2.0
            y0 = 48.0 + (70.0 - fh) / 2.0
            p1.insert_image(fitz.Rect(x0, y0, x0 + fw, y0 + fh), stream=clean_brand["logo_bytes"])

        _pdf_draw_wrapped_lines(
            p1,
            55,
            155,
            _PDF_W - 110,
            405,
            [
                (ctx["agency_name"].upper(), 11.0, True, (0.49, 0.83, 0.99)),
                ("Social Intelligence & Brand Strategy Report", 26.0, True, (1, 1, 1)),
                (f"Klien / Workspace: {ctx['client_display']}", 15.0, True, (0.89, 0.93, 0.97)),
                (f"Cakupan / Periode: {ctx['period_label']}  |  Dibuat: {ctx['generated_at']}", 10.5, False, (0.80, 0.85, 0.90)),
            ],
            line_gap=5.0,
        )
        _pdf_draw_wrapped_lines(
            p1,
            55,
            450,
            _PDF_W - 110,
            545,
            [
                (f"KARAKTER BRANDING: {ctx['archetype_title']}", 12.0, True, (1, 1, 1)),
                (ctx["archetype_reason"] or "Analisis berbasis data nyata database workspace.", 10.0, False, (0.80, 0.85, 0.90)),
            ],
            line_gap=4.0,
        )
        p1.insert_text(
            fitz.Point(55, _PDF_H - 22),
            _pdf_safe_text(f"{ctx['agency_name']}  |  {ctx['footer_text']}", 95),
            fontsize=8.5,
            fontname="helv",
            color=(0.65, 0.72, 0.80),
        )

        # ---------------------------------------------------------------------
        # PAGE 2: Executive KPI & Benchmark Summary
        # ---------------------------------------------------------------------
        p2 = doc.new_page(width=_PDF_W, height=_PDF_H)
        _pdf_draw_chrome(p2, "1. Ringkasan KPI Eksekutif & Benchmark Kompetitif", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", ctx, clean_brand, 2, total_pages)
        er_disp = _resolve_er_display(analytics, k.get("avg_engagement_rate"))
        cards = [
            ("Total Konten", _fmt_num_or_na(k.get("total_posts")), f"{_fmt_num_or_na(k.get('post_per_week'))} post/minggu"),
            ("Total Engagement", _fmt_num_or_na(k.get("total_engagement")), f"Median: {_fmt_num_or_na(k.get('median_engagement'))}/post"),
            ("Avg Engagement Rate", er_disp, f"Followers: {_fmt_num_or_na(k.get('total_followers'))}" if _safe_int(k.get("total_followers"), 0) > 0 else "Followers: N/A"),
            ("Percakapan & SLA", _fmt_num_or_na(k.get("total_talk_captured")), f"Response Rate: {_fmt_num_or_na(k.get('admin_response_rate'), '%', decimals=1)}"),
        ]
        card_w = 186.0
        for idx, (lbl, val, sub) in enumerate(cards):
            cx = 28.0 + idx * (card_w + 14.0)
            _pdf_draw_box(p2, fitz.Rect(cx, 82, cx + card_w, 164), fill_rgb=soft_bg, border_rgb=acc, width=0.9)
            p2.insert_text(fitz.Point(cx + 10, 100), _pdf_safe_text(lbl, 28), fontsize=9.0, fontname="hebo", color=muted)
            p2.insert_text(fitz.Point(cx + 10, 130), _pdf_safe_text(val, 22), fontsize=18.0, fontname="hebo", color=prim)
            p2.insert_text(fitz.Point(cx + 10, 150), _pdf_safe_text(sub, 32), fontsize=8.5, fontname="helv", color=dark)

        next_y = _pdf_draw_table(
            p2,
            28.0,
            182.0,
            [156, 70, 100, 100, 115, 115, 130],
            ["Grup Akun", "Post", "SOE (%)", "SOV (%)", "Median Eng", "Avg ER (%)", "Response Rate"],
            [
                [
                    "Brand Sendiri",
                    _fmt_num_or_na(own_s.get("total_posts")),
                    _fmt_num_or_na(own_s.get("share_of_engagement"), "%", 1),
                    _fmt_num_or_na(own_s.get("share_of_voice"), "%", 1),
                    _fmt_num_or_na(own_s.get("median_engagement")),
                    _fmt_num_or_na(own_s.get("avg_engagement_rate"), "%", 2),
                    _fmt_num_or_na(own_s.get("admin_response_rate"), "%", 1),
                ],
                [
                    "Kompetitor",
                    _fmt_num_or_na(comp_s.get("total_posts")),
                    _fmt_num_or_na(comp_s.get("share_of_engagement"), "%", 1),
                    _fmt_num_or_na(comp_s.get("share_of_voice"), "%", 1),
                    _fmt_num_or_na(comp_s.get("median_engagement")),
                    _fmt_num_or_na(comp_s.get("avg_engagement_rate"), "%", 2),
                    _fmt_num_or_na(comp_s.get("admin_response_rate"), "%", 1),
                ],
            ],
            prim,
            row_h=22.0,
            font_size=8.2,
        )

        acc_df = analytics.get("account_comparison_df")
        if isinstance(acc_df, pd.DataFrame) and not acc_df.empty:
            acc_rows = []
            for _, r in acc_df.head(6).iterrows():
                foll_v = r.get("Followers")
                acc_rows.append([
                    _clean_text(r.get("Akun"), 24),
                    _clean_text(r.get("Tipe"), 14),
                    _fmt_num_or_na(foll_v),
                    _fmt_num_or_na(r.get("Jumlah Post")),
                    _fmt_num_or_na(r.get("Median Eng")),
                    _fmt_num_or_na(r.get("Share of Eng (%)"), "%", 1),
                    _resolve_er_display(analytics, r.get("Avg ER (%)"), followers_val=foll_v),
                    _fmt_num_or_na(r.get("Response Rate (%)"), "%", 1),
                ])
            next_y = _pdf_draw_table(
                p2,
                28.0,
                next_y + 18.0,
                [150, 96, 90, 56, 98, 92, 98, 106],
                ["Akun", "Tipe", "Followers", "Post", "Median Eng", "SOE (%)", "Avg ER (%)", "Resp Rate"],
                acc_rows,
                acc,
                row_h=21.0,
                font_size=8.0,
            )

        if ctx["missing_followers"]:
            p2.insert_textbox(
                fitz.Rect(28, 520, _PDF_W - 28, 558),
                _pdf_safe_text(
                    f"Catatan Validitas Data: Snapshot followers belum tersedia untuk {', '.join(ctx['missing_followers'])} -> Avg ER akun tersebut ditandai N/A.",
                    160,
                ),
                fontsize=8.5,
                fontname="heit",
                color=(0.71, 0.33, 0.04),
            )

        # ---------------------------------------------------------------------
        # PAGE 3: Performance Trend, Format & Optimal Timing (WIB)
        # ---------------------------------------------------------------------
        p3 = doc.new_page(width=_PDF_W, height=_PDF_H)
        _pdf_draw_chrome(p3, "2. Tren Performa, Bauran Format & Waktu Terbaik (WIB)", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", ctx, clean_brand, 3, total_pages)
        trend_png = _make_trend_chart_png(analytics.get("timeline_df"), clean_brand["primary_color"], clean_brand["accent_color"])
        if trend_png:
            p3.insert_image(fitz.Rect(28, 82, 468, 308), stream=trend_png)
        else:
            _pdf_draw_box(p3, fitz.Rect(28, 82, 468, 308))
            p3.insert_text(fitz.Point(45, 190), "Data timeline harian belum tersedia (N/A).", fontsize=10, fontname="helv", color=muted)

        fmt_df = analytics.get("format_comparison_df")
        if isinstance(fmt_df, pd.DataFrame) and not fmt_df.empty:
            fmt_rows = [
                [
                    _clean_text(r.get("Format"), 14),
                    _fmt_num_or_na(r.get("Jumlah Post")),
                    _fmt_num_or_na(r.get("Median Engagement", r.get("Rata-rata Engagement"))),
                    _fmt_num_or_na(r.get("Rata-rata Views")),
                    _resolve_er_display(analytics, r.get("Rata-rata ER (%)")),
                ]
                for _, r in fmt_df.head(7).iterrows()
            ]
            _pdf_draw_table(p3, 482, 82, [74, 48, 68, 72, 70], ["Format", "Post", "Med Eng", "Avg Views", "Avg ER"], fmt_rows, prim, row_h=22.0, font_size=7.8)
        else:
            _pdf_draw_box(p3, fitz.Rect(482, 82, 814, 308))
            p3.insert_text(fitz.Point(498, 190), "Ringkasan format konten belum tersedia (N/A).", fontsize=10, fontname="helv", color=muted)

        _pdf_draw_box(p3, fitz.Rect(28, 326, 412, 550))
        bt_df = analytics.get("best_time_df")
        h_items = [("Jam Tayang Terbaik (WIB)", 10.5, True, prim)]
        if isinstance(bt_df, pd.DataFrame) and not bt_df.empty:
            col_h = "Median Engagement" if "Median Engagement" in bt_df.columns else "Rata-rata Engagement"
            bt_sorted = bt_df.sort_values(col_h, ascending=False, na_position="last") if col_h in bt_df.columns else bt_df
            for _, r in bt_sorted.head(5).iterrows():
                jam_v = _safe_optional_int(r.get("Jam (WIB)"))
                jam_s = f"{jam_v:02d}:00 WIB" if jam_v is not None else "N/A"
                med_s = _fmt_num_or_na(r.get(col_h)) if col_h in r else "N/A"
                cnt_s = _fmt_num_or_na(_safe_optional_int(r.get("Jumlah Post")))
                h_items.append((f"- {jam_s} : Median {med_s} eng ({cnt_s} post)", 9.0, False, dark))
        else:
            h_items.append(("- Data jam tayang belum tersedia (N/A).", 9.0, False, muted))
        _pdf_draw_wrapped_lines(p3, 40, 340, 360, 540, h_items)

        _pdf_draw_box(p3, fitz.Rect(428, 326, 814, 550))
        bd_df = analytics.get("best_day_df")
        d_items = [("Hari Tayang Terbaik & Ritme Konten", 10.5, True, prim)]
        if isinstance(bd_df, pd.DataFrame) and not bd_df.empty:
            col_d = "Median Engagement" if "Median Engagement" in bd_df.columns else "Rata-rata Engagement"
            bd_sorted = bd_df.sort_values(col_d, ascending=False, na_position="last") if col_d in bd_df.columns else bd_df
            for _, r in bd_sorted.head(5).iterrows():
                hari_s = _clean_text(r.get("Hari")) or "N/A"
                med_s = _fmt_num_or_na(r.get(col_d)) if col_d in r else "N/A"
                cnt_s = _fmt_num_or_na(_safe_optional_int(r.get("Jumlah Post")))
                d_items.append((f"- {hari_s} : Median {med_s} eng ({cnt_s} post)", 9.0, False, dark))
        else:
            d_items.append(("- Data hari tayang belum tersedia (N/A).", 9.0, False, muted))
        if ctx["bi_ok"]:
            cs = bi["content_strategy"]
            d_items.append((f"Ritme: {cs.get('rhythm_label', 'N/A')} | Tone: {cs.get('tone_of_voice', 'N/A')}", 8.5, True, acc))
        _pdf_draw_wrapped_lines(p3, 440, 340, 360, 540, d_items)

        # ---------------------------------------------------------------------
        # PAGE 4: Sentiment, POV & Audience Topics
        # ---------------------------------------------------------------------
        p4 = doc.new_page(width=_PDF_W, height=_PDF_H)
        _pdf_draw_chrome(p4, "3. Sentimen, POV Peluang Bisnis & Topik Audiens", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", ctx, clean_brand, 4, total_pages)
        sent_png = _make_sentiment_chart_png(analytics.get("sentiment_counts") or {}, clean_brand["primary_color"], clean_brand["accent_color"])
        if sent_png:
            p4.insert_image(fitz.Rect(28, 82, 412, 288), stream=sent_png)
        else:
            _pdf_draw_box(p4, fitz.Rect(28, 82, 412, 288))
            p4.insert_text(fitz.Point(45, 180), "Belum ada komentar audiens untuk analisis sentimen (N/A).", fontsize=9.5, fontname="helv", color=muted)

        pillar_df = (bi.get("content_strategy") or {}).get("pillar_df") if ctx["bi_ok"] else None
        pil_png = _make_pillar_chart_png(pillar_df, clean_brand["primary_color"], clean_brand["accent_color"])
        if pil_png:
            p4.insert_image(fitz.Rect(428, 82, 814, 288), stream=pil_png)
        else:
            _pdf_draw_box(p4, fitz.Rect(428, 82, 814, 288))
            p4.insert_text(fitz.Point(445, 180), "Distribusi Content Pillar belum tersedia (N/A).", fontsize=9.5, fontname="helv", color=muted)

        _pdf_draw_box(p4, fitz.Rect(28, 304, 412, 550))
        pov = analytics.get("pov_sentiment_counts") or {}
        pov_clean = {pk: _safe_int(pv, 0) for pk, pv in pov.items()}
        pov_items = [("POV Peluang Bisnis & Persepsi Kompetitif", 10.5, True, prim)]
        if pov_clean and sum(pov_clean.values()) > 0:
            for pk, pv in pov_clean.items():
                pov_items.append((f"- {pk}: {pv} komentar", 9.0, False, dark))
        else:
            pov_items.append(("- Belum ada klasifikasi POV komentar audiens (N/A).", 9.0, False, muted))
        _pdf_draw_wrapped_lines(p4, 40, 318, 360, 540, pov_items)

        _pdf_draw_box(p4, fitz.Rect(428, 304, 814, 550))
        topic_df = analytics.get("topic_counts_df")
        kw_df = analytics.get("top_keywords_df")
        tk_items = [("Topik & Kata Kunci Dominan Komentar", 10.5, True, prim)]
        if isinstance(topic_df, pd.DataFrame) and not topic_df.empty:
            tk_items.append(("Topik: " + ", ".join([
                f"{_clean_text(r.get('Topik')) or 'N/A'} ({_fmt_num_or_na(_safe_optional_int(r.get('Jumlah')))})"
                for _, r in topic_df.head(5).iterrows()
            ]), 9.0, True, dark))
        else:
            tk_items.append(("Topik: N/A", 9.0, False, muted))
        if isinstance(kw_df, pd.DataFrame) and not kw_df.empty:
            tk_items.append(("Kata Kunci: " + ", ".join([
                f"{_clean_text(r.get('Kata Kunci')) or 'N/A'} ({_fmt_num_or_na(_safe_optional_int(r.get('Total')))})"
                for _, r in kw_df.head(10).iterrows()
            ]), 9.0, False, dark))
        else:
            tk_items.append(("Kata Kunci: N/A", 9.0, False, muted))
        _pdf_draw_wrapped_lines(p4, 440, 318, 360, 540, tk_items)

        # ---------------------------------------------------------------------
        # PAGE 5: Top Content & Breakout Anomalies
        # ---------------------------------------------------------------------
        p5 = doc.new_page(width=_PDF_W, height=_PDF_H)
        _pdf_draw_chrome(p5, "4. Top Konten & Lonjakan Breakout (>= 2x Median)", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", ctx, clean_brand, 5, total_pages)
        top_df = analytics.get("top_posts_df")
        if isinstance(top_df, pd.DataFrame) and not top_df.empty:
            tp_rows = [
                [
                    _clean_text(r.get("Akun"), 20),
                    _clean_text(r.get("Format"), 10),
                    _clean_text(r.get("Tanggal Jam (WIB)"), 16),
                    _fmt_num_or_na(r.get("Likes")),
                    _fmt_num_or_na(r.get("Komentar")),
                    _fmt_num_or_na(r.get("Engagement")),
                    _clean_text(r.get("Caption"), 52),
                ]
                for _, r in top_df.head(8).iterrows()
            ]
            _pdf_draw_table(p5, 28, 82, [112, 58, 95, 55, 55, 76, 335], ["Akun", "Format", "Tanggal (WIB)", "Likes", "Komen", "Engagement", "Cuplikan Caption"], tp_rows, prim, row_h=22.0, font_size=7.8)
        else:
            _pdf_draw_box(p5, fitz.Rect(28, 82, 814, 300))
            p5.insert_text(fitz.Point(45, 190), "Belum ada daftar top konten (N/A).", fontsize=10, fontname="helv", color=muted)

        _pdf_draw_box(p5, fitz.Rect(28, 355, 814, 550), fill_rgb=soft_bg, border_rgb=acc, width=0.9)
        anom_items = [("Konten Breakout (Lonjakan >= 2x Median Akun)", 10.5, True, prim)]
        anomalies = analytics.get("anomalies") or []
        if anomalies:
            for a in anomalies[:5]:
                anom_items.append((
                    f"- {a.get('Akun', '-')} [{a.get('Format', '-')} | {a.get('Tanggal', '-')}]: "
                    f"{_fmt_num_or_na(a.get('Engagement'))} eng ({a.get('Multiplier', '-')}x median) - {_clean_text(a.get('Caption'), 75)}",
                    8.8,
                    False,
                    dark,
                ))
        else:
            anom_items.append(("- Tidak terdeteksi konten breakout >= 2x median pada periode ini.", 9.0, False, muted))
        _pdf_draw_wrapped_lines(p5, 40, 368, 760, 540, anom_items)

        # ---------------------------------------------------------------------
        # PAGE 6: Brand Identity, Bio Audit & KOL Audience Quality
        # ---------------------------------------------------------------------
        p6 = doc.new_page(width=_PDF_W, height=_PDF_H)
        _pdf_draw_chrome(p6, "5. Audit Identitas Bio & Kualitas Audiens KOL", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", ctx, clean_brand, 6, total_pages)
        _pdf_draw_box(p6, fitz.Rect(28, 82, 396, 550))
        bio_items = [("Audit Kelengkapan Profil & Bio (0-100)", 10.5, True, prim)]
        bio_audits = ((bi.get("brand_identity") or {}).get("bio_audits") or []) if ctx["bi_ok"] else []
        if bio_audits:
            ba0 = bio_audits[0]
            bio_items.append((f"Profil {ba0.get('username', '-')} ({ba0.get('platform', '-')}) - Skor: {_fmt_num_or_na(ba0.get('completeness_score'))}/100", 9.5, True, acc))
            for chk in (ba0.get("checks") or [])[:5]:
                bio_items.append((f"- {chk.get('elemen')}: [{chk.get('status')}] {_clean_text(chk.get('saran'), 80)}", 8.5, False, dark))
        else:
            bio_items.append(("Snapshot profil/bio belum tersedia (N/A).", 9.5, False, muted))
        _pdf_draw_wrapped_lines(p6, 40, 96, 344, 540, bio_items)

        kol_status, kol_rows, kol_notes = _kol_summary_rows(ctx["kol"])
        _pdf_draw_box(p6, fitz.Rect(410, 82, 814, 120), fill_rgb=soft_bg, border_rgb=acc, width=0.9)
        p6.insert_text(fitz.Point(422, 105), _pdf_safe_text(f"Deteksi Fake Engagement & Kualitas Audiens KOL (Status: {kol_status})", 70), fontsize=10.0, fontname="hebo", color=prim)
        if kol_rows:
            end_ky = _pdf_draw_table(p6, 410, 128, [74, 40, 50, 44, 48, 48, 100], ["Akun", "Plat", "Foll", "ER", "Foll Skor", "Org Skor", "Indikasi Pod"], kol_rows, prim, row_h=22.0, font_size=7.4)
            if kol_notes:
                _pdf_draw_box(p6, fitz.Rect(410, end_ky + 12, 814, 550))
                _pdf_draw_wrapped_lines(p6, 422, end_ky + 24, 380, 540, [(f"Catatan: {n}", 8.5, False, dark) for n in kol_notes[:4]])
        else:
            _pdf_draw_box(p6, fitz.Rect(410, 128, 814, 550))
            _pdf_draw_wrapped_lines(
                p6,
                422,
                144,
                380,
                540,
                [("Kualitas Audiens KOL: N/A", 11.5, True, muted)] + [(f"- {n}", 9.0, False, muted) for n in kol_notes[:5]],
            )

        # ---------------------------------------------------------------------
        # PAGE 7: Competitor Gaps & Concrete Action Plan
        # ---------------------------------------------------------------------
        p7 = doc.new_page(width=_PDF_W, height=_PDF_H)
        _pdf_draw_chrome(p7, "6. Celah Kompetitor & Rencana Eksekusi Konkret", f"Klien: {ctx['client_display']}  |  {ctx['period_label']}", ctx, clean_brand, 7, total_pages)
        _pdf_draw_box(p7, fitz.Rect(28, 82, 310, 550))
        gaps = bi.get("competitor_gaps") or [] if ctx["bi_ok"] else []
        g_items = [("Celah Kompetitor", 10.5, True, prim)]
        if gaps:
            for g in gaps[:5]:
                g_items.append((f"- [{g.get('kategori', 'Celah')}] {_clean_text(g.get('temuan'), 150)}", 8.6, False, dark))
        else:
            g_items.append(("- Belum ada pembanding kompetitor atau celah terdeteksi pada filter ini (N/A).", 9.0, False, muted))
        _pdf_draw_wrapped_lines(p7, 38, 96, 260, 540, g_items)

        recs = bi.get("recommendations") or [] if ctx["bi_ok"] else []
        if recs:
            for idx, rec in enumerate(recs[:4]):
                ry = 82.0 + idx * 118.0
                _pdf_draw_box(p7, fitz.Rect(324, ry, 814, ry + 108.0), fill_rgb=(1, 1, 1), border_rgb=acc, width=0.9)
                _pdf_draw_wrapped_lines(
                    p7,
                    334,
                    ry + 8,
                    470,
                    ry + 104,
                    [
                        (f"[{rec.get('prioritas', idx+1)}] {_clean_text(rec.get('judul'), 82)}", 9.3, True, prim),
                        (f"Alasan: {_clean_text(rec.get('alasan_data'), 135)}", 8.0, False, dark),
                        (f"Eksekusi: {_clean_text(rec.get('eksekusi'), 145)}", 8.0, False, dark),
                        (f"Waktu Tayang: {_clean_text(rec.get('waktu_tayang'), 70)}", 8.0, True, acc),
                    ],
                    line_gap=2.0,
                )
        else:
            _pdf_draw_box(p7, fitz.Rect(324, 82, 814, 550))
            p7.insert_text(fitz.Point(342, 120), "Rekomendasi konten konkret belum tersedia (N/A).", fontsize=10, fontname="helv", color=muted)

        return doc.tobytes(deflate=True)
    finally:
        doc.close()


__all__ = [
    "DEFAULT_BRANDING",
    "validate_branding",
    "validate_logo_bytes",
    "build_pptx_report",
    "build_pdf_report",
]
