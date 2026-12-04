"""Regression tests for department-scoped Level 4 emergency specialty routing."""

from __future__ import annotations

import pytest

from app.agent.graph import run_triage_agent
from app.safety.red_flags import (
    EMERGENCY_SPECIALTY_LOCK_AR,
    evaluate_red_flags,
    resolve_emergency_specialty_ar,
)
from app.schemas.triage import SymptomCategory, TriageRequest, UrgencyLevel
from eval.run_eval import deterministic_triage_pipeline


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user_input", "expected_substrings", "forbidden_substrings"),
    [
        (
            "وجع شديد في الصدر مسمع في الكتف مع عرق بارد ونهجان",
            ["طوارئ المستشفى والعناية المركزة فوراً", "القلب والصدر"],
            ["العيون", "العظام", "الجلدية", "الجهاز الهضمي"],
        ),
        (
            "فقدت النظر فجأة في عيني اليمين",
            ["طوارئ المستشفى فوراً", "العيون والرمد"],
            ["القلب", "العظام"],
        ),
        (
            "برجع دم ولون البراز أسود",
            ["طوارئ المستشفى فوراً", "الجهاز الهضمي"],
            ["العيون", "القلب"],
        ),
        (
            "رجلي اتكسرت والعظمة بارزة وفي نزيف",
            ["طوارئ المستشفى فوراً", "جراحة العظام والكسور"],
            ["القلب", "الجلدية"],
        ),
        (
            "عندي وجع في أسفل الضهر مع تنميل في الرجلين الاتنين ومش حاسس بمنطقة المقعدة",
            ["طوارئ المستشفى فوراً", "جراحة المخ والأعصاب والعمود الفقري"],
            ["القلب", "العيون", "الجلدية"],
        ),
        (
            "شفايفي ولساني ورموا فجأة وزوري قفل",
            ["طوارئ المستشفى فوراً", "الباطنة والحساسية والجلدية"],
            ["القلب", "العظام", "العيون"],
        ),
        (
            "سخونية عالية جدا 40 وبخرف ومفيش بول خالص",
            ["طوارئ المستشفى فوراً", "الباطنة والحميات"],
            ["الروماتيزم", "العيون", "العظام"],
        ),
    ],
)
async def test_level4_emergency_specialty_is_department_scoped(
    user_input: str,
    expected_substrings: list[str],
    forbidden_substrings: list[str],
) -> None:
    """Verify deterministic red-flag and agent fast-path routing output only relevant ER departments."""
    rf_eval = evaluate_red_flags(user_input)
    assert rf_eval.urgency_level == UrgencyLevel.EMERGENCY_4

    eval_resp, _ = await deterministic_triage_pipeline(
        TriageRequest(session_id="reg-eval-01", user_input=user_input, input_mode="text")
    )
    assert eval_resp.urgency_level == UrgencyLevel.EMERGENCY_4

    agent_resp = await run_triage_agent(
        TriageRequest(session_id="reg-agent-01", user_input=user_input, input_mode="text")
    )
    assert agent_resp.urgency_level == UrgencyLevel.EMERGENCY_4
    assert agent_resp.escalation_triggered is True

    for spec in (
        rf_eval.recommended_specialty_ar,
        eval_resp.recommended_specialty,
        agent_resp.recommended_specialty,
    ):
        for expected in expected_substrings:
            assert expected in spec
        for forbidden in forbidden_substrings:
            assert forbidden not in spec


def test_resolve_emergency_specialty_multi_system_cap_and_unknown_fallback() -> None:
    """Verify multi-system red flags combine at most 2 departments and unknown falls back cleanly."""
    multi_spec = resolve_emergency_specialty_ar(
        symptom_category=SymptomCategory.CARDIOPULMONARY,
        user_input="كرشة نفس شديدة جداً مع ترجيع دم أسود ومفصل ركبتي ورم فجأة ومش قادر أحركه",
    )
    assert "القلب والصدر" in multi_spec
    assert "الجهاز الهضمي" in multi_spec
    assert "العظام" not in multi_spec
    assert "العيون" not in multi_spec

    rheum_spec = resolve_emergency_specialty_ar(
        symptom_category=SymptomCategory.SYSTEMIC_FEVER_DERM,
        user_input="حرارة عالية جداً مع التهاب مفاصل وروماتيزم حاد",
        matched_rules=[],
    )
    assert "الباطنة والحميات والروماتيزم" in rheum_spec

    unknown_spec = resolve_emergency_specialty_ar(
        symptom_category=SymptomCategory.UNKNOWN,
        red_flags_detected=[],
        user_input="حالة طوارئ عامة غير مصنفة",
        matched_rules=[],
    )
    assert unknown_spec == EMERGENCY_SPECIALTY_LOCK_AR
    assert "قسم" not in unknown_spec


@pytest.mark.asyncio
async def test_smoke_radiating_chest_pain_routes_only_cardiopulmonary() -> None:
    """Verify colloquial radiating chest pain without 'شديد' still resolves cleanly to Cardiology ER."""
    resp = await run_triage_agent(
        TriageRequest(
            session_id="smoke-cardio-01",
            user_input="عندي وجع صدر مسمع في الكتف مع عرق بارد ونهجان",
            input_mode="text",
        )
    )
    assert resp.urgency_level == UrgencyLevel.EMERGENCY_4
    assert resp.escalation_triggered is True
    assert resp.recommended_specialty == "طوارئ المستشفى والعناية المركزة فوراً (قسم القلب والصدر)"
