"""Unit tests for QR payload generation and background cleanup maintenance."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

from sqlmodel import Session

from backend.config import Settings
from backend.db.engine import create_db_engine
from backend.db.migrations import init_db
from backend.models.tables import ScanCache
from backend.services.cleanup import purge_old_files, run_maintenance_cycle
from backend.services.qr import build_invoice_qr_payload, generate_qr_png_bytes


def test_qr_payload_upi_and_verification_modes():
    upi_uri = build_invoice_qr_payload(
        invoice_number="INV-2026-27-0001",
        currency="INR",
        total_str="1250.00",
        issue_date="2026-06-01",
        business_name="Acme   Traders",
        upi_id="acme@upi",
    )
    assert upi_uri.startswith("upi://pay?")
    assert "pa=acme%40upi" in upi_uri
    assert "am=1250.00" in upi_uri
    assert "cu=INR" in upi_uri

    ver_uri = build_invoice_qr_payload(
        invoice_number="INV-2026-27-0002",
        currency="USD",
        total_str="300.00",
        issue_date="2026-06-01",
        due_date="2026-06-15",
        business_name="Global Corp",
    )
    assert "INV:INV-2026-27-0002" in ver_uri
    assert "DUE:2026-06-15" in ver_uri
    assert "TOTAL:USD 300.00" in ver_uri

    png = generate_qr_png_bytes(ver_uri)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")


def test_cleanup_purges_aged_files_and_expired_cache(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'cleanup.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
        pdf_cache_dir=tmp_path / "pdf_cache",
        model_dir=tmp_path / "models",
        cleanup_max_age_days=7,
    )
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.pdf_cache_dir.mkdir(parents=True, exist_ok=True)

    old_file = settings.upload_dir / "old.png"
    fresh_file = settings.upload_dir / "fresh.png"
    old_pdf = settings.pdf_cache_dir / "old.pdf"
    old_file.write_bytes(b"old")
    fresh_file.write_bytes(b"fresh")
    old_pdf.write_bytes(b"pdf")

    ten_days_ago = time.time() - (10 * 86400)
    os.utime(old_file, (ten_days_ago, ten_days_ago))
    os.utime(old_pdf, (ten_days_ago, ten_days_ago))

    assert purge_old_files(settings.upload_dir, 7) == 1
    assert not old_file.exists()
    assert fresh_file.exists()

    engine = create_db_engine(settings)
    init_db(engine)
    with Session(engine) as session:
        old_dt = datetime.now(timezone.utc) - timedelta(days=10)
        session.add(
            ScanCache(
                image_sha256="a" * 64,
                engine="easyocr",
                image_width=100,
                image_height=100,
                stored_filename="old.png",
                result_json="{}",
                created_at=old_dt,
                last_accessed_at=old_dt,
            )
        )
        session.commit()

    stats = run_maintenance_cycle(settings, engine, run_optimize=True)
    engine.dispose()
    assert stats["pdfs_removed"] == 1
    assert stats["cache_rows_removed"] == 1
