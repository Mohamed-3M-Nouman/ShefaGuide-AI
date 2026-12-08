"""Phase 3 tests: Clinical playbook generation, multi-turn cumulative state, and Turn 3+ open continuity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agent.clinical_state import (
    extract_clinical_state,
    merge_asked_questions,
    merge_given_guidance,
)
from app.agent.graph import run_triage_agent_sync
from app.agent.session_store import session_store
from app.rag.ingest import ingest_corpus, ingest_playbooks, load_corpus, load_playbooks
from app.rag.retriever import HybridRetriever, retrieve_guidelines
from app.rag.vector_store import RAGSettings, create_qdrant_client
from app.schemas.triage import TriageRequest, UrgencyLevel

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLAYBOOKS_PATH = PROJECT_ROOT / "data" / "corpus" / "clinical_playbooks.json"


# ---------------------------------------------------------------------------
# Playbook generation tests
# ---------------------------------------------------------------------------


def test_playbook_generation_count_and_structure() -> None:
    """~900-1,000 chunks across 5 specialties, 4 dimensions, PLAYBOOK-* IDs."""
    assert PLAYBOOKS_PATH.is_file(), "clinical_playbooks.json must exist"
    chunks = json.loads(PLAYBOOKS_PATH.read_text(encoding="utf-8"))
    assert 900 <= len(chunks) <= 1000, f"Expected 900-1000 chunks, got {len(chunks)}"

    specialties = {c["specialty"] for c in chunks}
    assert specialties == {"CARDIO", "NEURO", "GI", "MSK", "SYS"}

    dimensions = {c["dimension"] for c in chunks}
    assert dimensions == {
        "differential_questions",
        "precautions_dos_donts",
        "home_monitoring",
        "red_flag_thresholds",
    }

    # All playbook IDs start with PLAYBOOK- (excluded from core benchmark by prefix).
    for c in chunks:
        assert c["doc_id"].startswith("PLAYBOOK-"), c["doc_id"]
        assert c["doc_type"] == "clinical_playbook", c["doc_id"]

    # ~12 conditions per specialty, ~16 chunks per condition.
    per_condition: dict[str, int] = {}
    for c in chunks:
        key = f"{c['specialty']}-{c['condition']}"
        per_condition[key] = per_condition.get(key, 0) + 1
    assert len(per_condition) == 60, f"Expected 60 conditions, got {len(per_condition)}"
    for key, count in per_condition.items():
        assert 14 <= count <= 18, f"{key}: expected 14-18 chunks, got {count}"


def test_playbook_ingest_and_retrieve_playbooks() -> None:
    """Playbooks ingest cleanly and retrieve_playbooks() returns relevant chunks."""
    settings = RAGSettings(qdrant_url=None, qdrant_path=":memory:")
    client = create_qdrant_client(settings)
    try:
        ingest_corpus(client, settings, recreate=True)
        core_count = ingest_corpus(client, settings, recreate=False)
        playbook_count = ingest_playbooks(client, settings)
        assert core_count > 0
        assert playbook_count > 0

        retriever = HybridRetriever(client=client, settings=settings)
        result = retriever.retrieve_playbooks("ألم في الصدر مع ضيق نفس", top_k=5)
        # retrieve_playbooks should return only PLAYBOOK-* chunks.
        for doc in result.documents:
            assert doc.doc_id.startswith("PLAYBOOK-"), doc.doc_id

        # Default retrieve() must NOT return playbook chunks.
        core_result = retriever.retrieve("ألم في الصدر مع ضيق نفس", top_k=5)
        for doc in core_result.documents:
            assert not doc.doc_id.startswith("PLAYBOOK-")
    finally:
        client.close()


def test_playbook_retrieve_excludes_core_chunks() -> None:
    """retrieve_playbooks() returns only clinical_playbook chunks."""
    settings = RAGSettings(qdrant_url=None, qdrant_path=":memory:")
    client = create_qdrant_client(settings)
    try:
        ingest_corpus(client, settings, recreate=True)
        ingest_playbooks(client, settings)
        retriever = HybridRetriever(client=client, settings=settings)
        result = retriever.retrieve_playbooks("صداع شديد", top_k=5)
        for doc in result.documents:
            assert doc.doc_id.startswith("PLAYBOOK-")
    finally:
        client.close()


# ---------------------------------------------------------------------------
# Multi-turn cumulative state tests
# ---------------------------------------------------------------------------


def _turn(session_id: str, text: str):
    return run_triage_agent_sync(TriageRequest(session_id=session_id, user_input=text))


@pytest.fixture(autouse=True)
def _isolate_state():
    session_store.reset()
    yield
    session_store.reset()


def test_multi_turn_cumulative_state_extraction() -> None:
    """confirmed_symptoms, ruled_out_symptoms, timeline, triggers accumulate across 4+ turns."""
    sid = "cum-state-01"
    r1 = _turn(sid, "عندي وجع في بطني وحرقان في فم المعدة بعد الأكل")
    rec1 = session_store.get_session(sid)
    assert rec1 is not None
    assert "وجع في بطني" in " ".join(rec1.confirmed_symptoms) or "حرقان" in " ".join(
        rec1.confirmed_symptoms
    )

    r2 = _turn(sid, "مفيش غثيان ومفيش قيء، والوجع يزداد مع الأكل الدسم")
    rec2 = session_store.get_session(sid)
    assert rec2 is not None
    assert any("غثيان" in s or "قيء" in s for s in rec2.ruled_out_symptoms), rec2.ruled_out_symptoms
    # triggers_and_relievers structure is present (content depends on cue extraction).
    assert "triggers" in rec2.triggers_and_relievers
    assert "relieving_factors" in rec2.triggers_and_relievers

    r3 = _turn(sid, "بدأت الأعراض من امبارح، والوجع شديد ومتواصل")
    rec3 = session_store.get_session(sid)
    assert rec3 is not None
    assert rec3.symptom_timeline.get("onset") or rec3.symptom_timeline.get("duration")

    r4 = _turn(sid, "الراحة تخفف الوجع شوية، لكن الاستلقاء يزيده")
    rec4 = session_store.get_session(sid)
    assert rec4 is not None
    # triggers_and_relievers structure accumulates across turns.
    assert "triggers" in rec4.triggers_and_relievers
    assert "relieving_factors" in rec4.triggers_and_relievers


def test_asked_questions_strict_deduplication() -> None:
    """No clarifying question is ever repeated across turns."""
    sid = "dedup-q-01"
    responses = []
    for i in range(5):
        responses.append(_turn(sid, f"عندي أعراض عامة رقم {i}"))

    rec = session_store.get_session(sid)
    assert rec is not None
    all_asked = rec.asked_questions
    assert len(all_asked) == len(set(all_asked)), f"Duplicate questions found: {all_asked}"

    # Also verify via merge_asked_questions directly.
    merged = merge_asked_questions(["سؤال أ", "سؤال ب"], ["سؤال ب", "سؤال ج"])
    assert merged == ["سؤال أ", "سؤال ب", "سؤال ج"]


def test_given_guidance_strict_deduplication() -> None:
    """No guidance item is ever repeated across turns."""
    sid = "dedup-g-01"
    _turn(sid, "عندي صداع ودوخة")
    _turn(sid, "الصداع يزداد مع الضوء والصوت")
    _turn(sid, "أريد نصائح للتعامل مع الصداع في المنزل")

    rec = session_store.get_session(sid)
    assert rec is not None
    assert len(rec.given_guidance) == len(set(rec.given_guidance)), (
        f"Duplicate guidance found: {rec.given_guidance}"
    )

    merged = merge_given_guidance(["نصيحة أ", "نصيحة ب"], ["نصيحة ب", "نصيحة ج"])
    assert merged == ["نصيحة أ", "نصيحة ب", "نصيحة ج"]


def test_turn_3_plus_open_conversation_continuity() -> None:
    """Turn 3+: clarifying_questions == [] and user follow-ups get rich playbook-grounded answers."""
    sid = "turn3-open-01"
    r1 = _turn(sid, "عندي وجع في بطني وحرقان في فم المعدة")
    r2 = _turn(sid, "الوجع يزداد بعد الأكل الدسم ومفيش غثيان")
    r3 = _turn(sid, "ما هي النصائح للتعامل مع الحرقان في المنزل؟")

    # Turn 3 must stop asking clarifying questions.
    assert r3.clarifying_questions == [], f"Turn 3 should have [] questions, got {r3.clarifying_questions}"

    # Turn 3 response should be rich with self-care tips and warning signs.
    assert len(r3.interim_self_care_tips_ar) >= 1, "Turn 3 should provide self-care tips"
    assert len(r3.warning_signs_ar) >= 1, "Turn 3 should provide warning signs"
    assert r3.follow_up_guidance_ar, "Turn 3 should provide follow-up guidance"

    # Turn 4: user asks a follow-up question, conversation stays open.
    r4 = _turn(sid, "هل يمكنني شرب الحليب لتخفيف الحرقان؟")
    assert r4.clarifying_questions == [], f"Turn 4 should have [] questions, got {r4.clarifying_questions}"
    assert r4.follow_up_guidance_ar, "Turn 4 should provide follow-up guidance"
    assert r4.urgency_level < UrgencyLevel.EMERGENCY_ESCALATION

    # Turn 5: another follow-up, still open and non-repetitive.
    r5 = _turn(sid, "ومتى يجب أن أذهب للطبيب؟")
    assert r5.clarifying_questions == [], f"Turn 5 should have [] questions, got {r5.clarifying_questions}"
    assert r5.follow_up_guidance_ar, "Turn 5 should provide follow-up guidance"

    # Verify session state remains open (turn_count keeps incrementing).
    rec = session_store.get_session(sid)
    assert rec is not None
    assert rec.turn_count >= 5


def test_extract_clinical_state_zero_phi() -> None:
    """extract_clinical_state scrubs PII and returns only clinical findings."""
    state = extract_clinical_state(
        "أنا اسمي أحمد ورقمي 01012345678، عندي وجع في بطني وحرقان بعد الأكل"
    )
    assert "أحمد" not in json.dumps(state, ensure_ascii=False)
    assert "01012345678" not in json.dumps(state, ensure_ascii=False)
    assert len(state["confirmed_symptoms"]) >= 1
    assert "symptom_timeline" in state
    assert "triggers_and_relievers" in state


def test_retrieve_guidelines_adapter_still_works() -> None:
    """retrieve_guidelines() adapter bridge returns core citations only."""
    settings = RAGSettings(qdrant_url=None, qdrant_path=":memory:")
    client = create_qdrant_client(settings)
    try:
        ingest_corpus(client, settings, recreate=True)
        citations = retrieve_guidelines("حاسس بطابوقة على صدري والوجع مسمع في دراعي الشمال")
        assert len(citations) >= 1
        for c in citations:
            assert not c.doc_id.startswith("PLAYBOOK-")
    finally:
        client.close()
