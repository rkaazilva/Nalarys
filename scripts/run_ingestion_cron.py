"""
Automated Real-Account Ingestion Cron Runner (Watchlist / MonitoredObjects).
Reads active monitored accounts from the database (zero dummy accounts)
and syncs Instagram profiles, posts/reels, and comments automatically.

Usage:
    python scripts/run_ingestion_cron.py --all --days 7
    python scripts/run_ingestion_cron.py --workspace-id ws_fashion_001 --days 14
"""

import sys
import argparse
import datetime
import logging
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.database.connection import init_db, get_db
from src.database.models import Workspace, MonitoredObject
from src.ingestion.agents import (
    InstagramIngestionAgent,
    TikTokIngestionAgent,
    YouTubeIngestionAgent,
    ONMIngestionAgent,
    FacebookIngestionAgent,
    XIngestionAgent,
    ThreadsIngestionAgent,
    LinkedInIngestionAgent,
    ShopeeIngestionAgent,
    GoogleMapsIngestionAgent,
)
from src.engine.social_analytics import sync_monitored_objects_from_posts

ALL_CRON_PLATFORMS = [
    "instagram",
    "tiktok",
    "youtube",
    "onm",
    "facebook",
    "x",
    "threads",
    "linkedin",
    "shopee",
    "gmaps",
]


def build_cron_agents_map() -> dict:
    """Instantiates all 10 supported platform ingestion agents."""
    return {
        "instagram": InstagramIngestionAgent({"rate_limit_sec": 1.5, "headless": True}),
        "tiktok": TikTokIngestionAgent({"rate_limit_sec": 1.5, "headless": True}),
        "youtube": YouTubeIngestionAgent({"rate_limit_sec": 0.5}),
        "onm": ONMIngestionAgent({}),
        "facebook": FacebookIngestionAgent({"rate_limit_sec": 1.5, "headless": True}),
        "x": XIngestionAgent({"rate_limit_sec": 1.5, "headless": True}),
        "threads": ThreadsIngestionAgent({"rate_limit_sec": 1.5, "headless": True}),
        "linkedin": LinkedInIngestionAgent({"rate_limit_sec": 1.5, "headless": True}),
        "shopee": ShopeeIngestionAgent({"rate_limit_sec": 1.5, "headless": True}),
        "gmaps": GoogleMapsIngestionAgent({"rate_limit_sec": 1.5, "headless": True}),
    }

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("WatchlistCronRunner")


def run_cron_for_workspace(
    db,
    ws: Workspace,
    days: int = 7,
    fetch_all_comments: bool = True,
    max_posts: int = 40,
    platforms: list = None
):
    logger.info(f"==> Memproses Project: [{ws.workspace_id}] '{ws.name}'")

    # Ensure previously scraped accounts are registered in watchlist if empty
    sync_monitored_objects_from_posts(db, ws.id)

    allowed_plats = [p.lower() for p in (platforms or ALL_CRON_PLATFORMS)]
    objects = (
        db.query(MonitoredObject)
        .filter(
            MonitoredObject.workspace_id == ws.id,
            MonitoredObject.is_active == True,
            MonitoredObject.platform.in_(allowed_plats)
        )
        .all()
    )

    if not objects:
        logger.info(f"Tidak ada objek aktif di watchlist untuk [{ws.workspace_id}]. Lewati.")
        return

    agents_map = build_cron_agents_map()
    date_to = datetime.date.today()
    date_from = date_to - datetime.timedelta(days=days) if days > 0 else None

    total_added = 0
    total_updated = 0
    total_comments = 0

    for obj in objects:
        try:
            plat = (obj.platform or "instagram").lower()
            agent = agents_map.get(plat)
            if agent is None:
                logger.warning(f"Platform '{plat}' tidak memiliki agen terdaftar; lewati {obj.username}.")
                continue
            logger.info(f"Sync [{plat}/{getattr(obj, 'stream_type', 'account')}] {obj.username} ({obj.brand_type}) rentang {date_from} s/d {date_to}...")
            res = agent.ingest_account_to_db(
                db=db,
                workspace_id=ws.workspace_id,
                target_account=obj.username,
                brand_type=obj.brand_type,
                limit_posts=max_posts,
                date_from=date_from,
                date_to=date_to,
                fetch_all_comments=fetch_all_comments,
                max_comments_cap=200,
                stream_type=getattr(obj, "stream_type", "account") or "account",
                include_rules=getattr(obj, "include_keywords", None),
                exclude_rules=getattr(obj, "exclude_keywords", None),
                group_name=getattr(obj, "group_name", None),
                content_value=getattr(obj, "content_value", None)
            )
            total_added += res.get("posts_added", 0)
            total_updated += res.get("posts_updated", 0)
            total_comments += res.get("comments_added", 0)
        except Exception as e:
            logger.error(f"Gagal sync @{obj.username}: {e}")

    logger.info(
        f"✓ Selesai [{ws.workspace_id}]: +{total_added} post baru, "
        f"{total_updated} diperbarui, +{total_comments} komentar baru."
    )


def main():
    parser = argparse.ArgumentParser(description="Real Watchlist Ingestion Cron Runner")
    parser.add_argument("--all", action="store_true", help="Jalankan untuk semua project aktif")
    parser.add_argument("--workspace-id", type=str, help="Jalankan untuk satu project spesifik")
    parser.add_argument("--days", type=int, default=7, help="Rentang hari ke belakang (default: 7)")
    parser.add_argument("--max-posts", type=int, default=40, help="Batas aman maksimal post per akun")
    parser.add_argument("--quick-comments", action="store_true", help="Hanya ambil top 15 komentar per post")
    parser.add_argument(
        "--platforms",
        nargs="+",
        choices=ALL_CRON_PLATFORMS,
        help="Filter hanya platform tertentu (misal: --platforms instagram youtube facebook x threads linkedin shopee)"
    )
    args = parser.parse_args()

    init_db()

    with get_db() as db:
        if args.workspace_id:
            workspaces = db.query(Workspace).filter(Workspace.workspace_id == args.workspace_id).all()
        else:
            workspaces = db.query(Workspace).all()

        if not workspaces:
            logger.warning("Belum ada project terdaftar di database.")
            return

        for ws in workspaces:
            run_cron_for_workspace(
                db=db,
                ws=ws,
                days=args.days,
                fetch_all_comments=not args.quick_comments,
                max_posts=args.max_posts,
                platforms=args.platforms
            )


if __name__ == "__main__":
    main()
