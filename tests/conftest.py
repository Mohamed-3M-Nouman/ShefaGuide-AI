"""Shared pytest fixtures: isolate ephemeral session store and attach default supervisor test header."""

from __future__ import annotations

import os
from collections.abc import Generator
from typing import Any

os.environ.setdefault("SKIP_QDRANT_AUTO_INGEST", "1")
os.environ["GEMINI_MODEL"] = "gemini-3.8-flash"
os.environ["SOVEREIGNEG_MODEL"] = "gemini-3.8-flash"
os.environ["DATABASE_URL"] = (
    "postgresql+asyncpg://shefaguide:shefaguide_secret@localhost:5432/shefaguide_audit"
)
os.environ["QDRANT_URL"] = "http://localhost:6333"
os.environ["QDRANT_API_KEY"] = ""
os.environ["RATE_LIMIT"] = "15/minute"
os.environ["RATE_LIMIT_REQUESTS"] = "15"
os.environ["RATE_LIMIT_WINDOW_SECONDS"] = "60"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGCHAIN_API_KEY"] = ""
os.environ["LANGCHAIN_PROJECT"] = "shefaguide-ai"

import pytest
from starlette.testclient import TestClient

import app.agent.tools as agent_tools
import app.agent.verifier as verifier_module
import app.rag.retriever as retriever_module
from app.agent.session_store import session_store
from app.core.config import settings

_ORIG_TESTCLIENT_INIT = TestClient.__init__


def _patched_testclient_init(self: TestClient, *args: Any, **kwargs: Any) -> None:
    if kwargs.get("headers") is None:
        kwargs["headers"] = {"X-Supervisor-Key": settings.SUPERVISOR_API_KEY}
    _ORIG_TESTCLIENT_INIT(self, *args, **kwargs)


TestClient.__init__ = _patched_testclient_init  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def reset_session_store(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Reset session store and isolate unit/gateway tests from live .env LLM API calls."""
    for env_key in (
        "GEMMA_REASONER_ENABLED",
        "GEMMA_REASONER_BASE_URL",
        "GEMMA_REASONER_API_KEY",
        "GEMMA_REASONER_MODEL",
        "GEMMA_REASONER_TIMEOUT",
        "GEMMA_REASONER_MAX_TOKENS",
        "SOVEREIGNEG_BASE_URL",
        "SOVEREIGNEG_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)
    monkeypatch.setattr(settings, "GEMMA_REASONER_ENABLED", False)
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: False)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)
    monkeypatch.setattr(verifier_module, "_has_live_gemini_key", lambda: False)
    monkeypatch.setattr(verifier_module, "_has_live_sovereigneg_key", lambda: False)
    monkeypatch.setattr(
        retriever_module,
        "retrieve_guidelines",
        lambda complaint, top_k=retriever_module.DEFAULT_TOP_K: (
            retriever_module._fallback_local_citations(complaint, top_k)
            if isinstance(complaint, str) and complaint.strip()
            else []
        ),
    )
    reset_cb = getattr(agent_tools, "reset_llm_circuit_breakers", None)
    if callable(reset_cb):
        reset_cb()
    session_store.reset()
    yield
    if callable(reset_cb):
        reset_cb()
    session_store.reset()
