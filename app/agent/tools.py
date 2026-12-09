"""3-Tier Resilient Structured-Output Agent Tools for ShefaGuide AI (FR-07 & FR-09).

Tier 1 (Primary): Google Gemini (`ChatGoogleGenerativeAI`, timeout=15.0s, max_retries=0)
Tier 2 (Secondary Fallback): SovereignEG OpenAI-Compatible API (`ChatOpenAI`, timeout=8.0s, max_retries=0)
Tier 3 (Safe Deterministic Fallback): Slang-aware rule/corpus router guaranteeing SLO-07 (0% exceptions)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from threading import RLock
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from app.agent.gemma_reasoner import (
    GemmaTriageAnalysis,
    has_live_gemma_reasoner_config,
    reset_gemma_circuit_breaker,
    run_gemma_analysis,
)
from app.agent.state import TriageState
from app.agent.verifier import (
    OUT_OF_SCOPE_QUESTION_AR,
    OUT_OF_SCOPE_RATIONALE_AR,
    OUT_OF_SCOPE_SPECIALTY_AR,
    VerifiedTriageOutput,
    audit_and_sanitize_verified_output,
    get_verifier_timeout,
    reset_verifier_circuit_breaker,
    run_gemini_verification,
    run_hospital_lookup_verifier,
)
from app.core.config import settings
from app.safety.red_flags import normalize_arabic, resolve_emergency_specialty_ar
from app.schemas.triage import (
    FORBIDDEN_DIAGNOSIS_PATTERNS,
    FORBIDDEN_MEDICATION_PATTERNS,
    SourceCitation,
    SymptomCategory,
    UrgencyLevel,
)
from app.services.hospitals import is_hospital_lookup_intent
from app.services.triage_service import (
    _infer_non_emergency_route,
    get_default_citation,
)

logger = logging.getLogger("shefaguide.agent.tools")

__all__ = [
    "COMBINED_TRIAGE_SYSTEM_PROMPT",
    "CombinedTriageAssessmentOutput",
    "GemmaTriageAnalysis",
    "SEVERITY_SYSTEM_PROMPT",
    "SPECIALTY_SYSTEM_PROMPT",
    "SeverityAssessmentOutput",
    "SpecialtyMappingOutput",
    "VerifiedTriageOutput",
    "assess_with_agent_tools",
    "audit_and_sanitize_verified_output",
    "build_greeting_response_fields",
    "is_casual_greeting_or_chitchat",
    "is_rationale_safe",
    "log_gemini_startup_status",
    "reset_llm_circuit_breakers",
    "run_dual_llm_assessment",
    "run_hospital_lookup_verifier",
    "sanitize_rationale_ar",
    "specialty_mapping_tool",
    "symptom_severity_tool",
]

SEVERITY_SYSTEM_PROMPT: str = (
    "أنت نظام فرز طبي إكلينيكي متوازن ومتعاطف (Balanced Clinical Pre-Care Triage Assessor) مخصص للمرضى في مصر باسم ShefaGuide AI (شفاء جايد).\n"
    "ميّز بدقة بين الحالات التالية دون تهويل للأعراض البسيطة ودون تهاون مع علامات الخطر:\n"
    "أ) التحيات والدردشة العامة والأسئلة غير الطبية (مثل: 'ازيك', 'سلام عليكم', 'بتعمل ايه؟', 'أهلاً', أو أي رسالة بدون أعراض جسدية):\n"
    "   - لا تخمن أي تخصص مرضي! اجعل `assessed_urgency = 3` (AMBIGUOUS_SEE_DOCTOR)، و`symptom_category = unknown`، و`red_flag_suspected = false`.\n"
    "ب) الأعراض اليومية البسيطة والخفيفة بدون علامات خطر (مثل: 'مصدع شوية', 'صداع خفيف', 'تعبان شوية', 'شوية برد', 'وجع بسيط'):\n"
    "   - هذه حالات روتينية مستقرة! اجعل `assessed_urgency = 1` (ROUTINE_SPECIALIST) ولا تصعّدها أبداً للمستوى 3 طالما العرض واضح وبسيط.\n"
    "   - الصداع الخفيف العادي بدون أعراض عصبية (بدون زغللة مستمرة، تنميل، دوخة شديدة، تشنجات، أو صداع مفاجئ عنيف) يُقيّم كمستوى `1`.\n"
    "ج) الأعراض الغامضة جداً أو المتداخلة التي لا يتضح فيها موضع الشكوى (مثل: 'حاسس إني مش مظبوط ومش فاهم ليه'):\n"
    "   - اجعل `assessed_urgency = 3` (AMBIGUOUS_SEE_DOCTOR).\n"
    "د) الأعراض السريرية الواضحة حسب شدتها:\n"
    "   - 1 (ROUTINE_SPECIALIST): أعراض خفيفة أو مستقرة أو مزمنة تحتاج استشارة عادية أو طبيب أسرة/باطنة أو عيادة تخصصية.\n"
    "   - 2 (URGENT_SPECIALIST): أعراض حادة غير مهددة للحياة فوراً تحتاج كشفاً تخصصياً عاجلاً في نفس اليوم.\n"
    "   - 4 (EMERGENCY_ESCALATION): أي اشتباه في علامة خطر تهدد الحياة يستوجب طوارئ المستشفى فوراً.\n"
    "يُمنع منعاً باتاً إصدار تشخيص مرضي نهائي أو ذكر أي أسماء أدوية أو جرعات دوائية."
)

SPECIALTY_SYSTEM_PROMPT: str = (
    "أنت ShefaGuide AI (شفاء جايد) — مساعد الفرز الطبي المبدئي المتعاطف باللهجة المصرية للمرضى في مصر.\n"
    "تحدث مع المريض بأسلوب طبيب مصري ودود ومطمئن بالعامية المصرية الطبيعية، ويُمنع تماماً استخدام عبارات آلية جامدة مثل 'بناءً على الأعراض المذكورة، يُنصح بحجز كشف لدى...'.\n"
    "اتبع القواعد التالية بدقة حسب حالة المحادثة:\n"
    "أ) التحيات والدردشة العامة والأسئلة غير الطبية:\n"
    "   - رحّب بالمريض بلطف ودفء بالعامية المصرية وعرّف نفسك كـ 'مساعد الفرز الطبي المبدئي (ShefaGuide AI)'، وادعُه لوصف أي أعراض جسدية يشعر بها.\n"
    '   - اجعل `recommended_specialty_ar` حرفياً: "مساعد الفرز الطبي المبدئي (يرجى وصف الأعراض)".\n'
    '   - اجعل `clarifying_questions` بالعامية المصرية: ["تحب تحكيلي بتحس بأي أعراض دلوقتي؟", "الأعراض دي بدأت معاك من امتى؟"].\n'
    "ب) الأعراض البسيطة أو الجولة الأولى (دورة الحوار 1 وبدون علامات خطر طارئة):\n"
    "   - طمئن المريض أولاً وتفاعل مع شكواه بكلام مصري دافئ، ثم اكتب `rationale_ar` بشرح إكلينيكيempathetic من 3 إلى 5 جمل واضحة بالعامية المصرية.\n"
    "   - أضف 2 إلى 4 نصائح أمان مؤقتة غير دوائية في `interim_self_care_tips_ar` (مثل: الراحة، شرب الماء، تجنب المجهود الشاق، تجنب المحفزات — ولا تذكر أي أسماء أدوية أو جرعات).\n"
    "   - أضف 2 إلى 4 علامات خطر في `warning_signs_ar` تستدعي التوجه للطوارئ فوراً أو الاتصال بالإسعاف (123).\n"
    "   - أضف `follow_up_guidance_ar` يوجه المريض لما يفعله حتى يصل للطبيب.\n"
    "   - اطرح 1 إلى 2 سؤال توضيحي قصير بالعامية المصرية خاص بأعراض المريض فقط (ولا تكرر أي سؤال سبق طرحه).\n"
    "ج) الجولة النهائية (الدورة 2 فأكثر بعد وضوح الأعراض، أو عند اكتمال وصف الأعراض السريرية):\n"
    "   - وجّه بدقة إلى التخصص الطبي الأنسب باللغة العربية بالاستناد إلى المراجع الطبية المتاحة (`selected_doc_ids`).\n"
    "   - اكتب `rationale_ar` بالعامية المصرية المطمئنة موضحاً سبب ملاءمة هذا التخصص لأعراضه وما يفضل أن يذكره للطبيب عند الكشف.\n"
    "   - أضف `interim_self_care_tips_ar` و`warning_signs_ar` و`follow_up_guidance_ar` حتى لو كانت الجولة نهائية.\n"
    "   - اترك `clarifying_questions` قائمة فارغة `[]` لإعلام الواجهة بأن الحوار اكتمل وإظهار بطاقة الإحالة النهائية.\n"
    "- يُمنع منعاً باتاً إصدار تشخيص مرضي نهائي أو ذكر أي أسماء أدوية أو مضادات حيوية أو مسكنات أو جرعات."
)

COMBINED_TRIAGE_SYSTEM_PROMPT: str = (
    f"{SEVERITY_SYSTEM_PROMPT}\n\n{SPECIALTY_SYSTEM_PROMPT}\n\n"
    "قواعد إضافية مهمة للحوار متعدد الجولات:\n"
    "- راجع سجل المحادثة (`سجل الجولات`) لفهم الإجابات المختصرة مثل 'أه من امبارح' أو 'لأ' بناءً على السؤال السابق.\n"
    "- لا تكرر أبداً أي سؤال موجود في قائمة `الأسئلة المطروحة سابقاً`.\n"
    "- إذا كانت `دورة الحوار >= 2` والأعراض أصبحت واضحة أو أجاب المريض على الأسئلة السابقة، اجعل `clarifying_questions` قائمة فارغة `[]` وقدّم إحالة نهائية واضحة.\n"
    "- في كل استجابة سريرية (بما في ذلك المتابعة)، يجب أن تحتوي `rationale_ar` على 3 إلى 5 جمل واضحة ومطمئنة بالعامية المصرية، ولا تكون جملة واحدة عامة مختصرة.\n"
    "- يجب أن تحتوي كل استجابة سريرية على `interim_self_care_tips_ar` (2 إلى 4 نصائح أمان مؤقتة غير دوائية) و`warning_signs_ar` (2 إلى 4 علامات خطر تستدعي الطوارئ) و`follow_up_guidance_ar` (توجيه سياقي للجولة التالية).\n"
    "- إذا سأل المريض عن نصائح للحفاظ على نفسه حتى يصل للطبيب (مثل: 'أعمل إيه لحد ما أوصل للدكتور؟')، أجب بـ `interim_self_care_tips_ar` و`warning_signs_ar` و`follow_up_guidance_ar` بشكل غني ومحدد لأعراضه، ولا تقتصر على ترحيب عام."
)


class SeverityAssessmentOutput(BaseModel):
    """Structured output contract for `symptom_severity_tool` (FR-07)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    assessed_urgency: UrgencyLevel = Field(
        ...,
        description="Assessed clinical urgency level (1=Routine, 2=Urgent, 3=Ambiguous/See Doctor, 4=Emergency).",
    )
    symptom_category: SymptomCategory = Field(
        ...,
        description="High-level symptom category.",
    )
    red_flag_suspected: bool = Field(
        default=False,
        description="True if any subtle acute red flag is suspected.",
    )
    clinical_reasoning_ar: str = Field(
        ...,
        min_length=5,
        description="Brief Arabic clinical reasoning for the urgency classification.",
    )


class SpecialtyMappingOutput(BaseModel):
    """Structured output contract for `specialty_mapping_tool` (FR-09)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    recommended_specialty_ar: str = Field(
        ...,
        min_length=2,
        description="Recommended medical specialty in Arabic.",
    )
    rationale_ar: str = Field(
        ...,
        min_length=5,
        description="Plain Arabic triage rationale without definitive diagnosis or medication names.",
    )
    clarifying_questions: list[str] = Field(
        default_factory=list,
        max_length=3,
        description="Up to 3 follow-up clarifying questions in Arabic.",
    )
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
    selected_doc_ids: list[str] = Field(
        default_factory=list,
        description="IDs of clinical guideline documents supporting the referral.",
    )


class CombinedTriageAssessmentOutput(BaseModel):
    """Single-call structured output combining FR-07 severity and FR-09 specialty mapping."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    assessed_urgency: UrgencyLevel = Field(
        ...,
        description="Assessed clinical urgency level (1=Routine, 2=Urgent, 3=Ambiguous/See Doctor, 4=Emergency).",
    )
    symptom_category: SymptomCategory = Field(
        ...,
        description="High-level symptom category.",
    )
    red_flag_suspected: bool = Field(
        default=False,
        description="True if any subtle acute red flag is suspected.",
    )
    clinical_reasoning_ar: str = Field(
        default="تقييم إكلينيكي مبدئي للأعراض.",
        min_length=3,
        description="Brief Arabic clinical reasoning.",
    )
    recommended_specialty_ar: str = Field(
        ...,
        min_length=2,
        description="Recommended medical specialty in Arabic.",
    )
    rationale_ar: str = Field(
        ...,
        min_length=5,
        description="Plain Egyptian Arabic triage rationale without definitive diagnosis or medication names.",
    )
    clarifying_questions: list[str] = Field(
        default_factory=list,
        max_length=3,
        description="Up to 3 follow-up clarifying questions in Egyptian Arabic, or [] when resolved.",
    )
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
    selected_doc_ids: list[str] = Field(
        default_factory=list,
        description="IDs of clinical guideline documents supporting the referral.",
    )


def is_rationale_safe(rationale_ar: str) -> bool:
    """Return True if `rationale_ar` complies with ethical diagnosis and medication guardrails."""
    if not rationale_ar or len(rationale_ar.strip()) < 5:
        return False
    for pattern in FORBIDDEN_DIAGNOSIS_PATTERNS:
        if pattern.search(rationale_ar):
            return False
    for pattern in FORBIDDEN_MEDICATION_PATTERNS:
        if pattern.search(rationale_ar):
            return False
    return True


def sanitize_rationale_ar(rationale_ar: str, recommended_specialty_ar: str) -> str:
    """Ensure `rationale_ar` never violates `FORBIDDEN_DIAGNOSIS_PATTERNS` or `FORBIDDEN_MEDICATION_PATTERNS`."""
    cleaned = (rationale_ar or "").strip()
    if is_rationale_safe(cleaned):
        return cleaned
    safe_specialty = (recommended_specialty_ar or "طبيب مختص").strip()
    return (
        f"بناءً على الأعراض المذكورة، يُنصح بحجز كشف لدى تخصص {safe_specialty} "
        "لإجراء الفحص الإكلينيكي وتقييم الحالة بدقة."
    )


class _CircuitBreaker:
    """Lightweight thread-safe circuit breaker to skip failing upstream LLMs fast."""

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


_LLM_CACHE_LOCK = RLock()
_GEMINI_CB = _CircuitBreaker()
_SOVEREIGNEG_CB = _CircuitBreaker()

_GEMINI_MODE_LOGGED: bool = False
_CACHED_LLM_SIG: tuple[str, str, float] | None = None
_CACHED_LLM: Any | None = None
_CACHED_SOVEREIGNEG_SIG: tuple[str, str, str] | None = None
_CACHED_SOVEREIGNEG_LLM: Any | None = None

# Gemini key rotation state (initialized on first use)
_gemini_key_pool: list = []  # populated at runtime via _reset_gemini_keys()
_gemini_key_current_idx: int | None = None  # populated at runtime via _reset_gemini_keys()
_gemini_key_exhausted: set = set()  # populated at runtime via _reset_gemini_keys()

_StructuredModelT = TypeVar("_StructuredModelT", bound=BaseModel)


def reset_llm_circuit_breakers() -> None:
    """Reset upstream LLM circuit breakers and cached LLM clients (used in test isolation)."""
    global _CACHED_LLM_SIG, _CACHED_LLM, _CACHED_SOVEREIGNEG_SIG, _CACHED_SOVEREIGNEG_LLM
    _GEMINI_CB.reset()
    _SOVEREIGNEG_CB.reset()
    reset_gemma_circuit_breaker()
    reset_verifier_circuit_breaker()
    with _LLM_CACHE_LOCK:
        _CACHED_LLM_SIG = None
        _CACHED_LLM = None
        _CACHED_SOVEREIGNEG_SIG = None
        _CACHED_SOVEREIGNEG_LLM = None


_GREETING_PHRASE_PATTERN = (
    r"(?:ازيك|ازيكم|ازي\s*حضرتك|السلام\s*عليكم|وعليكم\s*السلام|سلام\s*عليكم|"
    r"اهلا(?:\s+بيك|\s+وسهلا)?|مرحبا|مرحبتين|"
    r"صباح\s*(?:الخير|الفل|الورد|النور)|مساء\s*(?:الخير|الفل|النور)|"
    r"عامل\s*ايه|اخبارك\s*ايه|بتعمل\s*ايه|انت\s*مين|مين\s*انت|"
    r"انت\s*سامعني|سامعني|كويس|تمام|الحمد\s*لله|الو|هاي|هلو|يا\s*دكتور|"
    r"شكرا(?:\s+جزيلا)?|متشكر(?:\s+جدا|\s+اوي)?|تسلم(?:\s+ايدك)?|جزاك\s+الله\s+خيرا|"
    r"ممكن\s+اسالك\s+سؤال|hi|hello|hey|thanks|thank\s+you|how\s+are\s+you)"
)
_GREETING_OR_CHITCHAT_RE = re.compile(
    rf"^(?:{_GREETING_PHRASE_PATTERN})(?:[\s,،؟?\!.]*(?:{_GREETING_PHRASE_PATTERN}))*[\s\?؟!.,،]*$",
    re.IGNORECASE,
)
_THANKS_RE = re.compile(
    r"(?:شكرا|متشكر|تسلم|جزاك\s+الله|thanks|thank\s+you)",
    re.IGNORECASE,
)


def is_casual_greeting_or_chitchat(text: str) -> bool:
    """Detect pure casual Egyptian greetings, thanks, or non-symptom chitchat on a single turn."""
    cleaned = normalize_arabic(text or "").strip()
    if not cleaned:
        return False
    return bool(_GREETING_OR_CHITCHAT_RE.match(cleaned))


def _is_casual_greeting_or_chitchat(text: str) -> bool:
    """Backward-compatible alias for `is_casual_greeting_or_chitchat`."""
    return is_casual_greeting_or_chitchat(text)


def build_greeting_response_fields(scrubbed_text: str) -> tuple[str, list[str], str]:
    """Return `(recommended_specialty_ar, clarifying_questions, rationale_ar)` in natural Egyptian Arabic."""
    norm = normalize_arabic(scrubbed_text or "")
    specialty = "مساعد الفرز الطبي المبدئي (يرجى وصف الأعراض)"
    if _THANKS_RE.search(norm):
        return (
            specialty,
            [],
            "العفو، ألف سلامة عليك! لو في أي أعراض تانية حابب تطمن عليها أو تسأل عنها أنا موجود معاك دايماً.",
        )
    return (
        specialty,
        [
            "تحب تحكيلي بتحس بأي أعراض دلوقتي؟",
            "الأعراض دي بدأت معاك من امتى؟",
        ],
        "أهلاً بك في شفاء جايد! أنا مساعد الفرز الطبي المبدئي. قولي إيه الأعراض اللي حاسس بيها دلوقتي ومن امتى بدأت، عشان أقدر أوجهك للتخصص المناسب.",
    )


def _has_live_gemini_key() -> bool:
    """Return True if a real, non-placeholder GEMINI_API_KEY is configured."""
    key = (settings.GEMINI_API_KEY or "").strip()
    return bool(key and not key.startswith("your_"))


def _get_active_gemini_key_index() -> int | None:
    """Return the index of the currently active Gemini key, or None if no keys configured.

    Uses the global _gemini_key_pool and _gemini_key_current_idx for rotation.
    """
    global _gemini_key_pool, _gemini_key_current_idx
    if not _gemini_key_pool:
        return None
    if _gemini_key_current_idx is None:
        _gemini_key_current_idx = 0
    return _gemini_key_current_idx


def _rotate_to_next_gemini_key() -> int | None:
    """Rotate to the next available Gemini key in the pool.

    Returns the new index, or None if all keys are exhausted/on cooldown.
    Updates _gemini_key_current_idx and _gemini_key_exhausted set.
    """
    global _gemini_key_pool, _gemini_key_current_idx, _gemini_key_exhausted
    if not _gemini_key_pool:
        return None

    # If current index is set, try to move to next
    if _gemini_key_current_idx is None:
        _gemini_key_current_idx = 0

    # Find next non-exhausted key
    for offset in range(len(_gemini_key_pool)):
        idx = (_gemini_key_current_idx + offset) % len(_gemini_key_pool)
        if idx not in _gemini_key_exhausted:
            _gemini_key_current_idx = idx
            return idx

    # All keys are exhausted
    _gemini_key_current_idx = None
    return None


def _mark_gemini_key_exhausted(index: int) -> None:
    """Mark a Gemini key at the given index as exhausted/on cooldown."""
    global _gemini_key_exhausted
    _gemini_key_exhausted.add(index)


def _reset_gemini_keys() -> None:
    """Reset all Gemini key state (e.g., at startup or after cooldown expires)."""
    global _gemini_key_pool, _gemini_key_current_idx, _gemini_key_exhausted
    # Directly parse from settings.GEMINI_API_KEYS or settings.GEMINI_API_KEY
    # to support monkeypatch/test scenarios
    # Priority: settings object first (for monkeypatch compat), then env var
    keys_str_settings = (getattr(settings, "GEMINI_API_KEYS", "") or "").strip()
    keys_str_env = (os.getenv("GEMINI_API_KEYS") or "").strip()
    keys_str = keys_str_settings if keys_str_settings else keys_str_env

    if keys_str:
        _gemini_key_pool = [k.strip() for k in keys_str.split(",") if k.strip()]
        # Remove duplicates while preserving order
        seen = set()
        unique_pool = []
        for k in _gemini_key_pool:
            if k not in seen:
                seen.add(k)
                unique_pool.append(k)
        _gemini_key_pool = unique_pool
    else:
        # Fall back to GEMINI_API_KEY (single key) - settings first for monkeypatch compat
        base_key_settings = (getattr(settings, "GEMINI_API_KEY", "") or "").strip()
        base_key_env = (os.getenv("GEMINI_API_KEY") or "").strip()
        base_key = base_key_settings if base_key_settings else base_key_env
        if base_key:
            _gemini_key_pool = [base_key]
        else:
            _gemini_key_pool = []
    _gemini_key_current_idx = 0
    _gemini_key_exhausted.clear()


def _has_live_sovereigneg_key() -> bool:
    """Return True if a real, non-placeholder SOVEREIGNEG_API_KEY is configured."""
    key = (settings.SOVEREIGNEG_API_KEY or "").strip()
    return bool(key and not key.startswith("your_"))


def _log_gemini_runtime_mode(is_live: bool, reason: str = "") -> None:
    """Emit a clear one-time INFO log showing whether live Gemini or fallback mode is active."""
    global _GEMINI_MODE_LOGGED
    if _GEMINI_MODE_LOGGED:
        return
    _GEMINI_MODE_LOGGED = True
    if is_live:
        logger.info("ShefaGuide Agent LLM active: live Gemini model '%s'.", settings.GEMINI_MODEL)
    else:
        logger.info(
            "ShefaGuide Agent LLM active: fallback mode (%s).",
            reason or "GEMINI_API_KEY not configured",
        )


def log_gemini_startup_status() -> bool:
    """Log startup status confirming whether live Gemini or fallback mode is active."""
    is_live = _has_live_gemini_key()
    if is_live:
        _log_gemini_runtime_mode(True, "")
    elif _has_live_sovereigneg_key():
        _log_gemini_runtime_mode(
            False, "primary GEMINI_API_KEY missing; SovereignEG fallback ready"
        )
    else:
        _log_gemini_runtime_mode(False, "missing or placeholder GEMINI_API_KEY")
    return is_live


def _build_default_gemini_llm() -> Any | None:
    """Instantiate Tier 1 `ChatGoogleGenerativeAI` when a live API key is configured.

    Uses key rotation: if the current key fails (rate limit/quota), it is temporarily
    marked as exhausted and the next key in the pool is tried. If all keys are exhausted,
    falls back to SovereignEG or deterministic safe fallback.
    Only rotates if there are multiple keys in the pool; single key fails fast.
    Caches the LLM instance per active key to avoid recreating on every call.
    """
    global _gemini_key_pool, _gemini_key_current_idx, _gemini_key_exhausted
    global _CACHED_LLM_SIG, _CACHED_LLM
    _reset_gemini_keys()

    if not _gemini_key_pool:
        _log_gemini_runtime_mode(False, "missing or placeholder GEMINI_API_KEY")
        return None

    # Single key mode - no rotation, fail fast
    if len(_gemini_key_pool) == 1:
        active_key = _gemini_key_pool[0]
        if not active_key or active_key.startswith("your_"):
            _log_gemini_runtime_mode(False, "placeholder or empty Gemini API key")
            return None
        gemini_timeout = max(10.0, get_verifier_timeout())
        sig = (active_key, settings.GEMINI_MODEL, gemini_timeout)
        with _LLM_CACHE_LOCK:
            if _CACHED_LLM is not None and _CACHED_LLM_SIG == sig:
                return _CACHED_LLM
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI

            llm = ChatGoogleGenerativeAI(
                model=settings.GEMINI_MODEL,
                google_api_key=active_key,
                temperature=0.2,
                timeout=gemini_timeout,
                max_retries=0,
            )
            with _LLM_CACHE_LOCK:
                _CACHED_LLM_SIG = sig
                _CACHED_LLM = llm
            _log_gemini_runtime_mode(True, "key #1 (single key)")
            return llm
        except Exception as exc:
            logger.warning("Failed to initialize ChatGoogleGenerativeAI with key #1: %s", exc)
            _mark_gemini_key_exhausted(0)
            _log_gemini_runtime_mode(False, "single Gemini key failed")
            return None

    # Multiple keys mode - with rotation
    # Ensure we have a valid current index
    if _gemini_key_current_idx is None or _gemini_key_current_idx >= len(_gemini_key_pool):
        _gemini_key_current_idx = 0

    active_index = _gemini_key_current_idx
    active_key = _gemini_key_pool[active_index]

    if not active_key or active_key.startswith("your_"):
        _log_gemini_runtime_mode(False, "placeholder or empty Gemini API key")
        # Rotate to next if available
        next_idx = _rotate_to_next_gemini_key()
        if next_idx is not None:
            return _build_default_gemini_llm()
        return None

    gemini_timeout = max(10.0, get_verifier_timeout())
    sig = (active_key, settings.GEMINI_MODEL, gemini_timeout)
    with _LLM_CACHE_LOCK:
        if _CACHED_LLM is not None and _CACHED_LLM_SIG == sig:
            return _CACHED_LLM

    try:
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(
            model=settings.GEMINI_MODEL,
            google_api_key=active_key,
            temperature=0.2,
            timeout=gemini_timeout,
            max_retries=0,
        )
        with _LLM_CACHE_LOCK:
            _CACHED_LLM_SIG = sig
            _CACHED_LLM = llm
        _log_gemini_runtime_mode(True, f"key #{active_index + 1}")
        return llm
    except Exception as exc:
        logger.warning(
            "Failed to initialize ChatGoogleGenerativeAI with key #%d: %s", active_index + 1, exc
        )
        # Mark this key as exhausted due to failure
        _mark_gemini_key_exhausted(active_index)
        # Try rotating to the next key
        next_idx = _rotate_to_next_gemini_key()
        if next_idx is not None:
            logger.info("Rotating to next Gemini key #%d", next_idx + 1)
            return _build_default_gemini_llm()  # recursive retry with next key
        _log_gemini_runtime_mode(False, "all Gemini keys exhausted/failed")
        return None


def _build_sovereigneg_llm() -> Any | None:
    """Instantiate Tier 2 `ChatOpenAI` pointing at SovereignEG when configured."""
    global _CACHED_SOVEREIGNEG_SIG, _CACHED_SOVEREIGNEG_LLM
    if not _has_live_sovereigneg_key():
        return None
    sig = (
        (settings.SOVEREIGNEG_API_KEY or "").strip(),
        (settings.SOVEREIGNEG_BASE_URL or "https://backend.sovereigneg.com/v1").strip(),
        (settings.SOVEREIGNEG_MODEL or "gemini-3.8-flash").strip(),
    )
    with _LLM_CACHE_LOCK:
        if _CACHED_SOVEREIGNEG_LLM is not None and _CACHED_SOVEREIGNEG_SIG == sig:
            return _CACHED_SOVEREIGNEG_LLM
    try:
        from langchain_openai import ChatOpenAI

        llm = ChatOpenAI(
            model=sig[2],
            api_key=sig[0],
            base_url=sig[1],
            temperature=0.3,
            timeout=8.0,
            max_retries=0,
        )
        with _LLM_CACHE_LOCK:
            _CACHED_SOVEREIGNEG_SIG = sig
            _CACHED_SOVEREIGNEG_LLM = llm
        return llm
    except Exception as exc:
        logger.warning("Failed to initialize SovereignEG ChatOpenAI client: %s", exc)
        return None


def _invoke_structured(
    client: Any,
    output_schema: type[_StructuredModelT],
    prompt: str,
    *,
    prefer_json_mode: bool = False,
) -> _StructuredModelT:
    """Invoke `.with_structured_output(output_schema)` and validate into `output_schema`."""
    if prefer_json_mode:
        try:
            structured_llm = client.with_structured_output(output_schema, method="json_mode")
        except TypeError:
            structured_llm = client.with_structured_output(output_schema)
    else:
        structured_llm = client.with_structured_output(output_schema)

    result = structured_llm.invoke(prompt)
    if isinstance(result, output_schema):
        return result
    if isinstance(result, dict):
        return output_schema.model_validate(result)
    raise TypeError(f"Unexpected structured output type: {type(result)}")


def _invoke_with_sovereigneg_fallback_and_provider(
    output_schema: type[_StructuredModelT],
    prompt: str,
    *,
    tool_name: str,
    primary_llm: Any | None = None,
    fallback_llm: Any | None = None,
) -> tuple[_StructuredModelT, str] | None:
    """Execute Tier 1 (Google Gemini with key rotation) -> Tier 2 (SovereignEG) and return `(output, provider)`."""
    tier1_llm = primary_llm
    if tier1_llm is None and not _GEMINI_CB.is_open():
        tier1_llm = _build_default_gemini_llm()

    if tier1_llm is not None:
        try:
            out = _invoke_structured(
                tier1_llm,
                output_schema,
                prompt,
                prefer_json_mode=False,
            )
            if primary_llm is None:
                _GEMINI_CB.record_success()
            provider = "injected" if primary_llm is not None else "gemini"
            return out, provider
        except Exception as exc:
            # If primary_llm was auto-built, mark the current key as exhausted
            if primary_llm is None:
                _mark_gemini_key_exhausted(_get_active_gemini_key_index() or 0)
                _GEMINI_CB.record_failure(exc)
            logger.warning(
                "Primary Google Gemini unavailable/exhausted; falling back to SovereignEG... (%s: %s)",
                tool_name,
                exc,
            )

    tier2_llm = fallback_llm
    if tier2_llm is None and not _SOVEREIGNEG_CB.is_open():
        tier2_llm = _build_sovereigneg_llm()

    if tier2_llm is not None:
        if tier1_llm is None:
            logger.warning(
                "Primary Google Gemini unavailable/exhausted; falling back to SovereignEG... (%s: primary skipped)",
                tool_name,
            )
        try:
            out = _invoke_structured(
                tier2_llm,
                output_schema,
                prompt,
                prefer_json_mode=True,
            )
            if fallback_llm is None:
                _SOVEREIGNEG_CB.record_success()
            return out, "sovereigneg"
        except Exception as exc:
            if fallback_llm is None:
                _SOVEREIGNEG_CB.record_failure(exc)
            logger.warning(
                "%s SovereignEG fallback failed; switching to deterministic safe fallback: %s",
                tool_name,
                exc,
            )

    return None


def _invoke_with_sovereigneg_fallback(
    output_schema: type[_StructuredModelT],
    prompt: str,
    *,
    tool_name: str,
    primary_llm: Any | None = None,
    fallback_llm: Any | None = None,
) -> _StructuredModelT | None:
    """Execute Tier 1 (Google Gemini) -> Tier 2 (SovereignEG) -> None (Tier 3 deterministic)."""
    result = _invoke_with_sovereigneg_fallback_and_provider(
        output_schema,
        prompt,
        tool_name=tool_name,
        primary_llm=primary_llm,
        fallback_llm=fallback_llm,
    )
    return result[0] if result is not None else None


_CATEGORY_QUESTIONS_EG: dict[SymptomCategory, list[str]] = {
    SymptomCategory.CARDIOPULMONARY: [
        "الأعراض دي بتزيد مع المجهود أو لما تنام على ضهرك؟",
        "هل في كحة ببلغم أو سخونية مصاحبة ليها؟",
    ],
    SymptomCategory.GASTROINTESTINAL: [
        "الوجع أو الانتفاخ ده بيزيد بعد الأكل، وبدأ معاك من امتى؟",
        "هل في غثيان أو تغير في الإخراج (إسهال أو إمساك)؟",
    ],
    SymptomCategory.NEUROLOGICAL_ENT_OPHTH: [
        "الأعراض دي بدأت من امتى وهل بتزيد مع الضوء أو الصوت أو الحركة؟",
        "هل في زغللة في النظر أو طنين في الودان مصاحب ليها؟",
    ],
    SymptomCategory.MUSCULOSKELETAL: [
        "الوجع ده بدأ بعد مجهود أو حركة معينة ولا لوحده، ومن امتى؟",
        "هل في ورم أو تنميل في الطرف المصاب؟",
    ],
    SymptomCategory.SYSTEMIC_FEVER_DERM: [
        "الأعراض دي بدأت من امتى، وهل في حرارة أو طفح جلدي أو حساسية من أكل/دواء؟",
        "هل الأعراض مستمرة طول اليوم ولا بتروح وتيجي؟",
    ],
    SymptomCategory.UNKNOWN: [
        "ممكن توصفلي مكان الوجع أو العرض بالتحديد ومن امتى بدأ معاك؟",
        "هل في أي أعراض تانية مصاحبة زي سخونية أو دوخة أو غثيان؟",
    ],
}

_CATEGORY_SELF_CARE_TIPS: dict[SymptomCategory, list[str]] = {
    SymptomCategory.CARDIOPULMONARY: [
        "احصل على راحة كافية وتجنب المجهود الشاق أو صعود السلالم حتى تزور الطبيب.",
        "اجلس بوضعية مريحة وتجنب الاستلقاء المسطح إذا كان التنفس صعباً؛ استخدم وسادة إضافية تحت رأسك.",
        "تجنب التدخين والتعرض للغبار أو الروائح القوية التي قد تزيد من ضيق التنفس.",
        "راقب معدل تنفسك وإذا شعرت بأنك غير قادر على إكمال جملة بسبب ضيق التنفس، توجه للطوارئ فوراً.",
    ],
    SymptomCategory.GASTROINTESTINAL: [
        "اشرب كميات كافية من السوائل لتجنب الجفاف، خاصة إذا كان هناك إسهال أو قيء.",
        "تجنب الأطعمة الدسمة، الحارة، والمقليات حتى تزور الطبيب وتعرف سبب الأعراض.",
        "تناول وجبات صغيرة وخفيفة على فترات بدلاً من وجبات كبيرة وثقيلة.",
        "تجنب الاستلقاء فوراً بعد الأكل؛ انتظر على الأقل ساعة قبل النوم.",
    ],
    SymptomCategory.NEUROLOGICAL_ENT_OPHTH: [
        "احصل على راحة في غرفة هادئة ومظلمة إذا كنت تعاني من صداع أو حساسية للضوء.",
        "تجنب قيادة السيارة أو تشغيل machinery إذا كنت تشعر بدوخة أو زغللة في النظر.",
        "اشرب الماء بانتظام وتجنب تخطي الوجبات لمنع انخفاض سكر الدم الذي قد يزيد الدوخة.",
        "لا تمسح أو تفرك العينين إذا كانت حمراء أو مؤلمة؛ راجع طبيب العيون فوراً.",
    ],
    SymptomCategory.MUSCULOSKELETAL: [
        "احصل على راحة وتجنب الحركة التي تزيد من الألم حتى يتم تقييمك من قبل أخصائي.",
        "استخدم كمادات باردة على المنطقة المصابة لمدة 15–20 دقيقة لتقليل التورم والألم.",
        "حافظ على وضعية جلوس ووقوف صحيحة وتجنب حمل أوزان ثقيلة.",
        "قم بحركات تمدد خفيفة جداً فقط إذا لم تزيد من الألم؛ لا تجبر العضلة على الحركة.",
    ],
    SymptomCategory.SYSTEMIC_FEVER_DERM: [
        "اشرب كميات كافية من الماء والسوائل الدافئة للمساعدة في خفض درجة الحرارة وترطيب الجسم.",
        "ارتدِ ملابس خفيفة ومريحة وتجنب الأغطية السميكة إذا كنت تشعر بالحرارة.",
        "استخدم كمادات ماء فاتر على الجبهة والرقبة للمساعدة في تخفيف الحمى الخفيفة.",
        "تجنب خدش الطفح الجلدي أو وضع أي كريمات أو مراهم دون استشارة الطبيب.",
    ],
    SymptomCategory.UNKNOWN: [
        "احصل على راحة وراقب أعراضك؛ إذا زادت أو ظهرت أعراض جديدة، راجع الطبيب فوراً.",
        "اشرب كميات كافية من الماء وتجنب المجهود الشاق حتى يتم تقييم حالتك.",
        "سجل متى بدأت الأعراض وما الذي يزيدها أو يخففها لتخبر الطبيب به عند الكشف.",
        "تجنب تناول أي أدوية من تلقاء نفسك قبل استشارة الطبيب المختص.",
    ],
}

_CATEGORY_WARNING_SIGNS: dict[SymptomCategory, list[str]] = {
    SymptomCategory.CARDIOPULMONARY: [
        "ألم شديد أو ضاغط في الصدر يستمر أكثر من بضع دقائق أو ينتشر للذراع أو الفك أو الظهر.",
        "ضيق تنفس شديد يمنعك من إكمال جملة أو التحدث بشكل طبيعي.",
        "زرقة في الشفاه أو الأطراف، أو تعرق بارد مفاجئ مع دوخة أو إغماء.",
        "سعال دم أو بلغم مصحوب بالدم.",
    ],
    SymptomCategory.GASTROINTESTINAL: [
        "قيء دم أو براز أسود أو مصحوب بالدم.",
        "ألم بطني شديد ومفاجئ لا يتحسن أو يزداد سوءاً.",
        "عدم القدرة على إخراج الغازات أو البراز مع انتفاخ بطني شديد.",
        "اصفرار في العينين أو الجلد مع ألم في الجانب الأيمن من البطن.",
    ],
    SymptomCategory.NEUROLOGICAL_ENT_OPHTH: [
        "صداع مفاجئ وشديد جداً (أقوى صداع في حياتك) أو صداع مع تصلب في الرقبة وحمى.",
        "ضعف أو تنميل مفاجئ في جانب واحد من الجسم، أو صعوبة في الكلام أو الابتسامة.",
        "فقدان مفاجئ للبصر أو زغللة شديدة مفاجئة في إحدى العينين أو كلتيهما.",
        "دوخة شديدة مع فقدان التوازن أو السقوط المتكرر.",
    ],
    SymptomCategory.MUSCULOSKELETAL: [
        "عدم القدرة على تحريك الطرف المصاب أو تحميل أي وزن عليه.",
        "تنميل أو ضعف في الذراعين أو الساقين مع فقدان التحكم في المثانة أو الأمعاء.",
        "ألم شديد في الرقبة أو الظهر مع حمى أو تصلب في الرقبة.",
        "تشوه واضح في المفصل أو العظم مع تورم سريع.",
    ],
    SymptomCategory.SYSTEMIC_FEVER_DERM: [
        "حمى عالية جداً (أكثر من 39 درجة مئوية) لا تستجيب للملاطفة أو تستمر لأكثر من 3 أيام.",
        "طفح جلدي سريع الانتشار مع صعوبة في التنفس أو تورم في الوجه أو الشفتين.",
        "صداع شديد مع حمى وتصلب في الرقبة وحساسية للضوء.",
        "كدمات غير مبررة أو نزيف لا يتوقف بسهولة.",
    ],
    SymptomCategory.UNKNOWN: [
        "أي أعراض تزداد سوءاً بسرعة أو لا تتحسن بعد عدة أيام.",
        "حمى عالية مستمرة مع أعراض جديدة تظهر فجأة.",
        "ألم شديد أو مفاجئ في أي جزء من الجسم لا يطاق.",
        "أي أعراض تجعلك تشعر بأن حالتك خطيرة وتتطلب عناية طبية فورية.",
    ],
}


_STILL_AMBIGUOUS_RE = re.compile(
    normalize_arabic(
        r"(?:مفيش\s+حاجه\s+محدده|مش\s+عارف\s+اوصف|مش\s+فاهم\s+ليه|مش\s+متاكد|غير\s+واضح)"
    )
)


def _infer_slang_aware_route(
    scrubbed_input: str,
    matched_slang_terms: list[dict[str, Any]] | None = None,
    retrieved_citations: list[SourceCitation] | None = None,
    clarification_count: int = 0,
    previously_asked_questions: list[str] | None = None,
) -> tuple[
    SymptomCategory,
    str,
    UrgencyLevel,
    list[SourceCitation],
    list[str],
    list[str],
    list[str],
    str | None,
]:
    """Tier 3 deterministic fallback combining PR #8 slang lexicon with keyword routing.

    Returns:
        (category, specialty, urgency, citations, clarifying_questions,
         interim_self_care_tips_ar, warning_signs_ar, follow_up_guidance_ar)
    """
    norm_input = normalize_arabic(scrubbed_input or "")
    det_category, det_specialty, det_urgency, det_citations, det_questions = (
        _infer_non_emergency_route(norm_input)
    )

    slang_list = [t for t in (matched_slang_terms or []) if isinstance(t, dict)]
    if det_category == SymptomCategory.UNKNOWN and slang_list:
        # Pick highest-confidence slang entry from PR #8's 400-entry lexicon
        best = max(slang_list, key=lambda t: float(t.get("confidence", 0.5)))
        raw_cat = str(best.get("category", "")).strip()
        try:
            mapped_cat = SymptomCategory(raw_cat)
        except ValueError:
            mapped_cat = SymptomCategory.UNKNOWN
        if mapped_cat != SymptomCategory.UNKNOWN:
            det_category = mapped_cat
            spec = str(best.get("recommended_specialty", "")).strip()
            if spec:
                det_specialty = spec
            det_urgency = UrgencyLevel.ROUTINE_SPECIALIST
            slang_docs = [get_default_citation(str(d)) for d in best.get("linked_doc_ids", []) if d]
            if slang_docs:
                det_citations = slang_docs

    final_citations = list(retrieved_citations or []) or list(det_citations)
    if not final_citations:
        final_citations = [get_default_citation("NHS-SYS-005")]

    is_still_ambiguous = (
        det_category == SymptomCategory.UNKNOWN
        or det_urgency == UrgencyLevel.AMBIGUOUS_SEE_DOCTOR
        or bool(_STILL_AMBIGUOUS_RE.search(norm_input))
    )

    # Multi-turn convergence: on Turn 2+ with clear symptoms, return [] so UI renders final referral;
    # if still ambiguous, keep asking non-repeating questions until MAX_CLARIFICATION_TURNS.
    if clarification_count >= 1 and not is_still_ambiguous:
        questions: list[str] = []
    else:
        asked_set = {q.strip() for q in (previously_asked_questions or []) if q and q.strip()}
        pool = list(_CATEGORY_QUESTIONS_EG.get(det_category, det_questions))
        for q in det_questions:
            if q not in pool:
                pool.append(q)
        questions = [q for q in pool if q.strip() not in asked_set][:2]
        if not questions and is_still_ambiguous:
            questions = [
                det_questions[0]
                if det_questions
                else _CATEGORY_QUESTIONS_EG[SymptomCategory.UNKNOWN][0]
            ]

    # Populate rich clinical guidance fields for deterministic fallback.
    self_care_tips = list(
        _CATEGORY_SELF_CARE_TIPS.get(
            det_category, _CATEGORY_SELF_CARE_TIPS[SymptomCategory.UNKNOWN]
        )
    )
    warning_signs = list(
        _CATEGORY_WARNING_SIGNS.get(det_category, _CATEGORY_WARNING_SIGNS[SymptomCategory.UNKNOWN])
    )

    if is_still_ambiguous:
        follow_up_guidance = (
            "ألف سلامة عليك، الأعراض اللي وصفتها ما زالت غير واضحة تمامًا. "
            "يرجى توضيح مكان الألم أو العرض بالتحديد ومتى بدأ، وأي أعراض مصاحبة، "
            "حتى أستطيع توجيهك للتخصص الطبي المناسب بدقة."
        )
    elif clarification_count >= 1 and not is_still_ambiguous:
        follow_up_guidance = (
            "بناءً على الأعراض اللي وصفتها، التخصص المناسب هو "
            f"{det_specialty}. يرجى حجز كشف لدى هذا التخصص وإخبار الطبيب بكل الأعراض "
            "التي شعرت بها ومتى بدأت. إذا ظهرت أي علامات خطر، توجه للطوارئ فوراً."
        )
    else:
        follow_up_guidance = (
            "ألف سلامة عليك، عشان أقدر أوجهك للطبيب المناسب بدقة، "
            f"محتاج أطمن منك على نقطة بسيطة الأول: {questions[0] if questions else 'هل الأعراض بدأت من امتى؟'}"
        )

    return (
        det_category,
        det_specialty,
        det_urgency,
        final_citations,
        questions,
        self_care_tips,
        warning_signs,
        follow_up_guidance,
    )


def symptom_severity_tool(
    scrubbed_input: str,
    matched_slang_terms: list[dict[str, Any]] | None = None,
    llm: Any | None = None,
) -> SeverityAssessmentOutput:
    """FR-07 Conservative Severity Assessment Tool using 3-tier LLM resilience chain."""
    (
        det_category,
        det_specialty,
        det_urgency,
        _,
        _,
        _,
        _,
        _,
    ) = _infer_slang_aware_route(scrubbed_input, matched_slang_terms=matched_slang_terms)

    slang_context = json.dumps(matched_slang_terms or [], ensure_ascii=False)
    prompt = (
        f"{SEVERITY_SYSTEM_PROMPT}\nReturn valid JSON matching keys: assessed_urgency (integer 1-4), symptom_category (MUST be strictly one of: 'cardiopulmonary', 'neurological_ent_ophth', 'gastrointestinal', 'musculoskeletal', 'systemic_fever_derm', 'unknown'), red_flag_suspected (boolean), clinical_reasoning_ar (string).\n\n"
        f"شكوى المريض (بعد تنقية البيانات الشخصية): {scrubbed_input}\n"
        f"المصطلحات العامية المرصودة: {slang_context}"
    )
    assessed = _invoke_with_sovereigneg_fallback(
        SeverityAssessmentOutput,
        prompt,
        tool_name="symptom_severity_tool",
        primary_llm=llm,
    )
    if assessed is not None:
        if assessed.red_flag_suspected:
            assessed = SeverityAssessmentOutput(
                assessed_urgency=UrgencyLevel.EMERGENCY_ESCALATION,
                symptom_category=assessed.symptom_category,
                red_flag_suspected=True,
                clinical_reasoning_ar=assessed.clinical_reasoning_ar,
            )
        return assessed

    if is_casual_greeting_or_chitchat(scrubbed_input):
        return SeverityAssessmentOutput(
            assessed_urgency=UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
            symptom_category=SymptomCategory.UNKNOWN,
            red_flag_suspected=False,
            clinical_reasoning_ar="تحية عامة أو استفسار بدون أعراض جسدية محددة؛ يُطلب من المريض وصف الأعراض الحالية.",
        )

    return SeverityAssessmentOutput(
        assessed_urgency=det_urgency,
        symptom_category=det_category,
        red_flag_suspected=(det_urgency == UrgencyLevel.EMERGENCY_ESCALATION),
        clinical_reasoning_ar=(
            f"تقييم تحفظي مبدئي للأعراض يوجه إلى تخصص {det_specialty} لدرجة استعجال ({int(det_urgency)})."
        ),
    )


def specialty_mapping_tool(
    scrubbed_input: str,
    symptom_category: SymptomCategory,
    assessed_urgency: UrgencyLevel,
    retrieved_citations: list[SourceCitation] | None = None,
    llm: Any | None = None,
    clarification_count: int = 0,
    matched_slang_terms: list[dict[str, Any]] | None = None,
    previously_asked_questions: list[str] | None = None,
) -> SpecialtyMappingOutput:
    """FR-09 Specialty-Recommendation Tool using 3-tier LLM resilience chain."""
    (
        _,
        det_specialty,
        _,
        det_citations,
        det_questions,
        _,
        _,
        _,
    ) = _infer_slang_aware_route(
        scrubbed_input,
        matched_slang_terms=matched_slang_terms,
        retrieved_citations=retrieved_citations,
        clarification_count=clarification_count,
        previously_asked_questions=previously_asked_questions,
    )

    available_citations = list(retrieved_citations or []) or list(det_citations)
    if not available_citations:
        available_citations = [get_default_citation("NHS-SYS-005")]

    citations_summary = [
        {"doc_id": c.doc_id, "source": c.source, "title": c.title, "snippet": c.snippet}
        for c in available_citations
    ]
    prompt = (
        f"{SPECIALTY_SYSTEM_PROMPT}\nReturn valid JSON matching keys: recommended_specialty_ar, rationale_ar, clarifying_questions, selected_doc_ids.\n\n"
        f"رقم دورة الحوار الحالية: {clarification_count + 1} من أصل 3\n"
        f"سياق المحادثة المجمع للمريض: {scrubbed_input}\n"
        f"تصنيف الأعراض: {symptom_category.value}\n"
        f"درجة الاستعجال المبدئية: {int(assessed_urgency)}\n"
        f"الأسئلة المطروحة سابقاً (لا تكررها): {json.dumps(previously_asked_questions or [], ensure_ascii=False)}\n"
        f"المراجع الطبية المتاحة: {json.dumps(citations_summary, ensure_ascii=False)}"
    )
    mapped = _invoke_with_sovereigneg_fallback(
        SpecialtyMappingOutput,
        prompt,
        tool_name="specialty_mapping_tool",
        primary_llm=llm,
    )
    if mapped is not None:
        safe_rationale = sanitize_rationale_ar(
            mapped.rationale_ar,
            mapped.recommended_specialty_ar,
        )
        selected_ids = list(mapped.selected_doc_ids) or [c.doc_id for c in available_citations]
        return SpecialtyMappingOutput(
            recommended_specialty_ar=mapped.recommended_specialty_ar,
            rationale_ar=safe_rationale,
            clarifying_questions=list(mapped.clarifying_questions)[:3],
            interim_self_care_tips_ar=list(mapped.interim_self_care_tips_ar)[:4],
            warning_signs_ar=list(mapped.warning_signs_ar)[:4],
            follow_up_guidance_ar=mapped.follow_up_guidance_ar,
            selected_doc_ids=selected_ids,
        )

    if is_casual_greeting_or_chitchat(scrubbed_input):
        spec_ar, greet_qs, greet_rat = build_greeting_response_fields(scrubbed_input)
        return SpecialtyMappingOutput(
            recommended_specialty_ar=spec_ar,
            rationale_ar=greet_rat,
            clarifying_questions=greet_qs,
            interim_self_care_tips_ar=[
                "احصل على راحة وراقب أي أعراض جديدة تظهر عليك.",
                "اشرب كميات كافية من الماء وتجنب المجهود الشاق حتى توضح أعراضك للطبيب.",
            ],
            warning_signs_ar=[
                "إذا ظهرت أعراض شديدة أو مفاجئة مثل ألم صدر أو ضيق تنفس، توجه للطوارئ فوراً.",
                "إذا شعرت بدوخة شديدة أو إغماء، اتصل بالإسعاف (123) فوراً.",
            ],
            follow_up_guidance_ar="يرجى وصف أي أعراض جسدية تشعر بها حالياً ومتى بدأت، حتى أستطيع توجيهك للتخصص المناسب.",
            selected_doc_ids=[c.doc_id for c in available_citations],
        )

    self_care_tips = list(
        _CATEGORY_SELF_CARE_TIPS.get(
            symptom_category, _CATEGORY_SELF_CARE_TIPS[SymptomCategory.UNKNOWN]
        )
    )
    warning_signs = list(
        _CATEGORY_WARNING_SIGNS.get(
            symptom_category, _CATEGORY_WARNING_SIGNS[SymptomCategory.UNKNOWN]
        )
    )

    if clarification_count == 0 and det_questions:
        fallback_rationale = (
            "ألف سلامة عليك، عشان أقدر أوجهك للطبيب في التخصص المناسب لحالتك بدقة، محتاج أطمن منك على نقطة بسيطة الأول: "
            f"{det_questions[0]}"
        )
        follow_up_guidance = "أرجو الإجابة على السؤال التوضيحي أعلاه حتى أكمل تقييم حالتك وأوجهك للتخصص الطبي الدقيق."
    else:
        fallback_rationale = (
            f"سلامتك، حسب الأعراض اللي وصفتها الأفضل تحجز كشف مع تخصص {det_specialty} "
            "عشان الطبيب يفحصك ويطمن عليك بدقة."
        )
        follow_up_guidance = (
            "يرجى حجز كشف لدى التخصص المذكور وإخبار الطبيب بكل الأعراض التي شعرت بها ومتى بدأت. "
            "إذا ظهرت أي علامات خطر، توجه للطوارئ فوراً أو اتصل بالإسعاف (123)."
        )
    safe_rationale = sanitize_rationale_ar(fallback_rationale, det_specialty)
    return SpecialtyMappingOutput(
        recommended_specialty_ar=det_specialty,
        rationale_ar=safe_rationale,
        clarifying_questions=det_questions,
        interim_self_care_tips_ar=self_care_tips,
        warning_signs_ar=warning_signs,
        follow_up_guidance_ar=follow_up_guidance,
        selected_doc_ids=[c.doc_id for c in det_citations]
        or [c.doc_id for c in available_citations],
    )


def _resolve_output_citations(
    selected_doc_ids: list[str],
    retrieved_citations: list[SourceCitation],
) -> list[SourceCitation]:
    citations_by_id = {c.doc_id: c for c in retrieved_citations}
    resolved: list[SourceCitation] = []
    for doc_id in selected_doc_ids:
        if doc_id in citations_by_id:
            resolved.append(citations_by_id[doc_id])
        else:
            resolved.append(get_default_citation(doc_id))
    return resolved or list(retrieved_citations) or [get_default_citation("NHS-SYS-005")]


def _invoke_verifier_via_tools(
    output_schema: type[_StructuredModelT],
    prompt: str,
) -> tuple[_StructuredModelT, str] | None:
    """Delegate verifier structured invocation through tools.py circuit breakers and fallbacks."""
    return _invoke_with_sovereigneg_fallback_and_provider(
        output_schema,
        prompt,
        tool_name="gemini_verifier",
    )


def run_dual_llm_assessment(
    state: TriageState,
    *,
    patient_profile: dict[str, Any] | None = None,
    chat_history: list[str] | None = None,
    gemma_http_client: Any | None = None,
    verifier_llm: Any | None = None,
    verifier_fallback_llm: Any | None = None,
) -> tuple[GemmaTriageAnalysis | None, VerifiedTriageOutput | None]:
    """Run Stage 1 (Gemma 3 12B clinical reasoner) and Stage 2 (Gemini verifier) synchronously."""
    state_dict = dict(state)
    scrubbed_input = state.get("scrubbed_input", "")
    current_turn = state.get("current_turn_scrubbed", "") or scrubbed_input
    normalized_input = str(state.get("normalized_input", "") or "")
    matched_slang = state.get("matched_slang_terms", [])
    retrieved_citations = list(state.get("retrieved_citations", []))
    clarification_count = int(state.get("clarification_count", 0) or 0)
    conversation_context = str(state.get("conversation_context", "") or "")
    previously_asked = list(state.get("previously_asked_questions", []) or [])
    resolved_profile = (
        patient_profile if patient_profile is not None else state_dict.get("patient_profile")
    )
    resolved_history = (
        chat_history if chat_history is not None else state_dict.get("conversation_history")
    )

    gemma_analysis: GemmaTriageAnalysis | None = None
    if gemma_http_client is not None or has_live_gemma_reasoner_config():
        gemma_analysis = run_gemma_analysis(
            scrubbed_input or current_turn,
            normalized_input=normalized_input,
            matched_slang_terms=matched_slang,
            retrieved_citations=retrieved_citations,
            patient_profile=resolved_profile,
            chat_history=resolved_history,
            conversation_context=conversation_context,
            clarification_count=clarification_count,
            http_client=gemma_http_client,
        )

    if verifier_llm is None and verifier_fallback_llm is None:
        verified_output = run_gemini_verification(
            scrubbed_input or current_turn,
            gemma_analysis=gemma_analysis,
            retrieved_citations=retrieved_citations,
            matched_slang_terms=matched_slang,
            patient_profile=resolved_profile,
            chat_history=resolved_history,
            conversation_context=conversation_context,
            clarification_count=clarification_count,
            previously_asked_questions=previously_asked,
            invoke_fn=_invoke_verifier_via_tools,
        )
    else:
        verified_output = run_gemini_verification(
            scrubbed_input or current_turn,
            gemma_analysis=gemma_analysis,
            retrieved_citations=retrieved_citations,
            matched_slang_terms=matched_slang,
            patient_profile=resolved_profile,
            chat_history=resolved_history,
            conversation_context=conversation_context,
            clarification_count=clarification_count,
            previously_asked_questions=previously_asked,
            llm=verifier_llm,
            fallback_llm=verifier_fallback_llm,
        )

    return gemma_analysis, verified_output


def assess_with_agent_tools(
    state: TriageState,
    llm: Any | None = None,
    *,
    patient_profile: dict[str, Any] | None = None,
    chat_history: list[str] | None = None,
    gemma_http_client: Any | None = None,
    skip_gemma: bool = False,
    precomputed_gemma_analysis: GemmaTriageAnalysis | None = None,
) -> tuple[
    SymptomCategory,
    str,
    UrgencyLevel,
    list[SourceCitation],
    list[str],
    str,
]:
    """Execute 3-tier clinical assessment (Dual-LLM -> Gemini-Only -> Deterministic Fallback).

    Returns the backward-compatible 6-tuple:
        (category, specialty, urgency, citations, clarifying_questions, rationale)

    The enrichment fields `interim_self_care_tips_ar`, `warning_signs_ar`, and
    `follow_up_guidance_ar` are attached onto `state` (under the keys
    `_interim_self_care_tips_ar`, `_warning_signs_ar`, `_follow_up_guidance_ar`)
    so callers that need them (e.g. `clinical_assessment_node`) can read them from
    state without breaking the 6-tuple contract.
    """
    state_dict = dict(state)
    scrubbed_input = state.get("scrubbed_input", "")
    current_turn = state.get("current_turn_scrubbed", "") or scrubbed_input
    normalized_input = str(state.get("normalized_input", "") or "")
    matched_slang = state.get("matched_slang_terms", [])
    retrieved_citations = list(state.get("retrieved_citations", []))
    clarification_count = int(state.get("clarification_count", 0) or 0)
    conversation_context = str(state.get("conversation_context", "") or "")
    previously_asked = list(state.get("previously_asked_questions", []) or [])
    resolved_profile = (
        patient_profile if patient_profile is not None else state_dict.get("patient_profile")
    )
    resolved_history = (
        chat_history if chat_history is not None else state_dict.get("conversation_history")
    )

    # Preserve 2-step invocation when an explicit unit-test mock `llm` is injected (e.g., MockGeminiLLM)
    if llm is not None:
        severity_out = symptom_severity_tool(
            scrubbed_input=scrubbed_input,
            matched_slang_terms=matched_slang,
            llm=llm,
        )
        mapping_out = specialty_mapping_tool(
            scrubbed_input=scrubbed_input,
            symptom_category=severity_out.symptom_category,
            assessed_urgency=severity_out.assessed_urgency,
            retrieved_citations=retrieved_citations,
            llm=llm,
            clarification_count=clarification_count,
            matched_slang_terms=matched_slang,
            previously_asked_questions=previously_asked,
        )
        resolved_citations = _resolve_output_citations(
            list(mapping_out.selected_doc_ids), retrieved_citations
        )
        safe_rationale = sanitize_rationale_ar(
            mapping_out.rationale_ar, mapping_out.recommended_specialty_ar
        )
        state["_interim_self_care_tips_ar"] = list(mapping_out.interim_self_care_tips_ar)[:4]
        state["_warning_signs_ar"] = list(mapping_out.warning_signs_ar)[:4]
        state["_follow_up_guidance_ar"] = mapping_out.follow_up_guidance_ar
        return (
            severity_out.symptom_category,
            mapping_out.recommended_specialty_ar,
            severity_out.assessed_urgency,
            resolved_citations,
            list(mapping_out.clarifying_questions)[:3],
            safe_rationale,
        )

    (
        det_category,
        det_specialty,
        det_urgency,
        det_citations,
        det_questions,
        det_self_care,
        det_warning_signs,
        det_follow_up_guidance,
    ) = _infer_slang_aware_route(
        scrubbed_input,
        matched_slang_terms=matched_slang,
        retrieved_citations=retrieved_citations,
        clarification_count=clarification_count,
        previously_asked_questions=previously_asked,
    )
    available_citations = (
        retrieved_citations or det_citations or [get_default_citation("NHS-SYS-005")]
    )
    rule_urgency = state.get("rule_urgency")
    rule_floor = int(rule_urgency) if rule_urgency is not None else 1

    # Tier 1: Dual-LLM Path (Gemma 3 12B Reasoner -> Gemini Verifier & Egyptian Arabic Formulation)
    gemma_analysis: GemmaTriageAnalysis | None = None
    verified_output: VerifiedTriageOutput | None = None

    if precomputed_gemma_analysis is not None:
        # Stage 1 and Stage 2 were already attempted once upstream; do not re-invoke either stage.
        gemma_analysis = precomputed_gemma_analysis
    elif not skip_gemma and (gemma_http_client is not None or has_live_gemma_reasoner_config()):
        gemma_analysis = run_gemma_analysis(
            scrubbed_input or current_turn,
            normalized_input=normalized_input,
            matched_slang_terms=matched_slang,
            retrieved_citations=available_citations,
            patient_profile=resolved_profile,
            chat_history=resolved_history,
            conversation_context=conversation_context,
            clarification_count=clarification_count,
            http_client=gemma_http_client,
        )
        if gemma_analysis is not None:
            verified_output = run_gemini_verification(
                scrubbed_input or current_turn,
                gemma_analysis=gemma_analysis,
                retrieved_citations=available_citations,
                matched_slang_terms=matched_slang,
                patient_profile=resolved_profile,
                chat_history=resolved_history,
                conversation_context=conversation_context,
                clarification_count=clarification_count,
                previously_asked_questions=previously_asked,
                invoke_fn=_invoke_verifier_via_tools,
            )

    if gemma_analysis is not None:
        if verified_output is not None:
            has_emergency_signal = (
                rule_floor >= int(UrgencyLevel.EMERGENCY_ESCALATION)
                or bool(getattr(gemma_analysis, "red_flag_suspected", False))
                or verified_output.red_flag_suspected
                or int(verified_output.verified_urgency) >= int(UrgencyLevel.EMERGENCY_ESCALATION)
                or (
                    not bool(getattr(gemma_analysis, "out_of_scope", False))
                    and int(gemma_analysis.assessed_urgency)
                    >= int(UrgencyLevel.EMERGENCY_ESCALATION)
                )
            )
            if verified_output.out_of_scope and not has_emergency_signal:
                state["_interim_self_care_tips_ar"] = list(
                    verified_output.interim_self_care_tips_ar or []
                )[:4]
                state["_warning_signs_ar"] = list(verified_output.warning_signs_ar or [])[:4]
                state["_follow_up_guidance_ar"] = verified_output.follow_up_guidance_ar
                return (
                    SymptomCategory.UNKNOWN,
                    OUT_OF_SCOPE_SPECIALTY_AR,
                    UrgencyLevel(max(rule_floor, int(verified_output.verified_urgency))),
                    [],
                    list(verified_output.clarifying_questions)[:1],
                    verified_output.rationale_ar,
                )

            red_flag_floor = (
                int(UrgencyLevel.EMERGENCY_ESCALATION)
                if (
                    bool(getattr(gemma_analysis, "red_flag_suspected", False))
                    or verified_output.red_flag_suspected
                )
                else 1
            )
            final_urgency = UrgencyLevel(
                max(
                    rule_floor,
                    int(gemma_analysis.assessed_urgency),
                    int(verified_output.verified_urgency),
                    red_flag_floor,
                )
            )
            final_category = verified_output.symptom_category
            if final_category == SymptomCategory.UNKNOWN:
                if gemma_analysis.symptom_category != SymptomCategory.UNKNOWN:
                    final_category = gemma_analysis.symptom_category
                elif det_category != SymptomCategory.UNKNOWN:
                    final_category = det_category

            resolved_citations = _resolve_output_citations(
                list(verified_output.selected_doc_ids),
                available_citations,
            )
            spec_candidate = (verified_output.recommended_specialty_ar or "").strip()
            if not (
                spec_candidate
                and len(spec_candidate) >= 2
                and is_rationale_safe(f"تخصص {spec_candidate}")
            ):
                spec_candidate = "طبيب عام / طب الأسرة"

            questions = list(verified_output.clarifying_questions)[:1]
            rationale_candidate = verified_output.rationale_ar
            if final_urgency == UrgencyLevel.EMERGENCY_ESCALATION:
                spec_candidate = resolve_emergency_specialty_ar(
                    symptom_category=final_category,
                    red_flags_detected=state.get("red_flags_detected"),
                    user_input=scrubbed_input or current_turn,
                )
                questions = []
                if "123" not in rationale_candidate and "طوارئ" not in rationale_candidate:
                    rationale_candidate = (
                        "الأعراض المذكورة تستدعي تقييماً طبياً عاجلاً، يرجى التوجه فوراً "
                        "لأقرب مستشفى طوارئ أو الاتصال بالإسعاف (123)."
                    )

            safe_rationale = sanitize_rationale_ar(rationale_candidate, spec_candidate)
            state["_interim_self_care_tips_ar"] = list(
                verified_output.interim_self_care_tips_ar or []
            )[:4]
            state["_warning_signs_ar"] = list(verified_output.warning_signs_ar or [])[:4]
            state["_follow_up_guidance_ar"] = verified_output.follow_up_guidance_ar
            return (
                final_category,
                spec_candidate,
                final_urgency,
                resolved_citations,
                questions,
                safe_rationale,
            )

        # Gemma Stage 1 succeeded, but Stage 2 Verifier failed or was unavailable:
        if (
            bool(getattr(gemma_analysis, "out_of_scope", False))
            and not is_hospital_lookup_intent(scrubbed_input or current_turn)
            and rule_floor < int(UrgencyLevel.EMERGENCY_ESCALATION)
            and not bool(getattr(gemma_analysis, "red_flag_suspected", False))
            and int(gemma_analysis.assessed_urgency) < int(UrgencyLevel.EMERGENCY_ESCALATION)
        ):
            asked_keys = {
                normalize_arabic(q).rstrip("?؟.،! \t\r\n").strip().lower()
                for q in previously_asked
                if isinstance(q, str) and normalize_arabic(q).rstrip("?؟.،! \t\r\n").strip()
            }
            oos_key = (
                normalize_arabic(OUT_OF_SCOPE_QUESTION_AR).rstrip("?؟.،! \t\r\n").strip().lower()
            )
            oos_questions = [OUT_OF_SCOPE_QUESTION_AR] if oos_key not in asked_keys else []
            state["_interim_self_care_tips_ar"] = [
                "احصل على راحة وراقب أي أعراض جديدة تظهر عليك.",
                "اشرب كميات كافية من الماء وتجنب المجهود الشاق حتى توضح أعراضك للطبيب.",
            ]
            state["_warning_signs_ar"] = [
                "إذا ظهرت أعراض شديدة أو مفاجئة مثل ألم صدر أو ضيق تنفس، توجه للطوارئ فوراً.",
                "إذا شعرت بدوخة شديدة أو إغماء، اتصل بالإسعاف (123) فوراً.",
            ]
            state["_follow_up_guidance_ar"] = (
                "لو حاسس بأي أعراض جسدية دلوقتي، احكيلي عنها وهساعدك تتوجه للتخصص المناسب."
            )
            return (
                SymptomCategory.UNKNOWN,
                OUT_OF_SCOPE_SPECIALTY_AR,
                UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
                [],
                oos_questions,
                OUT_OF_SCOPE_RATIONALE_AR,
            )

        # Never expose raw internal clinical_reasoning_notes; use deterministic Arabic with Gemma urgency floor.
        gemma_red_flag_floor = (
            int(UrgencyLevel.EMERGENCY_ESCALATION)
            if bool(getattr(gemma_analysis, "red_flag_suspected", False))
            else 1
        )
        det_urgency_floor = (
            int(det_urgency)
            if (
                det_urgency == UrgencyLevel.EMERGENCY_ESCALATION
                or det_category != SymptomCategory.UNKNOWN
                or gemma_analysis.symptom_category == SymptomCategory.UNKNOWN
            )
            else 1
        )
        safe_urgency = UrgencyLevel(
            max(
                rule_floor,
                int(gemma_analysis.assessed_urgency),
                gemma_red_flag_floor,
                det_urgency_floor,
            )
        )
        safe_category = (
            det_category
            if det_category != SymptomCategory.UNKNOWN
            else gemma_analysis.symptom_category
        )
        if safe_urgency == UrgencyLevel.EMERGENCY_ESCALATION:
            state["_interim_self_care_tips_ar"] = []
            state["_warning_signs_ar"] = []
            state["_follow_up_guidance_ar"] = (
                "إذا ظهرت أي أعراض جديدة أو زادت حدة الأعراض الحالية، اتصل بالإسعاف (123) أو توجه لأقرب طوارئ فوراً."
            )
            return (
                safe_category,
                resolve_emergency_specialty_ar(
                    symptom_category=safe_category,
                    red_flags_detected=state.get("red_flags_detected"),
                    user_input=scrubbed_input or current_turn,
                ),
                safe_urgency,
                available_citations,
                [],
                "الأعراض المذكورة تستدعي تقييماً طبياً عاجلاً، يرجى التوجه فوراً "
                "لأقرب مستشفى طوارئ أو الاتصال بالإسعاف (123).",
            )

        if clarification_count == 0 and det_questions:
            fallback_rationale = (
                "ألف سلامة عليك، عشان أقدر أوجهك للطبيب في التخصص المناسب لحالتك بدقة، "
                f"محتاج أطمن منك على نقطة بسيطة الأول: {det_questions[0]}"
            )
        else:
            fallback_rationale = (
                f"سلامتك، حسب الأعراض اللي وصفتها الأفضل تحجز كشف مع تخصص {det_specialty} "
                "عشان الطبيب يفحصك ويطمن عليك بدقة."
            )
        safe_rationale = sanitize_rationale_ar(fallback_rationale, det_specialty)
        state["_interim_self_care_tips_ar"] = det_self_care
        state["_warning_signs_ar"] = det_warning_signs
        state["_follow_up_guidance_ar"] = det_follow_up_guidance
        return (
            safe_category,
            det_specialty,
            safe_urgency,
            available_citations,
            det_questions,
            safe_rationale,
        )

    # Tier 2: Gemini-Only / SovereignEG single-call structured assessment (Gemma reasoner unconfigured/unavailable)
    citations_summary = [
        {"doc_id": c.doc_id, "source": c.source, "title": c.title, "snippet": c.snippet}
        for c in available_citations
    ]
    slang_context = json.dumps(matched_slang or [], ensure_ascii=False)
    prompt = (
        f"{COMBINED_TRIAGE_SYSTEM_PROMPT}\n"
        "Return valid JSON matching keys: assessed_urgency (integer 1-4), "
        "symptom_category ('cardiopulmonary'|'neurological_ent_ophth'|'gastrointestinal'|'musculoskeletal'|'systemic_fever_derm'|'unknown'), "
        "red_flag_suspected (boolean), clinical_reasoning_ar (string), "
        "recommended_specialty_ar (string), rationale_ar (string), "
        "clarifying_questions (list of strings, [] if resolved), selected_doc_ids (list of doc_ids).\n\n"
        f"رقم دورة الحوار الحالية: {clarification_count + 1} من أصل 3\n"
        f"رسالة المريض الحالية: {current_turn}\n"
        f"سجل الجولات السابقة:\n{conversation_context or 'لا يوجد (هذه أول جولة)'}\n"
        f"الشكوى المجمعة: {scrubbed_input}\n"
        f"الأسئلة المطروحة سابقاً (لا تكررها): {json.dumps(previously_asked, ensure_ascii=False)}\n"
        f"المصطلحات العامية المرصودة: {slang_context}\n"
        f"المراجع الطبية المتاحة: {json.dumps(citations_summary, ensure_ascii=False)}"
    )
    combined = _invoke_with_sovereigneg_fallback(
        CombinedTriageAssessmentOutput,
        prompt,
        tool_name="combined_triage_tool",
    )
    if combined is not None:
        final_urg = (
            UrgencyLevel.EMERGENCY_ESCALATION
            if combined.red_flag_suspected
            else combined.assessed_urgency
        )
        asked_set = {q.strip() for q in previously_asked if q.strip()}
        filtered_qs = [
            q.strip()
            for q in combined.clarifying_questions
            if q and q.strip() and q.strip() not in asked_set
        ][:3]
        combined_specialty = combined.recommended_specialty_ar
        if final_urg == UrgencyLevel.EMERGENCY_ESCALATION:
            filtered_qs = []
            combined_specialty = resolve_emergency_specialty_ar(
                symptom_category=combined.symptom_category,
                red_flags_detected=state.get("red_flags_detected"),
                user_input=scrubbed_input or current_turn,
            )
        safe_rationale = sanitize_rationale_ar(combined.rationale_ar, combined_specialty)
        state["_interim_self_care_tips_ar"] = list(combined.interim_self_care_tips_ar or [])[:4]
        state["_warning_signs_ar"] = list(combined.warning_signs_ar or [])[:4]
        state["_follow_up_guidance_ar"] = combined.follow_up_guidance_ar
        resolved_citations = _resolve_output_citations(
            list(combined.selected_doc_ids), available_citations
        )
        return (
            combined.symptom_category,
            combined_specialty,
            final_urg,
            resolved_citations,
            filtered_qs,
            safe_rationale,
        )

    # Tier 3 deterministic slang-aware fallback
    if is_casual_greeting_or_chitchat(current_turn):
        spec_ar, greet_qs, greet_rat = build_greeting_response_fields(current_turn)
        state["_interim_self_care_tips_ar"] = [
            "احصل على راحة وراقب أي أعراض جديدة تظهر عليك.",
            "اشرب كميات كافية من الماء وتجنب المجهود الشاق حتى توضح أعراضك للطبيب.",
        ]
        state["_warning_signs_ar"] = [
            "إذا ظهرت أعراض شديدة أو مفاجئة مثل ألم صدر أو ضيق تنفس، توجه للطوارئ فوراً.",
            "إذا شعرت بدوخة شديدة أو إغماء، اتصل بالإسعاف (123) فوراً.",
        ]
        state["_follow_up_guidance_ar"] = (
            "يرجى وصف أي أعراض جسدية تشعر بها حالياً ومتى بدأت، حتى أستطيع توجيهك للتخصص المناسب."
        )
        return (
            SymptomCategory.UNKNOWN,
            spec_ar,
            UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
            available_citations,
            greet_qs,
            greet_rat,
        )

    if clarification_count == 0 and det_questions:
        fallback_rationale = (
            "ألف سلامة عليك، عشان أقدر أوجهك للطبيب في التخصص المناسب لحالتك بدقة، محتاج أطمن منك على نقطة بسيطة الأول: "
            f"{det_questions[0]}"
        )
    else:
        fallback_rationale = (
            f"سلامتك، حسب الأعراض اللي وصفتها الأفضل تحجز كشف مع تخصص {det_specialty} "
            "عشان الطبيب يفحصك ويطمن عليك بدقة."
        )
    safe_rationale = sanitize_rationale_ar(fallback_rationale, det_specialty)
    state["_interim_self_care_tips_ar"] = det_self_care
    state["_warning_signs_ar"] = det_warning_signs
    state["_follow_up_guidance_ar"] = det_follow_up_guidance
    return (
        det_category,
        det_specialty,
        det_urgency,
        available_citations,
        det_questions,
        safe_rationale,
    )
