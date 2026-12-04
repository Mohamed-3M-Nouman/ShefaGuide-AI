"""End-to-end offline integration & fault-injection tests for the Dual-LLM triage pipeline."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest

import app.agent.gemma_reasoner as gemma_reasoner_module
import app.agent.tools as agent_tools
from app.agent import (
    TriageState,
    assess_with_agent_tools,
    clinical_assessment_node,
    invoke_triage_graph_state,
    set_agent_llm,
    set_clinical_assessor_hook,
)
from app.agent.gemma_reasoner import (
    DEFAULT_GEMMA_REASONER_BASE_URL,
    DEFAULT_GEMMA_REASONER_MAX_TOKENS,
    DEFAULT_GEMMA_REASONER_MODEL,
    DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS,
    GemmaTriageAnalysis,
)
from app.agent.session_store import session_store
from app.agent.tools import (
    CombinedTriageAssessmentOutput,
    SeverityAssessmentOutput,
    SpecialtyMappingOutput,
    reset_llm_circuit_breakers,
    run_dual_llm_assessment,
)
from app.agent.verifier import (
    EMERGENCY_SPECIALTY_LOCK_AR,
    OUT_OF_SCOPE_QUESTION_AR,
    OUT_OF_SCOPE_SPECIALTY_AR,
    VerifiedTriageOutput,
)
from app.core.config import settings
from app.schemas.triage import (
    FORBIDDEN_DIAGNOSIS_PATTERNS,
    FORBIDDEN_MEDICATION_PATTERNS,
    SourceCitation,
    SymptomCategory,
    TriageRequest,
    TriageResponse,
    UrgencyLevel,
)
from app.services.triage_service import get_default_citation


class _StructuredCallable:
    def __init__(self, handler: Any) -> None:
        self._handler = handler

    def invoke(self, prompt: str) -> Any:
        return self._handler(prompt)


class _MockVerifierOrCombinedLLM:
    """Mock LangChain chat client supporting `.with_structured_output(schema, method=...)`."""

    def __init__(
        self,
        *,
        handler: Any | None = None,
        response: Any = None,
        error: Exception | None = None,
    ) -> None:
        self._handler = handler
        self._response = response
        self._error = error
        self.calls: list[tuple[str, str | None, str]] = []

    def with_structured_output(
        self, schema: type, method: str | None = None
    ) -> _StructuredCallable:
        def _run(prompt: str) -> Any:
            self.calls.append((schema.__name__, method, prompt))
            if self._error is not None:
                raise self._error
            if self._handler is not None:
                return self._handler(schema, prompt)
            return self._response

        return _StructuredCallable(_run)


def _gemma_http_response(payload_dict: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-dual-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(payload_dict, ensure_ascii=False),
                    },
                    "finish_reason": "stop",
                }
            ],
        },
    )


def _sample_citations() -> list[SourceCitation]:
    return [
        get_default_citation("NHS-CARDIO-002"),
        get_default_citation("NHS-GI-001"),
    ]


def _enable_gemma_reasoner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMMA_REASONER_ENABLED", "true")
    monkeypatch.setenv("GEMMA_REASONER_BASE_URL", "https://gemma.example.com/v1")
    monkeypatch.setenv("GEMMA_REASONER_API_KEY", "fake-gemma-key")
    monkeypatch.setattr(settings, "GEMMA_REASONER_ENABLED", True)
    monkeypatch.setattr(settings, "GEMMA_REASONER_BASE_URL", "https://gemma.example.com/v1")
    monkeypatch.setattr(settings, "GEMMA_REASONER_API_KEY", "fake-gemma-key")


@pytest.fixture(autouse=True)
def _isolate_dual_llm_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Reset hooks, circuit breakers, cached LLMs, and GEMMA_REASONER_* / SOVEREIGNEG_* config."""
    for var in (
        "GEMMA_REASONER_ENABLED",
        "GEMMA_REASONER_BASE_URL",
        "GEMMA_REASONER_API_KEY",
        "GEMMA_REASONER_MODEL",
        "GEMMA_REASONER_TIMEOUT",
        "GEMMA_REASONER_MAX_TOKENS",
        "SOVEREIGNEG_BASE_URL",
        "SOVEREIGNEG_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setattr(settings, "GEMMA_REASONER_ENABLED", False)
    monkeypatch.setattr(settings, "GEMMA_REASONER_BASE_URL", DEFAULT_GEMMA_REASONER_BASE_URL)
    monkeypatch.setattr(settings, "GEMMA_REASONER_API_KEY", "")
    monkeypatch.setattr(settings, "GEMMA_REASONER_MODEL", DEFAULT_GEMMA_REASONER_MODEL)
    monkeypatch.setattr(settings, "GEMMA_REASONER_TIMEOUT", DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS)
    monkeypatch.setattr(settings, "GEMMA_REASONER_MAX_TOKENS", DEFAULT_GEMMA_REASONER_MAX_TOKENS)
    monkeypatch.setattr(settings, "SOVEREIGNEG_BASE_URL", DEFAULT_GEMMA_REASONER_BASE_URL)
    monkeypatch.setattr(settings, "SOVEREIGNEG_API_KEY", "")

    set_agent_llm(None)
    set_clinical_assessor_hook(None)
    reset_llm_circuit_breakers()
    monkeypatch.setattr(agent_tools, "_CACHED_LLM", None)
    monkeypatch.setattr(agent_tools, "_CACHED_LLM_SIG", None)
    monkeypatch.setattr(agent_tools, "_CACHED_SOVEREIGNEG_LLM", None)
    monkeypatch.setattr(agent_tools, "_CACHED_SOVEREIGNEG_SIG", None)
    yield
    set_agent_llm(None)
    set_clinical_assessor_hook(None)
    reset_llm_circuit_breakers()


def test_dual_llm_happy_path_tools_and_graph_zero_phi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end Dual-LLM path through run_dual_llm_assessment, assess_with_agent_tools, and graph."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    gemma_requests: list[str] = []

    def gemma_handler(request: httpx.Request) -> httpx.Response:
        gemma_requests.append(request.content.decode("utf-8"))
        return _gemma_http_response(
            {
                "out_of_scope": False,
                "assessed_urgency": 2,
                "symptom_category": "cardiopulmonary",
                "red_flag_suspected": False,
                "recommended_specialty_en": "Cardiology",
                "recommended_specialty_ar": "أمراض القلب والأوعية الدموية",
                "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
                "missing_clinical_info": ["Symptom duration"],
                "clinical_reasoning_notes": "Subacute exertional tightness warrants prompt cardiology review.",
            }
        )

    gemma_client = httpx.Client(transport=httpx.MockTransport(gemma_handler))

    def gemini_handler(schema: type, prompt: str) -> Any:
        return schema.model_validate(
            {
                "out_of_scope": False,
                "verified_urgency": 2,
                "symptom_category": "cardiopulmonary",
                "red_flag_suspected": False,
                "recommended_specialty_ar": "أمراض القلب والأوعية الدموية",
                "rationale_ar": (
                    "ألف سلامة عليك، الأعراض دي تستدعي مراجعة قريبة مع دكتور قلب وأوعية دموية "
                    "عشان نطمن على حالتك ونعمل الفحوصات اللازمة."
                ),
                "clarifying_questions": ["هل الأعراض بتزيد مع المشي أو المجهود؟"],
                "selected_doc_ids": ["NHS-CARDIO-002"],
                "rag_grounded": True,
                "verification_notes_internal": "Grounded in NHS-CARDIO-002.",
            }
        )

    mock_gemini = _MockVerifierOrCombinedLLM(handler=gemini_handler)
    raw_profile = {
        "name": "أحمد محمود",
        "email": "ahmed@example.com",
        "phone": "01012345678",
        "national_id": "29501011234567",
        "age": 54,
        "gender": "ذكر",
        "chronic_conditions": ["ضغط الدم"],
        "allergies": ["البنسلين"],
    }
    citations = _sample_citations()
    state: TriageState = {
        "session_id": "dual-happy-001",
        "scrubbed_input": "عندي ضيق نفس وتقل خفيف في صدري بقالي يومين",
        "current_turn_scrubbed": "عندي ضيق نفس وتقل خفيف في صدري بقالي يومين",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": citations,
        "clarification_count": 0,
        "previously_asked_questions": [],
    }

    with patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=mock_gemini):
        gemma_out, verified_out = run_dual_llm_assessment(
            state,
            patient_profile=raw_profile,
            gemma_http_client=gemma_client,
        )
        assert isinstance(gemma_out, GemmaTriageAnalysis)
        assert isinstance(verified_out, VerifiedTriageOutput)
        assert verified_out.used_gemma_reasoner is True
        assert verified_out.verifier_provider == "gemini"
        assert verified_out.verification_passed is True

        # Verify Zero-PHI in both Gemma reasoner HTTP request body and Verifier LLM prompt
        assert len(gemma_requests) == 1
        verifier_prompt = mock_gemini.calls[0][2]
        for phi in ("أحمد محمود", "ahmed@example.com", "01012345678", "29501011234567"):
            assert phi not in gemma_requests[0]
            assert phi not in verifier_prompt

        # Verify assess_with_agent_tools 6-tuple contract
        cat, spec, urg, out_cits, qs, rat = assess_with_agent_tools(
            state,
            patient_profile=raw_profile,
            gemma_http_client=gemma_client,
        )
        assert cat == SymptomCategory.CARDIOPULMONARY
        assert spec == "أمراض القلب والأوعية الدموية"
        assert urg == UrgencyLevel.URGENT_2
        assert [c.doc_id for c in out_cits] == ["NHS-CARDIO-002"]
        assert qs == ["هل الأعراض بتزيد مع المشي أو المجهود؟"]
        assert "دكتور قلب" in rat

        # Verify clinical_assessment_node and invoke_triage_graph_state end-to-end
        real_client_cls = httpx.Client
        with patch.object(
            gemma_reasoner_module.httpx,
            "Client",
            side_effect=lambda *args, **kwargs: real_client_cls(
                transport=httpx.MockTransport(gemma_handler)
            ),
        ):
            node_out = clinical_assessment_node(state)
            assert isinstance(node_out["response"], TriageResponse)
            assert node_out["final_urgency"] == UrgencyLevel.URGENT_2
            assert isinstance(node_out.get("gemma_assessment"), dict)

            graph_state = invoke_triage_graph_state(
                TriageRequest(
                    session_id="dual-graph-e2e-001",
                    user_input="عندي نهجان ودوخة خفيفة بقالي يومين",
                    input_mode="text",
                )
            )
            assert isinstance(graph_state["response"], TriageResponse)
            assert graph_state["final_urgency"] == UrgencyLevel.URGENT_2
            assert len(graph_state["response"].citations) >= 1
            retrieved_ids = {c.doc_id for c in graph_state["retrieved_citations"]}
            assert all(c.doc_id in retrieved_ids for c in graph_state["response"].citations)


def test_gemma_reasoner_leaks_diagnosis_and_drug_verifier_filters_100_percent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Internal diagnosis/medication leaks from Gemma reasoner and Verifier are scrubbed completely."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    gemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: _gemma_http_response(
                {
                    "out_of_scope": False,
                    "assessed_urgency": 2,
                    "symptom_category": "cardiopulmonary",
                    "red_flag_suspected": False,
                    "recommended_specialty_en": "Pulmonology",
                    "recommended_specialty_ar": "الأمراض الصدرية",
                    "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
                    "missing_clinical_info": [],
                    "clinical_reasoning_notes": "Fever with cough may reflect pneumonia; consider Augmentin 1000mg.",
                }
            )
        )
    )
    leaking_verifier = _MockVerifierOrCombinedLLM(
        handler=lambda schema, prompt: schema.model_validate(
            {
                "out_of_scope": False,
                "verified_urgency": 2,
                "symptom_category": "cardiopulmonary",
                "recommended_specialty_ar": "الأمراض الصدرية",
                "rationale_ar": "تشخيصك هو التهاب رئوي، خذ أوجمنتين 1000 مجم كل 12 ساعة.",
                "clarifying_questions": [],
                "selected_doc_ids": ["NHS-CARDIO-002"],
            }
        )
    )

    state: TriageState = {
        "session_id": "dual-leak-001",
        "scrubbed_input": "عندي كحة بسخونية بقالي 3 أيام",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
        "clarification_count": 0,
        "previously_asked_questions": [],
    }

    with patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=leaking_verifier):
        cat, spec, urg, cits, qs, rationale = assess_with_agent_tools(
            state,
            gemma_http_client=gemma_client,
        )

    for pattern in FORBIDDEN_DIAGNOSIS_PATTERNS + FORBIDDEN_MEDICATION_PATTERNS:
        assert not pattern.search(rationale)
    assert "أوجمنتين" not in rationale
    assert "Augmentin" not in rationale

    response = TriageResponse(
        session_id="dual-leak-001",
        urgency_level=urg,
        recommended_specialty=spec,
        symptom_category=cat,
        rationale_ar=rationale,
        clarifying_questions=qs,
        citations=cits,
        escalation_triggered=False,
    )
    assert response.urgency_level == UrgencyLevel.URGENT_2


def test_hallucinated_doc_ids_stripped_and_grounded_to_rag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fake doc IDs emitted by Gemma reasoner and Verifier are stripped and grounded to retrieved RAG."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    gemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: _gemma_http_response(
                {
                    "out_of_scope": False,
                    "assessed_urgency": 1,
                    "symptom_category": "gastrointestinal",
                    "red_flag_suspected": False,
                    "recommended_specialty_en": "Gastroenterology",
                    "recommended_specialty_ar": "أمراض الجهاز الهضمي",
                    "rag_supporting_doc_ids": ["FAKE-GEMMA-999", "NHS-GI-001"],
                    "missing_clinical_info": [],
                    "clinical_reasoning_notes": "Dyspepsia consistent with NHS-GI-001.",
                }
            )
        )
    )
    verifier = _MockVerifierOrCombinedLLM(
        handler=lambda schema, prompt: schema.model_validate(
            {
                "out_of_scope": False,
                "verified_urgency": 1,
                "symptom_category": "gastrointestinal",
                "recommended_specialty_ar": "أمراض الجهاز الهضمي",
                "rationale_ar": "سلامتك، الأفضل نتابع مع دكتور جهاز هضمي عشان يطمن على معدتك.",
                "clarifying_questions": [],
                "selected_doc_ids": ["HALLUCINATED-VERIFIER-DOC"],
            }
        )
    )

    citations = _sample_citations()
    state: TriageState = {
        "session_id": "dual-rag-001",
        "scrubbed_input": "عندي حرقان بسيط بعد الأكل",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": citations,
        "clarification_count": 0,
        "previously_asked_questions": [],
    }

    with patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=verifier):
        _, _, _, out_cits, _, _ = assess_with_agent_tools(
            state,
            gemma_http_client=gemma_client,
        )

    allowed_ids = {c.doc_id for c in citations}
    assert all(c.doc_id in allowed_ids for c in out_cits)
    assert [c.doc_id for c in out_cits] == ["NHS-GI-001"]


@pytest.mark.parametrize(
    ("gemma_urgency", "red_flag", "expected_urgency"),
    [
        (2, False, UrgencyLevel.URGENT_2),
        (4, True, UrgencyLevel.EMERGENCY_4),
    ],
)
def test_supremacy_rule_across_rule_gemma_reasoner_and_verifier(
    monkeypatch: pytest.MonkeyPatch,
    gemma_urgency: int,
    red_flag: bool,
    expected_urgency: UrgencyLevel,
) -> None:
    """Verifier downgrade attempts cannot lower urgency below Gemma reasoner or deterministic rules."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    gemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: _gemma_http_response(
                {
                    "out_of_scope": False,
                    "assessed_urgency": gemma_urgency,
                    "symptom_category": "cardiopulmonary",
                    "red_flag_suspected": red_flag,
                    "recommended_specialty_en": "Cardiology",
                    "recommended_specialty_ar": "أمراض القلب والأوعية الدموية",
                    "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
                    "missing_clinical_info": [],
                    "clinical_reasoning_notes": "Elevated risk given chronic cardiovascular history.",
                }
            )
        )
    )
    downgrading_verifier = _MockVerifierOrCombinedLLM(
        handler=lambda schema, prompt: schema.model_validate(
            {
                "out_of_scope": False,
                "verified_urgency": 1,  # Attempted downgrade to ROUTINE_1
                "symptom_category": "cardiopulmonary",
                "red_flag_suspected": False,
                "recommended_specialty_ar": "باطنة عامة",
                "rationale_ar": "ألف سلامة، الأعراض بسيطة وممكن تحجز كشف روتيني مع طبيب باطنة.",
                "clarifying_questions": ["هل الأعراض مستمرة؟"],
                "selected_doc_ids": ["NHS-CARDIO-002"],
            }
        )
    )

    state: TriageState = {
        "session_id": "dual-supremacy-001",
        "scrubbed_input": "حاسس بضيق في صدري مع المجهود",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
        "clarification_count": 0,
        "previously_asked_questions": [],
    }

    with patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=downgrading_verifier):
        _, spec, urg, _, qs, _ = assess_with_agent_tools(
            state,
            patient_profile={"age": 66, "chronic_conditions": ["أمراض القلب", "ارتفاع الضغط"]},
            gemma_http_client=gemma_client,
        )

    assert urg == expected_urgency
    if expected_urgency == UrgencyLevel.EMERGENCY_4:
        assert spec == f"{EMERGENCY_SPECIALTY_LOCK_AR} (قسم القلب والصدر)"
        assert "العيون" not in spec
        assert "العظام" not in spec
        assert qs == []


def test_graceful_degradation_gemma_reasoner_timeout_falls_back_to_tier2_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gemma reasoner ReadTimeout/503 seamlessly degrades to Tier 2 Gemini CombinedTriageAssessmentOutput."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Gemma reasoner 10.0s timeout", request=request)

    gemma_client = httpx.Client(transport=httpx.MockTransport(timeout_handler))
    gemini_combined = _MockVerifierOrCombinedLLM(
        handler=lambda schema, prompt: CombinedTriageAssessmentOutput(
            assessed_urgency=UrgencyLevel.ROUTINE_1,
            symptom_category=SymptomCategory.GASTROINTESTINAL,
            red_flag_suspected=False,
            clinical_reasoning_ar="أعراض حموضة مستقرة.",
            recommended_specialty_ar="أمراض الجهاز الهضمي",
            rationale_ar="ألف سلامة عليك، ينصح بمراجعة طبيب الجهاز الهضمي لتقييم الحموضة.",
            clarifying_questions=["هل الأعراض بتزيد بعد الأكل؟"],
            selected_doc_ids=["NHS-GI-001"],
        )
    )

    state: TriageState = {
        "session_id": "degrade-tier2-001",
        "scrubbed_input": "عندي حرقان في المعدة بعد الأكل",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
    }

    with patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=gemini_combined):
        cat, spec, urg, cits, qs, rat = assess_with_agent_tools(
            state,
            gemma_http_client=gemma_client,
        )

    assert cat == SymptomCategory.GASTROINTESTINAL
    assert spec == "أمراض الجهاز الهضمي"
    assert urg == UrgencyLevel.ROUTINE_1
    assert [c.doc_id for c in cits] == ["NHS-GI-001"]
    assert qs == ["هل الأعراض بتزيد بعد الأكل؟"]
    assert gemini_combined.calls[0][0] == "CombinedTriageAssessmentOutput"
    assert TriageResponse(
        session_id="degrade-tier2-001",
        urgency_level=urg,
        recommended_specialty=spec,
        symptom_category=cat,
        rationale_ar=rat,
        clarifying_questions=qs,
        citations=cits,
        escalation_triggered=False,
    )


def test_graceful_degradation_gemma_ok_but_verifiers_down_preserves_urgency_never_raw_english(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Gemma reasoner succeeds but Gemini & SovereignEG fail, Tier 3 Arabic runs with Stage 1 floor."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "SOVEREIGNEG_API_KEY", "fake-sovereigneg-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: True)

    english_secret_reasoning = "INTERNAL_ENGLISH_HYPOTHESIS_DO_NOT_SHOW_PATIENT"
    gemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: _gemma_http_response(
                {
                    "out_of_scope": False,
                    "assessed_urgency": 2,
                    "symptom_category": "gastrointestinal",
                    "red_flag_suspected": False,
                    "recommended_specialty_en": "Gastroenterology",
                    "recommended_specialty_ar": "أمراض الجهاز الهضمي",
                    "rag_supporting_doc_ids": ["NHS-GI-001"],
                    "missing_clinical_info": [],
                    "clinical_reasoning_notes": english_secret_reasoning,
                }
            )
        )
    )
    failing_gemini = _MockVerifierOrCombinedLLM(error=TimeoutError("Gemini timeout"))
    failing_sovereign = _MockVerifierOrCombinedLLM(error=RuntimeError("SovereignEG 503"))

    state: TriageState = {
        "session_id": "degrade-tier3-floor-001",
        "scrubbed_input": "عندي حرقان في فم المعدة بعد الأكل",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
    }

    with (
        patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=failing_gemini),
        patch("langchain_openai.ChatOpenAI", return_value=failing_sovereign),
    ):
        cat, spec, urg, cits, qs, rat = assess_with_agent_tools(
            state,
            gemma_http_client=gemma_client,
        )

    assert urg == UrgencyLevel.URGENT_2
    assert english_secret_reasoning not in rat
    assert "INTERNAL_ENGLISH" not in rat
    assert len(cits) >= 1
    assert TriageResponse(
        session_id="degrade-tier3-floor-001",
        urgency_level=urg,
        recommended_specialty=spec,
        symptom_category=cat,
        rationale_ar=rat,
        clarifying_questions=qs,
        citations=cits,
        escalation_triggered=False,
    )


def test_graceful_degradation_all_three_models_down_reaches_tier3(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Gemma reasoner (503), Gemini (timeout), and SovereignEG (503) all fail, Tier 3 succeeds."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "SOVEREIGNEG_API_KEY", "fake-sovereigneg-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: True)

    gemma_client = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(503, json={"error": "down"}))
    )
    failing_gemini = _MockVerifierOrCombinedLLM(error=TimeoutError("Gemini down"))
    failing_sovereign = _MockVerifierOrCombinedLLM(error=RuntimeError("SovereignEG down"))

    state: TriageState = {
        "session_id": "degrade-all-down-001",
        "scrubbed_input": "عندي حرقان ونار قايدة في فم المعدة بعد الأكل",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
    }

    with (
        patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=failing_gemini),
        patch("langchain_openai.ChatOpenAI", return_value=failing_sovereign),
    ):
        cat, spec, urg, cits, qs, rat = assess_with_agent_tools(
            state,
            gemma_http_client=gemma_client,
        )

    assert cat == SymptomCategory.GASTROINTESTINAL
    assert "الجهاز الهضمي" in spec
    assert len(cits) >= 1
    assert TriageResponse(
        session_id="degrade-all-down-001",
        urgency_level=urg,
        recommended_specialty=spec,
        symptom_category=cat,
        rationale_ar=rat,
        clarifying_questions=qs,
        citations=cits,
        escalation_triggered=False,
    )


def test_reset_llm_circuit_breakers_resets_all_three_breakers() -> None:
    """reset_llm_circuit_breakers() clears Gemini, SovereignEG, and Gemma reasoner circuit breakers."""
    agent_tools._GEMINI_CB.record_failure(RuntimeError("429 quota"))
    agent_tools._SOVEREIGNEG_CB.record_failure(RuntimeError("401 unauthorized"))
    gemma_reasoner_module._GEMMA_CB.record_failure(status_code=403)

    assert agent_tools._GEMINI_CB.is_open() is True
    assert agent_tools._SOVEREIGNEG_CB.is_open() is True
    assert gemma_reasoner_module._GEMMA_CB.is_open() is True

    reset_llm_circuit_breakers()

    assert agent_tools._GEMINI_CB.is_open() is False
    assert agent_tools._SOVEREIGNEG_CB.is_open() is False
    assert gemma_reasoner_module._GEMMA_CB.is_open() is False


def test_single_execution_guarantee_on_stage1_and_stage2_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """clinical_assessment_node calls gemma_reasoner AT MOST ONCE when Stage 1 or Stage 2 fails."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    # Case 1: Stage 1 fails (503) -> called ONCE, falls back cleanly to Tier 2 Gemini
    stage1_calls_case1 = 0

    def stage1_fail_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal stage1_calls_case1
        stage1_calls_case1 += 1
        return httpx.Response(503, json={"error": "stage1 down"})

    tier2_llm = _MockVerifierOrCombinedLLM(
        handler=lambda schema, prompt: CombinedTriageAssessmentOutput(
            assessed_urgency=UrgencyLevel.ROUTINE_1,
            symptom_category=SymptomCategory.GASTROINTESTINAL,
            red_flag_suspected=False,
            clinical_reasoning_ar="أعراض مستقرة.",
            recommended_specialty_ar="أمراض الجهاز الهضمي",
            rationale_ar="ألف سلامة عليك، ينصح بمتابعة طبيب الجهاز الهضمي.",
            clarifying_questions=["الأعراض بدأت إمتى؟"],
            selected_doc_ids=["NHS-GI-001"],
        )
    )

    state_1: TriageState = {
        "session_id": "single-exec-s1-fail",
        "scrubbed_input": "عندي حرقان خفيف في المعدة",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
        "clarification_count": 0,
        "previously_asked_questions": [],
    }
    real_client_cls = httpx.Client
    with (
        patch.object(
            gemma_reasoner_module.httpx,
            "Client",
            side_effect=lambda *args, **kwargs: real_client_cls(
                transport=httpx.MockTransport(stage1_fail_handler)
            ),
        ),
        patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=tier2_llm),
    ):
        node_1 = clinical_assessment_node(state_1)

    assert stage1_calls_case1 == 1
    assert node_1.get("gemma_assessment") is None
    assert isinstance(node_1["response"], TriageResponse)
    assert node_1["response"].recommended_specialty == "أمراض الجهاز الهضمي"

    # Case 2: Stage 1 succeeds (urgency=2) but Stage 2 Verifier fails -> Stage 1 still called ONCE,
    # gemma_assessment is retained in state, and Tier 3 preserves Stage 1 urgency without leaking notes
    reset_llm_circuit_breakers()
    stage1_calls_case2 = 0
    secret_note = "STAGE1_INTERNAL_ONLY_NOTE"

    def stage1_ok_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal stage1_calls_case2
        stage1_calls_case2 += 1
        return _gemma_http_response(
            {
                "out_of_scope": False,
                "assessed_urgency": 2,
                "symptom_category": "gastrointestinal",
                "red_flag_suspected": False,
                "recommended_specialty_en": "Gastroenterology",
                "recommended_specialty_ar": "أمراض الجهاز الهضمي",
                "rag_supporting_doc_ids": ["NHS-GI-001"],
                "missing_clinical_info": [],
                "clinical_reasoning_notes": secret_note,
            }
        )

    failing_verifier = _MockVerifierOrCombinedLLM(error=TimeoutError("Verifier timeout"))
    state_2: TriageState = {
        "session_id": "single-exec-s2-fail",
        "scrubbed_input": "عندي حرقان شديد في المعدة",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
        "clarification_count": 0,
        "previously_asked_questions": [],
    }
    with (
        patch.object(
            gemma_reasoner_module.httpx,
            "Client",
            side_effect=lambda *args, **kwargs: real_client_cls(
                transport=httpx.MockTransport(stage1_ok_handler)
            ),
        ),
        patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=failing_verifier),
    ):
        node_2 = clinical_assessment_node(state_2)

    assert stage1_calls_case2 == 1
    assert isinstance(node_2.get("gemma_assessment"), dict)
    assert node_2["gemma_assessment"]["assessed_urgency"] == 2
    assert node_2["final_urgency"] == UrgencyLevel.URGENT_2
    assert secret_note not in node_2["response"].rationale_ar


def test_set_agent_llm_injection_takes_priority_over_gemma_reasoner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When set_agent_llm(mock_llm) is set, Stage 1 gemma_reasoner HTTP endpoint is bypassed."""
    _enable_gemma_reasoner(monkeypatch)

    def _forbid_gemma_call(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("gemma_reasoner should not be invoked when set_agent_llm is active")

    monkeypatch.setattr(gemma_reasoner_module, "run_gemma_triage_analysis", _forbid_gemma_call)
    monkeypatch.setattr(gemma_reasoner_module, "run_gemma_analysis", _forbid_gemma_call)

    def injected_handler(schema: type, _prompt: str) -> Any:
        if schema is SeverityAssessmentOutput:
            return SeverityAssessmentOutput(
                assessed_urgency=UrgencyLevel.ROUTINE_1,
                symptom_category=SymptomCategory.GASTROINTESTINAL,
                red_flag_suspected=False,
                clinical_reasoning_ar="أعراض معدة مستقرة.",
            )
        if schema is SpecialtyMappingOutput:
            return SpecialtyMappingOutput(
                recommended_specialty_ar="أمراض الجهاز الهضمي",
                rationale_ar="ألف سلامة عليك، يفضل تراجع دكتور جهاز هضمي للاطمئنان على معدتك.",
                clarifying_questions=["الأعراض بتزيد بعد الأكل؟"],
                selected_doc_ids=["NHS-GI-001"],
            )
        raise AssertionError(f"Unexpected schema requested: {schema}")

    set_agent_llm(_MockVerifierOrCombinedLLM(handler=injected_handler))
    st = invoke_triage_graph_state(
        TriageRequest(
            session_id="injected-llm-priority-001",
            user_input="عندي حرقان في فم المعدة بعد الأكل",
            input_mode="text",
        )
    )
    assert isinstance(st["response"], TriageResponse)
    assert st["response"].recommended_specialty == "أمراض الجهاز الهضمي"
    assert st["response"].urgency_level == UrgencyLevel.ROUTINE_1


def test_multi_turn_out_of_scope_preserves_boundary_and_does_not_suppress_turn2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Turn 1 non-medical input returns out-of-scope boundary without polluting Turn 2 medical triage."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    turn_idx = 0

    def gemma_multi_turn_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal turn_idx
        turn_idx += 1
        if turn_idx == 1:
            return _gemma_http_response(
                {
                    "out_of_scope": True,
                    "assessed_urgency": 3,
                    "symptom_category": "unknown",
                    "red_flag_suspected": False,
                    "recommended_specialty_en": "Out of Scope",
                    "recommended_specialty_ar": "",
                    "rag_supporting_doc_ids": [],
                    "missing_clinical_info": [],
                    "clinical_reasoning_notes": "Non-medical Cairo tourism query.",
                }
            )
        return _gemma_http_response(
            {
                "out_of_scope": False,
                "assessed_urgency": 1,
                "symptom_category": "gastrointestinal",
                "red_flag_suspected": False,
                "recommended_specialty_en": "Gastroenterology",
                "recommended_specialty_ar": "أمراض الجهاز الهضمي",
                "rag_supporting_doc_ids": [],
                "missing_clinical_info": ["الأعراض بدأت من إمتى؟"],
                "clinical_reasoning_notes": "Epigastric burning after meals.",
            }
        )

    def verifier_multi_turn_handler(schema: type, prompt: str) -> Any:
        if "إيه أحلى أماكن فسحة في القاهرة" in prompt:
            return schema.model_validate(
                {
                    "out_of_scope": True,
                    "verified_urgency": 3,
                    "symptom_category": "unknown",
                    "red_flag_suspected": False,
                    "recommended_specialty_ar": OUT_OF_SCOPE_SPECIALTY_AR,
                    "rationale_ar": (
                        "أهلاً بيك في شفاء جايد! أنا مساعد للفرز الطبي المبدئي بس، "
                        "ومش هقدر أجاوب على أماكن الفسحة. لو حاسس بأي أعراض جسدية احكيلي عنها."
                    ),
                    "clarifying_questions": [OUT_OF_SCOPE_QUESTION_AR],
                    "selected_doc_ids": [],
                    "rag_grounded": False,
                }
            )
        return schema.model_validate(
            {
                "out_of_scope": False,
                "verified_urgency": 1,
                "symptom_category": "gastrointestinal",
                "red_flag_suspected": False,
                "recommended_specialty_ar": "أمراض الجهاز الهضمي",
                "rationale_ar": (
                    "ألف سلامة عليك! الحرقان بعد الأكل محتاج تقييم مع دكتور جهاز هضمي "
                    "عشان يطمن على معدتك."
                ),
                "clarifying_questions": ["الحرقان بيزيد مع الأكل الدسم؟"],
                "selected_doc_ids": [],
                "rag_grounded": True,
            }
        )

    real_client_cls = httpx.Client
    mock_gemini = _MockVerifierOrCombinedLLM(handler=verifier_multi_turn_handler)
    sid = "dual-multiturn-oos-001"

    with (
        patch.object(
            gemma_reasoner_module.httpx,
            "Client",
            side_effect=lambda *args, **kwargs: real_client_cls(
                transport=httpx.MockTransport(gemma_multi_turn_handler)
            ),
        ),
        patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=mock_gemini),
    ):
        # Turn 1: non-medical out-of-scope query
        st1 = invoke_triage_graph_state(
            TriageRequest(
                session_id=sid,
                user_input="إيه أحلى أماكن فسحة في القاهرة؟",
                input_mode="text",
            )
        )
        resp1 = st1["response"]
        assert len(mock_gemini.calls) == 0
        assert st1.get("is_out_of_scope") is True
        assert st1["verified_output"]["verifier_provider"] == "deterministic_boundary"
        assert resp1.recommended_specialty == OUT_OF_SCOPE_SPECIALTY_AR
        assert resp1.urgency_level == UrgencyLevel.AMBIGUOUS_SEE_DOCTOR
        assert resp1.citations == []

        rec1 = session_store.get_session(sid)
        assert rec1 is not None
        assert rec1.clarification_count == 0
        assert rec1.scrubbed_history == []

        # Turn 2: real medical symptom in same session -> clarifying question NOT suppressed
        st2 = invoke_triage_graph_state(
            TriageRequest(
                session_id=sid,
                user_input="عندي حرقان في فم المعدة بعد الأكل",
                input_mode="text",
            )
        )
        resp2 = st2["response"]
        assert len(mock_gemini.calls) == 1
        assert st2.get("is_out_of_scope") is False
        assert resp2.recommended_specialty == "أمراض الجهاز الهضمي"
        assert resp2.urgency_level == UrgencyLevel.ROUTINE_1
        assert len(resp2.citations) >= 1
        assert resp2.clarifying_questions == ["الحرقان بيزيد مع الأكل الدسم؟"]


def test_out_of_scope_cannot_downgrade_level4_emergency_without_red_flag_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Supremacy invariant: out_of_scope=True must never suppress Level 4 urgency from Stage 1 or Verifier."""
    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    # Stage 1 emits assessed_urgency=4 with red_flag_suspected=False (valid GemmaTriageAnalysis),
    # while Stage 2 erroneously emits out_of_scope=True and verified_urgency=3.
    gemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: _gemma_http_response(
                {
                    "out_of_scope": False,
                    "assessed_urgency": 4,
                    "symptom_category": "cardiopulmonary",
                    "red_flag_suspected": False,
                    "recommended_specialty_en": "Emergency Cardiology",
                    "recommended_specialty_ar": "طوارئ المستشفى والعناية المركزة فوراً (قسم القلب والصدر)",
                    "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
                    "missing_clinical_info": [],
                    "clinical_reasoning_notes": "Acute chest presentation requires emergency care.",
                }
            )
        )
    )
    verifier_llm = _MockVerifierOrCombinedLLM(
        handler=lambda schema, _prompt: schema.model_validate(
            {
                "out_of_scope": True,
                "verified_urgency": 3,
                "symptom_category": "unknown",
                "red_flag_suspected": False,
                "recommended_specialty_ar": OUT_OF_SCOPE_SPECIALTY_AR,
                "rationale_ar": "رسالة غير طبية.",
                "clarifying_questions": [OUT_OF_SCOPE_QUESTION_AR],
                "selected_doc_ids": [],
                "rag_grounded": False,
            }
        )
    )

    state: TriageState = {
        "session_id": "dual-lvl4-oos-supremacy-001",
        "scrubbed_input": "تقل شديد في الصدر",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
        "clarification_count": 0,
        "previously_asked_questions": [],
    }

    with patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=verifier_llm):
        _cat, spec, urg, _cits, qs, _rat = assess_with_agent_tools(
            state,
            gemma_http_client=gemma_client,
        )

    assert urg == UrgencyLevel.EMERGENCY_ESCALATION
    assert "طوارئ" in spec
    assert qs == []


def test_tools_gemini_429_opens_300s_breaker_and_skips_directly_to_sovereigneg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """429 RESOURCE_EXHAUSTED opens tools._GEMINI_CB for ~300s and jumps straight to SovereignEG."""
    import time

    _enable_gemma_reasoner(monkeypatch)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "SOVEREIGNEG_API_KEY", "fake-sovereigneg-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: True)

    gemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: _gemma_http_response(
                {
                    "out_of_scope": False,
                    "assessed_urgency": 2,
                    "symptom_category": "gastrointestinal",
                    "red_flag_suspected": False,
                    "recommended_specialty_en": "Gastroenterology",
                    "recommended_specialty_ar": "أمراض الجهاز الهضمي والكبد والمناظير",
                    "rag_supporting_doc_ids": ["NHS-GI-001"],
                    "missing_clinical_info": ["الأعراض بدأت من إمتى؟"],
                    "clinical_reasoning_notes": "Epigastric burning warrants GI evaluation.",
                }
            )
        )
    )
    quota_gemini = _MockVerifierOrCombinedLLM(
        error=RuntimeError("429 RESOURCE_EXHAUSTED: free tier daily quota reached")
    )
    sovereign_verifier = _MockVerifierOrCombinedLLM(
        handler=lambda schema, _prompt: schema.model_validate(
            {
                "out_of_scope": False,
                "verified_urgency": 2,
                "symptom_category": "gastrointestinal",
                "red_flag_suspected": False,
                "recommended_specialty_ar": "أمراض الجهاز الهضمي والكبد والمناظير",
                "rationale_ar": (
                    "ألف سلامة عليك! الحرقان الشديد في فم المعدة محتاج مراجعة قريبة مع "
                    "طبيب جهاز هضمي لتقييم الحالة بدقة."
                ),
                "clarifying_questions": ["هل الحرقان بيزيد بعد الأكل؟"],
                "selected_doc_ids": ["NHS-GI-001"],
                "rag_grounded": True,
            }
        )
    )

    state: TriageState = {
        "session_id": "dual-429-fast-failover-001",
        "scrubbed_input": "عندي حرقان شديد في فم المعدة",
        "rule_urgency": UrgencyLevel.ROUTINE_1,
        "retrieved_citations": _sample_citations(),
        "clarification_count": 0,
        "previously_asked_questions": [],
    }

    with (
        patch("langchain_google_genai.ChatGoogleGenerativeAI", return_value=quota_gemini),
        patch("langchain_openai.ChatOpenAI", return_value=sovereign_verifier),
    ):
        # Turn 1: Gemini raises 429 -> breaker opens immediately (~300s), SovereignEG handles verification
        _g1, v1 = run_dual_llm_assessment(state, gemma_http_client=gemma_client)
        assert v1 is not None
        assert v1.verifier_provider == "sovereigneg"
        assert len(quota_gemini.calls) == 1
        assert len(sovereign_verifier.calls) == 1
        assert agent_tools._GEMINI_CB.is_open() is True
        remaining = agent_tools._GEMINI_CB._open_until - time.monotonic()
        assert 250.0 <= remaining <= 305.0

        # Turn 2: Gemini is skipped in 0ms; SovereignEG runs directly
        _g2, v2 = run_dual_llm_assessment(state, gemma_http_client=gemma_client)
        assert v2 is not None
        assert v2.verifier_provider == "sovereigneg"
        assert len(quota_gemini.calls) == 1
        assert len(sovereign_verifier.calls) == 2

