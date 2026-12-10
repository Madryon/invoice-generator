"""Health check endpoint reporting OCR, PDF, DB, and offline model state."""

from __future__ import annotations

import time

from fastapi import APIRouter, Request
from sqlalchemy import text

from backend.core.limits import BoundedAsyncGate
from backend.schemas.health import HealthResponse
from backend.services.ocr import OCRService
from backend.services.pdf import PDFService

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health_check(request: Request) -> HealthResponse:
    ocr_service: OCRService = request.app.state.ocr_service
    pdf_service: PDFService = request.app.state.pdf_service
    ocr_gate: BoundedAsyncGate = request.app.state.ocr_gate
    engine = request.app.state.engine
    started_at: float = getattr(request.app.state, "started_at", time.monotonic())

    db_status = "ok"
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        db_status = "error"

    cached_artifacts = sum(
        1 for p in pdf_service.pdf_cache_dir.iterdir() if p.is_file()
    ) if pdf_service.pdf_cache_dir.exists() else 0

    overall = "ok" if db_status == "ok" else "degraded"
    return HealthResponse(
        status=overall,
        ocr_engine=ocr_service.engine_name,
        model_loaded=ocr_service.model_loaded,
        model_error=ocr_service.model_error,
        onnx_available=ocr_service.onnx_available,
        pdf_engine=pdf_service.active_engine,
        weasyprint_available=pdf_service.weasyprint_available,
        db_status=db_status,
        offline_mode=True,
        ocr_concurrency_limit=ocr_gate.limit,
        ocr_active_jobs=ocr_gate.active,
        uptime_seconds=round(max(0.0, time.monotonic() - started_at), 2),
        cached_artifacts=cached_artifacts,
    )
