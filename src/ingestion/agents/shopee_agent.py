"""
Shopee Real Web Scraping Bot (Playwright + Stealth)
Supports:
- Shop storefront scraping (stream_type='account')
- Trending product search (stream_type='keyword' / 'hashtag' -> shopee.co.id/search?keyword=...&sortBy=sales)
- Shopee API interception + DOM product card & review extraction
- Pure parsers (_parse_shopee_sold_count, _parse_shopee_price, _normalize_shopee_product, _detect_shopee_block)
- SessionProxyPool integration & OA Include/Exclude filtering
Strict Zero-Dummy Policy: never persists placeholder failed titles or fabricated listings when blocked.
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
from src.ingestion.oa_manager import evaluate_oa_filter, normalize_oa_content
from src.database.models import Workspace, MonitoredObject, Post, Comment, CommentAnalysis
from src.nlp.preprocessor import TextPreprocessor
from src.nlp.classifiers import IntentClassifier
from src.domains import get_domain_config


_SHOPEE_EXTRACT_CARDS_JS = r"""
() => {
    const cards = Array.from(document.querySelectorAll(
        'li.shopee-search-item-result__item, div.shopee-search-item-result__item, div.shop-search-result-view__item, a[data-sqe="link"]'
    ));
    const out = [];
    const seen = new Set();

    for (const card of cards) {
        const a = card.tagName === 'A' ? card : card.querySelector('a[href*="-i."], a[href*="product"]');
        if (!a) continue;
        const href = a.getAttribute('href') || '';
        if (!href || (!href.includes('-i.') && !href.includes('/product/'))) continue;
        const fullUrl = href.startsWith('http') ? href : ('https://shopee.co.id' + href);
        if (seen.has(fullUrl)) continue;
        seen.add(fullUrl);

        const imgEl = card.querySelector('img');
        const thumb = imgEl ? (imgEl.getAttribute('src') || imgEl.getAttribute('data-src')) : null;
        const rawText = (card.innerText || '').trim();
        const lines = rawText.split('\n').map(s => s.trim()).filter(Boolean);

        let title = '';
        const titleEl = card.querySelector('[data-sqe="name"], div[class*="line-clamp"], div[class*="_10Wbs-"]');
        if (titleEl && titleEl.innerText) {
            title = titleEl.innerText.trim();
        } else if (lines.length > 0) {
            title = lines[0];
        }

        let priceText = '';
        let soldText = '';
        for (const ln of lines) {
            if (!priceText && /rp\s*[\d.,]+/i.test(ln)) priceText = ln;
            if (!soldText && /(terjual|sold)/i.test(ln)) soldText = ln;
        }

        out.push({
            title: title,
            post_url: fullUrl,
            thumbnail_url: thumb,
            price_text: priceText,
            sold_text: soldText,
            raw_text: rawText,
        });
    }
    return out;
}
"""

_PLACEHOLDER_TITLE_MARKERS = (
    "[gagal ambil data shopee]",
    "judul produk tidak terbaca",
    "terhalang verifikasi shopee",
)


def _parse_shopee_sold_count(raw: Any) -> Optional[int]:
    """Parses Shopee sold counts like '1,2RB Terjual', '10RB+ Terjual', 'Terjual 500', '2.5K sold'."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = int(raw)
        return val if val >= 0 else None

    s = str(raw).replace("\xa0", " ").strip().lower()
    if not s:
        return None

    m_mult = re.search(r"([\d.,]+)\s*(jt|juta|m|rb|ribu|k)\s*\+?", s)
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
        factor = 1_000_000 if suf in ("jt", "juta", "m") else 1_000
        return int(val * factor)

    m_num = re.search(r"(\d[\d.,]*)", s)
    if m_num:
        digits = re.sub(r"[^\d]", "", m_num.group(1))
        return int(digits) if digits else None
    return None


def _parse_shopee_price(raw: Any) -> Optional[float]:
    """Parses Indonesian Rupiah price strings ('Rp189.000', 'Rp 125.000 - Rp 199.000') or API numbers."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        # Shopee v4 JSON API stores prices scaled by 100,000
        if val >= 1_000_000_000:
            val = val / 100_000.0
        return round(val, 2)

    s = str(raw).replace("\xa0", " ").strip()
    if not s:
        return None
    # Take first price in range e.g. "Rp 125.000 - Rp 199.000"
    m = re.search(r"(?:rp\.?\s*)?(\d{1,3}(?:[.,]\d{3})+|\d{4,})", s, re.IGNORECASE)
    if not m:
        return None
    digits = re.sub(r"[^\d]", "", m.group(1))
    if not digits:
        return None
    val = float(digits)
    if val <= 0:
        return None
    if val >= 1_000_000_000:
        val = val / 100_000.0
    return round(val, 2)


def _detect_shopee_block(url: str, body_text: str, title: str = "") -> Optional[Tuple[str, str]]:
    """Detects Shopee login redirects, CAPTCHA/slider challenges, or access blocks without bypassing."""
    low_url = (url or "").lower()
    low_body = (body_text or "").lower()
    low_title = (title or "").lower()

    if "/buyer/login" in low_url or "/account/login" in low_url:
        return (
            "login_required",
            "Shopee mengarahkan ke halaman login. Silakan login dulu lewat tombol 'Login Akun Shopee' di sidebar.",
        )
    if "/verify/captcha" in low_url or any(
        k in low_body
        for k in (
            "verify to continue",
            "verifikasi untuk melanjutkan",
            "captcha",
            "geser untuk verifikasi",
            "slide to verify",
            "security verification",
            "access denied",
        )
    ) or "captcha" in low_title:
        return (
            "captcha_required",
            "Shopee memicu tantangan CAPTCHA/verifikasi anti-bot. Gunakan sesi cookies Shopee atau proxy di sidebar.",
        )
    if any(k in low_body for k in ("halaman tidak ditemukan", "page not found", "toko tidak ditemukan")):
        return ("not_found", "Toko atau halaman Shopee target tidak ditemukan.")
    return None


def _is_valid_product_title(title: str) -> bool:
    t = (title or "").strip()
    if len(t) < 4:
        return False
    low = t.lower()
    return not any(marker in low for marker in _PLACEHOLDER_TITLE_MARKERS)


def _extract_shopee_ids_from_url(url: str) -> Tuple[Optional[str], Optional[str]]:
    if not url:
        return None, None
    m = re.search(r"-i\.(\d+)\.(\d+)", url)
    if m:
        return m.group(1), m.group(2)
    m_prod = re.search(r"/product/(\d+)/(\d+)", url)
    if m_prod:
        return m_prod.group(1), m_prod.group(2)
    return None, None


def _normalize_shopee_product(
    raw_item: Dict[str, Any],
    target_label: str,
    stream_type: str = "keyword",
) -> Optional[Dict[str, Any]]:
    """
    Normalizes a Shopee JSON API item (item_basic) or DOM product card dict.
    Returns None cleanly if title is missing or placeholder (Strict Zero-Dummy Policy).
    """
    if not isinstance(raw_item, dict):
        return None

    basic = raw_item.get("item_basic") if isinstance(raw_item.get("item_basic"), dict) else raw_item
    title = str(basic.get("name") or basic.get("title") or raw_item.get("title") or "").strip()
    if not _is_valid_product_title(title):
        return None

    item_id = basic.get("itemid") or raw_item.get("itemid") or raw_item.get("item_id")
    shop_id = basic.get("shopid") or raw_item.get("shopid") or raw_item.get("shop_id")
    post_url = raw_item.get("post_url") or raw_item.get("url")

    if (not item_id or not shop_id) and post_url:
        u_shop, u_item = _extract_shopee_ids_from_url(post_url)
        shop_id = shop_id or u_shop
        item_id = item_id or u_item

    if item_id:
        db_pid = f"SP_{item_id}"
    else:
        raw_pid = str(raw_item.get("post_id") or "").strip()
        if raw_pid:
            db_pid = raw_pid if raw_pid.startswith("SP_") else f"SP_{raw_pid}"
        else:
            digest = hashlib.md5(f"{post_url or ''}:{title}".encode("utf-8")).hexdigest()[:12]
            db_pid = f"SP_{digest}"

    if not post_url and shop_id and item_id:
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", title).strip("-")[:80] or "produk"
        post_url = f"https://shopee.co.id/{slug}-i.{shop_id}.{item_id}"

    price_val = _parse_shopee_price(
        basic.get("price") or basic.get("price_min") or raw_item.get("price") or raw_item.get("price_text")
    )
    sold_val = _parse_shopee_sold_count(
        basic.get("historical_sold")
        if basic.get("historical_sold") is not None
        else (
            basic.get("sold")
            if basic.get("sold") is not None
            else (raw_item.get("sold_count") if raw_item.get("sold_count") is not None else raw_item.get("sold_text"))
        )
    )

    rating_val: Optional[float] = None
    item_rating = basic.get("item_rating")
    if isinstance(item_rating, dict) and item_rating.get("rating_star") is not None:
        try:
            r_f = float(item_rating["rating_star"])
            if 0 < r_f <= 5.0:
                rating_val = round(r_f, 2)
        except (TypeError, ValueError):
            pass
    elif raw_item.get("rating_score") is not None:
        try:
            r_f = float(raw_item["rating_score"])
            if 0 < r_f <= 5.0:
                rating_val = round(r_f, 2)
        except (TypeError, ValueError):
            pass

    img_code = basic.get("image")
    thumb_url = raw_item.get("thumbnail_url")
    if not thumb_url and img_code:
        thumb_url = f"https://down-id.img.susercontent.com/file/{img_code}"

    shop_name = (
        basic.get("shop_name")
        or raw_item.get("shop_name")
        or (target_label if stream_type == "account" else None)
    )
    likes_cnt = int(basic.get("liked_count") or raw_item.get("likes") or 0)
    cmt_cnt = int(basic.get("cmt_count") or raw_item.get("comments_count") or 0)
    reviews = raw_item.get("reviews") or raw_item.get("extracted_comments") or []

    hashtags = list(dict.fromkeys(re.findall(r"#[A-Za-z0-9_.]+", title)))
    mentions = list(dict.fromkeys(re.findall(r"@[A-Za-z0-9_.]+", title)))

    return {
        "post_id": db_pid,
        "item_id": str(item_id) if item_id else None,
        "shop_id": str(shop_id) if shop_id else None,
        "post_type": "PRODUCT",
        "post_url": post_url,
        "thumbnail_url": thumb_url,
        "author_username": shop_name,
        "hashtags": hashtags,
        "mentions": mentions,
        "platform": "shopee",
        "brand_name": target_label,
        "source_stream_type": stream_type,
        "content_text": title,
        "price": price_val,
        "price_mentioned": price_val,
        "sold_count": sold_val,
        "rating_score": rating_val,
        "timestamp": raw_item.get("timestamp") or datetime.datetime.utcnow().isoformat(),
        "metrics": {
            "likes": likes_cnt,
            "comments": max(cmt_cnt, len(reviews)),
            "views": 0,
        },
        "extracted_comments": reviews,
    }


def _extract_shopee_items_from_api(payload: Any) -> List[Dict[str, Any]]:
    """Extracts raw product dicts from Shopee search/shop/recommend API JSON responses."""
    if not isinstance(payload, dict):
        return []
    out: List[Dict[str, Any]] = []
    if isinstance(payload.get("items"), list):
        out.extend([it for it in payload["items"] if isinstance(it, dict)])
    data = payload.get("data")
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        out.extend([it for it in data["items"] if isinstance(it, dict)])
    elif isinstance(data, dict) and isinstance(data.get("sections"), list):
        for sec in data["sections"]:
            if isinstance(sec, dict) and isinstance(sec.get("data"), dict):
                its = sec["data"].get("item")
                if isinstance(its, list):
                    out.extend([it for it in its if isinstance(it, dict)])
    return out


class ShopeeIngestionAgent(BaseScraperRunner):
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(platform_name="shopee", config=config)
        self.preprocessor = TextPreprocessor()
        self.classifier = IntentClassifier()
        self.rate_limit_sec = float(self.config.get("rate_limit_sec", 2.0))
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
            if pool.has_configured_resources("shopee"):
                acquired_slot = pool.acquire_slot("shopee")
                proxy_url = acquired_slot.proxy_url
                state_path = str(acquired_slot.state_path) if acquired_slot.state_path else None
                cookies_path = str(acquired_slot.cookies_path) if acquired_slot.cookies_path else None
        return proxy_url, state_path, cookies_path, acquired_slot

    def authenticate(self) -> bool:
        _, eff_state, eff_cookies, _ = self._resolve_session_config()
        return bool(
            find_storage_state_file("shopee", str(eff_state) if eff_state else None)
            or load_cookies_for_platform("shopee", str(eff_cookies) if eff_cookies else None)
        )

    async def _extract_product_reviews(
        self,
        page: Page,
        product_url: str,
        limit_reviews: int = 10,
        progress_callback: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Navigates to product detail page and extracts real title, price, sold_count, rating, and buyer reviews.
        Returns None if blocked or title cannot be read (Strict Zero-Dummy Policy).
        """
        if not product_url or limit_reviews <= 0:
            return None

        shop_id, item_id = _extract_shopee_ids_from_url(product_url)
        prod_id = f"SP_{item_id}" if item_id else f"SP_{hashlib.md5(product_url.encode('utf-8')).hexdigest()[:10]}"
        reviews: List[Dict[str, Any]] = []

        try:
            await page.goto(product_url, wait_until="domcontentloaded", timeout=30000)
            await human_delay(1.8, 3.2)

            block = _detect_shopee_block(page.url, await page.inner_text("body"), await page.title())
            if block:
                return None

            title = ""
            for sel in ('div[class*="_44qnta"]', 'div[class*="product-briefing"] h1', "div.attM6q span", "h1"):
                el = await page.query_selector(sel)
                if el:
                    txt = (await el.inner_text()).strip()
                    if _is_valid_product_title(txt):
                        title = txt
                        break

            if not title:
                return None

            price_val: Optional[float] = None
            for sel in ('div[class*="G27ShH"]', 'div[class*="_3n5NQx"]', "div.product-price", 'div[class*="price"]'):
                el = await page.query_selector(sel)
                if el:
                    p_txt = (await el.inner_text()).strip()
                    price_val = _parse_shopee_price(p_txt)
                    if price_val:
                        break

            sold_val: Optional[int] = None
            sold_el = await page.query_selector('div[class*="e9sAa2"], div:has-text("Terjual")')
            if sold_el:
                sold_val = _parse_shopee_sold_count(await sold_el.inner_text())

            await page.evaluate("window.scrollBy(0, 1100)")
            await human_delay(1.5, 2.8)

            review_elements = []
            for r_sel in ("div.shopee-product-rating", 'div[class*="shopee-product-rating__main"]', "div.product-rating-overview"):
                review_elements = await page.query_selector_all(r_sel)
                if review_elements:
                    break

            for idx, r_el in enumerate(review_elements[:limit_reviews], 1):
                try:
                    author_el = await r_el.query_selector("div.shopee-product-rating__author-name, .author")
                    author = (await author_el.inner_text()).strip() if author_el else "shopee_buyer"
                    content_el = await r_el.query_selector('div.shopee-product-rating__content, div[class*="rating-content"]')
                    r_text = await content_el.inner_text() if content_el else await r_el.inner_text()
                    r_clean = (r_text or "").strip()
                    if len(r_clean) > 3:
                        cid_hash = hashlib.md5(f"{prod_id}:{author}:{r_clean}".encode("utf-8")).hexdigest()[:10]
                        reviews.append({
                            "comment_id": f"{prod_id}_R_{cid_hash}",
                            "author": author.replace("\n", " "),
                            "text": r_clean,
                            "comment_url": product_url,
                            "is_brand_reply": False,
                            "timestamp": datetime.datetime.utcnow().isoformat(),
                        })
                except Exception:
                    continue

            return {
                "post_id": prod_id,
                "shop_id": shop_id,
                "item_id": item_id,
                "title": title,
                "price": price_val,
                "sold_count": sold_val,
                "reviews": reviews,
            }
        except Exception as e:
            if progress_callback:
                progress_callback(f"[SHOPEE BOT WARNING] Kendala DOM pada produk {prod_id}: {e}")
            return None

    async def scrape_shopee_playwright(
        self,
        target_account: str,
        limit_products: int = 15,
        limit_comments_per_product: int = 10,
        progress_callback: Optional[Any] = None,
        stream_type: str = "account",
        include_rules: Optional[str] = None,
        exclude_rules: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Scrapes Shopee storefront ('account') or trending keyword search ('keyword'/'hashtag' sorted by sales)
        via Playwright + Stealth + API response capture.
        """
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_target, _ = normalize_oa_content(st_type, target_account, "shopee")
        if not clean_target:
            clean_target = target_account.strip()

        if st_type == "account":
            target_url = f"https://shopee.co.id/{clean_target.lstrip('@')}"
        else:
            kw = clean_target.lstrip("#").strip()
            target_url = f"https://shopee.co.id/search?keyword={urllib.parse.quote(kw)}&sortBy=sales"

        self.last_run_status = {"account": clean_target, "status": "ok", "message": ""}
        self.last_profile_data = None
        self.last_rejected_by_oa = 0

        proxy_url, eff_state_path, eff_cookies_path, acquired_slot = self._resolve_session_config()
        state_file = find_storage_state_file("shopee", str(eff_state_path) if eff_state_path else None)
        cookies = [] if state_file else load_cookies_for_platform("shopee", str(eff_cookies_path) if eff_cookies_path else None)

        captured_api_items: List[Dict[str, Any]] = []
        results: List[Dict[str, Any]] = []

        if progress_callback:
            progress_callback(f"[SHOPEE BOT] Menyiapkan Playwright Stealth ({st_type.upper()}) -> {target_url}")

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
            detail_page = await init_stealth_page(context, None)

            async def _on_response(resp):
                u_low = resp.url.lower()
                if any(tok in u_low for tok in ("/api/v4/search/search_items", "/api/v4/shop/rcmd_items", "/api/v4/recommend/recommend")):
                    try:
                        payload = await resp.json()
                        captured_api_items.extend(_extract_shopee_items_from_api(payload))
                    except Exception:
                        pass

            page.on("response", _on_response)

            try:
                await page.goto(target_url, wait_until="domcontentloaded", timeout=40000)
                await human_delay(2.5, 4.5)

                title_txt = await page.title()
                body_txt = await page.inner_text("body")
                block = _detect_shopee_block(page.url, body_txt, title_txt)
                if block:
                    b_status, b_msg = block
                    self.last_run_status = {"account": clean_target, "status": b_status, "message": b_msg}
                    if progress_callback:
                        progress_callback(f"[SHOPEE BOT WARNING] {b_msg}")
                    return []

                await human_scroll(page, scroll_steps=3, min_delay=1.2, max_delay=2.4)

                dom_cards = await page.evaluate(_SHOPEE_EXTRACT_CARDS_JS)
                raw_candidates = captured_api_items if captured_api_items else dom_cards

                seen_pids = set()
                rej_oa = 0
                for raw_it in raw_candidates:
                    if len(results) >= limit_products:
                        break
                    norm = _normalize_shopee_product(raw_it, clean_target, stream_type=st_type)
                    if not norm:
                        continue
                    if norm["post_id"] in seen_pids:
                        continue
                    seen_pids.add(norm["post_id"])

                    oa_ok, _ = evaluate_oa_filter(
                        content_text=norm["content_text"],
                        include_rules=include_rules,
                        exclude_rules=exclude_rules,
                        hashtags=norm.get("hashtags"),
                    )
                    if not oa_ok:
                        rej_oa += 1
                        continue

                    if limit_comments_per_product > 0 and norm.get("post_url") and not norm["extracted_comments"]:
                        p_det = await self._extract_product_reviews(
                            page=detail_page,
                            product_url=norm["post_url"],
                            limit_reviews=limit_comments_per_product,
                            progress_callback=progress_callback,
                        )
                        if p_det:
                            norm["extracted_comments"] = p_det.get("reviews") or []
                            norm["metrics"]["comments"] = max(norm["metrics"]["comments"], len(norm["extracted_comments"]))
                            if norm.get("price_mentioned") is None and p_det.get("price") is not None:
                                norm["price"] = p_det["price"]
                                norm["price_mentioned"] = p_det["price"]
                            if norm.get("sold_count") is None and p_det.get("sold_count") is not None:
                                norm["sold_count"] = p_det["sold_count"]

                    results.append(norm)

                self.last_rejected_by_oa = rej_oa
                if not results and self.last_run_status.get("status") == "ok":
                    self.last_run_status = {
                        "account": clean_target,
                        "status": "empty",
                        "message": f"Tidak ada produk Shopee terbaca untuk '{clean_target}' (kemungkinan terhalang login/verifikasi Shopee).",
                    }
                return results

            except Exception as e:
                err_msg = f"Kegagalan scraping Shopee Playwright: {e}"
                self.last_run_status = {"account": clean_target, "status": "error", "message": err_msg}
                if progress_callback:
                    progress_callback(f"[SHOPEE BOT ERROR] {err_msg}")
                return []
            finally:
                try:
                    await detail_page.close()
                except Exception:
                    pass
                await browser.close()
                if acquired_slot is not None:
                    pool = self.config.get("session_pool") or get_default_session_pool()
                    pool.report_slot_result(acquired_slot, (self.last_run_status or {}).get("status", "ok"))

    def fetch_brand_posts(self, target_account: str, limit: int = 10) -> List[Dict[str, Any]]:
        return run_async_on_windows(self.scrape_shopee_playwright(target_account, limit_products=limit))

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
        content_value: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Executes live Playwright scraping on Shopee and persists real products & buyer reviews."""
        st_type = (stream_type or "account").strip().lower()
        if st_type not in ("account", "hashtag", "keyword"):
            st_type = "account"

        clean_brand, norm_orig = normalize_oa_content(st_type, target_account, "shopee")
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
        scraped_products = run_async_on_windows(
            self.scrape_shopee_playwright(
                target_account=clean_brand,
                limit_products=limit_posts,
                limit_comments_per_product=eff_comment_limit,
                progress_callback=progress_callback,
                stream_type=st_type,
                include_rules=include_rules,
                exclude_rules=exclude_rules,
            )
        )

        posts_added = 0
        posts_updated = 0
        comments_added = 0

        for p_data in scraped_products:
            if not _is_valid_product_title(p_data.get("content_text", "")):
                continue

            post_id = p_data["post_id"]
            existing_post = db.query(Post).filter(Post.workspace_id == ws.id, Post.post_id == post_id).first()
            eff_price = p_data.get("price_mentioned")
            if eff_price is None:
                eff_price = p_data.get("price")
            if eff_price is None:
                eff_price = price_mentioned

            try:
                parsed_dt = datetime.datetime.fromisoformat(str(p_data.get("timestamp", "")).replace("Z", "+00:00"))
                if parsed_dt.tzinfo is not None:
                    parsed_dt = parsed_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
            except Exception:
                parsed_dt = datetime.datetime.utcnow()

            if not existing_post:
                existing_post = Post(
                    workspace_id=ws.id,
                    post_id=post_id,
                    platform="shopee",
                    brand_name=clean_brand,
                    author_username=p_data.get("author_username") or (clean_brand if st_type == "account" else None),
                    brand_type=brand_type,
                    source_stream_type=p_data.get("source_stream_type", st_type),
                    post_type="PRODUCT",
                    post_url=p_data.get("post_url"),
                    thumbnail_url=p_data.get("thumbnail_url"),
                    hashtags=p_data.get("hashtags", []),
                    mentions=p_data.get("mentions", []),
                    product_category=product_category or None,
                    price_mentioned=eff_price,
                    sold_count=p_data.get("sold_count"),
                    rating_score=p_data.get("rating_score"),
                    content_text=p_data["content_text"],
                    likes_count=p_data["metrics"]["likes"],
                    comments_count=p_data["metrics"]["comments"],
                    views_count=p_data["metrics"].get("views", 0),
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
                existing_post.post_type = "PRODUCT"
                if p_data.get("post_url"):
                    existing_post.post_url = p_data["post_url"]
                if p_data.get("thumbnail_url"):
                    existing_post.thumbnail_url = p_data["thumbnail_url"]
                if eff_price is not None:
                    existing_post.price_mentioned = eff_price
                if p_data.get("sold_count") is not None:
                    existing_post.sold_count = p_data["sold_count"]
                if p_data.get("rating_score") is not None:
                    existing_post.rating_score = p_data["rating_score"]
                existing_post.content_text = p_data["content_text"]
                existing_post.likes_count = p_data["metrics"]["likes"]
                existing_post.comments_count = p_data["metrics"]["comments"]
                existing_post.last_scraped_at = datetime.datetime.utcnow()
                db.flush()
                posts_updated += 1

            for c_data in p_data.get("extracted_comments", [])[:eff_comment_limit]:
                cid = c_data["comment_id"]
                existing_comment = db.query(Comment).filter(Comment.workspace_id == ws.id, Comment.comment_id == cid).first()
                if not existing_comment:
                    clean_text, is_spam = self.preprocessor.process(c_data["text"])
                    if not clean_text or is_spam:
                        clean_text = c_data["text"]
                    norm_text = self.preprocessor.normalize_slang(clean_text)

                    try:
                        c_dt = datetime.datetime.fromisoformat(str(c_data.get("timestamp", "")).replace("Z", "+00:00"))
                        if c_dt.tzinfo is not None:
                            c_dt = c_dt.astimezone(datetime.timezone.utc).replace(tzinfo=None)
                    except Exception:
                        c_dt = datetime.datetime.utcnow()

                    new_comment = Comment(
                        workspace_id=ws.id,
                        post_id=existing_post.id,
                        comment_id=cid,
                        author=c_data["author"],
                        text_raw=c_data["text"],
                        text_clean=norm_text,
                        comment_url=c_data.get("comment_url") or p_data.get("post_url"),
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

        if scraped_products:
            mon_obj = (
                db.query(MonitoredObject)
                .filter(
                    MonitoredObject.workspace_id == ws.id,
                    MonitoredObject.platform == "shopee",
                    func.lower(MonitoredObject.username) == clean_brand.lower(),
                )
                .first()
            )
            now_utc = datetime.datetime.utcnow()
            if not mon_obj:
                db.add(MonitoredObject(
                    workspace_id=ws.id,
                    platform="shopee",
                    stream_type=st_type,
                    username=clean_brand,
                    content_value=orig_content,
                    brand_type=brand_type,
                    group_name=group_name or ("Marketplace Produk" if st_type != "account" else "Toko Shopee"),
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
            "platform": "shopee",
            "workspace_id": workspace_id,
            "stream_type": st_type,
            "account": clean_brand,
            "profile_saved": False,
            "profile_data": None,
            "posts_added": posts_added,
            "posts_updated": posts_updated,
            "comments_added": comments_added,
            "products_added": posts_added,
            "reviews_added": comments_added,
            "rejected_by_oa": self.last_rejected_by_oa,
            "status_info": self.last_run_status,
        }
