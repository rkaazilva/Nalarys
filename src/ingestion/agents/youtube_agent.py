"""
YouTube Real Scraper Agent (ytInitialData + Innertube Comments, Zero-Dummy)
Supports OA stream types:
- 'account': Channel @handle or channel URL (subscribers snapshot + /videos)
- 'hashtag': Hashtag page (/hashtag/<tag>)
- 'keyword': Search results (/results?search_query=<keyword>)
Plus real comment extraction via YouTube Innertube /youtubei/v1/next and OA Include/Exclude filtering.
Strict Zero-Dummy Policy: zero fabricated videos, metrics, or comments.
"""

import re
import json
import hashlib
import urllib.parse
import datetime
from typing import List, Dict, Any, Optional, Tuple
import requests
from sqlalchemy.orm import Session
from sqlalchemy import func

from src.ingestion.scraper_base import BaseScraperRunner
from src.ingestion.oa_manager import evaluate_oa_filter, normalize_oa_content
from src.database.models import Workspace, MonitoredObject, ProfileSnapshot, Post, Comment, CommentAnalysis
from src.nlp.preprocessor import TextPreprocessor
from src.nlp.classifiers import IntentClassifier
from src.domains import get_domain_config

_YT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8",
}
_YT_COOKIES = {"SOCS": "CAI"}


def _walk_json(obj: Any, target_key: str) -> List[Any]:
    """Recursively collects values matching target_key in nested JSON dicts/lists."""
    out: List[Any] = []
    if isinstance(obj, dict):
        if target_key in obj:
            out.append(obj[target_key])
        for v in obj.values():
            out.extend(_walk_json(v, target_key))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(_walk_json(v, target_key))
    return out


def _parse_yt_compact_number(raw: Optional[str]) -> int:
    """Parses YouTube view/like/subscriber strings ('1,2 rb', '45K', '1.8M', '12.345 x ditonton')."""
    if not raw:
        return 0
    s = str(raw).replace("\xa0", " ").strip().lower()
    # Check multiplier suffixes first
    mult_match = re.search(r"([\d.,]+)\s*(jt|juta|m|rb|k|b)\b", s)
    if mult_match:
        num_s = mult_match.group(1).replace(".", "").replace(",", ".") if "," in mult_match.group(1) else mult_match.group(1)
        try:
            val = float(num_s)
        except ValueError:
            val = 0.0
        suf = mult_match.group(2)
        factor = 1_000_000 if suf in ("jt", "juta", "m") else (1_000_000_000 if suf == "b" else 1_000)
        return int(val * factor)
    digits = re.sub(r"[^\d]", "", s)
    return int(digits) if digits else 0


def _parse_yt_initial_data(html: str) -> Optional[Dict[str, Any]]:
    """Extracts ytInitialData JSON dictionary from a YouTube HTML page."""
    if not html:
        return None
    m = re.search(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", html, re.DOTALL)
    if not m:
        m = re.search(r'window\["ytInitialData"\]\s*=\s*(\{.*?\});\s*\n', html, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except Exception:
        return None


def _parse_yt_channel_profile(initial_data: Optional[Dict[str, Any]], handle: str, channel_url: str) -> Optional[Dict[str, Any]]:
    """Extracts channel name, description, and subscriber count from YouTube channel ytInitialData."""
    if not isinstance(initial_data, dict):
        return None
    meta = (initial_data.get("metadata") or {}).get("channelMetadataRenderer") or {}
    header_text_blobs = json.dumps(initial_data.get("header") or {}, ensure_ascii=False)
    sub_m = re.search(r"([\d.,]+\s*(?:rb|jt|juta|k|m|b)?)\s*(?:subscriber|pelanggan)", header_text_blobs, re.I)
    subs_count = _parse_yt_compact_number(sub_m.group(1)) if sub_m else None

    if not meta and subs_count is None:
        return None

    return {
        "username": handle.lstrip("@"),
        "full_name": meta.get("title") or handle,
        "bio_text": (meta.get("description") or "")[:400] or None,
        "followers_count": subs_count,
        "following_count": None,
        "posts_count": None,
        "profile_url": meta.get("channelUrl") or channel_url,
    }


def _extract_yt_video_items(initial_data: Optional[Dict[str, Any]], brand_label: str, stream_type: str) -> List[Dict[str, Any]]:
    """Extracts normalized video stubs from YouTube Search, Channel /videos, or /hashtag pages."""
    if not isinstance(initial_data, dict):
        return []
    renderers = _walk_json(initial_data, "videoRenderer") + _walk_json(initial_data, "gridVideoRenderer")
    seen_ids = set()
    items: List[Dict[str, Any]] = []

    for vr in renderers:
        if not isinstance(vr, dict):
            continue
        vid = vr.get("videoId")
        if not vid or vid in seen_ids:
            continue
        seen_ids.add(vid)

        title_runs = (vr.get("title") or {}).get("runs") or []
        title = "".join(r.get("text", "") for r in title_runs) or (vr.get("title") or {}).get("simpleText") or ""
        snip_runs = (vr.get("detailedMetadataSnippets") or [{}])[0].get("snippetText", {}).get("runs", [])
        if not snip_runs:
            snip_runs = (vr.get("descriptionSnippet") or {}).get("runs") or []
        snippet = "".join(r.get("text", "") for r in snip_runs)

        views_txt = (vr.get("viewCountText") or {}).get("simpleText") or (
            "".join(r.get("text", "") for r in ((vr.get("viewCountText") or {}).get("runs") or []))
        )
        owner_runs = (vr.get("ownerText") or {}).get("runs") or (vr.get("shortBylineText") or {}).get("runs") or []
        channel_name = owner_runs[0].get("text", "") if owner_runs else ""

        items.append({
            "video_id": vid,
            "post_id": f"YT_{vid}",
            "post_url": f"https://www.youtube.com/watch?v={vid}",
            "title": title.strip(),
            "snippet": snippet.strip(),
            "channel_name": channel_name.strip(),
            "views": _parse_yt_compact_number(views_txt),
            "brand_name": brand_label,
            "source_stream_type": stream_type,
        })

    return items


_ID_EN_MONTHS = {
    "jan": 1, "januari": 1, "january": 1,
    "feb": 2, "februari": 2, "february": 2,
    "mar": 3, "maret": 3, "march": 3,
    "apr": 4, "april": 4,
    "mei": 5, "may": 5,
    "jun": 6, "juni": 6, "june": 6,
    "jul": 7, "juli": 7, "july": 7,
    "agu": 8, "ags": 8, "agustus": 8, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "okt": 10, "oktober": 10, "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "des": 12, "desember": 12, "dec": 12, "december": 12,
}


def _parse_human_yt_date(raw_txt: str) -> Optional[datetime.datetime]:
    """Parses YouTube dateText strings like '15 Apr 2025', 'Ditayangkan 3 Agu 2024', or 'Apr 15, 2025'."""
    if not raw_txt:
        return None
    s = raw_txt.strip()
    m_dmy = re.search(r"(\d{1,2})\s+([A-Za-z]+)\.?\s+(\d{4})", s)
    if m_dmy:
        day, mon_s, yr = int(m_dmy.group(1)), m_dmy.group(2).lower(), int(m_dmy.group(3))
        mon = _ID_EN_MONTHS.get(mon_s)
        if mon:
            try:
                return datetime.datetime(yr, mon, day)
            except ValueError:
                pass
    m_mdy = re.search(r"([A-Za-z]+)\.?\s+(\d{1,2}),\s*(\d{4})", s)
    if m_mdy:
        mon_s, day, yr = m_mdy.group(1).lower(), int(m_mdy.group(2)), int(m_mdy.group(3))
        mon = _ID_EN_MONTHS.get(mon_s)
        if mon:
            try:
                return datetime.datetime(yr, mon, day)
            except ValueError:
                pass
    return None


def _parse_yt_watch_metadata(html: str, fallback_title: str = "") -> Dict[str, Any]:
    """Parses exact publishDate, description, views, and likes from YouTube /watch HTML."""
    title = fallback_title
    m_title = re.search(r'<meta\s+name="title"\s+content="([^"]*)"', html)
    if m_title and m_title.group(1):
        title = urllib.parse.unquote(m_title.group(1))
        title = title.replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")

    desc = ""
    m_desc = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', html)
    if m_desc:
        desc = m_desc.group(1).replace("&amp;", "&").replace("&quot;", '"').replace("&#39;", "'")

    views = 0
    m_views = re.search(r'itemprop="interactionCount"\s+content="(\d+)"', html)
    if m_views:
        views = int(m_views.group(1))

    init_data = _parse_yt_initial_data(html)

    likes = 0
    if init_data:
        for lb in _walk_json(init_data, "likeButtonViewModel"):
            for bvm in _walk_json(lb, "buttonViewModel"):
                if isinstance(bvm, dict) and bvm.get("iconName") == "LIKE" and bvm.get("title"):
                    parsed_l = _parse_yt_compact_number(str(bvm.get("title")))
                    if parsed_l > 0:
                        likes = parsed_l
                        break
            if likes > 0:
                break
    if likes == 0:
        m_like = re.search(r'"accessibilityText":"([\d.,]+(?:\s*(?:rb|jt|k|m))?)\s*(?:suka|like)', html, re.I)
        if m_like:
            likes = _parse_yt_compact_number(m_like.group(1))

    pub_dt: Optional[datetime.datetime] = None
    m_pub = re.search(r'itemprop="(?:datePublished|uploadDate)"\s+content="([^"]+)"', html)
    if not m_pub:
        m_pub = re.search(r'"(?:publishDate|uploadDate)"\s*:\s*"(\d{4}-\d{2}-\d{2}[^"]*)"', html)
    if m_pub:
        iso_s = m_pub.group(1).strip()
        try:
            dt_parsed = datetime.datetime.fromisoformat(iso_s.replace("Z", "+00:00"))
            if dt_parsed.tzinfo is not None:
                dt_parsed = dt_parsed.astimezone(datetime.timezone.utc).replace(tzinfo=None)
            pub_dt = dt_parsed
        except Exception:
            pass

    if pub_dt is None and init_data:
        for dt_node in _walk_json(init_data, "dateText"):
            if isinstance(dt_node, dict) and dt_node.get("simpleText"):
                parsed_h = _parse_human_yt_date(dt_node["simpleText"])
                if parsed_h:
                    pub_dt = parsed_h
                    break

    api_key_m = re.search(r'"INNERTUBE_API_KEY":"([^"]+)"', html)
    api_key = api_key_m.group(1) if api_key_m else None
    cont_tokens = [
        cmd.get("token") for cmd in _walk_json(init_data, "continuationCommand")
        if isinstance(cmd, dict) and cmd.get("token")
    ] if init_data else []

    comment_total_hint = 0
    for hdr in _walk_json(init_data, "commentsEntryPointHeaderRenderer") if init_data else []:
        if isinstance(hdr, dict):
            cnt_txt = (hdr.get("commentCount") or {}).get("simpleText")
            if cnt_txt:
                comment_total_hint = _parse_yt_compact_number(cnt_txt)
                break

    hashtags = list(dict.fromkeys(re.findall(r"#[A-Za-z0-9_.]+", f"{title} {desc}")))
    mentions = list(dict.fromkeys(re.findall(r"@[A-Za-z0-9_.]+", f"{title} {desc}")))

    duration_sec: Optional[int] = None
    m_len = re.search(r'"lengthSeconds"\s*:\s*"(\d+)"', html)
    if m_len and int(m_len.group(1)) > 0:
        duration_sec = int(m_len.group(1))

    thumbnail_url: Optional[str] = None
    m_thumb = re.search(r'<meta\s+property="og:image"\s+content="([^"]+)"', html)
    if m_thumb:
        thumbnail_url = m_thumb.group(1).strip()

    return {
        "title": title.strip(),
        "description": desc.strip(),
        "views": views,
        "likes": likes,
        "duration_sec": duration_sec,
        "thumbnail_url": thumbnail_url,
        "comment_total_hint": comment_total_hint,
        "published_dt": pub_dt,
        "hashtags": hashtags,
        "mentions": mentions,
        "api_key": api_key,
        "continuation_tokens": cont_tokens,
    }


def _parse_yt_comments_from_next(payload: Dict[str, Any], video_id: str, video_url: str, owner_handle: str) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Extracts commentEntityPayload items & next continuation token from youtubei/v1/next response."""
    comments: List[Dict[str, Any]] = []
    seen = set()

    for ce in _walk_json(payload, "commentEntityPayload"):
        if not isinstance(ce, dict):
            continue
        props = ce.get("properties") or {}
        text = ((props.get("content") or {}).get("content") or "").strip()
        if not text:
            continue
        author = ((ce.get("author") or {}).get("displayName") or "yt_user").strip()
        cid_raw = str(props.get("commentId") or "").strip()
        if not cid_raw:
            cid_raw = hashlib.md5(f"{video_id}_{author}_{text}".encode("utf-8")).hexdigest()[:12]
        full_cid = f"YT_{video_id}_{cid_raw}"
        if full_cid in seen:
            continue
        seen.add(full_cid)

        comments.append({
            "comment_id": full_cid,
            "author": author.lstrip("@"),
            "text": text,
            "comment_url": f"{video_url}&lc={cid_raw}",
            "is_brand_reply": bool(owner_handle and author.lstrip("@").lower() == owner_handle.lstrip("@").lower()),
            "timestamp": datetime.datetime.utcnow().isoformat(),
        })

    next_tok = None
    for cont in _walk_json(payload, "continuationCommand"):
        if isinstance(cont, dict) and cont.get("token"):
            next_tok = cont["token"]
    return comments, next_tok


class YouTubeIngestionAgent(BaseScraperRunner):
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(platform_name="youtube", config=config)
        self.preprocessor = TextPreprocessor()
        self.classifier = IntentClassifier()
        self.rate_limit_sec = float(self.config.get("rate_limit_sec", 0.5))
        self.last_profile_data: Optional[Dict[str, Any]] = None
        self.last_run_status: Dict[str, Any] = {"status": "ok", "message": ""}
        self.last_rejected_by_oa: int = 0

    def authenticate(self) -> bool:
        return True

    def scrape_youtube(
        self,
        target_account: str,
        limit_posts: int = 20,
        limit_comments_per_post: int = 15,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 150,
        progress_callback: Optional[Any] = None,
        stream_type: str = "keyword",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Scrapes real YouTube videos & comments for account, hashtag, or keyword OA streams."""
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "keyword"

        clean_target, _ = normalize_oa_content(st_type, target_account, "youtube")
        if not clean_target:
            clean_target = target_account.strip()

        if st_type == "account":
            handle = clean_target.lstrip("@")
            target_url = f"https://www.youtube.com/@{handle}/videos"
        elif st_type == "hashtag":
            tag_slug = re.sub(r"[^a-zA-Z0-9_]", "", clean_target.lstrip("#").replace(" ", ""))
            target_url = f"https://www.youtube.com/hashtag/{tag_slug}"
        else:
            q_enc = urllib.parse.quote_plus(clean_target)
            target_url = f"https://www.youtube.com/results?search_query={q_enc}"

        self.last_profile_data = None
        self.last_run_status = {"account": clean_target, "status": "ok", "message": ""}
        self.last_rejected_by_oa = 0
        results: List[Dict[str, Any]] = []

        try:
            if progress_callback:
                progress_callback(f"[YOUTUBE BOT] Membuka {st_type} '{clean_target}' -> {target_url}...")
            resp = requests.get(target_url, headers=_YT_HEADERS, cookies=_YT_COOKIES, timeout=18)
            if resp.status_code == 404:
                msg = f"Target YouTube '{clean_target}' tidak ditemukan (404)."
                self.last_run_status = {"account": clean_target, "status": "not_found", "message": msg}
                return []
            resp.raise_for_status()

            init_data = _parse_yt_initial_data(resp.text)
            if st_type == "account":
                self.last_profile_data = _parse_yt_channel_profile(init_data, clean_target, target_url)

            candidates = _extract_yt_video_items(init_data, clean_target, st_type)

            # Paginate deeper via Innertube browse/search continuation if historical date_from or larger limit requested
            list_api_m = re.search(r'"INNERTUBE_API_KEY":"([^"]+)"', resp.text)
            list_api_key = list_api_m.group(1) if list_api_m else None
            list_conts = [
                c.get("token") for c in _walk_json(init_data, "continuationCommand")
                if isinstance(c, dict) and c.get("token")
            ] if init_data else []
            max_extra_pages = 4 if date_from else (2 if limit_posts > 25 else 0)
            seen_cand_ids = {c["video_id"] for c in candidates}
            endpoint_name = "search" if st_type == "keyword" else "browse"
            next_list_tok = list_conts[-1] if list_conts else None

            for _ in range(max_extra_pages):
                if not (list_api_key and next_list_tok):
                    break
                if not date_from and len(candidates) >= limit_posts * 2:
                    break
                try:
                    rp_more = requests.post(
                        f"https://www.youtube.com/youtubei/v1/{endpoint_name}?key={list_api_key}",
                        json={
                            "context": {"client": {"clientName": "WEB", "clientVersion": "2.20241120.00.00", "hl": "id", "gl": "ID"}},
                            "continuation": next_list_tok,
                        },
                        timeout=14,
                    )
                    more_json = rp_more.json()
                    more_items = _extract_yt_video_items(more_json, clean_target, st_type)
                    if not more_items:
                        break
                    for mi in more_items:
                        if mi["video_id"] not in seen_cand_ids:
                            seen_cand_ids.add(mi["video_id"])
                            candidates.append(mi)
                    more_conts = [
                        c.get("token") for c in _walk_json(more_json, "continuationCommand")
                        if isinstance(c, dict) and c.get("token")
                    ]
                    next_list_tok = more_conts[-1] if more_conts else None
                except Exception:
                    break

            if not candidates:
                msg = f"Tidak ada video YouTube ditemukan untuk '{clean_target}' ({st_type})."
                self.last_run_status = {"account": clean_target, "status": "empty", "message": msg}
                if progress_callback:
                    progress_callback(f"[YOUTUBE BOT WARNING] {msg}")
                return []

            if progress_callback:
                progress_callback(f"[YOUTUBE BOT] Ditemukan {len(candidates)} kandidat video, memeriksa metadata, komentar & rule OA...")

            for stub in candidates:
                if len(results) >= limit_posts:
                    break
                vid = stub["video_id"]
                v_url = stub["post_url"]
                try:
                    rw = requests.get(v_url, headers=_YT_HEADERS, cookies=_YT_COOKIES, timeout=15)
                    meta = _parse_yt_watch_metadata(rw.text, fallback_title=stub["title"])
                except Exception as w_err:
                    if progress_callback:
                        progress_callback(f"[YOUTUBE BOT WARNING] Gagal memuat watch {vid}: {w_err}")
                    continue

                pub_dt = meta["published_dt"]
                if pub_dt is None:
                    if date_from or date_to:
                        continue
                    pub_dt = datetime.datetime.utcnow()
                pub_date = pub_dt.date()
                if date_from and pub_date < date_from:
                    continue
                if date_to and pub_date > date_to:
                    continue

                target_comm_cap = max_comments_cap if fetch_all_comments else limit_comments_per_post
                collected_comments: List[Dict[str, Any]] = []
                api_key = meta.get("api_key")
                tokens = list(meta.get("continuation_tokens") or [])

                if api_key and tokens and target_comm_cap > 0:
                    seen_cids = set()
                    # Usually the comment continuation token is near the end of continuationCommand list
                    for tok in reversed(tokens):
                        if len(collected_comments) >= target_comm_cap:
                            break
                        cur_tok = tok
                        rounds = 0
                        while cur_tok and len(collected_comments) < target_comm_cap and rounds < (4 if fetch_all_comments else 1):
                            rounds += 1
                            try:
                                rn = requests.post(
                                    f"https://www.youtube.com/youtubei/v1/next?key={api_key}",
                                    json={
                                        "context": {"client": {"clientName": "WEB", "clientVersion": "2.20241120.00.00", "hl": "id", "gl": "ID"}},
                                        "continuation": cur_tok
                                    },
                                    timeout=12
                                )
                                parsed_cs, next_tok = _parse_yt_comments_from_next(
                                    rn.json(), vid, v_url, stub.get("channel_name") or clean_target
                                )
                                if not parsed_cs:
                                    break
                                for c_item in parsed_cs:
                                    if c_item["comment_id"] not in seen_cids:
                                        seen_cids.add(c_item["comment_id"])
                                        collected_comments.append(c_item)
                                cur_tok = next_tok
                            except Exception:
                                break
                        if collected_comments:
                            break

                collected_comments = collected_comments[:target_comm_cap]
                caption_full = f"{meta['title']}\n\n{meta['description'] or stub['snippet']}".strip()

                oa_passed, oa_reason = evaluate_oa_filter(
                    content_text=caption_full,
                    include_rules=include_rules,
                    exclude_rules=exclude_rules,
                    hashtags=meta.get("hashtags"),
                    extra_texts=[c.get("text", "") for c in collected_comments]
                )
                if not oa_passed:
                    self.last_rejected_by_oa += 1
                    if progress_callback:
                        progress_callback(f"[OA FILTER SKIP] Video {vid} ditolak aturan OA ({oa_reason}).")
                    continue

                views_val = meta["views"] or stub.get("views", 0)
                comments_metric = meta["comment_total_hint"] or len(collected_comments)
                results.append({
                    "post_id": f"YT_{vid}",
                    "post_type": "video",
                    "post_url": v_url,
                    "thumbnail_url": meta.get("thumbnail_url") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    "duration_sec": meta.get("duration_sec"),
                    "author_username": stub.get("channel_name") or (clean_target if st_type == "account" else None),
                    "hashtags": meta["hashtags"],
                    "mentions": meta["mentions"],
                    "platform": "youtube",
                    "brand_name": clean_target,
                    "source_stream_type": st_type,
                    "content_text": caption_full or f"[Video YouTube {vid}]",
                    "timestamp": pub_dt.isoformat(),
                    "metrics": {
                        "likes": meta["likes"],
                        "comments": comments_metric,
                        "views": views_val
                    },
                    "extracted_comments": collected_comments
                })
                if progress_callback:
                    progress_callback(
                        f"[YOUTUBE BOT] Video {len(results)}/{limit_posts} ({vid}): "
                        f"{views_val:,} views · {meta['likes']:,} likes · {len(collected_comments)} komentar."
                    )

        except Exception as e:
            err_msg = f"Kegagalan scraping YouTube: {e}"
            self.last_run_status = {"account": clean_target, "status": "error", "message": err_msg}
            if progress_callback:
                progress_callback(f"[YOUTUBE BOT ERROR] {err_msg}")

        return results

    def fetch_brand_posts(self, target_account: str, limit: int = 10) -> List[Dict[str, Any]]:
        return self.scrape_youtube(target_account, limit_posts=limit, stream_type="account")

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
        limit_posts: int = 20,
        limit_comments_per_post: int = 15,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 150,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None,
        group_name: Optional[str] = None,
        content_value: Optional[str] = None
    ) -> Dict[str, Any]:
        """Runs live YouTube extraction and saves strictly real videos, snapshots & comments into DB."""
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "keyword"

        clean_brand, norm_orig = normalize_oa_content(st_type, target_account, "youtube")
        if not clean_brand:
            clean_brand = target_account.strip()
        orig_content = content_value or norm_orig or target_account

        ws = db.query(Workspace).filter(Workspace.workspace_id == workspace_id).first()
        if not ws:
            ws = Workspace(workspace_id=workspace_id, name=f"Workspace {workspace_id}", domain_type="fashion_konveksi")
            db.add(ws)
            db.flush()

        domain_config = get_domain_config(ws.domain_type)
        classifier = IntentClassifier(domain_config)
        custom_pos = ws.custom_positive_words if isinstance(ws.custom_positive_words, list) else []
        custom_neg = ws.custom_negative_words if isinstance(ws.custom_negative_words, list) else []

        scraped_posts = self.scrape_youtube(
            target_account=clean_brand,
            limit_posts=limit_posts,
            limit_comments_per_post=limit_comments_per_post,
            date_from=date_from,
            date_to=date_to,
            fetch_all_comments=fetch_all_comments,
            max_comments_cap=max_comments_cap,
            progress_callback=progress_callback,
            stream_type=st_type,
            include_rules=include_rules,
            exclude_rules=exclude_rules
        )

        profile_saved = False
        if st_type == "account" and self.last_profile_data and self.last_profile_data.get("followers_count") is not None:
            db.add(ProfileSnapshot(
                workspace_id=ws.id,
                platform="youtube",
                username=clean_brand,
                brand_type=brand_type,
                full_name=self.last_profile_data.get("full_name"),
                bio_text=self.last_profile_data.get("bio_text"),
                followers_count=self.last_profile_data.get("followers_count"),
                profile_url=self.last_profile_data.get("profile_url")
            ))
            db.flush()
            profile_saved = True

        posts_added = 0
        posts_updated = 0
        comments_added = 0

        for p_data in scraped_posts:
            post_id = p_data["post_id"]
            existing_post = db.query(Post).filter(Post.workspace_id == ws.id, Post.post_id == post_id).first()
            parsed_dt = datetime.datetime.fromisoformat(p_data["timestamp"])

            if not existing_post:
                existing_post = Post(
                    workspace_id=ws.id,
                    post_id=post_id,
                    platform="youtube",
                    brand_name=clean_brand,
                    author_username=p_data.get("author_username") or (clean_brand if st_type == "account" else None),
                    brand_type=brand_type,
                    source_stream_type=p_data.get("source_stream_type", st_type),
                    post_type="video",
                    post_url=p_data.get("post_url"),
                    thumbnail_url=p_data.get("thumbnail_url"),
                    duration_sec=p_data.get("duration_sec"),
                    hashtags=p_data.get("hashtags", []),
                    mentions=p_data.get("mentions", []),
                    product_category=product_category or None,
                    price_mentioned=price_mentioned,
                    content_text=p_data["content_text"],
                    likes_count=p_data["metrics"]["likes"],
                    comments_count=p_data["metrics"]["comments"],
                    views_count=p_data["metrics"].get("views", 0),
                    posted_at=parsed_dt,
                    last_scraped_at=datetime.datetime.utcnow()
                )
                db.add(existing_post)
                db.flush()
                posts_added += 1
            else:
                incoming_st = p_data.get("source_stream_type", st_type)
                if not (existing_post.source_stream_type == "account" and incoming_st != "account"):
                    existing_post.brand_name = clean_brand
                    existing_post.brand_type = brand_type
                    existing_post.source_stream_type = incoming_st
                existing_post.author_username = existing_post.author_username or p_data.get("author_username") or (clean_brand if st_type == "account" else None)
                existing_post.post_url = p_data.get("post_url")
                if p_data.get("thumbnail_url"):
                    existing_post.thumbnail_url = p_data["thumbnail_url"]
                if p_data.get("duration_sec"):
                    existing_post.duration_sec = p_data["duration_sec"]
                existing_post.hashtags = p_data.get("hashtags", [])
                existing_post.mentions = p_data.get("mentions", [])
                existing_post.content_text = p_data["content_text"]
                existing_post.likes_count = p_data["metrics"]["likes"]
                existing_post.comments_count = p_data["metrics"]["comments"]
                if p_data["metrics"].get("views", 0) > 0:
                    existing_post.views_count = p_data["metrics"]["views"]
                existing_post.posted_at = parsed_dt
                existing_post.last_scraped_at = datetime.datetime.utcnow()
                db.flush()
                posts_updated += 1

            for c_data in p_data.get("extracted_comments", []):
                cid = c_data["comment_id"]
                if db.query(Comment).filter(Comment.workspace_id == ws.id, Comment.comment_id == cid).first():
                    continue
                clean_text, is_spam = self.preprocessor.process(c_data["text"])
                if not clean_text or is_spam:
                    clean_text = c_data["text"]
                norm_text = self.preprocessor.normalize_slang(clean_text)

                new_comment = Comment(
                    workspace_id=ws.id,
                    post_id=existing_post.id,
                    comment_id=cid,
                    author=c_data["author"],
                    text_raw=c_data["text"],
                    text_clean=norm_text,
                    comment_url=c_data.get("comment_url") or p_data.get("post_url"),
                    is_brand_reply=bool(c_data.get("is_brand_reply", False)),
                    commented_at=datetime.datetime.fromisoformat(c_data["timestamp"])
                )
                db.add(new_comment)
                db.flush()
                comments_added += 1

                analysis = classifier.classify_all(norm_text, raw_text=c_data["text"], custom_pos_words=custom_pos, custom_neg_words=custom_neg)
                db.add(CommentAnalysis(
                    workspace_id=ws.id,
                    comment_id=new_comment.id,
                    buying_intent=analysis["buying_intent"]["intent"],
                    buying_intent_score=analysis["buying_intent"]["score"],
                    price_sensitivity=analysis["price_sensitivity"]["sensitive"],
                    price_sensitivity_type=analysis["price_sensitivity"]["type"],
                    friction_detected=analysis["friction"]["detected"],
                    friction_category=analysis["friction"]["category"],
                    friction_score=analysis["friction"]["score"],
                    extracted_attributes=analysis["attributes"],
                    sentiment=analysis["sentiment"]["label"],
                    topic=analysis["topic"],
                    is_manual_sentiment=False
                ))

        if scraped_posts or profile_saved:
            mon_obj = (
                db.query(MonitoredObject)
                .filter(
                    MonitoredObject.workspace_id == ws.id,
                    MonitoredObject.platform == "youtube",
                    func.lower(MonitoredObject.username) == clean_brand.lower()
                )
                .first()
            )
            now_utc = datetime.datetime.utcnow()
            if not mon_obj:
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="youtube",
                    stream_type=st_type,
                    username=clean_brand,
                    content_value=orig_content,
                    brand_type=brand_type,
                    group_name=group_name or ("Brand Utama" if brand_type == "own" else "Kompetitor"),
                    include_keywords=include_rules,
                    exclude_keywords=exclude_rules,
                    is_active=True,
                    last_synced_at=now_utc
                ))
            else:
                mon_obj.last_synced_at = now_utc
                mon_obj.brand_type = brand_type
                mon_obj.stream_type = st_type
                if orig_content:
                    mon_obj.content_value = orig_content
                if group_name:
                    mon_obj.group_name = group_name
                if include_rules is not None:
                    mon_obj.include_keywords = include_rules
                if exclude_rules is not None:
                    mon_obj.exclude_keywords = exclude_rules

        db.commit()
        return {
            "platform": "youtube",
            "workspace_id": workspace_id,
            "stream_type": st_type,
            "account": clean_brand,
            "profile_saved": profile_saved,
            "profile_data": self.last_profile_data,
            "posts_added": posts_added,
            "posts_updated": posts_updated,
            "comments_added": comments_added,
            "rejected_by_oa": self.last_rejected_by_oa,
            "status_info": self.last_run_status
        }
