"""Step 2 tests for Container Infrastructure (Dockerfile, docker-compose.yml), .env.example, and config."""

from __future__ import annotations

from pathlib import Path

import pytest

import app.core.config as config_module
from app.core.config import (
    DATABASE_URL,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    GEMMA_REASONER_API_KEY,
    GEMMA_REASONER_BASE_URL,
    GEMMA_REASONER_ENABLED,
    GEMMA_REASONER_MAX_TOKENS,
    GEMMA_REASONER_MODEL,
    GEMMA_REASONER_TIMEOUT,
    QDRANT_COLLECTION,
    QDRANT_URL,
    RATE_LIMIT,
    Settings,
    settings,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_step2_infrastructure_files_exist_and_non_empty() -> None:
    """1. Verify Dockerfile, docker-compose.yml, .env.example, and requirements.txt exist and are non-empty."""
    required_files = [
        "Dockerfile",
        "railway.json",
        "frontend/vercel.json",
        "docker-compose.yml",
        ".env.example",
        "requirements.txt",
    ]
    for filename in required_files:
        file_path = PROJECT_ROOT / filename
        assert file_path.exists(), f"Missing required infrastructure file: {filename}"
        content = file_path.read_text(encoding="utf-8").strip()
        assert len(content) > 0, f"Infrastructure file {filename} is empty"


def test_dockerfile_defines_python313_and_platform_port_entrypoint() -> None:
    """Verify Dockerfile uses the platform-aware server entrypoint."""
    dockerfile_text = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.13-slim" in dockerfile_text
    assert "PYTHONDONTWRITEBYTECODE=1" in dockerfile_text
    assert "PYTHONUNBUFFERED=1" in dockerfile_text
    assert "WORKDIR /app" in dockerfile_text
    assert "EXPOSE 8000" in dockerfile_text
    assert "app.run_server" in dockerfile_text


def test_deployment_configs_use_expected_platform_entrypoints() -> None:
    railway_config = (PROJECT_ROOT / "railway.json").read_text(encoding="utf-8")
    vercel_config = (PROJECT_ROOT / "frontend" / "vercel.json").read_text(encoding="utf-8")
    server_entrypoint = (PROJECT_ROOT / "app" / "run_server.py").read_text(encoding="utf-8")

    assert '"healthcheckPath": "/health"' in railway_config
    assert '"startCommand": "python -m app.run_server"' in railway_config
    assert '"outputDirectory": "dist"' in vercel_config
    assert '"destination": "/index.html"' in vercel_config
    assert 'os.environ.get("PORT", "8000")' in server_entrypoint


def test_docker_compose_defines_services_ports_and_volumes() -> None:
    """2. Verify docker-compose.yml defines fastapi-backend, qdrant, postgres, ports, and volumes."""
    compose_text = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    # Services and container names
    assert "fastapi-backend:" in compose_text
    assert "shefaguide-api" in compose_text
    assert "qdrant:" in compose_text
    assert "qdrant/qdrant:latest" in compose_text
    assert "postgres:" in compose_text
    assert "postgres:16-alpine" in compose_text

    # Ports
    assert "8000:8000" in compose_text
    assert "6333:6333" in compose_text
    assert "6334:6334" in compose_text
    assert "5432:5432" in compose_text

    # Persistent volumes and healthchecks
    assert "qdrant_storage:" in compose_text
    assert "postgres_data:" in compose_text
    assert "pg_isready -U shefaguide -d shefaguide_audit" in compose_text
    assert "http://localhost:8000/health" in compose_text


def test_env_example_documents_all_required_keys() -> None:
    """3. Verify .env.example contains all required environment keys."""
    env_text = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    required_keys = [
        "APP_NAME=",
        "APP_VERSION=",
        "PHASE=",
        "APP_ENV=",
        "API_V1_PREFIX=",
        "RATE_LIMIT=",
        "RATE_LIMIT_REQUESTS=",
        "RATE_LIMIT_WINDOW_SECONDS=",
        "CORS_ORIGINS=",
        "GEMINI_API_KEY=",
        "GEMINI_MODEL=",
        "SOVEREIGNEG_API_KEY=",
        "SOVEREIGNEG_BASE_URL=",
        "SOVEREIGNEG_MODEL=",
        "GEMMA_REASONER_ENABLED=",
        "GEMMA_REASONER_BASE_URL=",
        "GEMMA_REASONER_API_KEY=",
        "GEMMA_REASONER_MODEL=",
        "GEMMA_REASONER_TIMEOUT=",
        "GEMMA_REASONER_MAX_TOKENS=",
        "QDRANT_URL=",
        "QDRANT_COLLECTION=",
        "DATABASE_URL=",
    ]
    for key in required_keys:
        assert key in env_text, f"Missing {key} in .env.example"
    legacy_env_prefix = "MED" + "GEMMA_"
    legacy_host_word = "MOD" + "AL"
    assert legacy_env_prefix not in env_text
    assert legacy_host_word not in env_text.upper()


def test_config_exposes_step2_settings_and_defaults() -> None:
    """4. Verify app/core/config.py exposes GEMINI_MODEL, QDRANT_URL, QDRANT_COLLECTION, and DATABASE_URL."""
    assert settings.GEMINI_MODEL == "gemini-3.8-flash"
    assert settings.QDRANT_URL == "http://localhost:6333"
    assert settings.QDRANT_COLLECTION == "shefaguide_medical_chunks"
    assert (
        settings.DATABASE_URL
        == "postgresql+asyncpg://shefaguide:shefaguide_secret@localhost:5432/shefaguide_audit"
    )
    assert settings.RATE_LIMIT == "15/minute"
    assert isinstance(settings.GEMINI_API_KEY, str)

    # Module-level exports
    assert GEMINI_MODEL == "gemini-3.8-flash"
    assert QDRANT_URL == "http://localhost:6333"
    assert QDRANT_COLLECTION == "shefaguide_medical_chunks"
    assert (
        DATABASE_URL
        == "postgresql+asyncpg://shefaguide:shefaguide_secret@localhost:5432/shefaguide_audit"
    )
    assert RATE_LIMIT == "15/minute"
    assert isinstance(GEMINI_API_KEY, str)
    default_cors_origins = Settings.model_fields["CORS_ORIGINS"].default
    assert "*" not in default_cors_origins
    assert "http://localhost:5173" in default_cors_origins


def test_production_settings_require_explicit_cors_and_jwt_secret() -> None:
    """Production config rejects wildcard CORS and weak JWT secrets."""
    valid_settings = Settings(
        _env_file=None,
        APP_ENV="production",
        JWT_SECRET_KEY="a" * 40,
        CORS_ORIGINS=["https://shefaguide.vercel.app", "http://localhost:5173"],
    )
    assert valid_settings.CORS_ORIGINS[0] == "https://shefaguide.vercel.app"

    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            APP_ENV="production",
            JWT_SECRET_KEY="short",
            CORS_ORIGINS=["https://shefaguide.vercel.app"],
        )

    with pytest.raises(ValueError, match="CORS_ORIGINS"):
        Settings(
            _env_file=None,
            APP_ENV="production",
            JWT_SECRET_KEY="a" * 40,
            CORS_ORIGINS=["*"],
        )

    with pytest.raises(ValueError, match="HTTPS"):
        Settings(
            _env_file=None,
            APP_ENV="production",
            JWT_SECRET_KEY="a" * 40,
            CORS_ORIGINS=["http://example.com"],
        )


def test_requirements_txt_contains_core_dependencies() -> None:
    """Verify requirements.txt lists core gateway, agent, vector DB, and async DB packages."""
    req_text = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    expected_packages = [
        "fastapi",
        "uvicorn[standard]",
        "pydantic",
        "pydantic-settings",
        "slowapi",
        "httpx",
        "pytest",
        "pytest-asyncio",
        "langgraph",
        "langchain-core",
        "langchain-google-genai",
        "qdrant-client",
        "sqlalchemy[asyncio]",
        "asyncpg",
        "ruff",
    ]
    for pkg in expected_packages:
        assert pkg in req_text, f"Missing dependency {pkg} in requirements.txt"


def test_gemma_reasoner_config_defaults_clamping_and_clean_namespace() -> None:
    """Verify GEMMA_REASONER_* defaults, module exports, clamping, and absence of legacy Stage 1 keys."""
    clean_settings = Settings(_env_file=None)
    assert clean_settings.GEMMA_REASONER_ENABLED is True
    assert clean_settings.GEMMA_REASONER_BASE_URL == "https://backend.sovereigneg.com/v1"
    assert clean_settings.GEMMA_REASONER_API_KEY == ""
    assert clean_settings.GEMMA_REASONER_MODEL == "gemma-3-12b-it"
    assert clean_settings.GEMMA_REASONER_TIMEOUT == 10.0
    assert clean_settings.GEMMA_REASONER_MAX_TOKENS == 512

    # Module-level exports
    assert isinstance(GEMMA_REASONER_ENABLED, bool)
    assert GEMMA_REASONER_BASE_URL == "https://backend.sovereigneg.com/v1"
    assert isinstance(GEMMA_REASONER_API_KEY, str)
    assert GEMMA_REASONER_MODEL == "gemma-3-12b-it"
    assert 1.0 <= GEMMA_REASONER_TIMEOUT <= 30.0
    assert 128 <= GEMMA_REASONER_MAX_TOKENS <= 1024

    # Clamping bounds: timeout [1.0, 30.0], max_tokens [128, 1024]
    assert Settings(_env_file=None, GEMMA_REASONER_TIMEOUT=0.2).GEMMA_REASONER_TIMEOUT == 1.0
    assert Settings(_env_file=None, GEMMA_REASONER_TIMEOUT=120.0).GEMMA_REASONER_TIMEOUT == 30.0
    assert Settings(_env_file=None, GEMMA_REASONER_TIMEOUT="nan").GEMMA_REASONER_TIMEOUT == 10.0
    assert Settings(_env_file=None, GEMMA_REASONER_TIMEOUT="inf").GEMMA_REASONER_TIMEOUT == 10.0
    assert Settings(_env_file=None, GEMMA_REASONER_TIMEOUT="-inf").GEMMA_REASONER_TIMEOUT == 10.0

    assert Settings(_env_file=None, GEMMA_REASONER_MAX_TOKENS=32).GEMMA_REASONER_MAX_TOKENS == 128
    assert (
        Settings(_env_file=None, GEMMA_REASONER_MAX_TOKENS=4096).GEMMA_REASONER_MAX_TOKENS == 1024
    )
    assert (
        Settings(_env_file=None, GEMMA_REASONER_MAX_TOKENS="nan").GEMMA_REASONER_MAX_TOKENS == 512
    )
    assert (
        Settings(_env_file=None, GEMMA_REASONER_MAX_TOKENS="inf").GEMMA_REASONER_MAX_TOKENS == 512
    )
    assert (
        Settings(_env_file=None, GEMMA_REASONER_MAX_TOKENS="-inf").GEMMA_REASONER_MAX_TOKENS == 512
    )

    # Complete absence of legacy Stage 1 attributes on Settings and app.core.config
    legacy_token = "MED" + "GEMMA"
    assert not any(legacy_token in name.upper() for name in Settings.model_fields)
    assert not any(legacy_token in name.upper() for name in dir(config_module))
