"""Offline unit tests for app/agent/medgemma.py (MedGemma clinical reasoner)."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest

from app.agent.medgemma import (
    MedGemmaAnalysis,
    get_medgemma_config,
    has_live_medgemma_config,
    reset_medgemma_circuit_breaker,
    run_medgemma_analysis,
    sanitize_patient_profile,
)
from app.schemas.triage import SourceCitation, SymptomCategory, UrgencyLevel


@pytest.fixture(autouse=True)
def _isolate_medgemma_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Ensure every test starts with clean MEDGEMMA_* env vars and a reset circuit breaker."""
    for var in (
        "MEDGEMMA_API_URL",
        "MEDGEMMA_API_KEY",
        "MEDGEMMA_MODEL",
        "MEDGEMMA_TIMEOUT",
        "MEDGEMMA_MAX_TOKENS",
        "MEDGEMMA_ENABLED",
    ):
        monkeypatch.delenv(var, raising=False)
    reset_medgemma_circuit_breaker()
    yield
    reset_medgemma_circuit_breaker()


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


def _openai_payload(content: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test-001",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


def test_disabled_missing_or_placeholder_url_returns_none_without_http_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=_openai_payload("{}"))

    client = httpx.Client(transport=httpx.MockTransport(handler))

    # 1. Missing URL
    assert not has_live_medgemma_config()
    assert run_medgemma_analysis("عندي ألم في الصدر", http_client=client) is None

    # 2. Placeholder URL
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://your_modal_endpoint.modal.run/v1")
    assert not has_live_medgemma_config()
    assert run_medgemma_analysis("عندي ألم في الصدر", http_client=client) is None

    # 3. Non-HTTP(S) URL
    monkeypatch.setenv("MEDGEMMA_API_URL", "ftp://medgemma.internal/v1")
    assert not has_live_medgemma_config()
    assert run_medgemma_analysis("عندي ألم في الصدر", http_client=client) is None

    # 4. Valid URL but explicitly disabled
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    for flag in ("false", "0", "off", "NO"):
        monkeypatch.setenv("MEDGEMMA_ENABLED", flag)
        assert not has_live_medgemma_config()
        assert run_medgemma_analysis("عندي ألم في الصدر", http_client=client) is None

    assert len(calls) == 0


def test_config_url_normalization_and_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://modal.example.run")
    assert get_medgemma_config().max_tokens == 1024

    monkeypatch.setenv("MEDGEMMA_TIMEOUT", "99.0")
    monkeypatch.setenv("MEDGEMMA_MAX_TOKENS", "5000")
    cfg = get_medgemma_config()
    assert cfg.api_url == "https://modal.example.run/v1/chat/completions"
    assert cfg.timeout_seconds == 30.0
    assert cfg.max_tokens == 2048

    monkeypatch.setenv("MEDGEMMA_API_URL", "https://modal.example.run/v1/")
    monkeypatch.setenv("MEDGEMMA_TIMEOUT", "0.01")
    monkeypatch.setenv("MEDGEMMA_MAX_TOKENS", "10")
    cfg2 = get_medgemma_config()
    assert cfg2.api_url == "https://modal.example.run/v1/chat/completions"
    assert cfg2.timeout_seconds == 0.2
    assert cfg2.max_tokens == 64

    monkeypatch.setenv("MEDGEMMA_API_URL", "https://modal.example.run/v1/chat/completions")
    assert get_medgemma_config().api_url == "https://modal.example.run/v1/chat/completions"


@pytest.mark.parametrize(
    ("raw_content", "expected_urgency", "expected_category"),
    [
        (
            json.dumps(
                {
                    "assessed_urgency": "URGENT_2",
                    "symptom_category": "cardiopulmonary",
                    "red_flag_suspected": False,
                    "clinical_hypotheses_internal": [
                        "Stable angina",
                        "Musculoskeletal chest pain",
                    ],
                    "recommended_specialty_en": "Cardiology",
                    "recommended_specialty_ar": "قلب وأوعية دموية",
                    "rag_supporting_doc_ids": ["WHO-CARDIO-001"],
                    "missing_clinical_info": ["Duration of chest discomfort"],
                    "clinical_reasoning_en": "Subacute chest tightness warrants prompt cardiology review.",
                }
            ),
            UrgencyLevel.URGENT_SPECIALIST,
            SymptomCategory.CARDIOPULMONARY,
        ),
        (
            """<thought>Assessing symptoms conservatively before emitting JSON.</thought>
```json
{
  "assessed_urgency": 2,
  "symptom_category": "CARDIOPULMONARY",
  "red_flag_suspected": false,
  "clinical_hypotheses_internal": ["Cardiac vs gastric overlap"],
  "recommended_specialty_en": "Cardiology",
  "recommended_specialty_ar": "قلب",
  "rag_supporting_doc_ids": ["NHS-CARDIO-002"],
  "missing_clinical_info": ["Relation to exertion"],
  "clinical_reasoning_en": "Requires timely outpatient cardiology assessment."
}
```""",
            UrgencyLevel.URGENT_SPECIALIST,
            SymptomCategory.CARDIOPULMONARY,
        ),
        (
            """Here is the assessment:
{
  "assessed_urgency": "emergency",
  "symptom_category": "nonexistent_specialty_bucket",
  "red_flag_suspected": true,
  "clinical_hypotheses_internal": ["Acute coronary syndrome"],
  "recommended_specialty_en": "Emergency Medicine",
  "recommended_specialty_ar": "طوارئ",
  "rag_supporting_doc_ids": ["WHO-CARDIO-001"],
  "missing_clinical_info": [],
  "clinical_reasoning_en": "Potential acute red flag requiring immediate emergency evaluation."
}""",
            UrgencyLevel.EMERGENCY_ESCALATION,
            SymptomCategory.UNKNOWN,
        ),
        (
            """thought
Let's check {red_flag} and consider {unclosed brace in thought preamble
Draft note: {"step": "internal_check"}
```json
{
  "assessed_urgency": 2,
  "symptom_category": "cardiopulmonary",
  "red_flag_suspected": false,
  "clinical_hypotheses_internal": ["Possible angina"],
  "recommended_specialty_en": "Cardiology",
  "recommended_specialty_ar": "قلب",
  "rag_supporting_doc_ids": ["WHO-CARDIO-001"],
  "missing_clinical_info": [],
  "clinical_reasoning_en": "Chest tightness warrants prompt cardiology evaluation."
}
```""",
            UrgencyLevel.URGENT_SPECIALIST,
            SymptomCategory.CARDIOPULMONARY,
        ),
        (
            """<unused94>thought
Evaluating symptom onset carefully before producing JSON.
{"assessed_urgency": 1, "symptom_category": "gastrointestinal", "red_flag_suspected": false, "clinical_hypotheses_internal": ["Gastritis"], "recommended_specialty_en": "Gastroenterology", "recommended_specialty_ar": "جهاز هضمي", "rag_supporting_doc_ids": [], "missing_clinical_info": [], "clinical_reasoning_en": "Mild stable epigastric symptoms appropriate for outpatient GI clinic."}""",
            UrgencyLevel.ROUTINE_SPECIALIST,
            SymptomCategory.GASTROINTESTINAL,
        ),
    ],
)
def test_valid_and_wrapped_json_responses_parse_with_enum_coercion(
    monkeypatch: pytest.MonkeyPatch,
    raw_content: str,
    expected_urgency: UrgencyLevel,
    expected_category: SymptomCategory,
) -> None:
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    monkeypatch.setenv("MEDGEMMA_API_KEY", "secret-token-123")

    captured_auth: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_auth.append(request.headers.get("Authorization", ""))
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "google/medgemma-1.5-4b-it"
        assert body["temperature"] == 0.1
        assert body["max_tokens"] == 1024
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(200, json=_openai_payload(raw_content))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = run_medgemma_analysis(
        "عندي ضيق في الصدر بقالي ساعتين",
        normalized_input="ألم وضيق في الصدر",
        retrieved_citations=_sample_citations(),
        http_client=client,
    )

    assert isinstance(result, MedGemmaAnalysis)
    assert result.assessed_urgency == expected_urgency
    assert result.symptom_category == expected_category
    assert result.latency_ms >= 0.0
    assert result.model_name == "google/medgemma-1.5-4b-it"
    assert captured_auth == ["Bearer secret-token-123"]


def test_hallucinated_rag_doc_ids_are_stripped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    content = json.dumps(
        {
            "assessed_urgency": 2,
            "symptom_category": "cardiopulmonary",
            "recommended_specialty_en": "Cardiology",
            "rag_supporting_doc_ids": [
                "FAKE-DOC-999",
                "WHO-CARDIO-001",
                "WHO-CARDIO-001",
                "HALLUCINATED-2",
            ],
            "clinical_reasoning_en": "Grounded in WHO guideline.",
        }
    )

    client = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=_openai_payload(content)))
    )
    result = run_medgemma_analysis(
        "ألم في الصدر",
        retrieved_citations=_sample_citations(),
        http_client=client,
    )

    assert result is not None
    assert result.rag_supporting_doc_ids == ["WHO-CARDIO-001"]


def test_sanitize_patient_profile_and_zero_phi_prompt_and_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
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

    sanitized = sanitize_patient_profile(raw_profile)
    assert sanitized == {
        "age": 48,
        "gender": "male",
        "chronic_conditions": ["ضغط دم مرتفع تليفوني [REDACTED]", "السكري"],
        "allergies": ["البنسلين [REDACTED]"],
    }
    assert sanitize_patient_profile({"gender": "أنثى", "age": 200}) == {"gender": "female"}

    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    captured_payloads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_payloads.append(request.content.decode("utf-8"))
        return httpx.Response(503, json={"error": "Modal cold start"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with caplog.at_level(logging.WARNING, logger="shefaguide.agent.medgemma"):
        result = run_medgemma_analysis(
            "أنا اسمي أحمد محمد وعندي صداع شديد",
            patient_profile=raw_profile,
            chat_history=["رقمي 01012345678 وعندي دوخة"],
            conversation_context="بريد المريض ahmed.patient@example.com",
            http_client=client,
        )

    assert result is None
    assert len(captured_payloads) == 1
    sent_text = captured_payloads[0]
    sent_payload = json.loads(sent_text)
    user_content = sent_payload["messages"][1]["content"]

    for phi_token in (
        "أحمد محمد علي",
        "أحمد محمد",
        "ahmed.patient@example.com",
        "01012345678",
        "29501011234567",
        "usr_998877",
    ):
        assert phi_token not in sent_text
        assert phi_token not in caplog.text

    assert "صداع شديد" not in caplog.text
    assert '"age": 48' in user_content
    assert '"gender": "male"' in user_content


@pytest.mark.parametrize(
    "scenario",
    ["timeout", "http_503", "malformed_json", "missing_required_fields"],
)
def test_fail_safe_returns_none_without_exceptions(
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")

    def handler(request: httpx.Request) -> httpx.Response:
        if scenario == "timeout":
            raise httpx.ReadTimeout("Simulated read timeout", request=request)
        if scenario == "http_503":
            return httpx.Response(503, json={"detail": "Service Unavailable"})
        if scenario == "malformed_json":
            return httpx.Response(200, json=_openai_payload("Sorry, I cannot output JSON."))
        return httpx.Response(
            200,
            json=_openai_payload(json.dumps({"assessed_urgency": 2})),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = run_medgemma_analysis("صداع مستمر", http_client=client)
    assert result is None


def test_circuit_breaker_opens_after_two_failures_and_immediately_on_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")
    call_count = 0
    mode = "503"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if mode == "503":
            return httpx.Response(503, json={"error": "cold start"})
        if mode == "401":
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(
            200,
            json=_openai_payload(
                json.dumps(
                    {
                        "assessed_urgency": 1,
                        "symptom_category": "gastrointestinal",
                        "recommended_specialty_en": "Gastroenterology",
                        "clinical_reasoning_en": "Mild dyspepsia suitable for outpatient review.",
                    }
                )
            ),
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))

    # 2 consecutive 503s -> opens circuit breaker
    assert run_medgemma_analysis("مغص بسيط", http_client=client) is None
    assert run_medgemma_analysis("مغص بسيط", http_client=client) is None
    assert call_count == 2

    # 3rd call must be skipped by open circuit breaker
    mode = "ok"
    assert run_medgemma_analysis("مغص بسيط", http_client=client) is None
    assert call_count == 2

    # Reset restores operation
    reset_medgemma_circuit_breaker()
    recovered = run_medgemma_analysis("مغص بسيط", http_client=client)
    assert recovered is not None
    assert call_count == 3

    # Single HTTP 401 opens circuit breaker immediately
    mode = "401"
    assert run_medgemma_analysis("مغص بسيط", http_client=client) is None
    assert call_count == 4

    mode = "ok"
    assert run_medgemma_analysis("مغص بسيط", http_client=client) is None
    assert call_count == 4


def test_validation_failure_logs_concise_zero_phi_details(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("MEDGEMMA_API_URL", "https://medgemma.example.com/v1")

    # 1. Missing Pydantic fields -> logs ValidationError + field names, never patient PHI
    missing_fields_payload = _openai_payload(json.dumps({"assessed_urgency": 2}))
    client_val = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=missing_fields_payload))
    )
    with caplog.at_level(logging.WARNING, logger="shefaguide.agent.medgemma"):
        res1 = run_medgemma_analysis(
            "اسمي محمد ورقمي 01012345678 وعندي ألم في صدري",
            http_client=client_val,
        )
    assert res1 is None
    assert "ValidationError" in caplog.text
    assert "recommended_specialty_en:missing" in caplog.text
    assert "clinical_reasoning_en:missing" in caplog.text
    assert "01012345678" not in caplog.text
    assert "ألم في صدري" not in caplog.text

    caplog.clear()
    reset_medgemma_circuit_breaker()

    # 2. Truncated thinking output with no JSON -> logs structural metadata, never raw text
    truncated_payload = {
        "id": "chatcmpl-trunc",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "thought\nAnalyzing patient symptoms..."},
                "finish_reason": "length",
            }
        ],
    }
    client_trunc = httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=truncated_payload))
    )
    with caplog.at_level(logging.WARNING, logger="shefaguide.agent.medgemma"):
        res2 = run_medgemma_analysis(
            "اسمي محمد ورقمي 01012345678 وعندي دوخة شديدة",
            http_client=client_trunc,
        )
    assert res2 is None
    assert "ValueError" in caplog.text
    assert "reason=no_valid_json_object" in caplog.text
    assert "finish_reason=length" in caplog.text
    assert "thought=True" in caplog.text
    assert "Analyzing patient symptoms" not in caplog.text
    assert "01012345678" not in caplog.text
    assert "دوخة شديدة" not in caplog.text
