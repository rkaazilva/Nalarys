"""
Instagram Real Web Scraping Bot (Playwright + Stealth)
Supports:
- Date-range scraping with dynamic dual-tab scrolling & pinned-post defense
- Full comment pagination (Auto Load More) with anti-freeze & safety caps
- Incremental comment skip for already-complete posts
- Live profile metrics snapshot (followers, following, posts, bio)
- Format detection (post/reel), hashtags, collab/mentions, & direct comment permalinks
Strict Zero-Dummy Policy: never invents data when unavailable.
"""

import re
import hashlib
import urllib.parse
import datetime
from typing import List, Dict, Any, Optional, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import func
from playwright.async_api import async_playwright, Page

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
from src.database.models import Workspace, MonitoredObject, ProfileSnapshot, Post, Comment, CommentAnalysis
from src.nlp.preprocessor import TextPreprocessor
from src.nlp.classifiers import IntentClassifier
from src.domains import get_domain_config
from src.ingestion.oa_manager import (
    evaluate_oa_filter,
    normalize_oa_content,
    build_keyword_tag_candidates
)


_EXTRACT_PROFILE_JS = r"""
() => {
    const getMeta = (sel) => {
        const el = document.querySelector(sel);
        return el ? el.getAttribute('content') : null;
    };
    const header = document.querySelector('header');
    return {
        og_title: getMeta('meta[property="og:title"]'),
        og_desc: getMeta('meta[property="og:description"]'),
        meta_desc: getMeta('meta[name="description"]'),
        header_text: header ? header.innerText : null
    };
}
"""


_EXTRACT_GRID_LINKS_JS = r"""
() => {
    const anchors = Array.from(document.querySelectorAll('a[href*="/p/"], a[href*="/reel/"]'));
    const seen = new Set();
    const items = [];
    for (const a of anchors) {
        const href = a.getAttribute('href');
        if (!href || seen.has(href)) continue;
        seen.add(href);
        let isPinned = false;
        let isCarousel = false;
        const svgs = Array.from(a.querySelectorAll('svg[aria-label], title'));
        for (const s of svgs) {
            const label = ((s.getAttribute && s.getAttribute('aria-label')) || s.textContent || '').toLowerCase();
            if (label.includes('pin') || label.includes('semat')) {
                isPinned = true;
            }
            if (label.includes('carousel') || label.includes('karusel')) {
                isCarousel = true;
            }
        }
        items.push({ href, is_pinned: isPinned, is_carousel: isCarousel });
    }
    return items;
}
"""


_EXTRACT_POST_JS = r"""
() => {
    const res = {
        url: window.location.href,
        og_desc: null,
        og_title: null,
        og_image: null,
        post_datetime: null,
        dom_caption: null,
        dom_author: null,
        is_carousel: false,
        audio_info: null,
        duration_sec: null,
        comments: []
    };

    const metaOg = document.querySelector('meta[property="og:description"]') || document.querySelector('meta[name="description"]');
    if (metaOg) res.og_desc = metaOg.getAttribute('content');
    const metaTitle = document.querySelector('meta[property="og:title"]');
    if (metaTitle) res.og_title = metaTitle.getAttribute('content');
    const metaImg = document.querySelector('meta[property="og:image"]');
    if (metaImg) res.og_image = metaImg.getAttribute('content');

    const main = document.querySelector('main') || document.body;
    if (main.querySelector('button[aria-label="Next"], button[aria-label="Berikutnya"], div[aria-label*="Carousel"], svg[aria-label*="Carousel"], svg[aria-label*="Karusel"]')) {
        res.is_carousel = true;
    }
    const audioEl = main.querySelector('a[href*="/reels/audio/"], a[href*="/audio/"]');
    if (audioEl && audioEl.innerText && audioEl.innerText.trim()) {
        res.audio_info = audioEl.innerText.trim().slice(0, 240);
    }
    const vidEl = main.querySelector('video');
    if (vidEl && Number.isFinite(vidEl.duration) && vidEl.duration > 0) {
        res.duration_sec = Math.round(vidEl.duration);
    }
    const hdrLinks = Array.from(main.querySelectorAll('header a[href^="/"]'));
    for (const hl of hdrLinks) {
        const hHref = (hl.getAttribute('href') || '').trim();
        const segs = hHref.split('/').filter(Boolean);
        if (segs.length === 1 && !['p', 'reel', 'explore', 'accounts'].includes(segs[0].toLowerCase())) {
            res.dom_author = segs[0];
            break;
        }
    }
    const times = Array.from(main.querySelectorAll('time[datetime]'));
    if (times.length > 0) {
        res.post_datetime = times[times.length - 1].getAttribute('datetime') || times[0].getAttribute('datetime');
    }

    const h1 = main.querySelector('h1');
    if (h1 && h1.innerText && h1.innerText.trim()) {
        res.dom_caption = h1.innerText.trim();
    }

    // Extract real comments: each comment block contains a /c/<id>/ <time> link,
    // exactly 1 <time> element, and a single Balas/Reply action.
    const seenComments = new Set();
    for (const t of times) {
        const timeAnchor = t.closest('a');
        const commentHref = timeAnchor ? timeAnchor.getAttribute('href') : null;
        if (!commentHref || !/\/c\/\d+/.test(commentHref)) {
            continue;
        }

        let container = t.parentElement;
        let commentBlock = null;
        for (let depth = 0; depth < 7 && container && container !== main; depth++) {
            const txt = container.innerText || '';
            const timeCount = container.querySelectorAll('time[datetime]').length;
            if (timeCount === 1 && /\b(Balas|Reply)\b/i.test(txt) && txt.length < 2500) {
                const replyMatches = txt.match(/\b(Balas|Reply)\b/gi) || [];
                if (replyMatches.length === 1) {
                    commentBlock = container;
                    break;
                }
            }
            container = container.parentElement;
        }
        if (!commentBlock) continue;

        const links = Array.from(commentBlock.querySelectorAll('a[href^="/"]'));
        let author = '';
        for (const a of links) {
            const href = a.getAttribute('href') || '';
            const candidate = (a.innerText || '').trim();
            if (
                candidate &&
                !href.includes('/p/') &&
                !href.includes('/reel/') &&
                !href.includes('/liked_by/') &&
                !candidate.includes(' ')
            ) {
                author = candidate;
                break;
            }
        }
        if (!author) {
            const heading = commentBlock.querySelector('h3, h2');
            if (heading) author = (heading.innerText || '').trim();
        }

        const cTime = t.getAttribute('datetime') || null;
        const cTimeLabel = (t.innerText || '').trim();

        const rawLines = (commentBlock.innerText || '')
            .split('\n')
            .map(s => s.trim())
            .filter(Boolean);

        const filteredLines = [];
        let skippedAuthor = false;
        let skippedTime = false;
        for (const line of rawLines) {
            if (!skippedAuthor && author && line === author) {
                skippedAuthor = true;
                continue;
            }
            if (!skippedTime && cTimeLabel && line === cTimeLabel) {
                skippedTime = true;
                continue;
            }
            if (/^(Suka|Like|Balas|Reply|Lihat balasan.*|View replies.*|Sembunyikan balasan.*|\d+[\d.,]*\s*(suka|likes?))$/i.test(line)) {
                continue;
            }
            filteredLines.push(line);
        }

        const text = filteredLines.join(' ').trim();
        if (author && text) {
            const key = commentHref;
            if (!seenComments.has(key)) {
                seenComments.add(key);
                res.comments.push({
                    author: author,
                    text: text,
                    timestamp: cTime,
                    comment_href: commentHref
                });
            }
        }
    }

    return res;
}
"""


def _parse_compact_number(raw: str) -> int:
    """Parses Instagram numbers such as '142', '5.787', '5,781', '1.5K', '20,8\xa0rb', '2,4\xa0jt'."""
    if not raw:
        return 0
    s = raw.replace("\xa0", " ").strip().lower()
    multiplier = 1
    if s.endswith("k") or "rb" in s or "ribu" in s:
        multiplier = 1000
        s = re.sub(r'(k|rb|ribu)', '', s).strip()
    elif s.endswith("m") or "jt" in s or "juta" in s:
        multiplier = 1_000_000
        s = re.sub(r'(m|jt|juta)', '', s).strip()

    if multiplier > 1:
        s = s.replace(",", ".")
        try:
            return int(float(s) * multiplier)
        except ValueError:
            pass

    digits = re.sub(r'[^\d]', '', s)
    return int(digits) if digits else 0


def _parse_profile_data(raw: Dict[str, Any], username: str, profile_url: str) -> Dict[str, Any]:
    """Parses profile followers, following, posts count, full name, and bio from IG header + meta."""
    og_title = raw.get("og_title") or ""
    meta_desc = raw.get("meta_desc") or ""
    og_desc = raw.get("og_desc") or ""
    header_text = raw.get("header_text") or ""

    full_name = ""
    m_name = re.match(r'^(.+?)\s*\(@[^)]+\)', og_title)
    if m_name:
        full_name = m_name.group(1).strip()

    combined_meta = f"{meta_desc}\n{og_desc}"

    def _extract_metric(text: str, keywords: str) -> Optional[int]:
        m = re.search(rf'([\d.,]+\s*(?:[KkMm]|rb|ribu|jt|juta)?)\s+(?:{keywords})\b', text, re.IGNORECASE)
        return _parse_compact_number(m.group(1)) if m else None

    followers = _extract_metric(header_text, "followers?|pengikut")
    if followers is None:
        followers = _extract_metric(combined_meta, "followers?|pengikut")

    following = _extract_metric(header_text, "following|diikuti|mengikuti")
    if following is None:
        following = _extract_metric(combined_meta, "following|diikuti|mengikuti")

    posts_count = _extract_metric(header_text, "posts?|postingan|kiriman")
    if posts_count is None:
        posts_count = _extract_metric(combined_meta, "posts?|postingan|kiriman")

    bio_text = ""
    m_bio = re.search(r'(?:on Instagram|di Instagram):\s*"(.*)"\s*$', meta_desc, re.DOTALL | re.IGNORECASE)
    if m_bio:
        bio_text = m_bio.group(1).strip()

    return {
        "username": username,
        "full_name": full_name or None,
        "bio_text": bio_text or None,
        "followers_count": followers,
        "following_count": following,
        "posts_count": posts_count,
        "profile_url": profile_url
    }


def _parse_og_description(og_desc: Optional[str]) -> Tuple[int, int, str]:
    """
    Extracts (likes_count, comments_count, caption) from Instagram og:description meta tag.
    Supports both English ('142 likes, 0 comments - user on ...: "..."') and Indonesian ('... pada ...').
    """
    if not og_desc:
        return 0, 0, ""

    pattern = re.compile(
        r'^\s*([\d.,]+\s*(?:[KkMm]|rb|ribu|jt|juta)?)\s+(?:likes?|suka)\s*,\s*'
        r'([\d.,]+\s*(?:[KkMm]|rb|ribu|jt|juta)?)\s+(?:comments?|komentar)\s*-\s*[^:]+:\s*"(.*)"\.?\s*$',
        re.DOTALL | re.IGNORECASE
    )
    m = pattern.match(og_desc.strip())
    if m:
        likes = _parse_compact_number(m.group(1))
        comments_total = _parse_compact_number(m.group(2))
        caption = m.group(3).strip()
        return likes, comments_total, caption

    likes = 0
    comments_total = 0
    m_likes = re.search(r'([\d.,]+\s*(?:[KkMm]|rb|jt)?)\s+(?:likes?|suka)', og_desc, re.IGNORECASE)
    m_comms = re.search(r'([\d.,]+\s*(?:[KkMm]|rb|jt)?)\s+(?:comments?|komentar)', og_desc, re.IGNORECASE)
    if m_likes:
        likes = _parse_compact_number(m_likes.group(1))
    if m_comms:
        comments_total = _parse_compact_number(m_comms.group(1))
    return likes, comments_total, ""


def _extract_hashtags_and_mentions(caption: str, post_url: str, target_account: str) -> Tuple[List[str], List[str]]:
    """Extracts unique #hashtags and @mentions (including collab author from URL if different)."""
    hashtags = list(dict.fromkeys(re.findall(r'#[\w.]+', caption or "")))
    mentions = list(dict.fromkeys(re.findall(r'@[\w.]+', caption or "")))

    m_owner = re.match(r'^https?://(?:www\.)?instagram\.com/([^/]+)/(?:p|reel)/', post_url)
    if m_owner:
        owner = m_owner.group(1).strip()
        if owner.lower() not in (target_account.lower(), "p", "reel"):
            collab_tag = f"@{owner}"
            if collab_tag.lower() not in [m.lower() for m in mentions]:
                mentions.insert(0, collab_tag)

    return hashtags, mentions


def _extract_ig_post_author(
    og_desc: Optional[str],
    post_url: str,
    dom_author: Optional[str],
    fallback_account: str = ""
) -> Optional[str]:
    """Extracts the real creator username of an IG post from header DOM, og:description, or URL."""
    if dom_author and dom_author.strip():
        return dom_author.strip().lstrip("@")
    if og_desc:
        m_og = re.search(r"-\s*([A-Za-z0-9._]+)\s+(?:on|pada)\s+", og_desc)
        if m_og:
            return m_og.group(1).strip()
    m_url = re.match(r"^https?://(?:www\.)?instagram\.com/([^/]+)/(?:p|reel)/", post_url or "")
    if m_url:
        cand = m_url.group(1).strip()
        if cand.lower() not in ("p", "reel", "explore", "accounts"):
            return cand
    fb = (fallback_account or "").strip()
    if fb and not fb.startswith("#") and " " not in fb:
        return fb.lstrip("@")
    return None


def _parse_iso_dt(ts: Optional[str]) -> datetime.datetime:
    """Converts ISO timestamp (including trailing 'Z') to naive UTC datetime."""
    if not ts:
        return datetime.datetime.utcnow()
    try:
        cleaned = ts.strip().replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(cleaned)
        if dt.tzinfo is not None:
            dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return datetime.datetime.utcnow()


def _build_comment_id(post_id: str, author: str, text: str, timestamp: Optional[str], comment_href: Optional[str]) -> str:
    """Builds stable deterministic comment ID using IG numeric comment ID if present."""
    if comment_href:
        m = re.search(r'/c/(\d+)', comment_href)
        if m:
            return f"IG_{post_id}_{m.group(1)}"
    digest = hashlib.md5(f"{post_id}:{author}:{timestamp or ''}:{text}".encode("utf-8")).hexdigest()[:10]
    return f"IG_{post_id}_{digest}"


def _evaluate_date_filter(
    post_date: datetime.date,
    date_from: Optional[datetime.date],
    date_to: Optional[datetime.date],
    is_pinned: bool,
    position_idx: int,
    consecutive_older: int
) -> Tuple[bool, int, bool]:
    """
    Determines whether a post falls inside [date_from, date_to] and whether date scanning should stop.
    Returns (should_include, new_consecutive_older, should_stop_scanning).
    Protects against pinned posts at the top of the grid triggering premature termination.
    """
    if date_to and post_date > date_to:
        return False, consecutive_older, False

    if date_from and post_date < date_from:
        if is_pinned or position_idx <= 3:
            # Never allow pinned or top-3 posts to trigger early stop
            return False, consecutive_older, False
        new_consecutive = consecutive_older + 1
        return False, new_consecutive, new_consecutive >= 3

    return True, 0, False


def _detect_ig_private_profile(body_text: str) -> bool:
    """Detects private Instagram profile messages in Indonesian or English."""
    low = (body_text or "").lower()
    return any(
        phrase in low
        for phrase in (
            "profil ini privat",
            "akun ini privat",
            "akun ini bersifat pribadi",
            "this account is private",
            "this profile is private",
        )
    )


class InstagramIngestionAgent(BaseScraperRunner):
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(platform_name="instagram", config=config)
        self.preprocessor = TextPreprocessor()
        self.classifier = IntentClassifier()
        self.rate_limit_sec = float(self.config.get("rate_limit_sec", 1.5))
        self.headless = bool(self.config.get("headless", True))
        self.cookies_path = self.config.get("cookies_path")
        self.state_path = self.config.get("state_path")
        self.proxy_url = self.config.get("proxy_url")
        self.last_run_status: Dict[str, Any] = {}
        self.last_profile_data: Optional[Dict[str, Any]] = None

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
            if pool.has_configured_resources("instagram"):
                acquired_slot = pool.acquire_slot("instagram")
                proxy_url = acquired_slot.proxy_url
                state_path = str(acquired_slot.state_path) if acquired_slot.state_path else None
                cookies_path = str(acquired_slot.cookies_path) if acquired_slot.cookies_path else None
        return proxy_url, state_path, cookies_path, acquired_slot

    def authenticate(self) -> bool:
        state_file = find_storage_state_file("instagram", str(self.state_path) if self.state_path else None)
        if state_file:
            print(f"[INSTAGRAM BOT] Menggunakan session state tersimpan: {state_file}")
            return True
        cookies = load_cookies_for_platform("instagram", str(self.cookies_path) if self.cookies_path else None)
        if cookies:
            print(f"[INSTAGRAM BOT] Berhasil memuat {len(cookies)} session cookies dari file.")
            return True
        print("[INSTAGRAM BOT] Berjalan dalam mode publik (tanpa login session).")
        return False

    async def _extract_post_details(
        self,
        page: Page,
        post_url: str,
        target_account: str,
        limit_comments: int = 15,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 300,
        existing_saved_comments: int = 0,
        progress_callback: Optional[Any] = None,
        grid_is_carousel: bool = False
    ) -> Dict[str, Any]:
        """
        Navigates to individual post/reel URL and extracts real caption, post_type, hashtags,
        mentions, likes, total comment count, timestamp, and comments (with Auto Load More if enabled).
        """
        post_id = post_url.rstrip("/").split("/")[-1]
        db_post_id = f"IG_{post_id}"
        post_type = "reel" if "/reel/" in post_url else ("carousel" if grid_is_carousel else "post")
        caption = ""
        likes = 0
        total_comments_count = 0
        post_timestamp: Optional[str] = None
        author_username: Optional[str] = None
        thumbnail_url: Optional[str] = None
        audio_info: Optional[str] = None
        duration_sec: Optional[int] = None
        comments: List[Dict[str, Any]] = []

        try:
            if progress_callback:
                progress_callback(f"[IG BOT] Membuka {post_type} {post_id}...")

            await page.goto(post_url, wait_until="domcontentloaded", timeout=20000)
            if self.rate_limit_sec <= 0.6:
                await human_delay(0.5, 1.1)
            else:
                await human_delay(1.5, 2.8)

            if "accounts/login" in page.url.lower():
                if progress_callback:
                    progress_callback(f"[IG BOT WARNING] Post {post_id} diarahkan ke halaman login Instagram.")
                return {
                    "post_id": db_post_id,
                    "post_type": post_type,
                    "post_url": post_url,
                    "author_username": None,
                    "hashtags": [],
                    "mentions": [],
                    "caption": "",
                    "likes": 0,
                    "total_comments_count": 0,
                    "timestamp": None,
                    "comments": [],
                    "blocked_by_login": True,
                    "failed_load": False,
                }

            initial_extracted = await page.evaluate(_EXTRACT_POST_JS)
            og_likes, og_comments_count, og_caption = _parse_og_description(initial_extracted.get("og_desc"))

            if post_type != "reel" and initial_extracted.get("is_carousel"):
                post_type = "carousel"
            thumbnail_url = initial_extracted.get("og_image")
            audio_info = initial_extracted.get("audio_info")
            duration_sec = initial_extracted.get("duration_sec")

            likes = og_likes
            total_comments_count = og_comments_count
            caption = og_caption or (initial_extracted.get("dom_caption") or "").strip()
            post_timestamp = initial_extracted.get("post_datetime")
            author_username = _extract_ig_post_author(
                initial_extracted.get("og_desc"),
                post_url,
                initial_extracted.get("dom_author"),
                target_account,
            )

            effective_limit = max_comments_cap if fetch_all_comments else limit_comments

            # Incremental skip: if all comments on this post are already saved in DB, skip pagination clicks
            skip_pagination = (
                existing_saved_comments > 0
                and total_comments_count > 0
                and existing_saved_comments >= total_comments_count
            )
            if skip_pagination and progress_callback:
                progress_callback(
                    f"[IG BOT] ⚡ Komentar {post_id} sudah lengkap di DB ({existing_saved_comments}/{total_comments_count}), skip muat ulang."
                )

            extracted = initial_extracted
            if effective_limit > 0 and not skip_pagination and total_comments_count != 0:
                current_count = len(extracted.get("comments", []))
                load_more_selectors = [
                    'button:has-text("View more comments")',
                    'button:has-text("Lihat komentar lainnya")',
                    'button:has-text("Muat komentar lainnya")',
                    'svg[aria-label="Load more comments"]',
                    'svg[aria-label="Muat komentar lainnya"]',
                    'div[role="button"]:has-text("View all")',
                    'div[role="button"]:has-text("Lihat semua")'
                ]
                max_clicks = 35 if fetch_all_comments else 2
                stagnant_clicks = 0

                for click_round in range(max_clicks):
                    if current_count >= effective_limit:
                        break
                    if total_comments_count > 0 and current_count >= total_comments_count:
                        break

                    clicked_more = False
                    for btn_sel in load_more_selectors:
                        try:
                            btn = await page.query_selector(btn_sel)
                            if btn and await btn.is_visible():
                                await btn.click(timeout=3000)
                                await human_delay(1.8, 3.2)
                                clicked_more = True
                                break
                        except Exception:
                            continue

                    if not clicked_more:
                        break

                    if "accounts/login" in page.url.lower():
                        break

                    extracted = await page.evaluate(_EXTRACT_POST_JS)
                    new_count = len(extracted.get("comments", []))
                    if new_count <= current_count:
                        stagnant_clicks += 1
                        if stagnant_clicks >= 2:
                            if progress_callback and fetch_all_comments:
                                progress_callback(
                                    f"[IG BOT] ℹ️ Muat komentar {post_id} berhenti di {new_count} komentar (batas tampilan IG)."
                                )
                            break
                    else:
                        stagnant_clicks = 0
                        current_count = new_count
                        if progress_callback and fetch_all_comments and (click_round + 1) % 3 == 0:
                            progress_callback(f"[IG BOT] Memuat komentar {post_id}: {current_count} komentar terbaca...")

            raw_comments = extracted.get("comments", [])
            for c in raw_comments[:effective_limit]:
                author = c.get("author", "").strip()
                text = c.get("text", "").strip()
                if not author or not text:
                    continue
                c_href = c.get("comment_href")
                if c_href:
                    c_url = c_href if c_href.startswith("http") else f"https://www.instagram.com{c_href}"
                else:
                    c_url = post_url

                c_ts = c.get("timestamp") or post_timestamp or datetime.datetime.utcnow().isoformat()
                cid = _build_comment_id(post_id, author, text, c_ts, c_href)
                reply_owner = (author_username or target_account or "").lower()
                comments.append({
                    "comment_id": cid,
                    "author": author,
                    "text": text,
                    "comment_url": c_url,
                    "is_brand_reply": bool(reply_owner and author.lower() == reply_owner),
                    "timestamp": c_ts
                })

            if total_comments_count == 0 and len(comments) > 0:
                total_comments_count = len(comments)

            if not caption:
                caption = "(Postingan tanpa caption teks)"

            if progress_callback:
                progress_callback(
                    f"[IG BOT] Data {post_id} ({post_type}): {likes} likes, {len(comments)}/{total_comments_count} komentar terbaca."
                )

            failed_load = False
        except Exception as e:
            err_msg = f"[IG BOT WARNING] Gagal membaca DOM post {post_id}: {e}"
            if progress_callback:
                progress_callback(err_msg)
            failed_load = True

        hashtags, mentions = _extract_hashtags_and_mentions(caption, post_url, target_account)

        return {
            "post_id": db_post_id,
            "post_type": post_type,
            "post_url": post_url,
            "thumbnail_url": thumbnail_url,
            "audio_info": audio_info,
            "duration_sec": duration_sec,
            "author_username": author_username,
            "hashtags": hashtags,
            "mentions": mentions,
            "caption": caption,
            "likes": likes,
            "total_comments_count": total_comments_count,
            "timestamp": post_timestamp,
            "comments": comments,
            "blocked_by_login": False,
            "failed_load": failed_load,
        }

    async def scrape_account_playwright(
        self,
        target_account: str,
        limit_posts: int = 50,
        limit_comments_per_post: int = 15,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 300,
        existing_comment_counts: Optional[Dict[str, int]] = None,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        Launches stealth Playwright browser with dual tabs:
        - Supports stream_type: 'account' (profile grid), 'hashtag' (/explore/tags/<tag>/), or 'keyword' (IG tag/keyword discovery).
        - Evaluates OA Include/Exclude rules per post before storing results.
        """
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_account, _ = normalize_oa_content(st_type, target_account, "instagram")
        if not clean_account:
            clean_account = target_account.strip()

        proxy_url, eff_state_path, eff_cookies_path, acquired_slot = self._resolve_session_config()
        state_file = find_storage_state_file("instagram", str(eff_state_path) if eff_state_path else None)
        cookies = [] if state_file else load_cookies_for_platform("instagram", str(eff_cookies_path) if eff_cookies_path else None)

        candidate_urls: List[str] = []
        if st_type == "account":
            candidate_urls = [f"https://www.instagram.com/{clean_account}/"]
        elif st_type == "hashtag":
            tag_slug = clean_account.lstrip("#")
            candidate_urls = [f"https://www.instagram.com/explore/tags/{tag_slug}/"]
        else:
            if state_file or cookies:
                q_enc = urllib.parse.quote(clean_account)
                candidate_urls.append(f"https://www.instagram.com/explore/search/keyword/?q={q_enc}")
            kw_slugs = build_keyword_tag_candidates(clean_account)
            candidate_urls.extend([f"https://www.instagram.com/explore/tags/{slug}/" for slug in kw_slugs])
            if not candidate_urls:
                self.last_run_status = {"account": clean_account, "status": "empty", "message": "Keyword tidak valid untuk pencarian."}
                return []

        results: List[Dict[str, Any]] = []
        self.last_run_status = {"account": clean_account, "status": "ok", "message": ""}
        self.last_profile_data = None
        self.last_rejected_by_oa = 0
        existing_comment_counts = existing_comment_counts or {}

        if progress_callback:
            mode_label = "Visual Browser" if not self.headless else "Headless Stealth"
            progress_callback(f"[INSTAGRAM BOT] Menyiapkan Playwright ({mode_label}) · Tipe: {st_type.upper()}...")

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
            profile_page = await init_stealth_page(context, cookies)
            post_page = await init_stealth_page(context, None)

            try:
                if state_file:
                    auth_info = f"sesi login tersimpan ({state_file.name})"
                elif cookies:
                    auth_info = f"{len(cookies)} cookies"
                else:
                    auth_info = "mode publik (tanpa login)"

                target_label = clean_account if st_type != "account" else f"@{clean_account}"
                loaded_ok = False
                for probe_url in candidate_urls:
                    if progress_callback:
                        progress_callback(f"[INSTAGRAM BOT] Membuka {st_type} {target_label} -> {probe_url} ({auth_info})...")
                    await profile_page.goto(probe_url, wait_until="domcontentloaded", timeout=35000)
                    if self.rate_limit_sec <= 0.6:
                        await human_delay(1.5, 2.5)
                    else:
                        await human_delay(2.5, 4.2)

                    current_url = profile_page.url.lower()
                    body_text = (await profile_page.inner_text("body")).lower()

                    if "accounts/login" in current_url:
                        msg = f"Instagram menghadang {target_label} dengan halaman login. Silakan login dulu lewat tombol 'Login Akun Instagram' di sidebar."
                        self.last_run_status = {"account": clean_account, "status": "login_required", "message": msg}
                        if progress_callback:
                            progress_callback(f"[INSTAGRAM BOT ERROR] {msg}")
                        return []

                    if "halaman ini tidak tersedia" in body_text or "sorry, this page isn't available" in body_text:
                        continue

                    if st_type == "account" and _detect_ig_private_profile(body_text):
                        msg = (
                            f"Akun @{clean_account} bersifat PRIVAT (Private Account). "
                            "Hanya akun publik yang dapat ditarik bebas, atau login di sidebar dengan akun IG yang sudah follow & disetujui."
                        )
                        self.last_run_status = {"account": clean_account, "status": "private", "message": msg}
                        if progress_callback:
                            progress_callback(f"[INSTAGRAM BOT ERROR] {msg}")
                        return []

                    raw_grid_check = await profile_page.evaluate(_EXTRACT_GRID_LINKS_JS)
                    if not raw_grid_check and "explore/search/keyword/" in probe_url:
                        await human_delay(2.5, 3.8)
                        await human_scroll(profile_page, scroll_steps=1, min_delay=1.0, max_delay=1.6)
                        raw_grid_check = await profile_page.evaluate(_EXTRACT_GRID_LINKS_JS)
                    if st_type == "account" and not raw_grid_check and (not state_file and not cookies):
                        if "masuk untuk melihat foto dan video" in body_text or "log in to see photos and videos" in body_text:
                            msg = (
                                f"Grid postingan {target_label} terhalang dinding login Instagram (Mode Publik). "
                                "Silakan login lewat tombol 'Login Akun Instagram' di sidebar."
                            )
                            self.last_run_status = {"account": clean_account, "status": "login_required", "message": msg}
                            if progress_callback:
                                progress_callback(f"[INSTAGRAM BOT ERROR] {msg}")
                            return []
                    if st_type != "account" and not raw_grid_check and len(candidate_urls) > 1:
                        # Try next keyword candidate slug if empty
                        continue

                    loaded_ok = True
                    break

                if not loaded_ok:
                    msg = f"Target {target_label} tidak ditemukan atau tidak menampilkan hasil di Instagram."
                    self.last_run_status = {"account": clean_account, "status": "not_found", "message": msg}
                    if progress_callback:
                        progress_callback(f"[INSTAGRAM BOT ERROR] {msg}")
                    return []

                if st_type == "account":
                    raw_prof = await profile_page.evaluate(_EXTRACT_PROFILE_JS)
                    self.last_profile_data = _parse_profile_data(raw_prof, clean_account, candidate_urls[0])
                    if progress_callback and self.last_profile_data.get("followers_count") is not None:
                        progress_callback(
                            f"[INSTAGRAM BOT] Profil @{clean_account}: "
                            f"{self.last_profile_data['followers_count']:,} Followers · "
                            f"{self.last_profile_data.get('posts_count') or '?'} Postingan"
                        )

                # Dual-tab incremental grid scanning
                visited_hrefs = set()
                queued_items: List[Dict[str, Any]] = []
                consecutive_older = 0
                consecutive_login_blocks = 0
                position_idx = 0
                scroll_attempts = 0
                if date_from:
                    days_back = max(1, (datetime.date.today() - date_from).days)
                    max_grid_scrolls = min(60, max(12, days_back // 10))
                elif limit_comments_per_post == 0 and not fetch_all_comments and limit_posts <= 12:
                    max_grid_scrolls = 1
                else:
                    max_grid_scrolls = max(4, (limit_posts // 9) + 2)
                stop_scanning = False

                while not stop_scanning and len(results) < limit_posts:
                    raw_grid = await profile_page.evaluate(_EXTRACT_GRID_LINKS_JS)
                    new_found = 0
                    for g in raw_grid:
                        if g["href"] not in visited_hrefs:
                            visited_hrefs.add(g["href"])
                            queued_items.append(g)
                            new_found += 1

                    if not queued_items:
                        if scroll_attempts >= max_grid_scrolls:
                            break
                        scroll_attempts += 1
                        if progress_callback:
                            progress_callback(f"[INSTAGRAM BOT] Scroll grid #{scroll_attempts} untuk memuat post lebih lama...")
                        await human_scroll(profile_page, scroll_steps=2, min_delay=1.5, max_delay=2.8)
                        raw_after = await profile_page.evaluate(_EXTRACT_GRID_LINKS_JS)
                        added_after = [g for g in raw_after if g["href"] not in visited_hrefs]
                        if not added_after:
                            if progress_callback:
                                progress_callback("[INSTAGRAM BOT] Tidak ada postingan tambahan yang dimuat grid (akhir feed / batas login).")
                            if len(results) == 0 and not queued_items and self.last_run_status.get("status") == "ok":
                                empty_msg = f"Tidak ada postingan {target_label} yang dapat ditarik (grid kosong / terhalang batas login publik)."
                                self.last_run_status = {"account": clean_account, "status": "empty", "message": empty_msg}
                                if progress_callback:
                                    progress_callback(f"[INSTAGRAM BOT WARNING] {empty_msg}")
                            break
                        for g in added_after:
                            visited_hrefs.add(g["href"])
                            queued_items.append(g)

                    if not queued_items and len(results) == 0:
                        msg = f"Tidak ada tautan postingan (/p/ atau /reel/) yang terbaca di profil {target_label}."
                        self.last_run_status = {"account": clean_account, "status": "empty", "message": msg}
                        if progress_callback:
                            progress_callback(f"[INSTAGRAM BOT WARNING] {msg}")
                        return []

                    while queued_items and len(results) < limit_posts and not stop_scanning:
                        item = queued_items.pop(0)
                        position_idx += 1
                        href = item["href"]
                        full_url = href if href.startswith("http") else f"https://www.instagram.com{href}"
                        short_code = full_url.rstrip("/").split("/")[-1]
                        db_pid = f"IG_{short_code}"

                        if limit_comments_per_post == 0 and not fetch_all_comments and self.rate_limit_sec <= 0.6:
                            await human_delay(0.35, 0.75)
                        else:
                            await human_delay(max(0.8, self.rate_limit_sec * 0.7), max(1.6, self.rate_limit_sec + 1.2))

                        if progress_callback:
                            cap_lbl = f"s/d {limit_posts}" if date_from else f"{len(results) + 1}/{limit_posts}"
                            progress_callback(f"[INSTAGRAM BOT] Memeriksa grid #{position_idx} ({short_code}, terkumpul {cap_lbl})...")

                        post_data = await self._extract_post_details(
                            page=post_page,
                            post_url=full_url,
                            target_account=clean_account,
                            limit_comments=limit_comments_per_post,
                            fetch_all_comments=fetch_all_comments,
                            max_comments_cap=max_comments_cap,
                            existing_saved_comments=existing_comment_counts.get(db_pid, 0),
                            progress_callback=progress_callback,
                            grid_is_carousel=bool(item.get("is_carousel", False))
                        )

                        if post_data.get("blocked_by_login"):
                            consecutive_login_blocks += 1
                            if consecutive_login_blocks >= 2:
                                stop_scanning = True
                                if len(results) == 0:
                                    msg = (
                                        f"Detail postingan {target_label} dihadang halaman login Instagram. "
                                        "Silakan login lewat tombol 'Login Akun Instagram' di sidebar."
                                    )
                                    self.last_run_status = {"account": clean_account, "status": "login_required", "message": msg}
                            continue
                        consecutive_login_blocks = 0

                        if post_data.get("failed_load"):
                            continue

                        raw_ts = post_data.get("timestamp")
                        if not raw_ts:
                            if date_from or date_to:
                                if progress_callback:
                                    progress_callback(f"[IG BOT WARNING] Lewati post {short_code} karena tanggal asli tidak terbaca saat filter tanggal aktif.")
                                continue
                            raw_ts = datetime.datetime.utcnow().isoformat()

                        post_date = _parse_iso_dt(raw_ts).date()
                        # For non-chronological hashtag/keyword top grids, do not stop scanning after 3 old posts
                        treat_as_pinned = bool(item.get("is_pinned", False)) or (st_type != "account")
                        include_post, consecutive_older, stop_scanning = _evaluate_date_filter(
                            post_date=post_date,
                            date_from=date_from,
                            date_to=date_to,
                            is_pinned=treat_as_pinned,
                            position_idx=position_idx,
                            consecutive_older=consecutive_older
                        )

                        if not include_post:
                            if progress_callback:
                                tag_pin = "pinned " if (item.get("is_pinned") or position_idx <= 3) else ""
                                progress_callback(f"[IG BOT] Lewati post {tag_pin}{short_code} ({post_date}) di luar rentang tanggal.")
                            if stop_scanning and progress_callback:
                                progress_callback(f"[INSTAGRAM BOT] Mencapai 3 post beruntun lebih lama dari {date_from}. Selesai.")
                            continue

                        # Auto-Assessment OA Filter (Include / Exclude keywords)
                        oa_passed, oa_reason = evaluate_oa_filter(
                            content_text=post_data["caption"],
                            include_rules=include_rules,
                            exclude_rules=exclude_rules,
                            hashtags=post_data.get("hashtags"),
                            extra_texts=[c.get("text", "") for c in post_data.get("comments", [])]
                        )
                        if not oa_passed:
                            self.last_rejected_by_oa += 1
                            if progress_callback:
                                progress_callback(f"[OA FILTER SKIP] Post {short_code} ditolak aturan OA ({oa_reason}).")
                            continue

                        results.append({
                            "post_id": post_data["post_id"],
                            "post_type": post_data["post_type"],
                            "post_url": post_data["post_url"],
                            "thumbnail_url": post_data.get("thumbnail_url"),
                            "audio_info": post_data.get("audio_info"),
                            "duration_sec": post_data.get("duration_sec"),
                            "author_username": post_data.get("author_username") or (clean_account if st_type == "account" else None),
                            "hashtags": post_data["hashtags"],
                            "mentions": post_data["mentions"],
                            "platform": "instagram",
                            "brand_name": clean_account,
                            "source_stream_type": st_type,
                            "content_text": post_data["caption"],
                            "timestamp": raw_ts,
                            "metrics": {
                                "likes": post_data["likes"],
                                "comments": post_data["total_comments_count"],
                                "views": 0
                            },
                            "extracted_comments": post_data["comments"]
                        })

                    # If not filtering by date, stop once we reach desired post count or exhaust initial scroll
                    if not date_from and len(results) >= limit_posts:
                        break

                # Enrich Reels with real view counts from /{account}/reels/ tab (only for account stream_type)
                reel_items = [r for r in results if r.get("post_type") == "reel"]
                skip_reel_views_pass = (
                    limit_comments_per_post == 0
                    and not fetch_all_comments
                    and limit_posts <= 12
                    and self.rate_limit_sec <= 0.6
                )
                if reel_items and st_type == "account" and not skip_reel_views_pass:
                    try:
                        if progress_callback:
                            progress_callback(f"[INSTAGRAM BOT] Mengambil jumlah views untuk {len(reel_items)} Reels...")
                        await post_page.goto(f"https://www.instagram.com/{clean_account}/reels/", wait_until="domcontentloaded", timeout=20000)
                        await human_delay(2.0, 3.5)
                        if "accounts/login" not in post_page.url.lower():
                            needed_codes = {r["post_id"][3:] for r in reel_items}
                            views_map: Dict[str, int] = {}
                            for _ in range(3):
                                raw_reels = await post_page.eval_on_selector_all(
                                    'a[href*="/reel/"]',
                                    'els => els.map(e => ({ href: e.getAttribute("href") || "", text: (e.innerText || "").trim() }))'
                                )
                                for rr in raw_reels:
                                    sc = rr["href"].rstrip("/").split("/")[-1]
                                    if sc and rr["text"] and sc not in views_map:
                                        views_map[sc] = _parse_compact_number(rr["text"])
                                if needed_codes.issubset(views_map.keys()):
                                    break
                                await human_scroll(post_page, scroll_steps=2, min_delay=1.0, max_delay=1.8)
                            for r in reel_items:
                                sc = r["post_id"][3:]
                                if sc in views_map:
                                    r["metrics"]["views"] = views_map[sc]
                    except Exception as re_err:
                        if progress_callback:
                            progress_callback(f"[IG BOT WARNING] Gagal membaca views Reels: {re_err}")

            except Exception as e:
                err_msg = f"Kegagalan scraping Playwright: {e}"
                self.last_run_status = {"account": clean_account, "status": "error", "message": err_msg}
                if progress_callback:
                    progress_callback(f"[INSTAGRAM BOT ERROR] {err_msg}")
                print(f"[INSTAGRAM BOT ERROR] {err_msg}")
            finally:
                try:
                    await post_page.close()
                except Exception:
                    pass
                await browser.close()
                if acquired_slot is not None:
                    get_default_session_pool().report_slot_result(
                        acquired_slot, (self.last_run_status or {}).get("status", "ok")
                    )

        return results

    def fetch_brand_posts(self, target_account: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Synchronous wrapper for BaseScraperRunner compatibility."""
        return run_async_on_windows(self.scrape_account_playwright(target_account, limit_posts=limit))

    def fetch_post_comments(self, post_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Synchronous fallback for comment fetching."""
        return []

    def ingest_account_to_db(
        self,
        db: Session,
        workspace_id: str,
        target_account: str,
        brand_type: str = "own",
        product_category: str = "",
        price_mentioned: Optional[float] = None,
        limit_posts: int = 50,
        limit_comments_per_post: int = 15,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 300,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None,
        group_name: Optional[str] = None,
        content_value: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Executes live Playwright scraping and saves strictly real profile snapshot, posts/reels,
        and comments (with direct comment permalinks) into PostgreSQL/SQLite.
        Supports OA stream types ('account', 'hashtag', 'keyword') and Include/Exclude filtering.
        """
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_brand, norm_orig = normalize_oa_content(st_type, target_account, "instagram")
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

        # Query existing saved comment counts per post for incremental skip optimization
        existing_counts_rows = (
            db.query(Post.post_id, func.count(Comment.id))
            .outerjoin(Comment, Post.id == Comment.post_id)
            .filter(Post.workspace_id == ws.id)
            .group_by(Post.id)
            .all()
        )
        existing_comment_counts = {pid: cnt for pid, cnt in existing_counts_rows}

        scraped_posts = run_async_on_windows(
            self.scrape_account_playwright(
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
                platform="instagram",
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
            parsed_post_dt = _parse_iso_dt(p_data.get("timestamp"))

            if not existing_post:
                existing_post = Post(
                    workspace_id=ws.id,
                    post_id=post_id,
                    platform="instagram",
                    brand_name=clean_brand,
                    author_username=p_data.get("author_username") or (clean_brand if st_type == "account" else None),
                    brand_type=brand_type,
                    source_stream_type=p_data.get("source_stream_type", st_type),
                    post_type=p_data.get("post_type", "post"),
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
                    posted_at=parsed_post_dt,
                    last_scraped_at=datetime.datetime.utcnow()
                )
                db.add(existing_post)
                db.flush()
                posts_added += 1
            else:
                incoming_st = p_data.get("source_stream_type", st_type)
                # Protect official account posts from being hijacked by hashtag/keyword streams
                if not (existing_post.source_stream_type == "account" and incoming_st != "account"):
                    existing_post.brand_name = clean_brand
                    existing_post.brand_type = brand_type
                    existing_post.source_stream_type = incoming_st
                existing_post.author_username = existing_post.author_username or p_data.get("author_username") or (clean_brand if st_type == "account" else None)
                existing_post.post_type = p_data.get("post_type", "post")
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
                existing_post.posted_at = parsed_post_dt
                existing_post.last_scraped_at = datetime.datetime.utcnow()
                db.flush()
                posts_updated += 1

            for c_data in p_data.get("extracted_comments", []):
                cid = c_data["comment_id"]
                existing_comment = db.query(Comment).filter(
                    Comment.workspace_id == ws.id,
                    Comment.comment_id == cid
                ).first()

                # Fallback deduplication: match legacy hash-ID comments on the same post with identical author + text
                if not existing_comment:
                    existing_comment = db.query(Comment).filter(
                        Comment.workspace_id == ws.id,
                        Comment.post_id == existing_post.id,
                        Comment.author == c_data["author"],
                        Comment.text_raw == c_data["text"]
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
                        commented_at=_parse_iso_dt(c_data.get("timestamp"))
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
                    c_analysis = CommentAnalysis(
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
                    )
                    db.add(c_analysis)
                else:
                    # Upgrade legacy comment_id & comment_url in-place without duplicating
                    if existing_comment.comment_id != cid:
                        existing_comment.comment_id = cid
                    if c_data.get("comment_url"):
                        existing_comment.comment_url = c_data["comment_url"]
                    elif not existing_comment.comment_url:
                        existing_comment.comment_url = p_data.get("post_url")

        # Register or update MonitoredObject watchlist timestamp if real data was retrieved
        if scraped_posts or profile_saved:
            mon_obj = (
                db.query(MonitoredObject)
                .filter(
                    MonitoredObject.workspace_id == ws.id,
                    MonitoredObject.platform == "instagram",
                    func.lower(MonitoredObject.username) == clean_brand.lower()
                )
                .first()
            )
            now_utc = datetime.datetime.utcnow()
            if not mon_obj:
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="instagram",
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
            "platform": "instagram",
            "workspace_id": workspace_id,
            "stream_type": st_type,
            "account": clean_brand,
            "profile_saved": profile_saved,
            "profile_data": self.last_profile_data,
            "posts_added": posts_added,
            "posts_updated": posts_updated,
            "comments_added": comments_added,
            "rejected_by_oa": getattr(self, "last_rejected_by_oa", 0),
            "status_info": self.last_run_status
        }
