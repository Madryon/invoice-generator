"""Consistent application exceptions and global FastAPI exception handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.core.logging import get_request_id

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Base domain error producing `{error, detail, request_id}` JSON responses."""

    def __init__(
        self,
        error: str,
        detail: Any,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(str(detail))
        self.error = error
        self.detail = detail
        self.status_code = status_code
        self.headers = headers or {}


class NotFoundError(AppError):
    def __init__(self, detail: str = "Resource not found") -> None:
        super().__init__("not_found", detail, status_code=status.HTTP_404_NOT_FOUND)


class ConflictError(AppError):
    def __init__(self, detail: str = "Resource conflict") -> None:
        super().__init__("conflict", detail, status_code=status.HTTP_409_CONFLICT)


class ValidationAppError(AppError):
    def __init__(self, detail: Any) -> None:
        super().__init__("validation_error", detail, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)


class PayloadTooLargeError(AppError):
    def __init__(self, detail: str = "Uploaded file exceeds size limit") -> None:
        super().__init__("payload_too_large", detail, status_code=status.HTTP_413_CONTENT_TOO_LARGE)


class TooManyRequestsError(AppError):
    def __init__(self, detail: str = "Too many concurrent requests", retry_after: int = 2) -> None:
        super().__init__(
            "too_many_requests",
            detail,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
        )


class ServiceUnavailableError(AppError):
    def __init__(self, detail: str = "Service unavailable") -> None:
        super().__init__("service_unavailable", detail, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


def error_payload(error: str, detail: Any) -> dict[str, Any]:
    return {
        "error": error,
        "detail": detail,
        "request_id": get_request_id(),
    }


def register_exception_handlers(app: FastAPI) -> None:
    """Attach uniform `{error, detail, request_id}` handlers to the FastAPI app."""

    @app.exception_handler(AppError)
    async def _handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=jsonable_encoder(error_payload(exc.error, exc.detail)),
            headers=exc.headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=jsonable_encoder(error_payload("http_error", exc.detail)),
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=jsonable_encoder(error_payload("validation_error", exc.errors())),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=error_payload("internal_error", "An unexpected internal error occurred"),
        )
