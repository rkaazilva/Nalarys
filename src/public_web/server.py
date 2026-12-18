"""
Standalone FastAPI Server for Public Viral Audit & Social MBTI DNA Campaign.
Completely isolated from client analytics workspaces:
- Serves mobile-first web UI at GET /
- Executes Hybrid Fast Light-Scan via bounded ThreadPoolExecutor queue + single-flight coalescing
  and Session/Proxy Pool rotation at POST /api/scan, POST /api/scan/async, GET /api/scan/status/{job_id}
- Exposes queue & pool telemetry at GET /api/queue/stats
- Captures commercial leads into DB (`public_leads`) + returns pre-filled WhatsApp URL at POST /api/leads
"""

import sys
import io
import re
import time
import uuid
import inspect
import asyncio
import datetime
import threading
import urllib.parse
import concurrent.futures
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from PIL import Image
from sqlalchemy import func

BASE_DIR = Path(__file__).resolve().parent.parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from src.config import (
    PUBLIC_WHATSAPP_NUMBER,
    PUBLIC_CACHE_TTL_HOURS,
    PUBLIC_SCAN_WORKERS,
    PUBLIC_SCAN_QUEUE_MAXSIZE,
    PUBLIC_SCAN_JOB_TIMEOUT_SEC,
    PUBLIC_RATE_LIMIT_MAX_SCANS,
)
from src.database.connection import init_db, get_db
from src.database.models import PublicAuditCache, PublicLead
from src.engine.public_persona import run_public_light_scan
from src.engine.logo_utils import get_default_nalarys_logo_bytes
from src.ingestion.oa_manager import normalize_oa_content
from src.ingestion.session_pool import get_default_session_pool


STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML_PATH = STATIC_DIR / "index.html"

# Guard burst abuse from single IP on live (uncached) scans
_RATE_LOCK = threading.Lock()
_IP_SCAN_TIMESTAMPS: Dict[str, List[float]] = {}
_RATE_WINDOW_SEC = 600
_RATE_MAX_LIVE_SCANS = PUBLIC_RATE_LIMIT_MAX_SCANS


class QueueFullError(Exception):
    """Raised when the bounded scan queue reaches PUBLIC_SCAN_QUEUE_MAXSIZE."""


class ScanQueueManager:
    """
    Bounded concurrent worker queue with lazy ThreadPoolExecutor initialization,
    single-flight coalescing for identical (platform, username, force_refresh=False),
    and async job status tracking.
    """

    def __init__(
        self,
        max_workers: int = PUBLIC_SCAN_WORKERS,
        max_queue_size: int = PUBLIC_SCAN_QUEUE_MAXSIZE,
        job_timeout_sec: float = PUBLIC_SCAN_JOB_TIMEOUT_SEC,
        max_job_history: int = 500,
    ):
        self.max_workers = max(1, int(max_workers))
        self.max_queue_size = max(1, int(max_queue_size))
        self.job_timeout_sec = max(0.05, float(job_timeout_sec))
        self.max_job_history = max(50, int(max_job_history))

        self._lock = threading.Lock()
        self._executor: Optional[concurrent.futures.ThreadPoolExecutor] = None
        self._inflight: Dict[Tuple[str, str, bool], Tuple[str, concurrent.futures.Future]] = {}
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._pending_count = 0

    def _ensure_executor_locked(self) -> concurrent.futures.ThreadPoolExecutor:
        if self._executor is None:
            self._executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=self.max_workers,
                thread_name_prefix="public-scan-worker",
            )
        return self._executor

    def ensure_started(self) -> None:
        with self._lock:
            self._ensure_executor_locked()

    def shutdown(self, wait: bool = False) -> None:
        with self._lock:
            ex = self._executor
            self._executor = None
        if ex is not None:
            ex.shutdown(wait=wait)

    def reconfigure(
        self,
        max_workers: Optional[int] = None,
        max_queue_size: Optional[int] = None,
        job_timeout_sec: Optional[float] = None,
    ) -> None:
        with self._lock:
            old_ex = self._executor
            self._executor = None
            if max_workers is not None:
                self.max_workers = max(1, int(max_workers))
            if max_queue_size is not None:
                self.max_queue_size = max(1, int(max_queue_size))
            if job_timeout_sec is not None:
                self.job_timeout_sec = max(0.05, float(job_timeout_sec))
            self._inflight.clear()
            self._jobs.clear()
            self._pending_count = 0
        if old_ex is not None:
            old_ex.shutdown(wait=False)

    def _prune_jobs_locked(self) -> None:
        if len(self._jobs) <= self.max_job_history:
            return
        completed_ids = [
            jid for jid, info in self._jobs.items()
            if info.get("status") in ("completed", "failed")
        ]
        excess = len(self._jobs) - self.max_job_history
        for jid in completed_ids[:excess]:
            self._jobs.pop(jid, None)

    def has_inflight(self, platform: str, clean_user: str, force_refresh: bool) -> bool:
        if force_refresh:
            return False
        key = (platform, clean_user, False)
        with self._lock:
            entry = self._inflight.get(key)
            return entry is not None and not entry[1].done()

    def record_immediate_job(
        self,
        platform: str,
        clean_user: str,
        result: Dict[str, Any],
    ) -> str:
        job_id = uuid.uuid4().hex
        now_iso = datetime.datetime.utcnow().isoformat()
        with self._lock:
            self._jobs[job_id] = {
                "job_id": job_id,
                "platform": platform,
                "username": clean_user,
                "status": "completed" if result.get("ok") else "failed",
                "created_at": now_iso,
                "finished_at": now_iso,
                "result": result,
            }
            self._prune_jobs_locked()
        return job_id

    def submit_scan(
        self,
        platform: str,
        clean_user: str,
        raw_username: str,
        force_refresh: bool = False,
        use_ai: bool = True,
    ) -> Tuple[str, concurrent.futures.Future, bool]:
        """
        Submits a scan job or coalesces onto an existing in-flight future for the same
        (platform, clean_user, force_refresh=False).
        Returns (job_id, future, coalesced).
        Raises QueueFullError when bounded queue is saturated.
        """
        coalesce_key = (platform, clean_user, False)
        with self._lock:
            if not force_refresh and coalesce_key in self._inflight:
                existing_id, existing_fut = self._inflight[coalesce_key]
                if not existing_fut.done():
                    return existing_id, existing_fut, True

            if self._pending_count >= self.max_queue_size:
                raise QueueFullError("Antrean scan sedang penuh.")

            executor = self._ensure_executor_locked()
            job_id = uuid.uuid4().hex
            now_iso = datetime.datetime.utcnow().isoformat()
            self._pending_count += 1
            self._jobs[job_id] = {
                "job_id": job_id,
                "platform": platform,
                "username": clean_user,
                "status": "queued",
                "created_at": now_iso,
                "finished_at": None,
                "result": None,
            }
            self._prune_jobs_locked()

            def _runner() -> Dict[str, Any]:
                with self._lock:
                    if job_id in self._jobs:
                        self._jobs[job_id]["status"] = "running"

                pool = get_default_session_pool()
                slot = pool.acquire_slot(platform)
                res: Dict[str, Any] = {
                    "ok": False,
                    "error_code": "internal_error",
                    "message": "Terjadi kesalahan internal saat memproses audit.",
                }
                try:
                    with get_db() as db:
                        scan_fn = run_public_light_scan
                        try:
                            sig = inspect.signature(scan_fn)
                            accepts_slot = "session_slot" in sig.parameters or any(
                                p.kind == inspect.Parameter.VAR_KEYWORD
                                for p in sig.parameters.values()
                            )
                        except Exception:
                            accepts_slot = False

                        if accepts_slot:
                            res = scan_fn(
                                db=db,
                                platform=platform,
                                raw_username=raw_username,
                                force_refresh=force_refresh,
                                use_ai=use_ai,
                                session_slot=slot,
                                proxy_url=slot.proxy_url,
                                cookies_path=slot.cookies_path,
                                state_path=slot.state_path,
                            )
                        else:
                            res = scan_fn(
                                db=db,
                                platform=platform,
                                raw_username=raw_username,
                                force_refresh=force_refresh,
                                use_ai=use_ai,
                            )

                    slot_status = "ok" if res.get("ok") else (res.get("error_code") or "error")
                    pool.report_slot_result(slot, slot_status)
                    return res
                except Exception as exc:
                    pool.report_slot_result(slot, "error")
                    res = {
                        "ok": False,
                        "error_code": "scan_error",
                        "message": f"Gagal memproses audit akun: {exc}",
                    }
                    return res
                finally:
                    done_iso = datetime.datetime.utcnow().isoformat()
                    with self._lock:
                        self._pending_count = max(0, self._pending_count - 1)
                        if not force_refresh:
                            cur = self._inflight.get(coalesce_key)
                            if cur is not None and cur[0] == job_id:
                                self._inflight.pop(coalesce_key, None)
                        if job_id in self._jobs:
                            self._jobs[job_id]["status"] = "completed" if res.get("ok") else "failed"
                            self._jobs[job_id]["finished_at"] = done_iso
                            self._jobs[job_id]["result"] = res

            fut = executor.submit(_runner)
            if not force_refresh:
                self._inflight[coalesce_key] = (job_id, fut)
            return job_id, fut, False

    def get_job_status(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            info = self._jobs.get(job_id)
            return dict(info) if info is not None else None

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            inflight_cnt = sum(1 for _, f in self._inflight.values() if not f.done())
            queued_cnt = self._pending_count
            return {
                "workers": self.max_workers,
                "queued": queued_cnt,
                "inflight": inflight_cnt,
                "max_queue": self.max_queue_size,
                "pool_summary": get_default_session_pool().get_pool_summary(),
            }


_QUEUE_MANAGER = ScanQueueManager()
_INFLIGHT_JOBS = _QUEUE_MANAGER._inflight


def get_scan_queue_manager() -> ScanQueueManager:
    return _QUEUE_MANAGER


class ScanRequest(BaseModel):
    platform: Literal["instagram", "tiktok"] = "instagram"
    username: str = Field(..., min_length=1, max_length=200)
    force_refresh: bool = False


class LeadRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    contact_wa: str = Field(..., min_length=5, max_length=60)
    brand_or_account: Optional[str] = Field(default="", max_length=150)
    platform: str = Field(default="instagram", max_length=30)
    scanned_username: Optional[str] = Field(default="", max_length=150)
    package_interest: str = Field(default="Beli Laporan Brand Lengkap", max_length=120)
    notes: Optional[str] = Field(default="", max_length=1000)


def _normalize_wa_digits(raw_wa: str) -> str:
    digits = re.sub(r"\D", "", raw_wa or "")
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    return digits


def _build_whatsapp_redirect_url(lead: LeadRequest) -> str:
    target_acc = (lead.scanned_username or lead.brand_or_account or "-").strip().lstrip("@")
    plat_lbl = (lead.platform or "Instagram").capitalize()
    msg = (
        f"Halo tim Nalarys! Saya {lead.name.strip()} "
        f"({lead.brand_or_account or '@' + target_acc}).\n"
        f"Saya baru cek Audit & Social MBTI DNA untuk akun @{target_acc} ({plat_lbl}) "
        f"dan tertarik untuk: *{lead.package_interest}*.\n"
        + (f"Catatan: {lead.notes.strip()}\n" if (lead.notes or "").strip() else "")
        + f"WA saya: {lead.contact_wa.strip()}"
    )
    encoded = urllib.parse.quote(msg)
    wa_dest = _normalize_wa_digits(PUBLIC_WHATSAPP_NUMBER)
    if wa_dest:
        return f"https://wa.me/{wa_dest}?text={encoded}"
    return f"https://wa.me/?text={encoded}"


def _check_and_record_ip_rate(client_ip: str) -> bool:
    """Returns True if allowed within sliding 10-minute window, False if rate-limited."""
    now = time.time()
    with _RATE_LOCK:
        stamps = [t for t in _IP_SCAN_TIMESTAMPS.get(client_ip, []) if now - t <= _RATE_WINDOW_SEC]
        if len(stamps) >= _RATE_MAX_LIVE_SCANS:
            _IP_SCAN_TIMESTAMPS[client_ip] = stamps
            return False
        stamps.append(now)
        _IP_SCAN_TIMESTAMPS[client_ip] = stamps
        return True


def _normalize_scan_input(platform: str, raw_username: str) -> Tuple[str, str]:
    plat = (platform or "instagram").strip().lower()
    clean_user, _ = normalize_oa_content("account", raw_username, plat)
    clean_user = (clean_user or "").strip().lstrip("@").lower()
    return plat, clean_user


def _check_cache_fast(platform: str, raw_username: str) -> Optional[Dict[str, Any]]:
    """
    Fast 24h DB cache lookup executed BEFORE acquiring worker slots or IP rate limits.
    Resolves get_db from this module so tests patching src.public_web.server.get_db work seamlessly.
    """
    plat, clean_user = _normalize_scan_input(platform, raw_username)
    if plat not in ("instagram", "tiktok") or not clean_user or " " in clean_user:
        return None

    ttl_cutoff = datetime.datetime.utcnow() - datetime.timedelta(hours=max(1, PUBLIC_CACHE_TTL_HOURS))
    with get_db() as db:
        cached_row = (
            db.query(PublicAuditCache)
            .filter(
                PublicAuditCache.platform == plat,
                PublicAuditCache.username == clean_user,
                PublicAuditCache.scanned_at >= ttl_cutoff,
            )
            .order_by(PublicAuditCache.scanned_at.desc())
            .first()
        )
        if cached_row and isinstance(cached_row.payload_json, dict):
            payload_copy = cached_row.payload_json
            scanned_iso = cached_row.scanned_at.isoformat() if cached_row.scanned_at else None
            try:
                db.query(PublicAuditCache).filter(PublicAuditCache.id == cached_row.id).update(
                    {PublicAuditCache.hit_count: func.coalesce(PublicAuditCache.hit_count, 0) + 1},
                    synchronize_session=False,
                )
                db.commit()
            except Exception:
                db.rollback()
            return {
                "ok": True,
                "cached": True,
                "scanned_at": scanned_iso,
                "data": payload_copy,
            }
    return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    _QUEUE_MANAGER.ensure_started()
    try:
        yield
    finally:
        _QUEUE_MANAGER.shutdown(wait=False)


app = FastAPI(
    title="Nalarys — Audit Akun & Social MBTI DNA",
    version="1.1.0",
    lifespan=lifespan,
)


@app.get("/", include_in_schema=False)
def serve_home():
    if not INDEX_HTML_PATH.is_file():
        raise HTTPException(status_code=404, detail="Halaman frontend belum tersedia.")
    return FileResponse(
        str(INDEX_HTML_PATH),
        media_type="text/html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/robots.txt", include_in_schema=False)
def serve_robots_txt():
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n\n"
        "Sitemap: https://nalarys.web.id/sitemap.xml\n"
    )
    return Response(content=body, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/sitemap.xml", include_in_schema=False)
def serve_sitemap_xml():
    today_iso = datetime.date.today().isoformat()
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        "  <url>\n"
        "    <loc>https://nalarys.web.id/</loc>\n"
        f"    <lastmod>{today_iso}</lastmod>\n"
        "    <changefreq>weekly</changefreq>\n"
        "    <priority>1.0</priority>\n"
        "  </url>\n"
        "</urlset>\n"
    )
    return Response(content=xml, media_type="application/xml; charset=utf-8", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/asset/1.png", include_in_schema=False)
@app.get("/favicon.ico", include_in_schema=False)
def serve_logo_mark():
    data = get_default_nalarys_logo_bytes("mark", max_dim=(256, 256))
    if not data:
        fallback_path = BASE_DIR / "asset" / "1.png"
        if fallback_path.is_file():
            return FileResponse(str(fallback_path), media_type="image/png")
        raise HTTPException(status_code=404, detail="Logo mark belum tersedia.")
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/asset/2.png", include_in_schema=False)
def serve_logo_wordmark():
    data = get_default_nalarys_logo_bytes("wordmark", max_dim=(640, 220))
    if not data:
        fallback_path = BASE_DIR / "asset" / "2.png"
        if fallback_path.is_file():
            return FileResponse(str(fallback_path), media_type="image/png")
        raise HTTPException(status_code=404, detail="Logo wordmark belum tersedia.")
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


_HERO_3D_LAYER_BOXES: Dict[str, Tuple[int, int, int, int]] = {
    "chat": (0, 0, 460, 330),
    "trend": (520, 0, 1050, 420),
    "thumb": (0, 330, 420, 680),
    "at": (0, 680, 360, 1050),
    "love": (380, 550, 820, 980),
}
_HERO_3D_SPLIT_CACHE: Dict[str, Tuple[float, bytes]] = {}


def _get_split_hero_icon_bytes(layer_name: str) -> Optional[bytes]:
    box = _HERO_3D_LAYER_BOXES.get(layer_name)
    if not box:
        return None
    src_path = BASE_DIR / "asset" / "Desain tanpa judul (1)" / "6.png"
    if not src_path.is_file():
        return None
    mtime = src_path.stat().st_mtime
    cached = _HERO_3D_SPLIT_CACHE.get(layer_name)
    if cached and cached[0] == mtime:
        return cached[1]
    with Image.open(src_path) as im:
        rgba = im.convert("RGBA") if im.mode != "RGBA" else im.copy()
    canvas = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    crop_part = rgba.crop(box)
    canvas.paste(crop_part, (box[0], box[1]))
    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    raw_bytes = buf.getvalue()
    _HERO_3D_SPLIT_CACHE[layer_name] = (mtime, raw_bytes)
    return raw_bytes


@app.get("/asset/3d/{layer_name}.png", include_in_schema=False)
def serve_hero_3d_layer(layer_name: str):
    if layer_name == "phone":
        phone_path = BASE_DIR / "asset" / "Desain tanpa judul (1)" / "5.png"
        if not phone_path.is_file():
            raise HTTPException(status_code=404, detail="Aset HP 3D belum tersedia.")
        return FileResponse(str(phone_path), media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})
    if layer_name in _HERO_3D_LAYER_BOXES:
        data = _get_split_hero_icon_bytes(layer_name)
        if not data:
            raise HTTPException(status_code=404, detail="Aset ikon 3D belum tersedia.")
        return Response(content=data, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})
    raise HTTPException(status_code=404, detail="Layer 3D tidak ditemukan.")


_CHANNEL_LOGO_FILES: Dict[str, str] = {
    "gmaps": "7.png",
    "onm": "8.png",
    "threads": "9.png",
    "youtube": "10.png",
    "tiktok": "11.png",
    "facebook": "12.png",
    "linkedin": "13.png",
    "x": "14.png",
    "shopee": "15.png",
    "instagram": "16.png",
}
_CHANNEL_LOGO_CACHE: Dict[str, Tuple[float, bytes]] = {}


def _get_channel_logo_bytes(channel_id: str) -> Optional[bytes]:
    fname = _CHANNEL_LOGO_FILES.get((channel_id or "").lower())
    if not fname:
        return None
    src_path = BASE_DIR / "asset" / "logo medsos" / fname
    if not src_path.is_file():
        return None
    mtime = src_path.stat().st_mtime
    cached = _CHANNEL_LOGO_CACHE.get(channel_id)
    if cached and cached[0] == mtime:
        return cached[1]
    with Image.open(src_path) as im:
        rgba = im.convert("RGBA") if im.mode != "RGBA" else im.copy()
    rgba.thumbnail((128, 128), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    rgba.save(buf, format="PNG", optimize=True)
    raw_bytes = buf.getvalue()
    _CHANNEL_LOGO_CACHE[channel_id] = (mtime, raw_bytes)
    return raw_bytes


@app.get("/asset/channel/{channel_id}.png", include_in_schema=False)
def serve_channel_logo(channel_id: str):
    data = _get_channel_logo_bytes(channel_id)
    if not data:
        raise HTTPException(status_code=404, detail="Logo channel tidak ditemukan.")
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/asset/3d/{layer_idx}.png", include_in_schema=False)
def serve_hero_3d_layer(layer_idx: str):
    if layer_idx not in ("1", "2", "3", "4"):
        raise HTTPException(status_code=404, detail="Layer 3D tidak ditemukan.")
    layer_path = BASE_DIR / "asset" / "Desain tanpa judul (1)" / f"{layer_idx}.png"
    if not layer_path.is_file():
        raise HTTPException(status_code=404, detail="Aset 3D belum tersedia.")
    return FileResponse(str(layer_path), media_type="image/png", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/api/health")
def api_health():
    return {"status": "ok", "service": "nalarys-public-audit"}


@app.get("/api/queue/stats")
def api_queue_stats():
    return _QUEUE_MANAGER.get_stats()


async def _prepare_scan_submission(
    req: ScanRequest,
    request: Request,
    check_cache: bool = True,
) -> Tuple[Optional[JSONResponse], Optional[Tuple[str, concurrent.futures.Future, bool]]]:
    """
    Shared pre-flight for /api/scan and /api/scan/async:
    1. Validate username quickly without wasting worker slots
    2. Check 24h DB cache via thread offload BEFORE IP rate limit or worker queue
    3. Coalesce onto in-flight job if active; otherwise enforce IP rate limit on new live scans
    4. Submit to bounded queue (returns 503 if saturated)
    """
    plat, clean_user = _normalize_scan_input(req.platform, req.username)
    if not clean_user or " " in clean_user:
        return (
            JSONResponse(
                status_code=400,
                content={
                    "ok": False,
                    "error_code": "invalid_username",
                    "message": "Masukkan username yang valid (tanpa spasi), misalnya `majakoffie` atau `@username`.",
                },
            ),
            None,
        )

    if check_cache and not req.force_refresh:
        cached_res = await anyio.to_thread.run_sync(_check_cache_fast, plat, req.username)
        if cached_res is not None:
            return JSONResponse(status_code=200, content=cached_res), None

    client_ip = (request.client.host if request.client else "unknown") or "unknown"
    is_coalesced_candidate = _QUEUE_MANAGER.has_inflight(plat, clean_user, req.force_refresh)
    if not is_coalesced_candidate and not _check_and_record_ip_rate(client_ip):
        return (
            JSONResponse(
                status_code=429,
                content={
                    "ok": False,
                    "error_code": "rate_limited",
                    "message": "Terlalu banyak permintaan audit dalam 10 menit terakhir. Tunggu sebentar sebelum mencoba akun lain.",
                },
            ),
            None,
        )

    try:
        job_id, fut, coalesced = _QUEUE_MANAGER.submit_scan(
            platform=plat,
            clean_user=clean_user,
            raw_username=req.username,
            force_refresh=req.force_refresh,
            use_ai=True,
        )
    except QueueFullError:
        return (
            JSONResponse(
                status_code=503,
                content={
                    "ok": False,
                    "error_code": "busy",
                    "message": "Antrean server sedang ramai menganalisis akun lain. Coba klik ulang dalam beberapa detik.",
                },
            ),
            None,
        )

    return None, (job_id, fut, coalesced)


@app.post("/api/scan")
async def api_scan(req: ScanRequest, request: Request):
    """
    Runs Hybrid Fast Light-Scan on a public Instagram or TikTok account.
    Async handler checks 24h DB cache first, coalesces duplicate in-flight scans,
    and awaits bounded ThreadPoolExecutor workers without blocking AnyIO threads.
    """
    t0 = time.time()
    early_resp, submitted = await _prepare_scan_submission(req, request, check_cache=True)
    if early_resp is not None:
        return early_resp

    job_id, fut, coalesced = submitted  # type: ignore[misc]
    print(
        f"[PUBLIC AUDIT] START {req.platform} @{req.username} force={req.force_refresh} "
        f"job={job_id[:8]} coalesced={coalesced}",
        flush=True,
    )
    try:
        res = await asyncio.wait_for(
            asyncio.shield(asyncio.wrap_future(fut)),
            timeout=_QUEUE_MANAGER.job_timeout_sec,
        )
    except asyncio.TimeoutError:
        return JSONResponse(
            status_code=504,
            content={
                "ok": False,
                "error_code": "timeout",
                "message": "Proses audit melebihi batas waktu tunggu server. Silakan coba lagi sebentar lagi.",
                "job_id": job_id,
            },
        )

    print(
        f"[PUBLIC AUDIT] DONE {req.platform} @{req.username} ok={res.get('ok')} "
        f"cached={res.get('cached')} err={res.get('error_code')} elapsed={time.time()-t0:.1f}s",
        flush=True,
    )
    return JSONResponse(status_code=200 if res.get("ok") else 400, content=res)


@app.post("/api/scan/async")
async def api_scan_async(req: ScanRequest, request: Request):
    """Enqueues a light scan job (or returns cached completion) and responds immediately with HTTP 202."""
    plat, clean_user = _normalize_scan_input(req.platform, req.username)
    if not clean_user or " " in clean_user:
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error_code": "invalid_username",
                "message": "Masukkan username yang valid (tanpa spasi), misalnya `majakoffie` atau `@username`.",
            },
        )

    if not req.force_refresh:
        cached_res = await anyio.to_thread.run_sync(_check_cache_fast, plat, req.username)
        if cached_res is not None:
            job_id = _QUEUE_MANAGER.record_immediate_job(plat, clean_user, cached_res)
            return JSONResponse(
                status_code=202,
                content={
                    "ok": True,
                    "job_id": job_id,
                    "status": "completed",
                    "cached": True,
                    "data": cached_res.get("data"),
                },
            )

    early_resp, submitted = await _prepare_scan_submission(req, request, check_cache=False)
    if early_resp is not None:
        return early_resp

    job_id, fut, coalesced = submitted  # type: ignore[misc]
    job_info = _QUEUE_MANAGER.get_job_status(job_id) or {}
    return JSONResponse(
        status_code=202,
        content={
            "ok": True,
            "job_id": job_id,
            "status": job_info.get("status", "queued"),
            "coalesced": coalesced,
        },
    )


@app.get("/api/scan/status/{job_id}")
def api_scan_status(job_id: str):
    info = _QUEUE_MANAGER.get_job_status(job_id)
    if info is None:
        return JSONResponse(
            status_code=404,
            content={
                "ok": False,
                "error_code": "not_found",
                "message": "Job audit tidak ditemukan.",
            },
        )
    return JSONResponse(status_code=200, content={"ok": True, **info})


@app.post("/api/leads")
def api_create_lead(req: LeadRequest):
    """Persists upgrade/report inquiry into public_leads and returns pre-filled WhatsApp redirect URL."""
    clean_name = req.name.strip()
    clean_wa = req.contact_wa.strip()
    if not clean_name or len(re.sub(r"\D", "", clean_wa)) < 8:
        raise HTTPException(status_code=422, detail="Nama dan nomor WhatsApp aktif wajib diisi dengan benar.")

    with get_db() as db:
        lead = PublicLead(
            name=clean_name,
            contact_wa=clean_wa,
            brand_or_account=(req.brand_or_account or "").strip() or None,
            platform=(req.platform or "instagram").strip().lower(),
            scanned_username=(req.scanned_username or "").strip().lstrip("@") or None,
            package_interest=req.package_interest.strip(),
            notes=(req.notes or "").strip() or None,
            status="NEW",
        )
        db.add(lead)
        db.commit()
        db.refresh(lead)
        lead_id = lead.id

    wa_url = _build_whatsapp_redirect_url(req)
    return {
        "ok": True,
        "lead_id": lead_id,
        "message": "Permintaan berhasil tercatat! Silakan lanjutkan konfirmasi lewat WhatsApp.",
        "whatsapp_url": wa_url,
    }
