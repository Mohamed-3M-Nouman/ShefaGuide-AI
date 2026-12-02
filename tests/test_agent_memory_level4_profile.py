from __future__ import annotations

import sys
from types import ModuleType

from app.agent.graph import invoke_triage_graph_state, run_triage_agent_sync
from app.agent.session_store import session_store
from app.schemas.triage import TriageRequest, UrgencyLevel


def test_greeting_not_repeated_and_chat_history_persists():
    session_store.reset()
    sid = "sess-task3-mem"
    s1 = invoke_triage_graph_state(TriageRequest(session_id=sid, user_input="السلام عليكم"))
    assert s1["turn_count"] == 0
    assert s1["is_first_turn"] is True

    assert session_store.get_session(sid) is None
    invoke_triage_graph_state(TriageRequest(session_id=sid, user_input="عندي صداع خفيف من امبارح"))
    s2 = invoke_triage_graph_state(
        TriageRequest(session_id=sid, user_input="بدأ من الصبح ومفيش زغللة")
    )
    assert len(s2["chat_history"]) >= 1

    s3 = invoke_triage_graph_state(TriageRequest(session_id=sid, user_input="اهلا"))
    assert s3["turn_count"] >= 1
    assert s3["is_first_turn"] is False
    assert "مرة تانية" in s3["response"].rationale_ar
    session_store.reset()


def test_level4_emergency_triggers_and_negation_safe():
    session_store.reset()
    resp = run_triage_agent_sync(
        TriageRequest(
            session_id="sess-task3-l4", user_input="عندي وجع جامد في صدري ومش قادر اخد نفسي"
        )
    )
    assert resp.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION
    assert int(resp.urgency_level) == 4
    assert resp.escalation_triggered is True

    neg = run_triage_agent_sync(
        TriageRequest(session_id="sess-task3-neg", user_input="عندي صداع خفيف ومفيش وجع في صدري")
    )
    assert neg.urgency_level != UrgencyLevel.EMERGENCY_ESCALATION
    assert neg.escalation_triggered is False
    session_store.reset()


def test_patient_profile_and_dual_llm_hook():
    session_store.reset()
    mg = ModuleType("app.agent.medgemma")
    vf = ModuleType("app.agent.verifier")
    mg.analyze_with_medgemma = lambda **kw: {"draft": "ok", "profile": kw.get("patient_profile")}
    vf.verify_with_gemini = lambda **kw: {
        "symptom_category": "gastrointestinal",
        "recommended_specialty": "باطنة وجهاز هضمي",
        "urgency_level": 2,
        "clarifying_questions": ["الألم بيزيد بعد الأكل؟"],
        "rationale_ar": "نظراً لوجود تاريخ مرضي مزمن، يُنصح بمراجعة طبيب باطنة وجهاز هضمي لتقييم الأعراض.",
    }
    sys.modules["app.agent.medgemma"] = mg
    sys.modules["app.agent.verifier"] = vf
    try:
        req = TriageRequest(
            session_id="sess-task3-prof",
            user_input="عندي حرقان ومغص في المعدة",
            patient_profile={
                "age": 54,
                "gender": "male",
                "chronic_conditions": ["ضغط دم"],
                "allergies": ["بنسلين"],
            },
        )
        st = invoke_triage_graph_state(req)
        assert st["patient_profile"]["age"] == 54
        assert "ضغط دم" in st["conversation_context"]
        assert st["response"].urgency_level == UrgencyLevel.URGENT_SPECIALIST
        rec = session_store.get_session("sess-task3-prof")
        assert rec is not None and rec.patient_profile["age"] == 54
    finally:
        sys.modules.pop("app.agent.medgemma", None)
        sys.modules.pop("app.agent.verifier", None)
        session_store.reset()
