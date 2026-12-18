"""
Threads Real Web Scraping Bot (Playwright + Stealth)
Supports:
- Account profiles (https://www.threads.net/@<handle>)
- Hashtag & Keyword search (https://www.threads.net/search?q=...)
- Pure meta/DOM/JSON parsers (_parse_threads_profile, _extract_threads_posts, _detect_threads_block)
- OA Include / Exclude filtering & SessionProxyPool integration
Strict Zero-Dummy Policy: never fabricates posts, profiles, or comments when gated or blocked.
"""

import re
import hashlib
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


_THREADS_EXTRACT_PROFILE_JS = r"""
() => {
    const getMeta = (sel) => {
        const el = document.querySelector(sel);
        return el ? el.getAttribute('content') : null;
    };
    const h1 = document.querySelector('h1');
    const main = document.querySelector('main') || document.body;
    return {
        og_title: getMeta('meta[property="og:title"]'),
        og_desc: getMeta('meta[property="og:description"]'),
        meta_desc: getMeta('meta[name="description"]'),
        h1_text: h1 ? h1.innerText : null,
        header_text: main ? (main.innerText || '').slice(0, 1500) : null,
    };
}
"""

_THREADS_EXTRACT_POSTS_JS = r"""
() => {
    const postLinks = Array.from(document.querySelectorAll('a[href*="/post/"]'));
    const out = [];
    const seen = new Set();

    for (const link of postLinks) {
        const href = link.getAttribute('href') || '';
        const m = href.match(/\/@?([^/]+)\/post\/([A-Za-z0-9_-]+)/);
        if (!m) continue;
        const author = m[1];
        const code = m[2];
        if (seen.has(code)) continue;

        let container = link.parentElement;
        let block = null;
        for (let depth = 0; depth < 7 && container && container !== document.body; depth++) {
            const txt = (container.innerText || '').trim();
            const postLinkCount = container.querySelectorAll('a[href*="/post/"]').length;
            if (txt.length > 10 && txt.length < 2600 && postLinkCount <= 2) {
                block = container;
            }
            container = container.parentElement;
        }
        if (!block) continue;

        seen.add(code);
        const timeEl = block.querySelector('time[datetime]');
        const tsIso = timeEl ? timeEl.getAttribute('datetime') : null;
        const imgEl = block.querySelector('img[src*="cdninstagram"], img[src*="fbcdn"]');

        const fullTxt = (block.innerText || '').trim();
        out.push({
            post_code: code,
            post_url: href.startsWith('http') ? href : ('https://www.threads.net' + href),
            author_username: author,
            content_text: fullTxt.slice(0, 1200),
            timestamp: tsIso,
            thumbnail_url: imgEl ? imgEl.getAttribute('src') : null,
            has_video: Boolean(block.querySelector('video')),
        });
    }
    return out;
}
"""


def _parse_threads_compact_number(raw: Any) -> Optional[int]:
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
    digits = re.sub(r"[^\d]", "", s)
    return int(digits) if digits else None


def _parse_threads_dt(ts: Any) -> Optional[datetime.datetime]:
    if not ts:
        return None
    if isinstance(ts, (int, float)):
        try:
            sec = int(float(ts))
            if sec > 10_000_000_000:
                sec //= 1000
            return datetime.datetime.utcfromtimestamp(sec) if sec > 0 else None
        except Exception:
            return None
    try:
        cleaned = str(ts).strip().replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(cleaned)
        if dt.tzinfo is not None:
            dt = dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _detect_threads_block(url: str, body_text: str, title: str = "") -> Optional[Tuple[str, str]]:
    """Detects Threads login walls, IG redirects, CAPTCHA, or unavailable pages."""
    low_url = (url or "").lower()
    low_body = (body_text or "").lower()
    low_title = (title or "").lower()

    if any(tok in low_url for tok in ("/login", "accounts/login", "/checkpoint")):
        return (
            "login_required",
            "Threads menghadang akses dengan halaman login. Silakan login lewat tombol 'Login Akun Threads' di sidebar.",
        )
    if any(k in low_body for k in ("captcha", "security check", "confirm you're human")) or "security check" in low_title:
        return (
            "captcha_required",
            "Threads menampilkan tantangan keamanan/CAPTCHA. Gunakan sesi Threads terverifikasi di sidebar.",
        )
    if any(
        k in low_body
        for k in (
            "log in to threads",
            "masuk ke threads",
            "log in with instagram",
            "masuk dengan instagram",
        )
    ) and "followers" not in low_body and "pengikut" not in low_body:
        return (
            "login_required",
            "Threads memerlukan login untuk menampilkan konten ini. Gunakan tombol 'Login Akun Threads' di sidebar.",
        )
    if any(
        k in low_body
        for k in (
            "sorry, this page isn't available",
            "halaman ini tidak tersedia",
            "this profile isn't available",
        )
    ):
        return ("not_found", "Akun atau halaman Threads target tidak ditemukan.")
    if "this profile is private" in low_body or "profil ini privat" in low_body:
        return ("private", "Akun Threads target bersifat privat.")
    return None


def _parse_threads_profile(raw: Dict[str, Any], username: str, profile_url: str) -> Optional[Dict[str, Any]]:
    """Extracts Threads profile metrics from meta tags and DOM header."""
    if not isinstance(raw, dict):
        return None
    og_title = (raw.get("og_title") or "").strip()
    og_desc = (raw.get("og_desc") or "").strip()
    meta_desc = (raw.get("meta_desc") or "").strip()
    h1_text = (raw.get("h1_text") or "").strip()
    header_text = (raw.get("header_text") or "").strip()

    combined = "\n".join(x for x in (header_text, og_desc, meta_desc) if x)
    if not combined and not og_title and not h1_text:
        return None

    full_name = h1_text or None
    if not full_name and og_title:
        m_name = re.match(r"^(.+?)\s*\(@[^)]+\)", og_title)
        full_name = m_name.group(1).strip() if m_name else og_title

    m_fol = re.search(r"([\d.,]+\s*(?:jt|juta|rb|ribu|k|m)?)\s*(?:followers?|pengikut)\b", combined, re.I)
    followers = _parse_threads_compact_number(m_fol.group(1)) if m_fol else None

    bio_text = og_desc or meta_desc or None
    if followers is None and not full_name and not bio_text:
        return None

    return {
        "username": username.lstrip("@"),
        "full_name": full_name,
        "bio_text": bio_text[:500] if bio_text else None,
        "followers_count": followers,
        "following_count": None,
        "posts_count": None,
        "profile_url": profile_url,
    }


def _extract_threads_posts(
    raw_items: Any,
    brand_name: str,
    stream_type: str = "account",
    limit_posts: int = 30,
    date_from: Optional[datetime.date] = None,
    date_to: Optional[datetime.date] = None,
    include_rules: Optional[str] = None,
    exclude_rules: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Pure parser for Threads DOM/JSON thread items with date filter and OA Include/Exclude evaluation.
    Returns (accepted_posts, rejected_by_oa_count).
    """
    if not isinstance(raw_items, list):
        return [], 0

    accepted: List[Dict[str, Any]] = []
    rejected_oa = 0
    seen_ids = set()

    for raw in raw_items:
        if len(accepted) >= limit_posts:
            break
        if not isinstance(raw, dict):
            continue

        # Support both DOM item dict and Threads JSON post dict
        if "post" in raw and isinstance(raw["post"], dict):
            p_node = raw["post"]
            caption = ((p_node.get("caption") or {}).get("text") or "").strip()
            code = str(p_node.get("code") or p_node.get("pk") or "").strip()
            author = ((p_node.get("user") or {}).get("username") or brand_name).strip().lstrip("@")
            ts_val = p_node.get("taken_at")
            likes = int(p_node.get("like_count") or 0)
            replies = int(((p_node.get("text_post_app_info") or {}).get("direct_reply_count")) or 0)
            reposts = int(((p_node.get("text_post_app_info") or {}).get("repost_count")) or 0)
            post_url = f"https://www.threads.net/@{author}/post/{code}" if code else None
            thumb = None
            has_video = bool(p_node.get("video_versions"))
        else:
            caption = (raw.get("content_text") or raw.get("caption") or "").strip()
            code = str(raw.get("post_code") or raw.get("post_id") or "").strip()
            author = (raw.get("author_username") or brand_name).strip().lstrip("@")
            ts_val = raw.get("timestamp")
            likes = int(raw.get("likes") or 0)
            replies = int(raw.get("comments_count") or 0)
            reposts = int(raw.get("shares") or 0)
            post_url = raw.get("post_url") or (f"https://www.threads.net/@{author}/post/{code}" if code else None)
            thumb = raw.get("thumbnail_url")
            has_video = bool(raw.get("has_video"))

        if not caption:
            continue

        if not code:
            code = hashlib.md5(f"{post_url or ''}:{caption[:120]}".encode("utf-8")).hexdigest()[:14]
        db_pid = code if code.startswith("TH_") else f"TH_{code}"
        if db_pid in seen_ids:
            continue
        seen_ids.add(db_pid)

        dt = _parse_threads_dt(ts_val)
        if dt is None:
            if date_from or date_to:
                continue
            dt = datetime.datetime.utcnow()

        p_date = dt.date()
        if date_from and p_date < date_from:
            continue
        if date_to and p_date > date_to:
            continue

        hashtags = list(dict.fromkeys(re.findall(r"#[A-Za-z0-9_.]+", caption)))
        mentions = list(dict.fromkeys(re.findall(r"@[A-Za-z0-9_.]+", caption)))

        oa_ok, _ = evaluate_oa_filter(
            content_text=caption,
            include_rules=include_rules,
            exclude_rules=exclude_rules,
            hashtags=hashtags,
        )
        if not oa_ok:
            rejected_oa += 1
            continue

        accepted.append({
            "post_id": db_pid,
            "post_type": "video" if has_video else "post",
            "post_url": post_url,
            "thumbnail_url": thumb,
            "author_username": author,
            "hashtags": hashtags,
            "mentions": mentions,
            "platform": "threads",
            "brand_name": brand_name,
            "source_stream_type": stream_type,
            "content_text": caption,
            "timestamp": dt.isoformat(),
            "metrics": {
                "likes": likes,
                "comments": replies,
                "views": 0,
                "shares": reposts,
            },
            "extracted_comments": raw.get("comments") or [],
        })

    return accepted, rejected_oa


class ThreadsIngestionAgent(BaseScraperRunner):
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(platform_name="threads", config=config)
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
            if pool.has_configured_resources("threads"):
                acquired_slot = pool.acquire_slot("threads")
                proxy_url = acquired_slot.proxy_url
                state_path = str(acquired_slot.state_path) if acquired_slot.state_path else None
                cookies_path = str(acquired_slot.cookies_path) if acquired_slot.cookies_path else None
        return proxy_url, state_path, cookies_path, acquired_slot

    def authenticate(self) -> bool:
        _, eff_state, eff_cookies, _ = self._resolve_session_config()
        return bool(
            find_storage_state_file("threads", str(eff_state) if eff_state else None)
            or load_cookies_for_platform("threads", str(eff_cookies) if eff_cookies else None)
        )

    async def scrape_threads_playwright(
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
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_target, _ = normalize_oa_content(st_type, target_account, "threads")
        if not clean_target:
            clean_target = target_account.strip()

        if st_type == "account":
            target_url = f"https://www.threads.net/@{clean_target.lstrip('@')}"
        elif st_type == "hashtag":
            target_url = f"https://www.threads.net/search?q={urllib.parse.quote('#' + clean_target.lstrip('#'))}"
        else:
            target_url = f"https://www.threads.net/search?q={urllib.parse.quote(clean_target)}"

        self.last_run_status = {"account": clean_target, "status": "ok", "message": ""}
        self.last_profile_data = None
        self.last_rejected_by_oa = 0

        proxy_url, eff_state_path, eff_cookies_path, acquired_slot = self._resolve_session_config()
        state_file = find_storage_state_file("threads", str(eff_state_path) if eff_state_path else None)
        cookies = [] if state_file else load_cookies_for_platform("threads", str(eff_cookies_path) if eff_cookies_path else None)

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

            try:
                if progress_callback:
                    progress_callback(f"[THREADS BOT] Membuka {target_url}...")
                await page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                await human_delay(2.0, 3.6)

                title_txt = await page.title()
                body_txt = await page.inner_text("body")
                block = _detect_threads_block(page.url, body_txt, title_txt)
                if block:
                    b_status, b_msg = block
                    self.last_run_status = {"account": clean_target, "status": b_status, "message": b_msg}
                    if progress_callback:
                        progress_callback(f"[THREADS BOT WARNING] {b_msg}")
                    return []

                if st_type == "account":
                    raw_prof = await page.evaluate(_THREADS_EXTRACT_PROFILE_JS)
                    self.last_profile_data = _parse_threads_profile(raw_prof, clean_target, target_url)

                scroll_steps = max(2, min(7, (limit_posts // 5) + 1))
                await human_scroll(page, scroll_steps=scroll_steps, min_delay=1.0, max_delay=2.0)

                raw_posts = await page.evaluate(_THREADS_EXTRACT_POSTS_JS)
                posts, rej_oa = _extract_threads_posts(
                    raw_items=raw_posts,
                    brand_name=clean_target,
                    stream_type=st_type,
                    limit_posts=limit_posts,
                    date_from=date_from,
                    date_to=date_to,
                    include_rules=include_rules,
                    exclude_rules=exclude_rules,
                )
                self.last_rejected_by_oa = rej_oa

                if not posts and self.last_run_status.get("status") == "ok":
                    self.last_run_status = {
                        "account": clean_target,
                        "status": "empty",
                        "message": f"Tidak ada postingan Threads terbaca untuk '{clean_target}'.",
                    }
                return posts

            except Exception as e:
                err_msg = f"Kegagalan scraping Threads Playwright: {e}"
                self.last_run_status = {"account": clean_target, "status": "error", "message": err_msg}
                if progress_callback:
                    progress_callback(f"[THREADS BOT ERROR] {err_msg}")
                return []
            finally:
                await browser.close()
                if acquired_slot is not None:
                    pool = self.config.get("session_pool") or get_default_session_pool()
                    pool.report_slot_result(acquired_slot, (self.last_run_status or {}).get("status", "ok"))

    def fetch_brand_posts(self, target_account: str, limit: int = 10) -> List[Dict[str, Any]]:
        return run_async_on_windows(self.scrape_threads_playwright(target_account, limit_posts=limit))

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

        clean_brand, norm_orig = normalize_oa_content(st_type, target_account, "threads")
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
            self.scrape_threads_playwright(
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
                platform="threads",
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
            parsed_dt = _parse_threads_dt(p_data.get("timestamp")) or datetime.datetime.utcnow()

            if not existing_post:
                existing_post = Post(
                    workspace_id=ws.id,
                    post_id=post_id,
                    platform="threads",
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
                existing_post.shares_count = p_data["metrics"].get("shares", 0)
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
                        commented_at=_parse_threads_dt(c_data.get("timestamp")) or datetime.datetime.utcnow(),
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
                    MonitoredObject.platform == "threads",
                    func.lower(MonitoredObject.username) == clean_brand.lower(),
                )
                .first()
            )
            now_utc = datetime.datetime.utcnow()
            if not mon_obj:
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="threads",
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
            "platform": "threads",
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
