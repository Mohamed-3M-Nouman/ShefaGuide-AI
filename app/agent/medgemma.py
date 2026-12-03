"""Synchronous OpenAI-compatible MedGemma clinical reasoner for ShefaGuide AI."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from threading import RLock
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.safety.pii_scrubber import REDACTED_TOKEN, scrub_pii
from app.safety.red_flags import normalize_arabic
from app.schemas.triage import SourceCitation, SymptomCategory, UrgencyLevel

try:
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:  # pragma: no cover
    pass

logger = logging.getLogger("shefaguide.agent.medgemma")

DEFAULT_MEDGEMMA_MODEL: str = "google/medgemma-1.5-4b-it"
DEFAULT_MEDGEMMA_TIMEOUT_SECONDS: float = 1.8
DEFAULT_MEDGEMMA_MAX_TOKENS: int = 1024

_MIN_TIMEOUT_SECONDS: float = 0.2
_MAX_TIMEOUT_SECONDS: float = 30.0
_MIN_MAX_TOKENS: int = 64
_MAX_MAX_TOKENS: int = 2048

_DISABLED_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off"})
_PLACEHOLDER_PREFIXES: tuple[str, ...] = ("your_", "your-", "<your", "placeholder", "changeme")
_PLACEHOLDER_EXACT: frozenset[str] = frozenset({"none", "null", "placeholder", "changeme", ""})

_URGENCY_NAME_MAP: dict[str, UrgencyLevel] = {
    "1": UrgencyLevel.ROUTINE_SPECIALIST,
    "ROUTINE": UrgencyLevel.ROUTINE_SPECIALIST,
    "ROUTINE_1": UrgencyLevel.ROUTINE_SPECIALIST,
    "ROUTINE_SPECIALIST": UrgencyLevel.ROUTINE_SPECIALIST,
    "LEVEL_1": UrgencyLevel.ROUTINE_SPECIALIST,
    "URGENCY_1": UrgencyLevel.ROUTINE_SPECIALIST,
    "2": UrgencyLevel.URGENT_SPECIALIST,
    "URGENT": UrgencyLevel.URGENT_SPECIALIST,
    "URGENT_2": UrgencyLevel.URGENT_SPECIALIST,
    "URGENT_SPECIALIST": UrgencyLevel.URGENT_SPECIALIST,
    "LEVEL_2": UrgencyLevel.URGENT_SPECIALIST,
    "URGENCY_2": UrgencyLevel.URGENT_SPECIALIST,
    "3": UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
    "URGENT_3": UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
    "AMBIGUOUS": UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
    "AMBIGUOUS_SEE_DOCTOR": UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
    "SEE_DOCTOR": UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
    "LEVEL_3": UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
    "URGENCY_3": UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
    "4": UrgencyLevel.EMERGENCY_ESCALATION,
    "EMERGENCY": UrgencyLevel.EMERGENCY_ESCALATION,
    "EMERGENCY_4": UrgencyLevel.EMERGENCY_ESCALATION,
    "EMERGENCY_ESCALATION": UrgencyLevel.EMERGENCY_ESCALATION,
    "CRITICAL": UrgencyLevel.EMERGENCY_ESCALATION,
    "LEVEL_4": UrgencyLevel.EMERGENCY_ESCALATION,
    "URGENCY_4": UrgencyLevel.EMERGENCY_ESCALATION,
}

_CATEGORY_MAP: dict[str, SymptomCategory] = {
    category.value: category for category in SymptomCategory
}

_GENDER_MALE_TOKENS: frozenset[str] = frozenset({"male", "m", "ذكر", "رجل"})
_GENDER_FEMALE_TOKENS: frozenset[str] = frozenset({"female", "f", "انثى", "انثي", "سيدة"})

_THOUGHT_BLOCK_RE: re.Pattern[str] = re.compile(
    r"<(?:thought|thinking)>.*?</(?:thought|thinking)>|<unused94>.*?<unused95>",
    re.DOTALL | re.IGNORECASE,
)
_LEADING_THOUGHT_RE: re.Pattern[str] = re.compile(
    r"^\s*(?:<unused94>\s*)?thought\b[:\s]*",
    re.IGNORECASE,
)
_DANGLING_THOUGHT_TOKEN_RE: re.Pattern[str] = re.compile(
    r"<unused94>|<unused95>|</?(?:thought|thinking)>",
    re.IGNORECASE,
)
_FENCED_BLOCK_RE: re.Pattern[str] = re.compile(
    r"```(?:json)?\s*(.*?)\s*```",
    re.DOTALL | re.IGNORECASE,
)
_THOUGHT_DIAG_RE: re.Pattern[str] = re.compile(
    r"<(?:thought|thinking)>|<unused94>|^\s*thought\b",
    re.IGNORECASE,
)
_MEDGEMMA_PREFERRED_KEYS: frozenset[str] = frozenset(
    {"assessed_urgency", "recommended_specialty_en", "clinical_reasoning_en"}
)

MEDGEMMA_SYSTEM_PROMPT: str = (
    "You are an internal clinical triage reasoning model (MedGemma) supporting a medical "
    "triage pipeline. You are NOT speaking directly to the patient.\n"
    "Analyze the scrubbed patient presentation, optional anonymized demographics, matched "
    "Egyptian slang mappings, conversation context, and retrieved RAG guideline snippets.\n"
    "Apply conservative, safety-first urgency grading:\n"
    "- 1 (ROUTINE_1): Mild, stable symptoms appropriate for routine outpatient specialist.\n"
    "- 2 (URGENT_2): Concerning or worsening symptoms requiring prompt/same-day medical care.\n"
    "- 3 (URGENT_3 / AMBIGUOUS_SEE_DOCTOR): Unclear or non-specific presentation needing "
    "clarifying questions or physician evaluation.\n"
    "- 4 (EMERGENCY_4): Possible acute life- or limb-threatening red flag requiring immediate "
    "emergency care.\n"
    "Rules:\n"
    "1. Ground rag_supporting_doc_ids STRICTLY in the provided RAG guideline doc_ids. Never "
    "invent doc_ids.\n"
    "2. Put internal differential considerations ONLY in clinical_hypotheses_internal (up to 4 "
    "short items) and concise clinical justification in clinical_reasoning_en.\n"
    "3. Return ONLY a single valid compact JSON object with NO surrounding prose or markdown, "
    "containing keys:\n"
    '{"assessed_urgency": 1|2|3|4, "symptom_category": '
    '"cardiopulmonary|neurological_ent_ophth|gastrointestinal|musculoskeletal|'
    'systemic_fever_derm|unknown", '
    '"red_flag_suspected": true|false, "clinical_hypotheses_internal": [string], '
    '"recommended_specialty_en": string, "recommended_specialty_ar": string, '
    '"rag_supporting_doc_ids": [string], "missing_clinical_info": [string], '
    '"clinical_reasoning_en": string}'
)


@dataclass(frozen=True)
class MedGemmaConfig:
    """Resolved runtime configuration for the MedGemma endpoint."""

    api_url: str
    api_key: str
    model: str = DEFAULT_MEDGEMMA_MODEL
    timeout_seconds: float = DEFAULT_MEDGEMMA_TIMEOUT_SECONDS
    max_tokens: int = DEFAULT_MEDGEMMA_MAX_TOKENS
    enabled: bool = True

    @property
    def timeout(self) -> float:
        """Alias for timeout_seconds."""
        return self.timeout_seconds


def _is_placeholder(value: str) -> bool:
    cleaned = value.strip().lower()
    if cleaned in _PLACEHOLDER_EXACT:
        return True
    return any(cleaned.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def _normalize_medgemma_url(raw_url: str) -> str:
    """Normalize base or completions URL into an OpenAI-compatible chat completions URL."""
    cleaned = (raw_url or "").strip()
    if not cleaned or _is_placeholder(cleaned):
        return ""

    lowered = cleaned.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return ""

    parsed = urlsplit(cleaned)
    host = (parsed.hostname or "").lower()
    if not host or any(token in lowered for token in ("your_", "<your", "placeholder", "changeme")):
        return ""
    if host.startswith("your-") or host.startswith("your_"):
        return ""

    trimmed = cleaned.rstrip("/")
    if trimmed.lower().endswith("/chat/completions"):
        return trimmed
    if trimmed.lower().endswith("/v1"):
        return f"{trimmed}/chat/completions"
    return f"{trimmed}/v1/chat/completions"


def _parse_timeout(raw_value: str | None) -> float:
    if raw_value is None or not raw_value.strip():
        return DEFAULT_MEDGEMMA_TIMEOUT_SECONDS
    try:
        parsed = float(raw_value.strip())
    except ValueError:
        return DEFAULT_MEDGEMMA_TIMEOUT_SECONDS
    if not math.isfinite(parsed):
        return DEFAULT_MEDGEMMA_TIMEOUT_SECONDS
    return max(_MIN_TIMEOUT_SECONDS, min(_MAX_TIMEOUT_SECONDS, parsed))


def _parse_max_tokens(raw_value: str | None) -> int:
    if raw_value is None or not raw_value.strip():
        return DEFAULT_MEDGEMMA_MAX_TOKENS
    try:
        parsed = int(float(raw_value.strip()))
    except ValueError:
        return DEFAULT_MEDGEMMA_MAX_TOKENS
    return max(_MIN_MAX_TOKENS, min(_MAX_MAX_TOKENS, parsed))


def _parse_enabled(raw_value: str | None) -> bool:
    if raw_value is None:
        return True
    cleaned = raw_value.strip().lower()
    if not cleaned:
        return True
    return cleaned not in _DISABLED_VALUES


def get_medgemma_config() -> MedGemmaConfig:
    """Read and validate MedGemma configuration dynamically from environment variables."""
    api_url = _normalize_medgemma_url(os.getenv("MEDGEMMA_API_URL", ""))
    raw_key = (os.getenv("MEDGEMMA_API_KEY", "") or "").strip()
    api_key = "" if _is_placeholder(raw_key) else raw_key
    raw_model = (os.getenv("MEDGEMMA_MODEL", "") or "").strip()
    model = DEFAULT_MEDGEMMA_MODEL if _is_placeholder(raw_model) else raw_model
    timeout_seconds = _parse_timeout(os.getenv("MEDGEMMA_TIMEOUT"))
    max_tokens = _parse_max_tokens(os.getenv("MEDGEMMA_MAX_TOKENS"))
    enabled = _parse_enabled(os.getenv("MEDGEMMA_ENABLED"))
    return MedGemmaConfig(
        api_url=api_url,
        api_key=api_key,
        model=model,
        timeout_seconds=timeout_seconds,
        max_tokens=max_tokens,
        enabled=enabled,
    )


def has_live_medgemma_config() -> bool:
    """Return True when MedGemma is enabled and configured with a valid HTTP(S) endpoint."""
    cfg = get_medgemma_config()
    return bool(cfg.enabled and cfg.api_url)


def _clean_str_list(value: Any, *, max_items: int | None = None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return []

    cleaned: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text:
            cleaned.append(text)
    if max_items is not None:
        return cleaned[:max_items]
    return cleaned


class MedGemmaAnalysis(BaseModel):
    """Structured internal clinical reasoning output from MedGemma."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    assessed_urgency: UrgencyLevel
    symptom_category: SymptomCategory = Field(default=SymptomCategory.UNKNOWN)
    red_flag_suspected: bool = False
    clinical_hypotheses_internal: list[str] = Field(default_factory=list, max_length=4)
    recommended_specialty_en: str = Field(..., min_length=2)
    recommended_specialty_ar: str = Field(default="")
    rag_supporting_doc_ids: list[str] = Field(default_factory=list)
    missing_clinical_info: list[str] = Field(default_factory=list, max_length=3)
    clinical_reasoning_en: str = Field(..., min_length=5)
    latency_ms: float = 0.0
    model_name: str = DEFAULT_MEDGEMMA_MODEL

    @field_validator("assessed_urgency", mode="before")
    @classmethod
    def coerce_assessed_urgency(cls, value: Any) -> UrgencyLevel:
        if isinstance(value, UrgencyLevel):
            return value
        if isinstance(value, bool):
            raise ValueError("assessed_urgency cannot be a boolean.")
        if isinstance(value, int) and value in (1, 2, 3, 4):
            return UrgencyLevel(value)
        if isinstance(value, float) and value.is_integer() and int(value) in (1, 2, 3, 4):
            return UrgencyLevel(int(value))
        if isinstance(value, str):
            token = value.strip().upper().replace("-", "_").replace(" ", "_")
            if token in _URGENCY_NAME_MAP:
                return _URGENCY_NAME_MAP[token]
        raise ValueError(f"Unsupported assessed_urgency value: {value!r}")

    @field_validator("symptom_category", mode="before")
    @classmethod
    def coerce_symptom_category(cls, value: Any) -> SymptomCategory:
        if isinstance(value, SymptomCategory):
            return value
        if isinstance(value, str):
            token = value.strip().lower().replace("-", "_").replace(" ", "_")
            if token in _CATEGORY_MAP:
                return _CATEGORY_MAP[token]
        return SymptomCategory.UNKNOWN

    @field_validator("clinical_hypotheses_internal", mode="before")
    @classmethod
    def normalize_hypotheses(cls, value: Any) -> list[str]:
        return _clean_str_list(value, max_items=4)

    @field_validator("missing_clinical_info", mode="before")
    @classmethod
    def normalize_missing_info(cls, value: Any) -> list[str]:
        return _clean_str_list(value, max_items=3)

    @field_validator("rag_supporting_doc_ids", mode="before")
    @classmethod
    def normalize_doc_ids(cls, value: Any) -> list[str]:
        return _clean_str_list(value)


def _sanitize_clinical_list(raw_items: Any) -> list[str]:
    if not isinstance(raw_items, (list, tuple)):
        return []
    sanitized: list[str] = []
    for item in raw_items:
        if not isinstance(item, str):
            continue
        cleaned = scrub_pii(item.strip()).strip()
        if cleaned and cleaned != REDACTED_TOKEN:
            sanitized.append(cleaned)
    return sanitized


def sanitize_patient_profile(patient_profile: dict[str, Any] | None) -> dict[str, Any]:
    """Whitelist strictly non-identifying clinical profile attributes for Zero-PHI prompts."""
    if not isinstance(patient_profile, dict):
        return {}

    sanitized: dict[str, Any] = {}

    raw_age = patient_profile.get("age")
    age_val: int | None = None
    if not isinstance(raw_age, bool):
        if isinstance(raw_age, int):
            age_val = raw_age
        elif isinstance(raw_age, float) and raw_age.is_integer():
            age_val = int(raw_age)
        elif isinstance(raw_age, str) and raw_age.strip().isdigit():
            age_val = int(raw_age.strip())
    if age_val is not None and 0 <= age_val <= 130:
        sanitized["age"] = age_val

    raw_gender = patient_profile.get("gender")
    if isinstance(raw_gender, str) and raw_gender.strip():
        norm_gender = normalize_arabic(raw_gender.strip()).lower()
        if norm_gender in _GENDER_MALE_TOKENS:
            sanitized["gender"] = "male"
        elif norm_gender in _GENDER_FEMALE_TOKENS:
            sanitized["gender"] = "female"

    chronic_conditions = _sanitize_clinical_list(patient_profile.get("chronic_conditions"))
    if chronic_conditions:
        sanitized["chronic_conditions"] = chronic_conditions

    allergies = _sanitize_clinical_list(patient_profile.get("allergies"))
    if allergies:
        sanitized["allergies"] = allergies

    return sanitized


def build_medgemma_messages(
    scrubbed_input: str,
    *,
    normalized_input: str = "",
    matched_slang_terms: list[dict[str, Any]] | None = None,
    retrieved_citations: list[SourceCitation] | None = None,
    patient_profile: dict[str, Any] | None = None,
    chat_history: list[str] | None = None,
    conversation_context: str = "",
    clarification_count: int = 0,
) -> list[dict[str, str]]:
    """Construct compact, Zero-PHI OpenAI chat messages for MedGemma clinical reasoning."""
    safe_input = scrub_pii((scrubbed_input or "").strip())
    safe_normalized = scrub_pii((normalized_input or "").strip())
    safe_profile = sanitize_patient_profile(patient_profile)

    sections: list[str] = [
        f"Patient Symptoms (scrubbed Arabic): {safe_input}",
    ]
    if safe_normalized and safe_normalized != safe_input:
        sections.append(f"Normalized Clinical Terms: {safe_normalized}")

    if matched_slang_terms:
        compact_slang = [
            {
                "slang": scrub_pii(str(item.get("slang", "")).strip()),
                "meaning_ar": scrub_pii(str(item.get("meaning_ar", "")).strip()),
                "category": str(item.get("category", "")).strip(),
                "confidence": item.get("confidence"),
            }
            for item in matched_slang_terms[:6]
            if isinstance(item, dict)
        ]
        if compact_slang:
            sections.append(f"Matched Egyptian Slang: {json.dumps(compact_slang, ensure_ascii=False)}")

    if safe_profile:
        sections.append(f"Patient Clinical Profile (Zero-PHI): {json.dumps(safe_profile, ensure_ascii=False)}")

    sections.append(f"Clarification Turn Count: {max(0, int(clarification_count))}")

    if conversation_context and conversation_context.strip():
        sections.append(f"Conversation Context:\n{scrub_pii(conversation_context.strip())}")
    elif chat_history:
        recent_turns = [scrub_pii(turn.strip()) for turn in chat_history[-4:] if isinstance(turn, str) and turn.strip()]
        if recent_turns:
            sections.append("Recent Scrubbed Turns:\n" + "\n".join(f"- {t}" for t in recent_turns))

    if retrieved_citations:
        rag_lines = [
            f"{idx}. [{c.doc_id}] ({c.source}) {c.title}: {c.snippet}"
            for idx, c in enumerate(retrieved_citations[:6], start=1)
        ]
        sections.append("Retrieved RAG Guidelines:\n" + "\n".join(rag_lines))
    else:
        sections.append("Retrieved RAG Guidelines: None provided.")

    sections.append("Respond with ONE compact JSON object only.")
    return [
        {"role": "system", "content": MEDGEMMA_SYSTEM_PROMPT},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def _scan_json_dicts(text: str) -> list[dict[str, Any]]:
    """Scan text for balanced JSON object dicts outside string literals, tolerating unmatched `{`."""
    candidates: list[dict[str, Any]] = []
    pos = 0
    length = len(text)

    while pos < length:
        start_idx = text.find("{", pos)
        if start_idx == -1:
            break

        depth = 0
        in_string = False
        escape_next = False
        matched_end = -1

        for idx in range(start_idx, length):
            ch = text[idx]
            if in_string:
                if escape_next:
                    escape_next = False
                elif ch == "\\":
                    escape_next = True
                elif ch == '"':
                    in_string = False
                continue

            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    matched_end = idx
                    break

        if matched_end == -1:
            # Unclosed `{` in prose/thought text; advance past it and keep scanning.
            pos = start_idx + 1
            continue

        candidate = text[start_idx : matched_end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                candidates.append(parsed)
                pos = matched_end + 1
                continue
        except json.JSONDecodeError:
            pass
        pos = start_idx + 1

    return candidates


def _pick_best_json_dict(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer the final clinical MedGemma JSON dict when a thinking preamble has toy objects."""
    if not candidates:
        return None
    for item in reversed(candidates):
        if any(key in item for key in _MEDGEMMA_PREFERRED_KEYS):
            return item
    return candidates[-1]


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Extract a JSON object from raw output, stripping thought blocks, preambles, and fences."""
    if not isinstance(raw_text, str):
        return None

    cleaned = _THOUGHT_BLOCK_RE.sub("", raw_text).strip()
    cleaned = _LEADING_THOUGHT_RE.sub("", cleaned).strip()
    cleaned = _DANGLING_THOUGHT_TOKEN_RE.sub("", cleaned).strip()
    if not cleaned:
        return None

    # Prefer fenced code blocks (last to first) when a thinking preamble precedes ```json ... ```.
    for block in reversed(_FENCED_BLOCK_RE.findall(cleaned)):
        block_text = block.strip()
        if not block_text:
            continue
        try:
            direct_block = json.loads(block_text)
            if isinstance(direct_block, dict):
                return direct_block
        except json.JSONDecodeError:
            pass
        picked_block = _pick_best_json_dict(_scan_json_dicts(block_text))
        if picked_block is not None:
            return picked_block

    try:
        direct = json.loads(cleaned)
        if isinstance(direct, dict):
            return direct
    except json.JSONDecodeError:
        pass

    return _pick_best_json_dict(_scan_json_dicts(cleaned))


def _filter_valid_doc_ids(
    doc_ids: list[str],
    retrieved_citations: list[SourceCitation] | None,
) -> list[str]:
    if not doc_ids or not retrieved_citations:
        return []
    allowed = {citation.doc_id for citation in retrieved_citations}
    filtered: list[str] = []
    seen: set[str] = set()
    for doc_id in doc_ids:
        if doc_id in allowed and doc_id not in seen:
            seen.add(doc_id)
            filtered.append(doc_id)
    return filtered


class _MedGemmaCircuitBreaker:
    """Thread-safe circuit breaker for MedGemma inference calls."""

    def __init__(self, failure_threshold: int = 2, cooldown_seconds: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._failures = 0
        self._open_until = 0.0
        self._lock = RLock()

    def is_open(self) -> bool:
        with self._lock:
            if self._open_until <= 0.0:
                return False
            if time.monotonic() >= self._open_until:
                self._failures = 0
                self._open_until = 0.0
                return False
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0

    def record_failure(self, *, status_code: int | None = None) -> None:
        immediate = status_code in {401, 403, 404}
        with self._lock:
            self._failures += 1
            if immediate or self._failures >= self.failure_threshold:
                self._open_until = time.monotonic() + self.cooldown_seconds

    def reset(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0


_MEDGEMMA_CB = _MedGemmaCircuitBreaker()


def reset_medgemma_circuit_breaker() -> None:
    """Reset the MedGemma circuit breaker (for test isolation and recovery)."""
    _MEDGEMMA_CB.reset()


def _extract_message_content(response_json: dict[str, Any]) -> str | None:
    choices = response_json.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        joined = "\n".join(p for p in parts if p)
        return joined or None
    return None


def _extract_finish_reason(response_json: dict[str, Any]) -> str | None:
    choices = response_json.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        finish_reason = choices[0].get("finish_reason")
        if isinstance(finish_reason, str) and finish_reason.strip():
            return finish_reason.strip()
    return None


def _format_validation_failure(
    exc: Exception,
    *,
    raw_content: str | None = None,
    finish_reason: str | None = None,
) -> str:
    """Format a Zero-PHI diagnostic summary for parse/validation failures."""
    if isinstance(exc, ValidationError):
        field_errors: list[str] = []
        for err in exc.errors()[:6]:
            loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
            err_type = str(err.get("type", "invalid"))
            field_errors.append(f"{loc}:{err_type}")
        return f"fields=[{', '.join(field_errors)}]"
    if isinstance(exc, json.JSONDecodeError):
        return f"invalid_http_json pos={exc.pos}"
    if isinstance(exc, ValueError):
        if raw_content is None or not raw_content.strip():
            return f"reason=empty_content finish_reason={finish_reason or 'unknown'}"
        has_thought = bool(_THOUGHT_DIAG_RE.search(raw_content))
        has_brace = "{" in raw_content
        has_fence = "```" in raw_content
        return (
            f"reason=no_valid_json_object len={len(raw_content)} "
            f"finish_reason={finish_reason or 'unknown'} "
            f"thought={has_thought} brace={has_brace} fence={has_fence}"
        )
    return f"reason={type(exc).__name__}"


def run_medgemma_analysis(
    scrubbed_input: str,
    *,
    normalized_input: str = "",
    matched_slang_terms: list[dict[str, Any]] | None = None,
    retrieved_citations: list[SourceCitation] | None = None,
    patient_profile: dict[str, Any] | None = None,
    chat_history: list[str] | None = None,
    conversation_context: str = "",
    clarification_count: int = 0,
    http_client: Any | None = None,
) -> MedGemmaAnalysis | None:
    """Run synchronous MedGemma clinical reasoning with Zero-PHI guardrails and safe None fallback."""
    config = get_medgemma_config()
    if not config.enabled or not config.api_url:
        return None

    if _MEDGEMMA_CB.is_open():
        logger.warning("MedGemma circuit breaker is open; skipping clinical reasoner call.")
        return None

    messages = build_medgemma_messages(
        scrubbed_input,
        normalized_input=normalized_input,
        matched_slang_terms=matched_slang_terms,
        retrieved_citations=retrieved_citations,
        patient_profile=patient_profile,
        chat_history=chat_history,
        conversation_context=conversation_context,
        clarification_count=clarification_count,
    )

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"

    payload: dict[str, Any] = {
        "model": config.model,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": config.max_tokens,
        "response_format": {"type": "json_object"},
    }

    start_ts = time.perf_counter()
    raw_content: str | None = None
    finish_reason: str | None = None
    try:
        if http_client is not None:
            if isinstance(http_client, httpx.Client):
                response = http_client.post(
                    config.api_url,
                    headers=headers,
                    json=payload,
                    timeout=httpx.Timeout(config.timeout_seconds),
                )
            else:
                response = http_client.post(
                    config.api_url,
                    headers=headers,
                    json=payload,
                )
        else:
            with httpx.Client(timeout=httpx.Timeout(config.timeout_seconds)) as client:
                response = client.post(
                    config.api_url,
                    headers=headers,
                    json=payload,
                )

        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
        elif getattr(response, "status_code", 200) >= 400:
            raise httpx.HTTPStatusError(
                f"MedGemma HTTP error {getattr(response, 'status_code', 'unknown')}",
                request=httpx.Request("POST", config.api_url),
                response=response,
            )

        response_json = response.json()
        if not isinstance(response_json, dict):
            raise ValueError("MedGemma response payload must be a JSON object.")

        finish_reason = _extract_finish_reason(response_json)
        raw_content = _extract_message_content(response_json)
        if not raw_content:
            raise ValueError("MedGemma response missing choices[0].message.content.")

        parsed_obj = _extract_json_object(raw_content)
        if parsed_obj is None:
            raise ValueError("MedGemma output did not contain a valid JSON object.")

        parsed_obj["rag_supporting_doc_ids"] = _filter_valid_doc_ids(
            _clean_str_list(parsed_obj.get("rag_supporting_doc_ids")),
            retrieved_citations,
        )
        parsed_obj["latency_ms"] = round((time.perf_counter() - start_ts) * 1000.0, 2)
        parsed_obj["model_name"] = config.model

        analysis = MedGemmaAnalysis.model_validate(parsed_obj)
        _MEDGEMMA_CB.record_success()
        return analysis
    except httpx.TimeoutException:
        _MEDGEMMA_CB.record_failure()
        logger.warning(
            "MedGemma request timed out after %.2fs; falling back.",
            config.timeout_seconds,
        )
        return None
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code if exc.response is not None else None
        _MEDGEMMA_CB.record_failure(status_code=status_code)
        logger.warning("MedGemma returned HTTP status %s; falling back.", status_code)
        return None
    except httpx.HTTPError as exc:
        _MEDGEMMA_CB.record_failure()
        logger.warning("MedGemma HTTP transport error (%s); falling back.", type(exc).__name__)
        return None
    except (json.JSONDecodeError, ValidationError, ValueError, KeyError, IndexError, TypeError) as exc:
        _MEDGEMMA_CB.record_failure()
        detail = _format_validation_failure(
            exc,
            raw_content=raw_content,
            finish_reason=finish_reason,
        )
        logger.warning(
            "MedGemma output parse/validation failed (%s: %s); falling back.",
            type(exc).__name__,
            detail,
        )
        return None
    except Exception as exc:  # pragma: no cover - defensive fail-safe
        _MEDGEMMA_CB.record_failure()
        logger.warning("Unexpected MedGemma error (%s); falling back.", type(exc).__name__)
        return None
