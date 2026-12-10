"""Integration tests for CRUD, validation, PDF caching, upload safety, CSV export, and 429 concurrency."""

from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path

import httpx
from PIL import Image

from backend.config import Settings
from backend.main import create_app
from backend.services.ocr import RawOcrDetection
from tests.conftest import make_synthetic_invoice_png


def test_health_and_offline_docs(client):
    home = client.get("/")
    assert home.status_code == 200
    assert "text/html" in home.headers["content-type"]
    assert "/static/app.css" in home.text
    assert "/static/app.js" in home.text
    assert "cdn.jsdelivr.net" not in home.text

    api_root = client.get("/api")
    assert api_root.status_code == 200
    assert api_root.json()["docs"] == "/docs"
    assert api_root.json()["health"] == "/api/health"

    missing_route = client.get("/api/does-not-exist")
    assert missing_route.status_code == 404
    assert set(missing_route.json().keys()) == {"error", "detail", "request_id"}

    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["db_status"] == "ok"
    assert body["offline_mode"] is True
    assert body["pdf_engine"] in ("weasyprint", "reportlab")

    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "/static/swagger/swagger-ui-bundle.js" in docs.text
    assert "/static/swagger/swagger-ui.css" in docs.text
    assert "cdn.jsdelivr.net" not in docs.text
    assert "unpkg.com" not in docs.text


def test_business_profile_and_client_crud(client):
    prof_get = client.get("/api/business-profile")
    assert prof_get.status_code == 200
    assert prof_get.json()["invoice_prefix"] == "INV"

    prof_put = client.put(
        "/api/business-profile",
        json={
            "business_name": "Northwind Traders",
            "tax_id": "29ABCDE1234F1Z5",
            "default_currency": "INR",
            "default_tax_rate": "18.00",
            "invoice_prefix": "NWT",
            "upi_id": "northwind@upi",
        },
    )
    assert prof_put.status_code == 200
    assert prof_put.json()["business_name"] == "Northwind Traders"
    assert prof_put.json()["invoice_prefix"] == "NWT"

    c_res = client.post(
        "/api/clients",
        json={"name": "Acme & Co", "email": "billing@acme.test", "city": "Bengaluru"},
    )
    assert c_res.status_code == 201
    cid = c_res.json()["id"]

    list_res = client.get("/api/clients?limit=10&offset=0&q=Acme")
    assert list_res.status_code == 200
    assert list_res.json()["total"] == 1

    # Max pagination limit > 100 must be rejected with standard error format
    bad_page = client.get("/api/clients?limit=101")
    assert bad_page.status_code == 422
    assert set(bad_page.json().keys()) == {"error", "detail", "request_id"}

    upd = client.put(f"/api/clients/{cid}", json={"phone": "+91-9999999999"})
    assert upd.status_code == 200
    assert upd.json()["phone"] == "+91-9999999999"

    del_res = client.delete(f"/api/clients/{cid}")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True

    missing = client.get(f"/api/clients/{cid}")
    assert missing.status_code == 404
    assert missing.json()["error"] == "not_found"


def test_invoice_server_authoritative_totals_and_validation(client):
    # Frontend sends tampered totals — server MUST ignore them and compute authoritative totals
    res = client.post(
        "/api/invoices",
        json={
            "client_name": "Tamper Check LLC",
            "currency": "USD",
            "issue_date": "2026-06-15",
            "tax_rate": "10.00",
            "discount_amount": "20.00",
            "subtotal": "1.00",
            "total": "1.00",
            "items": [
                {
                    "description": "Consulting & Design",
                    "qty": "2",
                    "rate": "100.00",
                    "line_total": "5.00",
                },
                {
                    "description": "Hosting Setup",
                    "qty": "1",
                    "rate": "20.00",
                },
            ],
        },
    )
    assert res.status_code == 201
    inv = res.json()
    # Subtotal = 2*100 + 1*20 = 220; discount = 20 -> taxable = 200; 10% tax = 20; total = 220
    assert inv["subtotal"] == "220.00"
    assert inv["subtotal_minor"] == 22000
    assert inv["discount_amount"] == "20.00"
    assert inv["tax_amount"] == "20.00"
    assert inv["total"] == "220.00"
    assert inv["total_minor"] == 22000

    # Validation checks: >200 items, bad currency, qty<=0, rate<0, tax>100
    too_many = [{"description": f"Item {i}", "qty": 1, "rate": 10} for i in range(201)]
    r1 = client.post("/api/invoices", json={"client_name": "X", "items": too_many})
    assert r1.status_code == 422

    r2 = client.post(
        "/api/invoices",
        json={
            "client_name": "X",
            "currency": "JPY",
            "items": [{"description": "A", "qty": 1, "rate": 10}],
        },
    )
    assert r2.status_code == 422

    r3 = client.post(
        "/api/invoices",
        json={
            "client_name": "X",
            "items": [{"description": "A", "qty": 0, "rate": 10}],
        },
    )
    assert r3.status_code == 422

    r4 = client.post(
        "/api/invoices",
        json={
            "client_name": "X",
            "tax_rate": 105,
            "items": [{"description": "A", "qty": 1, "rate": 10}],
        },
    )
    assert r4.status_code == 422


def test_invoice_search_csv_export_and_pdf_cache_invalidation(client):
    c_res = client.post("/api/clients", json={"name": "Widget Corp"})
    cid = c_res.json()["id"]

    inv_res = client.post(
        "/api/invoices",
        json={
            "client_id": cid,
            "status": "issued",
            "currency": "INR",
            "issue_date": "2026-06-01",
            "items": [{"description": "Thermal Printer & Roll", "qty": 2, "rate": "2500.00"}],
        },
    )
    assert inv_res.status_code == 201
    inv_id = inv_res.json()["id"]

    # FTS search matches item description ("Thermal")
    search_res = client.get("/api/invoices?q=Thermal&limit=10&offset=0")
    assert search_res.status_code == 200
    assert search_res.json()["total"] == 1
    assert search_res.json()["items"][0]["id"] == inv_id

    # PDF first call -> cache miss; second call -> cache hit; not gzip-compressed
    pdf1 = client.get(f"/api/invoices/{inv_id}/pdf", headers={"Accept-Encoding": "gzip"})
    assert pdf1.status_code == 200
    assert pdf1.headers["content-type"] == "application/pdf"
    assert pdf1.headers.get("content-encoding") is None
    assert pdf1.headers["x-pdf-cache"] == "miss"
    assert pdf1.content.startswith(b"%PDF-")

    pdf2 = client.get(f"/api/invoices/{inv_id}/pdf")
    assert pdf2.status_code == 200
    assert pdf2.headers["x-pdf-cache"] == "hit"

    # Editing invoice must invalidate PDF cache
    upd = client.put(
        f"/api/invoices/{inv_id}",
        json={
            "client_id": cid,
            "status": "paid",
            "currency": "INR",
            "issue_date": "2026-06-01",
            "items": [{"description": "Thermal Printer & Roll", "qty": 3, "rate": "2500.00"}],
        },
    )
    assert upd.status_code == 200
    assert upd.json()["total"] == "7500.00"

    pdf3 = client.get(f"/api/invoices/{inv_id}/pdf")
    assert pdf3.status_code == 200
    assert pdf3.headers["x-pdf-cache"] == "miss"

    # PNG output generation, caching, and cache invalidation
    png1 = client.get(f"/api/invoices/{inv_id}/png", headers={"Accept-Encoding": "gzip"})
    assert png1.status_code == 200
    assert png1.headers["content-type"] == "image/png"
    assert png1.headers.get("content-encoding") is None
    assert png1.headers["x-png-cache"] == "miss"
    assert png1.content.startswith(b"\x89PNG\r\n\x1a\n")

    png2 = client.get(f"/api/invoices/{inv_id}/png")
    assert png2.status_code == 200
    assert png2.headers["x-png-cache"] == "hit"

    # Ad-hoc preview PDF & PNG endpoints
    preview = client.post(
        "/api/invoices/generate-pdf",
        json={
            "invoice_number": "PREVIEW-99",
            "client_name": "=FormulaInject",
            "currency": "EUR",
            "items": [{"description": "Design", "qty": 1, "rate": "99.50"}],
        },
    )
    assert preview.status_code == 200
    assert preview.content.startswith(b"%PDF-")

    preview_png = client.post(
        "/api/invoices/generate-png",
        json={
            "invoice_number": "PREVIEW-99",
            "client_name": "Preview Client",
            "currency": "INR",
            "items": [{"description": "Audit", "qty": 2, "rate": "150.00"}],
        },
    )
    assert preview_png.status_code == 200
    assert preview_png.headers["content-type"] == "image/png"
    assert preview_png.content.startswith(b"\x89PNG\r\n\x1a\n")

    # CSV export includes formula-escaped client name if saved and is not gzipped
    client.post(
        "/api/invoices",
        json={
            "client_name": "=CMD|calc",
            "currency": "USD",
            "items": [{"description": "Test", "qty": 1, "rate": "10.00"}],
        },
    )
    csv_res = client.get("/api/invoices/export.csv", headers={"Accept-Encoding": "gzip"})
    assert csv_res.status_code == 200
    assert csv_res.headers["content-type"].startswith("text/csv")
    assert csv_res.headers.get("content-encoding") is None
    assert "'=CMD|calc" in csv_res.text


def test_parse_text_endpoint(client):
    res = client.post(
        "/api/parse-text",
        json={
            "text": "Widget A  2x  @ ₹150.00  ₹300.00\nUSB Cable  1  ₹5O.00  ₹60.00",
            "default_currency": "INR",
        },
    )
    assert res.status_code == 200
    items = res.json()["items"]
    assert len(items) == 2
    assert items[0]["needs_review"] is False
    assert items[1]["needs_review"] is True


def test_upload_safety_validation_and_exif_stripping(client, app_settings):
    # Fake image payload
    bad_img = client.post(
        "/api/scan-image",
        files={"file": ("evil.jpg", b"not-a-real-jpeg", "image/jpeg")},
    )
    assert bad_img.status_code == 422
    assert bad_img.json()["error"] == "validation_error"

    # Oversized upload (> max_upload_bytes)
    small_limit_settings = Settings(
        database_url=f"sqlite:///{(app_settings.upload_dir.parent / 'small.db').as_posix()}",
        upload_dir=app_settings.upload_dir.parent / "small_up",
        pdf_cache_dir=app_settings.upload_dir.parent / "small_pdf",
        model_dir=app_settings.model_dir,
        max_upload_bytes=1024,
        rate_limit_enabled=False,
        enable_scan_warmup=False,
    )
    from fastapi.testclient import TestClient

    with TestClient(create_app(small_limit_settings)) as small_client:
        big_bytes = b"A" * 2048
        too_big = small_client.post(
            "/api/scan-image",
            files={"file": ("big.png", big_bytes, "image/png")},
        )
        assert too_big.status_code == 413

    # EXIF stripping verification on valid JPEG with EXIF tag
    img = Image.new("RGB", (240, 120), color=(255, 255, 255))
    exif = Image.Exif()
    exif[0x010E] = "SensitiveCameraGPSData"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    jpeg_with_exif = buf.getvalue()
    assert b"SensitiveCameraGPSData" in jpeg_with_exif

    # Stub OCR extractor so test focuses on upload sanitization + cache
    app_state = client.app.state
    app_state.ocr_service.model_loaded = True
    app_state.ocr_service.engine_name = "easyocr"
    app_state.ocr_service.extract_boxes = lambda _img: [
        RawOcrDetection(bbox=[[10, 10], [100, 10], [100, 30], [10, 30]], text="Pen", confidence=0.95),
        RawOcrDetection(bbox=[[180, 10], [230, 10], [230, 30], [180, 30]], text="20.00", confidence=0.95),
    ]

    scan1 = client.post(
        "/api/scan-image",
        files={"file": ("../../etc/passwd.jpg", jpeg_with_exif, "image/jpeg")},
    )
    assert scan1.status_code == 200
    body1 = scan1.json()
    assert body1["cached"] is False
    stored_name = body1["stored_filename"]
    assert "/" not in stored_name and "\\" not in stored_name
    saved_bytes = (Path(app_settings.upload_dir) / stored_name).read_bytes()
    assert b"SensitiveCameraGPSData" not in saved_bytes

    # Second upload of identical bytes returns immediately from SHA-256 SQLite cache
    scan2 = client.post(
        "/api/scan-image",
        files={"file": ("receipt.jpg", jpeg_with_exif, "image/jpeg")},
    )
    assert scan2.status_code == 200
    assert scan2.json()["cached"] is True


def test_twenty_concurrent_scans_enforce_semaphore_and_return_429(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'conc_scan.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
        pdf_cache_dir=tmp_path / "pdf_cache",
        model_dir=tmp_path / "models",
        ocr_concurrency_limit=2,
        ocr_queue_timeout_sec=0.05,
        rate_limit_enabled=False,
        enable_scan_warmup=False,
    )
    app = create_app(settings)

    async def _run_burst():
        async with app.router.lifespan_context(app):
            app.state.ocr_service.model_loaded = True
            app.state.ocr_service.engine_name = "easyocr"

            def _slow_ocr(_img):
                time.sleep(0.30)
                return [
                    RawOcrDetection(
                        bbox=[[10, 10], [120, 10], [120, 30], [10, 30]],
                        text="Cable 10.00",
                        confidence=0.95,
                    )
                ]

            app.state.ocr_service.extract_boxes = _slow_ocr

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as ac:
                tasks = []
                for idx in range(20):
                    png_bytes = make_synthetic_invoice_png(
                        lines=[f"Item {idx}  1  10.00  10.00"],
                        width=400,
                        height=120,
                    )
                    tasks.append(
                        ac.post(
                            "/api/scan-image",
                            files={"file": (f"inv_{idx}.png", png_bytes, "image/png")},
                        )
                    )
                return await asyncio.gather(*tasks)

    responses = asyncio.run(_run_burst())
    statuses = [r.status_code for r in responses]
    assert statuses.count(200) >= 2
    assert statuses.count(429) >= 1
    assert all(s in (200, 429) for s in statuses)
    for r in responses:
        if r.status_code == 429:
            assert "Retry-After" in r.headers
            assert r.json()["error"] == "too_many_requests"


def test_universal_scan_document_supports_pdf_txt_and_raw_text(client):
    import pymupdf

    # 1. Digital PDF invoice input
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((40, 60), "ACME DIGITAL CORP", fontsize=14)
    page.insert_text((40, 90), "Invoice No: DIG-2026-01", fontsize=11)
    page.insert_text((40, 130), "Cloud Backup    2    250.00    500.00", fontsize=11)
    page.insert_text((40, 155), "Support Plan    1    150.00    150.00", fontsize=11)
    pdf_bytes = doc.tobytes()
    doc.close()

    res_pdf = client.post(
        "/api/scan-document",
        files={"file": ("bill.pdf", pdf_bytes, "application/pdf")},
    )
    assert res_pdf.status_code == 200
    body_pdf = res_pdf.json()
    assert body_pdf["engine"] == "pymupdf_text"
    assert len(body_pdf["items"]) == 2
    assert body_pdf["items"][0]["amount"] == "500.00"

    # Second upload of identical PDF returns cached=True
    res_pdf_cached = client.post(
        "/api/scan-document",
        files={"file": ("bill.pdf", pdf_bytes, "application/pdf")},
    )
    assert res_pdf_cached.status_code == 200
    assert res_pdf_cached.json()["cached"] is True

    # 2. Invalid PDF rejected cleanly
    bad_pdf = client.post(
        "/api/scan-document",
        files={"file": ("broken.pdf", b"not-a-pdf", "application/pdf")},
    )
    assert bad_pdf.status_code == 422

    # 3. Plain text file upload
    res_txt = client.post(
        "/api/scan-document",
        files={"file": ("order.txt", b"Printer Ink  3x  @ 400.00  1200.00", "text/plain")},
    )
    assert res_txt.status_code == 200
    assert res_txt.json()["engine"] == "text_parser"
    assert res_txt.json()["items"][0]["amount"] == "1200.00"

    # 4. Raw text form field
    res_raw = client.post(
        "/api/scan-document",
        data={"text": "Paper Ream  4 pcs @ 250.00 = 1000.00"},
    )
    assert res_raw.status_code == 200
    assert res_raw.json()["items"][0]["qty"] == "4"
    assert res_raw.json()["items"][0]["amount"] == "1000.00"


def test_invoice_status_patch_stats_and_static_cache_headers(client):
    inv1 = client.post(
        "/api/invoices",
        json={
            "client_name": "Alpha Ltd",
            "status": "draft",
            "currency": "INR",
            "items": [{"description": "Audit", "qty": 1, "rate": "500.00"}],
        },
    ).json()
    inv2 = client.post(
        "/api/invoices",
        json={
            "client_name": "Beta Ltd",
            "status": "issued",
            "currency": "USD",
            "items": [{"description": "Hosting", "qty": 2, "rate": "100.00"}],
        },
    ).json()

    # Render PDF/PNG first so cache invalidation on PATCH status is exercised
    assert client.get(f"/api/invoices/{inv1['id']}/pdf").status_code == 200
    assert client.get(f"/api/invoices/{inv1['id']}/png").status_code == 200

    patched = client.patch(
        f"/api/invoices/{inv1['id']}/status",
        json={"status": "paid"},
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "paid"

    # Next PDF fetch should regenerate after status change
    pdf_after = client.get(f"/api/invoices/{inv1['id']}/pdf")
    assert pdf_after.headers["x-pdf-cache"] == "miss"

    stats = client.get("/api/invoices/stats")
    assert stats.status_code == 200
    sdata = stats.json()
    assert sdata["total_count"] == 2
    assert sdata["paid_count"] == 1
    assert sdata["issued_count"] == 1
    assert sdata["paid_totals_by_currency"]["INR"] == "500.00"
    assert sdata["outstanding_totals_by_currency"]["USD"] == "200.00"

    static_css = client.get("/static/app.css")
    assert static_css.status_code == 200
    assert "max-age=86400" in static_css.headers.get("cache-control", "")

    _ = inv2
