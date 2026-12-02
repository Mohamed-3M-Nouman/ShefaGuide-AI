"""In-memory sliding-window rate limiter with tiered path routing for ShefaGuide AI."""

from __future__ import annotations

import time
from collections import OrderedDict, deque
from collections.abc import Iterable
from threading import Lock
from typing import NamedTuple

from starlette.requests import Request

from app.core.config import DEFAULT_RATE_LIMIT_EXEMPT_PATHS, settings

DEFAULT_MAX_CLIENTS = 10_000
_PRUNE_INTERVAL_OPS = 256

AUTH_PATH_PREFIXES: tuple[str, ...] = (
    "/api/v1/auth/login",
    "/api/v1/auth/signup",
    "/auth/login",
    "/auth/signup",
    "/auth",
    "/api/v1/auth",
    "/login",
    "/logout",
    "/register",
    "/token",
)

DASHBOARD_PATH_PREFIXES: tuple[str, ...] = (
    "/api/v1/escalations",
    "/escalations",
    "/api/v1/audit-logs",
    "/audit-logs",
    "/api/v1/admin/errors",
    "/admin/errors",
    "/api/v1/auth/me",
    "/auth/me",
    "/api/v1/traceability",
    "/traceability",
)

HEALTH_PATH_PREFIXES: tuple[str, ...] = (
    "/health",
    "/api/v1/health",
    "/docs",
    "/openapi.json",
    "/redoc",
)

_CORE_EXEMPT_PATHS: tuple[str, ...] = (
    "/health",
    "/api/v1/health",
    "/escalations/stream",
    "/api/v1/escalations/stream",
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
    if not raw.startswith("/"):
        raw = f"/{raw}"
    while "//" in raw:
        raw = raw.replace("//", "/")
    if raw != "/" and raw.endswith("/"):
        raw = raw.rstrip("/")
    return raw or "/"


def _matches_any_prefix(norm_path: str, prefixes: Iterable[str]) -> bool:
    for prefix in prefixes:
        norm_prefix = normalize_path(prefix)
        if norm_prefix == "/":
            if norm_path == "/":
                return True
            continue
        if norm_path == norm_prefix or norm_path.startswith(f"{norm_prefix}/"):
            return True
    return False


def is_exempt_path(
    path: str | None,
    exempt_prefixes: Iterable[str] | None = None,
) -> bool:
    """Return True if `path` targets an exempted health, SSE stream, or docs route.

    Auth paths (including `/auth/*`, `/api/v1/auth/*`, `/login`, `/register`, `/token`)
    are never treated as exempt, even if present in legacy exempt lists.
    """
    norm = normalize_path(path)
    # Explicitly prevent auth & profile endpoints from being bypassed by legacy exempt lists
    if _matches_any_prefix(norm, AUTH_PATH_PREFIXES):
        return False

    if exempt_prefixes is not None:
        prefixes: Iterable[str] = exempt_prefixes
    else:
        configured = getattr(settings, "RATE_LIMIT_EXEMPT_PATHS", DEFAULT_RATE_LIMIT_EXEMPT_PATHS)
        prefixes = (*_CORE_EXEMPT_PATHS, *configured)

    return _matches_any_prefix(norm, prefixes)


def _classify_tier(path: str | None) -> str:
    """Classify a normalized path into 'dashboard', 'auth', or 'general'."""
    if path is None:
        return "general"
    norm = normalize_path(path)
    # Match dashboard/profile routes (including /api/v1/auth/me) BEFORE auth brute-force prefixes
    if _matches_any_prefix(norm, DASHBOARD_PATH_PREFIXES):
        return "dashboard"
    if _matches_any_prefix(norm, AUTH_PATH_PREFIXES):
        return "auth"
    return "general"


def get_limit_for_path(
    path: str | None,
    default_limit: int | None = None,
) -> int | None:
    """Return the configured per-window quota for `path`, or None if `path` is exempt."""
    if path is not None and is_exempt_path(path):
        return None
    tier = _classify_tier(path)
    if tier == "dashboard":
        raw = getattr(settings, "RATE_LIMIT_DASHBOARD_REQUESTS", 120)
        return max(1, int(raw))
    if tier == "auth":
        raw = getattr(settings, "RATE_LIMIT_AUTH_REQUESTS", 30)
        return max(1, int(raw))
    raw = default_limit if default_limit is not None else settings.RATE_LIMIT_REQUESTS
    return max(1, int(raw))


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter enforcing tiered request quotas."""

    def __init__(
        self,
        requests_per_window: int | None = None,
        window_seconds: int | None = None,
        exempt_paths: Iterable[str] | None = None,
        max_clients: int = DEFAULT_MAX_CLIENTS,
    ) -> None:
        self._requests_per_window = requests_per_window
        self._window_seconds = window_seconds
        self._exempt_paths = list(exempt_paths) if exempt_paths is not None else None
        self._max_clients = max(1, int(max_clients))
        self._history: OrderedDict[str, deque[float]] = OrderedDict()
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
    def max_clients(self) -> int:
        return self._max_clients

    @property
    def exempt_paths(self) -> list[str]:
        if self._exempt_paths is not None:
            return self._exempt_paths
        configured = getattr(settings, "RATE_LIMIT_EXEMPT_PATHS", DEFAULT_RATE_LIMIT_EXEMPT_PATHS)
        return list(dict.fromkeys([*_CORE_EXEMPT_PATHS, *configured]))

    def is_exempt_path(self, path: str | None) -> bool:
        """Return True if the request path is exempt from sliding-window throttling."""
        return is_exempt_path(path, exempt_prefixes=self.exempt_paths)

    def get_limit_for_path(self, path: str | None) -> int | None:
        """Return the effective per-window limit for `path`, or None if exempt."""
        if path is not None and self.is_exempt_path(path):
            return None
        return get_limit_for_path(path, default_limit=self.requests_per_window)

    def _resolve_bucket_and_limit(
        self,
        client_id: str,
        path: str | None = None,
        *,
        limit_override: int | None = None,
    ) -> tuple[str, int]:
        tier = _classify_tier(path)
        if tier == "dashboard":
            bucket_key = f"dashboard:{client_id}"
            tier_limit = max(1, int(getattr(settings, "RATE_LIMIT_DASHBOARD_REQUESTS", 120)))
        elif tier == "auth":
            bucket_key = f"auth:{client_id}"
            tier_limit = max(1, int(getattr(settings, "RATE_LIMIT_AUTH_REQUESTS", 30)))
        else:
            bucket_key = client_id
            tier_limit = self.requests_per_window

        limit = max(1, int(limit_override)) if limit_override is not None else tier_limit
        return bucket_key, limit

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

    def _evaluate(
        self,
        client_id: str,
        path: str | None = None,
        *,
        limit_override: int | None = None,
    ) -> RateLimitResult:
        if path is not None and self.is_exempt_path(path):
            fallback_limit = (
                max(1, int(limit_override))
                if limit_override is not None
                else self.requests_per_window
            )
            return RateLimitResult(
                allowed=True,
                retry_after=0,
                current_requests=0,
                max_requests=fallback_limit,
            )

        bucket_key, limit = self._resolve_bucket_and_limit(
            client_id, path=path, limit_override=limit_override
        )
        window = self.window_seconds
        now = time.monotonic()
        cutoff = now - window

        with self._lock:
            self._op_count += 1
            if self._op_count % _PRUNE_INTERVAL_OPS == 0:
                self._prune_stale_clients(cutoff)

            timestamps = self._history.get(bucket_key)
            if timestamps is None:
                if len(self._history) >= self._max_clients:
                    self._prune_stale_clients(cutoff)
                    while len(self._history) >= self._max_clients and self._history:
                        self._history.popitem(last=False)
                timestamps = deque()
                self._history[bucket_key] = timestamps
            else:
                self._history.move_to_end(bucket_key)

            self._evict_expired(timestamps, cutoff)

            if len(timestamps) >= limit:
                earliest = timestamps[0]
                retry_after = max(1, int(window - (now - earliest) + 1))
                return RateLimitResult(
                    allowed=False,
                    retry_after=retry_after,
                    current_requests=len(timestamps),
                    max_requests=limit,
                )

            timestamps.append(now)
            return RateLimitResult(
                allowed=True,
                retry_after=0,
                current_requests=len(timestamps),
                max_requests=limit,
            )

    def is_allowed(
        self,
        client_id: str,
        path: str | None = None,
        *,
        limit_override: int | None = None,
    ) -> tuple[bool, int]:
        """Check whether a request from client_id is permitted within the sliding window.

        Exempted paths (health, SSE stream, docs) immediately return `(True, 0)`.
        Dashboard/profile and auth routes use isolated per-tier buckets and quotas.

        Returns:
            (allowed: bool, retry_after_seconds: int)
        """
        result = self._evaluate(client_id, path=path, limit_override=limit_override)
        return result.allowed, result.retry_after

    def is_request_allowed(
        self,
        request: Request,
        *,
        client_id: str | None = None,
        limit_override: int | None = None,
    ) -> tuple[bool, int]:
        """Evaluate rate limit for a Starlette/FastAPI `Request`, skipping exempt paths."""
        path = request.url.path if getattr(request, "url", None) else "/"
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
        return self._evaluate(client_id, path=path, limit_override=limit_override)

    def check_request(
        self,
        request: Request,
        *,
        client_id: str | None = None,
        limit_override: int | None = None,
    ) -> RateLimitResult:
        """Inspect and record rate limit status for an incoming Starlette/FastAPI `Request`."""
        path = request.url.path if getattr(request, "url", None) else "/"
        resolved_client = client_id or extract_client_ip(request)
        return self.check(resolved_client, path=path, limit_override=limit_override)

    def reset(self, client_id: str | None = None) -> None:
        """Reset tracking history across all clients or for a specific client_id."""
        with self._lock:
            if client_id is None:
                self._history.clear()
                self._op_count = 0
            else:
                for key in (
                    client_id,
                    f"dashboard:{client_id}",
                    f"auth:{client_id}",
                ):
                    self._history.pop(key, None)


def extract_client_ip(request: Request) -> str:
    """Extract client IP address from request headers or socket address."""
    headers = getattr(request, "headers", None)
    if headers:
        # Check X-Forwarded-For (first non-empty IP in chain is original client)
        forwarded = headers.get("x-forwarded-for")
        if forwarded:
            for part in str(forwarded).split(","):
                client_ip = part.strip()
                if client_ip:
                    return client_ip

        # Check X-Real-IP
        real_ip = headers.get("x-real-ip")
        if real_ip and str(real_ip).strip():
            return str(real_ip).strip()

    # Fallback to direct client host
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    if host and str(host).strip():
        return str(host).strip()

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
    "get_limit_for_path",
    "is_exempt_path",
    "normalize_path",
    "rate_limiter",
]
