"""FastAPI application factory, lifespan singletons, middleware, and offline Swagger UI."""

from __future__ import annotations

import asyncio
import gzip
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import (
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.core.security import enforce_offline_env

# Enforce offline HuggingFace/Transformers flags before any ML library can be imported.
enforce_offline_env()

from backend.config import Settings, get_settings
from backend.core.errors import register_exception_handlers
from backend.core.limits import BoundedAsyncGate, RateLimitMiddleware
from backend.core.logging import (
    configure_logging,
    get_stage_timings,
    request_id_ctx,
    reset_stage_timings,
)
from backend.db.engine import create_db_engine
from backend.db.migrations import init_db
from backend.routers import clients, health, invoices, pdf, profile, scan
from backend.services.cleanup import maintenance_loop
from backend.services.image_pipeline import configure_opencv_threads
from backend.services.ocr import OCRService
from backend.services.pdf import PDFService

logger = logging.getLogger(__name__)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attach correlation request_id, record stage timings, and emit structured access logs."""

    async def dispatch(self, request: Request, call_next) -> Response:
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:16]
        token = request_id_ctx.set(req_id)
        reset_stage_timings()
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            duration_ms = round((time.perf_counter() - start) * 1000.0, 2)
            timings = get_stage_timings()
            logger.info(
                "http_request",
                extra={
                    "request_id": req_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": status_code,
                    "duration_ms": duration_ms,
                    "timings": timings if timings else None,
                },
            )
            request_id_ctx.reset(token)


class StaticCacheHeaderMiddleware:
    """Attach long-lived Cache-Control headers for vendored offline `/static` assets."""

    def __init__(self, app: ASGIApp, max_age: int = 86400) -> None:
        self.app = app
        self.cache_value = f"public, max-age={max_age}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope.get("path", "").startswith("/static/"):
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=list(message.get("headers", [])))
                if "cache-control" not in headers:
                    headers["Cache-Control"] = self.cache_value
                message = {
                    "type": "http.response.start",
                    "status": message["status"],
                    "headers": headers.raw,
                }
            await send(message)

        await self.app(scope, receive, send_wrapper)


class JsonOnlyGZipMiddleware:
    """
    Pure ASGI GZip middleware that compresses ONLY `application/json` responses,
    leaving PDF FileResponse, CSV streams, and static assets untouched.
    """

    def __init__(self, app: ASGIApp, minimum_size: int = 500, compresslevel: int = 6) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_headers = Headers(scope=scope)
        if "gzip" not in req_headers.get("accept-encoding", "").lower():
            await self.app(scope, receive, send)
            return

        start_message: Message | None = None
        body_chunks: list[bytes] = []
        pass_through = False

        async def send_wrapper(message: Message) -> None:
            nonlocal start_message, pass_through

            if message["type"] == "http.response.start":
                headers = Headers(raw=message.get("headers", []))
                content_type = headers.get("content-type", "").lower()
                content_encoding = headers.get("content-encoding", "")
                if not content_type.startswith("application/json") or content_encoding:
                    pass_through = True
                    await send(message)
                else:
                    start_message = message
                return

            if message["type"] == "http.response.body":
                if pass_through:
                    await send(message)
                    return

                chunk = message.get("body", b"")
                if chunk:
                    body_chunks.append(chunk)
                if message.get("more_body", False):
                    return

                assert start_message is not None
                full_body = b"".join(body_chunks)
                mutable_headers = MutableHeaders(raw=list(start_message.get("headers", [])))
                mutable_headers.add_vary_header("Accept-Encoding")

                if len(full_body) >= self.minimum_size:
                    compressed = gzip.compress(full_body, compresslevel=self.compresslevel)
                    mutable_headers["Content-Encoding"] = "gzip"
                    mutable_headers["Content-Length"] = str(len(compressed))
                    out_body = compressed
                else:
                    mutable_headers["Content-Length"] = str(len(full_body))
                    out_body = full_body

                await send(
                    {
                        "type": "http.response.start",
                        "status": start_message["status"],
                        "headers": mutable_headers.raw,
                    }
                )
                await send({"type": "http.response.body", "body": out_body, "more_body": False})
                return

            await send(message)

        await self.app(scope, receive, send_wrapper)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory creating a configured FastAPI instance."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        enforce_offline_env()
        cfg.upload_dir.mkdir(parents=True, exist_ok=True)
        cfg.pdf_cache_dir.mkdir(parents=True, exist_ok=True)
        cfg.model_dir.mkdir(parents=True, exist_ok=True)
        configure_opencv_threads(cfg.opencv_num_threads)

        engine = create_db_engine(cfg)
        init_db(engine, default_prefix=cfg.default_invoice_prefix)

        ocr_service = OCRService(cfg)
        pdf_service = PDFService(cfg)
        ocr_gate = BoundedAsyncGate(
            limit=cfg.ocr_concurrency_limit,
            acquire_timeout_sec=cfg.ocr_queue_timeout_sec,
        )

        # Load and warm up heavy OCR & PDF singletons off the event loop
        await run_in_threadpool(ocr_service.initialize)
        await run_in_threadpool(pdf_service.initialize)

        app_instance.state.settings = cfg
        app_instance.state.engine = engine
        app_instance.state.ocr_service = ocr_service
        app_instance.state.pdf_service = pdf_service
        app_instance.state.ocr_gate = ocr_gate
        app_instance.state.started_at = time.monotonic()

        stop_event = asyncio.Event()
        maintenance_task = asyncio.create_task(
            maintenance_loop(cfg, engine, stop_event),
            name="invoice-maker-maintenance",
        )

        try:
            yield
        finally:
            stop_event.set()
            maintenance_task.cancel()
            try:
                await maintenance_task
            except asyncio.CancelledError:
                pass
            engine.dispose()

    app_instance = FastAPI(
        title=cfg.app_name,
        version="1.0.0",
        description="Self-hosted, fully offline Invoice & Bill Maker API",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    # Global exception handlers (`{error, detail, request_id}`)
    register_exception_handlers(app_instance)

    # Middleware order: outer executes first
    app_instance.add_middleware(StaticCacheHeaderMiddleware, max_age=86400)
    app_instance.add_middleware(JsonOnlyGZipMiddleware, minimum_size=500)
    app_instance.add_middleware(
        RateLimitMiddleware,
        enabled=cfg.rate_limit_enabled,
        capacity=cfg.rate_limit_capacity,
        refill_per_sec=cfg.rate_limit_refill_per_sec,
    )
    app_instance.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Request-ID"],
    )
    app_instance.add_middleware(RequestContextMiddleware)

    # Routers
    app_instance.include_router(health.router)
    app_instance.include_router(scan.router)
    app_instance.include_router(invoices.router)
    app_instance.include_router(pdf.router)
    app_instance.include_router(profile.router)
    app_instance.include_router(clients.router)

    # Vendored static assets & offline Swagger UI
    if cfg.static_dir.exists():
        app_instance.mount("/static", StaticFiles(directory=str(cfg.static_dir)), name="static")

    @app_instance.get("/", include_in_schema=False)
    async def web_app_home() -> FileResponse:
        return FileResponse(cfg.templates_dir / "app.html", media_type="text/html; charset=utf-8")

    @app_instance.get("/api", include_in_schema=False)
    async def api_index() -> JSONResponse:
        return JSONResponse(
            {
                "service": cfg.app_name,
                "status": "ok",
                "docs": "/docs",
                "openapi": "/openapi.json",
                "health": "/api/health",
            }
        )

    @app_instance.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        icon_path = cfg.swagger_dir / "favicon-32x32.png"
        if icon_path.exists():
            return FileResponse(icon_path, media_type="image/png")
        return JSONResponse(status_code=404, content={"error": "not_found", "detail": "Not Found", "request_id": "-"})

    @app_instance.get("/docs", include_in_schema=False)
    async def offline_swagger_ui() -> HTMLResponse:
        return get_swagger_ui_html(
            openapi_url=app_instance.openapi_url or "/openapi.json",
            title=f"{cfg.app_name} - API Docs",
            oauth2_redirect_url="/docs/oauth2-redirect",
            swagger_js_url="/static/swagger/swagger-ui-bundle.js",
            swagger_css_url="/static/swagger/swagger-ui.css",
            swagger_favicon_url="/static/swagger/favicon-32x32.png",
        )

    @app_instance.get("/docs/oauth2-redirect", include_in_schema=False)
    async def swagger_ui_redirect() -> HTMLResponse:
        return get_swagger_ui_oauth2_redirect_html()

    return app_instance


app = create_app()
