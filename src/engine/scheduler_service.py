"""
Background Auto-Scheduler & Watchlist Ingestion Service.
Automatically runs workspace watchlist ingestion, records daily ProfileSnapshots,
computes Reply SLA metrics (unanswered_own_count & avg_reply_hours), and logs runs
in `workspace_schedules` & `scheduler_run_logs` without requiring manual CLI cron execution.
"""

import datetime
import importlib
import inspect
import logging
import threading
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from src.config import SCHEDULER_POLL_SECONDS
from src.database.connection import get_db
from src.database.models import (
    MonitoredObject,
    ProfileSnapshot,
    SchedulerRunLog,
    Workspace,
    WorkspaceSchedule,
)
from src.engine.social_analytics import (
    compute_workspace_analytics,
    sync_monitored_objects_from_posts,
)
from src.engine.digest_alerts import (
    build_weekly_wa_digest,
    detect_viral_and_crisis_alerts,
    dispatch_alert_notification,
)

# Top-level imports (monkeypatch-friendly) with optional discovery for M5 agents
from src.ingestion.agents.ig_agent import InstagramIngestionAgent
from src.ingestion.agents.tiktok_agent import TikTokIngestionAgent
from src.ingestion.agents.youtube_agent import YouTubeIngestionAgent
from src.ingestion.agents.onm_agent import ONMIngestionAgent
from src.ingestion.agents.fb_agent import FacebookIngestionAgent
from src.ingestion.agents.shopee_agent import ShopeeIngestionAgent

try:
    from src.ingestion.agents.x_agent import XIngestionAgent
except ImportError:
    XIngestionAgent = None  # type: ignore[assignment]

try:
    from src.ingestion.agents.threads_agent import ThreadsIngestionAgent
except ImportError:
    ThreadsIngestionAgent = None  # type: ignore[assignment]

try:
    from src.ingestion.agents.linkedin_agent import LinkedInIngestionAgent
except ImportError:
    LinkedInIngestionAgent = None  # type: ignore[assignment]

try:
    from src.ingestion.agents.gmaps_agent import GoogleMapsIngestionAgent
except ImportError:
    GoogleMapsIngestionAgent = None  # type: ignore[assignment]

logger = logging.getLogger("WorkspaceAutoScheduler")

DEFAULT_SCHEDULE_PLATFORMS = ["instagram", "tiktok", "youtube", "onm"]

_WS_LOCKS_GUARD = threading.Lock()
_WS_LOCKS: Dict[str, threading.Lock] = {}

_BG_LOCK = threading.Lock()
_BG_THREAD: Optional[threading.Thread] = None
_BG_STOP_EVENT = threading.Event()


def _get_workspace_lock(workspace_id_str: str) -> threading.Lock:
    with _WS_LOCKS_GUARD:
        lock = _WS_LOCKS.get(workspace_id_str)
        if lock is None:
            lock = threading.Lock()
            _WS_LOCKS[workspace_id_str] = lock
        return lock


@contextmanager
def _session_scope(session_factory=None):
    """Yields a transactional SQLAlchemy Session from either get_db or a custom sessionmaker."""
    if session_factory is None:
        with get_db() as db:
            yield db
        return

    obj = session_factory()
    if hasattr(obj, "__enter__") and hasattr(obj, "__exit__"):
        with obj as db:
            yield db
        return

    session = obj
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def compute_next_run_at(
    now_utc: Optional[datetime.datetime] = None,
    interval_hours: int = 24,
    cron_hour_wib: int = 7,
) -> datetime.datetime:
    """Computes the next UTC run timestamp honoring interval_hours and WIB target hour."""
    ref_utc = now_utc or datetime.datetime.utcnow()
    iv_hours = max(1, int(interval_hours or 24))
    target_hour_wib = int(cron_hour_wib if cron_hour_wib is not None else 7) % 24

    if iv_hours < 24:
        return ref_utc + datetime.timedelta(hours=iv_hours)

    now_wib = ref_utc + datetime.timedelta(hours=7)
    candidate_wib = now_wib.replace(hour=target_hour_wib, minute=0, second=0, microsecond=0)
    if candidate_wib <= now_wib:
        step_days = max(1, iv_hours // 24)
        candidate_wib = candidate_wib + datetime.timedelta(days=step_days)
    return candidate_wib - datetime.timedelta(hours=7)


def get_or_create_schedule(db: Session, workspace_db_id: int) -> WorkspaceSchedule:
    """Fetches or initializes the WorkspaceSchedule row for a workspace."""
    sched = (
        db.query(WorkspaceSchedule)
        .filter(WorkspaceSchedule.workspace_id == workspace_db_id)
        .first()
    )
    if sched is None:
        sched = WorkspaceSchedule(
            workspace_id=workspace_db_id,
            enabled=False,
            interval_hours=24,
            cron_hour_wib=7,
            days_lookback=7,
            max_posts=30,
            quick_comments=False,
            platforms_json=list(DEFAULT_SCHEDULE_PLATFORMS),
            last_status="IDLE",
        )
        db.add(sched)
        db.commit()
        db.refresh(sched)
    return sched


def update_schedule_config(
    db: Session,
    workspace_db_id: int,
    enabled: Optional[bool] = None,
    interval_hours: Optional[int] = None,
    cron_hour_wib: Optional[int] = None,
    days_lookback: Optional[int] = None,
    max_posts: Optional[int] = None,
    quick_comments: Optional[bool] = None,
    platforms: Optional[List[str]] = None,
) -> WorkspaceSchedule:
    """Updates schedule preferences and recomputes next_run_at when enabled."""
    sched = get_or_create_schedule(db, workspace_db_id)
    timing_changed = False

    if enabled is not None:
        sched.enabled = bool(enabled)
        timing_changed = True
    if interval_hours is not None:
        sched.interval_hours = max(1, int(interval_hours))
        timing_changed = True
    if cron_hour_wib is not None:
        sched.cron_hour_wib = max(0, min(23, int(cron_hour_wib)))
        timing_changed = True
    if days_lookback is not None:
        sched.days_lookback = max(1, int(days_lookback))
    if max_posts is not None:
        sched.max_posts = max(1, int(max_posts))
    if quick_comments is not None:
        sched.quick_comments = bool(quick_comments)
    if platforms is not None:
        cleaned_plats = [str(p).strip().lower() for p in platforms if str(p).strip()]
        sched.platforms_json = cleaned_plats or list(DEFAULT_SCHEDULE_PLATFORMS)

    now_utc = datetime.datetime.utcnow()
    if sched.enabled:
        if sched.next_run_at is None or timing_changed:
            sched.next_run_at = compute_next_run_at(
                now_utc=now_utc,
                interval_hours=sched.interval_hours,
                cron_hour_wib=sched.cron_hour_wib,
            )
    else:
        sched.next_run_at = None

    sched.updated_at = now_utc
    db.commit()
    db.refresh(sched)
    return sched


def list_run_logs(db: Session, workspace_db_id: int, limit: int = 20) -> List[SchedulerRunLog]:
    """Lists recent scheduler execution logs for a workspace."""
    return (
        db.query(SchedulerRunLog)
        .filter(SchedulerRunLog.workspace_id == workspace_db_id)
        .order_by(SchedulerRunLog.started_at.desc(), SchedulerRunLog.id.desc())
        .limit(max(1, int(limit)))
        .all()
    )


def _resolve_agent_class(platform: str) -> Optional[Any]:
    """Resolves agent class by platform, supporting both pre-M5 and post-M5 channel modules."""
    plat = (platform or "").strip().lower()
    global_mapping = {
        "instagram": ("InstagramIngestionAgent", "src.ingestion.agents.ig_agent", "InstagramIngestionAgent"),
        "tiktok": ("TikTokIngestionAgent", "src.ingestion.agents.tiktok_agent", "TikTokIngestionAgent"),
        "youtube": ("YouTubeIngestionAgent", "src.ingestion.agents.youtube_agent", "YouTubeIngestionAgent"),
        "onm": ("ONMIngestionAgent", "src.ingestion.agents.onm_agent", "ONMIngestionAgent"),
        "facebook": ("FacebookIngestionAgent", "src.ingestion.agents.fb_agent", "FacebookIngestionAgent"),
        "x": ("XIngestionAgent", "src.ingestion.agents.x_agent", "XIngestionAgent"),
        "threads": ("ThreadsIngestionAgent", "src.ingestion.agents.threads_agent", "ThreadsIngestionAgent"),
        "linkedin": ("LinkedInIngestionAgent", "src.ingestion.agents.linkedin_agent", "LinkedInIngestionAgent"),
        "shopee": ("ShopeeIngestionAgent", "src.ingestion.agents.shopee_agent", "ShopeeIngestionAgent"),
        "gmaps": ("GoogleMapsIngestionAgent", "src.ingestion.agents.gmaps_agent", "GoogleMapsIngestionAgent"),
    }
    spec = global_mapping.get(plat)
    if not spec:
        return None
    global_name, mod_path, cls_name = spec
    cls_obj = globals().get(global_name)
    if cls_obj is not None:
        return cls_obj
    try:
        mod = importlib.import_module(mod_path)
        cls_obj = getattr(mod, cls_name, None)
        if cls_obj is not None:
            globals()[global_name] = cls_obj
        return cls_obj
    except Exception:
        return None


def _build_agent_instance(platform: str, agent_overrides: Optional[Dict[str, Any]] = None) -> Optional[Any]:
    plat = (platform or "").strip().lower()
    if agent_overrides and plat in agent_overrides:
        override = agent_overrides[plat]
        return override() if callable(override) and not hasattr(override, "ingest_account_to_db") else override

    cls_obj = _resolve_agent_class(plat)
    if cls_obj is None:
        return None

    if plat in ("youtube",):
        return cls_obj({"rate_limit_sec": 0.5})
    if plat in ("onm",):
        return cls_obj({})
    return cls_obj({"rate_limit_sec": 1.2, "headless": True})


def _invoke_agent_ingest(
    agent: Any,
    db: Session,
    workspace_id_str: str,
    obj: MonitoredObject,
    max_posts: int,
    date_from: Optional[datetime.date],
    date_to: Optional[datetime.date],
    fetch_all_comments: bool,
) -> Dict[str, Any]:
    """Calls agent.ingest_account_to_db with only the keyword arguments supported by its signature."""
    candidate_kwargs: Dict[str, Any] = {
        "db": db,
        "workspace_id": workspace_id_str,
        "target_account": obj.username,
        "brand_type": obj.brand_type or "own",
        "limit_posts": max_posts,
        "limit_comments_per_post": 15 if not fetch_all_comments else 20,
        "date_from": date_from,
        "date_to": date_to,
        "fetch_all_comments": fetch_all_comments,
        "max_comments_cap": 200,
        "stream_type": getattr(obj, "stream_type", "account") or "account",
        "include_rules": getattr(obj, "include_keywords", None),
        "exclude_rules": getattr(obj, "exclude_keywords", None),
        "group_name": getattr(obj, "group_name", None),
        "content_value": getattr(obj, "content_value", None),
    }

    fn = agent.ingest_account_to_db
    try:
        sig = inspect.signature(fn)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if not has_var_kw:
            candidate_kwargs = {k: v for k, v in candidate_kwargs.items() if k in sig.parameters}
    except Exception:
        pass

    res = fn(**candidate_kwargs)
    return res if isinstance(res, dict) else {}


def run_workspace_ingestion_job(
    workspace_id_str: str,
    trigger_type: str = "manual",
    session_factory=None,
    agent_overrides: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Executes automated watchlist ingestion for a single workspace, captures daily
    ProfileSnapshots & Reply SLA metrics, and persists SchedulerRunLog + WorkspaceSchedule.
    """
    ws_lock = _get_workspace_lock(workspace_id_str)
    if not ws_lock.acquire(blocking=False):
        return {
            "ok": False,
            "workspace_id": workspace_id_str,
            "status": "SKIPPED",
            "message": f"Sinkronisasi untuk {workspace_id_str} sedang berjalan di proses lain.",
        }

    try:
        with _session_scope(session_factory) as db:
            ws = db.query(Workspace).filter(Workspace.workspace_id == workspace_id_str).first()
            if not ws:
                return {
                    "ok": False,
                    "workspace_id": workspace_id_str,
                    "status": "FAILED",
                    "message": f"Workspace '{workspace_id_str}' tidak ditemukan.",
                }

            sched = get_or_create_schedule(db, ws.id)
            started_at = datetime.datetime.utcnow()
            run_log = SchedulerRunLog(
                workspace_id=ws.id,
                trigger_type=(trigger_type or "manual").strip().lower(),
                status="RUNNING",
                started_at=started_at,
            )
            db.add(run_log)
            sched.last_status = "RUNNING"
            sched.updated_at = started_at
            db.commit()
            db.refresh(run_log)

            # Backfill watchlist from existing posts if needed
            sync_monitored_objects_from_posts(db, ws.id)

            allowed_plats = [
                str(p).strip().lower()
                for p in (sched.platforms_json or DEFAULT_SCHEDULE_PLATFORMS)
                if str(p).strip()
            ]
            objects = (
                db.query(MonitoredObject)
                .filter(
                    MonitoredObject.workspace_id == ws.id,
                    MonitoredObject.is_active == True,
                    MonitoredObject.platform.in_(allowed_plats),
                )
                .all()
            )

            snaps_before = (
                db.query(ProfileSnapshot)
                .filter(ProfileSnapshot.workspace_id == ws.id)
                .count()
            )

            days_lookback = max(1, int(sched.days_lookback or 7))
            max_posts = max(1, int(sched.max_posts or 30))
            fetch_all_comments = not bool(sched.quick_comments)
            date_to = datetime.date.today()
            date_from = date_to - datetime.timedelta(days=days_lookback)

            posts_added = 0
            posts_updated = 0
            comments_added = 0
            profile_saved_count = 0
            errors: List[str] = []
            agent_cache: Dict[str, Any] = {}

            for obj in objects:
                plat = (obj.platform or "instagram").strip().lower()
                try:
                    if plat not in agent_cache:
                        agent_cache[plat] = _build_agent_instance(plat, agent_overrides=agent_overrides)
                    agent = agent_cache[plat]
                    if agent is None:
                        errors.append(f"{plat}/@{obj.username}: agent belum tersedia")
                        continue

                    res = _invoke_agent_ingest(
                        agent=agent,
                        db=db,
                        workspace_id_str=ws.workspace_id,
                        obj=obj,
                        max_posts=max_posts,
                        date_from=date_from,
                        date_to=date_to,
                        fetch_all_comments=fetch_all_comments,
                    )
                    posts_added += int(res.get("posts_added", res.get("posts_ingested", 0)) or 0)
                    posts_updated += int(res.get("posts_updated", 0) or 0)
                    comments_added += int(res.get("comments_added", res.get("comments_ingested", 0)) or 0)
                    if res.get("profile_saved"):
                        profile_saved_count += 1
                except Exception as exc:
                    db.rollback()
                    err_txt = f"{plat}/@{obj.username}: {exc}"
                    errors.append(err_txt)
                    logger.warning(f"[AUTO-SCHEDULER] Gagal sync {err_txt}")

            snaps_after = (
                db.query(ProfileSnapshot)
                .filter(ProfileSnapshot.workspace_id == ws.id)
                .count()
            )
            snapshots_saved = max(profile_saved_count, max(0, snaps_after - snaps_before))

            sla_unanswered_count: Optional[int] = 0
            sla_avg_reply_hours: Optional[float] = None
            alerts_detected: List[Dict[str, Any]] = []
            alert_dispatch: Dict[str, Any] = {"sent": False, "channel": "none"}
            try:
                analytics = compute_workspace_analytics(db, ws.id)
                sla = (analytics.get("overview_insights") or {}).get("response_sla") or {}
                sla_unanswered_count = int(sla.get("unanswered_own_count", 0) or 0)
                sla_avg_reply_hours = sla.get("avg_reply_hours")
                alerts_detected = detect_viral_and_crisis_alerts(analytics)
                if alerts_detected:
                    digest_res = build_weekly_wa_digest(analytics, ws.name, period_label="Jadwal Otomatis")
                    alert_dispatch = dispatch_alert_notification(digest_res["text"], alerts=alerts_detected)
            except Exception as sla_exc:
                logger.warning(f"[AUTO-SCHEDULER] Gagal hitung SLA [{ws.workspace_id}]: {sla_exc}")

            if not objects:
                final_status = "SUCCESS"
                msg = "Tidak ada objek aktif di watchlist untuk platform terpilih."
            elif errors and len(errors) >= len(objects):
                final_status = "FAILED"
                msg = f"Semua objek gagal disinkronkan ({len(errors)}): " + "; ".join(errors[:3])
            elif errors:
                final_status = "PARTIAL"
                msg = (
                    f"+{posts_added} post, {posts_updated} diperbarui, +{comments_added} komentar, "
                    f"+{snapshots_saved} snapshot. Sebagian gagal ({len(errors)}): {errors[0]}"
                )
            else:
                final_status = "SUCCESS"
                msg = (
                    f"Sinkronisasi selesai: +{posts_added} post baru, {posts_updated} diperbarui, "
                    f"+{comments_added} komentar, +{snapshots_saved} snapshot followers, "
                    f"SLA unanswered={sla_unanswered_count}."
                )

            finished_at = datetime.datetime.utcnow()
            run_log.status = final_status
            run_log.finished_at = finished_at
            run_log.posts_added = posts_added
            run_log.posts_updated = posts_updated
            run_log.comments_added = comments_added
            run_log.snapshots_saved = snapshots_saved
            run_log.sla_unanswered_count = sla_unanswered_count
            run_log.sla_avg_reply_hours = sla_avg_reply_hours
            run_log.message = msg

            sched.last_run_at = finished_at
            sched.last_status = final_status
            sched.last_summary = msg
            sched.updated_at = finished_at
            if sched.enabled:
                sched.next_run_at = compute_next_run_at(
                    now_utc=finished_at,
                    interval_hours=sched.interval_hours,
                    cron_hour_wib=sched.cron_hour_wib,
                )

            db.commit()

            return {
                "ok": final_status in ("SUCCESS", "PARTIAL"),
                "workspace_id": ws.workspace_id,
                "status": final_status,
                "run_log_id": run_log.id,
                "posts_added": posts_added,
                "posts_updated": posts_updated,
                "comments_added": comments_added,
                "snapshots_saved": snapshots_saved,
                "sla_unanswered_count": sla_unanswered_count,
                "sla_avg_reply_hours": sla_avg_reply_hours,
                "alerts_count": len(alerts_detected),
                "alerts": alerts_detected,
                "alert_dispatch": alert_dispatch,
                "message": msg,
            }
    finally:
        ws_lock.release()


def tick_due_schedules(
    session_factory=None,
    now_utc: Optional[datetime.datetime] = None,
    agent_overrides: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Checks all enabled WorkspaceSchedule rows due at <= now_utc and executes them."""
    ref_now = now_utc or datetime.datetime.utcnow()
    due_workspace_ids: List[str] = []

    with _session_scope(session_factory) as db:
        rows: List[Tuple[WorkspaceSchedule, Workspace]] = (
            db.query(WorkspaceSchedule, Workspace)
            .join(Workspace, WorkspaceSchedule.workspace_id == Workspace.id)
            .filter(WorkspaceSchedule.enabled == True)
            .all()
        )
        for sched, ws in rows:
            if sched.next_run_at is None or sched.next_run_at <= ref_now:
                due_workspace_ids.append(ws.workspace_id)

    results: List[Dict[str, Any]] = []
    for ws_id_str in due_workspace_ids:
        res = run_workspace_ingestion_job(
            workspace_id_str=ws_id_str,
            trigger_type="scheduled",
            session_factory=session_factory,
            agent_overrides=agent_overrides,
        )
        results.append(res)
    return results


def _scheduler_loop(poll_seconds: int, session_factory=None) -> None:
    while not _BG_STOP_EVENT.is_set():
        try:
            tick_due_schedules(session_factory=session_factory)
        except Exception as exc:
            logger.warning(f"[AUTO-SCHEDULER] Loop tick error: {exc}")
        if _BG_STOP_EVENT.wait(timeout=max(1, int(poll_seconds))):
            break


def ensure_background_scheduler_started(
    poll_seconds: Optional[int] = None,
    session_factory=None,
) -> bool:
    """
    Idempotently starts the background scheduler daemon thread.
    Safe to call repeatedly across Streamlit reruns. Returns True if started now, False if already running.
    """
    global _BG_THREAD
    effective_poll = max(1, int(poll_seconds if poll_seconds is not None else SCHEDULER_POLL_SECONDS))
    with _BG_LOCK:
        if _BG_THREAD is not None and _BG_THREAD.is_alive():
            return False
        _BG_STOP_EVENT.clear()
        _BG_THREAD = threading.Thread(
            target=_scheduler_loop,
            args=(effective_poll, session_factory),
            name="workspace-auto-scheduler",
            daemon=True,
        )
        _BG_THREAD.start()
        return True


def stop_background_scheduler(timeout: float = 2.0) -> None:
    """Signals the background scheduler thread to stop and waits up to `timeout` seconds."""
    global _BG_THREAD
    with _BG_LOCK:
        _BG_STOP_EVENT.set()
        th = _BG_THREAD
        _BG_THREAD = None
    if th is not None and th.is_alive():
        th.join(timeout=max(0.1, float(timeout)))
