"""Synchronous Gemini Clinical Verification & Ethical Guardrail Layer for ShefaGuide AI."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import time
from contextvars import ContextVar
from threading import RLock
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.agent.gemma_reasoner import (
    CANONICAL_SPECIALTY_BY_CATEGORY,
    GemmaTriageAnalysis,
    sanitize_patient_profile,
)
from app.core.config import settings
from app.safety.pii_scrubber import REDACTED_TOKEN, scrub_pii
from app.safety.red_flags import (
    EMERGENCY_SPECIALTY_LOCK_AR,
    apply_supremacy_rule,
    evaluate_red_flags,
    normalize_arabic,
    resolve_emergency_specialty_ar,
)
from app.schemas.triage import (
    FORBIDDEN_DIAGNOSIS_PATTERNS,
    FORBIDDEN_MEDICATION_PATTERNS,
    SourceCitation,
    SymptomCategory,
    UrgencyLevel,
)
from app.services.hospitals import is_hospital_lookup_intent

try:
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:  # pragma: no cover
    pass

logger = logging.getLogger("shefaguide.agent.verifier")

DEFAULT_VERIFIER_TIMEOUT_SECONDS: float = 15.0

OUT_OF_SCOPE_SPECIALTY_AR: str = "مساعد الفرز الطبي المبدئي (يرجى وصف الأعراض)"
OUT_OF_SCOPE_QUESTION_AR: str = "تحب تحكيلي بتحس بأي أعراض جسدية دلوقتي؟"
OUT_OF_SCOPE_RATIONALE_AR: str = (
    "أهلاً بيك في شفاء جايد! أنا مساعد مخصص للفرز الطبي المبدئي للأعراض الصحية بس، "
    "فمش هقدر أجاوب على استفسارات خارج النطاق الطبي. لو حاسس بأي أعراض جسدية دلوقتي، "
    "احكيلي عنها وهساعدك تتوجه للتخصص المناسب."
)
HOSPITAL_LOOKUP_SPECIALTY_AR: str = "أقرب مستشفى وطوارئ"
GPS_MISSING_HOSPITAL_RATIONALE_AR: str = (
    "أهلاً بيك! عشان أقدر أرشحلك أقرب مستشفيات ليك بدقة، من فضلك اضغط على زر "
    "«📍 تحديد موقعي GPS» عشان نحدد موقعك الحالي ونعرضلك أقرب 3 مستشفيات فوراً."
)

_TRANSIENT_HOSPITAL_CTX: ContextVar[dict[str, Any] | None] = ContextVar(
    "shefaguide_transient_hospital_ctx",
    default=None,
)


def set_transient_hospital_context(
    candidate_hospitals: list[dict[str, Any]] | None,
) -> tuple[Any, dict[str, Any]]:
    """Bind request-scoped Zero-PHI hospital candidates and decision slot to the current context."""
    ctx: dict[str, Any] = {
        "candidates": _sanitize_hospital_candidates(candidate_hospitals),
        "include_nearest_hospitals": None,
    }
    token = _TRANSIENT_HOSPITAL_CTX.set(ctx)
    return token, ctx


def reset_transient_hospital_context(token: Any) -> None:
    """Reset the request-scoped transient hospital context."""
    _TRANSIENT_HOSPITAL_CTX.reset(token)


def get_transient_hospital_candidates() -> list[dict[str, Any]]:
    """Read request-scoped Zero-PHI hospital candidates if present."""
    ctx = _TRANSIENT_HOSPITAL_CTX.get()
    if not ctx:
        return []
    return list(ctx.get("candidates") or [])


def record_verifier_include_hospitals(decision: bool) -> None:
    """Record Gemini Stage 2 Verifier's `include_nearest_hospitals` decision on the request context."""
    ctx = _TRANSIENT_HOSPITAL_CTX.get()
    if ctx is not None:
        ctx["include_nearest_hospitals"] = bool(decision)


def _sanitize_hospital_candidates(
    candidate_hospitals: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Whitelist ONLY public Zero-PHI fields (`name_ar`, `governorate_ar`, `type_ar`, `distance_km`)."""
    if not candidate_hospitals:
        return []
    safe_items: list[dict[str, Any]] = []
    for item in candidate_hospitals[:5]:
        if hasattr(item, "model_dump"):
            raw_dict = item.model_dump()
        elif isinstance(item, dict):
            raw_dict = item
        else:
            continue
        name_ar = scrub_pii(str(raw_dict.get("name_ar") or "").strip()).strip()
        if not name_ar:
            continue
        try:
            dist_km = round(float(raw_dict.get("distance_km", 0.0)), 1)
        except (TypeError, ValueError):
            dist_km = 0.0
        safe_items.append(
            {
                "name_ar": name_ar,
                "governorate_ar": scrub_pii(
                    str(raw_dict.get("governorate_ar") or "").strip()
                ).strip(),
                "type_ar": scrub_pii(str(raw_dict.get("type_ar") or "").strip()).strip(),
                "distance_km": dist_km,
            }
        )
    return safe_items


_MIN_TIMEOUT_SECONDS: float = 0.5
_MAX_TIMEOUT_SECONDS: float = 30.0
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
    **{category.value: category for category in SymptomCategory},
    **{category.name.lower(): category for category in SymptomCategory},
}

# Extra normalized Arabic/English patterns beyond app.schemas.triage base regexes.
_EXTRA_DIAGNOSIS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:انت|انتي)\s+(?:مصاب|مصابه)\s+ب"),
    re.compile(r"تشخيص(?:ك|ي|نا|\s+الحاله)?\s+(?:هو|النهايي|الاكيد|الموكد)"),
    re.compile(r"(?:التشخيص\s+(?:هو|النهايي|الاكيد)|تم\s+تشخيص(?:ك|ه|ها|كم)?\s+ب)"),
    re.compile(
        r"(?:من\s+الموكد|بكل\s+تاكيد|قطعا)\s+"
        r"(?:اصابتك|انك\s+مصاب|عندك\s+(?:مرض|التهاب|جلطه|سكته))"
    ),
    re.compile(r"\b(?:diagnosis\s+is|diagnosed\s+with)\b", re.IGNORECASE),
)

_EXTRA_MEDICATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b\d+\s*(?:ملجم|مجم|جم|جرام|مل|قرص|اقراص|كبسوله|كبسولات|حبايه|حبايات|mg|ml|mcg|g)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:قرص|كبسوله|معلقه|حبايه|برشامه)\s+كل\s+\d*\s*(?:ساعات|ساعه|يوم|ايام)"),
    re.compile(
        r"(?:^|\s)(?:خد|خدي|اخد|تاخد|تاخدي|تناول|استخدم|اشرب|استعمل)\s+"
        r"(?:دواء|علاج|مضاد\s+حيوي|مسكن|برشام|اقراص|كبسولات|حقن|حقنه|شراب)"
    ),
    re.compile(
        r"(?:بنادول|سيتال|ابيمول|نوفالدول|اسبرين|فلوموكس|زيثروماكس|كونكور|ادول|باسكوبان|"
        r"موتيليوم|نيكسيوم|تلفاست|كلاريتين|زيرتك|بروفينال|كيتوفان|ديكلوفين|ميترونيدازول|"
        r"هاي\s*بيوتك|ميجاموكس|كيورام|سيبتازول|ستربسلز|اوتريفين|بريدنيزولون|ديكساميثازون|"
        r"سالبوتامول|فنتولين|اموكسيكلاف|"
        r"\baspirin\b|\badol\b|\bcetal\b|\bnovaldol\b|\bconcor\b|\bbuscopan\b|"
        r"\bmotilium\b|\bnexium\b|\btelfast\b|\bzyrtec\b|\bclaritine\b|\bhibiotic\b|"
        r"\bmegamox\b|\bcuram\b|\bventolin\b|\botrivin\b|\bzithromax\b)",
        re.IGNORECASE,
    ),
)

_QUESTION_TRAILING_PUNCT: str = "?؟.،! \t\r\n"

_LLM_CACHE_LOCK = RLock()
_CACHED_GEMINI_SIG: tuple[str, str, float] | None = None
_CACHED_GEMINI_LLM: Any | None = None
_CACHED_SOVEREIGNEG_SIG: tuple[str, str, str, float] | None = None
_CACHED_SOVEREIGNEG_LLM: Any | None = None

_RawModelT = TypeVar("_RawModelT", bound=BaseModel)


class _VerifierGeminiCircuitBreaker:
    """Thread-safe circuit breaker to fast-fail dead/quota-exhausted Gemini verifier keys."""

    def __init__(
        self,
        failure_threshold: int = 2,
        cooldown_seconds: float = 30.0,
        quota_cooldown_seconds: float = 300.0,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self.quota_cooldown_seconds = quota_cooldown_seconds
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

    def record_failure(self, exc: Exception) -> None:
        msg = f"{type(exc).__name__} {exc}".lower()
        status_code = getattr(exc, "status_code", None)
        is_quota = status_code == 429 or any(
            token in msg
            for token in (
                "429",
                "resource_exhausted",
                "resourceexhausted",
                "quota",
                "rate_limit",
                "rate limit",
            )
        )
        immediate_auth = status_code in (401, 403, 404) or any(
            token in msg for token in ("401", "403", "404")
        )
        with self._lock:
            self._failures += 1
            if is_quota:
                self._open_until = time.monotonic() + self.quota_cooldown_seconds
            elif immediate_auth or self._failures >= self.failure_threshold:
                self._open_until = time.monotonic() + self.cooldown_seconds

    def reset(self) -> None:
        with self._lock:
            self._failures = 0
            self._open_until = 0.0


_VERIFIER_GEMINI_CB = _VerifierGeminiCircuitBreaker()


def reset_verifier_circuit_breaker() -> None:
    """Reset the verifier Gemini circuit breaker (for test isolation and recovery)."""
    _VERIFIER_GEMINI_CB.reset()


def _is_placeholder(value: str) -> bool:
    cleaned = value.strip().lower()
    if cleaned in _PLACEHOLDER_EXACT:
        return True
    return any(cleaned.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def get_verifier_timeout() -> float:
    """Read `VERIFIER_TIMEOUT` from environment and clamp strictly within `[0.5, 30.0]`."""
    raw_value = os.getenv("VERIFIER_TIMEOUT")
    if raw_value is None or not raw_value.strip():
        return DEFAULT_VERIFIER_TIMEOUT_SECONDS
    try:
        parsed = float(raw_value.strip())
    except ValueError:
        return DEFAULT_VERIFIER_TIMEOUT_SECONDS
    if not math.isfinite(parsed):
        return DEFAULT_VERIFIER_TIMEOUT_SECONDS
    return max(_MIN_TIMEOUT_SECONDS, min(_MAX_TIMEOUT_SECONDS, parsed))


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


class _RawVerifierLLMOutput(BaseModel):
    """Structured output contract expected from the Gemini/SovereignEG verifier LLM."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    out_of_scope: bool = False
    verified_urgency: UrgencyLevel
    symptom_category: SymptomCategory = Field(default=SymptomCategory.UNKNOWN)
    red_flag_suspected: bool = False
    recommended_specialty_ar: str = Field(default="طبيب عام / طب الأسرة")
    rationale_ar: str = Field(..., min_length=5)
    clarifying_questions: list[str] = Field(default_factory=list, max_length=3)
    interim_self_care_tips_ar: list[str] = Field(
        default_factory=list,
        description="Safe, non-prescriptive interim self-care tips in Egyptian Arabic (rest, hydration, posture, avoiding triggers/exertion — strictly NO drug names or dosages).",
    )
    warning_signs_ar: list[str] = Field(
        default_factory=list,
        description="Specific escalation red flags to watch for in Egyptian Arabic, directing to 123 / nearest ER if they appear.",
    )
    follow_up_guidance_ar: str | None = Field(
        default=None,
        description="Context-aware follow-up guidance for the next turn in Egyptian Arabic.",
    )
    selected_doc_ids: list[str] = Field(default_factory=list)
    rag_grounded: bool = True
    include_nearest_hospitals: bool = False
    verification_notes_internal: str = Field(default="")

    @field_validator("verified_urgency", mode="before")
    @classmethod
    def coerce_verified_urgency(cls, value: Any) -> UrgencyLevel:
        if isinstance(value, UrgencyLevel):
            return value
        if isinstance(value, bool):
            raise ValueError("verified_urgency cannot be a boolean.")
        if isinstance(value, int) and value in (1, 2, 3, 4):
            return UrgencyLevel(value)
        if (
            isinstance(value, float)
            and math.isfinite(value)
            and value.is_integer()
            and int(value) in (1, 2, 3, 4)
        ):
            return UrgencyLevel(int(value))
        if isinstance(value, str):
            token = value.strip().upper().replace("-", "_").replace(" ", "_")
            if token in _URGENCY_NAME_MAP:
                return _URGENCY_NAME_MAP[token]
        raise ValueError(f"Unsupported verified_urgency value: {value!r}")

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

    @field_validator("clarifying_questions", mode="before")
    @classmethod
    def clean_clarifying_questions(cls, value: Any) -> list[str]:
        return _clean_str_list(value, max_items=3)

    @field_validator("selected_doc_ids", mode="before")
    @classmethod
    def clean_selected_doc_ids(cls, value: Any) -> list[str]:
        return _clean_str_list(value)

    @field_validator("verification_notes_internal", mode="before")
    @classmethod
    def clean_verification_notes(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value)


class VerifiedTriageOutput(_RawVerifierLLMOutput):
    """Audited and sanitized verifier output ready for TriageState integration."""

    verification_passed: bool = True
    filtered_violations: list[str] = Field(default_factory=list)
    used_gemma_reasoner: bool = False
    verifier_provider: str = "gemini"
    latency_ms: float = 0.0


def _append_violation(violations: list[str], tag: str) -> None:
    if tag not in violations:
        violations.append(tag)


def _has_forbidden_diagnosis(text: str) -> bool:
    if not text:
        return False
    if any(pattern.search(text) for pattern in FORBIDDEN_DIAGNOSIS_PATTERNS):
        return True
    normalized = normalize_arabic(text)
    return any(pattern.search(normalized) for pattern in _EXTRA_DIAGNOSIS_PATTERNS)


def _has_forbidden_medication(text: str) -> bool:
    if not text:
        return False
    if any(pattern.search(text) for pattern in FORBIDDEN_MEDICATION_PATTERNS):
        return True
    normalized = normalize_arabic(text)
    return any(pattern.search(normalized) for pattern in _EXTRA_MEDICATION_PATTERNS)


def _normalize_question_key(question: str) -> str:
    return normalize_arabic(question or "").rstrip(_QUESTION_TRAILING_PUNCT).strip().lower()


def build_out_of_scope_verified_output(
    *,
    previously_asked_questions: list[str] | None = None,
    used_gemma_reasoner: bool = True,
    latency_ms: float = 0.0,
) -> VerifiedTriageOutput:
    """Build deterministic Egyptian Arabic boundary output for Stage 1 out-of-scope inputs."""
    asked_keys: set[str] = {
        _normalize_question_key(q)
        for q in (previously_asked_questions or [])
        if isinstance(q, str) and _normalize_question_key(q)
    }
    oos_questions: list[str] = (
        [OUT_OF_SCOPE_QUESTION_AR]
        if _normalize_question_key(OUT_OF_SCOPE_QUESTION_AR) not in asked_keys
        else []
    )
    return VerifiedTriageOutput(
        out_of_scope=True,
        verified_urgency=UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
        symptom_category=SymptomCategory.UNKNOWN,
        red_flag_suspected=False,
        recommended_specialty_ar=OUT_OF_SCOPE_SPECIALTY_AR,
        rationale_ar=OUT_OF_SCOPE_RATIONALE_AR,
        clarifying_questions=oos_questions,
        interim_self_care_tips_ar=[
            "احصل على راحة وراقب أي أعراض جديدة تظهر عليك.",
            "اشرب كميات كافية من الماء وتجنب المجهود الشاق حتى توضح أعراضك للطبيب.",
        ],
        warning_signs_ar=[
            "إذا ظهرت أعراض شديدة أو مفاجئة مثل ألم صدر أو ضيق تنفس، توجه للطوارئ فوراً.",
            "إذا شعرت بدوخة شديدة أو إغماء، اتصل بالإسعاف (123) فوراً.",
        ],
        follow_up_guidance_ar="لو حاسس بأي أعراض جسدية دلوقتي، احكيلي عنها وهساعدك تتوجه للتخصص المناسب.",
        selected_doc_ids=[],
        rag_grounded=False,
        include_nearest_hospitals=False,
        verification_notes_internal=(
            "Zero-LLM fast-return: Stage 1 flagged out_of_scope with no red flags."
        ),
        verification_passed=True,
        filtered_violations=[],
        used_gemma_reasoner=used_gemma_reasoner,
        verifier_provider="deterministic_boundary",
        latency_ms=round(float(latency_ms), 2),
    )


def _safe_egyptian_rationale(
    urgency: UrgencyLevel,
    recommended_specialty_ar: str,
) -> str:
    if urgency == UrgencyLevel.EMERGENCY_ESCALATION:
        return (
            "سلامتك ألف سلامة! الأعراض اللي بتوصفها فيها علامات خطر تستدعي تقييم طبي عاجل جداً "
            "في الطوارئ. من فضلك اتصل بالإسعاف (123) فوراً أو توجه لأقرب مستشفى طوارئ دلوقتي "
            "للاطمئنان على صحتك."
        )
    safe_specialty = (recommended_specialty_ar or "طبيب مختص").strip()
    return (
        f"ألف سلامة عليك! عشان نطمن على صحتك بشكل دقيق، الأفضل تحجز كشف مع {safe_specialty} "
        "لتقييم الأعراض اللي حاسس بيها وعمل الفحص اللازم."
    )


def build_verifier_prompt(
    scrubbed_input: str,
    *,
    gemma_analysis: GemmaTriageAnalysis | None = None,
    retrieved_citations: list[SourceCitation] | None = None,
    matched_slang_terms: list[dict[str, Any]] | None = None,
    patient_profile: dict[str, Any] | None = None,
    chat_history: list[str] | None = None,
    conversation_context: str = "",
    clarification_count: int = 0,
    previously_asked_questions: list[str] | None = None,
    candidate_hospitals: list[dict[str, Any]] | None = None,
    is_hospital_lookup: bool = False,
) -> str:
    """Build a Zero-PHI verification & Egyptian-Arabic communication prompt for Gemini."""
    safe_input = scrub_pii((scrubbed_input or "").strip())
    safe_profile = sanitize_patient_profile(patient_profile)
    safe_candidates = _sanitize_hospital_candidates(candidate_hospitals)
    safe_turn_count = max(0, int(clarification_count))

    mode_label = (
        "DUAL-LLM VERIFICATION MODE (Gemma 3 12B Stage 1 triage analysis provided)"
        if gemma_analysis is not None
        else "GEMINI-ONLY MODE (Stage 1 unavailable; assess directly from scrubbed inputs & RAG)"
    )

    lines: list[str] = [
        "You are ShefaGuide AI (شفاء جايد), an empathetic Egyptian medical pre-care triage "
        "verifier and patient communicator.",
        f"Operating Mode: {mode_label}",
        "",
        "STRICT CLINICAL, ETHICAL & STYLE RULES:",
        "1. Out-of-Scope Medical Boundary: If Stage 1 flagged `out_of_scope=true` (or the user "
        "input is non-medical such as tourism, coding, weather, politics, trivia) AND no physical "
        "medical symptoms or red flags exist, set `out_of_scope=true`, `verified_urgency=3`, "
        "`symptom_category='unknown'`, `red_flag_suspected=false`, "
        f"`recommended_specialty_ar='{OUT_OF_SCOPE_SPECIALTY_AR}'`, `selected_doc_ids=[]`, "
        "`rag_grounded=false`, and write a brief, polite Egyptian Arabic boundary message in "
        "`rationale_ar` explaining that ShefaGuide only assists with medical symptom triage and "
        "inviting the user to describe any physical symptoms. NEVER answer off-topic questions.",
        "2. RAG Grounding: For medical symptoms, cross-check all clinical claims against the "
        "`[doc_id] (source) title: snippet` RAG guidelines below. Discard any unsupported claim. "
        "Populate `selected_doc_ids` ONLY with exact `doc_id` strings from the provided RAG items; "
        "set `rag_grounded=false` if none support the guidance.",
        "3. Zero Diagnosis / Zero Prescriptions: NEVER emit definitive disease diagnoses (e.g., "
        "'تشخيصك هو', 'أنت مصاب بـ', 'تم تشخيصك') and NEVER mention any medication names, "
        "antibiotics, painkillers, or dosages.",
        "4. Urgency Supremacy: For medical inputs, NEVER downgrade Stage 1's urgency when Stage 1 "
        "analysis is present (`verified_urgency >= assessed_urgency`). Escalate to `4` "
        "(EMERGENCY_4) whenever any acute red flag is suspected.",
        "5. Emergency Rule: On `EMERGENCY_4` (4), set `red_flag_suspected=true`, "
        "`clarifying_questions=[]`, and `recommended_specialty_ar` to an emergency department "
        f'(e.g., "{EMERGENCY_SPECIALTY_LOCK_AR}").',
        "6. Tone & Egyptian Arabic: Write `rationale_ar` in warm, empathetic, reassuring Egyptian "
        "Arabic (`العامية المصرية`) like a caring Egyptian doctor. NEVER use robotic boilerplate "
        'such as "بناءً على الأعراض المذكورة، يُنصح بحجز كشف لدى...".',
        "7. Clarifying Questions & Convergence: Never repeat any question in "
        "`previously_asked_questions`. Return UP TO 3 focused, concise Egyptian Arabic "
        "clarifying questions when needed (not just 1). Converge (`clarifying_questions=[]`) if "
        "`clarification_count >= 1` and symptoms are clear, or whenever `verified_urgency` is `4`.\n"
        "8. Rich Clinical Guidance: Every clinical response MUST include:\n"
        "   - `interim_self_care_tips_ar`: 2 to 4 safe, non-prescriptive interim self-care tips in "
        "   Egyptian Arabic (rest, hydration, posture, avoiding triggers/exertion — strictly NO drug "
        "   names or dosages).\n"
        "   - `warning_signs_ar`: 2 to 4 specific escalation red flags to watch for in Egyptian "
        "   Arabic, directing to 123 / nearest ER if they appear.\n"
        "   - `follow_up_guidance_ar`: context-aware follow-up guidance for the next turn in "
        "   Egyptian Arabic.\n"
        "   If the user asks about self-care (e.g., 'أعمل إيه لحد ما أوصل للدكتور؟'), populate these "
        "   fields richly and specifically for their symptoms — do not fall back to a generic greeting.",
        "8. Nearest Hospitals Tool Ownership (`include_nearest_hospitals`): You own deciding "
        "whether to surface the nearest hospitals tool results to the patient. "
        "Set `include_nearest_hospitals=true` for actionable clinical referrals (Level 1, Level 2, "
        "Level 4) or explicit nearest-hospital location requests. When `true` and "
        "`Nearest Hospital Tool Candidates` are provided below, you may naturally mention the "
        "closest verified hospital name and distance (km) from the provided candidates in "
        "`rationale_ar` (STRICTLY FORBIDDEN from inventing hospitals not in the provided list). "
        "Set `include_nearest_hospitals=false` for Level 3 clarifying turns (unless the user "
        "explicitly asked for a hospital) and ALWAYS `false` for genuine non-medical "
        "`out_of_scope` queries.",
        "",
        f"Patient Symptoms (scrubbed): {safe_input or '[empty]'}",
        f"Clarification Count: {safe_turn_count}",
    ]

    if safe_profile:
        lines.append(
            f"Sanitized Patient Profile (Zero-PHI): {json.dumps(safe_profile, ensure_ascii=False)}"
        )

    if matched_slang_terms:
        compact_slang = [
            {
                "slang": scrub_pii(str(item.get("slang") or item.get("slang_id") or "").strip()),
                "meaning_ar": scrub_pii(
                    str(item.get("meaning_ar") or item.get("clinical_term_ar") or "").strip()
                ),
                "category": str(item.get("category", "")).strip(),
                "confidence": item.get("confidence"),
            }
            for item in matched_slang_terms[:6]
            if isinstance(item, dict)
        ]
        if compact_slang:
            lines.append(f"Matched Egyptian Slang: {json.dumps(compact_slang, ensure_ascii=False)}")

    if conversation_context and conversation_context.strip():
        lines.append(f"Conversation Context:\n{scrub_pii(conversation_context.strip())}")
    elif chat_history:
        safe_history = [
            scrub_pii(turn.strip())
            for turn in chat_history[-6:]
            if isinstance(turn, str) and turn.strip()
        ]
        if safe_history:
            lines.append("Recent Scrubbed Turns:\n" + "\n".join(f"- {t}" for t in safe_history))

    if previously_asked_questions:
        safe_asked = [
            scrub_pii(q.strip())
            for q in previously_asked_questions
            if isinstance(q, str) and q.strip()
        ]
        if safe_asked:
            lines.append(
                "Previously Asked Questions (DO NOT REPEAT):\n"
                + "\n".join(f"- {q}" for q in safe_asked)
            )

    if gemma_analysis is not None:
        gemma_payload = {
            "out_of_scope": gemma_analysis.out_of_scope,
            "assessed_urgency": int(gemma_analysis.assessed_urgency),
            "symptom_category": gemma_analysis.symptom_category.value,
            "red_flag_suspected": gemma_analysis.red_flag_suspected,
            "recommended_specialty_en": scrub_pii(gemma_analysis.recommended_specialty_en),
            "recommended_specialty_ar": scrub_pii(gemma_analysis.recommended_specialty_ar),
            "rag_supporting_doc_ids": list(gemma_analysis.rag_supporting_doc_ids),
            "missing_clinical_info": [
                scrub_pii(info) for info in gemma_analysis.missing_clinical_info
            ],
            "clinical_reasoning_notes": scrub_pii(gemma_analysis.clinical_reasoning_notes),
        }
        lines.append(
            "Stage 1 Gemma 3 12B Preliminary Triage Analysis (cross-check against RAG, do NOT "
            "downgrade medical urgency):\n" + json.dumps(gemma_payload, ensure_ascii=False)
        )
    else:
        lines.append(
            "Stage 1 Gemma 3 12B Preliminary Triage Analysis: Not available (Gemini-Only mode)."
        )

    if retrieved_citations:
        rag_items = [
            f"- [{c.doc_id}] ({c.source}) {scrub_pii(c.title)}: {scrub_pii(c.snippet)}"
            for c in retrieved_citations[:8]
        ]
        lines.append("Retrieved RAG Guidelines:\n" + "\n".join(rag_items))
    else:
        lines.append("Retrieved RAG Guidelines: None provided.")

    if is_hospital_lookup:
        lines.append(
            "Hospital Lookup Intent: TRUE (user explicitly asked for nearest hospitals/ER; "
            "do NOT reject as out_of_scope and set `include_nearest_hospitals=true` when "
            "candidates are available)."
        )

    if safe_candidates:
        lines.append(
            "Nearest Hospital Tool Candidates (Zero-PHI public summaries — NEVER invent others):\n"
            + json.dumps(safe_candidates, ensure_ascii=False)
        )

    lines.extend(
        [
            "",
            "Return structured output matching `_RawVerifierLLMOutput` fields: "
            "out_of_scope (bool), verified_urgency (1|2|3|4), symptom_category, "
            "red_flag_suspected, recommended_specialty_ar, rationale_ar, clarifying_questions, "
            "selected_doc_ids, rag_grounded, include_nearest_hospitals (bool), "
            "verification_notes_internal.",
        ]
    )
    return "\n".join(lines)


def audit_and_sanitize_verified_output(
    raw: _RawVerifierLLMOutput,
    *,
    gemma_analysis: GemmaTriageAnalysis | None = None,
    retrieved_citations: list[SourceCitation] | None = None,
    previously_asked_questions: list[str] | None = None,
    verifier_provider: str = "gemini",
    latency_ms: float = 0.0,
    user_input: str | None = None,
) -> VerifiedTriageOutput:
    """Apply deterministic safety, boundary, supremacy, RAG whitelist, and Zero-PHI guardrails."""
    filtered_violations: list[str] = []
    verification_passed = True

    any_red_flag = bool(
        raw.red_flag_suspected
        or raw.verified_urgency == UrgencyLevel.EMERGENCY_ESCALATION
        or (
            gemma_analysis is not None
            and (
                gemma_analysis.red_flag_suspected
                or (
                    not gemma_analysis.out_of_scope
                    and gemma_analysis.assessed_urgency == UrgencyLevel.EMERGENCY_ESCALATION
                )
            )
        )
    )
    verifier_rescued_medical = (
        not raw.out_of_scope and raw.symptom_category != SymptomCategory.UNKNOWN
    )
    is_out_of_scope = bool(
        not any_red_flag
        and (
            raw.out_of_scope
            or (
                gemma_analysis is not None
                and gemma_analysis.out_of_scope
                and not verifier_rescued_medical
            )
        )
    )

    if is_out_of_scope:
        rationale_candidate = scrub_pii((raw.rationale_ar or "").strip()).strip()
        has_diag = _has_forbidden_diagnosis(rationale_candidate)
        has_med = _has_forbidden_medication(rationale_candidate)
        if has_diag:
            _append_violation(filtered_violations, "forbidden_diagnosis")
            verification_passed = False
        if has_med:
            _append_violation(filtered_violations, "forbidden_medication")
            verification_passed = False

        # Ensure out-of-scope response invites describing medical symptoms and never leaks unsafe claims
        if has_diag or has_med or len(rationale_candidate) < 10 or not raw.out_of_scope:
            safe_oos_rationale = OUT_OF_SCOPE_RATIONALE_AR
        else:
            safe_oos_rationale = rationale_candidate

        asked_keys_oos: set[str] = {
            _normalize_question_key(q)
            for q in (previously_asked_questions or [])
            if isinstance(q, str) and _normalize_question_key(q)
        }
        oos_questions: list[str] = []
        if _normalize_question_key(OUT_OF_SCOPE_QUESTION_AR) not in asked_keys_oos:
            oos_questions = [OUT_OF_SCOPE_QUESTION_AR]

        return VerifiedTriageOutput(
            out_of_scope=True,
            verified_urgency=UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
            symptom_category=SymptomCategory.UNKNOWN,
            red_flag_suspected=False,
            recommended_specialty_ar=OUT_OF_SCOPE_SPECIALTY_AR,
            rationale_ar=safe_oos_rationale,
            clarifying_questions=oos_questions,
            selected_doc_ids=[],
            rag_grounded=False,
            include_nearest_hospitals=False,
            verification_notes_internal=scrub_pii(
                raw.verification_notes_internal
                or "Out-of-scope non-medical input boundary enforced."
            ).strip(),
            verification_passed=verification_passed,
            filtered_violations=filtered_violations,
            used_gemma_reasoner=gemma_analysis is not None,
            verifier_provider=verifier_provider,
            latency_ms=round(float(latency_ms), 2),
        )

    # 1. Supremacy Guardrail (medical inputs)
    verified_urgency = raw.verified_urgency
    if (
        gemma_analysis is not None
        and not gemma_analysis.out_of_scope
        and int(raw.verified_urgency) < int(gemma_analysis.assessed_urgency)
    ):
        verified_urgency = apply_supremacy_rule(
            gemma_analysis.assessed_urgency,
            raw.verified_urgency,
        )
        _append_violation(filtered_violations, "urgency_downgrade_blocked")

    if any_red_flag and verified_urgency < UrgencyLevel.EMERGENCY_ESCALATION:
        verified_urgency = UrgencyLevel.EMERGENCY_ESCALATION

    # 2. Category fallback
    symptom_category = raw.symptom_category
    if (
        symptom_category == SymptomCategory.UNKNOWN
        and gemma_analysis is not None
        and gemma_analysis.symptom_category != SymptomCategory.UNKNOWN
    ):
        symptom_category = gemma_analysis.symptom_category

    # 3. Emergency Specialty Lock & Zero-PHI/safety specialty scrubbing
    if verified_urgency == UrgencyLevel.EMERGENCY_ESCALATION:
        recommended_specialty_ar = resolve_emergency_specialty_ar(
            symptom_category=symptom_category,
            user_input=user_input,
        )
    else:
        scrubbed_specialty = scrub_pii((raw.recommended_specialty_ar or "").strip()).strip()
        if (
            len(scrubbed_specialty) >= 2
            and scrubbed_specialty != REDACTED_TOKEN
            and not _has_forbidden_diagnosis(scrubbed_specialty)
            and not _has_forbidden_medication(scrubbed_specialty)
        ):
            recommended_specialty_ar = scrubbed_specialty
        elif (
            gemma_analysis is not None
            and gemma_analysis.recommended_specialty_ar
            and not gemma_analysis.out_of_scope
        ):
            recommended_specialty_ar = gemma_analysis.recommended_specialty_ar
        else:
            recommended_specialty_ar = CANONICAL_SPECIALTY_BY_CATEGORY.get(
                symptom_category,
                "طبيب عام / طب الأسرة",
            )

    # 4. Forbidden Diagnosis & Medication Scrubbing on rationale_ar
    rationale_candidate = (raw.rationale_ar or "").strip()
    has_diag = _has_forbidden_diagnosis(rationale_candidate)
    has_med = _has_forbidden_medication(rationale_candidate)
    if has_diag:
        _append_violation(filtered_violations, "forbidden_diagnosis")
        verification_passed = False
    if has_med:
        _append_violation(filtered_violations, "forbidden_medication")
        verification_passed = False

    if has_diag or has_med or raw.out_of_scope:
        rationale_ar = _safe_egyptian_rationale(verified_urgency, recommended_specialty_ar)
    else:
        rationale_ar = rationale_candidate

    # 5. Outbound Zero-PHI check on rationale_ar
    rationale_ar = scrub_pii(rationale_ar).strip()
    if len(rationale_ar) < 5:
        rationale_ar = _safe_egyptian_rationale(verified_urgency, recommended_specialty_ar)

    # 6. Clarifying Questions Scrubbing, Deduplication & Max-1 Cap
    asked_keys: set[str] = {
        _normalize_question_key(q)
        for q in (previously_asked_questions or [])
        if isinstance(q, str) and _normalize_question_key(q)
    }
    kept_questions: list[str] = []
    seen_question_keys: set[str] = set(asked_keys)

    for question in raw.clarifying_questions:
        if not isinstance(question, str):
            continue
        q_trimmed = question.strip()
        if not q_trimmed:
            continue
        if _has_forbidden_diagnosis(q_trimmed) or _has_forbidden_medication(q_trimmed):
            _append_violation(filtered_violations, "unsafe_question_removed")
            verification_passed = False
            continue
        q_key = _normalize_question_key(q_trimmed)
        if not q_key or q_key in seen_question_keys:
            _append_violation(filtered_violations, "repeated_question_removed")
            continue
        seen_question_keys.add(q_key)
        scrubbed_q = scrub_pii(q_trimmed).strip()
        if scrubbed_q and scrubbed_q != REDACTED_TOKEN:
            kept_questions.append(scrubbed_q)

    if verified_urgency == UrgencyLevel.EMERGENCY_ESCALATION:
        clarifying_questions: list[str] = []
    else:
        clarifying_questions = kept_questions[:3]

    # 7. Sanitize new rich clinical guidance fields through diagnosis/medication/PII scrubbers.
    raw_self_care = list(raw.interim_self_care_tips_ar or [])
    clean_self_care: list[str] = []
    for tip in raw_self_care:
        if not isinstance(tip, str):
            continue
        t = tip.strip()
        if not t:
            continue
        if _has_forbidden_diagnosis(t) or _has_forbidden_medication(t):
            _append_violation(filtered_violations, "unsafe_self_care_tip_removed")
            verification_passed = False
            continue
        t = scrub_pii(t).strip()
        if t and t != REDACTED_TOKEN:
            clean_self_care.append(t)

    raw_warnings = list(raw.warning_signs_ar or [])
    clean_warnings: list[str] = []
    for w in raw_warnings:
        if not isinstance(w, str):
            continue
        w = w.strip()
        if not w:
            continue
        if _has_forbidden_diagnosis(w) or _has_forbidden_medication(w):
            _append_violation(filtered_violations, "unsafe_warning_sign_removed")
            verification_passed = False
            continue
        w = scrub_pii(w).strip()
        if w and w != REDACTED_TOKEN:
            clean_warnings.append(w)

    raw_follow_up = (raw.follow_up_guidance_ar or "").strip()
    if raw_follow_up:
        if _has_forbidden_diagnosis(raw_follow_up) or _has_forbidden_medication(raw_follow_up):
            _append_violation(filtered_violations, "unsafe_follow_up_guidance_removed")
            verification_passed = False
            raw_follow_up = ""
        else:
            raw_follow_up = scrub_pii(raw_follow_up).strip()
            if raw_follow_up == REDACTED_TOKEN:
                raw_follow_up = ""

    # 8. RAG Citation Whitelist
    citations_list = list(retrieved_citations or [])
    allowed_doc_ids = {citation.doc_id for citation in citations_list}
    selected_doc_ids: list[str] = []
    seen_doc_ids: set[str] = set()
    had_hallucinated = False

    for doc_id in raw.selected_doc_ids:
        if doc_id not in allowed_doc_ids:
            had_hallucinated = True
            continue
        if doc_id not in seen_doc_ids:
            seen_doc_ids.add(doc_id)
            selected_doc_ids.append(doc_id)

    if had_hallucinated:
        _append_violation(filtered_violations, "hallucinated_doc_id")

    if not selected_doc_ids and citations_list:
        if gemma_analysis is not None:
            for doc_id in gemma_analysis.rag_supporting_doc_ids:
                if doc_id in allowed_doc_ids and doc_id not in seen_doc_ids:
                    seen_doc_ids.add(doc_id)
                    selected_doc_ids.append(doc_id)
        if not selected_doc_ids:
            selected_doc_ids = [citations_list[0].doc_id]

    include_hospitals = (
        True
        if verified_urgency == UrgencyLevel.EMERGENCY_ESCALATION
        else bool(raw.include_nearest_hospitals)
    )

    return VerifiedTriageOutput(
        out_of_scope=False,
        verified_urgency=verified_urgency,
        symptom_category=symptom_category,
        red_flag_suspected=bool(
            any_red_flag or verified_urgency == UrgencyLevel.EMERGENCY_ESCALATION
        ),
        recommended_specialty_ar=recommended_specialty_ar,
        rationale_ar=rationale_ar,
        clarifying_questions=clarifying_questions,
        interim_self_care_tips_ar=clean_self_care[:4],
        warning_signs_ar=clean_warnings[:4],
        follow_up_guidance_ar=raw_follow_up or None,
        selected_doc_ids=selected_doc_ids,
        rag_grounded=raw.rag_grounded,
        include_nearest_hospitals=include_hospitals,
        verification_notes_internal=scrub_pii(raw.verification_notes_internal or "").strip(),
        verification_passed=verification_passed,
        filtered_violations=filtered_violations,
        used_gemma_reasoner=gemma_analysis is not None,
        verifier_provider=verifier_provider,
        latency_ms=round(float(latency_ms), 2),
    )


def _has_live_gemini_key() -> bool:
    """Return True if a non-placeholder GEMINI_API_KEY is configured."""
    key = (settings.GEMINI_API_KEY or "").strip()
    return bool(key and not _is_placeholder(key))


def _has_live_sovereigneg_key() -> bool:
    """Return True if a non-placeholder SOVEREIGNEG_API_KEY is configured."""
    key = (settings.SOVEREIGNEG_API_KEY or "").strip()
    return bool(key and not _is_placeholder(key))


def _build_verifier_gemini_llm(timeout: float | None = None) -> Any | None:
    """Thread-safe lazy builder for the primary Gemini verifier LLM."""
    global _CACHED_GEMINI_SIG, _CACHED_GEMINI_LLM
    if not _has_live_gemini_key():
        return None
    resolved_timeout = (
        get_verifier_timeout()
        if timeout is None
        else max(_MIN_TIMEOUT_SECONDS, min(_MAX_TIMEOUT_SECONDS, float(timeout)))
    )
    sig = ((settings.GEMINI_API_KEY or "").strip(), settings.GEMINI_MODEL, resolved_timeout)
    with _LLM_CACHE_LOCK:
        if _CACHED_GEMINI_LLM is not None and _CACHED_GEMINI_SIG == sig:
            return _CACHED_GEMINI_LLM
    try:
        from langchain_google_genai import ChatGoogleGenerativeAI

        # Google Gemini rejects request deadlines under 10s with 400 INVALID_ARGUMENT.
        gemini_timeout = max(10.0, resolved_timeout)
        client = ChatGoogleGenerativeAI(
            model=settings.GEMINI_MODEL,
            google_api_key=sig[0],
            temperature=0.1,
            timeout=gemini_timeout,
            max_retries=0,
        )
        with _LLM_CACHE_LOCK:
            _CACHED_GEMINI_SIG = sig
            _CACHED_GEMINI_LLM = client
        return client
    except Exception as exc:
        logger.warning(
            "Failed to initialize verifier Gemini client (%s).",
            type(exc).__name__,
        )
        return None


def _build_verifier_sovereigneg_llm(timeout: float | None = None) -> Any | None:
    """Thread-safe lazy builder for the SovereignEG OpenAI-compatible fallback verifier LLM."""
    global _CACHED_SOVEREIGNEG_SIG, _CACHED_SOVEREIGNEG_LLM
    if not _has_live_sovereigneg_key():
        return None
    resolved_timeout = (
        get_verifier_timeout()
        if timeout is None
        else max(_MIN_TIMEOUT_SECONDS, min(_MAX_TIMEOUT_SECONDS, float(timeout)))
    )
    model_name = (settings.SOVEREIGNEG_MODEL or settings.GEMINI_MODEL).strip()
    base_url = (settings.SOVEREIGNEG_BASE_URL or "https://backend.sovereigneg.com/v1").strip()
    sig = ((settings.SOVEREIGNEG_API_KEY or "").strip(), base_url, model_name, resolved_timeout)
    with _LLM_CACHE_LOCK:
        if _CACHED_SOVEREIGNEG_LLM is not None and _CACHED_SOVEREIGNEG_SIG == sig:
            return _CACHED_SOVEREIGNEG_LLM
    try:
        from langchain_openai import ChatOpenAI

        client = ChatOpenAI(
            model=model_name,
            api_key=sig[0],
            base_url=base_url,
            temperature=0.1,
            timeout=resolved_timeout,
            max_retries=0,
        )
        with _LLM_CACHE_LOCK:
            _CACHED_SOVEREIGNEG_SIG = sig
            _CACHED_SOVEREIGNEG_LLM = client
        return client
    except Exception as exc:
        logger.warning(
            "Failed to initialize verifier SovereignEG client (%s).",
            type(exc).__name__,
        )
        return None


def _coerce_raw_output(
    result: Any,
    output_schema: type[_RawModelT],
) -> _RawModelT:
    if isinstance(result, output_schema):
        return result
    if isinstance(result, dict):
        return output_schema.model_validate(result)
    if isinstance(result, BaseModel):
        return output_schema.model_validate(result.model_dump())
    raise TypeError(f"Unexpected structured output type: {type(result).__name__}")


def _invoke_structured(
    client: Any,
    output_schema: type[_RawModelT],
    prompt: str,
    *,
    prefer_json_mode: bool = False,
) -> _RawModelT:
    if prefer_json_mode:
        try:
            structured_llm = client.with_structured_output(output_schema, method="json_mode")
        except TypeError:
            structured_llm = client.with_structured_output(output_schema)
    else:
        structured_llm = client.with_structured_output(output_schema)

    result = structured_llm.invoke(prompt)
    return _coerce_raw_output(result, output_schema)


def run_gemini_verification(
    scrubbed_input: str,
    *,
    gemma_analysis: GemmaTriageAnalysis | None = None,
    retrieved_citations: list[SourceCitation] | None = None,
    matched_slang_terms: list[dict[str, Any]] | None = None,
    patient_profile: dict[str, Any] | None = None,
    chat_history: list[str] | None = None,
    conversation_context: str = "",
    clarification_count: int = 0,
    previously_asked_questions: list[str] | None = None,
    candidate_hospitals: list[dict[str, Any]] | None = None,
    is_hospital_lookup: bool = False,
    llm: Any | None = None,
    fallback_llm: Any | None = None,
    invoke_fn: Any | None = None,
) -> VerifiedTriageOutput | None:
    """Run synchronous clinical verification & Egyptian Arabic synthesis with Zero-PHI guardrails."""
    start_ts = time.perf_counter()
    try:
        effective_hospital_lookup = bool(
            is_hospital_lookup or is_hospital_lookup_intent(scrubbed_input)
        )
        effective_candidates = (
            candidate_hospitals
            if candidate_hospitals is not None
            else get_transient_hospital_candidates()
        )

        has_active_clinical_context = bool(
            conversation_context.strip()
            or (
                previously_asked_questions
                and any(str(q).strip() for q in previously_asked_questions)
            )
        )
        if (
            gemma_analysis is not None
            and gemma_analysis.out_of_scope
            and not effective_hospital_lookup
            and not gemma_analysis.red_flag_suspected
            and evaluate_red_flags(scrubbed_input).urgency_level
            != UrgencyLevel.EMERGENCY_ESCALATION
            and not has_active_clinical_context
        ):
            oos_result = build_out_of_scope_verified_output(
                previously_asked_questions=previously_asked_questions,
                used_gemma_reasoner=True,
                latency_ms=(time.perf_counter() - start_ts) * 1000.0,
            )
            record_verifier_include_hospitals(False)
            return oos_result

        prompt = build_verifier_prompt(
            scrubbed_input,
            gemma_analysis=gemma_analysis,
            retrieved_citations=retrieved_citations,
            matched_slang_terms=matched_slang_terms,
            patient_profile=patient_profile,
            chat_history=chat_history,
            conversation_context=conversation_context,
            clarification_count=clarification_count,
            previously_asked_questions=previously_asked_questions,
            candidate_hospitals=effective_candidates,
            is_hospital_lookup=effective_hospital_lookup,
        )

        raw_output: _RawVerifierLLMOutput | None = None
        verifier_provider = "gemini"

        if invoke_fn is not None:
            invoked = invoke_fn(_RawVerifierLLMOutput, prompt)
            if invoked is None:
                return None
            if isinstance(invoked, tuple) and len(invoked) == 2:
                payload, custom_provider = invoked
                if payload is None:
                    return None
                raw_output = _coerce_raw_output(payload, _RawVerifierLLMOutput)
                if isinstance(custom_provider, str) and custom_provider.strip():
                    verifier_provider = custom_provider.strip()
            else:
                raw_output = _coerce_raw_output(invoked, _RawVerifierLLMOutput)
        elif llm is not None:
            try:
                raw_output = _invoke_structured(
                    llm,
                    _RawVerifierLLMOutput,
                    prompt,
                    prefer_json_mode=False,
                )
                verifier_provider = "injected"
            except Exception as exc:
                logger.warning(
                    "Injected verifier primary LLM failed (%s).",
                    type(exc).__name__,
                )
                if fallback_llm is None:
                    return None
                try:
                    raw_output = _invoke_structured(
                        fallback_llm,
                        _RawVerifierLLMOutput,
                        prompt,
                        prefer_json_mode=True,
                    )
                    verifier_provider = "sovereigneg"
                except Exception as fallback_exc:
                    logger.warning(
                        "Injected verifier fallback LLM failed (%s).",
                        type(fallback_exc).__name__,
                    )
                    return None
        else:
            timeout = get_verifier_timeout()
            gemini_client = (
                None if _VERIFIER_GEMINI_CB.is_open() else _build_verifier_gemini_llm(timeout)
            )
            if gemini_client is not None:
                try:
                    raw_output = _invoke_structured(
                        gemini_client,
                        _RawVerifierLLMOutput,
                        prompt,
                        prefer_json_mode=False,
                    )
                    _VERIFIER_GEMINI_CB.record_success()
                    verifier_provider = "gemini"
                except Exception as exc:
                    _VERIFIER_GEMINI_CB.record_failure(exc)
                    logger.warning(
                        "Primary Gemini verifier call failed (%s); checking SovereignEG fallback.",
                        type(exc).__name__,
                    )

            if raw_output is None:
                sovereign_client = (
                    fallback_llm
                    if fallback_llm is not None
                    else _build_verifier_sovereigneg_llm(timeout)
                )
                if sovereign_client is None:
                    return None
                try:
                    raw_output = _invoke_structured(
                        sovereign_client,
                        _RawVerifierLLMOutput,
                        prompt,
                        prefer_json_mode=True,
                    )
                    verifier_provider = "sovereigneg"
                except Exception as fallback_exc:
                    logger.warning(
                        "SovereignEG verifier fallback call failed (%s).",
                        type(fallback_exc).__name__,
                    )
                    return None

        if raw_output is None:
            return None

        latency_ms = round((time.perf_counter() - start_ts) * 1000.0, 2)
        verified = audit_and_sanitize_verified_output(
            raw_output,
            gemma_analysis=gemma_analysis,
            retrieved_citations=retrieved_citations,
            previously_asked_questions=previously_asked_questions,
            verifier_provider=verifier_provider,
            latency_ms=latency_ms,
            user_input=scrubbed_input,
        )
        record_verifier_include_hospitals(verified.include_nearest_hospitals)
        return verified
    except Exception as exc:
        logger.warning(
            "Verifier pipeline failed safely (%s); returning None.",
            type(exc).__name__,
        )
        return None


def run_hospital_lookup_verifier(
    scrubbed_input: str,
    *,
    candidate_hospitals: list[dict[str, Any]] | None = None,
    retrieved_citations: list[SourceCitation] | None = None,
    patient_profile: dict[str, Any] | None = None,
    llm: Any | None = None,
    fallback_llm: Any | None = None,
    invoke_fn: Any | None = None,
) -> VerifiedTriageOutput:
    """Gemini Stage 2 hospital helper for standalone nearest-hospital queries with safe fallback."""
    start_ts = time.perf_counter()
    safe_candidates = _sanitize_hospital_candidates(candidate_hospitals)
    if not safe_candidates:
        return VerifiedTriageOutput(
            out_of_scope=False,
            verified_urgency=UrgencyLevel.ROUTINE_SPECIALIST,
            symptom_category=SymptomCategory.UNKNOWN,
            red_flag_suspected=False,
            recommended_specialty_ar=HOSPITAL_LOOKUP_SPECIALTY_AR,
            rationale_ar=GPS_MISSING_HOSPITAL_RATIONALE_AR,
            clarifying_questions=[],
            selected_doc_ids=[c.doc_id for c in (retrieved_citations or [])[:1]],
            rag_grounded=False,
            include_nearest_hospitals=False,
            verification_notes_internal="Standalone hospital lookup without GPS coordinates.",
            verification_passed=True,
            filtered_violations=[],
            used_gemma_reasoner=False,
            verifier_provider="deterministic_hospital_fallback",
            latency_ms=round((time.perf_counter() - start_ts) * 1000.0, 2),
        )

    verified = run_gemini_verification(
        scrubbed_input,
        gemma_analysis=None,
        retrieved_citations=retrieved_citations,
        patient_profile=patient_profile,
        candidate_hospitals=safe_candidates,
        is_hospital_lookup=True,
        llm=llm,
        fallback_llm=fallback_llm,
        invoke_fn=invoke_fn,
    )
    if verified is not None and not verified.out_of_scope:
        return verified.model_copy(
            update={
                "verified_urgency": UrgencyLevel.ROUTINE_SPECIALIST,
                "recommended_specialty_ar": HOSPITAL_LOOKUP_SPECIALTY_AR,
                "clarifying_questions": [],
                "include_nearest_hospitals": True,
            }
        )

    top = safe_candidates[0]
    gov_part = f" ({top['governorate_ar']})" if top.get("governorate_ar") else ""
    fallback_rationale = (
        f"أقرب مستشفى ليك حالياً هو {top['name_ar']}{gov_part} على بُعد حوالي "
        f"{top['distance_km']} كم. تقدر تشوف أقرب 3 مستشفيات وتفتح الاتجاهات على الخريطة "
        "أو تتصل بيهم مباشرة من البطاقة دي. لو في أي أعراض حاسس بيها احكيلي عنها عشان أساعدك أكتر."
    )
    return VerifiedTriageOutput(
        out_of_scope=False,
        verified_urgency=UrgencyLevel.ROUTINE_SPECIALIST,
        symptom_category=SymptomCategory.UNKNOWN,
        red_flag_suspected=False,
        recommended_specialty_ar=HOSPITAL_LOOKUP_SPECIALTY_AR,
        rationale_ar=fallback_rationale,
        clarifying_questions=[],
        selected_doc_ids=[c.doc_id for c in (retrieved_citations or [])[:1]],
        rag_grounded=False,
        include_nearest_hospitals=True,
        verification_notes_internal="Deterministic Arabic fallback for standalone hospital lookup.",
        verification_passed=True,
        filtered_violations=[],
        used_gemma_reasoner=False,
        verifier_provider="deterministic_hospital_fallback",
        latency_ms=round((time.perf_counter() - start_ts) * 1000.0, 2),
    )
