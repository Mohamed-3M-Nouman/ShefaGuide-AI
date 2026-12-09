"""Cumulative multi-turn clinical state extraction and merging (Zero-PHI).

Extracts confirmed symptoms, ruled-out symptoms, symptom timeline, and
triggers/relievers from scrubbed user input, and merges them incrementally
across conversation turns without ever storing raw PII/PHI.
"""

from __future__ import annotations

import re
from typing import Any

from app.safety.pii_scrubber import scrub_pii
from app.safety.red_flags import normalize_arabic

# Negation prefixes in Egyptian Arabic that mark a symptom as ruled out.
_NEGATION_PREFIXES = (
    "مفيش",
    "مافيش",
    "ما فيش",
    "مش",
    "معنديش",
    "ماعنديش",
    "بدون",
    "من غير",
    "لا يوجد",
    "لا أعاني",
    "لا أشعر",
    "مفيهاش",
    "لأ",
    "لا",
)

_NEGATION_RE = re.compile(
    r"(?:مفيش|مافيش|ما\s+فيش|مش\s+عندي|معنديش|ماعنديش|بدون|من\s+غير|لا\s+يوجد|"
    r"لا\s+أعاني\s+من|لا\s+أشعر\s+بـ?|مفيهاش)\s+(.+)",
    re.IGNORECASE,
)

# Common Egyptian Arabic symptom/body-part terms to recognize as clinical findings.
_SYMPTOM_TERMS = (
    "صداع",
    "وجع",
    "ألم",
    "حرقان",
    "حرقة",
    "غثيان",
    "قيء",
    "إسهال",
    "إمساك",
    "دوخة",
    "دوار",
    "سخونة",
    "حرارة",
    "حمى",
    "كحة",
    "سعال",
    "ضيق نفس",
    "كرشة نفس",
    "تعب",
    "إرهاق",
    "تورم",
    "احمرار",
    "طفح",
    "حكة",
    "تنميل",
    "ضعف",
    "دغدغة",
    "بلغم",
    "عرق",
    "تعرق",
    "غشي",
    "إغماء",
    "تشنج",
    "رعشة",
    "برودة",
    "برودة الأطراف",
)

# Timeline cue terms.
_TIMELINE_CUES = (
    "من امتى",
    "منذ",
    "بقال",
    "بدأت",
    "بدأت من",
    "فجأة",
    "مفاجئ",
    "منذ الصباح",
    "منذ الأمس",
    "منذ فترة",
    "ساعات",
    "أيام",
    "أسابيع",
    "شهور",
    "سنوات",
)

# Trigger / reliever cue terms.
_TRIGGER_CUES = (
    "بعد الأكل",
    "قبل الأكل",
    "مع المجهود",
    "بعد المجهود",
    "في الليل",
    "في الصباح",
    "مع التوتر",
    "مع البرد",
    "مع الحرارة",
    "عند الاستلقاء",
    "عند الجلوس",
    "عند الوقوف",
    "الأكل الدسم",
    "الأكل الحار",
    "المقليات",
    "التدخين",
    "الكافيين",
)
_RELIEVER_CUES = (
    "الراحة",
    "النوم",
    "الشرب",
    "الماء",
    "الدواء",
    "الكمادات",
    "الكمادة",
    "التدليك",
    "الجلوس",
    "الاستلقاء",
    "تجنب",
    "المسكنات",
)


def _normalize_question_key(question: str) -> str:
    return normalize_arabic(question or "").strip("?؟.،! \t\r\n").strip().lower()


def _normalize_symptom(symptom: str) -> str:
    """Normalize a symptom string for deduplication: strip punctuation/whitespace, normalize Arabic."""
    return normalize_arabic(symptom or "").strip("،.،!؟? \t\r\n").strip().lower()


def deduplicate_symptoms(symptoms: list[str]) -> list[str]:
    """Order-preserving deduplication of symptoms.

    Removes exact duplicates (after normalization) and substrings: if one symptom
    is contained within another (e.g. "وجع" vs "وجع في بطني"), the shorter form is
    dropped in favor of the more specific one, keeping the first occurrence order.
    """
    seen: set[str] = set()
    merged: list[str] = []
    for s in symptoms:
        if not s or not s.strip():
            continue
        key = _normalize_symptom(s)
        if not key:
            continue
        # Skip if this symptom is a substring of an already-kept symptom.
        if any(key in existing_key for existing_key in seen):
            continue
        # Remove any previously-kept symptom that is a substring of this one.
        merged = [m for m in merged if _normalize_symptom(m) not in key]
        seen = {_normalize_symptom(m) for m in merged}
        seen.add(key)
        merged.append(s.strip())
    return merged


def _is_negated(text: str) -> bool:
    """Return True if `text` is preceded by an Arabic negation marker."""
    norm = normalize_arabic(text or "")
    for prefix in _NEGATION_PREFIXES:
        if norm.startswith(prefix) or f" {prefix} " in norm or norm.endswith(f" {prefix}"):
            return True
    return bool(_NEGATION_RE.search(norm))


def _extract_findings(text: str) -> tuple[list[str], list[str]]:
    """Extract confirmed and ruled-out symptom findings from scrubbed Arabic text.

    Returns `(confirmed, ruled_out)` lists of short, normalized finding strings.
    """
    norm = normalize_arabic(text or "")
    confirmed: list[str] = []
    ruled_out: list[str] = []

    # Split into clauses on sentence boundaries.
    clauses = re.split(r"[.،،؛؛!?؟\n|]+", norm)
    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        negated = _is_negated(clause)
        # Find symptom terms in the clause.
        found_terms = [t for t in _SYMPTOM_TERMS if t in clause]
        if not found_terms:
            continue
        finding = "، ".join(found_terms)
        if negated:
            if finding not in ruled_out:
                ruled_out.append(finding)
        else:
            if finding not in confirmed:
                confirmed.append(finding)

    return confirmed, ruled_out


def _extract_timeline(text: str) -> dict[str, Any]:
    """Extract onset/duration/progression cues from scrubbed Arabic text."""
    norm = normalize_arabic(text or "")
    timeline: dict[str, Any] = {
        "onset": None,
        "duration": None,
        "severity": None,
        "progression": None,
    }

    # Onset cues.
    for cue in (
        "فجأة",
        "مفاجئ",
        "منذ",
        "بقال",
        "من امتى",
        "بدأت",
        "امبارح",
        "إمبارح",
        "البارحة",
        "أمس",
    ):
        if cue in norm:
            timeline["onset"] = cue
            break

    # Duration cues (number + unit).
    duration_match = re.search(
        r"(\d+\s*(?:دقيقة|دقائق|ساعة|ساعات|يوم|أيام|ايام|أسبوع|اسبوع|أسابيع|اسابيع|شهر|شهور|أشهر|سنة|سنين|سنوات))",
        norm,
    )
    if duration_match:
        timeline["duration"] = duration_match.group(1)

    # Severity cues.
    for sev in ("شديد", "جامد", "رهيب", "حاد", "خفيف", "بسيط", "معتدل"):
        if sev in norm:
            timeline["severity"] = sev
            break

    # Progression cues.
    for prog in ("يزيد", "يزداد", "يتحسن", "يتحسن", "ثابت", "نفسه", "استقر", "أسوأ", "أفضل"):
        if prog in norm:
            timeline["progression"] = prog
            break

    return timeline


def _extract_triggers_and_relievers(text: str) -> dict[str, Any]:
    """Extract triggers and relieving factors from scrubbed Arabic text."""
    norm = normalize_arabic(text or "")
    triggers: list[str] = []
    relievers: list[str] = []

    for cue in _TRIGGER_CUES:
        if cue in norm and cue not in triggers:
            triggers.append(cue)
    for cue in _RELIEVER_CUES:
        if cue in norm and cue not in relievers:
            relievers.append(cue)

    return {"triggers": triggers, "relieving_factors": relievers}


def extract_clinical_state(scrubbed_input: str) -> dict[str, Any]:
    """Extract cumulative clinical state fields from a single scrubbed user turn.

    Returns a dict with keys: confirmed_symptoms, ruled_out_symptoms,
    symptom_timeline, triggers_and_relievers. All values are Zero-PHI.
    """
    safe = scrub_pii(scrubbed_input or "")
    confirmed, ruled_out = _extract_findings(safe)
    return {
        "confirmed_symptoms": deduplicate_symptoms(confirmed),
        "ruled_out_symptoms": ruled_out,
        "symptom_timeline": _extract_timeline(safe),
        "triggers_and_relievers": _extract_triggers_and_relievers(safe),
    }


def merge_asked_questions(existing: list[str], new_questions: list[str]) -> list[str]:
    """Append new clarifying questions with strict deduplication (normalized Arabic keys)."""
    seen = {_normalize_question_key(q) for q in existing if q and q.strip()}
    merged = list(existing)
    for q in new_questions:
        if not q or not q.strip():
            continue
        key = _normalize_question_key(q)
        if key and key not in seen:
            seen.add(key)
            merged.append(q.strip())
    return merged


def merge_given_guidance(existing: list[str], new_guidance: list[str]) -> list[str]:
    """Append new guidance items with strict deduplication (normalized Arabic keys)."""
    seen = {_normalize_question_key(g) for g in existing if g and g.strip()}
    merged = list(existing)
    for g in new_guidance:
        if not g or not g.strip():
            continue
        key = _normalize_question_key(g)
        if key and key not in seen:
            seen.add(key)
            merged.append(g.strip())
    return merged
