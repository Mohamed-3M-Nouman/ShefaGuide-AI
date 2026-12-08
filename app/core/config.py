"""Centralized application settings and configuration for ShefaGuide AI."""

from __future__ import annotations

import json
import math
import os
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_KEY_PREFIXES: tuple[str, ...] = (
    "your_",
    "changeme",
    "replace_me",
)

DEFAULT_RATE_LIMIT_EXEMPT_PATHS: list[str] = [
    "/health",
    "/api/v1/health",
    "/escalations/stream",
    "/api/v1/escalations/stream",
    "/docs",
    "/openapi.json",
    "/redoc",
]

DEFAULT_ALLOWED_VOICE_FORMATS: list[str] = [
    "webm",
    "wav",
    "mp3",
    "mp4",
    "m4a",
    "ogg",
    "opus",
    "flac",
    "mpeg",
    "mpga",
]


def _is_configured_secret(value: str | None) -> bool:
    """Return True if an API key is non-empty and not an example placeholder."""
    cleaned = (value or "").strip().strip('"').strip("'")
    if not cleaned:
        return False
    lowered = cleaned.lower()
    return not any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_KEY_PREFIXES)


def _parse_str_list(value: Any) -> list[str]:
    """Support comma-separated strings or JSON arrays in environment variables."""
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            except Exception:
                pass
        return [item.strip() for item in stripped.split(",") if item.strip()]
    return value


def _parse_gemini_api_keys() -> list[str]:
    """Parse Gemini API keys from GEMINI_API_KEYS, GEMINI_API_KEY, and GEMINI_API_KEY_* variables.

    Rules:
    - If GEMINI_API_KEYS is set (comma-separated), use those keys preserving order, no duplicates.
    - If GEMINI_API_KEYS is not set, fall back to GEMINI_API_KEY_1, GEMINI_API_KEY_2, etc.
      (only if the base GEMINI_API_KEY is not set, to avoid duplication).
    - If only GEMINI_API_KEY is set (no _N suffix), return [GEMINI_API_KEY].
    - Empty result if no keys are configured.
    - Also handles monkeypatch/test scenarios where GEMINI_API_KEY is set directly on settings.
    """
    settings_obj = globals().get("settings")  # type: ignore[assignment]

    # Step 1: Try GEMINI_API_KEYS (comma-separated) from environment
    keys_str = (os.getenv("GEMINI_API_KEYS") or "").strip()
    if keys_str:
        keys = [k.strip() for k in keys_str.split(",") if k.strip()]
        # Remove duplicates while preserving order
        seen = set()
        unique_keys = []
        for k in keys:
            if k not in seen:
                seen.add(k)
                unique_keys.append(k)
        if unique_keys:
            return unique_keys

    # Step 2: Check if GEMINI_API_KEY is set (from env or settings for monkeypatch compat)
    # When env var is empty (e.g., test monkeypatch scenario), fall back to settings.GEMINI_API_KEY
    base_key_env = (os.getenv("GEMINI_API_KEY") or "").strip()
    base_key_settings = (
        (getattr(settings_obj, "GEMINI_API_KEY", "") or "").strip() if settings_obj else ""
    )
    # Use env var if set, otherwise settings; if both empty, base_key is empty
    base_key = base_key_env or base_key_settings

    # Step 3: Fall back to GEMINI_API_KEY_1, GEMINI_API_KEY_2, ... only if base is not set
    # (from either env or settings)
    if not base_key:
        # No base key set; try numbered fallbacks from environment
        keys: list[str] = []
        i = 1
        while True:
            env_key = f"GEMINI_API_KEY_{i}"
            k = (os.getenv(env_key) or "").strip()
            if not k:
                break
            keys.append(k)
            i += 1
        if keys:
            # Remove duplicates while preserving order
            seen = set()
            unique_keys = []
            for k in keys:
                if k not in seen:
                    seen.add(k)
                    unique_keys.append(k)
            return unique_keys

    # Step 4: Only GEMINI_API_KEY is set (no _N suffixes)
    # Return the base key if no numbered variants override it
    if base_key:
        # Check if any GEMINI_API_KEY_N matches the base key (from env or settings)
        has_numbered = False
        for i in range(1, 20):
            k_env = (os.getenv(f"GEMINI_API_KEY_{i}") or "").strip()
            k_settings = (
                (getattr(settings_obj, f"GEMINI_API_KEY_{i}", "") or "").strip()
                if settings_obj
                else ""
            )
            if k_env == base_key or k_settings == base_key:
                has_numbered = True
                break
        if not has_numbered:
            return [base_key]

    return []


def _parse_gemini_api_keys() -> list[str]:
    """Parse Gemini API keys from GEMINI_API_KEYS, GEMINI_API_KEY, and GEMINI_API_KEY_* variables.

    Rules:
    - If GEMINI_API_KEYS is set (comma-separated), use those keys preserving order, no duplicates.
    - If GEMINI_API_KEYS is not set, fall back to GEMINI_API_KEY_1, GEMINI_API_KEY_2, etc.
      (only if the base GEMINI_API_KEY is not set, to avoid duplication).
    - If only GEMINI_API_KEY is set (no _N suffixes), return [GEMINI_API_KEY].
    - Empty result if no keys are configured.
    """
    # Step 1: Try GEMINI_API_KEYS (comma-separated)
    keys_str = (os.getenv("GEMINI_API_KEYS") or "").strip()
    if keys_str:
        keys = [k.strip() for k in keys_str.split(",") if k.strip()]
        # Remove duplicates while preserving order
        seen = set()
        unique_keys = []
        for k in keys:
            if k not in seen:
                seen.add(k)
                unique_keys.append(k)
        if unique_keys:
            return unique_keys

    # Step 2: Fall back to GEMINI_API_KEY_1, GEMINI_API_KEY_2, ...
    # Only use these if GEMINI_API_KEY (base) is NOT set, to avoid duplication.
    base_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not base_key:
        # No base key set; try numbered fallbacks
        keys: list[str] = []
        i = 1
        while True:
            env_key = f"GEMINI_API_KEY_{i}"
            k = (os.getenv(env_key) or "").strip()
            if not k:
                break
            # Skip if this is just the base key without a number (already handled)
            keys.append(k)
            i += 1
        if keys:
            # Remove duplicates while preserving order
            seen = set()
            unique_keys = []
            for k in keys:
                if k not in seen:
                    seen.add(k)
                    unique_keys.append(k)
            return unique_keys

    # Step 3: Only GEMINI_API_KEY is set (no _N suffixes)
    if base_key and not any(
        f"GEMINI_API_KEY_{i}" == base_key
        or (os.getenv(f"GEMINI_API_KEY_{i}") or "").strip() == base_key
        for i in range(1, 20)
    ):
        return [base_key]

    return []


class Settings(BaseSettings):
    """Centralized application settings for ShefaGuide AI."""

    APP_ENV: str = Field(
        default="development",
        description="Runtime environment; use 'production' to enforce secure deployment settings.",
    )

    # Application Metadata
    APP_NAME: str = Field(
        default="ShefaGuide AI",
        description="Application service name.",
    )
    APP_VERSION: str = Field(
        default="0.1.0",
        description="SemVer application version.",
    )
    PHASE: str = Field(
        default="walking-skeleton",
        description="Deployment or project phase identifier.",
    )

    # API Routing Prefix
    API_V1_PREFIX: str = Field(
        default="/api/v1",
        description="Prefix for API version 1 routes.",
    )

    # CORS Origins Configuration
    CORS_ORIGINS: list[str] = Field(
        default=["http://localhost:3000", "http://localhost:5173"],
        description="Explicit browser origins allowed to call the API.",
    )

    # Sliding-Window Rate Limiting Settings
    RATE_LIMIT: str = Field(
        default="15/minute",
        description="Human-readable / SlowAPI rate limit string.",
    )
    RATE_LIMIT_REQUESTS: int = Field(
        default=15,
        description="Maximum allowed requests per sliding window duration.",
    )
    RATE_LIMIT_WINDOW_SECONDS: int = Field(
        default=60,
        description="Sliding window duration in seconds.",
    )
    RATE_LIMIT_EXEMPT_PATHS: list[str] = Field(
        default_factory=lambda: list(DEFAULT_RATE_LIMIT_EXEMPT_PATHS),
        description="URL path prefixes exempt from rate limiting (health, SSE stream, docs).",
    )
    RATE_LIMIT_DASHBOARD_REQUESTS: int = Field(
        default=120,
        description="Higher request quota per window for dashboard/monitoring endpoints.",
    )
    RATE_LIMIT_AUTH_REQUESTS: int = Field(
        default=30,
        description="Request quota per window for authentication endpoints if rate-limited.",
    )

    # LLM & Agent Settings (Primary: Google Gemini, Secondary Fallback: SovereignEG)
    # Primary key can be set as a single variable or comma-separated list via GEMINI_API_KEYS,
    # OR as fallback variables GEMINI_API_KEY_1, GEMINI_API_KEY_2, etc. (preserving order, no duplicates).
    GEMINI_API_KEYS: str = Field(
        default="",
        description="Comma-separated Google Gemini API keys (e.g. 'key1,key2,key3') or fallback "
        "variables GEMINI_API_KEY_1,GEMINI_API_KEY_2,GEMINI_API_KEY_3 (etc. if set). "
        "Order is preserved; duplicates are removed.",
    )
    GEMINI_MODEL: str = Field(
        default="gemini-3.8-flash",
        description="Default Gemini model identifier.",
    )
    GEMINI_STT_MODEL: str = Field(
        default="gemini-3.8-flash",
        description="Gemini model identifier used for in-memory audio transcription.",
    )
    GEMINI_TTS_MODEL: str = Field(
        default="gemini-3.8-flash-lite-tts",
        description="Default Gemini low-latency TTS model identifier.",
    )
    GEMINI_API_KEY: str = Field(
        default="",
        description="Google Gemini API key (single key, deprecated in favor of GEMINI_API_KEYS). "
        "Falls back to GEMINI_API_KEY_1, GEMINI_API_KEY_2, etc. if GEMINI_API_KEYS not set.",
    )

    @property
    def gemini_api_keys(self) -> list[str]:
        """Return the parsed list of Gemini API keys from environment variables."""
        return _parse_gemini_api_keys()

    SOVEREIGNEG_API_KEY: str = Field(
        default="",
        description="SovereignEG OpenAI-compatible API key for secondary LLM fallback.",
    )
    SOVEREIGNEG_BASE_URL: str = Field(
        default="https://backend.sovereigneg.com/v1",
        description="SovereignEG OpenAI-compatible API base URL.",
    )
    SOVEREIGNEG_MODEL: str = Field(
        default="gemini-3.8-flash",
        description="Default SovereignEG fallback model identifier.",
    )

    # Stage 1 Clinical Triage Reasoner (Gemma 3 12B on SovereignEG)
    GEMMA_REASONER_ENABLED: bool = Field(
        default=True,
        description="Enable Stage 1 domain-locked Gemma 3 12B clinical triage reasoner.",
    )
    GEMMA_REASONER_BASE_URL: str = Field(
        default="https://backend.sovereigneg.com/v1",
        description="OpenAI-compatible base URL for Stage 1 Gemma reasoner (falls back to SOVEREIGNEG_BASE_URL).",
    )
    GEMMA_REASONER_API_KEY: str = Field(
        default="",
        description="Optional Stage 1 Gemma reasoner API key; falls back to SOVEREIGNEG_API_KEY when unset.",
    )
    GEMMA_REASONER_MODEL: str = Field(
        default="gemma-3-12b-it",
        description="Stage 1 clinical triage reasoner model identifier.",
    )
    GEMMA_REASONER_TIMEOUT: float = Field(
        default=10.0,
        description="HTTP timeout in seconds for Stage 1 Gemma reasoner (clamped [1.0, 30.0]).",
    )
    GEMMA_REASONER_MAX_TOKENS: int = Field(
        default=512,
        description="Max completion tokens for Stage 1 Gemma reasoner (clamped [128, 1024]).",
    )

    # LangSmith Observability & LangGraph Tracing Settings
    LANGCHAIN_TRACING_V2: bool = Field(
        default=False,
        description="Enable LangSmith v2 tracing for LangGraph & Gemini when API key is set.",
    )
    LANGCHAIN_API_KEY: str = Field(
        default="",
        description="LangSmith API key used by LangGraph/LangChain runtime tracing.",
    )
    LANGCHAIN_PROJECT: str = Field(
        default="shefaguide-ai",
        description="LangSmith project name for ShefaGuide AI traces.",
    )
    LANGCHAIN_ENDPOINT: str = Field(
        default="https://api.smith.langchain.com",
        description="LangSmith tracing endpoint URL.",
    )
    LANGSMITH_TRACING: bool = Field(
        default=False,
        description="Enable LangSmith tracing (modern flag alongside LANGCHAIN_TRACING_V2).",
    )
    LANGSMITH_API_KEY: str = Field(
        default="",
        description="LangSmith API key (falls back to LANGCHAIN_API_KEY).",
    )
    LANGSMITH_PROJECT: str = Field(
        default="",
        description="LangSmith project name (falls back to LANGCHAIN_PROJECT when agent addressing is unset).",
    )
    LANGSMITH_ENDPOINT: str = Field(
        default="",
        description="LangSmith endpoint URL (falls back to LANGCHAIN_ENDPOINT).",
    )
    LANGSMITH_AGENT_ID: str = Field(
        default="",
        description="LangSmith Agent Builder ID for agent-addressed tracing.",
    )
    LANGSMITH_AGENT_ENVIRONMENT: str = Field(
        default="",
        description="LangSmith Agent Builder environment (e.g. local, staging, production).",
    )

    # Vector Database (Qdrant) Settings
    QDRANT_URL: str = Field(
        default="http://localhost:6333",
        description="Qdrant vector database endpoint URL.",
    )
    QDRANT_COLLECTION: str = Field(
        default="shefaguide_medical_chunks",
        description="Qdrant collection name for clinical guideline chunks.",
    )

    SUPERVISOR_API_KEY: str = Field(
        default="", description="Shared secret token for X-Supervisor-Key header."
    )

    # Authentication (JWT) & bootstrap admin account
    JWT_SECRET_KEY: str = Field(
        default="",
        description="HS256 signing secret for access tokens. Required in production; when blank a "
        "random per-process secret is used and supervisor routes stay on legacy key auth.",
    )
    JWT_EXPIRE_MINUTES: int = Field(
        default=10080, description="Access token lifetime (minutes, default 7 days)."
    )
    ADMIN_EMAIL: str = Field(default="", description="Bootstrap admin email (created on startup).")
    ADMIN_PASSWORD: str = Field(default="", description="Bootstrap admin password (8-72 bytes).")
    ADMIN_NAME: str = Field(default="Admin", description="Bootstrap admin display name.")

    # SMTP Settings (Password Reset Email OTP)
    SMTP_HOST: str = Field(
        default="smtp.gmail.com",
        description="SMTP server hostname for transactional emails (e.g. smtp.gmail.com).",
    )
    SMTP_PORT: int = Field(
        default=587,
        description="SMTP server port (587 for STARTTLS, 465 for SSL).",
    )
    SMTP_USER: str = Field(
        default="",
        description="SMTP username / email address.",
    )
    SMTP_PASS: str = Field(
        default="",
        description="SMTP password or Gmail App Password.",
    )
    SMTP_FROM: str = Field(
        default="",
        description="Optional From email address; falls back to SMTP_USER.",
    )

    # Audit Database (PostgreSQL) Settings
    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://shefaguide:shefaguide_secret@localhost:5432/shefaguide_audit",
        description="Async SQLAlchemy PostgreSQL connection URL for Zero-PHI audit logging.",
    )

    # Voice Adapter (STT / TTS) Settings
    STT_PROVIDER: str = Field(
        default="gemini-groq",
        description="Speech-to-Text preference: Gemini audio first with Groq Whisper fallback, or groq-whisper.",
    )
    GROQ_API_KEY: str = Field(
        default="",
        description="Groq API key for Whisper STT audio transcription.",
    )
    STT_API_KEY: str = Field(
        default="",
        description="Optional override API key for STT; falls back to GROQ_API_KEY.",
    )
    GROQ_STT_MODEL: str = Field(
        default="whisper-large-v3",
        description="Groq Speech-to-Text model identifier.",
    )
    GROQ_API_URL: str = Field(
        default="https://api.groq.com/openai/v1/audio/transcriptions",
        description="Groq Whisper STT transcription endpoint URL.",
    )
    GROQ_STT_PROMPT: str = Field(
        default="",
        description="Optional Whisper context prompt for Egyptian Arabic clinical terms.",
    )
    VOICE_TIMEOUT_SECONDS: float = Field(
        default=2.5,
        description="Legacy/baseline voice timeout in seconds (overridden by STT/TTS timeouts when 2.5).",
    )
    VOICE_STT_TIMEOUT_SECONDS: float = Field(
        default=15.0,
        description="Timeout in seconds for Speech-to-Text audio transcription requests.",
    )
    VOICE_TTS_TIMEOUT_SECONDS: float = Field(
        default=15.0,
        description="Timeout in seconds for Text-to-Speech audio synthesis requests.",
    )
    VOICE_MAX_AUDIO_BYTES: int = Field(
        default=25 * 1024 * 1024,
        description="Maximum allowed in-memory audio payload size in bytes (25 MB).",
    )
    VOICE_ALLOWED_FORMATS: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_VOICE_FORMATS),
        description="Supported audio file extensions for STT transcription.",
    )
    TTS_PROVIDER: str = Field(
        default="edge-or-browser-fallback",
        description="Text-to-Speech synthesis provider or fallback strategy.",
    )
    TTS_VOICE: str = Field(
        default="ar-EG-SalmaNeural",
        description="Default Arabic neural voice identifier for Edge TTS.",
    )
    TTS_API_KEY: str = Field(
        default="",
        description="Optional TTS API key (falls back to GROQ_API_KEY for Groq TTS).",
    )
    TTS_API_URL: str = Field(
        default="",
        description="Optional TTS HTTP synthesis endpoint URL (e.g. Groq/OpenAI /audio/speech).",
    )
    TTS_MODEL: str = Field(
        default="playai-tts-arabic",
        description="TTS model identifier for API-based speech synthesis.",
    )
    TTS_RESPONSE_FORMAT: str = Field(
        default="wav",
        description="Desired output audio format for TTS synthesis (wav or mp3).",
    )
    TTS_CHUNK_MAX_CHARS: int = Field(
        default=350,
        description="Maximum characters per TTS synthesis chunk to avoid clipping.",
    )

    @field_validator("GEMMA_REASONER_TIMEOUT", mode="before")
    @classmethod
    def clamp_gemma_reasoner_timeout(cls, value: Any) -> float:
        """Clamp GEMMA_REASONER_TIMEOUT strictly within [1.0, 30.0] seconds."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return 10.0
        try:
            parsed = float(str(value).strip())
        except (TypeError, ValueError):
            return 10.0
        if parsed != parsed or parsed in (float("inf"), float("-inf")):
            return 10.0
        return max(1.0, min(30.0, parsed))

    @field_validator("GEMMA_REASONER_MAX_TOKENS", mode="before")
    @classmethod
    def clamp_gemma_reasoner_max_tokens(cls, value: Any) -> int:
        """Clamp GEMMA_REASONER_MAX_TOKENS strictly within [128, 1024]."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return 512
        try:
            parsed_float = float(str(value).strip())
        except (TypeError, ValueError):
            return 512
        if not math.isfinite(parsed_float):
            return 512
        return max(128, min(1024, int(parsed_float)))

    @field_validator(
        "CORS_ORIGINS", "RATE_LIMIT_EXEMPT_PATHS", "VOICE_ALLOWED_FORMATS", mode="before"
    )
    @classmethod
    def assemble_string_lists(cls, value: Any) -> list[str]:
        """Support comma-separated strings or JSON arrays in environment variables."""
        return _parse_str_list(value)

    @model_validator(mode="after")
    def validate_production_settings(self) -> Settings:
        """Reject wildcard CORS and weak signing secrets in production."""
        if self.APP_ENV.strip().lower() not in {"production", "prod"}:
            return self

        if not self.JWT_SECRET_KEY or len(self.JWT_SECRET_KEY.strip()) < 32:
            raise ValueError("JWT_SECRET_KEY must contain at least 32 characters in production.")
        if not self.CORS_ORIGINS or "*" in self.CORS_ORIGINS:
            raise ValueError("Production CORS_ORIGINS must contain explicit origins, not '*'.")

        for origin in self.CORS_ORIGINS:
            parsed = urlsplit(origin)
            if (
                not parsed.scheme
                or not parsed.netloc
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(f"Invalid CORS origin: {origin!r}")
            is_local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
            if not is_local and parsed.scheme != "https":
                raise ValueError("Production CORS origins must use HTTPS except for localhost.")
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


def configure_langsmith_tracing(
    app_settings: Settings | None = None,
    *,
    force: bool = False,
) -> bool:
    """Sync LangSmith/LangChain tracing variables into os.environ for LangGraph monitoring.

    Tracing is activated only when `LANGCHAIN_TRACING_V2` or `LANGSMITH_TRACING` is enabled
    AND a non-placeholder API key is present, preventing noisy 401 errors in offline/CI runs.
    When both `LANGSMITH_AGENT_ID` and `LANGSMITH_AGENT_ENVIRONMENT` are set, agent
    addressing is exported without project variables so `langsmith.address.resolve_destination`
    resolves cleanly without `EnvAddressError`.
    """
    cfg = app_settings or settings
    api_key = (cfg.LANGSMITH_API_KEY or cfg.LANGCHAIN_API_KEY or "").strip().strip('"').strip("'")
    tracing_flag = bool(cfg.LANGCHAIN_TRACING_V2 or cfg.LANGSMITH_TRACING)
    tracing_enabled = tracing_flag and _is_configured_secret(api_key)

    if tracing_enabled:
        endpoint = (
            cfg.LANGSMITH_ENDPOINT or cfg.LANGCHAIN_ENDPOINT or "https://api.smith.langchain.com"
        ).strip()
        agent_id = (cfg.LANGSMITH_AGENT_ID or "").strip()
        agent_env = (cfg.LANGSMITH_AGENT_ENVIRONMENT or "").strip()
        env_updates = {
            "LANGCHAIN_TRACING_V2": "true",
            "LANGCHAIN_API_KEY": api_key,
            "LANGCHAIN_ENDPOINT": endpoint,
            "LANGSMITH_TRACING": "true",
            "LANGSMITH_API_KEY": api_key,
            "LANGSMITH_ENDPOINT": endpoint,
        }
        if agent_id and agent_env:
            env_updates["LANGSMITH_AGENT_ID"] = agent_id
            env_updates["LANGSMITH_AGENT_ENVIRONMENT"] = agent_env
            if force:
                os.environ.pop("LANGCHAIN_PROJECT", None)
                os.environ.pop("LANGSMITH_PROJECT", None)
        else:
            project = (
                cfg.LANGSMITH_PROJECT or cfg.LANGCHAIN_PROJECT or "shefaguide-ai"
            ).strip() or "shefaguide-ai"
            env_updates["LANGCHAIN_PROJECT"] = project
            env_updates["LANGSMITH_PROJECT"] = project

        for key, val in env_updates.items():
            if force or not os.environ.get(key):
                os.environ[key] = val
        _clear_langsmith_env_cache()
        return True

    if force or "LANGCHAIN_TRACING_V2" not in os.environ:
        os.environ["LANGCHAIN_TRACING_V2"] = "false"
    if force or "LANGSMITH_TRACING" not in os.environ:
        os.environ["LANGSMITH_TRACING"] = "false"
    _clear_langsmith_env_cache()
    return False


def _clear_langsmith_env_cache() -> None:
    """Clear langsmith's lru_cache on get_env_var so runtime env updates take effect."""
    try:
        from langsmith import utils as ls_utils

        cache_clear = getattr(ls_utils.get_env_var, "cache_clear", None)
        if callable(cache_clear):
            cache_clear()
    except Exception:  # pragma: no cover - defensive
        pass


configure_langsmith = configure_langsmith_tracing

settings = Settings()
LANGSMITH_ENABLED: bool = configure_langsmith_tracing(settings)

# Direct module-level exports for convenience
APP_NAME = settings.APP_NAME
APP_VERSION = settings.APP_VERSION
PHASE = settings.PHASE
API_V1_PREFIX = settings.API_V1_PREFIX
CORS_ORIGINS = settings.CORS_ORIGINS
RATE_LIMIT = settings.RATE_LIMIT
RATE_LIMIT_REQUESTS = settings.RATE_LIMIT_REQUESTS
RATE_LIMIT_WINDOW_SECONDS = settings.RATE_LIMIT_WINDOW_SECONDS
RATE_LIMIT_EXEMPT_PATHS = settings.RATE_LIMIT_EXEMPT_PATHS
RATE_LIMIT_DASHBOARD_REQUESTS = settings.RATE_LIMIT_DASHBOARD_REQUESTS
RATE_LIMIT_AUTH_REQUESTS = settings.RATE_LIMIT_AUTH_REQUESTS
GEMINI_API_KEY = settings.GEMINI_API_KEY
GEMINI_MODEL = settings.GEMINI_MODEL
GEMINI_STT_MODEL = settings.GEMINI_STT_MODEL
GEMINI_TTS_MODEL = settings.GEMINI_TTS_MODEL
SOVEREIGNEG_API_KEY = settings.SOVEREIGNEG_API_KEY
SOVEREIGNEG_BASE_URL = settings.SOVEREIGNEG_BASE_URL
SOVEREIGNEG_MODEL = settings.SOVEREIGNEG_MODEL
GEMMA_REASONER_ENABLED = settings.GEMMA_REASONER_ENABLED
GEMMA_REASONER_BASE_URL = settings.GEMMA_REASONER_BASE_URL
GEMMA_REASONER_API_KEY = settings.GEMMA_REASONER_API_KEY
GEMMA_REASONER_MODEL = settings.GEMMA_REASONER_MODEL
GEMMA_REASONER_TIMEOUT = settings.GEMMA_REASONER_TIMEOUT
GEMMA_REASONER_MAX_TOKENS = settings.GEMMA_REASONER_MAX_TOKENS
LANGCHAIN_TRACING_V2 = settings.LANGCHAIN_TRACING_V2
LANGCHAIN_API_KEY = settings.LANGCHAIN_API_KEY
LANGCHAIN_PROJECT = settings.LANGCHAIN_PROJECT
LANGCHAIN_ENDPOINT = settings.LANGCHAIN_ENDPOINT
QDRANT_URL = settings.QDRANT_URL
QDRANT_COLLECTION = settings.QDRANT_COLLECTION
SUPERVISOR_API_KEY = settings.SUPERVISOR_API_KEY
DATABASE_URL = settings.DATABASE_URL
STT_PROVIDER = settings.STT_PROVIDER
GROQ_API_KEY = settings.GROQ_API_KEY
STT_API_KEY = settings.STT_API_KEY
GROQ_STT_MODEL = settings.GROQ_STT_MODEL
GROQ_API_URL = settings.GROQ_API_URL
GROQ_STT_PROMPT = settings.GROQ_STT_PROMPT
VOICE_TIMEOUT_SECONDS = settings.VOICE_TIMEOUT_SECONDS
VOICE_STT_TIMEOUT_SECONDS = settings.VOICE_STT_TIMEOUT_SECONDS
VOICE_TTS_TIMEOUT_SECONDS = settings.VOICE_TTS_TIMEOUT_SECONDS
VOICE_MAX_AUDIO_BYTES = settings.VOICE_MAX_AUDIO_BYTES
VOICE_ALLOWED_FORMATS = settings.VOICE_ALLOWED_FORMATS
TTS_PROVIDER = settings.TTS_PROVIDER
TTS_VOICE = settings.TTS_VOICE
TTS_API_KEY = settings.TTS_API_KEY
TTS_API_URL = settings.TTS_API_URL
TTS_MODEL = settings.TTS_MODEL
TTS_RESPONSE_FORMAT = settings.TTS_RESPONSE_FORMAT
TTS_CHUNK_MAX_CHARS = settings.TTS_CHUNK_MAX_CHARS
