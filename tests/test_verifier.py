"""Offline deterministic unit tests for app/agent/verifier.py."""

from __future__ import annotations

import logging
from typing import Any

import pytest

import app.agent.verifier as verifier_module
from app.agent.medgemma import MedGemmaAnalysis
from app.agent.verifier import (
    DEFAULT_VERIFIER_TIMEOUT_SECONDS,
    EMERGENCY_SPECIALTY_LOCK_AR,
    VerifiedTriageOutput,
    _RawVerifierLLMOutput,
    audit_and_sanitize_verified_output,
    build_verifier_prompt,
    get_verifier_timeout,
    run_gemini_verification,
)
from app.schemas.triage import (
    SourceCitation,
    SymptomCategory,
    TriageResponse,
    UrgencyLevel,
)


@pytest.fixture(autouse=True)
def _isolate_verifier_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Isolate VERIFIER_TIMEOUT, disable live API key probes, and clear cached clients."""
    monkeypatch.delenv("VERIFIER_TIMEOUT", raising=False)
    monkeypatch.setattr(verifier_module, "_has_live_gemini_key", lambda: False)
    monkeypatch.setattr(verifier_module, "_has_live_sovereigneg_key", lambda: False)
    verifier_module._CACHED_GEMINI_SIG = None
    verifier_module._CACHED_GEMINI_LLM = None
    verifier_module._CACHED_SOVEREIGNEG_SIG = None
    verifier_module._CACHED_SOVEREIGNEG_LLM = None
    yield
    verifier_module._CACHED_GEMINI_SIG = None
    verifier_module._CACHED_GEMINI_LLM = None
    verifier_module._CACHED_SOVEREIGNEG_SIG = None
    verifier_module._CACHED_SOVEREIGNEG_LLM = None


def _sample_citations() -> list[SourceCitation]:
    return [
        SourceCitation(
            doc_id="WHO-CARDIO-001",
            source="WHO",
            title="Acute Chest Pain Triage",
            url="https://www.who.int/cardio-001",
            snippet="Exertional chest tightness with shortness of breath requires prompt evaluation.",
        ),
        SourceCitation(
            doc_id="NHS-CARDIO-002",
            source="NHS",
            title="Heart Symptom Guidance",
            url="https://www.nhs.uk/cardio-002",
            snippet="Seek urgent assessment for persistent chest discomfort.",
        ),
    ]


def _sample_medgemma(
    *,
    assessed_urgency: UrgencyLevel = UrgencyLevel.URGENT_SPECIALIST,
    symptom_category: SymptomCategory = SymptomCategory.CARDIOPULMONARY,
    red_flag_suspected: bool = False,
    rag_supporting_doc_ids: list[str] | None = None,
) -> MedGemmaAnalysis:
    return MedGemmaAnalysis(
        assessed_urgency=assessed_urgency,
        symptom_category=symptom_category,
        red_flag_suspected=red_flag_suspected,
        clinical_hypotheses_internal=["Stable angina", "Gastroesophageal reflux"],
        recommended_specialty_en="Cardiology",
        recommended_specialty_ar="قلب وأوعية دموية",
        rag_supporting_doc_ids=(
            ["WHO-CARDIO-001"] if rag_supporting_doc_ids is None else rag_supporting_doc_ids
        ),
        missing_clinical_info=["Duration and radiation of chest pain"],
        clinical_reasoning_en=(
            "Subacute exertional chest tightness warrants prompt outpatient cardiology review."
        ),
        model_name="google/medgemma-1.5-4b-it",
        latency_ms=145.0,
    )


def _valid_raw_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "verified_urgency": "URGENT_2",
        "symptom_category": "cardiopulmonary",
        "red_flag_suspected": False,
        "recommended_specialty_ar": "قلب وأوعية دموية",
        "rationale_ar": (
            "ألف سلامة عليك! حاسين بقلقك من ضيق الصدر، والأفضل تحجز كشف مع دكتور "
            "قلب وأوعية دموية في أقرب وقت عشان يطمنك ويفحص الحالة بشكل دقيق."
        ),
        "clarifying_questions": ["الوجع بيزيد مع المجهود؟"],
        "selected_doc_ids": ["WHO-CARDIO-001"],
        "rag_grounded": True,
        "verification_notes_internal": "Confirmed against WHO-CARDIO-001.",
    }
    payload.update(overrides)
    return payload


class _FakeStructuredInvoker:
    def __init__(
        self,
        parent: _FakeVerifierLLM,
        schema: type[Any],
        method: str | None,
    ) -> None:
        self._parent = parent
        self._schema = schema
        self._method = method

    def invoke(self, prompt: str) -> Any:
        self._parent.prompts.append(prompt)
        self._parent.methods.append(self._method)
        if self._parent.error is not None:
            raise self._parent.error
        return self._parent.response


class _FakeVerifierLLM:
    def __init__(
        self,
        response: Any = None,
        *,
        error: Exception | None = None,
        reject_method_kwarg: bool = False,
    ) -> None:
        self.response = response
        self.error = error
        self.reject_method_kwarg = reject_method_kwarg
        self.prompts: list[str] = []
        self.methods: list[str | None] = []

    def with_structured_output(self, schema: type[Any], **kwargs: Any) -> _FakeStructuredInvoker:
        if self.reject_method_kwarg and "method" in kwargs:
            raise TypeError("unexpected keyword argument 'method'")
        return _FakeStructuredInvoker(self, schema, kwargs.get("method"))


def _to_triage_response(
    verified: VerifiedTriageOutput,
    citations: list[SourceCitation],
) -> TriageResponse:
    selected = [c for c in citations if c.doc_id in set(verified.selected_doc_ids)]
    return TriageResponse(
        session_id="sess-verifier-001",
        urgency_level=verified.verified_urgency,
        recommended_specialty=verified.recommended_specialty_ar,
        symptom_category=verified.symptom_category,
        rationale_ar=verified.rationale_ar,
        clarifying_questions=verified.clarifying_questions,
        citations=selected,
        escalation_triggered=(verified.verified_urgency == UrgencyLevel.EMERGENCY_ESCALATION),
    )


def test_dual_llm_happy_path_zero_phi_and_triage_response_valid() -> None:
    citations = _sample_citations()
    medgemma = _sample_medgemma()
    raw_profile = {
        "name": "أحمد محمد علي",
        "email": "ahmed.patient@example.com",
        "phone": "01012345678",
        "national_id": "29501011234567",
        "user_id": "usr_998877",
        "age": 48,
        "gender": "ذكر",
        "chronic_conditions": ["ضغط دم مرتفع تليفوني 01012345678", "السكري"],
        "allergies": ["البنسلين ahmed.patient@example.com"],
    }
    mock_llm = _FakeVerifierLLM(response=_valid_raw_payload())

    result = run_gemini_verification(
        "أنا اسمي أحمد محمد وعندي ضيق في صدري مع المجهود",
        medgemma_analysis=medgemma,
        retrieved_citations=citations,
        matched_slang_terms=[
            {
                "slang": "نهجان",
                "meaning_ar": "ضيق في التنفس",
                "category": "cardiopulmonary",
                "confidence": 0.94,
            }
        ],
        patient_profile=raw_profile,
        chat_history=["رقمي 01012345678 وبريد المريض ahmed.patient@example.com"],
        clarification_count=0,
        llm=mock_llm,
    )

    assert result is not None
    assert isinstance(result, VerifiedTriageOutput)
    assert result.used_medgemma is True
    assert result.verification_passed is True
    assert result.filtered_violations == []
    assert result.verified_urgency == UrgencyLevel.URGENT_SPECIALIST
    assert result.symptom_category == SymptomCategory.CARDIOPULMONARY
    assert result.selected_doc_ids == ["WHO-CARDIO-001"]

    assert len(mock_llm.prompts) == 1
    prompt = mock_llm.prompts[0]
    assert "DUAL-LLM VERIFICATION MODE" in prompt
    assert "Stable angina" in prompt
    assert "Subacute exertional chest tightness" in prompt
    assert "[WHO-CARDIO-001] (WHO) Acute Chest Pain Triage:" in prompt
    assert '"age": 48' in prompt
    assert '"gender": "male"' in prompt
    assert "السكري" in prompt
    assert "البنسلين [REDACTED]" in prompt

    for phi_token in (
        "أحمد محمد علي",
        "أحمد محمد",
        "ahmed.patient@example.com",
        "01012345678",
        "29501011234567",
        "usr_998877",
    ):
        assert phi_token not in prompt

    triage_response = _to_triage_response(result, citations)
    assert triage_response.urgency_level == UrgencyLevel.URGENT_SPECIALIST
    assert len(triage_response.citations) == 1


@pytest.mark.parametrize(
    "leaked_rationale",
    [
        "تشخيصك هو التهاب رئوي حاد وتحتاج راحة تامة.",
        "أنت مصاب بـ التهاب رئوي حاد بناءً على كلامك.",
    ],
)
def test_forbidden_diagnosis_is_filtered_and_passes_triage_response(
    leaked_rationale: str,
) -> None:
    citations = _sample_citations()
    medgemma = _sample_medgemma()
    mock_llm = _FakeVerifierLLM(response=_valid_raw_payload(rationale_ar=leaked_rationale))

    result = run_gemini_verification(
        "عندي كحة ونهجان",
        medgemma_analysis=medgemma,
        retrieved_citations=citations,
        llm=mock_llm,
    )

    assert result is not None
    assert result.verification_passed is False
    assert "forbidden_diagnosis" in result.filtered_violations
    assert "تشخيصك" not in result.rationale_ar
    assert "مصاب" not in result.rationale_ar
    assert "ألف سلامة عليك!" in result.rationale_ar

    triage_response = _to_triage_response(result, citations)
    assert triage_response.rationale_ar == result.rationale_ar


def test_forbidden_medication_is_filtered_and_passes_triage_response() -> None:
    citations = _sample_citations()
    raw = _RawVerifierLLMOutput.model_validate(
        _valid_raw_payload(rationale_ar="خذ أوجمنتين 1000 ملجم كل 12 ساعة لمدة أسبوع وهتبقى كويس.")
    )

    audited = audit_and_sanitize_verified_output(
        raw,
        medgemma_analysis=_sample_medgemma(),
        retrieved_citations=citations,
    )

    assert audited.verification_passed is False
    assert "forbidden_medication" in audited.filtered_violations
    assert "أوجمنتين" not in audited.rationale_ar
    assert "1000" not in audited.rationale_ar

    triage_response = _to_triage_response(audited, citations)
    assert triage_response.rationale_ar == audited.rationale_ar


@pytest.mark.parametrize(
    "unsafe_question",
    [
        "هل جربت أوجمنتين 1000 ملجم قبل كده؟",
        "هل تشخيصك هو التهاب شعبي من دكتور سابق؟",
    ],
)
def test_unsafe_clarifying_questions_are_dropped(unsafe_question: str) -> None:
    citations = _sample_citations()
    mock_llm = _FakeVerifierLLM(
        response=_valid_raw_payload(
            clarifying_questions=[unsafe_question, "الأعراض بدأت إمتى بالظبط؟"]
        )
    )

    result = run_gemini_verification(
        "عندي كحة وسخونية",
        medgemma_analysis=_sample_medgemma(),
        retrieved_citations=citations,
        llm=mock_llm,
    )

    assert result is not None
    assert result.verification_passed is False
    assert "unsafe_question_removed" in result.filtered_violations
    assert result.clarifying_questions == ["الأعراض بدأت إمتى بالظبط؟"]


def test_hallucinated_rag_doc_ids_stripped_and_anchored_to_valid_citations() -> None:
    citations = _sample_citations()

    # 1. Mixed valid + fake IDs -> keeps only valid, deduplicated, records violation
    mixed_raw = _RawVerifierLLMOutput.model_validate(
        _valid_raw_payload(
            selected_doc_ids=["FAKE-DOC-999", "WHO-CARDIO-001", "WHO-CARDIO-001", "HALLU-2"]
        )
    )
    mixed_audited = audit_and_sanitize_verified_output(
        mixed_raw,
        medgemma_analysis=_sample_medgemma(),
        retrieved_citations=citations,
    )
    assert mixed_audited.selected_doc_ids == ["WHO-CARDIO-001"]
    assert "hallucinated_doc_id" in mixed_audited.filtered_violations

    # 2. All LLM IDs fake -> falls back to MedGemma's valid rag_supporting_doc_ids
    all_fake_raw = _RawVerifierLLMOutput.model_validate(
        _valid_raw_payload(selected_doc_ids=["FAKE-A", "FAKE-B"])
    )
    mg_fallback_audited = audit_and_sanitize_verified_output(
        all_fake_raw,
        medgemma_analysis=_sample_medgemma(rag_supporting_doc_ids=["FAKE-MG", "NHS-CARDIO-002"]),
        retrieved_citations=citations,
    )
    assert mg_fallback_audited.selected_doc_ids == ["NHS-CARDIO-002"]
    assert "hallucinated_doc_id" in mg_fallback_audited.filtered_violations

    # 3. All LLM & MedGemma IDs fake -> falls back to retrieved_citations[0].doc_id
    first_citation_audited = audit_and_sanitize_verified_output(
        all_fake_raw,
        medgemma_analysis=None,
        retrieved_citations=citations,
    )
    assert first_citation_audited.selected_doc_ids == ["WHO-CARDIO-001"]
    assert "hallucinated_doc_id" in first_citation_audited.filtered_violations


def test_supremacy_rule_blocks_urgency_downgrade_from_urgent_to_routine() -> None:
    citations = _sample_citations()
    medgemma = _sample_medgemma(assessed_urgency=UrgencyLevel.URGENT_SPECIALIST)
    mock_llm = _FakeVerifierLLM(response=_valid_raw_payload(verified_urgency="ROUTINE_1"))

    result = run_gemini_verification(
        "عندي ألم في الصدر",
        medgemma_analysis=medgemma,
        retrieved_citations=citations,
        llm=mock_llm,
    )

    assert result is not None
    assert result.verified_urgency == UrgencyLevel.URGENT_SPECIALIST
    assert "urgency_downgrade_blocked" in result.filtered_violations


def test_supremacy_rule_and_emergency_lock_on_medgemma_emergency() -> None:
    citations = _sample_citations()
    medgemma = _sample_medgemma(
        assessed_urgency=UrgencyLevel.EMERGENCY_ESCALATION,
        red_flag_suspected=True,
    )
    mock_llm = _FakeVerifierLLM(
        response=_valid_raw_payload(
            verified_urgency="ROUTINE_1",
            red_flag_suspected=False,
            recommended_specialty_ar="باطنة",
            clarifying_questions=["الألم بدأ من إمتى؟"],
        )
    )

    result = run_gemini_verification(
        "ألم شديد في الصدر مع عرق بارد",
        medgemma_analysis=medgemma,
        retrieved_citations=citations,
        llm=mock_llm,
    )

    assert result is not None
    assert result.verified_urgency == UrgencyLevel.EMERGENCY_ESCALATION
    assert "urgency_downgrade_blocked" in result.filtered_violations
    expected_cardio_emergency = f"{EMERGENCY_SPECIALTY_LOCK_AR} (قسم القلب والصدر)"
    assert result.recommended_specialty_ar == expected_cardio_emergency
    assert "العيون" not in result.recommended_specialty_ar
    assert "العظام" not in result.recommended_specialty_ar
    assert result.clarifying_questions == []

    triage_response = _to_triage_response(result, citations)
    assert triage_response.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION
    assert triage_response.escalation_triggered is True
    assert triage_response.recommended_specialty == expected_cardio_emergency


def test_repeated_question_deduplication_with_arabic_orthographic_variants_and_cap() -> None:
    citations = _sample_citations()
    previously_asked = [
        "هل الألم مستمر؟",
        "هل عندك حمى أو ارتفاع في الحرارة؟",
    ]

    # Orthographic variations: أ->ا, ؟->?, ى->ي, ة->ه
    mock_llm = _FakeVerifierLLM(
        response=_valid_raw_payload(
            clarifying_questions=[
                "هل الالم مستمر?",
                "هل عندك حمي او ارتفاع في الحراره؟",
                "الألم بيزيد مع المجهود؟",
            ]
        )
    )
    dedup_result = run_gemini_verification(
        "صداع وسخونية",
        medgemma_analysis=_sample_medgemma(symptom_category=SymptomCategory.SYSTEMIC_FEVER_DERM),
        retrieved_citations=citations,
        previously_asked_questions=previously_asked,
        llm=mock_llm,
    )

    assert dedup_result is not None
    assert "repeated_question_removed" in dedup_result.filtered_violations
    assert dedup_result.clarifying_questions == ["الألم بيزيد مع المجهود؟"]

    # Remaining distinct questions are capped to at most 2
    capped_llm = _FakeVerifierLLM(
        response=_valid_raw_payload(
            clarifying_questions=[
                "الألم بيزيد مع النفس؟",
                "في دوخة أو زغللة؟",
                "هل في عرق بارد؟",
            ]
        )
    )
    capped_result = run_gemini_verification(
        "ضيق في الصدر",
        medgemma_analysis=_sample_medgemma(),
        retrieved_citations=citations,
        llm=capped_llm,
    )

    assert capped_result is not None
    assert capped_result.clarifying_questions == [
        "الألم بيزيد مع النفس؟",
        "في دوخة أو زغللة؟",
    ]


def test_gemini_only_mode_when_medgemma_is_none() -> None:
    citations = _sample_citations()
    mock_llm = _FakeVerifierLLM(response=_valid_raw_payload())

    result = run_gemini_verification(
        "عندي ضيق في الصدر مع المجهود",
        medgemma_analysis=None,
        retrieved_citations=citations,
        llm=mock_llm,
    )

    assert result is not None
    assert result.used_medgemma is False
    assert result.verification_passed is True
    assert result.filtered_violations == []
    assert "GEMINI-ONLY MODE" in mock_llm.prompts[0]
    assert "Not available (Gemini-Only mode)" in mock_llm.prompts[0]

    triage_response = _to_triage_response(result, citations)
    assert triage_response.urgency_level == UrgencyLevel.URGENT_SPECIALIST


def test_primary_llm_failure_falls_back_to_sovereigneg() -> None:
    citations = _sample_citations()
    primary_llm = _FakeVerifierLLM(error=TimeoutError("Simulated primary timeout"))
    fallback_llm = _FakeVerifierLLM(
        response=_valid_raw_payload(),
        reject_method_kwarg=True,
    )

    result = run_gemini_verification(
        "ألم في الصدر",
        medgemma_analysis=_sample_medgemma(),
        retrieved_citations=citations,
        llm=primary_llm,
        fallback_llm=fallback_llm,
    )

    assert result is not None
    assert result.verifier_provider == "sovereigneg"
    assert len(primary_llm.prompts) == 1
    assert len(fallback_llm.prompts) == 1

    # Verify json_mode is preferred when fallback supports method="json_mode"
    json_mode_fallback = _FakeVerifierLLM(response=_valid_raw_payload())
    result2 = run_gemini_verification(
        "ألم في الصدر",
        medgemma_analysis=_sample_medgemma(),
        retrieved_citations=citations,
        llm=primary_llm,
        fallback_llm=json_mode_fallback,
    )
    assert result2 is not None
    assert result2.verifier_provider == "sovereigneg"
    assert json_mode_fallback.methods == ["json_mode"]


def test_invoke_fn_hook_returns_output_and_none_short_circuits() -> None:
    citations = _sample_citations()
    seen_prompts: list[str] = []

    def custom_invoke(schema: type[_RawVerifierLLMOutput], prompt: str) -> Any:
        assert schema is _RawVerifierLLMOutput
        seen_prompts.append(prompt)
        return (_valid_raw_payload(), "custom-gemini")

    result = run_gemini_verification(
        "عندي وجع في صدري",
        medgemma_analysis=_sample_medgemma(),
        retrieved_citations=citations,
        invoke_fn=custom_invoke,
    )
    assert result is not None
    assert result.verifier_provider == "custom-gemini"
    assert len(seen_prompts) == 1

    assert (
        run_gemini_verification(
            "عندي وجع في صدري",
            medgemma_analysis=_sample_medgemma(),
            retrieved_citations=citations,
            invoke_fn=lambda _schema, _prompt: None,
        )
        is None
    )


def test_fail_safe_returns_none_with_zero_phi_in_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1. No live keys and no injected LLMs -> returns None cleanly
    assert run_gemini_verification("ألم في الصدر", retrieved_citations=_sample_citations()) is None

    # 2. Both primary & fallback fail with PHI/symptom details inside exceptions
    raw_symptom = "عندي ألم حاد في البطن"
    phi_phone = "01012345678"
    phi_email = "ahmed.patient@example.com"
    failing_primary = _FakeVerifierLLM(
        error=RuntimeError(f"Upstream failure for {phi_phone} ({phi_email}): {raw_symptom}")
    )
    failing_fallback = _FakeVerifierLLM(
        error=ValueError(f"Fallback failure for {phi_phone}: {raw_symptom}")
    )

    with caplog.at_level(logging.WARNING, logger="shefaguide.agent.verifier"):
        result = run_gemini_verification(
            f"اسمي أحمد محمد ورقمي {phi_phone} وبريدي {phi_email} و{raw_symptom}",
            patient_profile={
                "name": "أحمد محمد علي",
                "phone": phi_phone,
                "email": phi_email,
                "national_id": "29501011234567",
                "user_id": "usr_998877",
                "age": 40,
            },
            retrieved_citations=_sample_citations(),
            llm=failing_primary,
            fallback_llm=failing_fallback,
        )

    assert result is None
    assert len(caplog.records) >= 2
    for token in (
        "أحمد محمد علي",
        "أحمد محمد",
        phi_phone,
        phi_email,
        "29501011234567",
        "usr_998877",
        raw_symptom,
    ):
        assert token not in caplog.text


def test_timeout_clamping_and_raw_schema_coercion(monkeypatch: pytest.MonkeyPatch) -> None:
    assert get_verifier_timeout() == DEFAULT_VERIFIER_TIMEOUT_SECONDS

    monkeypatch.setenv("VERIFIER_TIMEOUT", "0.1")
    assert get_verifier_timeout() == 0.5

    monkeypatch.setenv("VERIFIER_TIMEOUT", "99.5")
    assert get_verifier_timeout() == 30.0

    for invalid in ("nan", "not-a-float", ""):
        monkeypatch.setenv("VERIFIER_TIMEOUT", invalid)
        assert get_verifier_timeout() == DEFAULT_VERIFIER_TIMEOUT_SECONDS

    coerced = _RawVerifierLLMOutput.model_validate(
        _valid_raw_payload(
            verified_urgency=4.0,
            symptom_category="NonExistent-Bucket",
        )
    )
    assert coerced.verified_urgency == UrgencyLevel.EMERGENCY_ESCALATION
    assert coerced.symptom_category == SymptomCategory.UNKNOWN

    with pytest.raises(ValueError):
        _RawVerifierLLMOutput.model_validate(_valid_raw_payload(verified_urgency=True))


def test_build_verifier_prompt_scrubs_direct_pii() -> None:
    prompt = build_verifier_prompt(
        "اسمي أحمد محمد ورقمي 01012345678 وبريدي ahmed@example.com وبطاقتي 29501011234567",
        conversation_context="تواصل عبر ahmed@example.com",
        previously_asked_questions=["هل الرقم 01012345678 صحيح؟"],
    )
    for phi_token in ("أحمد محمد", "01012345678", "ahmed@example.com", "29501011234567"):
        assert phi_token not in prompt
