"""
Playwright Stealth & Polite Scraping Utilities
Provides anti-detection browser configuration, human behavior mimicry (scrolling & jittered delays),
and cookie session management.
"""

import os
import json
import random
import asyncio
from pathlib import Path
from typing import List, Dict, Any, Optional
from playwright.async_api import Browser, BrowserContext, Page, async_playwright
from playwright_stealth import Stealth
from src.ingestion.session_pool import playwright_proxy_dict

BASE_DIR = Path(__file__).resolve().parent.parent.parent
COOKIES_DIR = BASE_DIR / "config" / "cookies"

DEFAULT_COOKIE_DOMAINS: Dict[str, str] = {
    "instagram": ".instagram.com",
    "tiktok": ".tiktok.com",
    "shopee": ".shopee.co.id",
    "facebook": ".facebook.com",
    "x": ".x.com",
    "twitter": ".x.com",
    "threads": ".threads.net",
    "linkedin": ".linkedin.com",
    "youtube": ".youtube.com",
}


def find_storage_state_file(platform: str, custom_path: Optional[str] = None) -> Optional[Path]:
    """Locates Playwright storage_state JSON file saved via interactive login or pool slot."""
    if custom_path and Path(custom_path).is_file():
        return Path(custom_path)
    candidate = COOKIES_DIR / f"{platform.lower()}_state.json"
    if candidate.is_file():
        return candidate
    return None


def get_session_status(
    platform: str,
    custom_path: Optional[str] = None,
    state_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Returns whether an authenticated session (storage_state or cookies) exists."""
    state_file = find_storage_state_file(platform, state_path)
    cookie_file = find_cookies_file(platform, custom_path)
    return {
        "authenticated": bool(state_file or cookie_file),
        "state_file": state_file,
        "cookie_file": cookie_file
    }

def find_cookies_file(platform: str, custom_path: Optional[str] = None) -> Optional[Path]:
    """
    Locates session cookies file for authentication bypass.
    Priority order:
    1. custom_path (if provided)
    2. config/cookies/{platform}_cookies.json
    3. config/cookies/cookies.json
    4. cookies.json (project root)
    """
    if custom_path and Path(custom_path).is_file():
        return Path(custom_path)

    candidates = [
        BASE_DIR / "config" / "cookies" / f"{platform.lower()}_cookies.json",
        BASE_DIR / "config" / "cookies" / "cookies.json",
        BASE_DIR / "cookies.json"
    ]

    for p in candidates:
        if p.is_file():
            return p
    return None

def load_cookies_for_platform(platform: str, custom_path: Optional[str] = None) -> List[Dict[str, Any]]:
    """Loads and parses JSON cookies list."""
    cookie_file = find_cookies_file(platform, custom_path)
    if not cookie_file:
        return []

    try:
        plat_key = (platform or "").lower().strip()
        default_domain = DEFAULT_COOKIE_DOMAINS.get(plat_key, f".{plat_key}.com")
        with open(cookie_file, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                # Clean up cookie objects for Playwright compatibility
                cleaned = []
                for c in data:
                    item = {
                        "name": c.get("name"),
                        "value": c.get("value"),
                        "domain": c.get("domain") or default_domain,
                        "path": c.get("path", "/")
                    }
                    if "secure" in c:
                        item["secure"] = bool(c["secure"])
                    if "httpOnly" in c:
                        item["httpOnly"] = bool(c["httpOnly"])
                    if "sameSite" in c and c["sameSite"] in ["Strict", "Lax", "None"]:
                        item["sameSite"] = c["sameSite"]
                    cleaned.append(item)
                return cleaned
    except Exception as e:
        print(f"[PLAYWRIGHT WARNING] Failed to parse cookies file '{cookie_file}': {e}")
    return []

async def human_scroll(page: Page, scroll_steps: int = 4, min_delay: float = 1.5, max_delay: float = 3.5):
    """
    Simulates human-like incremental scrolling with jittered pauses.
    """
    for _ in range(scroll_steps):
        # Random scroll distance between 350 and 750 pixels
        scroll_px = random.randint(350, 750)
        await page.mouse.wheel(0, scroll_px)
        await asyncio.sleep(random.uniform(min_delay, max_delay))

async def human_delay(min_sec: float = 3.0, max_sec: float = 7.0):
    """
    Polite scraping wait to avoid rate limits and anti-bot heuristic triggers.
    """
    sleep_time = random.uniform(min_sec, max_sec)
    await asyncio.sleep(sleep_time)

async def init_stealth_page(
    context: BrowserContext,
    cookies: Optional[List[Dict[str, Any]]] = None
) -> Page:
    """
    Creates a new page with stealth applied and cookies injected.
    """
    if cookies:
        try:
            await context.add_cookies(cookies)
        except Exception as e:
            print(f"[PLAYWRIGHT WARNING] Could not inject some cookies: {e}")

    page = await context.new_page()
    await Stealth().apply_stealth_async(page)
    return page

def run_async_on_windows(coro):
    """
    Safely executes an async coroutine on Windows worker threads (e.g. Streamlit)
    using ProactorEventLoop to avoid NotImplementedError on subprocess execution.
    """
    import sys
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        loop = asyncio.ProactorEventLoop()
        asyncio.set_event_loop(loop)
    else:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            loop.close()
        except Exception:
            pass


async def _interactive_platform_login_async(
    platform: str,
    login_url: str,
    session_cookie_names: List[str],
    login_url_marker: str,
    timeout_sec: int = 180
) -> Dict[str, Any]:
    """
    Opens a visible Chromium window to the target platform login page so the user can authenticate once.
    Saves storage_state and cookies automatically once a session cookie is present.
    """
    plat = platform.lower().strip()
    COOKIES_DIR.mkdir(parents=True, exist_ok=True)
    state_path = COOKIES_DIR / f"{plat}_state.json"
    cookies_path = COOKIES_DIR / f"{plat}_cookies.json"

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=False,
            args=["--disable-blink-features=AutomationControlled", "--disable-infobars"]
        )
        context = await browser.new_context(
            viewport={"width": 1280, "height": 820},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            locale="id-ID"
        )
        page = await init_stealth_page(context, cookies=None)
        await page.goto(login_url, wait_until="domcontentloaded", timeout=35000)

        deadline = asyncio.get_event_loop().time() + timeout_sec
        logged_in = False
        while asyncio.get_event_loop().time() < deadline:
            if page.is_closed():
                break
            try:
                cookies = await context.cookies()
                has_session = any(
                    c.get("name") in session_cookie_names and c.get("value")
                    for c in cookies
                )
                if has_session and login_url_marker not in page.url.lower():
                    await asyncio.sleep(2.0)
                    await context.storage_state(path=str(state_path))
                    with open(cookies_path, "w", encoding="utf-8") as f:
                        json.dump(cookies, f, indent=2)
                    logged_in = True
                    break
            except Exception:
                break
            await asyncio.sleep(1.5)

        try:
            await browser.close()
        except Exception:
            pass

        _label_map = {
            "instagram": "Instagram",
            "tiktok": "TikTok",
            "facebook": "Facebook",
            "x": "X (Twitter)",
            "threads": "Threads",
            "linkedin": "LinkedIn",
            "shopee": "Shopee",
        }
        label = _label_map.get(plat, plat.capitalize())
        return {
            "success": logged_in,
            "state_path": str(state_path) if logged_in else None,
            "cookies_path": str(cookies_path) if logged_in else None,
            "message": f"Login {label} berhasil! Sesi tersimpan." if logged_in else "Login dibatalkan atau timeout sebelum selesai."
        }


def launch_instagram_login_sync(timeout_sec: int = 180) -> Dict[str, Any]:
    """Synchronous wrapper to run interactive Instagram browser login from Streamlit."""
    return run_async_on_windows(_interactive_platform_login_async(
        platform="instagram",
        login_url="https://www.instagram.com/accounts/login/",
        session_cookie_names=["sessionid"],
        login_url_marker="accounts/login",
        timeout_sec=timeout_sec
    ))


def launch_tiktok_login_sync(timeout_sec: int = 180) -> Dict[str, Any]:
    """Synchronous wrapper to run interactive TikTok browser login from Streamlit."""
    return run_async_on_windows(_interactive_platform_login_async(
        platform="tiktok",
        login_url="https://www.tiktok.com/login",
        session_cookie_names=["sessionid", "sessionid_ss", "sid_tt"],
        login_url_marker="/login",
        timeout_sec=timeout_sec
    ))


def launch_facebook_login_sync(timeout_sec: int = 180) -> Dict[str, Any]:
    """Synchronous wrapper to run interactive Facebook browser login from Streamlit."""
    return run_async_on_windows(_interactive_platform_login_async(
        platform="facebook",
        login_url="https://www.facebook.com/login",
        session_cookie_names=["c_user", "xs"],
        login_url_marker="/login",
        timeout_sec=timeout_sec
    ))


def launch_x_login_sync(timeout_sec: int = 180) -> Dict[str, Any]:
    """Synchronous wrapper to run interactive X (Twitter) browser login from Streamlit."""
    return run_async_on_windows(_interactive_platform_login_async(
        platform="x",
        login_url="https://x.com/i/flow/login",
        session_cookie_names=["auth_token", "ct0"],
        login_url_marker="/i/flow/login",
        timeout_sec=timeout_sec
    ))


def launch_threads_login_sync(timeout_sec: int = 180) -> Dict[str, Any]:
    """Synchronous wrapper to run interactive Threads browser login from Streamlit."""
    return run_async_on_windows(_interactive_platform_login_async(
        platform="threads",
        login_url="https://www.threads.net/login",
        session_cookie_names=["sessionid", "ds_user_id"],
        login_url_marker="/login",
        timeout_sec=timeout_sec
    ))


def launch_linkedin_login_sync(timeout_sec: int = 180) -> Dict[str, Any]:
    """Synchronous wrapper to run interactive LinkedIn browser login from Streamlit."""
    return run_async_on_windows(_interactive_platform_login_async(
        platform="linkedin",
        login_url="https://www.linkedin.com/login",
        session_cookie_names=["li_at"],
        login_url_marker="/login",
        timeout_sec=timeout_sec
    ))


def launch_shopee_login_sync(timeout_sec: int = 180) -> Dict[str, Any]:
    """Synchronous wrapper to run interactive Shopee browser login from Streamlit."""
    return run_async_on_windows(_interactive_platform_login_async(
        platform="shopee",
        login_url="https://shopee.co.id/buyer/login",
        session_cookie_names=["SPC_EC", "SPC_U", "SPC_ST"],
        login_url_marker="/buyer/login",
        timeout_sec=timeout_sec
    ))


