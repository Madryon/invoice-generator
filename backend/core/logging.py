"""Structured logging with per-request correlation IDs and stage timings."""

from __future__ import annotations

import contextvars
import json
import logging
import sys
import time
from datetime import datetime, timezone
from typing import Any


request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
stage_timings_ctx: contextvars.ContextVar[dict[str, float] | None] = contextvars.ContextVar(
    "stage_timings", default=None
)


def get_request_id() -> str:
    return request_id_ctx.get()


def reset_stage_timings() -> dict[str, float]:
    timings: dict[str, float] = {}
    stage_timings_ctx.set(timings)
    return timings


def record_stage_timing(stage_name: str, elapsed_ms: float) -> None:
    timings = stage_timings_ctx.get()
    if timings is not None:
        timings[stage_name] = round(elapsed_ms, 2)


def get_stage_timings() -> dict[str, float]:
    timings = stage_timings_ctx.get()
    return dict(timings) if timings else {}


class StageTimer:
    """Context manager recording elapsed milliseconds into request context."""

    def __init__(self, stage_name: str) -> None:
        self.stage_name = stage_name
        self.start = 0.0
        self.elapsed_ms = 0.0

    def __enter__(self) -> "StageTimer":
        self.start = time.perf_counter()
        return self

    def __exit__(self, *_: Any) -> None:
        self.elapsed_ms = (time.perf_counter() - self.start) * 1000.0
        record_stage_timing(self.stage_name, self.elapsed_ms)


class JsonFormatter(logging.Formatter):
    """Emit structured single-line JSON logs with request_id and optional extras."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "request_id": getattr(record, "request_id", get_request_id()),
            "msg": record.getMessage(),
        }
        for key in ("method", "path", "status_code", "duration_ms", "timings"):
            val = getattr(record, key, None)
            if val is not None:
                payload[key] = val
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger for structured JSON output."""
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers.clear()
    root.addHandler(handler)
    # Keep noisy third-party loggers reasonable
    for noisy in ("uvicorn.access", "PIL", "easyocr", "fontTools"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
