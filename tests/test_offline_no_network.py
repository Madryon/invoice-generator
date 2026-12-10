"""Offline isolation test: blocks all non-localhost socket connects during full scan -> save -> PDF flow."""

from __future__ import annotations

import os
import socket
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from tests.conftest import make_synthetic_invoice_png


def _is_localhost_address(sock: socket.socket, address) -> bool:
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return True
    if isinstance(address, tuple) and len(address) >= 1:
        host = str(address[0]).strip().lower()
        return host in ("127.0.0.1", "::1", "localhost", "")
    return False


def test_full_scan_save_pdf_flow_with_no_network(monkeypatch, tmp_path):
    """
    Monkeypatch `socket.socket.connect` (and `connect_ex` / `create_connection`) to raise
    for any non-localhost address, then execute full:
      startup (EasyOCR offline load + warmup) -> /api/health -> /docs ->
      scan-image -> cached scan-image -> create invoice -> PDF generation.
    """
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex

    def _guarded_connect(self: socket.socket, address):
        if not _is_localhost_address(self, address):
            raise RuntimeError(f"Blocked non-localhost outbound socket connect: {address!r}")
        return orig_connect(self, address)

    def _guarded_connect_ex(self: socket.socket, address):
        if not _is_localhost_address(self, address):
            raise RuntimeError(f"Blocked non-localhost outbound socket connect_ex: {address!r}")
        return orig_connect_ex(self, address)

    def _guarded_create_connection(address, *args, **kwargs):
        host = str(address[0]).strip().lower() if isinstance(address, tuple) and address else ""
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise RuntimeError(f"Blocked non-localhost create_connection: {address!r}")
        raise RuntimeError(f"Unexpected create_connection in test: {address!r}")

    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect_ex)
    monkeypatch.setattr(socket, "create_connection", _guarded_create_connection)

    # Confirm the network guard actively blocks external connections
    with pytest.raises(RuntimeError, match="Blocked non-localhost"):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.connect(("93.184.216.34", 80))
        finally:
            s.close()

    project_models = Path(__file__).resolve().parent.parent / "models"
    if not any((project_models / "easyocr").glob("*.pth")):
        pytest.fail(
            "EasyOCR models not found in ./models/easyocr. Run `python scripts/download_models.py` first."
        )

    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'offline.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
        pdf_cache_dir=tmp_path / "pdf_cache",
        model_dir=project_models,
        rate_limit_enabled=False,
        enable_scan_warmup=True,
    )

    app = create_app(settings)
    with TestClient(app) as client:
        assert os.environ.get("HF_HUB_OFFLINE") == "1"
        assert os.environ.get("TRANSFORMERS_OFFLINE") == "1"

        # 1. Health reports real loaded EasyOCR model offline
        health = client.get("/api/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["model_loaded"] is True
        assert hdata["ocr_engine"] == "easyocr"
        assert hdata["db_status"] == "ok"
        assert hdata["offline_mode"] is True
        assert hdata["uptime_seconds"] >= 0.0

        # 2. Scan synthetic invoice image (must finish < 8s after warmup)
        png_bytes = make_synthetic_invoice_png(
            lines=[
                "ACME HARDWARE",
                "Invoice No: INV-770",
                "Date: 2026-10-01",
                "Widget Alpha    2    150.00    300.00",
                "Cable Pack      1     50.00     50.00",
                "Total: 350.00",
            ]
        )
        t0 = time.perf_counter()
        scan1 = client.post(
            "/api/scan-image",
            files={"file": ("invoice.png", png_bytes, "image/png")},
        )
        scan1_sec = time.perf_counter() - t0
        assert scan1.status_code == 200
        sdata = scan1.json()
        assert sdata["cached"] is False
        assert sdata["engine"] == "easyocr"
        assert len(sdata["items"]) >= 1
        assert scan1_sec < 8.0

        # 3. Second scan of identical bytes hits SQLite SHA-256 cache near-instantly
        t1 = time.perf_counter()
        scan2 = client.post(
            "/api/scan-image",
            files={"file": ("invoice.png", png_bytes, "image/png")},
        )
        scan2_sec = time.perf_counter() - t1
        assert scan2.status_code == 200
        assert scan2.json()["cached"] is True
        assert scan2_sec < 0.5

        # 4. Save invoice using scanned items
        items_payload = [
            {
                "description": it["description"],
                "qty": it["qty"],
                "unit": it["unit"],
                "rate": it["rate"],
                "confidence": it["confidence"],
                "needs_review": it["needs_review"],
            }
            for it in sdata["items"]
        ]
        save_res = client.post(
            "/api/invoices",
            json={
                "client_name": "Offline Test Client",
                "currency": "INR",
                "issue_date": "2026-10-01",
                "source_scan_hash": sdata["image_sha256"],
                "items": items_payload,
            },
        )
        assert save_res.status_code == 201
        inv_id = save_res.json()["id"]

        # 5. Render & stream both PDF and PNG photo offline
        pdf_res = client.get(f"/api/invoices/{inv_id}/pdf")
        assert pdf_res.status_code == 200
        assert pdf_res.headers["content-type"] == "application/pdf"
        assert pdf_res.content.startswith(b"%PDF-")
        assert len(pdf_res.content) > 1000

        png_res = client.get(f"/api/invoices/{inv_id}/png")
        assert png_res.status_code == 200
        assert png_res.headers["content-type"] == "image/png"
        assert png_res.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert len(png_res.content) > 1000

        # 6. Verify web app root and scanned-image PDF ingestion work completely offline
        home_res = client.get("/")
        assert home_res.status_code == 200
        assert "LedgerPress" in home_res.text

        import pymupdf

        scanned_doc = pymupdf.open()
        page = scanned_doc.new_page(width=900, height=420)
        page.insert_image(page.rect, stream=png_bytes)
        scanned_pdf_bytes = scanned_doc.tobytes()
        scanned_doc.close()

        pdf_scan_res = client.post(
            "/api/scan-document",
            files={"file": ("scanned_bill.pdf", scanned_pdf_bytes, "application/pdf")},
        )
        assert pdf_scan_res.status_code == 200
        assert "easyocr" in pdf_scan_res.json()["engine"]
        assert len(pdf_scan_res.json()["items"]) >= 1
