"""
NoLimit-Compatible Object Assessment (OA) Manager.
Handles:
- Normalizing OA targets across stream_type ('account', 'hashtag', 'keyword')
- Auto-Assessment filtering using Include / Exclude rules (semicolon / comma / quoted phrases)
- Importing & Exporting 9-column NoLimit OA Excel workbooks (.xlsx)
"""

import urllib.parse
import io
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse, parse_qs, unquote_plus
try:
    import openpyxl
except ImportError:  # Optional for slim public web deployments without Excel I/O
    openpyxl = None  # type: ignore


SUPPORTED_PLATFORMS = (
    "instagram",
    "tiktok",
    "youtube",
    "onm",
    "facebook",
    "x",
    "threads",
    "linkedin",
    "shopee",
    "gmaps",
)

_PLATFORM_ALIASES: Dict[str, str] = {
    "ig": "instagram",
    "instagram": "instagram",
    "tt": "tiktok",
    "tiktok": "tiktok",
    "tik tok": "tiktok",
    "yt": "youtube",
    "youtube": "youtube",
    "onm": "onm",
    "news": "onm",
    "online news": "onm",
    "online news media": "onm",
    "media online": "onm",
    "fb": "facebook",
    "facebook": "facebook",
    "x": "x",
    "twitter": "x",
    "x (twitter)": "x",
    "x/twitter": "x",
    "twitter/x": "x",
    "tw": "x",
    "twt": "x",
    "threads": "threads",
    "th": "threads",
    "threads.net": "threads",
    "threads.com": "threads",
    "linkedin": "linkedin",
    "li": "linkedin",
    "ln": "linkedin",
    "linked in": "linkedin",
    "shopee": "shopee",
    "sp": "shopee",
    "shopee.co.id": "shopee",
    "gmaps": "gmaps",
    "google maps": "gmaps",
    "google_maps": "gmaps",
    "google map": "gmaps",
    "maps": "gmaps",
    "gm": "gmaps",
}

_DISPLAY_PLATFORM_LABELS: Dict[str, str] = {
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "youtube": "YouTube",
    "onm": "ONM",
    "facebook": "Facebook",
    "x": "X",
    "threads": "Threads",
    "linkedin": "LinkedIn",
    "shopee": "Shopee",
    "gmaps": "Google Maps",
}


def normalize_platform_name(raw_platform: Optional[str]) -> str:
    """Normalizes platform names and aliases (e.g., 'Twitter', 'X (Twitter)', 'FB') into canonical keys."""
    clean = re.sub(r"\s+", " ", (raw_platform or "").strip().lower())
    if not clean:
        return "instagram"
    return _PLATFORM_ALIASES.get(clean, clean)


OA_COLUMNS = [
    "Group",
    "Stream Type",
    "Social Media",
    "Content",
    "Include",
    "Exclude",
    "Timezone",
    "Language",
    "Note",
]


def format_object_label(name: str, stream_type: Optional[str] = None) -> str:
    """Formats tracked target cleanly (@account vs #hashtag vs keyword)."""
    clean = (name or "").strip()
    if not clean:
        return "-"
    if stream_type == "hashtag" or clean.startswith("#"):
        return f"#{clean.lstrip('#')}"
    if stream_type == "keyword" or " " in clean:
        return clean
    return f"@{clean.lstrip('@')}"


def parse_oa_terms(rule_str: Optional[str]) -> List[str]:
    """
    Parses NoLimit OA Include/Exclude strings such as:
    'Kuala Lumpur;"petronas carigali";offshore; crane'
    into clean lowercase match phrases.
    """
    if not rule_str:
        return []
    raw_parts = re.split(r"[;\n,]+", str(rule_str))
    terms: List[str] = []
    seen = set()
    for part in raw_parts:
        cleaned = part.strip().strip('"').strip("'").strip()
        if not cleaned:
            continue
        low = cleaned.lower()
        if low not in seen:
            seen.add(low)
            terms.append(low)
    return terms


def evaluate_oa_filter(
    content_text: str,
    include_rules: Optional[str] = None,
    exclude_rules: Optional[str] = None,
    hashtags: Optional[List[str]] = None,
    extra_texts: Optional[List[str]] = None
) -> Tuple[bool, str]:
    """
    Evaluates a scraped post against OA Include & Exclude rules.
    Returns (passed: bool, reason: str).
    """
    inc_terms = parse_oa_terms(include_rules)
    exc_terms = parse_oa_terms(exclude_rules)
    if not inc_terms and not exc_terms:
        return True, "passed"

    corpus_parts = [content_text or ""]
    if hashtags:
        corpus_parts.append(" ".join(hashtags))
    if extra_texts:
        corpus_parts.extend([t for t in extra_texts if t])
    corpus = " ".join(corpus_parts).lower()

    for term in exc_terms:
        if term in corpus:
            return False, f"exclude:{term}"

    if inc_terms:
        if not any(term in corpus for term in inc_terms):
            return False, "missing_include"

    return True, "passed"


_SOCIAL_DOMAINS = (
    "instagram.com",
    "tiktok.com",
    "youtube.com",
    "youtu.be",
    "facebook.com",
    "fb.com",
    "x.com",
    "twitter.com",
    "threads.net",
    "threads.com",
    "linkedin.com",
    "shopee.co.id",
    "maps.google.com",
    "google.com/maps",
    "maps.app.goo.gl",
    "goo.gl/maps",
)


def normalize_oa_content(stream_type: str, raw_content: str, platform: str = "instagram") -> Tuple[str, str]:
    """
    Normalizes an OA Content value (profile/shop URL, @username, #hashtag, or quoted keyword)
    into (normalized_key, original_content).
    Supports IG, TikTok, YouTube, ONM, Facebook, X, Threads, LinkedIn (/in/ & /company/), and Shopee.
    """
    st_clean = (stream_type or "account").strip().lower()
    if st_clean not in ("account", "hashtag", "keyword"):
        st_clean = "account"

    orig = (raw_content or "").strip()
    if not orig:
        return "", ""

    plat_norm = normalize_platform_name(platform)

    if st_clean == "account":
        low_orig = orig.lower()
        if any(dom in low_orig for dom in _SOCIAL_DOMAINS) or low_orig.startswith(("http://", "https://")):
            parsed = urlparse(orig if low_orig.startswith(("http://", "https://")) else f"https://{orig}")
            host = (parsed.netloc or "").lower()
            path_segs = [seg for seg in parsed.path.split("/") if seg]
            handle = orig
            if path_segs:
                first_low = path_segs[0].lower()
                if "linkedin.com" in host:
                    if first_low in ("in", "company", "school", "showcase") and len(path_segs) > 1:
                        handle = path_segs[1]
                    else:
                        handle = path_segs[0]
                elif "facebook.com" in host or "fb.com" in host:
                    if first_low == "profile.php":
                        qs_id = parse_qs(parsed.query).get("id")
                        handle = qs_id[0] if qs_id else path_segs[0]
                    elif first_low == "pages" and len(path_segs) > 2 and path_segs[-1].isdigit():
                        handle = path_segs[-1]
                    elif first_low in ("pages", "pg", "groups") and len(path_segs) > 1:
                        handle = path_segs[1]
                    else:
                        handle = path_segs[0]
                elif "shopee.co.id" in host:
                    if first_low == "shop" and len(path_segs) > 1:
                        handle = path_segs[1]
                    else:
                        handle = path_segs[0]
                elif plat_norm == "gmaps" or "maps.google" in host or "/maps" in (parsed.path or "").lower():
                    if "place" in [s.lower() for s in path_segs]:
                        p_idx = [s.lower() for s in path_segs].index("place")
                        handle = unquote_plus(path_segs[p_idx + 1]) if p_idx + 1 < len(path_segs) else orig
                    elif "search" in [s.lower() for s in path_segs]:
                        s_idx = [s.lower() for s in path_segs].index("search")
                        handle = unquote_plus(path_segs[s_idx + 1]) if s_idx + 1 < len(path_segs) else orig
                    else:
                        q_val = parse_qs(parsed.query).get("q")
                        handle = unquote_plus(q_val[0]) if q_val else orig
                elif first_low in ("c", "user", "channel", "in", "company") and len(path_segs) > 1:
                    handle = path_segs[1]
                else:
                    handle = path_segs[0]
            handle = handle.lstrip("@").strip().rstrip("/")
            return handle, orig

        if plat_norm == "linkedin" and (low_orig.startswith("in/") or low_orig.startswith("company/")):
            slug = orig.split("/", 1)[1].strip().strip("/")
            return slug.lstrip("@"), orig

        return orig.lstrip("@").strip().rstrip("/"), orig

    if st_clean == "hashtag":
        tag_slug = re.sub(r"[^a-zA-Z0-9_.]", "", orig.lstrip("#").replace(" ", ""))
        if not tag_slug:
            return "", orig
        return f"#{tag_slug}", orig if orig.startswith("#") else f"#{tag_slug}"

    # keyword
    kw = orig.strip('"').strip("'").strip()
    return kw, orig


_PREFIX_PLATFORM_ALIASES = dict(_PLATFORM_ALIASES)


def _infer_platform_from_url(tok: str) -> Optional[str]:
    low_t = (tok or "").lower()
    if "instagram.com" in low_t:
        return "instagram"
    if "tiktok.com" in low_t:
        return "tiktok"
    if "youtube.com" in low_t or "youtu.be" in low_t:
        return "youtube"
    if "facebook.com" in low_t or "fb.com" in low_t:
        return "facebook"
    if "x.com" in low_t or "twitter.com" in low_t:
        return "x"
    if "threads.net" in low_t or "threads.com" in low_t:
        return "threads"
    if "linkedin.com" in low_t:
        return "linkedin"
    if "shopee.co.id" in low_t:
        return "shopee"
    if "google.com/maps" in low_t or "maps.google." in low_t or "maps.app.goo.gl" in low_t or "goo.gl/maps" in low_t:
        return "gmaps"
    return None


_COORD_COMMA_RE = re.compile(r"(@-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)(?:,(\d+(?:\.\d+)?[a-zA-Z]))?")


def _split_multiplatform_tokens(raw_csv: str) -> List[str]:
    """Splits comma/newline inputs while preserving commas inside Google Maps @lat,lng URLs."""
    def _protect(m: re.Match) -> str:
        tail = f"__GMAPS_C__{m.group(3)}" if m.group(3) else ""
        return f"{m.group(1)}__GMAPS_C__{m.group(2)}{tail}"

    masked = _COORD_COMMA_RE.sub(_protect, raw_csv or "")
    return [x.replace("__GMAPS_C__", ",").strip() for x in re.split(r"[,\n]+", masked) if x.strip()]


def expand_multiplatform_inputs(
    raw_csv: str,
    selected_platforms: List[str],
    explicit_stream_type: Optional[str] = None
) -> List[Dict[str, str]]:
    """
    Parses comma/newline-separated target inputs across 1 or more selected platforms.
    Supports:
    - Plain handles/tags/keywords ('majakoffie', '#trenbaju2025', 'tren kopi') -> expanded across selected_platforms
    - Platform-prefixed tokens ('ig:majakoffie', 'tt:majakoffie.id', 'fb:maja', 'x:maja', 'threads:maja', 'linkedin:maja', 'shopee:baju', 'gmaps:Kopi Maja', 'onm:maja koffie')
    - Direct profile/channel URLs (instagram.com/..., tiktok.com/..., youtube.com/..., fb.com/..., x.com/..., threads.net/..., linkedin.com/in/..., shopee.co.id/..., google.com/maps/...) -> routed to matching platform
    """
    plats_default = [normalize_platform_name(p) for p in (selected_platforms or ["instagram"]) if p]
    if not plats_default:
        plats_default = ["instagram"]

    tokens = _split_multiplatform_tokens(raw_csv or "")
    expanded: List[Dict[str, str]] = []
    seen = set()

    for tok in tokens:
        target_plats = list(plats_default)
        clean_tok = tok

        m_pref = re.match(r"^([a-zA-Z0-9._\-\s/()]{1,20})\s*:\s*(.+)$", tok)
        if m_pref and m_pref.group(1).strip().lower() in _PREFIX_PLATFORM_ALIASES and not tok.lower().startswith(("http:", "https:")):
            target_plats = [_PREFIX_PLATFORM_ALIASES[m_pref.group(1).strip().lower()]]
            clean_tok = m_pref.group(2).strip()
        else:
            inferred_plat = _infer_platform_from_url(tok)
            if inferred_plat:
                target_plats = [inferred_plat]

        for plat in target_plats:
            if clean_tok.startswith("#"):
                st_resolved = "hashtag"
            elif plat == "onm":
                st_resolved = "hashtag" if explicit_stream_type == "hashtag" else "keyword"
            elif plat == "gmaps":
                st_resolved = explicit_stream_type if explicit_stream_type in ("account", "keyword") else "account"
            elif explicit_stream_type in ("account", "hashtag", "keyword"):
                st_resolved = (
                    "keyword"
                    if (explicit_stream_type == "account" and " " in clean_tok and "http" not in clean_tok.lower())
                    else explicit_stream_type
                )
            else:
                st_resolved = "keyword" if " " in clean_tok else "account"

            cu, orig_c = normalize_oa_content(st_resolved, clean_tok, plat)
            if not cu:
                continue
            dedup_k = (plat, st_resolved, cu.lower())
            if dedup_k not in seen:
                seen.add(dedup_k)
                expanded.append({
                    "platform": plat,
                    "stream_type": st_resolved,
                    "username": cu,
                    "content_value": orig_c,
                })

    return expanded


def build_keyword_tag_candidates(keyword: str) -> List[str]:
    """Generates clean Instagram hashtag slugs for keyword discovery fallback."""
    clean_kw = re.sub(r"[^a-zA-Z0-9\s]", " ", (keyword or "").strip().lower())
    words = [w for w in clean_kw.split() if w]
    if not words:
        return []
    candidates = ["".join(words)]
    if len(words) >= 3:
        # e.g. "tren baju 2025" -> also try "trenbaju" and "baju2025"
        candidates.append("".join(words[:2]))
    elif len(words) == 2:
        candidates.append(words[0])
    # Deduplicate preserving order
    out: List[str] = []
    for c in candidates:
        if c and c not in out:
            out.append(c)
    return out


def parse_oa_excel(
    file_source: Any,
    platform_filter: Optional[Any] = "instagram",
    default_workspace_name: Optional[str] = None
) -> List[Dict[str, Any]]:
    """
    Parses a NoLimit Object Assessment (.xlsx) workbook (bytes, file-like, or path)
    into normalized MonitoredObject dicts.
    """
    if openpyxl is None:
        raise ImportError("openpyxl diperlukan untuk membaca file Excel OA (.xlsx).")
    if isinstance(file_source, (bytes, bytearray)):
        wb = openpyxl.load_workbook(io.BytesIO(file_source), read_only=True, data_only=True)
    elif hasattr(file_source, "read"):
        raw_bytes = file_source.read()
        wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    else:
        wb = openpyxl.load_workbook(file_source, read_only=True, data_only=True)

    ws = wb.active
    rows_iter = ws.iter_rows(values_only=True)
    header_row = next(rows_iter, None)
    if not header_row:
        return []

    col_idx: Dict[str, int] = {}
    for idx, val in enumerate(header_row):
        if val is not None:
            col_idx[str(val).strip().lower()] = idx

    def _get(row: Tuple[Any, ...], names: List[str]) -> str:
        for nm in names:
            if nm in col_idx and col_idx[nm] < len(row):
                v = row[col_idx[nm]]
                if v is not None:
                    return str(v).strip()
        return ""

    parsed: List[Dict[str, Any]] = []
    seen_keys = set()
    ws_low = (default_workspace_name or "").strip().lower()

    if isinstance(platform_filter, str):
        allowed_platforms = {normalize_platform_name(platform_filter)}
    elif isinstance(platform_filter, (list, tuple, set)):
        allowed_platforms = {normalize_platform_name(str(p)) for p in platform_filter if str(p).strip()}
    else:
        allowed_platforms = None

    for row in rows_iter:
        if not row or not any(row):
            continue
        raw_sm = _get(row, ["social media", "platform"])
        social_media = normalize_platform_name(raw_sm) if raw_sm else "instagram"
        if allowed_platforms is not None and social_media not in allowed_platforms:
            continue

        group_name = _get(row, ["group", "grup"]) or "Umum"
        stream_type = (_get(row, ["stream type", "type", "tipe"]) or "account").lower()
        if stream_type not in ("account", "hashtag", "keyword"):
            stream_type = "account"

        raw_content = _get(row, ["content", "username", "target"])
        norm_key, orig_content = normalize_oa_content(stream_type, raw_content, social_media)
        if not norm_key:
            continue

        dedup_key = (social_media, stream_type, norm_key.lower())
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        include_kw = _get(row, ["include", "include keywords"])
        exclude_kw = _get(row, ["exclude", "exclude keywords"])
        note_val = _get(row, ["note", "catatan"])

        g_low = group_name.lower()
        if "brand" in g_low or "own" in g_low or (ws_low and ws_low in g_low):
            guessed_ownership = "own"
        else:
            guessed_ownership = "competitor"

        parsed.append({
            "group_name": group_name,
            "stream_type": stream_type,
            "platform": social_media,
            "username": norm_key,
            "content_value": orig_content,
            "brand_type": guessed_ownership,
            "include_keywords": include_kw or None,
            "exclude_keywords": exclude_kw or None,
            "note": note_val or None,
        })

    return parsed


def _build_default_content_url(platform: str, stream_type: str, uname: str) -> str:
    plat_low = normalize_platform_name(platform)
    if stream_type == "account":
        clean_u = uname.lstrip("@").strip()
        if plat_low == "tiktok":
            return f"https://www.tiktok.com/@{clean_u}"
        if plat_low == "youtube":
            return f"https://www.youtube.com/@{clean_u}"
        if plat_low == "facebook":
            return f"https://www.facebook.com/{clean_u}/"
        if plat_low == "x":
            return f"https://x.com/{clean_u}"
        if plat_low == "threads":
            return f"https://www.threads.net/@{clean_u}"
        if plat_low == "linkedin":
            if clean_u.lower().startswith(("in/", "company/")):
                return f"https://www.linkedin.com/{clean_u.lstrip('/')}/"
            return f"https://www.linkedin.com/company/{clean_u}/"
        if plat_low == "shopee":
            return f"https://shopee.co.id/{clean_u}"
        if plat_low == "onm":
            return clean_u
        return f"https://www.instagram.com/{clean_u}/"
    if stream_type == "hashtag":
        return f"#{uname.lstrip('#')}"
    return f'"{uname}"'


def export_oa_excel_bytes(monitored_objects: List[Any]) -> bytes:
    """Exports MonitoredObject rows (or empty template) to a 9-column NoLimit OA .xlsx workbook."""
    if openpyxl is None:
        raise ImportError("openpyxl diperlukan untuk mengekspor file Excel OA (.xlsx).")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Object Assessment"
    ws.append(OA_COLUMNS)

    if monitored_objects:
        for obj in monitored_objects:
            st_type = getattr(obj, "stream_type", "account") or "account"
            uname = getattr(obj, "username", "")
            plat_low = normalize_platform_name(getattr(obj, "platform", "instagram") or "instagram")
            content_val = getattr(obj, "content_value", None)
            if not content_val:
                content_val = _build_default_content_url(plat_low, st_type, uname)
            plat_display = _DISPLAY_PLATFORM_LABELS.get(plat_low, plat_low.capitalize())
            ws.append([
                getattr(obj, "group_name", None) or ("Brand Utama" if getattr(obj, "brand_type", "own") == "own" else "Kompetitor"),
                st_type,
                plat_display,
                content_val,
                getattr(obj, "include_keywords", None) or "",
                getattr(obj, "exclude_keywords", None) or "",
                "Asia/Jakarta",
                "id",
                getattr(obj, "note", None) or "",
            ])
    else:
        # Provide helpful sample rows for empty template downloads
        ws.append(["Brand Utama", "account", "Instagram", "https://www.instagram.com/contoh_brand/", "", "", "Asia/Jakarta", "id", "Akun utama"])
        ws.append(["Tren Fashion 2025", "hashtag", "Instagram", "#trenbaju2025", "baju; dress; gamis; bahan; warna; ootd", "loker; slot; judi", "Asia/Jakarta", "id", "Riset tren hashtag"])
        ws.append(["Tren Fashion 2025", "keyword", "Instagram", '"tren baju 2025"', "baju; outfit; viral; model", "loker; spam", "Asia/Jakarta", "id", "Riset tren keyword"])

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()
