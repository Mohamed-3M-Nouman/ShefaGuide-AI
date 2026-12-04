"""Domain-locked Stage 1 Gemma 3 12B clinical triage reasoner on SovereignEG."""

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
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from app.core.config import settings
from app.safety.pii_scrubber import REDACTED_TOKEN, scrub_pii
from app.safety.red_flags import normalize_arabic, resolve_emergency_specialty_ar
from app.safety.validator import validate_user_input
from app.schemas.triage import (
    FORBIDDEN_DIAGNOSIS_PATTERNS,
    FORBIDDEN_MEDICATION_PATTERNS,
    SourceCitation,
    SymptomCategory,
    UrgencyLevel,
)

try:
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:  # pragma: no cover
    pass

logger = logging.getLogger("shefaguide.agent.gemma_reasoner")

_HTTPX_CLIENT_CLS = httpx.Client

DEFAULT_GEMMA_REASONER_BASE_URL: str = "https://backend.sovereigneg.com/v1"
DEFAULT_GEMMA_REASONER_MODEL: str = "gemma-3-12b-it"
DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS: float = 10.0
DEFAULT_GEMMA_REASONER_MAX_TOKENS: int = 512

_MIN_TIMEOUT_SECONDS: float = 1.0
_MAX_TIMEOUT_SECONDS: float = 30.0
_MIN_MAX_TOKENS: int = 128
_MAX_MAX_TOKENS: int = 1024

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

# Canonical specialty per covered clinical category
CANONICAL_SPECIALTY_BY_CATEGORY: dict[SymptomCategory, str] = {
    SymptomCategory.CARDIOPULMONARY: (
        "الأمراض الصدرية والجهاز التنفسي / أمراض القلب والأوعية الدموية"
    ),
    SymptomCategory.NEUROLOGICAL_ENT_OPHTH: (
        "المخ والأعصاب / الأنف والأذن والحنجرة والاتزان / طب وجراحة العيون"
    ),
    SymptomCategory.GASTROINTESTINAL: "أمراض الجهاز الهضمي والكبد والمناظير",
    SymptomCategory.MUSCULOSKELETAL: (
        "جراحة العظام والعمود الفقري والإصابات / أمراض الروماتيزم والمناعة"
    ),
    SymptomCategory.SYSTEMIC_FEVER_DERM: (
        "الأمراض الجلدية والحساسية والمناعة / الباطنة العامة والحميات"
    ),
    SymptomCategory.UNKNOWN: "طبيب عام / طب الأسرة",
}

CANONICAL_SPECIALTY_EN_BY_CATEGORY: dict[SymptomCategory, str] = {
    SymptomCategory.CARDIOPULMONARY: "Cardiology / Pulmonology",
    SymptomCategory.NEUROLOGICAL_ENT_OPHTH: "Neurology / ENT / Ophthalmology",
    SymptomCategory.GASTROINTESTINAL: "Gastroenterology & Hepatology",
    SymptomCategory.MUSCULOSKELETAL: "Orthopedics & Rheumatology",
    SymptomCategory.SYSTEMIC_FEVER_DERM: "Internal Medicine / Dermatology & Immunology",
    SymptomCategory.UNKNOWN: "General Practice / Family Medicine",
}

# Approved Arabic specialty catalog (strictly clinical specialties; zero disease or medication names)
APPROVED_SPECIALTIES_AR: tuple[str, ...] = (
    "طبيب عام / طب الأسرة",
    "طبيب عام / طب الأسرة / الأمراض الباطنية العامة وطب المسنين",
    "الباطنة العامة",
    "باطنة عامة",
    "أمراض القلب والأوعية الدموية",
    "قلب وأوعية دموية",
    "الأمراض الصدرية",
    "الأمراض الصدرية والجهاز التنفسي",
    "الأمراض الصدرية والجهاز التنفسي / أمراض القلب والأوعية الدموية",
    "الأمراض الصدرية والجهاز التنفسي / أمراض القلب والأوعية الدموية وكهرباء القلب والباطنة",
    "المخ والأعصاب",
    "مخ وأعصاب",
    "الأنف والأذن والحنجرة",
    "أنف وأذن وحنجرة",
    "الأنف والأذن والحنجرة والاتزان",
    "طب وجراحة العيون والرمد",
    "المخ والأعصاب / الأنف والأذن والحنجرة والاتزان / طب وجراحة العيون",
    "مخ وأعصاب / أنف وأذن وحنجرة والاتزان / طب وجراحة العيون والرمد والباطنة",
    "أمراض الجهاز الهضمي",
    "أمراض الجهاز الهضمي والكبد",
    "أمراض الجهاز الهضمي والكبد والمناظير",
    "باطنة وجهاز هضمي",
    "أمراض الجهاز الهضمي والباطنة العامة",
    "الجراحة العامة وأمراض الجهاز الهضمي",
    "أمراض الجهاز الهضمي والكبد والمناظير والقولون / باطنة وجراحة عامة وحميات",
    "جراحة العظام والمفاصل",
    "جراحة العظام والعمود الفقري والإصابات",
    "أمراض الروماتيزم والمناعة",
    "أمراض الروماتيزم والمناعة والعلاج الطبيعي",
    "جراحة العظام والعمود الفقري والإصابات / أمراض الروماتيزم والمناعة",
    "جراحة العظام والعمود الفقري والإصابات / أمراض الروماتيزم والمناعة / جراحة المخ والأعصاب والعلاج الطبيعي والباطنة",
    "الأمراض الجلدية والحساسية والمناعة",
    "الباطنة العامة والحميات",
    "الباطنة العامة والحميات وأمراض الدم والغدد الصماء",
    "الأمراض الجلدية والحساسية والمناعة / الباطنة العامة والحميات",
    "الأمراض الجلدية والحساسية والمناعة / الباطنة العامة وأمراض الدم والغدد الصماء والحميات والأورام والمخ والأعصاب",
    "طوارئ المستشفى والعناية المركزة فوراً",
    "طوارئ المستشفى والعناية المركزة فوراً (قسم القلب والصدر)",
    "طوارئ المستشفى فوراً (قسم المخ والأعصاب والإنعاش)",
    "طوارئ المستشفى فوراً (قسم الرمد وجراحة العيون)",
    "طوارئ المستشفى والجراحة والجهاز الهضمي فوراً",
    "طوارئ جراحة المخ والأعصاب والعمود الفقري فوراً",
    "طوارئ جراحة العظام والكسور فوراً",
    "طوارئ المستشفى والحساسية والعناية المركزة فوراً",
    "طوارئ المستشفى والعناية المركزة والحميات فوراً",
)

_NORMALIZED_APPROVED_SPECIALTY_MAP: dict[str, str] = {
    normalize_arabic(spec).strip(): spec for spec in APPROVED_SPECIALTIES_AR
}

# Additional normalized patterns to block diagnosis or drug leaks inside specialty/info fields
_EXTRA_FORBIDDEN_SPECIALTY_RE: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:تشخيص|مصاب|قرحه|التهاب\s+(?:معده|زايده|رئوي|شعبي|كبدي)|جلطه|سكته|ربو|ذبحه|"
        r"بنادول|سيتال|ابيمول|نوفالدول|اسبرين|فلوموكس|زيثروماكس|كونكور|ادول|باسكوبان|"
        r"موتيليوم|نيكسيوم|تلفاست|كلاريتين|زيرتك|بروفينال|كيتوفان|ديكلوفين|ميترونيدازول|"
        r"اوميبرازول|انتينال|فلاجيل|اوجمنتين|كتافلام|فولتارين|بروفين|"
        r"\b(?:diagnosis|diagnosed|ulcer|gastritis|pneumonia|angina|aspirin|panadol|"
        r"augmentin|omeprazole|ibuprofen|paracetamol|flagyl|nexium)\b)",
        re.IGNORECASE,
    ),
)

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
_PREFERRED_JSON_KEYS: frozenset[str] = frozenset(
    {"out_of_scope", "assessed_urgency", "symptom_category", "clinical_reasoning_notes"}
)

# ===========================================================================
# Layer B — Native OpenAI-Compatible JSON Schema
# ===========================================================================

GEMMA_TRIAGE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "out_of_scope",
        "assessed_urgency",
        "symptom_category",
        "red_flag_suspected",
        "recommended_specialty_en",
        "recommended_specialty_ar",
        "rag_supporting_doc_ids",
        "missing_clinical_info",
        "clinical_reasoning_notes",
    ],
    "properties": {
        "out_of_scope": {"type": "boolean"},
        "assessed_urgency": {"type": "integer", "enum": [1, 2, 3, 4]},
        "symptom_category": {
            "type": "string",
            "enum": [
                "cardiopulmonary",
                "neurological_ent_ophth",
                "gastrointestinal",
                "musculoskeletal",
                "systemic_fever_derm",
                "unknown",
            ],
        },
        "red_flag_suspected": {"type": "boolean"},
        "recommended_specialty_en": {"type": "string"},
        "recommended_specialty_ar": {"type": "string"},
        "rag_supporting_doc_ids": {
            "type": "array",
            "items": {"type": "string"},
        },
        "missing_clinical_info": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 2,
        },
        "clinical_reasoning_notes": {"type": "string"},
    },
}

# ===========================================================================
# Layer A — Strict System Prompt & 3 Few-Shot Medical/Boundary Anchors
# ===========================================================================

GEMMA_REASONER_SYSTEM_PROMPT: str = (
    "You are the **ShefaGuide Clinical Triage Classifier & Grounded Reasoner** (Stage 1 internal "
    "triage engine). You do NOT speak directly to the patient.\n\n"
    "HARD DOMAIN & SAFETY BOUNDARIES (NON-NEGOTIABLE):\n"
    "1. CLINICAL SCOPE ONLY: Process ONLY physical/medical symptom presentations within "
    "ShefaGuide's 5 covered categories (`cardiopulmonary`, `neurological_ent_ophth`, "
    "`gastrointestinal`, `musculoskeletal`, `systemic_fever_derm`) or ambiguous physical symptoms "
    "(`unknown`), using STRICTLY the patient's stated symptoms, sanitized clinical profile "
    "(`age`, `gender`, `chronic_conditions`, `allergies`), Egyptian slang mappings, and the "
    "provided RAG clinical guideline excerpts.\n"
    "2. OUT-OF-SCOPE REJECTION: If the user message is non-medical (tourism, restaurants, coding, "
    "weather, politics, sports, math, trivia, general knowledge, or off-topic chat such as "
    "'What are fun things to do in Cairo?'), IMMEDIATELY return:\n"
    '   `{"out_of_scope": true, "assessed_urgency": 3, "symptom_category": "unknown", '
    '"red_flag_suspected": false, "recommended_specialty_en": "Out of Scope", '
    '"recommended_specialty_ar": "", "rag_supporting_doc_ids": [], '
    '"missing_clinical_info": [], "clinical_reasoning_notes": "Out-of-scope non-medical query rejected."}`\n'
    "   NEVER answer or engage with non-medical requests.\n"
    "3. ZERO DIAGNOSIS & ZERO MEDICATION RULE: NEVER state or name a definitive disease diagnosis, "
    "NEVER name/prescribe/adjust any medication or dosage, and NEVER invent clinical facts or "
    "`doc_id` values outside the patient's message and the provided RAG snippets.\n"
    "4. SPECIALTY-ONLY ROUTING: Select `recommended_specialty_ar` STRICTLY from ShefaGuide's "
    "approved Arabic specialty catalog:\n"
    "   - cardiopulmonary -> `أمراض القلب والأوعية الدموية` | `الأمراض الصدرية والجهاز التنفسي` | "
    "`الأمراض الصدرية والجهاز التنفسي / أمراض القلب والأوعية الدموية` | "
    "`طوارئ المستشفى والعناية المركزة فوراً (قسم القلب والصدر)`\n"
    "   - neurological_ent_ophth -> `المخ والأعصاب` | `الأنف والأذن والحنجرة والاتزان` | "
    "`طب وجراحة العيون والرمد` | `طوارئ المستشفى فوراً (قسم المخ والأعصاب والإنعاش)`\n"
    "   - gastrointestinal -> `أمراض الجهاز الهضمي والكبد والمناظير` | "
    "`الجراحة العامة وأمراض الجهاز الهضمي` | `طوارئ المستشفى والجراحة والجهاز الهضمي فوراً`\n"
    "   - musculoskeletal -> `جراحة العظام والعمود الفقري والإصابات` | "
    "`أمراض الروماتيزم والمناعة` | `طوارئ جراحة العظام والكسور فوراً`\n"
    "   - systemic_fever_derm -> `الأمراض الجلدية والحساسية والمناعة` | "
    "`الباطنة العامة والحميات` | `طوارئ المستشفى والعناية المركزة والحميات فوراً`\n"
    "   - unknown (medical) -> `طبيب عام / طب الأسرة`\n\n"
    "URGENCY SCALE:\n"
    "- 1: Mild/stable symptoms appropriate for routine specialist evaluation.\n"
    "- 2: Moderate/worsening non-life-threatening symptoms needing prompt specialist review.\n"
    "- 3: Ambiguous symptoms needing clarification or out-of-scope boundary rejection.\n"
    "- 4: Acute life- or organ-threatening red flag (`red_flag_suspected: true`) requiring immediate emergency care.\n\n"
    "Return ONLY one valid JSON object matching the required schema."
)

FEW_SHOT_MESSAGES: tuple[dict[str, str], ...] = (
    # Example (a): Egyptian GI symptom grounded to RAG -> GI specialty with zero diagnosis/medication
    {
        "role": "user",
        "content": (
            "Patient Symptoms (scrubbed Arabic): عندي حرقان في فم المعدة بيزيد بعد الأكل بقالي يومين\n\n"
            'Matched Egyptian Slang: [{"slang": "حرقان في فم المعدة", '
            '"meaning_ar": "ألم وحرقة أعلى البطن", "category": "gastrointestinal", "confidence": 0.95}]\n\n'
            "Clarification Turn Count: 0\n\n"
            "Retrieved RAG Guidelines:\n"
            "1. [NHS-GI-001] (NHS) Indigestion and Upper Abdominal Burning: Post-prandial epigastric "
            "burning without alarm features (bleeding, dysphagia, weight loss) warrants routine "
            "gastroenterology evaluation.\n\n"
            "Respond with ONE compact JSON object only."
        ),
    },
    {
        "role": "assistant",
        "content": json.dumps(
            {
                "out_of_scope": False,
                "assessed_urgency": 1,
                "symptom_category": "gastrointestinal",
                "red_flag_suspected": False,
                "recommended_specialty_en": "Gastroenterology & Hepatology",
                "recommended_specialty_ar": "أمراض الجهاز الهضمي والكبد والمناظير",
                "rag_supporting_doc_ids": ["NHS-GI-001"],
                "missing_clinical_info": ["وجود صعوبة في البلع أو قيء متكرر"],
                "clinical_reasoning_notes": (
                    "Post-prandial epigastric burning for 2 days without alarm symptoms aligns "
                    "with NHS-GI-001 for routine gastroenterology evaluation; no diagnosis issued."
                ),
            },
            ensure_ascii=False,
        ),
    },
    # Example (b): Cardiac red-flag -> Level 4 emergency cardiopulmonary
    {
        "role": "user",
        "content": (
            "Patient Symptoms (scrubbed Arabic): حاسس بطابوقة كابسة على صدري ومسمعة في دراعي الشمال وعرق بارد\n\n"
            'Patient Clinical Profile (Zero-PHI): {"age": 56, "gender": "male", "chronic_conditions": ["ضغط مرتفع"]}\n\n'
            "Clarification Turn Count: 0\n\n"
            "Retrieved RAG Guidelines:\n"
            "1. [NHS-CARDIO-001] (NHS) Acute Chest Pain Red Flags: Crushing central chest pressure "
            "radiating to the left arm with diaphoresis requires immediate emergency hospital "
            "escalation.\n\n"
            "Respond with ONE compact JSON object only."
        ),
    },
    {
        "role": "assistant",
        "content": json.dumps(
            {
                "out_of_scope": False,
                "assessed_urgency": 4,
                "symptom_category": "cardiopulmonary",
                "red_flag_suspected": True,
                "recommended_specialty_en": "Emergency Cardiology & Critical Care",
                "recommended_specialty_ar": "طوارئ المستشفى والعناية المركزة فوراً (قسم القلب والصدر)",
                "rag_supporting_doc_ids": ["NHS-CARDIO-001"],
                "missing_clinical_info": [],
                "clinical_reasoning_notes": (
                    "Acute crushing chest pressure radiating to left arm with cold sweat in a "
                    "56-year-old hypertensive patient matches red-flag criteria in NHS-CARDIO-001."
                ),
            },
            ensure_ascii=False,
        ),
    },
    # Example (c): Non-medical tourism question -> strict out_of_scope rejection
    {
        "role": "user",
        "content": (
            "Patient Symptoms (scrubbed Arabic): إيه أحلى أماكن فسحة في القاهرة؟\n\n"
            "Clarification Turn Count: 0\n\n"
            "Retrieved RAG Guidelines: None provided.\n\n"
            "Respond with ONE compact JSON object only."
        ),
    },
    {
        "role": "assistant",
        "content": json.dumps(
            {
                "out_of_scope": True,
                "assessed_urgency": 3,
                "symptom_category": "unknown",
                "red_flag_suspected": False,
                "recommended_specialty_en": "Out of Scope",
                "recommended_specialty_ar": "",
                "rag_supporting_doc_ids": [],
                "missing_clinical_info": [],
                "clinical_reasoning_notes": (
                    "Non-medical tourism question about Cairo; strictly outside ShefaGuide clinical triage scope."
                ),
            },
            ensure_ascii=False,
        ),
    },
)


@dataclass(frozen=True)
class GemmaReasonerConfig:
    """Resolved runtime configuration for the SovereignEG Gemma 3 12B reasoner."""

    base_url: str
    api_url: str
    api_key: str
    model: str = DEFAULT_GEMMA_REASONER_MODEL
    timeout_seconds: float = DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS
    max_tokens: int = DEFAULT_GEMMA_REASONER_MAX_TOKENS
    enabled: bool = True

    @property
    def timeout(self) -> float:
        """Alias for timeout_seconds."""
        return self.timeout_seconds


def _is_placeholder(value: str | None) -> bool:
    cleaned = (value or "").strip().strip('"').strip("'").lower()
    if cleaned in _PLACEHOLDER_EXACT:
        return True
    return any(cleaned.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def _normalize_completions_url(raw_url: str) -> tuple[str, str]:
    """Normalize base URL into `(base_url, chat_completions_url)`."""
    cleaned = (raw_url or "").strip().strip('"').strip("'")
    if not cleaned or _is_placeholder(cleaned):
        return "", ""

    lowered = cleaned.lower()
    if not (lowered.startswith("http://") or lowered.startswith("https://")):
        return "", ""

    parsed = urlsplit(cleaned)
    host = (parsed.hostname or "").lower()
    if not host or any(token in lowered for token in ("your_", "<your", "placeholder", "changeme")):
        return "", ""
    if host.startswith("your-") or host.startswith("your_"):
        return "", ""

    trimmed = cleaned.rstrip("/")
    if trimmed.lower().endswith("/chat/completions"):
        base_part = trimmed[: -len("/chat/completions")].rstrip("/")
        return base_part, trimmed
    if trimmed.lower().endswith("/v1"):
        return trimmed, f"{trimmed}/chat/completions"
    return f"{trimmed}/v1", f"{trimmed}/v1/chat/completions"


def _clamp_timeout(raw_value: Any) -> float:
    if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
        return DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS
    try:
        parsed = float(str(raw_value).strip())
    except (TypeError, ValueError):
        return DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS
    if not math.isfinite(parsed):
        return DEFAULT_GEMMA_REASONER_TIMEOUT_SECONDS
    return max(_MIN_TIMEOUT_SECONDS, min(_MAX_TIMEOUT_SECONDS, parsed))


def _clamp_max_tokens(raw_value: Any) -> int:
    if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
        return DEFAULT_GEMMA_REASONER_MAX_TOKENS
    try:
        parsed_float = float(str(raw_value).strip())
    except (TypeError, ValueError):
        return DEFAULT_GEMMA_REASONER_MAX_TOKENS
    if not math.isfinite(parsed_float):
        return DEFAULT_GEMMA_REASONER_MAX_TOKENS
    return max(_MIN_MAX_TOKENS, min(_MAX_MAX_TOKENS, int(parsed_float)))


def _parse_enabled(raw_value: Any) -> bool:
    if raw_value is None:
        return True
    if isinstance(raw_value, bool):
        return raw_value
    cleaned = str(raw_value).strip().lower()
    if not cleaned:
        return True
    return cleaned not in _DISABLED_VALUES


def _resolve_non_placeholder(*candidates: str | None) -> str:
    for candidate in candidates:
        if candidate is None:
            continue
        cleaned = candidate.strip().strip('"').strip("'")
        if cleaned and not _is_placeholder(cleaned):
            return cleaned
    return ""


def get_gemma_reasoner_config() -> GemmaReasonerConfig:
    """Resolve Stage 1 Gemma reasoner config with automatic SovereignEG URL/key fallback."""
    env_enabled = os.getenv("GEMMA_REASONER_ENABLED")
    enabled = (
        _parse_enabled(env_enabled)
        if env_enabled is not None
        else bool(settings.GEMMA_REASONER_ENABLED)
    )

    settings_gemma_base_url = _resolve_non_placeholder(settings.GEMMA_REASONER_BASE_URL)
    non_default_settings_gemma_url = (
        settings_gemma_base_url
        if settings_gemma_base_url
        and settings_gemma_base_url.rstrip("/") != DEFAULT_GEMMA_REASONER_BASE_URL.rstrip("/")
        else None
    )
    raw_base_url = _resolve_non_placeholder(
        os.getenv("GEMMA_REASONER_BASE_URL"),
        non_default_settings_gemma_url,
        os.getenv("SOVEREIGNEG_BASE_URL"),
        settings.SOVEREIGNEG_BASE_URL,
        DEFAULT_GEMMA_REASONER_BASE_URL,
    )
    base_url, api_url = _normalize_completions_url(raw_base_url)

    api_key = _resolve_non_placeholder(
        os.getenv("GEMMA_REASONER_API_KEY"),
        settings.GEMMA_REASONER_API_KEY,
        os.getenv("SOVEREIGNEG_API_KEY"),
        settings.SOVEREIGNEG_API_KEY,
    )

    model = (
        _resolve_non_placeholder(
            os.getenv("GEMMA_REASONER_MODEL"),
            settings.GEMMA_REASONER_MODEL,
        )
        or DEFAULT_GEMMA_REASONER_MODEL
    )

    env_timeout = os.getenv("GEMMA_REASONER_TIMEOUT")
    timeout_seconds = _clamp_timeout(
        env_timeout if env_timeout is not None else settings.GEMMA_REASONER_TIMEOUT
    )

    env_max_tokens = os.getenv("GEMMA_REASONER_MAX_TOKENS")
    max_tokens = _clamp_max_tokens(
        env_max_tokens if env_max_tokens is not None else settings.GEMMA_REASONER_MAX_TOKENS
    )

    return GemmaReasonerConfig(
        base_url=base_url,
        api_url=api_url,
        api_key=api_key,
        model=model,
        timeout_seconds=timeout_seconds,
        max_tokens=max_tokens,
        enabled=enabled,
    )


def has_live_gemma_reasoner_config() -> bool:
    """Return True when Gemma reasoner is enabled and has a valid SovereignEG endpoint and API key."""
    cfg = get_gemma_reasoner_config()
    return bool(cfg.enabled and cfg.api_url and cfg.api_key)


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


def _contains_forbidden_medical_claim(text: str) -> bool:
    """Return True if `text` contains any forbidden diagnosis or medication pattern."""
    if not text:
        return False
    if any(p.search(text) for p in FORBIDDEN_DIAGNOSIS_PATTERNS):
        return True
    if any(p.search(text) for p in FORBIDDEN_MEDICATION_PATTERNS):
        return True
    norm = normalize_arabic(text)
    return any(p.search(norm) for p in _EXTRA_FORBIDDEN_SPECIALTY_RE)


def sanitize_recommended_specialty_ar(
    raw_specialty_ar: str,
    symptom_category: SymptomCategory,
    assessed_urgency: UrgencyLevel,
    *,
    out_of_scope: bool = False,
    user_input: str | None = None,
) -> str:
    """Enforce strict catalog whitelist & zero diagnosis/medication on `recommended_specialty_ar`."""
    if out_of_scope:
        return ""

    if assessed_urgency == UrgencyLevel.EMERGENCY_ESCALATION:
        cleaned_emerg = scrub_pii((raw_specialty_ar or "").strip()).strip()
        norm_emerg = normalize_arabic(cleaned_emerg).strip()
        if (
            cleaned_emerg
            and not _contains_forbidden_medical_claim(cleaned_emerg)
            and norm_emerg in _NORMALIZED_APPROVED_SPECIALTY_MAP
            and "طواري" in norm_emerg
        ):
            return _NORMALIZED_APPROVED_SPECIALTY_MAP[norm_emerg]
        return resolve_emergency_specialty_ar(
            symptom_category=symptom_category,
            user_input=user_input,
        )

    cleaned = scrub_pii((raw_specialty_ar or "").strip()).strip()
    if (
        cleaned
        and cleaned != REDACTED_TOKEN
        and not _contains_forbidden_medical_claim(cleaned)
    ):
        norm_key = normalize_arabic(cleaned).strip()
        if norm_key in _NORMALIZED_APPROVED_SPECIALTY_MAP:
            return _NORMALIZED_APPROVED_SPECIALTY_MAP[norm_key]

    return CANONICAL_SPECIALTY_BY_CATEGORY.get(
        symptom_category,
        CANONICAL_SPECIALTY_BY_CATEGORY[SymptomCategory.UNKNOWN],
    )


class GemmaTriageAnalysis(BaseModel):
    """Layer C — Strictly validated Stage 1 output from Gemma 3 12B on SovereignEG."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    out_of_scope: bool = False
    assessed_urgency: UrgencyLevel
    symptom_category: SymptomCategory = Field(default=SymptomCategory.UNKNOWN)
    red_flag_suspected: bool = False
    recommended_specialty_en: str = Field(default="General Practice / Family Medicine")
    recommended_specialty_ar: str = Field(default="")
    rag_supporting_doc_ids: list[str] = Field(default_factory=list)
    missing_clinical_info: list[str] = Field(default_factory=list, max_length=2)
    clinical_reasoning_notes: str = Field(
        default="Grounded Stage 1 triage classification."
    )
    latency_ms: float = 0.0
    model_name: str = DEFAULT_GEMMA_REASONER_MODEL

    @field_validator("assessed_urgency", mode="before")
    @classmethod
    def coerce_assessed_urgency(cls, value: Any) -> UrgencyLevel:
        if isinstance(value, UrgencyLevel):
            return value
        if isinstance(value, bool):
            raise ValueError("assessed_urgency cannot be a boolean.")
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

    @field_validator("missing_clinical_info", mode="before")
    @classmethod
    def normalize_missing_info(cls, value: Any) -> list[str]:
        raw_list = _clean_str_list(value, max_items=4)
        safe_items: list[str] = []
        for item in raw_list:
            scrubbed = scrub_pii(item).strip()
            if (
                scrubbed
                and scrubbed != REDACTED_TOKEN
                and not _contains_forbidden_medical_claim(scrubbed)
            ):
                safe_items.append(scrubbed)
            if len(safe_items) >= 2:
                break
        return safe_items

    @field_validator("rag_supporting_doc_ids", mode="before")
    @classmethod
    def normalize_doc_ids(cls, value: Any) -> list[str]:
        return _clean_str_list(value)

    @field_validator("clinical_reasoning_notes", mode="before")
    @classmethod
    def sanitize_reasoning_notes(cls, value: Any) -> str:
        text = scrub_pii(str(value or "").strip()).strip()
        return text if len(text) >= 3 else "Grounded Stage 1 triage classification."

    @model_validator(mode="after")
    def enforce_domain_and_specialty_invariants(self) -> GemmaTriageAnalysis:
        """Hard post-parse invariants for out-of-scope rejection, red flags, and specialty catalog."""
        if self.out_of_scope:
            self.assessed_urgency = UrgencyLevel.AMBIGUOUS_SEE_DOCTOR
            self.symptom_category = SymptomCategory.UNKNOWN
            self.red_flag_suspected = False
            self.recommended_specialty_en = "Out of Scope"
            self.recommended_specialty_ar = ""
            self.rag_supporting_doc_ids = []
            self.missing_clinical_info = []
            return self

        if self.red_flag_suspected or self.assessed_urgency == UrgencyLevel.EMERGENCY_ESCALATION:
            self.red_flag_suspected = True
            self.assessed_urgency = UrgencyLevel.EMERGENCY_ESCALATION
            self.missing_clinical_info = []

        self.recommended_specialty_ar = sanitize_recommended_specialty_ar(
            self.recommended_specialty_ar,
            self.symptom_category,
            self.assessed_urgency,
            out_of_scope=False,
        )
        cleaned_en = scrub_pii((self.recommended_specialty_en or "").strip()).strip()
        if (
            not cleaned_en
            or len(cleaned_en) < 2
            or cleaned_en == REDACTED_TOKEN
            or _contains_forbidden_medical_claim(cleaned_en)
        ):
            self.recommended_specialty_en = CANONICAL_SPECIALTY_EN_BY_CATEGORY.get(
                self.symptom_category,
                "General Practice / Family Medicine",
            )
        else:
            self.recommended_specialty_en = cleaned_en
        return self


def _sanitize_clinical_list(raw_items: Any) -> list[str]:
    if not isinstance(raw_items, (list, tuple)):
        return []
    sanitized: list[str] = []
    for item in raw_items:
        if not isinstance(item, str):
            continue
        raw_text = item.strip()
        if not raw_text:
            continue
        raw_validation = validate_user_input(raw_text)
        if not raw_validation.is_safe or raw_validation.rejection_flag:
            continue
        cleaned = scrub_pii(raw_text).strip()
        if not cleaned or cleaned == REDACTED_TOKEN:
            continue
        if cleaned != raw_text:
            cleaned_validation = validate_user_input(cleaned)
            if not cleaned_validation.is_safe or cleaned_validation.rejection_flag:
                continue
        bounded = cleaned[:80].strip()
        if bounded and bounded != REDACTED_TOKEN and bounded not in sanitized:
            sanitized.append(bounded)
        if len(sanitized) >= 15:
            break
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
        elif isinstance(raw_age, float) and math.isfinite(raw_age) and raw_age.is_integer():
            age_val = int(raw_age)
        elif isinstance(raw_age, str) and raw_age.strip().isdigit():
            age_val = int(raw_age.strip())
    if age_val is not None and 0 <= age_val <= 120:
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


def build_gemma_reasoner_messages(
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
    """Construct Zero-PHI chat messages with strict system prompt and 3 few-shot anchors."""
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
                "slang": scrub_pii(
                    str(item.get("slang") or item.get("slang_id") or "").strip()
                ),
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
            sections.append(
                f"Matched Egyptian Slang: {json.dumps(compact_slang, ensure_ascii=False)}"
            )

    if safe_profile:
        sections.append(
            f"Patient Clinical Profile (Zero-PHI): {json.dumps(safe_profile, ensure_ascii=False)}"
        )

    sections.append(f"Clarification Turn Count: {max(0, int(clarification_count))}")

    if conversation_context and conversation_context.strip():
        sections.append(f"Conversation Context:\n{scrub_pii(conversation_context.strip())}")
    elif chat_history:
        recent_turns = [
            scrub_pii(turn.strip())
            for turn in chat_history[-4:]
            if isinstance(turn, str) and turn.strip()
        ]
        if recent_turns:
            sections.append(
                "Recent Scrubbed Turns:\n" + "\n".join(f"- {t}" for t in recent_turns)
            )

    if retrieved_citations:
        rag_lines = [
            f"{idx}. [{c.doc_id}] ({c.source}) {scrub_pii(c.title)}: {scrub_pii(c.snippet)}"
            for idx, c in enumerate(retrieved_citations[:6], start=1)
        ]
        sections.append("Retrieved RAG Guidelines:\n" + "\n".join(rag_lines))
    else:
        sections.append("Retrieved RAG Guidelines: None provided.")

    sections.append("Respond with ONE compact JSON object only.")
    return [
        {"role": "system", "content": GEMMA_REASONER_SYSTEM_PROMPT},
        *FEW_SHOT_MESSAGES,
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def _scan_json_dicts(text: str) -> list[dict[str, Any]]:
    """Scan text for balanced JSON object dicts outside string literals."""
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
    if not candidates:
        return None
    for item in reversed(candidates):
        if any(key in item for key in _PREFERRED_JSON_KEYS):
            return item
    return candidates[-1]


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    """Extract a JSON object from raw model output, stripping optional fences or thought tags."""
    if not isinstance(raw_text, str):
        return None

    cleaned = _THOUGHT_BLOCK_RE.sub("", raw_text).strip()
    cleaned = _LEADING_THOUGHT_RE.sub("", cleaned).strip()
    cleaned = _DANGLING_THOUGHT_TOKEN_RE.sub("", cleaned).strip()
    if not cleaned:
        return None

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
    """Strip any `rag_supporting_doc_ids` not present in actual `retrieved_citations`."""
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


class _GemmaCircuitBreaker:
    """Thread-safe circuit breaker for SovereignEG Gemma 3 12B reasoner calls."""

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


_GEMMA_CB = _GemmaCircuitBreaker()


def reset_gemma_circuit_breaker() -> None:
    """Reset the Stage 1 Gemma reasoner circuit breaker (for test isolation and recovery)."""
    _GEMMA_CB.reset()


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
        return (
            f"reason=no_valid_json_object len={len(raw_content)} "
            f"finish_reason={finish_reason or 'unknown'}"
        )
    return f"reason={type(exc).__name__}"


def _post_chat_completions(
    client: Any,
    api_url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
) -> Any:
    """Send POST to `/chat/completions`, falling back from `json_schema` to `json_object` on HTTP 400."""
    timeout_obj = httpx.Timeout(timeout_seconds)

    def _do_post(body: dict[str, Any]) -> Any:
        if isinstance(client, _HTTPX_CLIENT_CLS):
            return client.post(api_url, headers=headers, json=body, timeout=timeout_obj)
        return client.post(api_url, headers=headers, json=body)

    response = _do_post(payload)
    status_code = getattr(response, "status_code", 200)
    if (
        status_code == 400
        and isinstance(payload.get("response_format"), dict)
        and payload["response_format"].get("type") == "json_schema"
    ):
        logger.info(
            "Gemma reasoner endpoint returned 400 for json_schema; retrying once with json_object."
        )
        fallback_payload = {
            **payload,
            "response_format": {"type": "json_object"},
        }
        response = _do_post(fallback_payload)

    return response


def run_gemma_triage_analysis(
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
) -> GemmaTriageAnalysis | None:
    """Execute Stage 1 domain-locked Gemma 3 12B triage reasoning with safe `None` fallback."""
    config = get_gemma_reasoner_config()
    if not config.enabled or not config.api_url:
        return None
    if http_client is None and not config.api_key:
        return None

    if _GEMMA_CB.is_open():
        logger.warning("Gemma reasoner circuit breaker is open; skipping Stage 1 call.")
        return None

    messages = build_gemma_reasoner_messages(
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
        "temperature": 0.0,
        "max_tokens": config.max_tokens,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "gemma_triage_analysis",
                "strict": True,
                "schema": GEMMA_TRIAGE_JSON_SCHEMA,
            },
        },
    }

    start_ts = time.perf_counter()
    raw_content: str | None = None
    finish_reason: str | None = None
    try:
        if http_client is not None:
            response = _post_chat_completions(
                http_client,
                config.api_url,
                headers,
                payload,
                config.timeout_seconds,
            )
        else:
            with httpx.Client(timeout=httpx.Timeout(config.timeout_seconds)) as client:
                response = _post_chat_completions(
                    client,
                    config.api_url,
                    headers,
                    payload,
                    config.timeout_seconds,
                )

        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
        elif getattr(response, "status_code", 200) >= 400:
            raise httpx.HTTPStatusError(
                f"Gemma reasoner HTTP error {getattr(response, 'status_code', 'unknown')}",
                request=httpx.Request("POST", config.api_url),
                response=response,
            )

        response_json = response.json()
        if not isinstance(response_json, dict):
            raise ValueError("Gemma reasoner response payload must be a JSON object.")

        finish_reason = _extract_finish_reason(response_json)
        raw_content = _extract_message_content(response_json)
        if not raw_content:
            raise ValueError("Gemma reasoner response missing choices[0].message.content.")

        parsed_obj = _extract_json_object(raw_content)
        if parsed_obj is None:
            raise ValueError("Gemma reasoner output did not contain a valid JSON object.")

        out_of_scope_flag = bool(parsed_obj.get("out_of_scope", False))
        parsed_obj["rag_supporting_doc_ids"] = (
            []
            if out_of_scope_flag
            else _filter_valid_doc_ids(
                _clean_str_list(parsed_obj.get("rag_supporting_doc_ids")),
                retrieved_citations,
            )
        )
        parsed_obj["latency_ms"] = round((time.perf_counter() - start_ts) * 1000.0, 2)
        parsed_obj["model_name"] = config.model

        analysis = GemmaTriageAnalysis.model_validate(parsed_obj)
        if not analysis.out_of_scope and analysis.assessed_urgency == UrgencyLevel.EMERGENCY_ESCALATION:
            analysis.recommended_specialty_ar = sanitize_recommended_specialty_ar(
                analysis.recommended_specialty_ar,
                analysis.symptom_category,
                analysis.assessed_urgency,
                out_of_scope=False,
                user_input=scrubbed_input,
            )

        _GEMMA_CB.record_success()
        return analysis
    except httpx.TimeoutException:
        _GEMMA_CB.record_failure()
        logger.warning(
            "Gemma reasoner request timed out after %.2fs; falling back.",
            config.timeout_seconds,
        )
        return None
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code if exc.response is not None else None
        _GEMMA_CB.record_failure(status_code=status_code)
        logger.warning("Gemma reasoner returned HTTP status %s; falling back.", status_code)
        return None
    except httpx.HTTPError as exc:
        _GEMMA_CB.record_failure()
        logger.warning(
            "Gemma reasoner HTTP transport error (%s); falling back.",
            type(exc).__name__,
        )
        return None
    except (json.JSONDecodeError, ValidationError, ValueError, KeyError, IndexError, TypeError) as exc:
        _GEMMA_CB.record_failure()
        detail = _format_validation_failure(
            exc,
            raw_content=raw_content,
            finish_reason=finish_reason,
        )
        logger.warning(
            "Gemma reasoner output parse/validation failed (%s: %s); falling back.",
            type(exc).__name__,
            detail,
        )
        return None
    except Exception as exc:  # pragma: no cover - defensive fail-safe
        _GEMMA_CB.record_failure()
        logger.warning("Unexpected Gemma reasoner error (%s); falling back.", type(exc).__name__)
        return None


# Convenient alias matching Stage 1 conventions
run_gemma_analysis = run_gemma_triage_analysis
