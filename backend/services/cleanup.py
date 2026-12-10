"""Background maintenance service: purge aged uploads/PDFs and run SQLite PRAGMA optimize."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session, delete

from backend.config import Settings
from backend.db.migrations import run_pragma_optimize
from backend.models.tables import ScanCache

logger = logging.getLogger(__name__)


def purge_old_files(directory: Path, max_age_days: int) -> int:
    """Remove files in `directory` older than `max_age_days`."""
    if not directory.exists():
        return 0
    cutoff = time.time() - (max_age_days * 86400)
    removed = 0
    for item in directory.iterdir():
        if item.is_file():
            try:
                if item.stat().st_mtime < cutoff:
                    item.unlink(missing_ok=True)
                    removed += 1
            except OSError as exc:
                logger.warning("Cleanup failed to unlink %s: %s", item, exc)
    return removed


def purge_expired_scan_cache(engine: Engine, max_age_days: int) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    with Session(engine) as session:
        result = session.exec(
            delete(ScanCache).where(ScanCache.last_accessed_at < cutoff)
        )
        session.commit()
        return int(result.rowcount or 0)


def run_maintenance_cycle(
    settings: Settings,
    engine: Engine,
    *,
    run_optimize: bool = True,
) -> dict[str, int]:
    """Execute one maintenance pass synchronously."""
    uploads_removed = purge_old_files(settings.upload_dir, settings.cleanup_max_age_days)
    pdfs_removed = purge_old_files(settings.pdf_cache_dir, settings.cleanup_max_age_days)
    cache_rows_removed = purge_expired_scan_cache(engine, settings.cleanup_max_age_days)
    if run_optimize:
        run_pragma_optimize(engine)
    return {
        "uploads_removed": uploads_removed,
        "pdfs_removed": pdfs_removed,
        "cache_rows_removed": cache_rows_removed,
    }


async def maintenance_loop(
    settings: Settings,
    engine: Engine,
    stop_event: asyncio.Event,
) -> None:
    """Periodic background task running file cleanup and PRAGMA optimize."""
    last_optimize = time.monotonic()
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=settings.cleanup_interval_seconds)
            break
        except asyncio.TimeoutError:
            pass

        should_optimize = (time.monotonic() - last_optimize) >= settings.optimize_interval_seconds
        try:
            stats = await asyncio.to_thread(
                run_maintenance_cycle,
                settings,
                engine,
                run_optimize=should_optimize,
            )
            if should_optimize:
                last_optimize = time.monotonic()
            logger.info("Background maintenance completed: %s", stats)
        except Exception as exc:
            logger.warning("Background maintenance cycle error: %s", exc)
