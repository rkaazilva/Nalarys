"""
Optional Session & Proxy Rotation Pool for Multi-Concurrency Scraping.
Supports:
- Thread-safe round-robin slot selection across optional cookies / storage_state files & proxy URLs
- Exponential cooldown on rate_limited / captcha_required / login_required
- Automatic zero-config fallback (single public slot with proxy_url=None) when nothing is configured
"""

import os
import json
import time
import threading
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.config import BASE_DIR, PROXY_URL, PROXY_URLS, SESSION_POOL_DIR

DEFAULT_COOKIES_DIR = BASE_DIR.parent / "config" / "cookies"
# Note: src/config.py sets BASE_DIR = Path(__file__).resolve().parent.parent (which IS project root)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_DEFAULT_COOKIES_DIR = _PROJECT_ROOT / "config" / "cookies"


def playwright_proxy_dict(proxy_url: Optional[str]) -> Optional[Dict[str, str]]:
    """
    Converts a proxy URL (e.g. http://user:pass@host:port or socks5://host:port)
    into Playwright's `proxy` launch dictionary: {"server": ..., "username": ..., "password": ...}.
    Returns None when proxy_url is empty/None.
    """
    raw = (proxy_url or "").strip()
    if not raw:
        return None
    normalized = raw if "://" in raw else f"http://{raw}"
    parsed = urllib.parse.urlparse(normalized)
    if not parsed.hostname:
        return {"server": raw}
    port_part = f":{parsed.port}" if parsed.port else ""
    server = f"{parsed.scheme}://{parsed.hostname}{port_part}"
    result: Dict[str, str] = {"server": server}
    if parsed.username is not None:
        result["username"] = urllib.parse.unquote(parsed.username)
    if parsed.password is not None:
        result["password"] = urllib.parse.unquote(parsed.password)
    return result


@dataclass
class SessionSlot:
    slot_id: str
    platform: str
    cookies_path: Optional[Path] = None
    state_path: Optional[Path] = None
    proxy_url: Optional[str] = None
    cooldown_until: float = 0.0
    fail_streak: int = 0
    last_status: str = "ok"

    def is_available(self, now: Optional[float] = None) -> bool:
        ts = time.time() if now is None else now
        return self.cooldown_until <= ts


def _parse_proxy_urls(proxy_urls: Optional[List[str]] = None) -> List[str]:
    if proxy_urls is not None:
        raw_items = proxy_urls
    else:
        env_multi = os.getenv("PROXY_URLS", PROXY_URLS) or ""
        env_single = os.getenv("PROXY_URL", PROXY_URL) or ""
        raw_items = []
        for chunk in env_multi.replace(";", ",").split(","):
            if chunk.strip():
                raw_items.append(chunk.strip())
        if env_single.strip():
            raw_items.append(env_single.strip())

    deduped: List[str] = []
    seen = set()
    for item in raw_items:
        val = (item or "").strip()
        if val and val not in seen:
            seen.add(val)
            deduped.append(val)
    return deduped


def _classify_json_session_file(path: Path) -> str:
    """Returns 'state' if file looks like Playwright storage_state, else 'cookies'."""
    name_low = path.name.lower()
    if "state" in name_low:
        return "state"
    if "cookie" in name_low:
        return "cookies"
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and ("cookies" in data or "origins" in data):
            return "state"
    except Exception:
        pass
    return "cookies"


class SessionProxyPool:
    """Thread-safe pool rotating optional session files and proxy URLs per platform."""

    _COOLDOWN_STATUSES = {
        "rate_limited",
        "captcha_required",
        "captcha_blocked",
        "login_required",
        "blocked",
    }

    def __init__(
        self,
        proxy_urls: Optional[List[str]] = None,
        cookies_dir: Optional[Path] = None,
        pool_dir: Optional[Path] = None,
        cooldown_base_sec: float = 120.0,
        max_cooldown_sec: float = 1800.0,
    ):
        self._explicit_proxies = proxy_urls
        self.cookies_dir = Path(cookies_dir) if cookies_dir else _DEFAULT_COOKIES_DIR
        self.pool_dir = Path(pool_dir) if pool_dir else Path(os.getenv("SESSION_POOL_DIR", str(SESSION_POOL_DIR)))
        self.cooldown_base_sec = max(1.0, float(cooldown_base_sec))
        self.max_cooldown_sec = max(self.cooldown_base_sec, float(max_cooldown_sec))

        self._lock = threading.Lock()
        self._slots_by_platform: Dict[str, List[SessionSlot]] = {}
        self._rr_index: Dict[str, int] = {}

    def _discover_proxies(self) -> List[str]:
        return _parse_proxy_urls(self._explicit_proxies)

    def _discover_sessions(self, platform: str) -> List[Tuple[Optional[Path], Optional[Path]]]:
        plat = (platform or "instagram").strip().lower()
        sessions: List[Tuple[Optional[Path], Optional[Path]]] = []
        seen_paths = set()

        primary_state = self.cookies_dir / f"{plat}_state.json"
        primary_cookies = self.cookies_dir / f"{plat}_cookies.json"
        if primary_state.is_file() or primary_cookies.is_file():
            sp = primary_state if primary_state.is_file() else None
            cp = primary_cookies if primary_cookies.is_file() else None
            sessions.append((sp, cp))
            if sp:
                seen_paths.add(sp.resolve())
            if cp:
                seen_paths.add(cp.resolve())

        if self.cookies_dir.is_dir():
            extra_states = sorted(self.cookies_dir.glob(f"{plat}_state*.json"))
            extra_cookies = sorted(self.cookies_dir.glob(f"{plat}_cookies*.json"))
            for p in extra_states:
                rp = p.resolve()
                if rp not in seen_paths and p.is_file():
                    seen_paths.add(rp)
                    sessions.append((p, None))
            for p in extra_cookies:
                rp = p.resolve()
                if rp not in seen_paths and p.is_file():
                    seen_paths.add(rp)
                    sessions.append((None, p))

        plat_pool_dir = self.pool_dir / plat
        if plat_pool_dir.is_dir():
            for p in sorted(plat_pool_dir.glob("*.json")):
                rp = p.resolve()
                if rp in seen_paths or not p.is_file():
                    continue
                seen_paths.add(rp)
                kind = _classify_json_session_file(p)
                if kind == "state":
                    sessions.append((p, None))
                else:
                    sessions.append((None, p))

        return sessions

    def _build_slots_for_platform(self, platform: str) -> List[SessionSlot]:
        plat = (platform or "instagram").strip().lower()
        proxies = self._discover_proxies()
        sessions = self._discover_sessions(plat)

        if not sessions and not proxies:
            return [
                SessionSlot(
                    slot_id=f"{plat}:public:0",
                    platform=plat,
                    cookies_path=None,
                    state_path=None,
                    proxy_url=None,
                )
            ]

        if not sessions:
            sessions = [(None, None)]
        if not proxies:
            proxy_list: List[Optional[str]] = [None]
        else:
            proxy_list = list(proxies)

        slot_count = max(len(sessions), len(proxy_list))
        slots: List[SessionSlot] = []
        for idx in range(slot_count):
            state_p, cookie_p = sessions[idx % len(sessions)]
            px = proxy_list[idx % len(proxy_list)]
            slots.append(
                SessionSlot(
                    slot_id=f"{plat}:slot:{idx}",
                    platform=plat,
                    cookies_path=cookie_p,
                    state_path=state_p,
                    proxy_url=px,
                )
            )
        return slots

    def _ensure_platform_slots_locked(self, platform: str) -> List[SessionSlot]:
        plat = (platform or "instagram").strip().lower()
        if plat not in self._slots_by_platform:
            self._slots_by_platform[plat] = self._build_slots_for_platform(plat)
            self._rr_index.setdefault(plat, 0)
        return self._slots_by_platform[plat]

    def reload(self, platform: Optional[str] = None) -> None:
        with self._lock:
            if platform:
                plat = platform.strip().lower()
                self._slots_by_platform[plat] = self._build_slots_for_platform(plat)
                self._rr_index[plat] = 0
            else:
                self._slots_by_platform.clear()
                self._rr_index.clear()

    def has_configured_resources(self, platform: Optional[str] = None) -> bool:
        """Returns True if any proxy or session file exists for the platform."""
        if self._discover_proxies():
            return True
        if platform:
            return len(self._discover_sessions(platform)) > 0
        return False

    def acquire_slot(self, platform: str) -> SessionSlot:
        plat = (platform or "instagram").strip().lower()
        with self._lock:
            slots = self._ensure_platform_slots_locked(plat)
            now = time.time()
            n = len(slots)
            start_idx = self._rr_index.get(plat, 0) % n

            for offset in range(n):
                idx = (start_idx + offset) % n
                candidate = slots[idx]
                if candidate.is_available(now):
                    self._rr_index[plat] = (idx + 1) % n
                    return candidate

            # All slots currently in cooldown: pick the one expiring soonest
            best_idx = min(range(n), key=lambda i: slots[i].cooldown_until)
            self._rr_index[plat] = (best_idx + 1) % n
            return slots[best_idx]

    def report_slot_result(self, slot: Optional[SessionSlot], status: str) -> None:
        if slot is None:
            return
        st = (status or "ok").strip().lower()
        with self._lock:
            slot.last_status = st
            if st == "ok":
                slot.fail_streak = 0
                slot.cooldown_until = 0.0
            elif st in self._COOLDOWN_STATUSES:
                slot.fail_streak = int(slot.fail_streak or 0) + 1
                cooldown = min(
                    self.max_cooldown_sec,
                    self.cooldown_base_sec * (2 ** (slot.fail_streak - 1)),
                )
                slot.cooldown_until = time.time() + cooldown

    def get_pool_summary(self, platform: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            proxies_count = len(self._discover_proxies())
            if platform:
                plats = [platform.strip().lower()]
            else:
                plats = sorted(
                    set(self._slots_by_platform.keys())
                    | {"instagram", "tiktok"}
                )

            per_platform: Dict[str, Dict[str, Any]] = {}
            total_slots = 0
            total_active = 0
            total_cooled = 0
            total_sessions = 0

            for plat in plats:
                slots = self._ensure_platform_slots_locked(plat)
                active = sum(1 for s in slots if s.is_available(now))
                cooled = len(slots) - active
                sess_cnt = len(self._discover_sessions(plat))
                per_platform[plat] = {
                    "total_slots": len(slots),
                    "active_slots": active,
                    "cooled_down_slots": cooled,
                    "sessions_count": sess_cnt,
                    "proxies_count": proxies_count,
                }
                total_slots += len(slots)
                total_active += active
                total_cooled += cooled
                total_sessions += sess_cnt

            return {
                "total_slots": total_slots,
                "active_slots": total_active,
                "cooled_down_slots": total_cooled,
                "sessions_count": total_sessions,
                "proxies_count": proxies_count,
                "platforms": per_platform,
            }


_DEFAULT_POOL_LOCK = threading.Lock()
_DEFAULT_POOL: Optional[SessionProxyPool] = None


def get_default_session_pool() -> SessionProxyPool:
    global _DEFAULT_POOL
    with _DEFAULT_POOL_LOCK:
        if _DEFAULT_POOL is None:
            _DEFAULT_POOL = SessionProxyPool()
        return _DEFAULT_POOL


def reset_default_session_pool() -> None:
    global _DEFAULT_POOL
    with _DEFAULT_POOL_LOCK:
        _DEFAULT_POOL = None
