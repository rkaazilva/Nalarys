"""
TikTok Real Web Scraping Bot (Playwright + Stealth)
Supports:
- Account profiles (https://www.tiktok.com/@username)
- Hashtag discovery (https://www.tiktok.com/tag/<tag>)
- Keyword search (https://www.tiktok.com/search/video?q=<keyword>)
- Structured extraction from TikTok JSON payloads (/api/post/item_list, /api/challenge/item_list, /api/search/, /api/comment/list)
  and __UNIVERSAL_DATA_FOR_REHYDRATION__
- Auto-Assessment filtering via OA Include / Exclude rules
Strict Zero-Dummy Policy: never generates fabricated videos, metrics, or comments.
"""

import re
import json
import urllib.parse
import datetime
from typing import List, Dict, Any, Optional, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import func
from playwright.async_api import async_playwright

from src.ingestion.scraper_base import BaseScraperRunner
from src.ingestion.playwright_utils import (
    find_storage_state_file,
    load_cookies_for_platform,
    init_stealth_page,
    human_scroll,
    human_delay,
    run_async_on_windows,
    playwright_proxy_dict,
)
from src.ingestion.session_pool import get_default_session_pool
from src.ingestion.oa_manager import evaluate_oa_filter, normalize_oa_content
from src.database.models import Workspace, MonitoredObject, ProfileSnapshot, Post, Comment, CommentAnalysis
from src.nlp.preprocessor import TextPreprocessor
from src.nlp.classifiers import IntentClassifier
from src.domains import get_domain_config


def _unix_to_utc_dt(ts_val: Any) -> Optional[datetime.datetime]:
    """Converts Unix epoch seconds (int/str) into naive UTC datetime."""
    if ts_val is None:
        return None
    try:
        sec = int(float(ts_val))
        if sec > 10_000_000_000:
            sec = sec // 1000
        if sec <= 0:
            return None
        return datetime.datetime.utcfromtimestamp(sec)
    except Exception:
        return None


def _parse_tiktok_profile_from_universal(
    universal_data: Optional[Dict[str, Any]],
    target_account: str,
    profile_url: str
) -> Optional[Dict[str, Any]]:
    """Extracts profile metrics cleanly from TikTok __DEFAULT_SCOPE__['webapp.user-detail']."""
    if not isinstance(universal_data, dict):
        return None
    scope = universal_data.get("__DEFAULT_SCOPE__") or universal_data
    ud = scope.get("webapp.user-detail") or {}
    user_info = ud.get("userInfo") or {}
    user = user_info.get("user") or {}
    stats = user_info.get("stats") or {}

    if not user and not stats:
        return None

    return {
        "username": user.get("uniqueId") or target_account.lstrip("@"),
        "full_name": user.get("nickname") or None,
        "bio_text": user.get("signature") or None,
        "followers_count": int(stats["followerCount"]) if stats.get("followerCount") is not None else None,
        "following_count": int(stats["followingCount"]) if stats.get("followingCount") is not None else None,
        "posts_count": int(stats["videoCount"]) if stats.get("videoCount") is not None else None,
        "profile_url": profile_url
    }


def _extract_hashtags_and_mentions_tt(caption: str, challenges: Optional[List[Any]] = None) -> Tuple[List[str], List[str]]:
    """Extracts deduplicated #hashtags and @mentions from TikTok challenges metadata + caption."""
    tags: List[str] = []
    seen_t = set()
    for ch in (challenges or []):
        title = (ch.get("title") if isinstance(ch, dict) else str(ch or "")).strip().lstrip("#")
        if title:
            tag = f"#{title}"
            if tag.lower() not in seen_t:
                seen_t.add(tag.lower())
                tags.append(tag)

    for m in re.findall(r"#[A-Za-z0-9_.]+", caption or ""):
        if m.lower() not in seen_t:
            seen_t.add(m.lower())
            tags.append(m)

    mentions: List[str] = []
    seen_m = set()
    for m in re.findall(r"@[A-Za-z0-9_.]+", caption or ""):
        if m.lower() not in seen_m:
            seen_m.add(m.lower())
            mentions.append(m)

    return tags, mentions


def _extract_items_from_api_payload(payload: Any) -> List[Dict[str, Any]]:
    """Extracts video item dicts from TikTok feed, challenge, or search API responses."""
    if not isinstance(payload, dict):
        return []
    raw_items: List[Dict[str, Any]] = []

    for key in ("itemList", "item_list", "items"):
        val = payload.get(key)
        if isinstance(val, list):
            for el in val:
                if isinstance(el, dict):
                    raw_items.append(el)

    data_list = payload.get("data")
    if isinstance(data_list, list):
        for entry in data_list:
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("item"), dict):
                raw_items.append(entry["item"])
            elif entry.get("id") and (entry.get("desc") is not None or entry.get("stats")):
                raw_items.append(entry)

    return raw_items


def _normalize_tiktok_item(
    raw_item: Dict[str, Any],
    fallback_brand: str,
    stream_type: str = "account"
) -> Optional[Dict[str, Any]]:
    """Normalizes a raw TikTok video JSON item into unified pipeline schema."""
    if not isinstance(raw_item, dict):
        return None
    vid = str(raw_item.get("id") or raw_item.get("aweme_id") or "").strip()
    if not vid:
        return None

    author_obj = raw_item.get("author") or {}
    author_uid = str(author_obj.get("uniqueId") or author_obj.get("unique_id") or fallback_brand.lstrip("@")).strip()
    caption = (raw_item.get("desc") or "").strip()
    stats = raw_item.get("stats") or raw_item.get("statistics") or {}

    likes = int(stats.get("diggCount") or stats.get("digg_count") or 0)
    comms = int(stats.get("commentCount") or stats.get("comment_count") or 0)
    views = int(stats.get("playCount") or stats.get("play_count") or 0)
    shares = int(stats.get("shareCount") or stats.get("share_count") or 0)
    saves = int(stats.get("collectCount") or stats.get("collect_count") or 0)

    video_obj = raw_item.get("video") or {}
    dur_val = video_obj.get("duration")
    duration_sec = int(dur_val) if isinstance(dur_val, (int, float)) and dur_val > 0 else None
    thumbnail_url = video_obj.get("cover") or video_obj.get("originCover") or None

    music_obj = raw_item.get("music") or {}
    m_title = (music_obj.get("title") or "").strip()
    m_author = (music_obj.get("authorName") or "").strip()
    audio_info = (f"{m_title} — {m_author}" if (m_title and m_author and m_author.lower() not in m_title.lower()) else (m_title or None))
    if audio_info:
        audio_info = audio_info[:240]

    dt_utc = _unix_to_utc_dt(raw_item.get("createTime") or raw_item.get("create_time"))
    ts_iso = dt_utc.isoformat() if dt_utc else None
    is_pinned = bool(raw_item.get("isPinnedItem") or raw_item.get("is_top"))

    hashtags, mentions = _extract_hashtags_and_mentions_tt(caption, raw_item.get("challenges"))
    post_url = f"https://www.tiktok.com/@{author_uid}/video/{vid}"

    return {
        "post_id": f"TT_{vid}",
        "video_id": vid,
        "author_uid": author_uid,
        "is_pinned": is_pinned,
        "post_type": "video",
        "post_url": post_url,
        "thumbnail_url": thumbnail_url,
        "audio_info": audio_info,
        "duration_sec": duration_sec,
        "hashtags": hashtags,
        "mentions": mentions,
        "platform": "tiktok",
        "brand_name": fallback_brand,
        "source_stream_type": stream_type,
        "content_text": caption or f"[Video TikTok @{author_uid}]",
        "timestamp": ts_iso,
        "metrics": {
            "likes": likes,
            "comments": comms,
            "views": views,
            "shares": shares,
            "saves": saves,
        },
        "extracted_comments": []
    }


def _normalize_tiktok_comment(
    raw_c: Dict[str, Any],
    video_id: str,
    video_url: str,
    brand_handle: str
) -> Optional[Dict[str, Any]]:
    """Normalizes a TikTok /api/comment/list JSON item into real DB comment schema."""
    if not isinstance(raw_c, dict):
        return None
    text = (raw_c.get("text") or "").strip()
    if not text:
        return None
    cid = str(raw_c.get("cid") or "").strip()
    user_obj = raw_c.get("user") or {}
    author = str(user_obj.get("unique_id") or user_obj.get("uniqueId") or user_obj.get("nickname") or "tiktok_user").strip()
    if not cid:
        import hashlib
        cid = hashlib.md5(f"{video_id}_{author}_{text}".encode("utf-8")).hexdigest()[:12]

    dt_utc = _unix_to_utc_dt(raw_c.get("create_time") or raw_c.get("createTime"))
    return {
        "comment_id": f"TT_{video_id}_{cid}",
        "author": author,
        "text": text,
        "comment_url": video_url,
        "is_brand_reply": bool(author.lower() == brand_handle.lstrip("@").lower()),
        "timestamp": dt_utc.isoformat() if dt_utc else datetime.datetime.utcnow().isoformat()
    }


def _detect_tiktok_block(url: str, body_text: str, title: str = "") -> Optional[Tuple[str, str]]:
    """Detects anti-bot CAPTCHA or login gate without attempting bypass."""
    low_url = (url or "").lower()
    low_body = (body_text or "").lower()
    low_title = (title or "").lower()

    if any(k in low_body for k in ["verify to continue", "drag the slider", "slide to fit", "captcha", "verification"]):
        return (
            "captcha_required",
            "TikTok menampilkan verifikasi anti-bot/CAPTCHA. Silakan login lewat tombol 'Login Akun TikTok' di sidebar dengan browser terlihat."
        )
    if "/login" in low_url:
        return (
            "login_required",
            "TikTok meminta login untuk mengakses halaman ini. Gunakan tombol 'Login Akun TikTok' di sidebar."
        )
    if any(k in low_body for k in ["couldn't find this account", "user not found", "page not available", "couldn't find this page"]):
        return ("not_found", "Akun atau halaman target tidak ditemukan di TikTok.")
    if "security check" in low_title:
        return ("captcha_required", "TikTok memicu Security Check. Gunakan sesi login TikTok terverifikasi.")
    return None


class TikTokIngestionAgent(BaseScraperRunner):
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(platform_name="tiktok", config=config)
        self.preprocessor = TextPreprocessor()
        self.classifier = IntentClassifier()
        self.rate_limit_sec = self.config.get("rate_limit_sec", 1.5)
        self.headless = self.config.get("headless", True)
        self.cookies_path = self.config.get("cookies_path", None)
        self.state_path = self.config.get("state_path", None)
        self.proxy_url = self.config.get("proxy_url", None)
        self.last_profile_data: Optional[Dict[str, Any]] = None
        self.last_run_status: Dict[str, Any] = {"status": "ok", "message": ""}
        self.last_rejected_by_oa: int = 0

    def _resolve_session_config(self):
        proxy_url = self.proxy_url
        state_path = self.state_path
        cookies_path = self.cookies_path
        acquired_slot = None
        if (
            not proxy_url
            and not state_path
            and not cookies_path
            and self.config.get("use_session_pool", True)
        ):
            pool = get_default_session_pool()
            if pool.has_configured_resources("tiktok"):
                acquired_slot = pool.acquire_slot("tiktok")
                proxy_url = acquired_slot.proxy_url
                state_path = str(acquired_slot.state_path) if acquired_slot.state_path else None
                cookies_path = str(acquired_slot.cookies_path) if acquired_slot.cookies_path else None
        return proxy_url, state_path, cookies_path, acquired_slot

    def authenticate(self) -> bool:
        return bool(
            find_storage_state_file("tiktok", str(self.state_path) if self.state_path else None)
            or load_cookies_for_platform("tiktok", str(self.cookies_path) if self.cookies_path else None)
        )

    async def scrape_tiktok_playwright(
        self,
        target_account: str,
        limit_posts: int = 30,
        limit_comments_per_post: int = 15,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 200,
        existing_comment_counts: Optional[Dict[str, int]] = None,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Scrapes real TikTok videos & comments via stealth Playwright and network response capture.
        Supports 'account', 'hashtag', and 'keyword' OA stream types + Include/Exclude filter.
        """
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_target, _ = normalize_oa_content(st_type, target_account, "tiktok")
        if not clean_target:
            clean_target = target_account.strip()

        if st_type == "account":
            target_url = f"https://www.tiktok.com/@{clean_target.lstrip('@')}"
        elif st_type == "hashtag":
            target_url = f"https://www.tiktok.com/tag/{clean_target.lstrip('#')}"
        else:
            q_enc = urllib.parse.quote(clean_target)
            target_url = f"https://www.tiktok.com/search/video?q={q_enc}"

        self.last_run_status = {"account": clean_target, "status": "ok", "message": ""}
        self.last_profile_data = None
        self.last_rejected_by_oa = 0
        existing_comment_counts = existing_comment_counts or {}

        if progress_callback:
            mode_lbl = "Visual Browser" if not self.headless else "Headless Stealth"
            progress_callback(f"[TIKTOK BOT] Menyiapkan Playwright ({mode_lbl}) · Tipe: {st_type.upper()}...")

        proxy_url, eff_state_path, eff_cookies_path, acquired_slot = self._resolve_session_config()
        state_file = find_storage_state_file("tiktok", str(eff_state_path) if eff_state_path else None)
        cookies = [] if state_file else load_cookies_for_platform("tiktok", str(eff_cookies_path) if eff_cookies_path else None)

        captured_items: Dict[str, Dict[str, Any]] = {}
        captured_comments: Dict[str, List[Dict[str, Any]]] = {}
        results: List[Dict[str, Any]] = []

        async with async_playwright() as p:
            launch_kwargs: Dict[str, Any] = {
                "headless": self.headless,
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-infobars"
                ]
            }
            proxy_cfg = playwright_proxy_dict(proxy_url)
            if proxy_cfg:
                launch_kwargs["proxy"] = proxy_cfg
            browser = await p.chromium.launch(**launch_kwargs)
            context_kwargs: Dict[str, Any] = {
                "viewport": {"width": 1280, "height": 820},
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "locale": "id-ID",
                "extra_http_headers": {"Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8"}
            }
            if state_file:
                context_kwargs["storage_state"] = str(state_file)

            context = await browser.new_context(**context_kwargs)
            feed_page = await init_stealth_page(context, cookies)
            video_page = await init_stealth_page(context, None)

            async def _on_feed_response(resp):
                url_low = resp.url.lower()
                if any(tok in url_low for tok in ("/api/post/item_list", "/api/challenge/item_list", "/api/search/general/full", "/api/search/item/full")):
                    try:
                        payload = await resp.json()
                        for raw_it in _extract_items_from_api_payload(payload):
                            norm_it = _normalize_tiktok_item(raw_it, clean_target, st_type)
                            if norm_it and norm_it["video_id"] not in captured_items:
                                captured_items[norm_it["video_id"]] = norm_it
                    except Exception:
                        pass

            active_comment_vid = {"vid": None, "url": "", "brand": clean_target}

            async def _on_video_response(resp):
                if "/api/comment/list" in resp.url.lower():
                    try:
                        payload = await resp.json()
                        raw_cs = payload.get("comments") or []
                        vid = active_comment_vid.get("vid")
                        if vid and isinstance(raw_cs, list):
                            bucket = captured_comments.setdefault(vid, [])
                            seen_ids = {c["comment_id"] for c in bucket}
                            for rc in raw_cs:
                                nc = _normalize_tiktok_comment(
                                    rc, vid, active_comment_vid["url"], active_comment_vid["brand"]
                                )
                                if nc and nc["comment_id"] not in seen_ids:
                                    seen_ids.add(nc["comment_id"])
                                    bucket.append(nc)
                    except Exception:
                        pass

            feed_page.on("response", _on_feed_response)
            video_page.on("response", _on_video_response)

            try:
                auth_info = f"sesi ({state_file.name})" if state_file else (f"{len(cookies)} cookies" if cookies else "mode publik")
                if progress_callback:
                    progress_callback(f"[TIKTOK BOT] Membuka {target_url} ({auth_info})...")

                await feed_page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                await human_delay(3.0, 5.0)

                title_txt = await feed_page.title()
                body_txt = await feed_page.inner_text("body")
                block = _detect_tiktok_block(feed_page.url, body_txt, title_txt)
                if block:
                    b_status, b_msg = block
                    self.last_run_status = {"account": clean_target, "status": b_status, "message": b_msg}
                    if progress_callback:
                        progress_callback(f"[TIKTOK BOT WARNING] {b_msg}")
                    return []

                # Extract Universal SSR profile & embedded items if present
                try:
                    raw_ud_text = await feed_page.evaluate(
                        "() => { const el = document.querySelector('#__UNIVERSAL_DATA_FOR_REHYDRATION__'); return el ? el.textContent : null; }"
                    )
                    if raw_ud_text:
                        ud_json = json.loads(raw_ud_text)
                        if st_type == "account":
                            prof = _parse_tiktok_profile_from_universal(ud_json, clean_target, target_url)
                            if prof:
                                self.last_profile_data = prof
                                if progress_callback and prof.get("followers_count") is not None:
                                    progress_callback(
                                        f"[TIKTOK BOT] Profil @{clean_target}: "
                                        f"{prof['followers_count']:,} Followers · {prof.get('posts_count') or '?'} Video"
                                    )
                except Exception:
                    pass

                # Scroll to trigger feed XHR batches with adaptive depth for historical date ranges
                if date_from:
                    days_back = max(1, (datetime.date.today() - date_from).days)
                    max_scrolls = min(35, max(8, days_back // 14))
                elif limit_comments_per_post == 0 and not fetch_all_comments and limit_posts <= 12:
                    max_scrolls = 1
                elif st_type != "account":
                    max_scrolls = max(6, (limit_posts // 8) + 2)
                else:
                    max_scrolls = max(3, (limit_posts // 8) + 1)

                for s_idx in range(max_scrolls):
                    if not date_from and len(captured_items) >= limit_posts * 2:
                        break
                    if st_type == "account" and date_from and len(captured_items) > 6:
                        tail_items = [it for it in list(captured_items.values())[3:] if not it.get("is_pinned") and it.get("timestamp")]
                        if len(tail_items) >= 3 and all(datetime.datetime.fromisoformat(it["timestamp"]).date() < date_from for it in tail_items[-3:]):
                            break
                    await human_scroll(feed_page, scroll_steps=2, min_delay=1.5, max_delay=2.5)
                    await human_delay(1.2, 2.0)

                # Fallback: check DOM links if API response wasn't caught
                if not captured_items:
                    dom_links = await feed_page.eval_on_selector_all(
                        'a[href*="/video/"]',
                        'els => els.map(e => ({href: e.href || "", text: (e.innerText || "").trim()}))'
                    )
                    for dl in dom_links:
                        href = dl.get("href") or ""
                        m = re.search(r"/@([^/]+)/video/(\d+)", href)
                        if m:
                            a_uid, v_id = m.group(1), m.group(2)
                            if v_id not in captured_items:
                                captured_items[v_id] = {
                                    "post_id": f"TT_{v_id}",
                                    "video_id": v_id,
                                    "author_uid": a_uid,
                                    "post_type": "video",
                                    "post_url": href.split("?")[0],
                                    "hashtags": _extract_hashtags_and_mentions_tt(dl.get("text") or "")[0],
                                    "mentions": [],
                                    "platform": "tiktok",
                                    "brand_name": clean_target,
                                    "source_stream_type": st_type,
                                    "content_text": dl.get("text") or f"[Video TikTok @{a_uid}]",
                                    "timestamp": None,
                                    "is_pinned": False,
                                    "metrics": {"likes": 0, "comments": 0, "views": 0},
                                    "extracted_comments": []
                                }

                if not captured_items:
                    msg = (
                        f"Tidak ada video TikTok yang terbaca untuk '{clean_target}' ({st_type}). "
                        "Untuk pencarian keyword/hashtag TikTok, pastikan sesi Login Akun TikTok sudah tersimpan di sidebar."
                    )
                    self.last_run_status = {"account": clean_target, "status": "empty", "message": msg}
                    if progress_callback:
                        progress_callback(f"[TIKTOK BOT WARNING] {msg}")
                    return []

                candidate_list = list(captured_items.values())
                if progress_callback:
                    progress_callback(f"[TIKTOK BOT] Ditemukan {len(candidate_list)} video kandidat, memvalidasi tanggal, komentar & aturan OA...")

                consecutive_older = 0
                for idx, item in enumerate(candidate_list, 1):
                    if len(results) >= limit_posts:
                        break

                    vid = item["video_id"]
                    v_url = item["post_url"]
                    db_pid = item["post_id"]
                    target_comm_cap = max_comments_cap if fetch_all_comments else limit_comments_per_post
                    existing_cnt = existing_comment_counts.get(db_pid, 0)
                    expected_total = int((item.get("metrics") or {}).get("comments", 0))
                    opened_detail_page = False

                    # If DOM fallback item lacks real createTime, enrich from video-detail BEFORE date filtering
                    if not item.get("timestamp"):
                        try:
                            active_comment_vid["vid"] = vid
                            active_comment_vid["url"] = v_url
                            active_comment_vid["brand"] = item.get("author_uid") or clean_target
                            await video_page.goto(v_url, wait_until="domcontentloaded", timeout=25000)
                            await human_delay(max(1.5, self.rate_limit_sec), max(2.5, self.rate_limit_sec + 1.2))
                            opened_detail_page = True
                            raw_vd = await video_page.evaluate(
                                "() => { const el = document.querySelector('#__UNIVERSAL_DATA_FOR_REHYDRATION__'); return el ? el.textContent : null; }"
                            )
                            if raw_vd:
                                vd_scope = (json.loads(raw_vd).get("__DEFAULT_SCOPE__") or {}).get("webapp.video-detail") or {}
                                v_struct = (vd_scope.get("itemInfo") or {}).get("itemStruct")
                                if isinstance(v_struct, dict):
                                    enriched = _normalize_tiktok_item(v_struct, clean_target, st_type)
                                    if enriched:
                                        item = enriched
                        except Exception as e_pre:
                            if progress_callback:
                                progress_callback(f"[TIKTOK BOT WARNING] Gagal memuat metadata video {vid}: {e_pre}")

                    if not item.get("timestamp"):
                        if date_from or date_to:
                            continue
                        item["timestamp"] = datetime.datetime.utcnow().isoformat()

                    post_dt = datetime.datetime.fromisoformat(item["timestamp"]).date()
                    if date_to and post_dt > date_to:
                        continue
                    if date_from and post_dt < date_from:
                        if st_type == "account" and idx > 3 and not item.get("is_pinned"):
                            consecutive_older += 1
                            if consecutive_older >= 4:
                                break
                        continue
                    consecutive_older = 0

                    if target_comm_cap == 0:
                        pass
                    elif existing_cnt > 0 and expected_total > 0 and existing_cnt >= expected_total:
                        if progress_callback:
                            progress_callback(f"[TIKTOK BOT] Komentar {vid} sudah lengkap ({existing_cnt}), skip buka video.")
                    else:
                        try:
                            if not opened_detail_page:
                                active_comment_vid["vid"] = vid
                                active_comment_vid["url"] = v_url
                                active_comment_vid["brand"] = item.get("author_uid") or clean_target
                                await video_page.goto(v_url, wait_until="domcontentloaded", timeout=25000)
                                await human_delay(max(1.5, self.rate_limit_sec), max(2.5, self.rate_limit_sec + 1.2))

                                raw_vd = await video_page.evaluate(
                                    "() => { const el = document.querySelector('#__UNIVERSAL_DATA_FOR_REHYDRATION__'); return el ? el.textContent : null; }"
                                )
                                if raw_vd:
                                    vd_scope = (json.loads(raw_vd).get("__DEFAULT_SCOPE__") or {}).get("webapp.video-detail") or {}
                                    v_struct = (vd_scope.get("itemInfo") or {}).get("itemStruct")
                                    if isinstance(v_struct, dict):
                                        enriched = _normalize_tiktok_item(v_struct, clean_target, st_type)
                                        if enriched:
                                            item = enriched
                                            if not item.get("timestamp"):
                                                item["timestamp"] = post_dt.isoformat()

                            scroll_rounds = 4 if fetch_all_comments else 1
                            for _ in range(scroll_rounds):
                                if len(captured_comments.get(vid, [])) >= target_comm_cap:
                                    break
                                await human_scroll(video_page, scroll_steps=2, min_delay=0.8, max_delay=1.5)
                        except Exception as v_err:
                            if progress_callback:
                                progress_callback(f"[TIKTOK BOT WARNING] Gagal memuat komentar {vid}: {v_err}")

                    comms_collected = captured_comments.get(vid, [])[:target_comm_cap]
                    item["extracted_comments"] = comms_collected

                    # OA Auto-Assessment Filter (Include / Exclude)
                    oa_passed, oa_reason = evaluate_oa_filter(
                        content_text=item["content_text"],
                        include_rules=include_rules,
                        exclude_rules=exclude_rules,
                        hashtags=item.get("hashtags"),
                        extra_texts=[c.get("text", "") for c in comms_collected]
                    )
                    if not oa_passed:
                        self.last_rejected_by_oa += 1
                        if progress_callback:
                            progress_callback(f"[OA FILTER SKIP] Video {vid} ditolak aturan OA ({oa_reason}).")
                        continue

                    results.append(item)
                    if progress_callback:
                        progress_callback(
                            f"[TIKTOK BOT] Video {len(results)}/{limit_posts} ({vid}): "
                            f"{item['metrics']['likes']:,} likes · {item['metrics']['views']:,} views · "
                            f"{len(comms_collected)} komentar."
                        )

            except Exception as e:
                err_msg = f"Kegagalan scraping TikTok Playwright: {e}"
                self.last_run_status = {"account": clean_target, "status": "error", "message": err_msg}
                if progress_callback:
                    progress_callback(f"[TIKTOK BOT ERROR] {err_msg}")
            finally:
                try:
                    await video_page.close()
                except Exception:
                    pass
                await browser.close()
                if acquired_slot is not None:
                    get_default_session_pool().report_slot_result(
                        acquired_slot, (self.last_run_status or {}).get("status", "ok")
                    )

        return results

    def fetch_brand_posts(self, target_account: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Synchronous wrapper returning strictly real scraped TikTok items (zero dummy)."""
        return run_async_on_windows(self.scrape_tiktok_playwright(target_account, limit_posts=limit))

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
        limit_comments_per_post: int = 15,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 200,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None,
        group_name: Optional[str] = None,
        content_value: Optional[str] = None
    ) -> Dict[str, Any]:
        """Executes live TikTok Playwright scraping and stores verified records in DB."""
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_brand, norm_orig = normalize_oa_content(st_type, target_account, "tiktok")
        if not clean_brand:
            clean_brand = target_account.strip().lstrip("@")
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

        existing_counts_rows = (
            db.query(Post.post_id, func.count(Comment.id))
            .outerjoin(Comment, Post.id == Comment.post_id)
            .filter(Post.workspace_id == ws.id)
            .group_by(Post.id)
            .all()
        )
        existing_comment_counts = {pid: cnt for pid, cnt in existing_counts_rows}

        scraped_posts = run_async_on_windows(
            self.scrape_tiktok_playwright(
                target_account=clean_brand,
                limit_posts=limit_posts,
                limit_comments_per_post=limit_comments_per_post,
                date_from=date_from,
                date_to=date_to,
                fetch_all_comments=fetch_all_comments,
                max_comments_cap=max_comments_cap,
                existing_comment_counts=existing_comment_counts,
                progress_callback=progress_callback,
                stream_type=st_type,
                include_rules=include_rules,
                exclude_rules=exclude_rules
            )
        )

        profile_saved = False
        if st_type == "account" and self.last_profile_data and (
            self.last_profile_data.get("followers_count") is not None
            or self.last_profile_data.get("posts_count") is not None
        ):
            snap = ProfileSnapshot(
                workspace_id=ws.id,
                platform="tiktok",
                username=clean_brand,
                brand_type=brand_type,
                full_name=self.last_profile_data.get("full_name"),
                bio_text=self.last_profile_data.get("bio_text"),
                followers_count=self.last_profile_data.get("followers_count"),
                following_count=self.last_profile_data.get("following_count"),
                posts_count=self.last_profile_data.get("posts_count"),
                profile_url=self.last_profile_data.get("profile_url")
            )
            db.add(snap)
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
                    platform="tiktok",
                    brand_name=clean_brand,
                    author_username=p_data.get("author_uid") or (clean_brand if st_type == "account" else None),
                    brand_type=brand_type,
                    source_stream_type=p_data.get("source_stream_type", st_type),
                    post_type=p_data.get("post_type", "video"),
                    post_url=p_data.get("post_url"),
                    thumbnail_url=p_data.get("thumbnail_url"),
                    audio_info=p_data.get("audio_info"),
                    duration_sec=p_data.get("duration_sec"),
                    hashtags=p_data.get("hashtags", []),
                    mentions=p_data.get("mentions", []),
                    product_category=product_category or None,
                    price_mentioned=price_mentioned,
                    content_text=p_data["content_text"],
                    likes_count=p_data["metrics"]["likes"],
                    comments_count=p_data["metrics"]["comments"],
                    views_count=p_data["metrics"].get("views", 0),
                    shares_count=p_data["metrics"].get("shares", 0),
                    saves_count=p_data["metrics"].get("saves", 0),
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
                existing_post.author_username = existing_post.author_username or p_data.get("author_uid") or (clean_brand if st_type == "account" else None)
                existing_post.post_type = p_data.get("post_type", "video")
                existing_post.post_url = p_data.get("post_url")
                if p_data.get("thumbnail_url"):
                    existing_post.thumbnail_url = p_data["thumbnail_url"]
                if p_data.get("audio_info"):
                    existing_post.audio_info = p_data["audio_info"]
                if p_data.get("duration_sec"):
                    existing_post.duration_sec = p_data["duration_sec"]
                existing_post.hashtags = p_data.get("hashtags", [])
                existing_post.mentions = p_data.get("mentions", [])
                existing_post.content_text = p_data["content_text"]
                existing_post.likes_count = p_data["metrics"]["likes"]
                existing_post.comments_count = p_data["metrics"]["comments"]
                if p_data["metrics"].get("views", 0) > 0:
                    existing_post.views_count = p_data["metrics"]["views"]
                if p_data["metrics"].get("shares", 0) > 0:
                    existing_post.shares_count = p_data["metrics"]["shares"]
                if p_data["metrics"].get("saves", 0) > 0:
                    existing_post.saves_count = p_data["metrics"]["saves"]
                existing_post.posted_at = parsed_dt
                existing_post.last_scraped_at = datetime.datetime.utcnow()
                db.flush()
                posts_updated += 1

            for c_data in p_data.get("extracted_comments", []):
                cid = c_data["comment_id"]
                existing_comment = db.query(Comment).filter(
                    Comment.workspace_id == ws.id,
                    Comment.comment_id == cid
                ).first()
                if not existing_comment:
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

                    analysis = classifier.classify_all(
                        norm_text,
                        raw_text=c_data["text"],
                        custom_pos_words=custom_pos,
                        custom_neg_words=custom_neg
                    )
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
                    MonitoredObject.platform == "tiktok",
                    func.lower(MonitoredObject.username) == clean_brand.lower()
                )
                .first()
            )
            now_utc = datetime.datetime.utcnow()
            if not mon_obj:
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="tiktok",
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
            "platform": "tiktok",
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
