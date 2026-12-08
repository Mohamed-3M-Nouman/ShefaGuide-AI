"""AI-Powered Structured Doctor Pre-Visit Summary Module for ShefaGuide AI (#15).

Generates a structured, Zero-PHI clinical summary (`chief_complaint`, `duration`,
`associated_symptoms`, `negated_red_flags`, `recommended_specialty`, `clinical_note_ar`)
from a patient's multi-turn conversation history and optional profile context, using a
3-tier resilience chain (Google Gemini -> SovereignEG -> Deterministic Clinical Extractor).
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
import re
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Body
from pydantic import BaseModel, ConfigDict, Field

from app.agent.session_store import TURN_SEPARATOR, session_store
from app.core.config import _is_configured_secret, configure_langsmith_tracing, settings
from app.safety.pii_scrubber import REDACTED_TOKEN, contains_pii, scrub_pii
from app.safety.red_flags import evaluate_red_flags, normalize_arabic
from app.schemas.triage import (
    FORBIDDEN_DIAGNOSIS_PATTERNS,
    FORBIDDEN_MEDICATION_PATTERNS,
    SymptomCategory,
    UrgencyLevel,
)
from app.services.triage_service import _infer_non_emergency_route

try:
    from app.schemas.triage import sanitize_rationale_ar  # type: ignore[attr-defined]
except ImportError:
    from app.agent.tools import sanitize_rationale_ar

logger = logging.getLogger("shefaguide.agent.summary")

_ARABIC_INDIC_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_PII_PROFILE_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "full_name",
        "patient_name",
        "first_name",
        "last_name",
        "email",
        "phone",
        "mobile",
        "telephone",
        "national_id",
        "ssn",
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
    r"(?:مفيش|مافيش|ما\s+فيش|مش\s+عندي|معنديش|ماعنديش|من\s+غير|بدون|لا\s+يوجد|لا\s+أعاني\s+من|لا\s+أشعر\s+بـ?|مفيهاش)\s+"
    r"([^،.\n|؛]+)"
)

_FILLER_PREFIX_PATTERN = re.compile(
    r"^(?:لو\s+سمحت|بعد\s+اذنك|بعد\s+إذنك|يا\s+دكتور|دكتور|أنا|انا|"
    r"و?(?:عندي|حاسس\s+بـ?|حاسس|بشتكي\s+من|أشتكي\s+من|اشتكي\s+من|أعاني\s+من|اعاني\s+من|المريض\s+عنده|العيان\s+عنده))\s+"
)

_REDACTED_SCAFFOLD_PATTERN = re.compile(
    r"(?:^|[\s،,.;|؛]+)(?:و\s*)?(?:أنا\s+|انا\s+)?(?:"
    r"اسمي|إسمي|الاسم|"
    r"ورقمي|رقمي|رقم\s*(?:تليفوني|موبايلي|هاتفي|البطاقة|القومي)|"
    r"تليفوني|وتليفوني|موبايلي|وموبايلي|"
    r"البطاقة|والبطاقة|الرقم\s*القومي|والرقم\s*القومي|"
    r"إيميلي|ايميلي|البريد(?:\s*الإلكتروني)?|"
    r"عنواني|وعنواني|ساكن\s+في|"
    r"my\s+name\s+is|i\s+am\s+patient|name|phone|mobile|email|address|national\s+id"
    r")\s*(?:هو|هي|:|\-)?\s*\[REDACTED\]",
    re.IGNORECASE,
)

_REDACTED_RESIDUAL_PATTERN = re.compile(
    r"(?:^|[\s،,.;|؛]+)(?:و\s*)?\[REDACTED\]|\[REDACTED\]",
    re.IGNORECASE,
)

_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)

DOCTOR_SUMMARY_SYSTEM_PROMPT: str = (
    "أنت مساعد سريري متخصص في تلخيص محادثات الفرز الطبي المبدئي للأطباء في مصر (Zero-PHI).\n"
    "المطلوب توليد ملخص طبي منظم وموجز للطبيب المعالج باللغة العربية الفصحى الطبية الواضحة، "
    "بدلاً من نسخ رسائل المريض حرفياً.\n"
    "يجب استخراج الحقول الستة التالية بدقة بصيغة JSON صالحة:\n"
    "1. chief_complaint: الشكوى الرئيسية بصياغة طبية مختصرة وواضحة.\n"
    "2. duration: المدة الزمنية للأعراض كما وردت في المحادثة (أو 'غير محددة في المحادثة').\n"
    "3. associated_symptoms: قائمة بالأعراض المصاحبة المذكورة فقط (بدون اختلاق أعراض).\n"
    "4. negated_red_flags: قائمة بالعلامات التحذيرية أو الأعراض التي نفاها المريض أو استُبعدت.\n"
    "5. recommended_specialty: التخصص الطبي الموصى به.\n"
    "6. clinical_note_ar: ملاحظة سريرية موجزة ومنظمة تجمع الصورة الإكلينيكية للطبيب.\n"
    "قواعد صارمة:\n"
    "- يُمنع ذكر أي بيانات شخصية (أسماء، أرقام هواتف، أرقام قومية، أو رمز [REDACTED]).\n"
    "- يُمنع إصدار تشخيص مرضي نهائي أو ذكر أسماء أدوية أو جرعات."
)


class _LLMDoctorSummary(BaseModel):
    """Structured output schema used with Tier 1 Gemini & Tier 2 SovereignEG."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    chief_complaint: str = Field(..., min_length=2)
    duration: str = Field(default="غير محددة في المحادثة", min_length=2)
    associated_symptoms: list[str] = Field(default_factory=list)
    negated_red_flags: list[str] = Field(default_factory=list)
    recommended_specialty: str = Field(..., min_length=2)
    clinical_note_ar: str = Field(..., min_length=5)


class DoctorSummary(BaseModel):
    """Strict 6-field Zero-PHI clinical summary contract for the Doctor Pre-Visit Pass."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    chief_complaint: str = Field(..., min_length=2, description="الشكوى الرئيسية")
    duration: str = Field(
        default="غير محددة في المحادثة", min_length=2, description="المدة الزمنية للأعراض"
    )
    associated_symptoms: list[str] = Field(default_factory=list, description="الأعراض المصاحبة")
    negated_red_flags: list[str] = Field(
        default_factory=list, description="العلامات التحذيرية المستبعدة / المنفية"
    )
    recommended_specialty: str = Field(..., min_length=2, description="التخصص الطبي الموصى به")
    clinical_note_ar: str = Field(..., min_length=5, description="ملاحظة سريرية موجزة للطبيب")


DoctorSummaryResponse = DoctorSummary


class DoctorSummaryRequest(BaseModel):
    """API request payload for generating a structured AI doctor pass summary."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    session_id: str | None = Field(
        default=None, description="Optional session ID for context lookup."
    )
    chat_history: list[Any] | str | None = Field(
        default_factory=list,
        description="Conversation turns (strings or {role, text/content} objects).",
    )
    patient_profile: dict[str, Any] | None = Field(
        default=None,
        description="Optional Zero-PHI patient profile metadata (age_group, gender, chronic_conditions, etc.).",
    )


def _normalize_digits(text: str) -> str:
    """Normalize Arabic-Indic and Eastern Arabic numerals to ASCII digits."""
    return (text or "").translate(_ARABIC_INDIC_DIGIT_TRANS)


def _scrub_safe_text(text: str) -> str:
    """Normalize Arabic-Indic digits and scrub PII/PHI with explicit double-pass."""
    normalized = _normalize_digits((text or "").strip())
    cleaned = scrub_pii(normalized)
    cleaned = scrub_pii(cleaned)
    if contains_pii(cleaned):
        return REDACTED_TOKEN
    return cleaned


def _strip_redacted_scaffolding(text: str) -> str:
    """Remove `[REDACTED]` tokens and surrounding PII-introductory Arabic/English phrasing."""
    if not text:
        return ""
    cleaned = _REDACTED_SCAFFOLD_PATTERN.sub(" ", text)
    cleaned = _REDACTED_RESIDUAL_PATTERN.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ،.;:|-\n\t")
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
    """Normalize and PII-scrub patient_profile, stripping direct identifying fields."""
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
            scrubbed = _strip_redacted_scaffolding(_scrub_safe_text(value))
            if scrubbed:
                sanitized[key_str] = scrubbed
        elif isinstance(value, (list, tuple)):
            items = [
                _strip_redacted_scaffolding(_scrub_safe_text(str(item)))
                for item in value
                if str(item).strip()
            ]
            sanitized[key_str] = [item for item in items if item]
        elif isinstance(value, (int, float, bool)) or value is None:
            sanitized[key_str] = value
    return sanitized


def _extract_session_id(patient_profile: Any, sanitized_profile: dict[str, Any]) -> str | None:
    """Extract session_id from profile/metadata and remove it from clinical profile payload."""
    raw_sid: Any = None
    if isinstance(patient_profile, dict):
        raw_sid = patient_profile.get("session_id")
    elif isinstance(patient_profile, BaseModel):
        raw_sid = getattr(patient_profile, "session_id", None)
    if raw_sid is None:
        raw_sid = sanitized_profile.get("session_id")
    sanitized_profile.pop("session_id", None)
    sid = str(raw_sid or "").strip()
    return sid or None


def _extract_chat_turns(
    chat_history: Any,
    session_id: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Extract double-pass PII-scrubbed patient turns and embedded clinical hints."""
    patient_turns: list[str] = []
    hints: dict[str, Any] = {"negated_red_flags": []}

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
                    clean_spec = _strip_redacted_scaffolding(_scrub_safe_text(str(spec)))
                    if clean_spec:
                        hints["recommended_specialty"] = clean_spec
                neg = data_obj.get("negated_red_flags") or item.get("negated_red_flags") or []
                for flag in neg:
                    s_flag = _strip_redacted_scaffolding(_scrub_safe_text(str(flag)))
                    if s_flag and s_flag not in hints["negated_red_flags"]:
                        hints["negated_red_flags"].append(s_flag)
                continue
            cleaned = _strip_redacted_scaffolding(_scrub_safe_text(str(text_val)))
            if cleaned:
                patient_turns.append(cleaned)
        else:
            cleaned = _strip_redacted_scaffolding(_scrub_safe_text(str(item)))
            if cleaned:
                patient_turns.append(cleaned)

    if session_id:
        record = session_store.get_session(session_id)
        if record is not None:
            if not patient_turns and record.scrubbed_history:
                for t in record.scrubbed_history:
                    cleaned_hist = _strip_redacted_scaffolding(_scrub_safe_text(t))
                    if cleaned_hist:
                        patient_turns.append(cleaned_hist)
            if record.recommended_specialty and "recommended_specialty" not in hints:
                clean_spec = _strip_redacted_scaffolding(
                    _scrub_safe_text(record.recommended_specialty)
                )
                if clean_spec:
                    hints["recommended_specialty"] = clean_spec
            for flag in record.cumulative_negated_red_flags:
                s_flag = _strip_redacted_scaffolding(_scrub_safe_text(flag))
                if s_flag and s_flag not in hints["negated_red_flags"]:
                    hints["negated_red_flags"].append(s_flag)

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
    """Strip conversational fillers, scaffolding, and duration tails into a clinical phrase."""
    cleaned = _strip_redacted_scaffolding(fragment)
    for _ in range(3):
        updated = _FILLER_PREFIX_PATTERN.sub("", cleaned).strip(" ،.؛:|-")
        if updated == cleaned:
            break
        cleaned = updated
    for pattern, _ in _DURATION_PATTERNS:
        cleaned = pattern.sub("", cleaned).strip(" ،.؛:|-")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _normalize_slang_result(combined_text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Invoke `DialectNormalizer` (`normalize_dialect`) to extract active & negated clinical terms."""
    active_terms: list[dict[str, Any]] = []
    negated_terms: list[str] = []
    try:
        mod = importlib.import_module("app.rag.dialect_normalizer")
        if hasattr(mod, "normalize_dialect"):
            res = mod.normalize_dialect(combined_text)
            for match in getattr(res, "active_matches", ()):
                active_terms.append(
                    {
                        "clinical_term_ar": getattr(match, "clinical_term_ar", ""),
                        "recommended_specialty": getattr(match, "recommended_specialty", ""),
                        "confidence": float(getattr(match, "confidence", 0.5)),
                    }
                )
            for match in getattr(res, "negated_matches", ()):
                term_ar = str(getattr(match, "clinical_term_ar", "")).strip()
                if term_ar:
                    negated_terms.append(f"نفي وجود {term_ar}")
            return active_terms, negated_terms
        if hasattr(mod, "normalize_egyptian_dialect"):
            res = mod.normalize_egyptian_dialect(combined_text)
            if isinstance(res, dict) and isinstance(res.get("matched_terms"), list):
                return res["matched_terms"], []
    except Exception:
        pass
    return active_terms, negated_terms


def _merge_safe_unique(items: Sequence[str]) -> list[str]:
    """Deduplicate items after Zero-PHI scrubbing, scaffolding removal, and ethical checks."""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        clean = _strip_redacted_scaffolding(_scrub_safe_text(str(item)))
        if (
            clean
            and REDACTED_TOKEN not in clean
            and _is_ethically_safe_text(clean)
            and clean not in seen
        ):
            seen.add(clean)
            result.append(clean)
    return result


def _format_profile_context_ar(profile: dict[str, Any]) -> str:
    """Format sanitized clinical profile metadata into concise Arabic notes."""
    profile_notes: list[str] = []
    age_val = profile.get("age_group") or profile.get("age")
    if age_val is not None and str(age_val).strip():
        profile_notes.append(f"العمر/الفئة: {age_val}")
    if profile.get("gender"):
        gender_map = {"male": "ذكر", "female": "أنثى"}
        raw_gender = str(profile["gender"]).strip()
        profile_notes.append(f"النوع: {gender_map.get(raw_gender.lower(), raw_gender)}")
    if profile.get("chronic_conditions"):
        conds = profile["chronic_conditions"]
        cond_str = "، ".join(conds) if isinstance(conds, list) else str(conds)
        if cond_str.strip():
            profile_notes.append(f"أمراض مزمنة: {cond_str}")
    if profile.get("allergies"):
        allergies = profile["allergies"]
        allergy_str = "، ".join(allergies) if isinstance(allergies, list) else str(allergies)
        if allergy_str.strip():
            profile_notes.append(f"حساسية معروفة: {allergy_str}")
    return " | ".join(profile_notes)


def _build_deterministic_summary(
    turns: list[str],
    profile: dict[str, Any],
    hints: dict[str, Any],
) -> DoctorSummary:
    """Construct a physician-ready structured summary deterministically without raw chat copy-paste."""
    combined_raw = " | ".join(turns).strip()
    if not combined_raw:
        specialty = (
            _strip_redacted_scaffolding(
                _scrub_safe_text(
                    str(
                        profile.get("recommended_specialty")
                        or hints.get("recommended_specialty")
                        or "طب عام / طب الأسرة"
                    )
                )
            )
            or "طب عام / طب الأسرة"
        )
        negated = _merge_safe_unique(
            [*(profile.get("negated_red_flags") or []), *hints.get("negated_red_flags", [])]
        )
        note_parts = ["لم تُسجل شكوى سريرية واضحة في المحادثة."]
        profile_ctx = _format_profile_context_ar(profile)
        if profile_ctx:
            note_parts.append(f"السياق السريري: {profile_ctx}.")
        note_parts.append(f"يُنصح بالتقييم المباشر لدى تخصص {specialty}.")
        return DoctorSummary(
            chief_complaint="غير متوفرة في المحادثة",
            duration="غير محددة في المحادثة",
            associated_symptoms=[],
            negated_red_flags=negated,
            recommended_specialty=specialty,
            clinical_note_ar=" ".join(note_parts),
        )

    norm_text = normalize_arabic(combined_raw)
    rf_eval = evaluate_red_flags(combined_raw)
    slang_matches, slang_negations = _normalize_slang_result(combined_raw)
    det_category, det_specialty, _, _, _ = _infer_non_emergency_route(norm_text)

    if det_category == SymptomCategory.UNKNOWN and slang_matches:
        best = max(slang_matches, key=lambda m: float(m.get("confidence", 0.5)))
        best_spec = str(best.get("recommended_specialty") or "").strip()
        if best_spec:
            det_specialty = best_spec

    duration = _extract_duration_ar(combined_raw)

    # Extract negated red flags from red-flag engine, dialect normalizer, explicit negations, and profile
    negated_candidates: list[str] = [
        *rf_eval.negated_red_flags,
        *slang_negations,
        *(profile.get("negated_red_flags") or []),
        *(profile.get("excluded_signs") or []),
        *hints.get("negated_red_flags", []),
    ]
    for neg_match in _NEGATION_CLAUSE_PATTERN.finditer(combined_raw):
        frag = _clean_symptom_fragment(neg_match.group(1))
        if frag and len(frag) >= 2:
            negated_candidates.append(f"نفي وجود {frag}")
    negated_red_flags = _merge_safe_unique(negated_candidates)

    # Extract clinical symptom concepts from dialect normalizer + cleaned positive fragments
    clinical_terms: list[str] = []
    for match in slang_matches:
        term_ar = str(match.get("clinical_term_ar", "")).strip()
        if term_ar:
            clinical_terms.append(term_ar)

    positive_text = _NEGATION_CLAUSE_PATTERN.sub(" ", combined_raw)
    raw_fragments = re.split(r"[،.\n|؛]+|\s+(?:وكمان|وكذلك|مع|و)\s+", positive_text)
    extracted_fragments: list[str] = []
    for frag in raw_fragments:
        cleaned_frag = _clean_symptom_fragment(frag)
        if cleaned_frag and len(cleaned_frag) >= 3 and REDACTED_TOKEN not in cleaned_frag:
            extracted_fragments.append(cleaned_frag)

    all_symptoms = _merge_safe_unique([*clinical_terms, *extracted_fragments])
    if rf_eval.matched_phrases_ar and not all_symptoms:
        all_symptoms = _merge_safe_unique(rf_eval.matched_phrases_ar)

    chief_complaint = all_symptoms[0] if all_symptoms else "أعراض سريرية تستدعي التقييم الطبي"
    if len(chief_complaint) > 140:
        chief_complaint = chief_complaint[:140].rsplit(" ", 1)[0].strip() or chief_complaint[:140]
    associated_symptoms = all_symptoms[1:6] if len(all_symptoms) > 1 else []

    if rf_eval.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION:
        specialty = (
            _strip_redacted_scaffolding(
                _scrub_safe_text(
                    str(
                        profile.get("recommended_specialty")
                        or hints.get("recommended_specialty")
                        or rf_eval.recommended_specialty_ar
                    )
                )
            )
            or rf_eval.recommended_specialty_ar
        )
    else:
        specialty = (
            _strip_redacted_scaffolding(
                _scrub_safe_text(
                    str(
                        profile.get("recommended_specialty")
                        or hints.get("recommended_specialty")
                        or det_specialty
                    )
                )
            )
            or det_specialty
        )

    # Assemble physician-facing Arabic clinical note (never raw chat copy-paste)
    note_parts = [f"الشكوى الرئيسية: {chief_complaint} ({duration})."]
    if associated_symptoms:
        note_parts.append(f"الأعراض المصاحبة: {'، '.join(associated_symptoms)}.")
    if negated_red_flags:
        note_parts.append(f"العلامات التحذيرية المنفية: {'، '.join(negated_red_flags)}.")
    profile_ctx = _format_profile_context_ar(profile)
    if profile_ctx:
        note_parts.append(f"السياق السريري: {profile_ctx}.")
    note_parts.append(f"التخصص الموصى به: {specialty}.")

    clinical_note_ar = " ".join(note_parts)
    if not _is_ethically_safe_text(clinical_note_ar):
        clinical_note_ar = sanitize_rationale_ar(clinical_note_ar, specialty)

    return DoctorSummary(
        chief_complaint=chief_complaint,
        duration=duration,
        associated_symptoms=associated_symptoms,
        negated_red_flags=negated_red_flags,
        recommended_specialty=specialty,
        clinical_note_ar=clinical_note_ar,
    )


def _build_summary_llm() -> Any | None:
    """Instantiate Tier 1 `ChatGoogleGenerativeAI` when a live GEMINI_API_KEY is configured."""
    if not _is_configured_secret(settings.GEMINI_API_KEY):
        return None
    try:
        configure_langsmith_tracing(settings)
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=settings.GEMINI_MODEL,
            google_api_key=settings.GEMINI_API_KEY.strip(),
            temperature=0.1,
            timeout=10.0,
            max_retries=0,
        )
    except Exception as exc:
        logger.warning("Failed to initialize Gemini LLM for doctor summary: %s", exc)
        return None


def _build_sovereigneg_summary_llm() -> Any | None:
    """Instantiate Tier 2 `ChatOpenAI` pointing at SovereignEG when configured."""
    if not _is_configured_secret(settings.SOVEREIGNEG_API_KEY):
        return None
    try:
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=(settings.SOVEREIGNEG_MODEL or "gemini-3.8-flash").strip(),
            api_key=settings.SOVEREIGNEG_API_KEY.strip(),
            base_url=(
                settings.SOVEREIGNEG_BASE_URL or "https://backend.sovereigneg.com/v1"
            ).strip(),
            temperature=0.1,
            timeout=10.0,
            max_retries=0,
        )
    except Exception as exc:
        logger.warning("Failed to initialize SovereignEG LLM for doctor summary: %s", exc)
        return None


def _extract_raw_text(raw_result: Any) -> str:
    """Extract text content from AIMessage, content-block lists, or plain strings."""
    content = getattr(raw_result, "content", raw_result)
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(str(block))
        return "\n".join(p for p in parts if p).strip()
    return str(content or "").strip()


def _parse_json_with_fences(raw_text: str) -> dict[str, Any]:
    """Parse JSON from raw LLM output, stripping optional ```json ... ``` markdown fences."""
    cleaned = raw_text.strip()
    fence_match = _FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    if not cleaned.startswith("{"):
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Parsed JSON payload is not an object")
    return parsed


def _normalize_llm_payload_dict(payload: dict[str, Any]) -> dict[str, Any]:
    """Map legacy field names to the strict 6-field contract if returned by a model/mock."""
    normalized = dict(payload)
    if "negated_red_flags" not in normalized and "excluded_signs" in normalized:
        normalized["negated_red_flags"] = normalized.pop("excluded_signs")
    if "clinical_note_ar" not in normalized and "clinical_summary_ar" in normalized:
        normalized["clinical_note_ar"] = normalized.pop("clinical_summary_ar")
    # Strip any extra non-contract keys (e.g., urgency_level) so extra="forbid" validates cleanly
    allowed_keys = set(_LLMDoctorSummary.model_fields.keys())
    return {k: v for k, v in normalized.items() if k in allowed_keys}


def _coerce_llm_summary(raw_result: Any) -> _LLMDoctorSummary:
    """Coerce structured objects, dicts, AIMessages, or fenced JSON strings into `_LLMDoctorSummary`."""
    if isinstance(raw_result, _LLMDoctorSummary):
        return raw_result
    if isinstance(raw_result, BaseModel):
        return _LLMDoctorSummary.model_validate(
            _normalize_llm_payload_dict(raw_result.model_dump(mode="python"))
        )
    if isinstance(raw_result, dict):
        return _LLMDoctorSummary.model_validate(_normalize_llm_payload_dict(raw_result))
    raw_text = _extract_raw_text(raw_result)
    if raw_text:
        parsed_dict = _parse_json_with_fences(raw_text)
        return _LLMDoctorSummary.model_validate(_normalize_llm_payload_dict(parsed_dict))
    raise TypeError(f"Unexpected structured summary type: {type(raw_result)}")


def _should_retry_raw_json(exc: Exception) -> bool:
    """Return True if `.with_structured_output()` failed due to parsing/support rather than transport."""
    if isinstance(
        exc, (AttributeError, NotImplementedError, TypeError, ValueError, json.JSONDecodeError)
    ):
        return True
    msg = str(exc).lower()
    return any(tok in msg for tok in ("structured", "json", "schema", "validation", "parse"))


def _invoke_summary_llm(
    client: Any,
    prompt: str,
    *,
    prefer_json_mode: bool = False,
) -> _LLMDoctorSummary:
    """Invoke `.with_structured_output(_LLMDoctorSummary)` with fenced-JSON raw fallback."""
    if hasattr(client, "with_structured_output"):
        try:
            if prefer_json_mode:
                try:
                    structured_llm = client.with_structured_output(
                        _LLMDoctorSummary, method="json_mode"
                    )
                except TypeError:
                    structured_llm = client.with_structured_output(_LLMDoctorSummary)
            else:
                structured_llm = client.with_structured_output(_LLMDoctorSummary)
            raw_result = structured_llm.invoke(prompt)
            return _coerce_llm_summary(raw_result)
        except Exception as exc:
            if not hasattr(client, "invoke") or not _should_retry_raw_json(exc):
                raise

    if hasattr(client, "invoke"):
        raw_result = client.invoke(prompt)
        return _coerce_llm_summary(raw_result)
    raise TypeError("LLM client exposes neither with_structured_output nor invoke")


def _finalize_summary_zero_phi_and_ethics(
    summary: _LLMDoctorSummary,
    fallback: DoctorSummary,
) -> DoctorSummary:
    """Enforce Zero-PHI scrubbing, scaffolding removal, and diagnosis/medication guardrails."""
    chief = _strip_redacted_scaffolding(_scrub_safe_text(summary.chief_complaint))
    duration = _strip_redacted_scaffolding(_scrub_safe_text(summary.duration)) or fallback.duration
    specialty = (
        _strip_redacted_scaffolding(_scrub_safe_text(summary.recommended_specialty))
        or fallback.recommended_specialty
    )
    if not _is_ethically_safe_text(specialty):
        specialty = fallback.recommended_specialty

    assoc = _merge_safe_unique(summary.associated_symptoms)
    negated = _merge_safe_unique([*summary.negated_red_flags, *fallback.negated_red_flags])
    clinical_note = _strip_redacted_scaffolding(_scrub_safe_text(summary.clinical_note_ar))

    if not chief or len(chief) < 2 or REDACTED_TOKEN in chief or not _is_ethically_safe_text(chief):
        chief = fallback.chief_complaint

    if (
        not clinical_note
        or len(clinical_note) < 5
        or REDACTED_TOKEN in clinical_note
        or not _is_ethically_safe_text(clinical_note)
    ):
        safe_fallback_note = fallback.clinical_note_ar
        if _is_ethically_safe_text(safe_fallback_note):
            clinical_note = safe_fallback_note
        else:
            clinical_note = sanitize_rationale_ar(clinical_note or "", specialty)

    return DoctorSummary(
        chief_complaint=chief,
        duration=duration,
        associated_symptoms=assoc,
        negated_red_flags=negated,
        recommended_specialty=specialty,
        clinical_note_ar=clinical_note,
    )


def generate_doctor_summary(
    chat_history: Any,
    patient_profile: Any = None,
    *,
    llm: Any | None = None,
) -> DoctorSummary:
    """Generate a structured, 6-field Zero-PHI medical summary for the Doctor Pre-Visit Pass.

    3-Tier Resilience Chain:
      1. Google Gemini (`ChatGoogleGenerativeAI`, temp=0.1, timeout=10s, max_retries=0)
      2. SovereignEG (`ChatOpenAI`, temp=0.1, timeout=10s, max_retries=0)
      3. Deterministic clinical extractor fallback
    """
    profile = _sanitize_profile(patient_profile)
    session_id = _extract_session_id(patient_profile, profile)
    turns, hints = _extract_chat_turns(chat_history, session_id=session_id)

    fallback_summary = _build_deterministic_summary(turns, profile, hints)
    if not turns:
        return fallback_summary

    history_payload = json.dumps(turns, ensure_ascii=False)
    profile_payload = json.dumps(profile, ensure_ascii=False)
    hints_payload = json.dumps(
        {
            "detected_duration_hint": fallback_summary.duration,
            "negated_red_flags_hint": fallback_summary.negated_red_flags,
            "recommended_specialty_hint": fallback_summary.recommended_specialty,
        },
        ensure_ascii=False,
    )
    prompt = (
        f"{DOCTOR_SUMMARY_SYSTEM_PROMPT}\n"
        "أعد JSON يحتوي فقط على المفاتيح: chief_complaint, duration, associated_symptoms, "
        "negated_red_flags, recommended_specialty, clinical_note_ar.\n\n"
        f"محادثة المريض (بعد تنقية البيانات الشخصية): {history_payload}\n"
        f"ملف المريض المساعد (Zero-PHI): {profile_payload}\n"
        f"إشارات الفرز المبدئي: {hints_payload}"
    )

    if llm is not None:
        try:
            parsed = _invoke_summary_llm(llm, prompt, prefer_json_mode=False)
            return _finalize_summary_zero_phi_and_ethics(parsed, fallback_summary)
        except Exception as exc:
            logger.warning("Injected summary LLM failed; returning deterministic fallback: %s", exc)
            return fallback_summary

    # Tier 1: Google Gemini
    gemini_llm = _build_summary_llm()
    if gemini_llm is not None:
        try:
            parsed = _invoke_summary_llm(gemini_llm, prompt, prefer_json_mode=False)
            return _finalize_summary_zero_phi_and_ethics(parsed, fallback_summary)
        except Exception as exc:
            logger.warning("Tier 1 Gemini summary failed; falling back to SovereignEG: %s", exc)

    # Tier 2: SovereignEG OpenAI-compatible endpoint
    sovereign_llm = _build_sovereigneg_summary_llm()
    if sovereign_llm is not None:
        try:
            parsed = _invoke_summary_llm(sovereign_llm, prompt, prefer_json_mode=True)
            return _finalize_summary_zero_phi_and_ethics(parsed, fallback_summary)
        except Exception as exc:
            logger.warning(
                "Tier 2 SovereignEG summary failed; falling back to deterministic: %s", exc
            )

    # Tier 3: High-quality deterministic fallback
    return fallback_summary


async def agenerate_doctor_summary(
    chat_history: Any,
    patient_profile: Any = None,
    *,
    llm: Any | None = None,
    timeout_seconds: float = 15.0,
) -> DoctorSummary:
    """Async wrapper running `generate_doctor_summary` off the event loop with 15s timeout fallback."""
    profile = _sanitize_profile(patient_profile)
    session_id = _extract_session_id(patient_profile, profile)
    turns, hints = _extract_chat_turns(chat_history, session_id=session_id)
    fallback_summary = _build_deterministic_summary(turns, profile, hints)
    if not turns:
        return fallback_summary

    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                generate_doctor_summary,
                chat_history,
                patient_profile,
                llm=llm,
            ),
            timeout=timeout_seconds,
        )
    except Exception as exc:
        logger.warning("Async doctor summary timeout/fallback (%s): %s", type(exc).__name__, exc)
        return fallback_summary


def _safe_empty_summary() -> DoctorSummary:
    """Ultimate zero-exception fallback summary."""
    return _build_deterministic_summary([], {}, {})


# Dedicated FastAPI router mounted in app/main.py (`app.include_router(summary_router)`)
summary_router = APIRouter(tags=["Doctor Summary"])


@summary_router.post(
    "/api/v1/triage/summary",
    response_model=DoctorSummary,
    summary="Generate Structured AI Clinical Summary for Doctor Pre-Visit Pass",
)
async def create_triage_summary_endpoint(
    payload: DoctorSummaryRequest | None = Body(default=None),
) -> DoctorSummary:
    """Generate a structured, Zero-PHI doctor pass summary from chat history and/or session."""
    try:
        req = payload or DoctorSummaryRequest()
        profile = dict(req.patient_profile or {})
        if req.session_id and "session_id" not in profile:
            profile["session_id"] = req.session_id
        return await agenerate_doctor_summary(
            chat_history=req.chat_history,
            patient_profile=profile,
        )
    except Exception as exc:
        logger.warning("Triage summary endpoint safe fallback triggered: %s", exc)
        return _safe_empty_summary()


@summary_router.post(
    "/api/v1/triage/{session_id}/summary",
    response_model=DoctorSummary,
    summary="Generate Structured AI Clinical Summary for a Triage Session",
)
async def create_session_summary_endpoint(
    session_id: str,
    payload: DoctorSummaryRequest | None = Body(default=None),
) -> DoctorSummary:
    """Capture `session_id` path param into session lookup and return HTTP 200 DoctorSummary."""
    try:
        req = payload or DoctorSummaryRequest()
        profile = dict(req.patient_profile or {})
        profile["session_id"] = session_id or req.session_id
        return await agenerate_doctor_summary(
            chat_history=req.chat_history,
            patient_profile=profile,
        )
    except Exception as exc:
        logger.warning("Session summary endpoint safe fallback triggered: %s", exc)
        return _safe_empty_summary()


@summary_router.post(
    "/api/v1/doctor-summary",
    response_model=DoctorSummary,
    include_in_schema=False,
)
async def create_doctor_summary_endpoint(
    payload: DoctorSummaryRequest | None = Body(default=None),
) -> DoctorSummary:
    """Backward-compatible alias for `/api/v1/triage/summary`."""
    return await create_triage_summary_endpoint(payload)


__all__ = [
    "DoctorSummary",
    "DoctorSummaryRequest",
    "DoctorSummaryResponse",
    "agenerate_doctor_summary",
    "create_doctor_summary_endpoint",
    "create_session_summary_endpoint",
    "create_triage_summary_endpoint",
    "generate_doctor_summary",
    "summary_router",
]
