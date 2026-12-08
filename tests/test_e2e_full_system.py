"""Full End-to-End System Verification Harness (Phase 4 Pre-Release Hardening).

Exercises the complete ShefaGuide AI stack end-to-end against an isolated async SQLite DB:
1. Egyptian greeting fast-path (no wasted turn) -> Multi-turn PR #8 slang convergence.
2. Zero false-positive Level 4 escalations on non-emergency PR #8 slang & negated red flags,
   plus immediate Level 4 Supremacy Rule detection on compositional Egyptian emergencies.
3. Supervisor Auth matrix (401 without key / 200 with X-Supervisor-Key or ?supervisor_key=).
4. Live Emergency -> DB Persist -> SSE real DB ID delivery -> PATCH lifecycle
   (pending -> acknowledged -> resolved, idempotent resolved, 409 on resolved -> acknowledged).
5. Zero-PHI compliance with Arabic-Indic phone digits (٠١٠١٢٣٤٥٦٧٨) across chat, session_store,
   DB audit/escalation tables, SSE, and /api/v1/traceability.
6. Voice TTS decimal preservation ("39.5", "3-4") and strict VOICE_TIMEOUT_SECONDS fallback.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.agent.session_store import session_store
from app.core.config import settings
from app.core.rate_limiter import rate_limiter
from app.core.sse import escalation_broadcaster
from app.db.crud import create_engine, create_session_factory, init_db
from app.db.models import Base
from app.main import create_app
from app.safety.pii_scrubber import contains_pii
from app.schemas.triage import DEFAULT_DISCLAIMER_AR, SymptomCategory, UrgencyLevel
from app.voice.adapter import VoiceAdapter, _normalize_egyptian_tts_text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS_DOC_IDS = {
    item["doc_id"]
    for item in json.loads(
        (PROJECT_ROOT / "data" / "corpus" / "medical_guidelines_chunks.json").read_text(
            encoding="utf-8"
        )
    )
}


def _parse_sse_frames(raw_sse: str) -> list[tuple[str | None, str, dict[str, Any]]]:
    """Parse SSE text into `(id, event_name, json_data)` tuples."""
    frames: list[tuple[str | None, str, dict[str, Any]]] = []
    for block in raw_sse.strip().split("\n\n"):
        block = block.strip()
        if not block:
            continue
        frame_id: str | None = None
        event_name = "message"
        data_str = "{}"
        for line in block.splitlines():
            if line.startswith("id:"):
                frame_id = line.split(":", 1)[1].strip()
            elif line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_str = line.split(":", 1)[1].strip()
        frames.append((frame_id, event_name, json.loads(data_str)))
    return frames


@pytest.fixture()
def isolated_e2e_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create an isolated FastAPI app backed by a fresh async SQLite audit database."""
    monkeypatch.setenv("SKIP_QDRANT_AUTO_INGEST", "1")
    monkeypatch.setattr(settings, "SUPERVISOR_API_KEY", "e2e-supervisor-secret")
    rate_limiter.reset()
    escalation_broadcaster.reset()
    session_store.reset()

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e2e_audit.db'}"
    engine = create_engine(db_url)

    with asyncio.Runner() as runner:

        async def _setup() -> None:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
            await init_db(engine)

        runner.run(_setup())

        test_app = create_app()
        test_app.state.db_engine = engine
        test_app.state.sync_audit = True

        try:
            yield test_app, engine, runner
        finally:

            async def _teardown() -> None:
                await engine.dispose()

            runner.run(_teardown())
            rate_limiter.reset()
            escalation_broadcaster.reset()
            session_store.reset()


# ===========================================================================
# 1. Greeting Fast-Path -> Multi-Turn Symptom Convergence
# ===========================================================================


def test_e2e_greeting_fast_path_and_multi_turn_convergence(isolated_e2e_app: Any) -> None:
    """Greeting skips LLM/RAG without burning turns; Turn 2 asks GI question; Turn 3 converges."""
    test_app, _, _ = isolated_e2e_app
    sid = "e2e_conv_001"

    with TestClient(test_app) as client:
        # Turn 1: Greeting fast-path
        r1 = client.post(
            "/api/v1/triage",
            json={"session_id": sid, "user_input": "ازيك يا دكتور", "input_mode": "text"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["escalation_triggered"] is False
        assert "شفاء جايد" in d1["rationale_ar"]
        assert len(d1["clarifying_questions"]) >= 1
        # Greeting persists turn_count without burning clinical clarification_count or polluting scrubbed_history
        rec1 = session_store.get_session(sid)
        assert rec1 is not None
        assert rec1.turn_count == 1
        assert rec1.clarification_count == 0
        assert rec1.scrubbed_history == []
        assert rec1.last_route_taken == "greeting_fast_path"

        # Turn 2: Real symptom from PR #8 slang (should route GI, NOT UNKNOWN, NOT Level 4)
        r2 = client.post(
            "/api/v1/triage",
            json={
                "session_id": sid,
                "user_input": "بطني مكركبة وغازات وانتفاخ من امبارح",
                "input_mode": "text",
            },
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["symptom_category"] == SymptomCategory.GASTROINTESTINAL.value
        assert d2["urgency_level"] != int(UrgencyLevel.EMERGENCY_ESCALATION)
        assert d2["escalation_triggered"] is False
        assert len(d2["clarifying_questions"]) >= 1
        rec2 = session_store.get_session(sid)
        assert rec2 is not None and rec2.clarification_count == 0
        assert len(rec2.scrubbed_history) == 1
        assert len(rec2.conversation_turns) == 2

        # Turn 3: Terse follow-up answer -> converges with clarifying_questions == []
        r3 = client.post(
            "/api/v1/triage",
            json={"session_id": sid, "user_input": "أه بعد الأكل بس", "input_mode": "text"},
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["symptom_category"] == SymptomCategory.GASTROINTESTINAL.value
        assert d3["clarifying_questions"] == []
        assert len(d3["citations"]) >= 1
        assert all(c["doc_id"] in CORPUS_DOC_IDS for c in d3["citations"])
        rec3 = session_store.get_session(sid)
        assert rec3 is not None and rec3.clarification_count == 1
        assert len(rec3.scrubbed_history) == 2
        assert len(rec3.conversation_turns) == 3


# ===========================================================================
# 2. Supremacy Rule & Zero False-Positive Emergency Check
# ===========================================================================


@pytest.mark.parametrize(
    "non_emergency_text",
    [
        "كتفي الأيمن بيوجعني لما برفع إيدي",
        "كوعي الأيمن بيوجعني من جوا لما بكتب",
        "مصدع شوية من الصبح",
        "عندي إسهال بسيط من امبارح",
        "لا أشعر بضغط شديد في الصدر",
        "مفيش أي ترجيع دم خالص",
    ],
)
def test_e2e_non_emergency_slang_and_negations_do_not_falsely_escalate(
    isolated_e2e_app: Any, non_emergency_text: str
) -> None:
    """PR #8 non-emergency complaints and negated red flags never falsely trigger Level 4."""
    test_app, _, _ = isolated_e2e_app
    with TestClient(test_app) as client:
        resp = client.post(
            "/api/v1/triage",
            json={
                "session_id": "e2e_non_emg",
                "user_input": non_emergency_text,
                "input_mode": "text",
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["urgency_level"] != int(UrgencyLevel.EMERGENCY_ESCALATION)
    assert data["escalation_triggered"] is False


@pytest.mark.parametrize(
    "emergency_text",
    [
        "صدري بيوجعني أوي وبعرق",
        "عندي وجع جامد في صدري ومسمع في دراعي الشمال",
        "نص وشي وقع ومش عارف أتكلم",
        "ابني حرارته 40 وبيتشنج",
        "رجعت دم كتير دلوقتي",
    ],
)
def test_e2e_compositional_egyptian_emergencies_trigger_level4(
    isolated_e2e_app: Any, emergency_text: str
) -> None:
    """Compositional Egyptian emergencies immediately trigger Level 4 + ER + empty questions."""
    test_app, _, _ = isolated_e2e_app
    with TestClient(test_app) as client:
        resp = client.post(
            "/api/v1/triage",
            json={
                "session_id": "e2e_emg",
                "user_input": emergency_text,
                "input_mode": "text",
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["urgency_level"] == int(UrgencyLevel.EMERGENCY_ESCALATION)
    assert data["escalation_triggered"] is True
    assert data["clarifying_questions"] == []
    assert "123" in data["rationale_ar"]


# ===========================================================================
# 3. Supervisor Auth Matrix
# ===========================================================================


def test_e2e_supervisor_auth_matrix(isolated_e2e_app: Any) -> None:
    """All supervisor endpoints enforce 401 without key and 200 with X-Supervisor-Key / ?supervisor_key=."""
    test_app, _, _ = isolated_e2e_app
    auth_headers = {"X-Supervisor-Key": "e2e-supervisor-secret"}

    with TestClient(test_app, headers={}) as client:
        # First create one session so /traceability/{sid} has a record to return 200 on
        t_resp = client.post(
            "/api/v1/triage",
            json={"session_id": "auth_trace_01", "user_input": "عندي حرقان في المعدة"},
        )
        assert t_resp.status_code == 200

        # Unauthenticated requests -> 401 with WWW-Authenticate header
        for method, path, kwargs in [
            ("GET", "/api/v1/escalations", {}),
            ("GET", "/api/v1/audit-logs", {}),
            ("GET", "/api/v1/escalations/stream?once=true&replay_recent=false", {}),
            ("GET", "/api/v1/traceability/auth_trace_01", {}),
            ("GET", "/traceability/auth_trace_01", {}),
            (
                "PATCH",
                "/api/v1/escalations/00000000-0000-0000-0000-000000000000",
                {"json": {"status": "acknowledged"}},
            ),
        ]:
            unauth = client.request(method, path, **kwargs)
            assert unauth.status_code == 401, (method, path, unauth.status_code)
            assert "ApiKey" in unauth.headers.get("www-authenticate", "")

        # Authenticated requests -> 200
        assert client.get("/api/v1/escalations", headers=auth_headers).status_code == 200
        assert client.get("/api/v1/audit-logs", headers=auth_headers).status_code == 200
        assert (
            client.get("/api/v1/traceability/auth_trace_01", headers=auth_headers).status_code
            == 200
        )
        assert client.get("/traceability/auth_trace_01", headers=auth_headers).status_code == 200
        assert (
            client.get(
                "/api/v1/escalations/stream",
                params={
                    "once": "true",
                    "replay_recent": "false",
                    "supervisor_key": "e2e-supervisor-secret",
                },
            ).status_code
            == 200
        )


# ===========================================================================
# 4. Live Emergency -> DB Persist -> SSE Real-ID -> PATCH Lifecycle
# ===========================================================================


def test_e2e_emergency_db_sse_real_id_and_patch_lifecycle(isolated_e2e_app: Any) -> None:
    """Emergency persists DB row before SSE publish with real DB UUID, then enforces PATCH transitions."""
    test_app, _, _ = isolated_e2e_app
    auth_headers = {"X-Supervisor-Key": "e2e-supervisor-secret"}

    with TestClient(test_app, headers=auth_headers) as client:
        # 1. Trigger Level 4 emergency
        r_triage = client.post(
            "/api/v1/triage",
            json={
                "session_id": "e2e_lifecycle_01",
                "user_input": "حاسس بطابوقة على صدري ومسمعة في دراعي الشمال",
                "input_mode": "text",
            },
        )
        assert r_triage.status_code == 200
        assert r_triage.json()["escalation_triggered"] is True

        # 2. Check SSE stream replay carries real DB EscalationQueue UUID and `id:` line
        r_sse = client.get(
            "/api/v1/escalations/stream",
            params={
                "once": "true",
                "replay_recent": "true",
                "supervisor_key": "e2e-supervisor-secret",
            },
        )
        assert r_sse.status_code == 200
        frames = _parse_sse_frames(r_sse.text)
        esc_frames = [f for f in frames if f[1] == "escalation"]
        assert len(esc_frames) == 1
        frame_id, _, esc_payload = esc_frames[0]
        assert frame_id is not None
        real_db_id = esc_payload["id"]
        assert real_db_id == esc_payload["event_id"]

        # 3. Verify GET /api/v1/escalations has matching ID with status=pending
        r_list = client.get("/api/v1/escalations", params={"status": "pending"})
        assert r_list.status_code == 200
        items = r_list.json()["items"]
        assert len(items) == 1
        assert items[0]["id"] == real_db_id
        assert items[0]["status"] == "pending"

        # 4. PATCH pending -> acknowledged
        r_ack = client.patch(f"/api/v1/escalations/{real_db_id}", json={"status": "acknowledged"})
        assert r_ack.status_code == 200
        assert r_ack.json()["status"] == "acknowledged"
        assert r_ack.json()["acknowledged_at"] is not None
        assert r_ack.json()["resolved_at"] is None

        # 5. PATCH acknowledged -> resolved
        r_res = client.patch(f"/api/v1/escalations/{real_db_id}", json={"status": "resolved"})
        assert r_res.status_code == 200
        first_resolved_at = r_res.json()["resolved_at"]
        assert r_res.json()["status"] == "resolved"
        assert first_resolved_at is not None

        # 6. Idempotent PATCH resolved -> resolved preserves original resolved_at
        r_res2 = client.patch(f"/api/v1/escalations/{real_db_id}", json={"status": "resolved"})
        assert r_res2.status_code == 200
        assert r_res2.json()["resolved_at"] == first_resolved_at

        # 7. Backward transition resolved -> acknowledged is rejected with 409 Conflict
        r_back = client.patch(f"/api/v1/escalations/{real_db_id}", json={"status": "acknowledged"})
        assert r_back.status_code == 409

        # 8. Verify SSE replay buffer synced status to "resolved" (no stale "pending")
        r_sse2 = client.get(
            "/api/v1/escalations/stream",
            params={
                "once": "true",
                "replay_recent": "true",
                "supervisor_key": "e2e-supervisor-secret",
            },
        )
        esc_frames_after = [f for f in _parse_sse_frames(r_sse2.text) if f[1] == "escalation"]
        assert esc_frames_after[0][2]["status"] == "resolved"


# ===========================================================================
# 5. Zero-PHI Verification with Arabic-Indic Phone Digits (٠١٠١٢٣٤٥٦٧٨)
# ===========================================================================


def test_e2e_zero_phi_arabic_indic_digits_across_entire_stack(isolated_e2e_app: Any) -> None:
    """Arabic-Indic phone ٠١٠١٢٣٤٥٦٧٨ & name أحمد never leak into response, RAM, DB, SSE, or trace."""
    test_app, engine, runner = isolated_e2e_app
    auth_headers = {"X-Supervisor-Key": "e2e-supervisor-secret"}
    pii_phone = "٠١٠١٢٣٤٥٦٧٨"
    pii_name = "أحمد"
    raw_sid = f"sess_{pii_phone}"

    with TestClient(test_app, headers=auth_headers) as client:
        r_triage = client.post(
            "/api/v1/triage",
            json={
                "session_id": raw_sid,
                "user_input": f"اسمي {pii_name} ورقمي {pii_phone} وعندي طابوقة على صدري",
                "input_mode": "text",
            },
        )
        assert r_triage.status_code == 200
        triage_json = json.dumps(r_triage.json(), ensure_ascii=False)
        assert pii_phone not in triage_json
        assert not contains_pii(triage_json)

        # RAM session_store
        rec = session_store.get_session(raw_sid)
        assert rec is not None
        assert pii_phone not in " ".join(rec.scrubbed_history)
        assert pii_name not in " ".join(rec.scrubbed_history)

        # DB audit_logs & escalation_queue: confirm row WAS persisted (not dropped!) and has 0 PHI
        async def _inspect_db() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            sf = create_session_factory(engine)
            async with sf() as s:
                aud = [
                    dict(r) for r in (await s.execute(text("SELECT * FROM audit_logs"))).mappings()
                ]
                esc = [
                    dict(r)
                    for r in (await s.execute(text("SELECT * FROM escalation_queue"))).mappings()
                ]
                return aud, esc

        aud_rows, esc_rows = runner.run(_inspect_db())
        assert len(aud_rows) == 1
        assert len(esc_rows) == 1
        db_blob = json.dumps({"aud": aud_rows, "esc": esc_rows}, ensure_ascii=False, default=str)
        assert pii_phone not in db_blob
        assert pii_name not in db_blob
        assert not contains_pii(db_blob)

        # SSE frame
        r_sse = client.get(
            "/api/v1/escalations/stream",
            params={
                "once": "true",
                "replay_recent": "true",
                "supervisor_key": "e2e-supervisor-secret",
            },
        )
        assert pii_phone not in r_sse.text
        assert pii_name not in r_sse.text
        assert not contains_pii(r_sse.text)

        # Traceability endpoint
        r_trace = client.get(f"/api/v1/traceability/{raw_sid}")
        assert r_trace.status_code == 200
        trace_data = r_trace.json()
        assert trace_data["zero_phi_verified"] is True
        trace_blob = json.dumps(trace_data, ensure_ascii=False)
        assert pii_phone not in trace_blob
        assert pii_name not in trace_blob


# ===========================================================================
# 6. Voice TTS Decimal Preservation & Strict Timeout Safe Fallback
# ===========================================================================


def test_e2e_voice_tts_decimal_preservation_and_timeout_fallback() -> None:
    """Decimals/ranges ('39.5', '3-4') are preserved intact and timeout strictly enforces VOICE_TIMEOUT_SECONDS."""
    normalized = _normalize_egyptian_tts_text("حرارتك 39.5 درجة بقالك 3-4 أيام")
    assert "39.5" in normalized
    assert "3-4" in normalized
    assert "حرارتك5" not in normalized
    assert "بقالك4" not in normalized

    adapter = VoiceAdapter(timeout_seconds=0.05)

    async def _slow_tts(_: str) -> tuple[bytes, str, str]:
        await asyncio.sleep(0.5)
        return (b"late-audio", "audio/mpeg", "edge-tts")

    started = time.perf_counter()
    with patch.object(adapter, "_request_edge_tts_audio", side_effect=_slow_tts):
        with asyncio.Runner() as runner:
            res = runner.run(adapter.synthesize_speech("حرارتك 39.5 درجة", include_disclaimer=True))
    elapsed = time.perf_counter() - started

    assert elapsed < 0.4  # Proves 45s synchronous override is removed
    assert res.success is False
    assert res.fallback_to_text is True
    assert res.provider == "browser-fallback"
    assert DEFAULT_DISCLAIMER_AR in res.spoken_text_ar
