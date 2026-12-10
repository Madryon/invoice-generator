"""Concurrency semaphore for heavy OCR/PDF tasks and in-memory token-bucket rate limiter."""

from __future__ import annotations

import asyncio
import threading
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from backend.core.errors import TooManyRequestsError, error_payload


class BoundedAsyncGate:
    """Async semaphore with fast-fail timeout returning 429 Too Many Requests."""

    def __init__(self, limit: int, acquire_timeout_sec: float = 0.1) -> None:
        self._limit = limit
        self._timeout = acquire_timeout_sec
        self._semaphore = asyncio.Semaphore(limit)
        self._active = 0
        self._lock = threading.Lock()

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        with self._lock:
            return self._active

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[None]:
        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self._timeout)
        except asyncio.TimeoutError as exc:
            raise TooManyRequestsError(
                detail="OCR worker queue is full; please retry shortly",
                retry_after=2,
            ) from exc

        with self._lock:
            self._active += 1
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
            self._semaphore.release()


class TokenBucketStore:
    """Thread-safe in-memory token bucket keyed by client IP (no Redis)."""

    def __init__(self, capacity: int, refill_per_sec: float) -> None:
        self.capacity = float(capacity)
        self.refill_per_sec = float(refill_per_sec)
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def consume(self, key: str, tokens: float = 1.0) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            current_tokens, last_ts = self._buckets.get(key, (self.capacity, now))
            elapsed = max(0.0, now - last_ts)
            current_tokens = min(self.capacity, current_tokens + elapsed * self.refill_per_sec)
            if current_tokens >= tokens:
                self._buckets[key] = (current_tokens - tokens, now)
                # Periodic lightweight prune if map grows large
                if len(self._buckets) > 4096:
                    cutoff = now - 300.0
                    self._buckets = {k: v for k, v in self._buckets.items() if v[1] >= cutoff}
                return True, 0
            deficit = tokens - current_tokens
            retry_after = max(1, int(deficit / self.refill_per_sec) + 1)
            self._buckets[key] = (current_tokens, now)
            return False, retry_after


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Optional local in-memory rate-limit middleware."""

    def __init__(
        self,
        app,
        *,
        enabled: bool,
        capacity: int,
        refill_per_sec: float,
        exempt_paths: tuple[str, ...] = ("/api/health", "/docs", "/openapi.json", "/static"),
    ) -> None:
        super().__init__(app)
        self.enabled = enabled
        self.exempt_paths = exempt_paths
        self.store = TokenBucketStore(capacity=capacity, refill_per_sec=refill_per_sec)

    async def dispatch(self, request: Request, call_next) -> Response:
        if not self.enabled or any(request.url.path.startswith(p) for p in self.exempt_paths):
            return await call_next(request)

        client_ip = request.client.host if request.client else "127.0.0.1"
        allowed, retry_after = self.store.consume(client_ip)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content=error_payload("rate_limit_exceeded", "Rate limit exceeded; slow down requests"),
                headers={"Retry-After": str(retry_after)},
            )
        return await call_next(request)
