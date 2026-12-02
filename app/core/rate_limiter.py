"""In-memory sliding-window rate limiter with path exemptions for ShefaGuide AI."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Iterable
from threading import Lock
from typing import NamedTuple

from starlette.requests import Request

from app.core.config import DEFAULT_RATE_LIMIT_EXEMPT_PATHS, settings

AUTH_PATH_PREFIXES: tuple[str, ...] = (
    "/auth",
    "/api/v1/auth",
    "/login",
    "/logout",
    "/register",
    "/token",
)

DASHBOARD_PATH_PREFIXES: tuple[str, ...] = (
    "/escalations",
    "/api/v1/escalations",
    "/audit-logs",
    "/api/v1/audit-logs",
    "/traceability",
    "/api/v1/traceability",
)

HEALTH_PATH_PREFIXES: tuple[str, ...] = (
    "/health",
    "/api/v1/health",
    "/docs",
    "/openapi.json",
    "/redoc",
)


class RateLimitResult(NamedTuple):
    """Result details of a rate-limit check."""

    allowed: bool
    retry_after: int
    current_requests: int
    max_requests: int


def normalize_path(path: str | None) -> str:
    """Normalize a URL path for deterministic prefix matching."""
    raw = (path or "").strip()
    if not raw:
        return "/"
    if "?" in raw:
        raw = raw.split("?", 1)[0]
    if raw != "/" and raw.endswith("/"):
        raw = raw.rstrip("/")
    return raw or "/"


def is_exempt_path(
    path: str | None,
    exempt_prefixes: Iterable[str] | None = None,
) -> bool:
    """Return True if `path` targets an exempted auth, health, or dashboard refresh route."""
    norm = normalize_path(path)
    prefixes = (
        exempt_prefixes
        if exempt_prefixes is not None
        else getattr(settings, "RATE_LIMIT_EXEMPT_PATHS", DEFAULT_RATE_LIMIT_EXEMPT_PATHS)
    )
    for prefix in prefixes:
        norm_prefix = normalize_path(prefix)
        if norm_prefix == "/":
            if norm == "/":
                return True
            continue
        if norm == norm_prefix or norm.startswith(f"{norm_prefix}/"):
            return True
    return False


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter enforcing request quotas."""

    def __init__(
        self,
        requests_per_window: int | None = None,
        window_seconds: int | None = None,
        exempt_paths: Iterable[str] | None = None,
    ) -> None:
        self._requests_per_window = requests_per_window
        self._window_seconds = window_seconds
        self._exempt_paths = list(exempt_paths) if exempt_paths is not None else None
        self._history: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()
        self._op_count = 0

    @property
    def requests_per_window(self) -> int:
        raw = (
            self._requests_per_window
            if self._requests_per_window is not None
            else settings.RATE_LIMIT_REQUESTS
        )
        return max(1, int(raw))

    @requests_per_window.setter
    def requests_per_window(self, value: int | None) -> None:
        self._requests_per_window = value

    @property
    def window_seconds(self) -> int:
        raw = (
            self._window_seconds
            if self._window_seconds is not None
            else settings.RATE_LIMIT_WINDOW_SECONDS
        )
        return max(1, int(raw))

    @window_seconds.setter
    def window_seconds(self, value: int | None) -> None:
        self._window_seconds = value

    @property
    def exempt_paths(self) -> list[str]:
        if self._exempt_paths is not None:
            return self._exempt_paths
        return list(
            getattr(settings, "RATE_LIMIT_EXEMPT_PATHS", DEFAULT_RATE_LIMIT_EXEMPT_PATHS)
        )

    def is_exempt_path(self, path: str | None) -> bool:
        """Return True if the request path is exempt from sliding-window throttling."""
        return is_exempt_path(path, exempt_prefixes=self.exempt_paths)

    def _evict_expired(self, timestamps: deque[float], cutoff: float) -> None:
        while timestamps and timestamps[0] <= cutoff:
            timestamps.popleft()

    def _prune_stale_clients(self, cutoff: float) -> None:
        stale_keys = [
            key
            for key, ts in self._history.items()
            if not ts or ts[-1] <= cutoff
        ]
        for key in stale_keys:
            self._history.pop(key, None)

    def is_allowed(
        self,
        client_id: str,
        path: str | None = None,
        *,
        limit_override: int | None = None,
    ) -> tuple[bool, int]:
        """Check whether a request from client_id is permitted within the sliding window.

        Exempted paths (auth, health, dashboard refresh) immediately return `(True, 0)`.

        Returns:
            (allowed: bool, retry_after_seconds: int)
        """
        if path is not None and self.is_exempt_path(path):
            return True, 0

        limit = max(1, int(limit_override)) if limit_override is not None else self.requests_per_window
        window = self.window_seconds
        now = time.monotonic()
        cutoff = now - window

        with self._lock:
            self._op_count += 1
            if self._op_count % 256 == 0:
                self._prune_stale_clients(cutoff)

            timestamps = self._history[client_id]
            self._evict_expired(timestamps, cutoff)

            if len(timestamps) >= limit:
                earliest = timestamps[0]
                retry_after = max(1, int(window - (now - earliest) + 1))
                return False, retry_after

            timestamps.append(now)
            return True, 0

    def is_request_allowed(
        self,
        request: Request,
        *,
        client_id: str | None = None,
        limit_override: int | None = None,
    ) -> tuple[bool, int]:
        """Evaluate rate limit for a Starlette/FastAPI `Request`, skipping exempt paths."""
        path = request.url.path if request.url else "/"
        if self.is_exempt_path(path):
            return True, 0
        resolved_client = client_id or extract_client_ip(request)
        return self.is_allowed(resolved_client, path=path, limit_override=limit_override)

    def check(
        self,
        client_id: str,
        path: str | None = None,
        *,
        limit_override: int | None = None,
    ) -> RateLimitResult:
        """Inspect and record rate limit status for client_id."""
        limit = max(1, int(limit_override)) if limit_override is not None else self.requests_per_window
        if path is not None and self.is_exempt_path(path):
            return RateLimitResult(
                allowed=True,
                retry_after=0,
                current_requests=0,
                max_requests=limit,
            )

        allowed, retry_after = self.is_allowed(
            client_id, path=path, limit_override=limit_override
        )
        with self._lock:
            count = len(self._history[client_id])
        return RateLimitResult(
            allowed=allowed,
            retry_after=retry_after,
            current_requests=count,
            max_requests=limit,
        )

    def check_request(
        self,
        request: Request,
        *,
        client_id: str | None = None,
        limit_override: int | None = None,
    ) -> RateLimitResult:
        """Inspect and record rate limit status for an incoming Starlette/FastAPI `Request`."""
        path = request.url.path if request.url else "/"
        resolved_client = client_id or extract_client_ip(request)
        return self.check(resolved_client, path=path, limit_override=limit_override)

    def reset(self, client_id: str | None = None) -> None:
        """Reset tracking history across all clients or for a specific client_id."""
        with self._lock:
            if client_id is None:
                self._history.clear()
            else:
                self._history.pop(client_id, None)


def extract_client_ip(request: Request) -> str:
    """Extract client IP address from request headers or socket address."""
    # Check X-Forwarded-For (first IP in chain is original client)
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        client_ip = forwarded.split(",")[0].strip()
        if client_ip:
            return client_ip

    # Check X-Real-IP
    real_ip = request.headers.get("x-real-ip")
    if real_ip and real_ip.strip():
        return real_ip.strip()

    # Fallback to direct client host
    if request.client and request.client.host:
        return request.client.host

    return "127.0.0.1"


# Default module-level rate limiter singleton
rate_limiter = SlidingWindowRateLimiter()

__all__ = [
    "AUTH_PATH_PREFIXES",
    "DASHBOARD_PATH_PREFIXES",
    "HEALTH_PATH_PREFIXES",
    "RateLimitResult",
    "SlidingWindowRateLimiter",
    "extract_client_ip",
    "is_exempt_path",
    "normalize_path",
    "rate_limiter",
]
