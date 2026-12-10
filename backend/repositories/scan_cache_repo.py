"""SQLite OCR scan result cache keyed by SHA-256 of uploaded image bytes."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Session

from backend.models.tables import ScanCache
from backend.schemas.scan import ScanImageResponse, ScanTimings


def get_cached_scan(session: Session, image_sha256: str) -> ScanImageResponse | None:
    row = session.get(ScanCache, image_sha256)
    if row is None:
        return None

    cached = ScanImageResponse.model_validate_json(row.result_json)
    cached.cached = True
    cached.timings = ScanTimings(preprocess_ms=0.0, ocr_ms=0.0, parse_ms=0.0, total_ms=0.0)
    return cached


def save_scan_result(session: Session, result: ScanImageResponse) -> None:
    now = datetime.now(timezone.utc)
    existing = session.get(ScanCache, result.image_sha256)
    serialized = result.model_dump_json()

    if existing is None:
        session.add(
            ScanCache(
                image_sha256=result.image_sha256,
                engine=result.engine,
                image_width=result.image_width,
                image_height=result.image_height,
                stored_filename=result.stored_filename,
                result_json=serialized,
                created_at=now,
                last_accessed_at=now,
            )
        )
    else:
        existing.engine = result.engine
        existing.image_width = result.image_width
        existing.image_height = result.image_height
        existing.stored_filename = result.stored_filename
        existing.result_json = serialized
        existing.last_accessed_at = now
        session.add(existing)
    session.flush()
