"""OCR image/PDF scan and deterministic text parsing endpoints."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from sqlmodel import Session

from backend.core.errors import PayloadTooLargeError, ValidationAppError
from backend.core.limits import BoundedAsyncGate
from backend.core.logging import record_stage_timing
from backend.core.security import (
    generate_uuid_filename,
    safe_join,
    sha256_bytes,
    validate_and_strip_image,
    validate_pdf_upload,
)
from backend.db.engine import immediate_session
from backend.repositories import scan_cache_repo
from backend.schemas.common import CurrencyCode
from backend.schemas.scan import (
    ParseTextRequest,
    ParseTextResponse,
    ScanImageResponse,
    ScanTimings,
)
from backend.services.image_pipeline import preprocess_for_ocr
from backend.services.ocr import OCRService
from backend.services.pdf_intake import extract_boxes_from_pdf
from backend.services.row_parser import group_boxes_into_rows
from backend.services.text_parser import parse_invoice_rows, parse_invoice_text

router = APIRouter(prefix="/api", tags=["scan"])

TEXT_UPLOAD_EXTENSIONS = {".txt", ".csv", ".md", ".log", ".tsv"}


async def _read_upload_bounded(file: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError(
                f"Uploaded file exceeds maximum allowed {max_bytes} bytes"
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _run_ocr_pipeline(
    *,
    sanitized_bytes: bytes,
    max_dim: int,
    ocr_service: OCRService,
    default_currency: str,
) -> tuple[list[str], str, list, object, float, float, float]:
    t0 = time.perf_counter()
    preprocessed, _scale = preprocess_for_ocr(sanitized_bytes, max_dim=max_dim)
    preprocess_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    t1 = time.perf_counter()
    detections = ocr_service.extract_boxes(preprocessed)
    ocr_ms = round((time.perf_counter() - t1) * 1000.0, 2)

    t2 = time.perf_counter()
    rows, _cols = group_boxes_into_rows(detections)
    items, metadata = parse_invoice_rows(rows, default_currency=default_currency)
    parse_ms = round((time.perf_counter() - t2) * 1000.0, 2)

    raw_rows = [r.text for r in rows]
    raw_text = "\n".join(raw_rows)
    return raw_rows, raw_text, items, metadata, preprocess_ms, ocr_ms, parse_ms


def _run_pdf_pipeline(
    *,
    pdf_bytes: bytes,
    max_dim: int,
    ocr_service: OCRService,
    default_currency: str,
) -> tuple[list[str], str, list, object, str, int, int, float, float]:
    t1 = time.perf_counter()
    detections, engine_label, width, height = extract_boxes_from_pdf(
        pdf_bytes,
        ocr_service=ocr_service,
        max_dim=max_dim,
    )
    ocr_ms = round((time.perf_counter() - t1) * 1000.0, 2)

    t2 = time.perf_counter()
    rows, _cols = group_boxes_into_rows(detections)
    items, metadata = parse_invoice_rows(rows, default_currency=default_currency)
    parse_ms = round((time.perf_counter() - t2) * 1000.0, 2)

    raw_rows = [r.text for r in rows]
    raw_text = "\n".join(raw_rows)
    return raw_rows, raw_text, items, metadata, engine_label, width, height, ocr_ms, parse_ms


def _lookup_cached_scan(engine, image_sha256: str) -> ScanImageResponse | None:
    with Session(engine, expire_on_commit=False) as read_session:
        hit = scan_cache_repo.get_cached_scan(read_session, image_sha256)
        read_session.commit()
        return hit


def _save_cached_scan(engine, response: ScanImageResponse) -> None:
    with immediate_session(engine) as write_session:
        scan_cache_repo.save_scan_result(write_session, response)


@router.post("/parse-text", response_model=ParseTextResponse)
def parse_text_endpoint(payload: ParseTextRequest) -> ParseTextResponse:
    t0 = time.perf_counter()
    items, metadata = parse_invoice_text(payload.text, default_currency=payload.default_currency)
    parse_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    record_stage_timing("parse_ms", parse_ms)
    return ParseTextResponse(
        items=items,
        metadata=metadata,
        timings=ScanTimings(parse_ms=parse_ms, total_ms=parse_ms),
    )


@router.post("/scan-image", response_model=ScanImageResponse)
async def scan_image_endpoint(
    request: Request,
    file: UploadFile = File(...),
    default_currency: CurrencyCode = Query(default="INR"),
    force_rescan: bool = Query(default=False),
) -> ScanImageResponse:
    total_start = time.perf_counter()
    settings = request.app.state.settings
    engine = request.app.state.engine
    ocr_service: OCRService = request.app.state.ocr_service
    ocr_gate: BoundedAsyncGate = request.app.state.ocr_gate

    raw_bytes = await _read_upload_bounded(file, settings.max_upload_bytes)
    if not raw_bytes:
        raise ValidationAppError("Uploaded file is empty")

    image_sha256 = sha256_bytes(raw_bytes)
    if not force_rescan:
        cached = await run_in_threadpool(_lookup_cached_scan, engine, image_sha256)
        if cached is not None:
            record_stage_timing("ocr_ms", 0.0)
            return cached

    sanitized_bytes, ext, (width, height) = await run_in_threadpool(
        validate_and_strip_image,
        raw_bytes,
        settings.max_upload_bytes,
        settings.max_image_pixels,
    )

    async with ocr_gate.acquire():
        filename = generate_uuid_filename(ext)
        dest_path: Path = safe_join(settings.upload_dir, filename)
        await run_in_threadpool(dest_path.write_bytes, sanitized_bytes)

        (
            raw_rows,
            raw_text,
            items,
            metadata,
            preprocess_ms,
            ocr_ms,
            parse_ms,
        ) = await run_in_threadpool(
            _run_ocr_pipeline,
            sanitized_bytes=sanitized_bytes,
            max_dim=settings.ocr_max_image_dim,
            ocr_service=ocr_service,
            default_currency=default_currency,
        )

    total_ms = round((time.perf_counter() - total_start) * 1000.0, 2)
    record_stage_timing("preprocess_ms", preprocess_ms)
    record_stage_timing("ocr_ms", ocr_ms)
    record_stage_timing("parse_ms", parse_ms)

    response = ScanImageResponse(
        image_sha256=image_sha256,
        cached=False,
        engine=ocr_service.engine_name,
        image_width=width,
        image_height=height,
        stored_filename=filename,
        raw_text=raw_text,
        raw_rows=raw_rows,
        items=items,
        metadata=metadata,  # type: ignore[arg-type]
        timings=ScanTimings(
            preprocess_ms=preprocess_ms,
            ocr_ms=ocr_ms,
            parse_ms=parse_ms,
            total_ms=total_ms,
        ),
    )

    await run_in_threadpool(_save_cached_scan, engine, response)
    return response


@router.post("/scan-document", response_model=ScanImageResponse)
async def scan_document_endpoint(
    request: Request,
    file: Optional[UploadFile] = File(default=None),
    text: Optional[str] = Form(default=None),
    default_currency: CurrencyCode = Query(default="INR"),
    force_rescan: bool = Query(default=False),
) -> ScanImageResponse:
    """
    Universal offline input ingestion endpoint accepting:
    - Photo / Image (PNG, JPEG, WEBP, BMP, TIFF)
    - PDF document (digital embedded text or scanned PDF pages)
    - Plain text file (.txt/.csv/.md) or raw `text` form input
    """
    total_start = time.perf_counter()
    settings = request.app.state.settings
    engine = request.app.state.engine
    ocr_service: OCRService = request.app.state.ocr_service
    ocr_gate: BoundedAsyncGate = request.app.state.ocr_gate

    if file is None:
        if not text or not text.strip():
            raise ValidationAppError("Provide either an uploaded file (image, PDF, text) or raw text")
        t0 = time.perf_counter()
        items, metadata = parse_invoice_text(text, default_currency=default_currency)
        parse_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        total_ms = round((time.perf_counter() - total_start) * 1000.0, 2)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        record_stage_timing("parse_ms", parse_ms)
        return ScanImageResponse(
            image_sha256=sha256_bytes(text.encode("utf-8")),
            cached=False,
            engine="text_parser",
            image_width=0,
            image_height=0,
            stored_filename="",
            raw_text=text,
            raw_rows=lines,
            items=items,
            metadata=metadata,  # type: ignore[arg-type]
            timings=ScanTimings(parse_ms=parse_ms, total_ms=total_ms),
        )

    raw_bytes = await _read_upload_bounded(file, settings.max_upload_bytes)
    if not raw_bytes:
        raise ValidationAppError("Uploaded file is empty")

    upload_name = (file.filename or "").lower()
    content_type = (file.content_type or "").lower()
    is_pdf = raw_bytes.lstrip().startswith(b"%PDF-") or upload_name.endswith(".pdf") or content_type == "application/pdf"
    is_text = (
        not is_pdf
        and (
            Path(upload_name).suffix in TEXT_UPLOAD_EXTENSIONS
            or content_type.startswith("text/")
        )
    )

    if is_text:
        if len(raw_bytes) > 512_000:
            raise PayloadTooLargeError("Text file exceeds 512 KB limit")
        try:
            decoded = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            decoded = raw_bytes.decode("latin-1")
        t0 = time.perf_counter()
        items, metadata = parse_invoice_text(decoded, default_currency=default_currency)
        parse_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        total_ms = round((time.perf_counter() - total_start) * 1000.0, 2)
        lines = [ln.strip() for ln in decoded.splitlines() if ln.strip()]
        record_stage_timing("parse_ms", parse_ms)
        return ScanImageResponse(
            image_sha256=sha256_bytes(raw_bytes),
            cached=False,
            engine="text_parser",
            image_width=0,
            image_height=0,
            stored_filename="",
            raw_text=decoded,
            raw_rows=lines,
            items=items,
            metadata=metadata,  # type: ignore[arg-type]
            timings=ScanTimings(parse_ms=parse_ms, total_ms=total_ms),
        )

    doc_sha256 = sha256_bytes(raw_bytes)
    if not force_rescan:
        cached = await run_in_threadpool(_lookup_cached_scan, engine, doc_sha256)
        if cached is not None:
            record_stage_timing("ocr_ms", 0.0)
            return cached

    if is_pdf:
        await run_in_threadpool(validate_pdf_upload, raw_bytes, settings.max_upload_bytes)
        async with ocr_gate.acquire():
            filename = generate_uuid_filename(".pdf")
            dest_path: Path = safe_join(settings.upload_dir, filename)
            await run_in_threadpool(dest_path.write_bytes, raw_bytes)

            (
                raw_rows,
                raw_text,
                items,
                metadata,
                engine_label,
                width,
                height,
                ocr_ms,
                parse_ms,
            ) = await run_in_threadpool(
                _run_pdf_pipeline,
                pdf_bytes=raw_bytes,
                max_dim=settings.ocr_max_image_dim,
                ocr_service=ocr_service,
                default_currency=default_currency,
            )
            preprocess_ms = 0.0
    else:
        sanitized_bytes, ext, (width, height) = await run_in_threadpool(
            validate_and_strip_image,
            raw_bytes,
            settings.max_upload_bytes,
            settings.max_image_pixels,
        )
        async with ocr_gate.acquire():
            filename = generate_uuid_filename(ext)
            dest_path = safe_join(settings.upload_dir, filename)
            await run_in_threadpool(dest_path.write_bytes, sanitized_bytes)

            (
                raw_rows,
                raw_text,
                items,
                metadata,
                preprocess_ms,
                ocr_ms,
                parse_ms,
            ) = await run_in_threadpool(
                _run_ocr_pipeline,
                sanitized_bytes=sanitized_bytes,
                max_dim=settings.ocr_max_image_dim,
                ocr_service=ocr_service,
                default_currency=default_currency,
            )
            engine_label = ocr_service.engine_name

    total_ms = round((time.perf_counter() - total_start) * 1000.0, 2)
    record_stage_timing("preprocess_ms", preprocess_ms)
    record_stage_timing("ocr_ms", ocr_ms)
    record_stage_timing("parse_ms", parse_ms)

    response = ScanImageResponse(
        image_sha256=doc_sha256,
        cached=False,
        engine=engine_label,
        image_width=width,
        image_height=height,
        stored_filename=filename,
        raw_text=raw_text,
        raw_rows=raw_rows,
        items=items,
        metadata=metadata,  # type: ignore[arg-type]
        timings=ScanTimings(
            preprocess_ms=preprocess_ms,
            ocr_ms=ocr_ms,
            parse_ms=parse_ms,
            total_ms=total_ms,
        ),
    )

    await run_in_threadpool(_save_cached_scan, engine, response)
    return response
