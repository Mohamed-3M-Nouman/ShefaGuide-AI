"""End-to-end offline integration & fault-injection tests for the Dual-LLM triage pipeline."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import httpx
import pytest

import app.agent.medgemma as medgemma_module
import app.agent.tools as agent_tools
from app.agent import (
    TriageState,
    assess_with_agent_tools,
    clinical_assessment_node,
    invoke_triage_graph_state,
    set_agent_llm,
    set_clinical_assessor_hook,
)
from app.agent.medgemma import MedGemmaAnalysis
from app.agent.tools import (
    CombinedTriageAssessmentOutput,
    reset_llm_circuit_breakers,
    run_dual_llm_assessment,
)
from app.agent.verifier import EMERGENCY_SPECIALTY_LOCK_AR, VerifiedTriageOutput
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


def _medgemma_http_response(payload_dict: dict[str, Any]) -> httpx.Response:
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


@pytest.fixture(autouse=True)
def _isolate_dual_llm_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Reset hooks, circuit breakers, cached LLMs, and MEDGEMMA_* env vars around each test."""
    for var in (
        "MEDGEMMA_API_URL",
        "MEDGEMMA_API_KEY",
        "MEDGEMMA_MODEL",
        "MEDGEMMA_TIMEOUT",
        "MEDGEMMA_MAX_TOKENS",
        "MEDGEMMA_ENABLED",
    ):
        monkeypatch.delenv(var, raising=False)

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
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    medgemma_requests: list[str] = []

    def medgemma_handler(request: httpx.Request) -> httpx.Response:
        medgemma_requests.append(request.content.decode("utf-8"))
        return _medgemma_http_response(
            {
                "assessed_urgency": 2,
                "symptom_category": "cardiopulmonary",
                "red_flag_suspected": False,
                "clinical_hypotheses_internal": ["Exertional dyspnea", "Angina equivalent"],
                "recommended_specialty_en": "Cardiology",
                "recommended_specialty_ar": "أمراض القلب والأوعية الدموية",
                "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
                "missing_clinical_info": ["Symptom duration"],
                "clinical_reasoning_en": "Subacute exertional tightness warrants prompt cardiology review.",
            }
        )

    medgemma_client = httpx.Client(transport=httpx.MockTransport(medgemma_handler))

    def gemini_handler(schema: type, prompt: str) -> Any:
        return schema.model_validate(
            {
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
        medgemma_out, verified_out = run_dual_llm_assessment(
            state,
            patient_profile=raw_profile,
            medgemma_http_client=medgemma_client,
        )
        assert isinstance(medgemma_out, MedGemmaAnalysis)
        assert isinstance(verified_out, VerifiedTriageOutput)
        assert verified_out.used_medgemma is True
        assert verified_out.verifier_provider == "gemini"
        assert verified_out.verification_passed is True

        # Verify Zero-PHI in both MedGemma HTTP request body and Verifier LLM prompt
        assert len(medgemma_requests) == 1
        verifier_prompt = mock_gemini.calls[0][2]
        for phi in ("أحمد محمود", "ahmed@example.com", "01012345678", "29501011234567"):
            assert phi not in medgemma_requests[0]
            assert phi not in verifier_prompt

        # Verify assess_with_agent_tools 6-tuple contract
        cat, spec, urg, out_cits, qs, rat = assess_with_agent_tools(
            state,
            patient_profile=raw_profile,
            medgemma_http_client=medgemma_client,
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
            medgemma_module.httpx,
            "Client",
            side_effect=lambda *args, **kwargs: real_client_cls(
                transport=httpx.MockTransport(medgemma_handler)
            ),
        ):
            node_out = clinical_assessment_node(state)
            assert isinstance(node_out["response"], TriageResponse)
            assert node_out["final_urgency"] == UrgencyLevel.URGENT_2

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


def test_medgemma_leaks_diagnosis_and_drug_verifier_filters_100_percent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Internal diagnosis/medication leaks from MedGemma and Verifier are scrubbed completely."""
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    medgemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: _medgemma_http_response(
                {
                    "assessed_urgency": 2,
                    "symptom_category": "cardiopulmonary",
                    "clinical_hypotheses_internal": ["Bacterial pneumonia - consider Augmentin 1000mg"],
                    "recommended_specialty_en": "Pulmonology",
                    "recommended_specialty_ar": "الأمراض الصدرية",
                    "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
                    "clinical_reasoning_en": "Fever with productive cough may reflect pneumonia.",
                }
            )
        )
    )
    leaking_verifier = _MockVerifierOrCombinedLLM(
        handler=lambda schema, prompt: schema.model_validate(
            {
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
            medgemma_http_client=medgemma_client,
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
    """Fake doc IDs emitted by MedGemma and Verifier are stripped and grounded to retrieved RAG."""
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    medgemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: _medgemma_http_response(
                {
                    "assessed_urgency": 1,
                    "symptom_category": "gastrointestinal",
                    "recommended_specialty_en": "Gastroenterology",
                    "rag_supporting_doc_ids": ["FAKE-MEDGEMMA-999", "NHS-GI-001"],
                    "clinical_reasoning_en": "Dyspepsia consistent with NHS-GI-001.",
                }
            )
        )
    )
    verifier = _MockVerifierOrCombinedLLM(
        handler=lambda schema, prompt: schema.model_validate(
            {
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
            medgemma_http_client=medgemma_client,
        )

    allowed_ids = {c.doc_id for c in citations}
    assert all(c.doc_id in allowed_ids for c in out_cits)
    assert [c.doc_id for c in out_cits] == ["NHS-GI-001"]


@pytest.mark.parametrize(
    ("medgemma_urgency", "red_flag", "expected_urgency"),
    [
        (2, False, UrgencyLevel.URGENT_2),
        (4, True, UrgencyLevel.EMERGENCY_4),
    ],
)
def test_supremacy_rule_across_rule_medgemma_and_verifier(
    monkeypatch: pytest.MonkeyPatch,
    medgemma_urgency: int,
    red_flag: bool,
    expected_urgency: UrgencyLevel,
) -> None:
    """Verifier downgrade attempts cannot lower urgency below MedGemma or deterministic rules."""
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    medgemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: _medgemma_http_response(
                {
                    "assessed_urgency": medgemma_urgency,
                    "symptom_category": "cardiopulmonary",
                    "red_flag_suspected": red_flag,
                    "recommended_specialty_en": "Cardiology",
                    "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
                    "clinical_reasoning_en": "Elevated risk given chronic cardiovascular history.",
                }
            )
        )
    )
    downgrading_verifier = _MockVerifierOrCombinedLLM(
        handler=lambda schema, prompt: schema.model_validate(
            {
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
            medgemma_http_client=medgemma_client,
        )

    assert urg == expected_urgency
    if expected_urgency == UrgencyLevel.EMERGENCY_4:
        assert spec == f"{EMERGENCY_SPECIALTY_LOCK_AR} (قسم القلب والصدر)"
        assert "العيون" not in spec
        assert "العظام" not in spec
        assert qs == []


def test_graceful_degradation_medgemma_timeout_falls_back_to_tier2_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MedGemma ReadTimeout/503 seamlessly degrades to Tier 2 Gemini CombinedTriageAssessmentOutput."""
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: False)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("MedGemma 1.8s timeout", request=request)

    medgemma_client = httpx.Client(transport=httpx.MockTransport(timeout_handler))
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
            medgemma_http_client=medgemma_client,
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


def test_graceful_degradation_medgemma_ok_but_verifiers_down_preserves_urgency_never_raw_english(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When MedGemma succeeds but Gemini & SovereignEG fail, Tier 3 Arabic runs with MedGemma floor."""
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "SOVEREIGNEG_API_KEY", "fake-sovereigneg-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: True)

    english_secret_reasoning = "INTERNAL_ENGLISH_HYPOTHESIS_DO_NOT_SHOW_PATIENT"
    medgemma_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda req: _medgemma_http_response(
                {
                    "assessed_urgency": 2,
                    "symptom_category": "gastrointestinal",
                    "recommended_specialty_en": "Gastroenterology",
                    "clinical_reasoning_en": english_secret_reasoning,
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
            medgemma_http_client=medgemma_client,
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
    """When MedGemma (503), Gemini (timeout), and SovereignEG (503) all fail, Tier 3 succeeds."""
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-gemini-key")
    monkeypatch.setattr(settings, "SOVEREIGNEG_API_KEY", "fake-sovereigneg-key")
    monkeypatch.setattr(agent_tools, "_has_live_gemini_key", lambda: True)
    monkeypatch.setattr(agent_tools, "_has_live_sovereigneg_key", lambda: True)

    medgemma_client = httpx.Client(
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
            medgemma_http_client=medgemma_client,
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
    """reset_llm_circuit_breakers() clears Gemini, SovereignEG, and MedGemma circuit breakers."""
    agent_tools._GEMINI_CB.record_failure(RuntimeError("429 quota"))
    agent_tools._SOVEREIGNEG_CB.record_failure(RuntimeError("401 unauthorized"))
    medgemma_module._MEDGEMMA_CB.record_failure(status_code=403)

    assert agent_tools._GEMINI_CB.is_open() is True
    assert agent_tools._SOVEREIGNEG_CB.is_open() is True
    assert medgemma_module._MEDGEMMA_CB.is_open() is True

    reset_llm_circuit_breakers()

    assert agent_tools._GEMINI_CB.is_open() is False
    assert agent_tools._SOVEREIGNEG_CB.is_open() is False
    assert medgemma_module._MEDGEMMA_CB.is_open() is False
