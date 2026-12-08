"""Offline unit tests for Stage 1 domain-locked Gemma 3 12B reasoner (app/agent/gemma_reasoner.py)."""

from __future__ import annotations

import json
from collections.abc import Generator
from typing import Any
from unittest.mock import patch

import httpx
import pytest

import app.agent.gemma_reasoner as gemma_module
from app.agent.gemma_reasoner import (
    CANONICAL_SPECIALTY_BY_CATEGORY,
    DEFAULT_GEMMA_REASONER_BASE_URL,
    DEFAULT_GEMMA_REASONER_MAX_TOKENS,
    DEFAULT_GEMMA_REASONER_MODEL,
    DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS,
    FEW_SHOT_MESSAGES,
    GEMMA_REASONER_SYSTEM_PROMPT,
    GEMMA_TRIAGE_JSON_SCHEMA,
    GemmaTriageAnalysis,
    _GemmaCircuitBreaker,
    _normalize_completions_url,
    build_gemma_reasoner_messages,
    get_gemma_reasoner_config,
    has_live_gemma_reasoner_config,
    reset_gemma_circuit_breaker,
    run_gemma_analysis,
    run_gemma_triage_analysis,
    sanitize_patient_profile,
    sanitize_recommended_specialty_ar,
)
from app.core.config import settings
from app.safety.pii_scrubber import REDACTED_TOKEN
from app.safety.red_flags import EMERGENCY_SPECIALTY_LOCK_AR
from app.schemas.triage import SourceCitation, SymptomCategory, UrgencyLevel

_ENV_KEYS_TO_ISOLATE: tuple[str, ...] = (
    "GEMMA_REASONER_ENABLED",
    "GEMMA_REASONER_BASE_URL",
    "GEMMA_REASONER_API_KEY",
    "GEMMA_REASONER_MODEL",
    "GEMMA_REASONER_TIMEOUT",
    "GEMMA_REASONER_MAX_TOKENS",
    "SOVEREIGNEG_BASE_URL",
    "SOVEREIGNEG_API_KEY",
)


@pytest.fixture(autouse=True)
def _isolate_gemma_env_and_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[None, None, None]:
    """Clear .env-populated keys, reset Settings overrides, and reset circuit breaker."""
    for key in _ENV_KEYS_TO_ISOLATE:
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setattr(settings, "GEMMA_REASONER_ENABLED", True)
    monkeypatch.setattr(settings, "GEMMA_REASONER_BASE_URL", DEFAULT_GEMMA_REASONER_BASE_URL)
    monkeypatch.setattr(settings, "GEMMA_REASONER_API_KEY", "")
    monkeypatch.setattr(settings, "GEMMA_REASONER_MODEL", DEFAULT_GEMMA_REASONER_MODEL)
    monkeypatch.setattr(settings, "GEMMA_REASONER_TIMEOUT", DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS)
    monkeypatch.setattr(settings, "GEMMA_REASONER_MAX_TOKENS", DEFAULT_GEMMA_REASONER_MAX_TOKENS)
    monkeypatch.setattr(settings, "SOVEREIGNEG_BASE_URL", DEFAULT_GEMMA_REASONER_BASE_URL)
    monkeypatch.setattr(settings, "SOVEREIGNEG_API_KEY", "")

    reset_gemma_circuit_breaker()
    yield
    reset_gemma_circuit_breaker()


def _sample_citations() -> list[SourceCitation]:
    return [
        SourceCitation(
            doc_id="NHS-GI-001",
            source="NHS",
            title="Indigestion and Upper Abdominal Burning",
            url="https://www.nhs.uk/gi-001",
            snippet="Post-prandial epigastric burning warrants routine gastroenterology review.",
        ),
        SourceCitation(
            doc_id="NHS-CARDIO-002",
            source="NHS",
            title="Heart Symptom Guidance",
            url="https://www.nhs.uk/cardio-002",
            snippet="Exertional chest tightness with cold sweat requires emergency escalation.",
        ),
    ]


def _chat_completion_response(payload: dict[str, Any], *, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code,
        json={
            "id": "chatcmpl-gemma-test",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(payload, ensure_ascii=False),
                    },
                    "finish_reason": "stop",
                }
            ],
        },
    )


def _valid_medical_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "out_of_scope": False,
        "assessed_urgency": 1,
        "symptom_category": "gastrointestinal",
        "red_flag_suspected": False,
        "recommended_specialty_en": "Gastroenterology & Hepatology",
        "recommended_specialty_ar": "أمراض الجهاز الهضمي والكبد والمناظير",
        "rag_supporting_doc_ids": ["NHS-GI-001"],
        "missing_clinical_info": ["هل يوجد صعوبة في البلع؟"],
        "clinical_reasoning_notes": "Epigastric burning after meals aligns with NHS-GI-001.",
    }
    payload.update(overrides)
    return payload


# ===========================================================================
# 1. Config fallbacks, URL normalization, enabled flag, and clamping
# ===========================================================================


def test_config_api_key_and_base_url_fallbacks_and_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Default config without keys -> has_live_gemma_reasoner_config is False
    cfg_empty = get_gemma_reasoner_config()
    assert cfg_empty.enabled is True
    assert cfg_empty.base_url == DEFAULT_GEMMA_REASONER_BASE_URL
    assert cfg_empty.api_url == f"{DEFAULT_GEMMA_REASONER_BASE_URL}/chat/completions"
    assert cfg_empty.api_key == ""
    assert cfg_empty.model == DEFAULT_GEMMA_REASONER_MODEL
    assert has_live_gemma_reasoner_config() is False

    # Fallback to SOVEREIGNEG_API_KEY when GEMMA_REASONER_API_KEY is unset or placeholder
    monkeypatch.setenv("GEMMA_REASONER_API_KEY", "your_placeholder_key")
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-shared-key")
    cfg_fallback = get_gemma_reasoner_config()
    assert cfg_fallback.api_key == "sov-shared-key"
    assert has_live_gemma_reasoner_config() is True

    # Explicit GEMMA_REASONER_API_KEY takes precedence over SOVEREIGNEG_API_KEY
    monkeypatch.setenv("GEMMA_REASONER_API_KEY", "gemma-explicit-key")
    assert get_gemma_reasoner_config().api_key == "gemma-explicit-key"

    # Non-default settings.GEMMA_REASONER_BASE_URL is NOT shadowed by os.environ SOVEREIGNEG_BASE_URL
    monkeypatch.setenv("SOVEREIGNEG_BASE_URL", "https://sov-env.example.com/v1")
    monkeypatch.setattr(settings, "GEMMA_REASONER_BASE_URL", "https://custom-settings.example.com")
    cfg_settings_override = get_gemma_reasoner_config()
    assert cfg_settings_override.base_url == "https://custom-settings.example.com/v1"
    assert (
        cfg_settings_override.api_url == "https://custom-settings.example.com/v1/chat/completions"
    )

    # Explicit env GEMMA_REASONER_BASE_URL beats settings.GEMMA_REASONER_BASE_URL
    monkeypatch.setenv(
        "GEMMA_REASONER_BASE_URL", "https://gemma-env.example.com/v1/chat/completions"
    )
    cfg_env_override = get_gemma_reasoner_config()
    assert cfg_env_override.base_url == "https://gemma-env.example.com/v1"
    assert cfg_env_override.api_url == "https://gemma-env.example.com/v1/chat/completions"


def test_url_normalization_enabled_flag_and_clamping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _normalize_completions_url("https://backend.sovereigneg.com") == (
        "https://backend.sovereigneg.com/v1",
        "https://backend.sovereigneg.com/v1/chat/completions",
    )
    assert _normalize_completions_url("https://backend.sovereigneg.com/v1/") == (
        "https://backend.sovereigneg.com/v1",
        "https://backend.sovereigneg.com/v1/chat/completions",
    )
    assert _normalize_completions_url("https://backend.sovereigneg.com/v1/chat/completions") == (
        "https://backend.sovereigneg.com/v1",
        "https://backend.sovereigneg.com/v1/chat/completions",
    )
    assert _normalize_completions_url("ftp://invalid.example.com") == ("", "")
    assert _normalize_completions_url("https://your_host_here/v1") == ("", "")

    # Disabled flag suppresses live config & HTTP call
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")
    for false_val in ("false", "0", "no", "off"):
        monkeypatch.setenv("GEMMA_REASONER_ENABLED", false_val)
        assert get_gemma_reasoner_config().enabled is False
        assert has_live_gemma_reasoner_config() is False
        assert run_gemma_triage_analysis("عندي صداع") is None

    monkeypatch.setenv("GEMMA_REASONER_ENABLED", "true")

    # Timeout clamping [1.0, 30.0]
    monkeypatch.setenv("GEMMA_REASONER_TIMEOUT", "0.2")
    assert get_gemma_reasoner_config().timeout_seconds == 1.0
    monkeypatch.setenv("GEMMA_REASONER_TIMEOUT", "120.0")
    assert get_gemma_reasoner_config().timeout_seconds == 30.0
    for bad_timeout in ("nan", "inf", "-inf", "not-a-float", ""):
        monkeypatch.setenv("GEMMA_REASONER_TIMEOUT", bad_timeout)
        assert get_gemma_reasoner_config().timeout_seconds == DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS

    # Max-tokens clamping [128, 1024]
    monkeypatch.setenv("GEMMA_REASONER_MAX_TOKENS", "32")
    assert get_gemma_reasoner_config().max_tokens == 128
    monkeypatch.setenv("GEMMA_REASONER_MAX_TOKENS", "4096")
    assert get_gemma_reasoner_config().max_tokens == 1024
    for bad_tokens in ("nan", "inf", "-inf", "bad-int", ""):
        monkeypatch.setenv("GEMMA_REASONER_MAX_TOKENS", bad_tokens)
        assert get_gemma_reasoner_config().max_tokens == DEFAULT_GEMMA_REASONER_MAX_TOKENS


# ===========================================================================
# 2. Layer A & B payload, json_schema -> json_object 400 fallback, no retry on 5xx
# ===========================================================================


def test_layer_ab_payload_and_json_schema_400_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")
    monkeypatch.setenv("GEMMA_REASONER_MAX_TOKENS", "384")

    recorded_requests: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        recorded_requests.append((str(request.url), request.headers.get("authorization", ""), body))
        if len(recorded_requests) == 1:
            return httpx.Response(400, json={"error": "json_schema unsupported"})
        return _chat_completion_response(_valid_medical_payload())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = run_gemma_analysis(
        "عندي حرقان في فم المعدة بعد الأكل",
        matched_slang_terms=[
            {
                "slang": "حرقان في فم المعدة",
                "meaning_ar": "حرقة أعلى البطن",
                "category": "gastrointestinal",
            }
        ],
        retrieved_citations=_sample_citations(),
        http_client=client,
    )

    assert isinstance(result, GemmaTriageAnalysis)
    assert result.model_name == "gemma-3-12b-it"
    assert len(recorded_requests) == 2

    url_1, auth_1, body_1 = recorded_requests[0]
    assert url_1 == "https://backend.sovereigneg.com/v1/chat/completions"
    assert auth_1 == "Bearer sov-key"
    assert body_1["model"] == "gemma-3-12b-it"
    assert body_1["temperature"] == 0.0
    assert body_1["max_tokens"] == 384
    assert body_1["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "gemma_triage_analysis",
            "strict": True,
            "schema": GEMMA_TRIAGE_JSON_SCHEMA,
        },
    }

    messages = body_1["messages"]
    assert messages[0] == {"role": "system", "content": GEMMA_REASONER_SYSTEM_PROMPT}
    # 1 system + 6 few-shot (3 pairs) + 1 user = 8 messages
    assert len(messages) == 1 + len(FEW_SHOT_MESSAGES) + 1
    assert len(FEW_SHOT_MESSAGES) == 6
    assert "إيه أحلى أماكن فسحة في القاهرة" in FEW_SHOT_MESSAGES[4]["content"]
    assert "[NHS-GI-001]" in messages[-1]["content"]

    _, _, body_2 = recorded_requests[1]
    assert body_2["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("status_code", [401, 403, 500, 503])
def test_non_400_http_errors_do_not_retry_json_object(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")
    call_count = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        return httpx.Response(status_code, json={"error": "upstream error"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = run_gemma_triage_analysis("عندي صداع", http_client=client)

    assert result is None
    assert call_count == 1


# ===========================================================================
# 3. Out-of-scope rejection invariants
# ===========================================================================


def test_out_of_scope_rejection_enforces_all_invariants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")

    # Even if raw JSON includes bogus urgency/category/red_flag/specialty/doc_ids/questions,
    # GemmaTriageAnalysis post-validator strictly clamps all out_of_scope invariants.
    bogus_oos_payload = {
        "out_of_scope": True,
        "assessed_urgency": 1,
        "symptom_category": "cardiopulmonary",
        "red_flag_suspected": True,
        "recommended_specialty_en": "Cardiology",
        "recommended_specialty_ar": "أمراض القلب والأوعية الدموية",
        "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
        "missing_clinical_info": ["سؤال غير مطلوب"],
        "clinical_reasoning_notes": "Non-medical tourism request about Cairo.",
    }
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _req: _chat_completion_response(bogus_oos_payload))
    )

    result = run_gemma_triage_analysis(
        "إيه أحلى أماكن فسحة في القاهرة؟",
        retrieved_citations=_sample_citations(),
        http_client=client,
    )

    assert result is not None
    assert result.out_of_scope is True
    assert result.assessed_urgency == UrgencyLevel.AMBIGUOUS_SEE_DOCTOR
    assert result.symptom_category == SymptomCategory.UNKNOWN
    assert result.red_flag_suspected is False
    assert result.recommended_specialty_en == "Out of Scope"
    assert result.recommended_specialty_ar == ""
    assert result.rag_supporting_doc_ids == []
    assert result.missing_clinical_info == []


# ===========================================================================
# 4. RAG doc_id hallucination stripping
# ===========================================================================


def test_rag_doc_id_hallucination_stripping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")
    payload = _valid_medical_payload(
        rag_supporting_doc_ids=["FAKE-DOC-1", "NHS-GI-001", "NHS-GI-001", "HALLUCINATED-99"]
    )
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _req: _chat_completion_response(payload))
    )

    result = run_gemma_triage_analysis(
        "عندي حرقان في المعدة",
        retrieved_citations=_sample_citations(),
        http_client=client,
    )
    assert result is not None
    assert result.rag_supporting_doc_ids == ["NHS-GI-001"]

    # When retrieved_citations is None/empty, all doc IDs are stripped
    empty_rag_result = run_gemma_triage_analysis(
        "عندي حرقان في المعدة",
        retrieved_citations=None,
        http_client=client,
    )
    assert empty_rag_result is not None
    assert empty_rag_result.rag_supporting_doc_ids == []


# ===========================================================================
# 5. Specialty catalog whitelist, forbidden claim scrubbing, Level 4 & max-2 info
# ===========================================================================


def test_specialty_scrubbing_catalog_fallback_level4_and_missing_info_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")

    # Forbidden diagnosis / medication / off-catalog specialty falls back to canonical category
    for bad_spec in (
        "تشخيصك التهاب معدة",
        "أوجمنتين 1000 مجم",
        "عيادة وهمية غير معتمدة",
    ):
        sanitized = sanitize_recommended_specialty_ar(
            bad_spec,
            SymptomCategory.GASTROINTESTINAL,
            UrgencyLevel.ROUTINE_SPECIALIST,
        )
        assert sanitized == CANONICAL_SPECIALTY_BY_CATEGORY[SymptomCategory.GASTROINTESTINAL]

    # Approved specialty preserved cleanly
    assert (
        sanitize_recommended_specialty_ar(
            "أمراض الجهاز الهضمي",
            SymptomCategory.GASTROINTESTINAL,
            UrgencyLevel.ROUTINE_SPECIALIST,
        )
        == "أمراض الجهاز الهضمي"
    )

    # Level 4 emergency resolves to emergency specialty and clears missing_clinical_info
    emergency_payload = _valid_medical_payload(
        assessed_urgency=4,
        symptom_category="cardiopulmonary",
        red_flag_suspected=True,
        recommended_specialty_ar="عيادة عظام",  # non-emergency specialty must be overridden
        missing_clinical_info=["سؤال 1", "سؤال 2", "سؤال 3"],
    )
    client_l4 = httpx.Client(
        transport=httpx.MockTransport(lambda _req: _chat_completion_response(emergency_payload))
    )
    l4_result = run_gemma_triage_analysis(
        "ألم شديد في الصدر مع عرق بارد",
        retrieved_citations=_sample_citations(),
        http_client=client_l4,
    )
    assert l4_result is not None
    assert l4_result.assessed_urgency == UrgencyLevel.EMERGENCY_ESCALATION
    assert l4_result.recommended_specialty_ar == f"{EMERGENCY_SPECIALTY_LOCK_AR} (قسم القلب والصدر)"
    assert l4_result.missing_clinical_info == []

    # Non-emergency missing_clinical_info drops forbidden medical claims and caps to 2 items
    capped_model = GemmaTriageAnalysis.model_validate(
        _valid_medical_payload(
            missing_clinical_info=[
                "هل جربت أوجمنتين 1000 مجم؟",
                "هل الألم بدأ بعد الأكل؟",
                "هل في قيء أو غثيان؟",
                "هل الألم مستمر؟",
            ]
        )
    )
    assert capped_model.missing_clinical_info == [
        "هل الألم بدأ بعد الأكل؟",
        "هل في قيء أو غثيان؟",
    ]


# ===========================================================================
# 6. Zero-PHI sanitize_patient_profile & outbound HTTP request body scrubbing
# ===========================================================================


def test_zero_phi_profile_sanitization_and_outbound_http_scrubbing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")

    assert sanitize_patient_profile(None) == {}
    sanitized = sanitize_patient_profile(
        {
            "name": "أحمد علي",
            "phone": "01012345678",
            "email": "ahmed@example.com",
            "national_id": "29501011234567",
            "user_id": "usr-001",
            "age": "48",
            "gender": "ذكر",
            "chronic_conditions": ["ضغط مرتفع 01012345678", "السكري"],
            "allergies": ["بنسلين ahmed@example.com"],
        }
    )
    assert sanitized == {
        "age": 48,
        "gender": "male",
        "chronic_conditions": [f"ضغط مرتفع {REDACTED_TOKEN}", "السكري"],
        "allergies": [f"بنسلين {REDACTED_TOKEN}"],
    }
    assert sanitize_patient_profile({"age": True, "gender": "اسمي أحمد"}) == {}
    assert sanitize_patient_profile({"age": 29501011234567}) == {}

    captured_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(request.content.decode("utf-8"))
        return _chat_completion_response(_valid_medical_payload())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    messages = build_gemma_reasoner_messages(
        "أنا اسمي أحمد محمد ورقمي 01012345678 وعندي حرقان",
        patient_profile={
            "name": "أحمد محمد",
            "phone": "01012345678",
            "email": "ahmed.patient@example.com",
            "national_id": "29501011234567",
            "age": 48,
            "gender": "أنثى",
        },
        chat_history=["بريدي ahmed.patient@example.com"],
        conversation_context="تواصل على 01012345678",
    )
    assert len(messages) >= 2

    run_gemma_triage_analysis(
        "أنا اسمي أحمد محمد ورقمي 01012345678 وعندي حرقان",
        patient_profile={
            "name": "أحمد محمد",
            "phone": "01012345678",
            "email": "ahmed.patient@example.com",
            "national_id": "29501011234567",
            "age": 48,
        },
        chat_history=["بريدي ahmed.patient@example.com"],
        retrieved_citations=_sample_citations(),
        http_client=client,
    )

    assert len(captured_bodies) == 1
    outbound = captured_bodies[0]
    for phi in ("أحمد محمد", "01012345678", "ahmed.patient@example.com", "29501011234567"):
        assert phi not in outbound


# ===========================================================================
# 7. _GemmaCircuitBreaker open/cooldown/immediate-trip & reset
# ===========================================================================


def test_gemma_circuit_breaker_behavior_and_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")

    # Unit check on _GemmaCircuitBreaker cooldown expiry
    cb = _GemmaCircuitBreaker(failure_threshold=2, cooldown_seconds=0.05)
    cb.record_failure(status_code=503)
    assert cb.is_open() is False
    cb.record_failure(status_code=503)
    assert cb.is_open() is True

    # Immediate trip on 401/403/404 skips subsequent HTTP calls until reset
    http_calls = 0

    def unauthorized_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    client_401 = httpx.Client(transport=httpx.MockTransport(unauthorized_handler))
    assert run_gemma_triage_analysis("عندي صداع", http_client=client_401) is None
    assert http_calls == 1
    # Breaker is now open; second call returns None immediately without invoking transport
    assert run_gemma_triage_analysis("عندي صداع", http_client=client_401) is None
    assert http_calls == 1

    # Reset re-enables calls
    reset_gemma_circuit_breaker()
    ok_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: _chat_completion_response(_valid_medical_payload())
        )
    )
    resumed = run_gemma_triage_analysis(
        "عندي حرقان في المعدة",
        retrieved_citations=_sample_citations(),
        http_client=ok_client,
    )
    assert resumed is not None


# ===========================================================================
# 8. Fail-safe None on timeouts, transport/HTTP errors, empty/malformed JSON
# ===========================================================================


def test_fail_safe_none_on_errors_and_thought_tag_json_extraction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")

    # Thought-tagged / fenced JSON succeeds cleanly
    thought_payload = (
        "<thought>Analyzing symptoms internally...</thought>\n"
        "```json\n" + json.dumps(_valid_medical_payload(), ensure_ascii=False) + "\n```"
    )
    thought_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": thought_payload}, "finish_reason": "stop"}]
                },
            )
        )
    )
    extracted = run_gemma_triage_analysis(
        "عندي حرقان في المعدة",
        retrieved_citations=_sample_citations(),
        http_client=thought_client,
    )
    assert extracted is not None
    assert extracted.symptom_category == SymptomCategory.GASTROINTESTINAL

    # Fail-safe None across failure modes (resetting breaker between checks)
    failure_transports: list[Any] = [
        lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("timeout", request=req)),
        lambda req: (_ for _ in ()).throw(httpx.ConnectError("connect failed", request=req)),
        lambda _req: httpx.Response(503, json={"error": "service unavailable"}),
        lambda _req: httpx.Response(200, json={"choices": []}),
        lambda _req: httpx.Response(200, json={"choices": [{"message": {"content": ""}}]}),
        lambda _req: httpx.Response(
            200, json={"choices": [{"message": {"content": "not json at all"}}]}
        ),
        lambda _req: httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps({"out_of_scope": False, "assessed_urgency": 99})
                        }
                    }
                ]
            },
        ),
    ]

    for idx, fn in enumerate(failure_transports):
        reset_gemma_circuit_breaker()
        bad_client = httpx.Client(transport=httpx.MockTransport(fn))
        assert (
            run_gemma_triage_analysis(
                "عندي صداع",
                retrieved_citations=_sample_citations(),
                http_client=bad_client,
            )
            is None
        ), f"Expected None for failure transport #{idx}"


def test_patched_httpx_client_mock_does_not_trigger_isinstance_typeerror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: patching gemma_reasoner.httpx.Client must not break _post_chat_completions."""
    monkeypatch.setenv("SOVEREIGNEG_API_KEY", "sov-key")
    real_client_cls = httpx.Client
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _chat_completion_response(_valid_medical_payload())

    with patch.object(
        gemma_module.httpx,
        "Client",
        side_effect=lambda *args, **kwargs: real_client_cls(transport=httpx.MockTransport(handler)),
    ):
        result = run_gemma_triage_analysis(
            "عندي حرقان في فم المعدة بعد الأكل",
            retrieved_citations=_sample_citations(),
        )

    assert calls == 1
    assert isinstance(result, GemmaTriageAnalysis)
    assert result.symptom_category == SymptomCategory.GASTROINTESTINAL
