"""AI-Powered Structured Doctor Pre-Visit Summary Module for ShefaGuide AI (#15).

Generates a structured, Zero-PHI clinical summary (`chief_complaint`, `duration`,
`associated_symptoms`, `excluded_signs`, `recommended_specialty`) from a patient's
multi-turn conversation history and optional profile context, using Gemini structured
output (with LangSmith tracing when enabled) and an intelligent deterministic clinical
extractor fallback.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import re
from collections.abc import Sequence
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from app.agent.session_store import TURN_SEPARATOR, session_store
from app.core.config import _is_configured_secret, configure_langsmith, settings
from app.safety.pii_scrubber import REDACTED_TOKEN, contains_pii, scrub_pii
from app.safety.red_flags import evaluate_red_flags, normalize_arabic
from app.schemas.triage import (
    FORBIDDEN_DIAGNOSIS_PATTERNS,
    FORBIDDEN_MEDICATION_PATTERNS,
    UrgencyLevel,
)
from app.services.triage_service import _infer_non_emergency_route

logger = logging.getLogger("shefaguide.agent.summary")

_PII_PROFILE_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "full_name",
        "patient_name",
        "first_name",
        "last_name",
        "phone",
        "mobile",
        "telephone",
        "national_id",
        "ssn",
        "email",
        "address",
    }
)

_DURATION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:من|بقال[هىيا]?|منذ)\s+الصبح(?:\s+النهارده)?"), "منذ الصباح"),
    (re.compile(r"(?:من|بقال[هىيا]?|منذ)\s+(?:امبارح|إمبارح|البارحة|أمس)"), "منذ الأمس"),
    (re.compile(r"(?:من|بقال[هىيا]?|منذ)\s+شوية"), "منذ فترة وجيزة"),
    (re.compile(r"(?:فجأة|مره\s+واحدة|مرة\s+واحدة)"), "بدء مفاجئ"),
    (
        re.compile(
            r"(?:من|بقال[هىيا]?|منذ)\s+"
            r"(\d+\s*(?:دقيقة|دقائق|ساعة|ساعات|يوم|أيام|ايام|أسبوع|اسبوع|أسابيع|اسابيع|شهر|شهور|أشهر|سنة|سنين|سنوات)|"
            r"ساعتين|يومين|أسبوعين|اسبوعين|شهرين|سنتين|"
            r"(?:ساعة|يوم|أسبوع|اسبوع|شهر|سنة)\s*(?:كامل|تقريباً|تقريبا)?|"
            r"(?:ثلاث|تلات|أربع|اربع|خمس|ست|سبع|عشر)\s*(?:ساعات|أيام|ايام|أسابيع|شهور))"
        ),
        "منذ {match}",
    ),
)

_NEGATION_CLAUSE_PATTERN = re.compile(
    r"(?:مفيش|مافيش|ما\s+فيش|مش\s+عندي|معنديش|ماعنديش|بدون|لا\s+يوجد|لا\s+أعاني\s+من|مفيهاش)\s+"
    r"([^،.\n|؛]+)"
)

_FILLER_PREFIX_PATTERN = re.compile(
    r"^(?:لو\s+سمحت|بعد\s+اذنك|بعد\s+إذنك|يا\s+دكتور|دكتور|أنا|انا|"
    r"عندي|حاسس\s+بـ?|حاسس|بشتكي\s+من|أعاني\s+من|المريض\s+عنده|العيان\s+عنده)\s+"
)

DOCTOR_SUMMARY_SYSTEM_PROMPT: str = (
    "أنت مساعد سريري متخصص في تلخيص محادثات الفرز الطبي المبدئي للأطباء في مصر (Zero-PHI).\n"
    "المطلوب توليد ملخص طبي منظم وموجز للطبيب المعالج باللغة العربية الفصحى الطبية الواضحة، "
    "بدلاً من نسخ رسائل المريض حرفياً.\n"
    "يجب استخراج العناصر التالية بدقة:\n"
    "1. chief_complaint: الشكوى الرئيسية بصياغة طبية مختصرة وواضحة.\n"
    "2. duration: المدة الزمنية للأعراض كما وردت في المحادثة (أو 'غير محددة في المحادثة').\n"
    "3. associated_symptoms: قائمة بالأعراض المصاحبة المذكورة فقط (بدون اختلاق أعراض).\n"
    "4. excluded_signs: قائمة بالعلامات التحذيرية أو الأعراض التي نفاها المريض أو استُبعدت.\n"
    "5. recommended_specialty: التخصص الطبي الموصى به.\n"
    "6. clinical_summary_ar: فقرة سريرية موجزة ومنظمة تجمع الصورة الإكلينيكية للطبيب.\n"
    "قواعد صارمة:\n"
    "- يُمنع ذكر أي بيانات شخصية (أسماء، أرقام هواتف، أرقام قومية).\n"
    "- يُمنع إصدار تشخيص مرضي نهائي أو ذكر أسماء أدوية أو جرعات."
)


class _LLMDoctorSummary(BaseModel):
    """Structured output schema used with Gemini `.with_structured_output()`."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    chief_complaint: str = Field(..., min_length=2)
    duration: str = Field(default="غير محددة في المحادثة", min_length=2)
    associated_symptoms: list[str] = Field(default_factory=list)
    excluded_signs: list[str] = Field(default_factory=list)
    recommended_specialty: str = Field(..., min_length=2)
    clinical_summary_ar: str = Field(..., min_length=5)


class DoctorSummary(BaseModel):
    """Validated Zero-PHI structured clinical summary for the Doctor Pre-Visit Pass."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    chief_complaint: str = Field(..., min_length=2, description="الشكوى الرئيسية")
    duration: str = Field(..., min_length=2, description="المدة الزمنية للأعراض")
    associated_symptoms: list[str] = Field(
        default_factory=list, description="الأعراض المصاحبة"
    )
    excluded_signs: list[str] = Field(
        default_factory=list, description="العلامات التحذيرية المستبعدة / المنفية"
    )
    recommended_specialty: str = Field(..., min_length=2, description="التخصص الطبي الموصى به")
    urgency_level: int | None = Field(
        default=None, ge=1, le=4, description="درجة الاستعجال السريري (1 إلى 4)"
    )
    clinical_summary_ar: str = Field(..., min_length=5, description="ملخص سريري منظم للطبيب")
    source: Literal["llm", "deterministic_fallback"] = Field(
        default="deterministic_fallback",
        description="Whether summary was produced by Gemini LLM or deterministic extractor.",
    )
    zero_phi_verified: bool = Field(
        default=True,
        description="True once output has been verified free of detectable PII/PHI.",
    )


class DoctorSummaryRequest(BaseModel):
    """API request payload for generating a structured AI doctor pass summary."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    session_id: str | None = Field(default=None, description="Optional session ID for context lookup.")
    chat_history: list[Any] | str = Field(
        default_factory=list,
        description="Conversation turns (strings or {role, text/content} objects).",
    )
    patient_profile: dict[str, Any] | None = Field(
        default=None,
        description="Optional Zero-PHI patient profile metadata (age_group, gender, chronic_conditions, etc.).",
    )


def _scrub_safe_text(text: str) -> str:
    """Scrub PII/PHI with defense-in-depth double pass."""
    cleaned = scrub_pii((text or "").strip())
    if contains_pii(cleaned):
        cleaned = scrub_pii(cleaned)
    if contains_pii(cleaned):
        return REDACTED_TOKEN
    return cleaned


def _is_ethically_safe_text(text: str) -> bool:
    """Verify text does not violate diagnosis or medication prohibitions."""
    if not text or not text.strip():
        return False
    for pattern in FORBIDDEN_DIAGNOSIS_PATTERNS:
        if pattern.search(text):
            return False
    for pattern in FORBIDDEN_MEDICATION_PATTERNS:
        if pattern.search(text):
            return False
    return True


def _sanitize_profile(patient_profile: Any) -> dict[str, Any]:
    """Normalize and PII-scrub patient_profile, dropping explicit identifying fields."""
    if patient_profile is None:
        return {}
    if isinstance(patient_profile, BaseModel):
        raw_dict = patient_profile.model_dump(mode="python")
    elif isinstance(patient_profile, dict):
        raw_dict = dict(patient_profile)
    else:
        return {}

    sanitized: dict[str, Any] = {}
    for key, value in raw_dict.items():
        key_str = str(key).strip()
        if key_str.lower() in _PII_PROFILE_KEYS:
            continue
        if isinstance(value, str):
            scrubbed = _scrub_safe_text(value)
            if scrubbed:
                sanitized[key_str] = scrubbed
        elif isinstance(value, (list, tuple)):
            items = [_scrub_safe_text(str(item)) for item in value if str(item).strip()]
            sanitized[key_str] = [item for item in items if item]
        elif isinstance(value, (int, float, bool)) or value is None:
            sanitized[key_str] = value
    return sanitized


def _extract_chat_turns(
    chat_history: Any,
    session_id: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Extract scrubbed patient turns and any embedded clinical hints from chat_history."""
    patient_turns: list[str] = []
    hints: dict[str, Any] = {"excluded_signs": []}

    raw_items: list[Any]
    if chat_history is None:
        raw_items = []
    elif isinstance(chat_history, str):
        sep = TURN_SEPARATOR if TURN_SEPARATOR in chat_history else "\n"
        raw_items = [part.strip() for part in chat_history.split(sep) if part.strip()]
    elif isinstance(chat_history, Sequence):
        raw_items = list(chat_history)
    else:
        raw_items = [str(chat_history)]

    for item in raw_items:
        if isinstance(item, BaseModel):
            item = item.model_dump(mode="python")
        if isinstance(item, dict):
            role = str(item.get("role") or item.get("sender") or "").strip().lower()
            text_val = (
                item.get("text")
                or item.get("content")
                or item.get("user_input")
                or item.get("message")
                or item.get("originalInput")
                or ""
            )
            data_obj = item.get("data") if isinstance(item.get("data"), dict) else {}
            if role in ("assistant", "bot", "system", "ai"):
                spec = data_obj.get("recommended_specialty") or item.get("recommended_specialty")
                if spec and "recommended_specialty" not in hints:
                    hints["recommended_specialty"] = _scrub_safe_text(str(spec))
                urg = data_obj.get("urgency_level") or item.get("urgency_level")
                if urg is not None and "urgency_level" not in hints:
                    hints["urgency_level"] = urg
                neg = data_obj.get("negated_red_flags") or item.get("negated_red_flags") or []
                for flag in neg:
                    s_flag = _scrub_safe_text(str(flag))
                    if s_flag and s_flag not in hints["excluded_signs"]:
                        hints["excluded_signs"].append(s_flag)
                continue
            cleaned = _scrub_safe_text(str(text_val))
            if cleaned and cleaned != REDACTED_TOKEN:
                patient_turns.append(cleaned)
        else:
            cleaned = _scrub_safe_text(str(item))
            if cleaned and cleaned != REDACTED_TOKEN:
                patient_turns.append(cleaned)

    if session_id:
        record = session_store.get_session(session_id)
        if record is not None:
            if not patient_turns and record.scrubbed_history:
                patient_turns = [_scrub_safe_text(t) for t in record.scrubbed_history if t.strip()]
            if record.recommended_specialty and "recommended_specialty" not in hints:
                hints["recommended_specialty"] = _scrub_safe_text(record.recommended_specialty)
            if record.last_urgency is not None and "urgency_level" not in hints:
                hints["urgency_level"] = record.last_urgency
            for flag in record.cumulative_negated_red_flags:
                s_flag = _scrub_safe_text(flag)
                if s_flag and s_flag not in hints["excluded_signs"]:
                    hints["excluded_signs"].append(s_flag)

    return patient_turns, hints


def _extract_duration_ar(combined_text: str) -> str:
    """Extract symptom duration in clean Arabic phrasing."""
    if not combined_text:
        return "غير محددة في المحادثة"
    for pattern, template in _DURATION_PATTERNS:
        match = pattern.search(combined_text)
        if match:
            if "{match}" in template and match.lastindex:
                return template.format(match=match.group(1).strip())
            return template
    return "غير محددة في المحادثة"


def _clean_symptom_fragment(fragment: str) -> str:
    """Strip conversational fillers and duration tails to produce a clean symptom phrase."""
    cleaned = fragment.strip(" ،.؛:|-")
    for _ in range(3):
        updated = _FILLER_PREFIX_PATTERN.sub("", cleaned).strip(" ،.؛:|-")
        if updated == cleaned:
            break
        cleaned = updated
    for pattern, _ in _DURATION_PATTERNS:
        cleaned = pattern.sub("", cleaned).strip(" ،.؛:|-")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _normalize_slang_matches(combined_text: str) -> list[dict[str, Any]]:
    """Invoke `app.rag.dialect_normalizer` if available to map Egyptian slang to clinical Arabic."""
    try:
        mod = importlib.import_module("app.rag.dialect_normalizer")
        if hasattr(mod, "normalize_egyptian_dialect"):
            res = mod.normalize_egyptian_dialect(combined_text)
            if isinstance(res, list):
                return res
            if isinstance(res, dict) and isinstance(res.get("matched_terms"), list):
                return res["matched_terms"]
    except Exception:
        pass
    return []


def _merge_unique(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        clean = _scrub_safe_text(item)
        if clean and clean != REDACTED_TOKEN and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def _build_deterministic_summary(
    turns: list[str],
    profile: dict[str, Any],
    hints: dict[str, Any],
) -> DoctorSummary:
    """Construct a structured medical summary deterministically without copying raw chat."""
    combined_raw = " | ".join(turns).strip()
    if not combined_raw:
        specialty = str(
            profile.get("recommended_specialty")
            or hints.get("recommended_specialty")
            or "طب عام / طب الأسرة"
        )
        return DoctorSummary(
            chief_complaint="غير متوفرة في المحادثة",
            duration="غير محددة في المحادثة",
            associated_symptoms=[],
            excluded_signs=_merge_unique(
                [*(profile.get("negated_red_flags") or []), *hints.get("excluded_signs", [])]
            ),
            recommended_specialty=specialty,
            urgency_level=profile.get("urgency_level") or hints.get("urgency_level"),
            clinical_summary_ar=(
                f"لم تُسجل شكوى واضحة في المحادثة. يُنصح بالعرض على تخصص {specialty} للتقييم المباشر."
            ),
            source="deterministic_fallback",
            zero_phi_verified=True,
        )

    norm_text = normalize_arabic(combined_raw)
    rf_eval = evaluate_red_flags(combined_raw)
    slang_matches = _normalize_slang_matches(combined_raw)
    _, det_specialty, det_urgency, _, _ = _infer_non_emergency_route(norm_text)

    duration = _extract_duration_ar(combined_raw)

    # Extract negated / excluded signs from red-flag engine, explicit negations, and profile
    excluded_candidates: list[str] = [
        *rf_eval.negated_red_flags,
        *(profile.get("negated_red_flags") or []),
        *(profile.get("excluded_signs") or []),
        *hints.get("excluded_signs", []),
    ]
    for neg_match in _NEGATION_CLAUSE_PATTERN.finditer(combined_raw):
        frag = _clean_symptom_fragment(neg_match.group(1))
        if frag and len(frag) >= 2:
            excluded_candidates.append(f"نفي وجود {frag}")
    excluded_signs = _merge_unique(excluded_candidates)

    # Extract clinical symptom concepts from dialect normalizer + cleaned fragments
    clinical_terms: list[str] = []
    for match in slang_matches:
        term_ar = str(match.get("clinical_term_ar", "")).strip()
        if term_ar:
            clinical_terms.append(term_ar)

    # Remove negation clauses before extracting positive symptom phrases
    positive_text = _NEGATION_CLAUSE_PATTERN.sub(" ", combined_raw)
    raw_fragments = re.split(r"[،.\n|؛]+|\s+(?:وكمان|وكذلك|مع|و)\s+", positive_text)
    extracted_fragments: list[str] = []
    for frag in raw_fragments:
        cleaned_frag = _clean_symptom_fragment(frag)
        if cleaned_frag and len(cleaned_frag) >= 3 and cleaned_frag != REDACTED_TOKEN:
            extracted_fragments.append(cleaned_frag)

    all_symptoms = _merge_unique([*clinical_terms, *extracted_fragments])
    if rf_eval.matched_phrases_ar and not all_symptoms:
        all_symptoms = _merge_unique(rf_eval.matched_phrases_ar)

    chief_complaint = all_symptoms[0] if all_symptoms else "أعراض سريرية تستدعي التقييم الطبي"
    associated_symptoms = all_symptoms[1:6] if len(all_symptoms) > 1 else []

    if rf_eval.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION:
        urgency_level = int(UrgencyLevel.EMERGENCY_ESCALATION)
        specialty = str(
            profile.get("recommended_specialty")
            or hints.get("recommended_specialty")
            or "طوارئ المستشفى والعناية المركزة فوراً"
        )
    else:
        raw_urg = profile.get("urgency_level") or hints.get("urgency_level") or int(det_urgency)
        try:
            urgency_level = max(1, min(4, int(raw_urg)))
        except (TypeError, ValueError):
            urgency_level = int(det_urgency)
        specialty = str(
            profile.get("recommended_specialty")
            or hints.get("recommended_specialty")
            or det_specialty
        )

    # Assemble structured clinical summary prose (never copying raw chat verbatim)
    summary_parts = [f"الشكوى الرئيسية: {chief_complaint}."]
    summary_parts.append(f"المدة: {duration}.")
    if associated_symptoms:
        summary_parts.append(f"الأعراض المصاحبة: {'، '.join(associated_symptoms)}.")
    if excluded_signs:
        summary_parts.append(f"العلامات المستبعدة: {'، '.join(excluded_signs)}.")
    profile_notes: list[str] = []
    if profile.get("age_group") or profile.get("age"):
        profile_notes.append(f"الفئة العمرية: {profile.get('age_group') or profile.get('age')}")
    if profile.get("gender"):
        profile_notes.append(f"النوع: {profile['gender']}")
    if profile.get("chronic_conditions"):
        conds = profile["chronic_conditions"]
        cond_str = "، ".join(conds) if isinstance(conds, list) else str(conds)
        profile_notes.append(f"أمراض مزمنة: {cond_str}")
    if profile_notes:
        summary_parts.append(f"بيانات سريرية مساعدة: {' | '.join(profile_notes)}.")
    summary_parts.append(f"التخصص الموصى به: {specialty}.")

    clinical_summary_ar = " ".join(summary_parts)
    if not _is_ethically_safe_text(clinical_summary_ar):
        clinical_summary_ar = (
            f"ملخص فرز مبدئي للطبيب: الشكوى الرئيسية ({chief_complaint})، "
            f"المدة ({duration})، التخصص الموصى به ({specialty})."
        )

    return DoctorSummary(
        chief_complaint=chief_complaint,
        duration=duration,
        associated_symptoms=associated_symptoms,
        excluded_signs=excluded_signs,
        recommended_specialty=specialty,
        urgency_level=urgency_level,
        clinical_summary_ar=clinical_summary_ar,
        source="deterministic_fallback",
        zero_phi_verified=True,
    )


def _build_summary_llm() -> Any | None:
    """Instantiate `ChatGoogleGenerativeAI` when a live GEMINI_API_KEY is configured."""
    if not _is_configured_secret(settings.GEMINI_API_KEY):
        return None
    try:
        configure_langsmith(settings)
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=settings.GEMINI_MODEL,
            google_api_key=settings.GEMINI_API_KEY,
            temperature=0.0,
            max_retries=1,
        )
    except Exception as exc:
        logger.warning("Failed to initialize Gemini LLM for doctor summary: %s", exc)
        return None


def _finalize_summary_zero_phi_and_ethics(
    summary: DoctorSummary,
    fallback: DoctorSummary,
) -> DoctorSummary:
    """Verify generated summary has zero PII and obeys diagnosis/medication guardrails."""
    chief = _scrub_safe_text(summary.chief_complaint)
    duration = _scrub_safe_text(summary.duration) or fallback.duration
    specialty = _scrub_safe_text(summary.recommended_specialty) or fallback.recommended_specialty
    assoc = _merge_unique(summary.associated_symptoms)
    excl = _merge_unique([*summary.excluded_signs, *fallback.excluded_signs])
    clinical_text = _scrub_safe_text(summary.clinical_summary_ar)

    if (
        not chief
        or chief == REDACTED_TOKEN
        or not _is_ethically_safe_text(chief)
        or not _is_ethically_safe_text(clinical_text)
    ):
        return fallback

    return DoctorSummary(
        chief_complaint=chief,
        duration=duration,
        associated_symptoms=assoc,
        excluded_signs=excl,
        recommended_specialty=specialty,
        urgency_level=summary.urgency_level if summary.urgency_level is not None else fallback.urgency_level,
        clinical_summary_ar=clinical_text,
        source=summary.source,
        zero_phi_verified=True,
    )


def generate_doctor_summary(
    chat_history: Any,
    patient_profile: Any = None,
    *,
    llm: Any | None = None,
) -> DoctorSummary:
    """Generate a structured, Zero-PHI medical summary for the Doctor Pre-Visit Pass.

    Extracts:
    - Chief complaint (الشكوى الرئيسية)
    - Duration (المدة)
    - Associated symptoms (الأعراض المصاحبة)
    - Excluded signs (العلامات المستبعدة)
    - Recommended specialty (التخصص الطبي الموصى به)
    """
    profile = _sanitize_profile(patient_profile)
    session_id = str(profile.get("session_id") or "").strip() or None
    turns, hints = _extract_chat_turns(chat_history, session_id=session_id)

    fallback_summary = _build_deterministic_summary(turns, profile, hints)
    if not turns:
        return fallback_summary

    active_llm = llm if llm is not None else _build_summary_llm()
    if active_llm is None:
        return fallback_summary

    try:
        structured_llm = active_llm.with_structured_output(_LLMDoctorSummary)
        history_payload = json.dumps(turns, ensure_ascii=False)
        profile_payload = json.dumps(profile, ensure_ascii=False)
        hints_payload = json.dumps(
            {
                "detected_duration_hint": fallback_summary.duration,
                "excluded_signs_hint": fallback_summary.excluded_signs,
                "recommended_specialty_hint": fallback_summary.recommended_specialty,
            },
            ensure_ascii=False,
        )
        prompt = (
            f"{DOCTOR_SUMMARY_SYSTEM_PROMPT}\n\n"
            f"محادثة المريض (بعد تنقية البيانات الشخصية): {history_payload}\n"
            f"ملف المريض المساعد (Zero-PHI): {profile_payload}\n"
            f"إشارات الفرز المبدئي: {hints_payload}"
        )
        raw_result = structured_llm.invoke(prompt)
        if isinstance(raw_result, _LLMDoctorSummary):
            parsed = raw_result
        elif isinstance(raw_result, dict):
            parsed = _LLMDoctorSummary.model_validate(raw_result)
        else:
            raise TypeError(f"Unexpected structured summary type: {type(raw_result)}")

        llm_summary = DoctorSummary(
            chief_complaint=parsed.chief_complaint,
            duration=parsed.duration,
            associated_symptoms=parsed.associated_symptoms,
            excluded_signs=parsed.excluded_signs,
            recommended_specialty=parsed.recommended_specialty,
            urgency_level=fallback_summary.urgency_level,
            clinical_summary_ar=parsed.clinical_summary_ar,
            source="llm",
            zero_phi_verified=True,
        )
        return _finalize_summary_zero_phi_and_ethics(llm_summary, fallback_summary)
    except Exception as exc:
        logger.warning("Doctor summary LLM fallback triggered: %s", exc)
        return fallback_summary


async def agenerate_doctor_summary(
    chat_history: Any,
    patient_profile: Any = None,
    *,
    llm: Any | None = None,
) -> DoctorSummary:
    """Async wrapper executing `generate_doctor_summary` off the FastAPI event loop."""
    return await asyncio.to_thread(
        generate_doctor_summary,
        chat_history,
        patient_profile,
        llm=llm,
    )


# Dedicated FastAPI router ready to be mounted in app/main.py (`app.include_router(summary_router)`)
summary_router = APIRouter(tags=["Doctor Summary"])


@summary_router.post(
    "/api/v1/doctor-summary",
    response_model=DoctorSummary,
    summary="Generate Structured AI Clinical Summary for Doctor Pre-Visit Pass",
)
async def create_doctor_summary_endpoint(payload: DoctorSummaryRequest) -> DoctorSummary:
    """Generate a structured, Zero-PHI doctor pass summary from chat history and profile."""
    profile = dict(payload.patient_profile or {})
    if payload.session_id and "session_id" not in profile:
        profile["session_id"] = payload.session_id
    return await agenerate_doctor_summary(
        chat_history=payload.chat_history,
        patient_profile=profile,
    )


@summary_router.post(
    "/doctor-summary",
    response_model=DoctorSummary,
    include_in_schema=False,
)
async def create_doctor_summary_alias(payload: DoctorSummaryRequest) -> DoctorSummary:
    """Root alias for `/api/v1/doctor-summary`."""
    return await create_doctor_summary_endpoint(payload)


__all__ = [
    "DoctorSummary",
    "DoctorSummaryRequest",
    "agenerate_doctor_summary",
    "create_doctor_summary_alias",
    "create_doctor_summary_endpoint",
    "generate_doctor_summary",
    "summary_router",
]
