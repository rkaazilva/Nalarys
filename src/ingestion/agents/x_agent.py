"""
X (Twitter) Real Web Scraping Bot (Playwright + Stealth)
Supports:
- Account timelines (https://x.com/<handle>)
- Hashtag & Keyword search (https://x.com/search?q=...)
- GraphQL response interception (/i/api/graphql/ UserByScreenName, UserTweets, SearchTimeline) + DOM fallback
- OA Include / Exclude filtering & SessionProxyPool integration
Strict Zero-Dummy Policy: never invents posts, profiles, or replies when unauthenticated or blocked.
"""

import re
import hashlib
import email.utils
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


_X_EXTRACT_PROFILE_JS = r"""
() => {
    const getMeta = (sel) => {
        const el = document.querySelector(sel);
        return el ? el.getAttribute('content') : null;
    };
    const nameEl = document.querySelector('[data-testid="UserName"]');
    const bioEl = document.querySelector('[data-testid="UserDescription"]');
    const primaryCol = document.querySelector('[data-testid="primaryColumn"]');
    return {
        og_title: getMeta('meta[property="og:title"]'),
        og_desc: getMeta('meta[property="og:description"]'),
        name_text: nameEl ? nameEl.innerText : null,
        bio_text: bioEl ? bioEl.innerText : null,
        header_text: primaryCol ? (primaryCol.innerText || '').slice(0, 1500) : null,
    };
}
"""

_X_EXTRACT_TWEETS_JS = r"""
() => {
    const articles = Array.from(document.querySelectorAll('article[data-testid="tweet"]'));
    const out = [];
    const seen = new Set();

    for (const art of articles) {
        const textEl = art.querySelector('[data-testid="tweetText"]');
        const text = textEl ? (textEl.innerText || '').trim() : '';

        let postUrl = null;
        let tweetId = null;
        let author = null;
        let tsIso = null;

        const timeEl = art.querySelector('time[datetime]');
        if (timeEl) {
            tsIso = timeEl.getAttribute('datetime');
            const aTime = timeEl.closest('a[href*="/status/"]');
            if (aTime) {
                const href = aTime.getAttribute('href') || '';
                postUrl = href.startsWith('http') ? href : ('https://x.com' + href);
                const m = href.match(/\/([^/]+)\/status\/(\d+)/);
                if (m) {
                    author = m[1];
                    tweetId = m[2];
                }
            }
        }
        if (!tweetId) {
            const stLink = art.querySelector('a[href*="/status/"]');
            if (stLink) {
                const href = stLink.getAttribute('href') || '';
                postUrl = href.startsWith('http') ? href : ('https://x.com' + href);
                const m = href.match(/\/([^/]+)\/status\/(\d+)/);
                if (m) {
                    author = m[1];
                    tweetId = m[2];
                }
            }
        }

        if (!text && !tweetId) continue;
        const dedup = tweetId || text.slice(0, 100);
        if (seen.has(dedup)) continue;
        seen.add(dedup);

        const getMetric = (testId) => {
            const btn = art.querySelector(`[data-testid="${testId}"]`);
            return btn ? (btn.getAttribute('aria-label') || btn.innerText || '') : '';
        };

        const imgEl = art.querySelector('[data-testid="tweetPhoto"] img');
        out.push({
            tweet_id: tweetId,
            post_url: postUrl,
            author_username: author,
            content_text: text,
            timestamp: tsIso,
            reply_label: getMetric('reply'),
            retweet_label: getMetric('retweet'),
            like_label: getMetric('like'),
            views_label: (art.querySelector('a[href*="/analytics"]') || {}).innerText || '',
            thumbnail_url: imgEl ? imgEl.getAttribute('src') : null,
            has_video: Boolean(art.querySelector('[data-testid="videoPlayer"]')),
        });
    }
    return out;
}
"""


def _walk_x_json(obj: Any, target_key: str) -> List[Any]:
    out: List[Any] = []
    if isinstance(obj, dict):
        if target_key in obj:
            out.append(obj[target_key])
        for v in obj.values():
            out.extend(_walk_x_json(v, target_key))
    elif isinstance(obj, list):
        for v in obj:
            out.extend(_walk_x_json(v, target_key))
    return out


def _parse_x_compact_number(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return int(raw)
    s = str(raw).replace("\xa0", " ").strip().lower()
    if not s:
        return None
    m_mult = re.search(r"([\d.,]+)\s*(jt|juta|m|rb|ribu|k|b)\b", s)
    if m_mult:
        num_s = m_mult.group(1)
        if "," in num_s and "." in num_s:
            num_s = num_s.replace(".", "").replace(",", ".")
        elif "," in num_s:
            num_s = num_s.replace(",", ".")
        try:
            val = float(num_s)
        except ValueError:
            return None
        suf = m_mult.group(2)
        factor = 1_000_000 if suf in ("jt", "juta", "m") else (1_000_000_000 if suf == "b" else 1_000)
        return int(val * factor)
    m_num = re.search(r"([\d.,]+)", s)
    if m_num:
        digits = re.sub(r"[^\d]", "", m_num.group(1))
        return int(digits) if digits else None
    return None


def _parse_x_datetime(ts: Any) -> Optional[datetime.datetime]:
    """Parses both X created_at ('Wed Nov 26 10:15:00 +0000 2026') and ISO timestamps."""
    if not ts:
        return None
    s = str(ts).strip()
    try:
        cleaned = s.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(cleaned)
        if dt.tzinfo is not None:
            dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _detect_x_block(url: str, body_text: str, title: str = "") -> Optional[Tuple[str, str]]:
    """Detects X (Twitter) login gates, Arkose/CAPTCHA challenges, rate limits, or missing accounts."""
    low_url = (url or "").lower()
    low_body = (body_text or "").lower()
    low_title = (title or "").lower()

    if any(tok in low_url for tok in ("/i/flow/login", "/login", "/account/access")):
        return (
            "login_required",
            "X (Twitter) meminta login untuk melihat halaman ini. Gunakan tombol 'Login Akun X' di sidebar.",
        )
    if any(
        k in low_body
        for k in (
            "arkose",
            "captcha",
            "authenticate your account",
            "verify you are human",
            "are you a robot",
        )
    ) or "verify" in low_title:
        return (
            "captcha_required",
            "X (Twitter) menampilkan tantangan keamanan/CAPTCHA. Gunakan sesi X terverifikasi di sidebar.",
        )
    if any(
        k in low_body
        for k in (
            "sign in to x",
            "log in to x",
            "masuk ke x",
            "happening now\njoin today",
            "don’t miss what’s happening",
            "jangan lewatkan apa yang sedang terjadi",
        )
    ):
        return (
            "login_required",
            "X (Twitter) menghadang akses publik dengan halaman login. Silakan login lewat sidebar.",
        )
    if any(
        k in low_body
        for k in (
            "this account doesn’t exist",
            "this account doesn't exist",
            "akun ini tidak ada",
            "page doesn’t exist",
            "page doesn't exist",
        )
    ):
        return ("not_found", "Akun atau halaman X target tidak ditemukan.")
    if "these posts are protected" in low_body or "postingan ini dilindungi" in low_body:
        return ("private", "Akun X target bersifat privat (Protected Posts).")
    if "rate limit exceeded" in low_body:
        return ("rate_limited", "X (Twitter) membatasi frekuensi permintaan (Rate Limit).")
    return None


def _parse_x_profile(raw_input: Any, username: str, profile_url: str) -> Optional[Dict[str, Any]]:
    """Parses X profile data from GraphQL UserByScreenName payload OR DOM/meta dict."""
    if not isinstance(raw_input, dict):
        return None

    # GraphQL payload branch
    user_results = _walk_x_json(raw_input, "user")
    for u_node in user_results:
        if not isinstance(u_node, dict):
            continue
        res = u_node.get("result") if isinstance(u_node.get("result"), dict) else u_node
        legacy = res.get("legacy") if isinstance(res, dict) else None
        if isinstance(legacy, dict) and (
            "followers_count" in legacy or "screen_name" in legacy or "name" in legacy
        ):
            return {
                "username": legacy.get("screen_name") or username.lstrip("@"),
                "full_name": legacy.get("name") or None,
                "bio_text": legacy.get("description") or None,
                "followers_count": int(legacy["followers_count"]) if legacy.get("followers_count") is not None else None,
                "following_count": int(legacy["friends_count"]) if legacy.get("friends_count") is not None else None,
                "posts_count": int(legacy["statuses_count"]) if legacy.get("statuses_count") is not None else None,
                "profile_url": profile_url,
            }

    # Direct legacy dict branch
    if "followers_count" in raw_input and ("screen_name" in raw_input or "name" in raw_input):
        return {
            "username": raw_input.get("screen_name") or username.lstrip("@"),
            "full_name": raw_input.get("name") or None,
            "bio_text": raw_input.get("description") or None,
            "followers_count": int(raw_input["followers_count"]) if raw_input.get("followers_count") is not None else None,
            "following_count": int(raw_input["friends_count"]) if raw_input.get("friends_count") is not None else None,
            "posts_count": int(raw_input["statuses_count"]) if raw_input.get("statuses_count") is not None else None,
            "profile_url": profile_url,
        }

    # DOM / meta fallback branch
    og_title = (raw_input.get("og_title") or "").strip()
    og_desc = (raw_input.get("og_desc") or "").strip()
    name_text = (raw_input.get("name_text") or "").strip()
    bio_text = (raw_input.get("bio_text") or "").strip()
    header_text = (raw_input.get("header_text") or "").strip()

    combined = "\n".join(x for x in (header_text, og_desc) if x)
    full_name = None
    if name_text:
        full_name = name_text.splitlines()[0].strip()
    elif og_title:
        m_name = re.match(r"^(.+?)\s*\(@[^)]+\)", og_title)
        full_name = m_name.group(1).strip() if m_name else og_title

    m_fol = re.search(r"([\d.,]+\s*(?:jt|juta|rb|ribu|k|m)?)\s*(?:followers?|pengikut)\b", combined, re.I)
    m_fng = re.search(r"([\d.,]+\s*(?:jt|juta|rb|ribu|k|m)?)\s*(?:following|mengikuti)\b", combined, re.I)
    m_pos = re.search(r"([\d.,]+\s*(?:jt|juta|rb|ribu|k|m)?)\s*(?:posts?|postingan|tweets?)\b", combined, re.I)

    followers = _parse_x_compact_number(m_fol.group(1)) if m_fol else None
    following = _parse_x_compact_number(m_fng.group(1)) if m_fng else None
    posts_count = _parse_x_compact_number(m_pos.group(1)) if m_pos else None

    if followers is None and posts_count is None and not full_name and not bio_text:
        return None

    return {
        "username": username.lstrip("@"),
        "full_name": full_name,
        "bio_text": (bio_text or og_desc or None),
        "followers_count": followers,
        "following_count": following,
        "posts_count": posts_count,
        "profile_url": profile_url,
    }


def _normalize_graphql_tweet(
    tweet_res: Dict[str, Any],
    brand_name: str,
    stream_type: str,
) -> Optional[Dict[str, Any]]:
    if not isinstance(tweet_res, dict):
        return None
    if tweet_res.get("__typename") == "TweetWithVisibilityResults" and isinstance(tweet_res.get("tweet"), dict):
        tweet_res = tweet_res["tweet"]

    legacy = tweet_res.get("legacy")
    if not isinstance(legacy, dict):
        return None

    tid = str(tweet_res.get("rest_id") or legacy.get("id_str") or "").strip()
    text = (legacy.get("full_text") or legacy.get("text") or "").strip()
    if not tid or not text:
        return None

    core_user = (
        ((tweet_res.get("core") or {}).get("user_results") or {}).get("result") or {}
    )
    user_legacy = core_user.get("legacy") or {}
    author = (user_legacy.get("screen_name") or brand_name).strip().lstrip("@")

    dt = _parse_x_datetime(legacy.get("created_at"))
    views_cnt = _parse_x_compact_number(((tweet_res.get("views") or {}).get("count"))) or 0

    entities = legacy.get("entities") or {}
    hashtags = [f"#{h.get('text')}" for h in (entities.get("hashtags") or []) if h.get("text")]
    for ht in re.findall(r"#[A-Za-z0-9_]+", text):
        if ht not in hashtags:
            hashtags.append(ht)
    mentions = [f"@{m.get('screen_name')}" for m in (entities.get("user_mentions") or []) if m.get("screen_name")]
    for mt in re.findall(r"@[A-Za-z0-9_]+", text):
        if mt not in mentions:
            mentions.append(mt)

    media_list = (entities.get("media") or [])
    thumb = media_list[0].get("media_url_https") if media_list and isinstance(media_list[0], dict) else None
    has_video = any(isinstance(m, dict) and m.get("type") in ("video", "animated_gif") for m in media_list)

    return {
        "post_id": f"X_{tid}",
        "post_type": "video" if has_video else "post",
        "post_url": f"https://x.com/{author}/status/{tid}",
        "thumbnail_url": thumb,
        "author_username": author,
        "hashtags": hashtags,
        "mentions": mentions,
        "platform": "x",
        "brand_name": brand_name,
        "source_stream_type": stream_type,
        "content_text": text,
        "timestamp": dt.isoformat() if dt else None,
        "metrics": {
            "likes": int(legacy.get("favorite_count") or 0),
            "comments": int(legacy.get("reply_count") or 0),
            "views": int(views_cnt),
            "shares": int(legacy.get("retweet_count") or 0) + int(legacy.get("quote_count") or 0),
            "saves": int(legacy.get("bookmark_count") or 0),
        },
        "extracted_comments": [],
    }


def _extract_x_posts(
    payload_or_items: Any,
    brand_name: str,
    stream_type: str = "account",
    limit_posts: int = 30,
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    include_rules: Optional[str] = None,
    exclude_rules: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Pure parser extracting tweets from X GraphQL JSON payloads OR DOM tweet item dicts.
    Applies date range filter and OA Include/Exclude evaluation.
    Returns (accepted_posts, rejected_by_oa_count).
    """
    raw_candidates: List[Dict[str, Any]] = []

    if isinstance(payload_or_items, dict):
        for tr in _walk_x_json(payload_or_items, "tweet_results"):
            if isinstance(tr, dict) and isinstance(tr.get("result"), dict):
                norm = _normalize_graphql_tweet(tr["result"], brand_name, stream_type)
                if norm:
                    raw_candidates.append(norm)
    elif isinstance(payload_or_items, list):
        for item in payload_or_items:
            if not isinstance(item, dict):
                continue
            if "legacy" in item or "rest_id" in item:
                norm = _normalize_graphql_tweet(item, brand_name, stream_type)
                if norm:
                    raw_candidates.append(norm)
                continue
            text = (item.get("content_text") or "").strip()
            if not text:
                continue
            tid = str(item.get("tweet_id") or "").strip()
            if not tid:
                tid = hashlib.md5(f"{item.get('post_url') or ''}:{text[:120]}".encode("utf-8")).hexdigest()[:14]
            author = (item.get("author_username") or brand_name).strip().lstrip("@")
            post_url = item.get("post_url") or f"https://x.com/{author}/status/{tid}"
            likes = _parse_x_compact_number(item.get("like_label")) or int(item.get("likes") or 0)
            comms = _parse_x_compact_number(item.get("reply_label")) or int(item.get("comments_count") or 0)
            shares = _parse_x_compact_number(item.get("retweet_label")) or int(item.get("shares") or 0)
            views = _parse_x_compact_number(item.get("views_label")) or int(item.get("views") or 0)
            raw_candidates.append({
                "post_id": tid if tid.startswith("X_") else f"X_{tid}",
                "post_type": "video" if item.get("has_video") else "post",
                "post_url": post_url,
                "thumbnail_url": item.get("thumbnail_url"),
                "author_username": author,
                "hashtags": list(dict.fromkeys(re.findall(r"#[A-Za-z0-9_]+", text))),
                "mentions": list(dict.fromkeys(re.findall(r"@[A-Za-z0-9_]+", text))),
                "platform": "x",
                "brand_name": brand_name,
                "source_stream_type": stream_type,
                "content_text": text,
                "timestamp": item.get("timestamp"),
                "metrics": {
                    "likes": likes,
                    "comments": comms,
                    "views": views,
                    "shares": shares,
                    "saves": 0,
                },
                "extracted_comments": item.get("comments") or [],
            })

    accepted: List[Dict[str, Any]] = []
    rejected_oa = 0
    seen_ids = set()

    for cand in raw_candidates:
        if len(accepted) >= limit_posts:
            break
        pid = cand["post_id"]
        if pid in seen_ids:
            continue
        seen_ids.add(pid)

        dt = _parse_x_datetime(cand.get("timestamp"))
        if dt is None:
            if date_from or date_to:
                continue
            dt = datetime.datetime.utcnow()

        p_date = dt.date()
        if date_from and p_date < date_from:
            continue
        if date_to and p_date > date_to:
            continue

        oa_ok, _ = evaluate_oa_filter(
            content_text=cand["content_text"],
            include_rules=include_rules,
            exclude_rules=exclude_rules,
            hashtags=cand.get("hashtags"),
        )
        if not oa_ok:
            rejected_oa += 1
            continue

        cand["timestamp"] = dt.isoformat()
        accepted.append(cand)

    return accepted, rejected_oa


class XIngestionAgent(BaseScraperRunner):
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(platform_name="x", config=config)
        self.preprocessor = TextPreprocessor()
        self.classifier = IntentClassifier()
        self.rate_limit_sec = float(self.config.get("rate_limit_sec", 1.5))
        self.headless = bool(self.config.get("headless", True))
        self.cookies_path = self.config.get("cookies_path")
        self.state_path = self.config.get("state_path")
        self.proxy_url = self.config.get("proxy_url")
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
            pool = self.config.get("session_pool") or get_default_session_pool()
            if pool.has_configured_resources("x"):
                acquired_slot = pool.acquire_slot("x")
                proxy_url = acquired_slot.proxy_url
                state_path = str(acquired_slot.state_path) if acquired_slot.state_path else None
                cookies_path = str(acquired_slot.cookies_path) if acquired_slot.cookies_path else None
        return proxy_url, state_path, cookies_path, acquired_slot

    def authenticate(self) -> bool:
        _, eff_state, eff_cookies, _ = self._resolve_session_config()
        return bool(
            find_storage_state_file("x", str(eff_state) if eff_state else None)
            or load_cookies_for_platform("x", str(eff_cookies) if eff_cookies else None)
        )

    async def scrape_x_playwright(
        self,
        target_account: str,
        limit_posts: int = 30,
        limit_comments_per_post: int = 15,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Scrapes X (Twitter) via Playwright + Stealth + GraphQL interception & DOM fallback."""
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_target, _ = normalize_oa_content(st_type, target_account, "x")
        if not clean_target:
            clean_target = target_account.strip()

        if st_type == "account":
            target_url = f"https://x.com/{clean_target.lstrip('@')}"
        elif st_type == "hashtag":
            tag_q = f"#{clean_target.lstrip('#')}"
            target_url = f"https://x.com/search?q={urllib.parse.quote(tag_q)}&src=typed_query&f=live"
        else:
            target_url = f"https://x.com/search?q={urllib.parse.quote(clean_target)}&src=typed_query&f=live"

        self.last_run_status = {"account": clean_target, "status": "ok", "message": ""}
        self.last_profile_data = None
        self.last_rejected_by_oa = 0

        proxy_url, eff_state_path, eff_cookies_path, acquired_slot = self._resolve_session_config()
        state_file = find_storage_state_file("x", str(eff_state_path) if eff_state_path else None)
        cookies = [] if state_file else load_cookies_for_platform("x", str(eff_cookies_path) if eff_cookies_path else None)

        captured_graphql_payloads: List[Dict[str, Any]] = []

        async with async_playwright() as p:
            launch_kwargs: Dict[str, Any] = {
                "headless": self.headless,
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-setuid-sandbox",
                    "--disable-infobars",
                ],
            }
            proxy_cfg = playwright_proxy_dict(proxy_url)
            if proxy_cfg:
                launch_kwargs["proxy"] = proxy_cfg
            browser = await p.chromium.launch(**launch_kwargs)
            context_kwargs: Dict[str, Any] = {
                "viewport": {"width": 1280, "height": 840},
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "locale": "id-ID",
                "extra_http_headers": {"Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8"},
            }
            if state_file:
                context_kwargs["storage_state"] = str(state_file)

            context = await browser.new_context(**context_kwargs)
            page = await init_stealth_page(context, cookies)

            async def _on_response(resp):
                u_low = resp.url.lower()
                if "/i/api/graphql/" in u_low and any(
                    op in u_low for op in ("userbyscreenname", "usertweets", "searchtimeline", "tweetdetail")
                ):
                    try:
                        data = await resp.json()
                        if isinstance(data, dict):
                            captured_graphql_payloads.append(data)
                    except Exception:
                        pass

            page.on("response", _on_response)

            try:
                if progress_callback:
                    progress_callback(f"[X BOT] Membuka {target_url}...")
                await page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                await human_delay(2.2, 4.0)

                title_txt = await page.title()
                body_txt = await page.inner_text("body")
                block = _detect_x_block(page.url, body_txt, title_txt)
                if block:
                    b_status, b_msg = block
                    self.last_run_status = {"account": clean_target, "status": b_status, "message": b_msg}
                    if progress_callback:
                        progress_callback(f"[X BOT WARNING] {b_msg}")
                    return []

                scroll_steps = max(2, min(8, (limit_posts // 5) + 1))
                await human_scroll(page, scroll_steps=scroll_steps, min_delay=1.0, max_delay=2.2)

                if st_type == "account":
                    for pl in captured_graphql_payloads:
                        prof = _parse_x_profile(pl, clean_target, target_url)
                        if prof:
                            self.last_profile_data = prof
                            break
                    if not self.last_profile_data:
                        raw_dom_prof = await page.evaluate(_X_EXTRACT_PROFILE_JS)
                        self.last_profile_data = _parse_x_profile(raw_dom_prof, clean_target, target_url)

                collected: List[Dict[str, Any]] = []
                total_rej = 0
                seen_pids = set()

                for pl in captured_graphql_payloads:
                    batch, rej = _extract_x_posts(
                        pl,
                        brand_name=clean_target,
                        stream_type=st_type,
                        limit_posts=limit_posts,
                        date_from=date_from,
                        date_to=date_to,
                        include_rules=include_rules,
                        exclude_rules=exclude_rules,
                    )
                    total_rej += rej
                    for item in batch:
                        if item["post_id"] not in seen_pids and len(collected) < limit_posts:
                            seen_pids.add(item["post_id"])
                            collected.append(item)

                if not collected:
                    dom_tweets = await page.evaluate(_X_EXTRACT_TWEETS_JS)
                    collected, rej_dom = _extract_x_posts(
                        dom_tweets,
                        brand_name=clean_target,
                        stream_type=st_type,
                        limit_posts=limit_posts,
                        date_from=date_from,
                        date_to=date_to,
                        include_rules=include_rules,
                        exclude_rules=exclude_rules,
                    )
                    total_rej += rej_dom

                self.last_rejected_by_oa = total_rej
                if not collected and self.last_run_status.get("status") == "ok":
                    self.last_run_status = {
                        "account": clean_target,
                        "status": "empty",
                        "message": f"Tidak ada postingan X yang terbaca untuk '{clean_target}' (X sering membatasi feed tanpa sesi login).",
                    }
                return collected

            except Exception as e:
                err_msg = f"Kegagalan scraping X Playwright: {e}"
                self.last_run_status = {"account": clean_target, "status": "error", "message": err_msg}
                if progress_callback:
                    progress_callback(f"[X BOT ERROR] {err_msg}")
                return []
            finally:
                await browser.close()
                if acquired_slot is not None:
                    pool = self.config.get("session_pool") or get_default_session_pool()
                    pool.report_slot_result(acquired_slot, (self.last_run_status or {}).get("status", "ok"))

    def fetch_brand_posts(self, target_account: str, limit: int = 10) -> List[Dict[str, Any]]:
        return run_async_on_windows(self.scrape_x_playwright(target_account, limit_posts=limit))

    def fetch_post_comments(self, post_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        return []

    def ingest_account_to_db(
        self,
        db: Session,
        workspace_id: str,
        target_account: str,
        brand_type: str = "own",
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
        content_value: Optional[str] = None,
    ) -> Dict[str, Any]:
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_brand, norm_orig = normalize_oa_content(st_type, target_account, "x")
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

        eff_comment_limit = max_comments_cap if fetch_all_comments else limit_comments_per_post
        scraped_posts = run_async_on_windows(
            self.scrape_x_playwright(
                target_account=clean_brand,
                limit_posts=limit_posts,
                limit_comments_per_post=eff_comment_limit,
                date_from=date_from,
                date_to=date_to,
                progress_callback=progress_callback,
                stream_type=st_type,
                include_rules=include_rules,
                exclude_rules=exclude_rules,
            )
        )

        profile_saved = False
        if st_type == "account" and self.last_profile_data and (
            self.last_profile_data.get("followers_count") is not None
            or self.last_profile_data.get("posts_count") is not None
        ):
            db.add(ProfileSnapshot(
                workspace_id=ws.id,
                platform="x",
                username=clean_brand,
                brand_type=brand_type,
                full_name=self.last_profile_data.get("full_name"),
                bio_text=self.last_profile_data.get("bio_text"),
                followers_count=self.last_profile_data.get("followers_count"),
                following_count=self.last_profile_data.get("following_count"),
                posts_count=self.last_profile_data.get("posts_count"),
                profile_url=self.last_profile_data.get("profile_url"),
            ))
            db.flush()
            profile_saved = True

        posts_added = 0
        posts_updated = 0
        comments_added = 0

        for p_data in scraped_posts:
            post_id = p_data["post_id"]
            existing_post = db.query(Post).filter(Post.workspace_id == ws.id, Post.post_id == post_id).first()
            parsed_dt = _parse_x_datetime(p_data.get("timestamp")) or datetime.datetime.utcnow()

            if not existing_post:
                existing_post = Post(
                    workspace_id=ws.id,
                    post_id=post_id,
                    platform="x",
                    brand_name=clean_brand,
                    author_username=p_data.get("author_username") or (clean_brand if st_type == "account" else None),
                    brand_type=brand_type,
                    source_stream_type=p_data.get("source_stream_type", st_type),
                    post_type=p_data.get("post_type", "post"),
                    post_url=p_data.get("post_url"),
                    thumbnail_url=p_data.get("thumbnail_url"),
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
                    last_scraped_at=datetime.datetime.utcnow(),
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
                existing_post.content_text = p_data["content_text"]
                existing_post.likes_count = p_data["metrics"]["likes"]
                existing_post.comments_count = p_data["metrics"]["comments"]
                existing_post.views_count = p_data["metrics"].get("views", 0)
                existing_post.shares_count = p_data["metrics"].get("shares", 0)
                existing_post.saves_count = p_data["metrics"].get("saves", 0)
                existing_post.posted_at = parsed_dt
                existing_post.last_scraped_at = datetime.datetime.utcnow()
                db.flush()
                posts_updated += 1

            for c_data in p_data.get("extracted_comments", [])[:eff_comment_limit]:
                cid = c_data["comment_id"]
                existing_c = db.query(Comment).filter(Comment.workspace_id == ws.id, Comment.comment_id == cid).first()
                if not existing_c:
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
                        commented_at=_parse_x_datetime(c_data.get("timestamp")) or datetime.datetime.utcnow(),
                    )
                    db.add(new_comment)
                    db.flush()
                    comments_added += 1

                    analysis = classifier.classify_all(
                        norm_text,
                        raw_text=c_data["text"],
                        custom_pos_words=custom_pos,
                        custom_neg_words=custom_neg,
                        post_context=p_data["content_text"],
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
                        predicted_sentiment=analysis["sentiment"]["label"],
                        topic=analysis["topic"],
                        is_manual_sentiment=False,
                    ))

        if scraped_posts or profile_saved:
            mon_obj = (
                db.query(MonitoredObject)
                .filter(
                    MonitoredObject.workspace_id == ws.id,
                    MonitoredObject.platform == "x",
                    func.lower(MonitoredObject.username) == clean_brand.lower(),
                )
                .first()
            )
            now_utc = datetime.datetime.utcnow()
            if not mon_obj:
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="x",
                    stream_type=st_type,
                    username=clean_brand,
                    content_value=orig_content,
                    brand_type=brand_type,
                    group_name=group_name or ("Brand Utama" if brand_type == "own" else "Kompetitor"),
                    include_keywords=include_rules,
                    exclude_keywords=exclude_rules,
                    is_active=True,
                    last_synced_at=now_utc,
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
            "platform": "x",
            "workspace_id": workspace_id,
            "stream_type": st_type,
            "account": clean_brand,
            "profile_saved": profile_saved,
            "profile_data": self.last_profile_data,
            "posts_added": posts_added,
            "posts_updated": posts_updated,
            "comments_added": comments_added,
            "rejected_by_oa": self.last_rejected_by_oa,
            "status_info": self.last_run_status,
        }
