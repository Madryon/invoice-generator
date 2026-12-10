"""Health endpoint response schema."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: str
    ocr_engine: str
    model_loaded: bool
    model_error: Optional[str] = None
    onnx_available: bool
    pdf_engine: str
    weasyprint_available: bool
    db_status: str
    offline_mode: bool
    ocr_concurrency_limit: int
    ocr_active_jobs: int
    uptime_seconds: float = 0.0
    cached_artifacts: int = 0
