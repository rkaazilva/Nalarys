"""
Google Maps Place & Customer Review Scraping Bot (Playwright + Stealth).
Supports:
- Place searches & direct Google Maps place URLs (`account` or `keyword`)
- Pure parsers (_parse_gmaps_rating, _parse_gmaps_review_count, _parse_gmaps_relative_time,
  _detect_gmaps_block, _normalize_gmaps_reviews)
- OA Include / Exclude filtering & SessionProxyPool integration
Strict Zero-Dummy Policy: never fabricates reviews, ratings, or followers when gated or empty.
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


_GMAPS_EXTRACT_PLACE_JS = r"""
() => {
    const h1 = document.querySelector('h1.DUwDvf, h1[class*="fontHeadlineLarge"], h1');
    const ratingEl = document.querySelector('div.F7nice span[aria-hidden="true"], span.ceNzKf[role="img"]');
    const revBtn = document.querySelector('div.F7nice button[aria-label*="ulasan"], div.F7nice button[aria-label*="review"], div.F7nice span[aria-label*="ulasan"], div.F7nice span[aria-label*="review"]');
    const catBtn = document.querySelector('button[jsaction*="category"]');
    const addrBtn = document.querySelector('button[data-item-id="address"]');
    const bodyTxt = (document.body ? (document.body.innerText || '') : '').slice(0, 2000);
    return {
        place_name: h1 ? (h1.innerText || '').trim() : null,
        rating_raw: ratingEl ? ((ratingEl.getAttribute('aria-label') || ratingEl.innerText || '').trim()) : null,
        reviews_count_raw: revBtn ? ((revBtn.getAttribute('aria-label') || revBtn.innerText || '').trim()) : null,
        category: catBtn ? (catBtn.innerText || '').trim() : null,
        address: addrBtn ? ((addrBtn.getAttribute('aria-label') || addrBtn.innerText || '').trim()) : null,
        body_snippet: bodyTxt,
    };
}
"""

_GMAPS_EXTRACT_REVIEWS_JS = r"""
() => {
    const cards = Array.from(document.querySelectorAll('div.jftiEf, div[data-review-id]'));
    const out = [];
    const seen = new Set();

    for (const card of cards) {
        const rid = card.getAttribute('data-review-id') || '';
        const authorEl = card.querySelector('div.d4r55, button.al6Kxe div.d4r55');
        const starEl = card.querySelector('span.kvMYJc[role="img"], span[aria-label*="bintang"], span[aria-label*="star"]');
        const timeEl = card.querySelector('span.rsqaWe');
        const textEl = card.querySelector('span.wiI7pd');
        const replyEl = card.querySelector('div.CDe7pd div.wiI7pd, div.CDe7pd');

        const author = authorEl ? (authorEl.innerText || '').trim() : '';
        const text = textEl ? (textEl.innerText || '').trim() : '';
        const key = rid || `${author}::${text.slice(0, 40)}`;
        if (!author || seen.has(key)) continue;
        seen.add(key);

        let replyTxt = '';
        if (replyEl) {
            const rawReply = (replyEl.innerText || '').trim();
            // Strip "Respons dari pemilik..." header if whole CDe7pd block selected
            const parts = rawReply.split('\n');
            replyTxt = parts.length > 1 ? parts.slice(1).join(' ').trim() : rawReply;
        }

        out.push({
            review_id: rid || null,
            author: author,
            rating_raw: starEl ? (starEl.getAttribute('aria-label') || starEl.innerText || '').trim() : null,
            relative_time: timeEl ? (timeEl.innerText || '').trim() : null,
            text: text,
            owner_reply: replyTxt || null,
        });
    }
    return out;
}
"""


def _parse_gmaps_rating(raw: Any) -> Optional[float]:
    """Parses star rating (1.0 - 5.0) from Indonesian/English strings or numbers."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return round(val, 2) if 0.5 <= val <= 5.0 else None

    s = str(raw).strip().replace(",", ".")
    if not s:
        return None
    m = re.search(r"([1-5](?:\.\d{1,2})?)", s)
    if not m:
        return None
    try:
        val = float(m.group(1))
    except ValueError:
        return None
    if 0.5 <= val <= 5.0:
        return round(val, 2)
    return None


def _parse_gmaps_review_count(raw: Any) -> Optional[int]:
    """Parses total review count strings like '1.240 ulasan', '(350)', '1,2 rb ulasan'."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return max(0, int(raw))
    s = str(raw).replace("\xa0", " ").strip().lower()
    if not s:
        return None
    m_mult = re.search(r"([\d.,]+)\s*(rb|ribu|k|jt|juta|m)\b", s)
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
        unit = m_mult.group(2)
        mult = 1_000_000 if unit in ("jt", "juta", "m") else 1_000
        return max(0, int(round(val * mult)))
    digits = re.sub(r"\D", "", s)
    return int(digits) if digits else None


def _parse_gmaps_relative_time(
    raw: Optional[str],
    ref_utc: Optional[datetime.datetime] = None,
) -> Optional[datetime.datetime]:
    """Converts Indonesian/English relative timestamps ('2 hari lalu', '3 weeks ago') to UTC datetime."""
    if not raw:
        return None
    s = str(raw).strip().lower()
    if not s:
        return None
    now = ref_utc or datetime.datetime.utcnow()

    if any(w in s for w in ("baru saja", "just now", "moments ago")):
        return now
    if "kemarin" in s or "yesterday" in s:
        return now - datetime.timedelta(days=1)

    num_word_map = {"se": 1, "a": 1, "an": 1, "satu": 1, "one": 1}
    m = re.search(
        r"(?:(\d+)|(se|a|an|satu|one))?\s*(menit|minute|jam|hour|hari|day|minggu|pekan|week|bulan|month|tahun|year)",
        s,
    )
    if not m:
        return None

    qty = 1
    if m.group(1):
        qty = max(1, int(m.group(1)))
    elif m.group(2):
        qty = num_word_map.get(m.group(2), 1)
    elif s.startswith(("seminggu", "sebulan", "setahun", "sehari", "sejam")):
        qty = 1

    unit = m.group(3)
    if unit in ("menit", "minute"):
        return now - datetime.timedelta(minutes=qty)
    if unit in ("jam", "hour"):
        return now - datetime.timedelta(hours=qty)
    if unit in ("hari", "day"):
        return now - datetime.timedelta(days=qty)
    if unit in ("minggu", "pekan", "week"):
        return now - datetime.timedelta(days=qty * 7)
    if unit in ("bulan", "month"):
        return now - datetime.timedelta(days=qty * 30)
    if unit in ("tahun", "year"):
        return now - datetime.timedelta(days=qty * 365)
    return None


def _detect_gmaps_block(current_url: str, body_text: str) -> Tuple[Optional[str], str]:
    """Detects Google Maps CAPTCHA / unusual-traffic / consent gates without bypassing them."""
    u = (current_url or "").lower()
    b = (body_text or "").lower()

    if "google.com/sorry" in u or "unusual traffic" in b or "not a robot" in b or "bukan robot" in b or "recaptcha" in b:
        return (
            "captcha_required",
            "Google Maps meminta verifikasi CAPTCHA / lalu lintas tidak wajar. Coba gunakan proxy atau tunggu beberapa saat.",
        )
    if "consent.google.com" in u or ("before you continue to google" in b and "reject all" in b):
        return (
            "consent_blocked",
            "Halaman Google Maps tertahan di gerbang persetujuan (Consent) region.",
        )
    if "accounts.google.com" in u:
        return (
            "login_required",
            "Google Maps mengarahkan ke halaman login Google.",
        )
    return None, ""


def _build_gmaps_review_id(place_key: str, author: str, text: str, raw_rid: Optional[str]) -> str:
    if raw_rid and len(raw_rid) >= 6:
        safe_rid = re.sub(r"[^a-zA-Z0-9_-]", "", raw_rid)[:40]
        if safe_rid:
            return f"GM_{safe_rid}"
    seed = f"{place_key}|{author}|{text[:120]}"
    return f"GM_{hashlib.md5(seed.encode('utf-8')).hexdigest()[:12]}"


def _normalize_gmaps_place_and_reviews(
    raw_place: Optional[Dict[str, Any]],
    raw_reviews: List[Dict[str, Any]],
    target_place: str,
    place_url: str = "",
    limit_reviews: int = 30,
    ref_utc: Optional[datetime.datetime] = None,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Normalizes scraped Google Maps place summary and individual reviews into standard post dicts.
    Zero-Dummy: returns empty list if no real reviews exist; never synthesizes followers.
    """
    rp = raw_place or {}
    place_name = (rp.get("place_name") or target_place or "").strip()
    rating_avg = _parse_gmaps_rating(rp.get("rating_raw"))
    total_reviews = _parse_gmaps_review_count(rp.get("reviews_count_raw"))
    category = (rp.get("category") or "").strip()
    address = re.sub(r"^(alamat|address)\s*:\s*", "", (rp.get("address") or "").strip(), flags=re.IGNORECASE)

    bio_parts = []
    if rating_avg is not None:
        rev_txt = f" ({total_reviews:,} ulasan)" if total_reviews is not None else ""
        bio_parts.append(f"Rating Google Maps: {rating_avg}/5{rev_txt}")
    if category:
        bio_parts.append(f"Kategori: {category}")
    if address:
        bio_parts.append(f"Alamat: {address}")

    profile_data: Optional[Dict[str, Any]] = None
    if place_name or rating_avg is not None or total_reviews is not None:
        profile_data = {
            "username": target_place.strip(),
            "full_name": place_name or target_place.strip(),
            "bio_text": " | ".join(bio_parts) if bio_parts else "Profil Lokasi Google Maps",
            "followers_count": None,
            "following_count": None,
            "posts_count": total_reviews if total_reviews is not None else len(raw_reviews or []),
            "rating_avg": rating_avg,
            "profile_url": place_url or f"https://www.google.com/maps/search/{urllib.parse.quote(target_place)}",
        }

    now_ref = ref_utc or datetime.datetime.utcnow()
    normalized: List[Dict[str, Any]] = []
    seen_ids = set()

    for idx, rev in enumerate(raw_reviews or []):
        if len(normalized) >= max(1, int(limit_reviews)):
            break
        author = str(rev.get("author") or "").strip()
        if not author:
            continue
        rev_text = str(rev.get("text") or "").strip()
        rating_val = _parse_gmaps_rating(rev.get("rating_raw"))
        owner_reply = str(rev.get("owner_reply") or "").strip() or None
        pid = _build_gmaps_review_id(target_place, author, rev_text, rev.get("review_id"))
        if pid in seen_ids:
            continue
        seen_ids.add(pid)

        parsed_dt = _parse_gmaps_relative_time(rev.get("relative_time"), ref_utc=now_ref)
        if parsed_dt is None:
            parsed_dt = now_ref - datetime.timedelta(minutes=idx + 1)

        display_text = rev_text if rev_text else (
            f"[Rating Bintang {rating_val:g}/5] Ulasan tanpa teks." if rating_val is not None else "[Ulasan Google Maps tanpa teks]"
        )

        extracted_comments: List[Dict[str, Any]] = []
        if rev_text:
            extracted_comments.append({
                "comment_id": f"{pid}_c0",
                "author": author,
                "text": rev_text,
                "comment_url": place_url or "",
                "is_brand_reply": False,
                "timestamp": parsed_dt.isoformat(),
            })
        if owner_reply:
            extracted_comments.append({
                "comment_id": f"{pid}_owner",
                "author": place_name or target_place,
                "text": owner_reply,
                "comment_url": place_url or "",
                "is_brand_reply": True,
                "timestamp": (parsed_dt + datetime.timedelta(hours=1)).isoformat(),
            })

        normalized.append({
            "post_id": pid,
            "post_type": "review",
            "post_url": place_url or f"https://www.google.com/maps/search/{urllib.parse.quote(target_place)}",
            "thumbnail_url": None,
            "author_username": author,
            "hashtags": [],
            "mentions": [],
            "platform": "gmaps",
            "brand_name": target_place,
            "source_stream_type": "account",
            "rating_score": rating_val,
            "content_text": display_text,
            "timestamp": parsed_dt.isoformat(),
            "metrics": {
                "likes": 0,
                "comments": len(extracted_comments),
                "views": 0,
                "shares": 0,
            },
            "extracted_comments": extracted_comments,
        })

    return profile_data, normalized


class GoogleMapsIngestionAgent(BaseScraperRunner):
    """
    Live Playwright Google Maps agent extracting place metadata and customer reviews
    with optional SessionProxyPool rotation & strict Zero-Dummy Policy.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__("gmaps", config)
        self.platform = "gmaps"
        self.preprocessor = TextPreprocessor()
        cfg = config or {}
        self.rate_limit_sec = float(cfg.get("rate_limit_sec", 1.5))
        self.headless = bool(cfg.get("headless", True))
        self.cookies_path = cfg.get("cookies_path")
        self.state_path = cfg.get("state_path")
        self.proxy_url = cfg.get("proxy_url")
        self.use_session_pool = bool(cfg.get("use_session_pool", True))
        self.last_run_status: Dict[str, Any] = {}
        self.last_profile_data: Optional[Dict[str, Any]] = None
        self.last_rejected_by_oa: int = 0

    def _resolve_session_and_proxy(self) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[Any]]:
        eff_proxy = self.proxy_url
        eff_cookies = self.cookies_path
        eff_state = self.state_path
        slot = None

        if self.use_session_pool and not any([eff_proxy, eff_cookies, eff_state]):
            try:
                pool = get_default_session_pool()
                slot = pool.acquire_slot("gmaps")
                if slot is not None:
                    eff_proxy = slot.proxy_url
                    eff_cookies = str(slot.cookies_path) if slot.cookies_path else None
                    eff_state = str(slot.state_path) if slot.state_path else None
            except Exception:
                slot = None

        if not eff_state and not eff_cookies:
            found_state = find_storage_state_file("gmaps")
            if found_state:
                eff_state = str(found_state)
        return eff_proxy, eff_cookies, eff_state, slot

    async def scrape_gmaps_playwright(
        self,
        target_place: str,
        limit_posts: int = 30,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clean_target, orig_val = normalize_oa_content(stream_type or "account", target_place, "gmaps")
        if not clean_target:
            clean_target = (target_place or "").strip()

        self.last_run_status = {"account": clean_target, "status": "ok", "message": ""}
        self.last_profile_data = None
        self.last_rejected_by_oa = 0

        eff_proxy, eff_cookies, eff_state, pool_slot = self._resolve_session_and_proxy()
        cookies = [] if eff_state else load_cookies_for_platform("gmaps", eff_cookies)

        if orig_val.lower().startswith(("http://", "https://")) and "google." in orig_val.lower():
            target_url = orig_val
        else:
            q_enc = urllib.parse.quote(clean_target)
            target_url = f"https://www.google.com/maps/search/{q_enc}?hl=id"

        if progress_callback:
            progress_callback(f"[GMAPS BOT] Membuka Google Maps untuk '{clean_target}'...")

        launch_kwargs: Dict[str, Any] = {
            "headless": self.headless,
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox", "--disable-infobars"],
        }
        proxy_dict = playwright_proxy_dict(eff_proxy)
        if proxy_dict:
            launch_kwargs["proxy"] = proxy_dict

        results: List[Dict[str, Any]] = []
        async with async_playwright() as p:
            browser = await p.chromium.launch(**launch_kwargs)
            ctx_kwargs: Dict[str, Any] = {
                "viewport": {"width": 1280, "height": 860},
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "locale": "id-ID",
                "extra_http_headers": {"Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8"},
            }
            if eff_state:
                ctx_kwargs["storage_state"] = eff_state
            context = await browser.new_context(**ctx_kwargs)
            page = await init_stealth_page(context, cookies)

            try:
                await page.goto(target_url, wait_until="domcontentloaded", timeout=35000)
                await human_delay(2.5, 4.0)

                cur_url = page.url
                body_txt = await page.inner_text("body")
                blk_code, blk_msg = _detect_gmaps_block(cur_url, body_txt)
                if blk_code:
                    self.last_run_status = {"account": clean_target, "status": blk_code, "message": blk_msg}
                    if pool_slot is not None:
                        get_default_session_pool().report_slot_result(pool_slot, blk_code)
                    if progress_callback:
                        progress_callback(f"[GMAPS BOT WARNING] {blk_msg}")
                    return []

                # If search returned a list of places, open the first matching place card
                try:
                    first_place = page.locator('a.hfpxzc').first
                    if await first_place.count() > 0:
                        await first_place.click(timeout=5000)
                        await human_delay(2.0, 3.2)
                except Exception:
                    pass

                # Open Reviews tab ("Ulasan" / "Reviews")
                for sel in [
                    'button[role="tab"][aria-label*="Ulasan"]',
                    'button[role="tab"][aria-label*="Reviews"]',
                    'button[jsaction*="review"]',
                ]:
                    try:
                        tab_loc = page.locator(sel).first
                        if await tab_loc.count() > 0:
                            await tab_loc.click(timeout=4000)
                            await human_delay(2.0, 3.0)
                            break
                    except Exception:
                        continue

                scroll_rounds = max(2, min(8, (limit_posts // 8) + 1))
                for _ in range(scroll_rounds):
                    await human_scroll(page, scroll_steps=2, min_delay=0.8, max_delay=1.5)

                raw_place = await page.evaluate(_GMAPS_EXTRACT_PLACE_JS)
                raw_reviews = await page.evaluate(_GMAPS_EXTRACT_REVIEWS_JS)
                profile_data, normalized = _normalize_gmaps_place_and_reviews(
                    raw_place=raw_place,
                    raw_reviews=raw_reviews,
                    target_place=clean_target,
                    place_url=page.url,
                    limit_reviews=limit_posts * 2,
                )
                self.last_profile_data = profile_data

                for item in normalized:
                    if len(results) >= limit_posts:
                        break
                    if date_from or date_to:
                        p_dt = datetime.datetime.fromisoformat(item["timestamp"]).date()
                        if date_from and p_dt < date_from:
                            continue
                        if date_to and p_dt > date_to:
                            continue

                    oa_ok, oa_reason = evaluate_oa_filter(
                        content_text=item["content_text"],
                        include_rules=include_rules,
                        exclude_rules=exclude_rules,
                        extra_texts=[c.get("text", "") for c in item.get("extracted_comments", [])],
                    )
                    if not oa_ok:
                        self.last_rejected_by_oa += 1
                        if progress_callback:
                            progress_callback(f"[OA FILTER SKIP] Review {item['post_id']} ditolak ({oa_reason}).")
                        continue

                    item["source_stream_type"] = stream_type or "account"
                    results.append(item)

                if not results and self.last_run_status.get("status") == "ok":
                    msg = f"Belum ada ulasan Google Maps yang terbaca untuk '{clean_target}'."
                    self.last_run_status = {"account": clean_target, "status": "empty", "message": msg}

                if pool_slot is not None:
                    get_default_session_pool().report_slot_result(pool_slot, "ok" if results else "empty")
            except Exception as exc:
                err_msg = f"Kegagalan scraping Google Maps: {exc}"
                self.last_run_status = {"account": clean_target, "status": "error", "message": err_msg}
                if pool_slot is not None:
                    get_default_session_pool().report_slot_result(pool_slot, "error")
                if progress_callback:
                    progress_callback(f"[GMAPS BOT ERROR] {err_msg}")
            finally:
                try:
                    await page.close()
                except Exception:
                    pass
                await browser.close()

        return results

    def authenticate(self) -> bool:
        """Checks optional Google cookies/storage state without bypassing consent/CAPTCHA gates."""
        return bool(find_storage_state_file("gmaps") or load_cookies_for_platform("gmaps", self.cookies_path))

    def fetch_brand_posts(self, target_account: str, limit: int = 20) -> List[Dict[str, Any]]:
        return run_async_on_windows(self.scrape_gmaps_playwright(target_account, limit_posts=limit))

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
        limit_comments_per_post: int = 5,
        date_from: Optional[datetime.date] = None,
        date_to: Optional[datetime.date] = None,
        fetch_all_comments: bool = False,
        max_comments_cap: int = 50,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None,
        group_name: Optional[str] = None,
        content_value: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Executes live Google Maps review scraping & persists real records strictly into DB."""
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_brand, norm_orig = normalize_oa_content(st_type, target_account, "gmaps")
        if not clean_brand:
            clean_brand = target_account.strip()
        orig_content = content_value or norm_orig or target_account

        ws = db.query(Workspace).filter(Workspace.workspace_id == workspace_id).first()
        if not ws:
            ws = Workspace(workspace_id=workspace_id, name=f"Workspace {workspace_id}", domain_type="fnb_retail")
            db.add(ws)
            db.flush()

        domain_config = get_domain_config(ws.domain_type)
        classifier = IntentClassifier(domain_config)
        custom_pos = ws.custom_positive_words if isinstance(ws.custom_positive_words, list) else []
        custom_neg = ws.custom_negative_words if isinstance(ws.custom_negative_words, list) else []

        scraped_reviews = run_async_on_windows(
            self.scrape_gmaps_playwright(
                target_place=clean_brand,
                limit_posts=limit_posts,
                date_from=date_from,
                date_to=date_to,
                progress_callback=progress_callback,
                stream_type=st_type,
                include_rules=include_rules,
                exclude_rules=exclude_rules,
            )
        )

        profile_saved = False
        if self.last_profile_data and (
            self.last_profile_data.get("posts_count") is not None
            or self.last_profile_data.get("rating_avg") is not None
        ):
            db.add(ProfileSnapshot(
                workspace_id=ws.id,
                platform="gmaps",
                username=clean_brand,
                brand_type=brand_type,
                full_name=self.last_profile_data.get("full_name"),
                bio_text=self.last_profile_data.get("bio_text"),
                followers_count=None,
                following_count=None,
                posts_count=self.last_profile_data.get("posts_count"),
                profile_url=self.last_profile_data.get("profile_url"),
            ))
            db.flush()
            profile_saved = True

        posts_added = 0
        posts_updated = 0
        comments_added = 0

        for r_data in scraped_reviews:
            post_id = r_data["post_id"]
            existing_post = db.query(Post).filter(Post.workspace_id == ws.id, Post.post_id == post_id).first()
            try:
                parsed_dt = datetime.datetime.fromisoformat(str(r_data.get("timestamp")))
            except Exception:
                parsed_dt = datetime.datetime.utcnow()

            if not existing_post:
                existing_post = Post(
                    workspace_id=ws.id,
                    post_id=post_id,
                    platform="gmaps",
                    brand_name=clean_brand,
                    author_username=r_data.get("author_username"),
                    brand_type=brand_type,
                    source_stream_type=r_data.get("source_stream_type", st_type),
                    post_type="review",
                    post_url=r_data.get("post_url"),
                    rating_score=r_data.get("rating_score"),
                    product_category=product_category or None,
                    price_mentioned=price_mentioned,
                    content_text=r_data["content_text"],
                    likes_count=0,
                    comments_count=r_data["metrics"]["comments"],
                    views_count=0,
                    posted_at=parsed_dt,
                    last_scraped_at=datetime.datetime.utcnow(),
                )
                db.add(existing_post)
                db.flush()
                posts_added += 1
            else:
                existing_post.brand_type = brand_type
                existing_post.rating_score = r_data.get("rating_score")
                existing_post.content_text = r_data["content_text"]
                existing_post.comments_count = r_data["metrics"]["comments"]
                existing_post.posted_at = parsed_dt
                existing_post.last_scraped_at = datetime.datetime.utcnow()
                db.flush()
                posts_updated += 1

            for c_data in r_data.get("extracted_comments", []):
                cid = c_data["comment_id"]
                existing_c = db.query(Comment).filter(Comment.workspace_id == ws.id, Comment.comment_id == cid).first()
                if not existing_c:
                    clean_text, is_spam = self.preprocessor.process(c_data["text"])
                    if not clean_text or is_spam:
                        clean_text = c_data["text"]
                    norm_text = self.preprocessor.normalize_slang(clean_text)

                    try:
                        c_dt = datetime.datetime.fromisoformat(str(c_data.get("timestamp")))
                    except Exception:
                        c_dt = parsed_dt

                    new_comment = Comment(
                        workspace_id=ws.id,
                        post_id=existing_post.id,
                        comment_id=cid,
                        author=c_data["author"],
                        text_raw=c_data["text"],
                        text_clean=norm_text,
                        comment_url=c_data.get("comment_url") or r_data.get("post_url"),
                        is_brand_reply=bool(c_data.get("is_brand_reply", False)),
                        commented_at=c_dt,
                    )
                    db.add(new_comment)
                    db.flush()
                    comments_added += 1

                    analysis = classifier.classify_all(
                        norm_text,
                        raw_text=c_data["text"],
                        custom_pos_words=custom_pos,
                        custom_neg_words=custom_neg,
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

        if scraped_reviews or profile_saved:
            mon_obj = (
                db.query(MonitoredObject)
                .filter(
                    MonitoredObject.workspace_id == ws.id,
                    MonitoredObject.platform == "gmaps",
                    func.lower(MonitoredObject.username) == clean_brand.lower(),
                )
                .first()
            )
            now_utc = datetime.datetime.utcnow()
            if not mon_obj:
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="gmaps",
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
            "platform": "gmaps",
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
