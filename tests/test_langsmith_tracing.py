"""Tests for LangSmith tracing configuration, agent addressing, and graph run metadata."""

from __future__ import annotations

import os

from langsmith.address import resolve_destination

from app.agent import graph as agent_graph
from app.core.config import Settings, configure_langsmith_tracing
from app.schemas.triage import TriageRequest


def test_langsmith_env_and_agent_addressing(monkeypatch) -> None:
    """Verify `.env` LangSmith agent addressing settings export cleanly and resolve."""
    for key in (
        "LANGCHAIN_TRACING_V2",
        "LANGCHAIN_API_KEY",
        "LANGCHAIN_ENDPOINT",
        "LANGCHAIN_PROJECT",
        "LANGSMITH_TRACING",
        "LANGSMITH_API_KEY",
        "LANGSMITH_ENDPOINT",
        "LANGSMITH_AGENT_ID",
        "LANGSMITH_AGENT_ENVIRONMENT",
        "LANGSMITH_PROJECT",
    ):
        monkeypatch.delenv(key, raising=False)

    cfg = Settings(
        _env_file=None,
        LANGSMITH_TRACING=True,
        LANGSMITH_API_KEY="ls__test_non_placeholder_key",
        LANGSMITH_ENDPOINT="https://api.smith.langchain.com",
        LANGSMITH_AGENT_ID="shefaguide-ai",
        LANGSMITH_AGENT_ENVIRONMENT="local",
    )
    assert configure_langsmith_tracing(cfg, force=True) is True

    assert os.environ["LANGSMITH_TRACING"] == "true"
    assert os.environ["LANGSMITH_ENDPOINT"] == "https://api.smith.langchain.com"
    assert os.environ["LANGSMITH_AGENT_ID"] == "shefaguide-ai"
    assert os.environ["LANGSMITH_AGENT_ENVIRONMENT"] == "local"

    project, address = resolve_destination()
    assert project is None
    assert address == {"kind": "AGENT", "id": "shefaguide-ai", "environment": "LOCAL"}

    from langchain_core.tracers.context import _get_trace_callbacks

    callbacks = _get_trace_callbacks()
    assert callbacks and len(callbacks) == 1
    assert callbacks[0].project_name is None


def test_invoke_triage_graph_passes_tracing_metadata(monkeypatch) -> None:
    """Verify `invoke_triage_graph_state` passes run_name, tags, and redacted thread_id."""
    captured: dict[str, object] = {}
    orig_invoke = agent_graph.triage_graph.invoke

    def _spy_invoke(state, config=None, **kwargs):
        captured["config"] = config
        return orig_invoke(state, config=config, **kwargs)

    monkeypatch.setattr(agent_graph.triage_graph, "invoke", _spy_invoke)

    req = TriageRequest(
        session_id="01012345678",  # PII phone number should be redacted in trace metadata
        user_input="أهلاً",
        input_mode="text",
    )
    agent_graph.invoke_triage_graph_state(req)

    cfg = captured.get("config")
    assert isinstance(cfg, dict)
    assert cfg["run_name"] == "shefaguide_triage"
    assert cfg["tags"] == ["mode:text"]
    assert cfg["metadata"] == {
        "thread_id": "session_redacted",
        "session_id": "session_redacted",
        "input_mode": "text",
    }
