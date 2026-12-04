"""Deterministic, zero-LLM red-flag rule engine for Egyptian Arabic and MSA acute symptoms."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.schemas.triage import SymptomCategory, UrgencyLevel

EMERGENCY_SPECIALTY_LOCK_AR: str = "طوارئ المستشفى والعناية المركزة فوراً"

# Arabic normalization table for resilient matching across hamzas, alef variants, teh marbuta, and digits
_ALEF_VARIANTS = re.compile(r"[إأآٱ]")
_TATWEEL = re.compile(r"\u0640")
_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670]")
_ARABIC_DIGITS_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_SLANG_PATH: Path = (
    Path(__file__).resolve().parent.parent.parent / "data" / "egyptian_medical_slang.json"
)


def normalize_arabic(text: str) -> str:
    """Normalize Arabic text for deterministic rule matching."""
    cleaned = text.translate(_ARABIC_DIGITS_TRANS)
    cleaned = _DIACRITICS.sub("", cleaned)
    cleaned = _TATWEEL.sub("", cleaned)
    cleaned = _ALEF_VARIANTS.sub("ا", cleaned)
    cleaned = cleaned.replace("ى", "ي").replace("ة", "ه")
    cleaned = cleaned.replace("ئ", "ي").replace("ؤ", "و")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


@dataclass(frozen=True)
class RedFlagRule:
    """A single deterministic red-flag rule definition."""

    rule_id: str
    category: SymptomCategory
    canonical_name_ar: str
    pattern: re.Pattern[str]
    recommended_specialty_ar: str = "قسم الطوارئ والحالات الحرجة"
    linked_doc_ids: tuple[str, ...] = ()


def _compile_norm(raw_pattern: str) -> re.Pattern[str]:
    """Compile a regex pattern with normalized Arabic characters."""
    return re.compile(normalize_arabic(raw_pattern), re.IGNORECASE)


def _phrase_to_regex(phrase: str) -> str:
    """Convert a normalized Arabic phrase into a whitespace-resilient regex fragment."""
    norm = normalize_arabic(phrase)
    tokens = [re.escape(tok) for tok in norm.split() if tok]
    return r"\s+".join(tokens)


def _load_slang_red_flag_rules() -> tuple[RedFlagRule, ...]:
    """Load `is_red_flag: true` entries from `data/egyptian_medical_slang.json`."""
    if not _SLANG_PATH.exists():
        return ()
    raw_data: Any = json.loads(_SLANG_PATH.read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = (
        raw_data if isinstance(raw_data, list) else raw_data.get("entries", [])
    )
    rules: list[RedFlagRule] = []
    for entry in entries:
        if not entry.get("is_red_flag"):
            continue
        phrases = entry.get("egyptian_phrases", [])
        if not phrases:
            continue
        joined = "|".join(_phrase_to_regex(p) for p in phrases if p.strip())
        if not joined:
            continue
        rules.append(
            RedFlagRule(
                rule_id=str(entry["slang_id"]),
                category=SymptomCategory(entry["category"]),
                canonical_name_ar=str(entry["clinical_term_ar"]),
                pattern=re.compile(f"(?:{joined})", re.IGNORECASE),
                recommended_specialty_ar=str(
                    entry.get("recommended_specialty", "قسم الطوارئ والحالات الحرجة")
                ),
                linked_doc_ids=tuple(entry.get("linked_doc_ids", [])),
            )
        )
    return tuple(rules)


_NO_NEG_CONNECTOR = r"(?:(?!(?:مفيش|مافيش|معنديش|ماعنديش|بدون|من\s+غير|ولا\s+)).){0,60}"

CORE_RED_FLAG_RULES: tuple[RedFlagRule, ...] = (
    # Cardiopulmonary red flags
    RedFlagRule(
        rule_id="RF-CARDIO-01",
        category=SymptomCategory.CARDIOPULMONARY,
        canonical_name_ar="ضغط أو ألم شديد على الصدر (أو ألم صدري مصحوب بضيق نفس أو تعرق)",
        pattern=_compile_norm(
            r"(طابوقه\s+(?:كابسه\s+)?علي\s+(?:نص\s+)?(?:صدري|صدره|صدرها)|"
            r"بلاطه\s+(?:كاتمه\s+)?علي\s+(?:صدري|صدره|صدرها)|"
            r"حجر\s+(?:كابس\s+)?علي\s+(?:صدري|صدره|صدرها|نفسي|نفسه|نفسها)|"
            r"(?:ضغط|الم|وجع)\s+(?:شديد|جامد|رهيب|حاد|فجاه)\s+(?:جدا\s+)?(?:في\s+|ب)(?:الصدر|صدري|صدره|صدرها)|"
            rf"(?:صدري|صدره|صدرها|وجعي\s+في\s+صدري)\s+(?:بيوجعني|بيوجعه|بيوجعها|اشتد){_NO_NEG_CONNECTOR}"
            r"(?:بعرق|بتعرق|بيعرق|بتتعرق|عرق\s+(?:ساقع|بارد)|فجاه|مسمع|الفك|الايد\s+الشمال|كرشه\s+نفس|مش\s+قادره?\s+(?:اتحمله|يتحمله|تتحمله|اخد\s+نفس|اتنفس))|"
            rf"(?:وجع|الم|ضغط)\s+(?:جامد|شديد|رهيب|حاد|فجاه)\s+(?:في\s+|ب)(?:الصدر|صدري|صدره|صدرها){_NO_NEG_CONNECTOR}"
            r"(?:مسمع|دراع|كتف|فك|بعرق|بتعرق|عرق\s+(?:ساقع|بارد)|كرشه\s+نفس|مش\s+قادره?)|"
            rf"(?:وجع|الم|ضغط)\s+(?:في\s+|ب)?(?:الصدر|صدر(?:ي|ه|ها)?){_NO_NEG_CONNECTOR}"
            r"(?:مسمع\s+في\s+(?:الكتف|كتف(?:ي|ه|ها)?|الدراع|دراع(?:ي|ه|ها)?|الفك|فك(?:ي|ه|ها)?)|عرق\s+(?:ساقع|بارد))|"
            rf"كرشه\s+نفس{_NO_NEG_CONNECTOR}"
            r"(?:صدري\s+بيوجعني|صدره\s+بيوجعه|صدرها\s+بيوجعها|(?:الم|وجع|ضغط)\s+(?:شديد|جامد|رهيب|حاد|فجاه)?\s*(?:في\s+|ب)(?:الصدر|صدري|صدره|صدرها)|عرق\s+(?:ساقع|بارد)|بعرق|بتعرق))"
        ),
        recommended_specialty_ar="طوارئ المستشفى فوراً (قسم القلب والعناية المركزة)",
        linked_doc_ids=("NHS-CARDIO-001", "WHO-CARDIO-005"),
    ),
    RedFlagRule(
        rule_id="RF-CARDIO-02",
        category=SymptomCategory.CARDIOPULMONARY,
        canonical_name_ar="ضيق تنفس حاد (كرشة نفس شديدة / اختناق)",
        pattern=_compile_norm(
            r"(كرشه\s+نفس\s+(?:شديده|جامده|حاده|رهيبه|مفاجيه|فجاه)|"
            r"ضيق\s+(?:شديد|جامد|حاد|رهيب|مفاجي)\s+(?:في\s+|ب)?(?:التنفس|النفس|تنفس)|"
            r"ضيق\s+(?:في\s+|ب)?(?:التنفس|النفس|تنفس)\s+(?:شديد|جامد|حاد|رهيب|مفاجي|فجاه)|"
            rf"ضيق\s+(?:في\s+|ب)?(?:التنفس|النفس|تنفس){_NO_NEG_CONNECTOR}"
            r"(?:ازرقاق|شفايف(?:ي|ه|ها)?\s+مزرقه|صدري\s+بيوجعني|صدره\s+بيوجعه|صدرها\s+بيوجعها|(?:الم|وجع)\s+(?:في\s+|ب)(?:الصدر|صدري|صدره|صدرها))|"
            r"(?<!احيانا\s)مش\s+قادره?\s+(?:اخد|ياخد|تاخد|يلقط|القط|تلقط)\s+(?:نفسي|نفسه|نفسها|النفس|نفس\s+خالص)|"
            r"(?<!احيانا\s)مش\s+قادره?\s+(?:اتنفس|يتنفس|تتنفس)|"
            r"ريحي\s+راح\s+فجاه.*?(?:مش\s+قادره?|اتنفس)|"
            r"(?:نفسي|نفسه|نفسها)\s+مقطوع(?:\s+فجاه)?\s+و(?:بيفرفر|بتفرفر|بفرفر|مش\s+قادره?)|"
            r"(?:بفرفر|بيفرفر|بتفرفر)\s+(?:من\s+النفس|ومش\s+(?:قادره?|عارفه?))|"
            r"مش\s+قادره?\s+(?:انطق|ينطق|تنطق|اكمل|يكمل|تكمل)\s+جمله\s+علي\s+بعضها|"
            r"اختناق\s+حاد|شفايف(?:ي|ه|ها)\s+مزرقه|شفايف(?:ي|ه|ها)\s+وصوابع(?:ي|ه|ها)\s+ازرقوا|"
            r"ازرقاق\s+(?:في\s+)?(?:الشفايف|الشفاه|الاطراف)|"
            r"رجلي\s+(?:الشمال|اليمين)\s+منتفخه.*?ضيق\s+في\s+نفسي)"
        ),
        recommended_specialty_ar="طوارئ المستشفى فوراً (قسم الطوارئ والرعاية المركزة والصدر)",
        linked_doc_ids=("NHS-CARDIO-002", "NHS-CARDIO-006"),
    ),
    RedFlagRule(
        rule_id="RF-CARDIO-03",
        category=SymptomCategory.CARDIOPULMONARY,
        canonical_name_ar="ألم بالصدر يمتد للذراع الأيسر أو الفك",
        pattern=_compile_norm(
            r"(الم\s+(?:في\s+|ب)(?:الصدر|صدري|صدره|صدرها)\s+مسمع\s+في\s+(?:دراعي|دراعه|دراعها)\s+الشمال|"
            r"(?:وجع\s+(?:في\s+|ب)(?:صدري|صدره|صدرها)|الوجع|وجع\s+جامد\s+(?:في\s+|ب)(?:صدري|صدره|صدرها))\s+مسمع\s+في\s+(?:دراعي|دراعه|دراعها)(?:\s+الشمال)?|"
            r"الم\s+(?:في\s+|ب)(?:الصدر|صدري|صدره|صدرها)\s+يمتد\s+للذراع\s+الايسر|"
            r"(?:صدري\s+بيوجعني|صدره\s+بيوجعه|صدرها\s+بيوجعها)\s+ومسمع\s+في\s+(?:كتفي|كتفه|كتفها)\s+الشمال|"
            r"(?:وجع|الم)\s+(?:شديد\s+|جامد\s+)?(?:في\s+|ب)(?:صدري|صدره|صدرها).*?(?:دراع|ايد|كتف|فك)\s*(?:الشمال|الايسر)?|"
            r"(?:وجع|الم)\s+(?:شديد|جامد)\s+(?:في\s+|ب)الصدر.*?(?:دراع|ايد|كتف|فك)\s*(?:الشمال|الايسر)?)"
        ),
        recommended_specialty_ar="طوارئ المستشفى فوراً (قسم القلب والأوعية الدموية)",
        linked_doc_ids=("NHS-CARDIO-001", "WHO-CARDIO-005"),
    ),
    RedFlagRule(
        rule_id="RF-CARDIO-04",
        category=SymptomCategory.CARDIOPULMONARY,
        canonical_name_ar="سعال مصحوب بدم أو بلغم مدمم",
        pattern=_compile_norm(
            r"((?:بكح|بيكح|بتكح|كحيت|كحت?)\s+دم(?:\s+احمر)?|البلغم\s+نازل\s+فيه\s+دم\s+احمر|(?:جبت|جاب|جابت)\s+دم\s+مع\s+الكحه|بصق\s+دم)"
        ),
        recommended_specialty_ar="طوارئ الصدر والجهاز التنفسي فوراً",
        linked_doc_ids=("NHS-CARDIO-004", "NHS-CARDIO-002"),
    ),
    RedFlagRule(
        rule_id="RF-CARDIO-05",
        category=SymptomCategory.CARDIOPULMONARY,
        canonical_name_ar="خفقان القلب المصحوب بدوار شديد أو إغماء أو توقف مفاجئ",
        pattern=_compile_norm(
            r"((?:قلبي|قلبه)\s+بيدق\s+(?:جامد|بسرعه\s+رهيبه|بشكل\s+غريب\s+سريع).*?(?:هيغمي\s+عليا|واغمي\s+عليه|وقعت\s+من\s+طولي|دوخه\s+شديده|عايز\s+اوقع)|"
            r"رفرفه\s+في\s+صدري\s+ووقعت\s+من\s+طولي|"
            r"قلبي\s+بيوقف.*?(?:صحيان|اتحرك|بتعرق)|"
            r"بضربه\s+في\s+صدري\s+وقلبي\s+بيوقف|"
            r"فقدت\s+وعي(?:ي)?\s+شويه.*?قلبي\s+بيدق)"
        ),
        recommended_specialty_ar="طوارئ القلب وكهرباء القلب فوراً",
        linked_doc_ids=("NHS-CARDIO-003", "WHO-CARDIO-005"),
    ),
    # Neurological / Stroke / Syncope / Ophthalmic red flags
    RedFlagRule(
        rule_id="RF-NEURO-01",
        category=SymptomCategory.NEUROLOGICAL_ENT_OPHTH,
        canonical_name_ar="تنميل أو ضعف نصفي مفاجئ أو اعوجاج الفم وثقل اللسان",
        pattern=_compile_norm(
            r"(تنميل\s+في\s+نص\s+(?:جسمي|جسمه)|تنميل\s+في\s+نصف\s+الجسم|"
            r"نص\s+(?:جسمي|جسمه)(?:\s+الشمال|\s+اليمين)?\s+(?:وقف|ساب)|"
            r"(?:بقي|بقه|بقها|وشي|وشه|نص\s+وشي)\s+(?:بقي\s+)?(?:معوج|اتعوج|وقع|انشل)|"
            r"تشنج\s+في\s+وشي\s+من\s+الجانب|"
            r"(?:وشي\s+انشل\s+فجاه|ايدي\s+(?:الشمال|اليمين)\s+اتشلت\s+فجاه|رجلي\s+(?:الشمال|اليمين).*?شلل.*?فجاه)|"
            r"(?:لساني|لسانه)\s+تقل(?:\s+في\s+الكلام)?|ثقل\s+في\s+اللسان\s+فجاه|"
            r"(?:مشيتي\s+اختلت|خر\s+لساني|كلامي\s+اتعجمش\s+فجاه)|"
            r"مش\s+قادر\s+(?:انطق|ينطق|اتكلم\s+صح|يرفع\s+دراعه\s+ورجله)|(?<!عنده\s)شلل\s+نصفي)"
        ),
        recommended_specialty_ar="طوارئ المستشفى فوراً (وحدة السكتة الدماغية والمخ والأعصاب)",
        linked_doc_ids=("NHS-NEURO-006", "NHS-NEURO-001", "MAYO-NEURO-002"),
    ),
    RedFlagRule(
        rule_id="RF-NEURO-02",
        category=SymptomCategory.NEUROLOGICAL_ENT_OPHTH,
        canonical_name_ar="فقدان الوعي أو التشنجات الحادة أو إصابة الرأس مع فقدان الوعي",
        pattern=_compile_norm(
            r"(بلع\s+لسانه|فقدت?\s+(?:الوعي|وعي(?:ي|ه|ها))|مغمي\s+علي(?:ا|ه|ها)\s+ومش\s+(?:بيفوق|بتفوق)|"
            r"تشنجات\s+مستمره|نوبه\s+تشنج|(?:بيتشنج|بتتشنج|يتشنج|تتشنج)|بيجيلي\s+تشنجات|صرع\s+شغال|"
            r"ضربت\s+راسي\s+وفقدت\s+وعيي)"
        ),
        recommended_specialty_ar="طوارئ المخ والأعصاب والإنعاش",
        linked_doc_ids=("NHS-NEURO-001", "MAYO-NEURO-007"),
    ),
    RedFlagRule(
        rule_id="RF-NEURO-03",
        category=SymptomCategory.NEUROLOGICAL_ENT_OPHTH,
        canonical_name_ar="صداع رعدي مفاجئ وشديد للغاية أو دوار مع قيء متكرر لا يتوقف",
        pattern=_compile_norm(
            r"(صداع\s+فجاه(?:\s+في\s+ثانيه)?\s+زي\s+ما\s+يكون\s+حد\s+ضربني\s+بشاكوش|"
            r"(?:راسي|راسه)\s+هتنفجر\s+من\s+صداع\s+طلع\s+في\s+ثانيه|"
            r"(?:ابشع|اشد)\s+(?:صداع|وجع)\s+(?:جالي|شوفته|في\s+حياتي)|"
            r"زي\s+ضربه\s+في\s+راسي|"
            r"كل\s+حاجه\s+بتدور.*?قيء\s+متكرر\s+من\s+غير\s+توقف)"
        ),
        recommended_specialty_ar="طوارئ المستشفى فوراً (قسم المخ والأعصاب وجراحة المخ والأعصاب)",
        linked_doc_ids=("NHS-NEURO-001", "MAYO-NEURO-002"),
    ),
    RedFlagRule(
        rule_id="RF-NEURO-04",
        category=SymptomCategory.NEUROLOGICAL_ENT_OPHTH,
        canonical_name_ar="فقدان مفاجئ للبصر أو ظهور ستارة مظلمة بالعين",
        pattern=_compile_norm(
            r"(النور\s+قطع\s+في\s+(?:عيني|عينه)(?:\s+اليمين|\s+الشمال)?\s+فجاه|(?:عيني|عينه)\s+ضلمت\s+فجاه|"
            r"ستاره\s+سوده\s+نازله\s+(?:علي\s+عيني|مغطيه\s+النظر)|"
            r"(?:فقدت|فجدت)\s+(?:بصري|البصر|نظري|النظر)\s+.*?(?:فجاه|مش\s+شايف\s+بيها\s+خالص))"
        ),
        recommended_specialty_ar="طوارئ طب وجراحة العيون فوراً",
        linked_doc_ids=("NHS-NEURO-003", "NHS-NEURO-019"),
    ),
    RedFlagRule(
        rule_id="RF-NEURO-05",
        category=SymptomCategory.NEUROLOGICAL_ENT_OPHTH,
        canonical_name_ar="ألم حاد وشديد بالعين مع احمرار وزغللة وهالات ضوئية وقيء",
        pattern=_compile_norm(
            r"((?:عيني|عينه)(?:\s+اليمين|\s+الشمال)?\s+حمرا\s+دم\s+وبتنقح.*?(?:ترجيع|بستفرغ|هالات\s+نور)|وجع\s+رهيب\s+جوه\s+عيني\s+مع\s+زغلله\s+وهالات\s+نور)"
        ),
        recommended_specialty_ar="طوارئ العيون والرمد فوراً",
        linked_doc_ids=("NHS-NEURO-003",),
    ),
    # Gastrointestinal / Hemorrhagic / Acute Abdomen red flags
    RedFlagRule(
        rule_id="RF-GI-01",
        category=SymptomCategory.GASTROINTESTINAL,
        canonical_name_ar="قيء دموي أو براز أسود قاتم أو نزيف جهاز هضمي حاد",
        pattern=_compile_norm(
            r"(ترجيع\s+دم|(?:برجع|بيرجع|بترجع|رجعت?|بستفرغ|بيستفرغ|بتستفرغ|استفرغت?)\s+دم(?:\s+(?:احمر|كتير))?|شبه\s+تفل\s+القهوه|"
            r"قيء\s+(?:دموي|مدمم)|استفراغ\s+دم|براز(?:\s+لونه)?\s+اسود\s+زي\s+الزفت|نزيف\s+شرجي\s+غزير|"
            r"دم\s+احمر\s+كتير\s+في\s+البراز|اسهال\s+دموي.*?ما\s+بيتوقفش)"
        ),
        recommended_specialty_ar="طوارئ المستشفى فوراً (مناظير الجهاز الهضمي والكبد والعناية المركزة)",
        linked_doc_ids=("NHS-GI-003", "NHS-GI-002"),
    ),
    RedFlagRule(
        rule_id="RF-GI-02",
        category=SymptomCategory.GASTROINTESTINAL,
        canonical_name_ar="ألم حاد وشديد بالبطن مع تحجر جدار البطن أو اشتباه التهاب زائدة/بنكرياس",
        pattern=_compile_norm(
            r"((?:بطني|بطنه)\s+محجره\s+زي\s+الخشبه|وجع\s+رهيب\s+زي\s+السكاكين\s+طلع\s+فجاه|مغص\s+وسكاكين\s+بتقطع\s+في\s+بطني\s+فجاه|"
            r"الم\s+في\s+بطني\s+من\s+الايمن\s+السفلي\s+شديد|"
            r"بطني\s+انتفخ\s+فجاه\s+وبيوجعني\s+بشده|"
            r"وجعي\s+في\s+(?:الكبد|البنكرياس)\s+(?:شديد\s+جدا\s+)?فجاه.*?(?:حمى|حمي|ضهري|ما\s+بيتوقفش))"
        ),
        recommended_specialty_ar="طوارئ الجراحة العامة والجهاز الهضمي فوراً",
        linked_doc_ids=("NHS-GI-002", "NHS-GI-009", "NHS-GI-006"),
    ),
    RedFlagRule(
        rule_id="RF-GI-03",
        category=SymptomCategory.GASTROINTESTINAL,
        canonical_name_ar="انقطاع تام للبراز والغازات مع انتفاخ شديد بالبطن أو غصة مجرى التنفس",
        pattern=_compile_norm(
            r"((?:بطني|بطنه)\s+منفوخه\s+ومقفوله\s+خالص.*?(?:لا\s+(?:حمام|بعمل\s+حمام)\s+ولا\s+(?:حتي\s+)?ريح|(?:بستفرغ|ترجيع)\s+(?:ميه\s+خضرا|اخضر))|"
            r"امساك\s+تام\s+ومفيش\s+حتي\s+غازات\s+بتعدي\s+وبستفرغ\s+ميه\s+خضرا|"
            r"ما\s+طلعش\s+غاز\s+ولا\s+براز\s+من\s+يومين|"
            r"انحشر\s+في\s+حلقي\s+وما\s+قدرتش\s+اتنفس)"
        ),
        recommended_specialty_ar="طوارئ الجراحة العامة والمستشفى فوراً",
        linked_doc_ids=("NHS-GI-016", "NHS-GI-002", "NHS-GI-005"),
    ),
    RedFlagRule(
        rule_id="RF-GI-04",
        category=SymptomCategory.GASTROINTESTINAL,
        canonical_name_ar="قيء وإسهال مستمر مع انقطاع البول وعلامات جفاف شديد",
        pattern=_compile_norm(
            r"(ترجيع\s+واسهال\s+مش\s+مبطل.*?(?:قاطع\s+بول|مفيش\s+بول|معدتي\s+مش\s+قابله\s+نقطه\s+ميه)|بستفرغ\s+اي\s+حاجه\s+بشربها\s+ومفيش\s+بول\s+من\s+امبارح)"
        ),
        recommended_specialty_ar="طوارئ الباطنة والجهاز الهضمي",
        linked_doc_ids=("NHS-GI-004",),
    ),
    # Musculoskeletal / Spine / Orthopedic red flags
    RedFlagRule(
        rule_id="RF-MSK-01",
        category=SymptomCategory.MUSCULOSKELETAL,
        canonical_name_ar="ألم أسفل الظهر مع تنميل الساقين ومنطقة المقعدة أو إصابة عمود فقري/رقبة حادة",
        pattern=_compile_norm(
            r"(تنميل\s+في\s+الرجلين\s+الاتنين.*?(?:البول\s+(?:بيفلت|فلت)|مش\s+حاسس\s+بمنطقه\s+المقعده)|"
            r"مش\s+حاسس\s+بمنطقه\s+المقعده\s+خالص|تنميل\s+بين\s+الفخدين\s+مع\s+وجع\s+الضهر\s+والبنطلون\s+بيتبل|"
            r"ضهري\s+انشل\s+فجاه|"
            r"حادثه\s+عربيه.*?رقبتي.*?ما\s+اقدرش\s+احرك|"
            r"وقعت\s+من\s+ارتفاع\s+وضهري\s+بيوجعني\s+شديد\s+وانا\s+مش\s+قادر\s+اتحرك)"
        ),
        recommended_specialty_ar="طوارئ جراحة المخ والأعصاب والعمود الفقري فوراً",
        linked_doc_ids=("NHS-MSK-001", "NHS-MSK-002", "NHS-MSK-003"),
    ),
    RedFlagRule(
        rule_id="RF-MSK-02",
        category=SymptomCategory.MUSCULOSKELETAL,
        canonical_name_ar="سقوط القدم الحاد أو ضعف حركي/شلل مفاجئ بالساقين",
        pattern=_compile_norm(
            r"(مشط\s+(?:رجلي|رجله)\s+سقط(?:\s+فجاه)?|كهربا\s+نازله\s+في\s+الرجلين\s+الاتنين\s+ومش\s+قادر\s+اقف|"
            r"شلل\s+في\s+رجلي\s+(?:الشمال|اليمين)\s+فجاه)"
        ),
        recommended_specialty_ar="طوارئ جراحة المخ والأعصاب والعظام فوراً",
        linked_doc_ids=("NHS-MSK-002", "NHS-MSK-001"),
    ),
    RedFlagRule(
        rule_id="RF-MSK-03",
        category=SymptomCategory.MUSCULOSKELETAL,
        canonical_name_ar="كسر مضاعف أو خلع أو تشوه حاد بالطرف أو الحوض بعد إصابة",
        pattern=_compile_norm(
            r"(سمعت\s+طرقعه\s+في\s+(?:رجلي|رجله)\s+.*?(?:العضمه\s+معووجه|مش\s+قادر\s+ادوس)|"
            r"(?:دراعي|رجلي)\s+اتلوي\s+وشكله\s+متغير\s+وصوابعي\s+منمله|"
            r"(?:عظمه|العظمه)\s+بارزه.*?دم\s+كتير|"
            r"(?:انكسرت|كسرت).*?(?:موقفها\s+غلط|عظمه\s+بارزه)|"
            r"كتفي\s+خرج\s+من\s+مكانه\s+وشكله\s+غلط|"
            r"ضربت\s+حوضي\s+وبيوجعني\s+جدا\s+ومش\s+قادر\s+اوقف)"
        ),
        recommended_specialty_ar="طوارئ جراحة العظام والكسور فوراً",
        linked_doc_ids=("NHS-MSK-005", "MAYO-MSK-028"),
    ),
    RedFlagRule(
        rule_id="RF-MSK-04",
        category=SymptomCategory.MUSCULOSKELETAL,
        canonical_name_ar="تورم حاد ومفاجئ بالمفصل بعد إصابة أو مع سخونة وعدم القدرة على تحريكه",
        pattern=_compile_norm(
            r"((?:مفصل\s+)?(?:ركبتي|ركبته|المفصل)\s+(?:ورم\s+فجاه\s+زي\s+البالونه|وارمه\s+زي\s+البالونه|وارم\s+ومحمر\s+ومش\s+قادر\s+احركه\s+ملي\s+واحد|انتفخت\s+فجاه\s+بعد\s+ضربه.*?مش\s+قادر\s+اوقف))"
        ),
        recommended_specialty_ar="طوارئ جراحة العظام والروماتيزم فوراً",
        linked_doc_ids=("MAYO-MSK-004", "NHS-MSK-005"),
    ),
    # Systemic / Anaphylaxis / Sepsis / Meningitis / SJS red flags
    RedFlagRule(
        rule_id="RF-SYS-01",
        category=SymptomCategory.SYSTEMIC_FEVER_DERM,
        canonical_name_ar="تورم مفاجئ بالشفاه واللسان والحلق أو طفح مع ضيق تنفس حاد (تفاعل تحسسي حاد)",
        pattern=_compile_norm(
            r"((?:شفايفي\s+ولساني|لساني|وجهي\s+وشفايفي)\s+(?:ورموا|ورم|انتفخوا)(?:\s+فجاه)?.*?(?:زوري\s+قفل|مش\s+قادر\s+ابلع|ضيق\s+في\s+الحلق)|"
            r"زوري\s+قفل\s+فجاه|وشي\s+وزوري\s+اتنفخوا\s+ومش\s+عارف\s+ابلع|حساسيه\s+شديده\s+مع\s+ضيق\s+نفس|"
            r"طفح\s+احمر\s+شديد\s+فجاه\s+وحلقي\s+بيضيق)"
        ),
        recommended_specialty_ar="طوارئ المستشفى والحساسية والعناية المركزة فوراً",
        linked_doc_ids=("NHS-SYS-002", "NHS-SYS-020"),
    ),
    RedFlagRule(
        rule_id="RF-SYS-02",
        category=SymptomCategory.SYSTEMIC_FEVER_DERM,
        canonical_name_ar="حمى شديدة مع تشوش بالوعي أو تشنج حراري أو هبوط حاد وانقطاع البول",
        pattern=_compile_norm(
            r"((?:سخونيه\s+عاليه\s+جدا|سخونيه\s+مولعه|حراره\s+عاليه\s+جدا|حرارتي\s+عاليه\s+جدا).*?(?:يخرف|بخرف|جلده\s+مبقع\s+ازرق|مفيش\s+بول\s+خالص|قشعريره)|"
            r"وسقطت\s+وحرارتي\s+عاليه|"
            r"جسمه\s+متلج\s+ومبقع\s+ازرق\s+ودايخ|"
            r"(?:حرارته|حرارتها|حرارتي|حراره)\s*(?:39\.?5|40|40\.5|41|عاليه\s+جدا).*?(?:بيتشنج|بتتشنج|يتشنج|تتشنج|تشنجات|سقطت?|ارتباك|مش\s+قادره?\s+(?:اتكلم|يتكلم|تتكلم))|"
            r"رعشه\s+شديده\s+وحرارتي\s+عاليه\s+وبحس\s+بارتباك)"
        ),
        recommended_specialty_ar="طوارئ المستشفى والعناية المركزة والحميات فوراً",
        linked_doc_ids=("NHS-SYS-001", "NHS-SYS-021"),
    ),
    RedFlagRule(
        rule_id="RF-SYS-03",
        category=SymptomCategory.SYSTEMIC_FEVER_DERM,
        canonical_name_ar="حمى شديدة مع تيبس الرقبة أو طفح نزفي تحت الجلد لا يختفي بالضغط",
        pattern=_compile_norm(
            r"((?:رقبتي|رقبته)\s+مخشبه\s+مش\s+قادر\s+(?:احنيها|يحنيها)|"
            r"تصلب\s+في\s+رقبتي\s+وما\s+اقدرش\s+اطاطا\s+راسي|"
            r"(?:نقط|بقع)\s+حمرا\s+وبنفسجي\s+تحت\s+الجلد\s+مش\s+بتروح\s+لما\s+ادوس\s+عليها\s+بكوبايه|"
            r"نزيف\s+من\s+تحت\s+جلدي\s+نقط\s+كتيره\s+وحرارتي\s+عاليه|"
            r"طفح\s+احمر\s+داكن\s+في\s+جلدي\s+مع\s+حمي\s+عاليه)"
        ),
        recommended_specialty_ar="طوارئ المستشفى والحميات والمخ والأعصاب فوراً",
        linked_doc_ids=("WHO-SYS-003", "NHS-SYS-001"),
    ),
    RedFlagRule(
        rule_id="RF-SYS-04",
        category=SymptomCategory.SYSTEMIC_FEVER_DERM,
        canonical_name_ar="طفح جلدي متقشر شديد مع فقاعات أو تقرحات وحمى",
        pattern=_compile_norm(
            r"(طفح\s+جلدي\s+و?ب?فقاقيع\s+بتقشر\s+(?:وتسلخ\s+)?الجلد|جلدي\s+بيتسلخ\s+كانه\s+محروق\s+مع\s+سخونيه|"
            r"جلدي\s+بيتقشر\s+بشكل\s+شديد\s+ومعايا\s+حمي)"
        ),
        recommended_specialty_ar="طوارئ المستشفى والجلدية والعناية المركزة فوراً",
        linked_doc_ids=("NHS-SYS-004", "NHS-SYS-017"),
    ),
    # Split general emergency rules by clinical category with verified corpus citations
    RedFlagRule(
        rule_id="RF-EMERG-GENERAL-01",
        category=SymptomCategory.CARDIOPULMONARY,
        canonical_name_ar="ألم شديد بالصدر أو ضيق تنفس حاد يستوجب الطوارئ فوراً",
        pattern=_compile_norm(
            r"((?:الم|وجع|ضغط)\s+(?:شديد|جامد|رهيب|حاد|فجاه)\s+(?:جدا\s+)?(?:في\s+|ب)(?:الصدر|صدري|صدره|صدرها)|"
            r"ضيق\s+(?:شديد|جامد|حاد|رهيب|مفاجي)\s+(?:في\s+|ب)?(?:التنفس|النفس)|"
            r"ضيق\s+(?:في\s+|ب)?(?:التنفس|النفس)\s+(?:شديد|جامد|حاد|رهيب|مفاجي|فجاه)|"
            r"كرشه\s+نفس\s+(?:شديده|جامده|حاده|رهيبه|مفاجيه|فجاه)|"
            r"(?<!احيانا\s)مش\s+قادره?\s+(?:(?:اخد|ياخد|تاخد)\s+نفس(?:ي|ه|ها)|(?:اتنفس|يتنفس|تتنفس)))"
        ),
        recommended_specialty_ar="طوارئ المستشفى والعناية المركزة فوراً (قسم القلب والصدر)",
        linked_doc_ids=("NHS-CARDIO-001", "NHS-CARDIO-002"),
    ),
    RedFlagRule(
        rule_id="RF-EMERG-NEURO-01",
        category=SymptomCategory.NEUROLOGICAL_ENT_OPHTH,
        canonical_name_ar="إغماء أو فقدان مفاجئ للوعي",
        pattern=_compile_norm(
            r"((?:اغمي|هيغمي|مغمي)\s+علي(?:ا|ه|ها)|فقدت?\s+(?:الوعي|وعي(?:ي|ه|ها)))"
        ),
        recommended_specialty_ar="طوارئ المستشفى فوراً (قسم المخ والأعصاب والإنعاش)",
        linked_doc_ids=("MAYO-NEURO-002", "NHS-NEURO-006"),
    ),
    RedFlagRule(
        rule_id="RF-EMERG-BLEED-01",
        category=SymptomCategory.SYSTEMIC_FEVER_DERM,
        canonical_name_ar="نزيف حاد أو شديد غير مسيطر عليه",
        pattern=_compile_norm(
            r"(نزيف\s+(?:شديد|حاد|غزير|كتير|مش\s+(?:بيقف|راضي\s+يقف|بيتوقف)|لا\s+يتوقف))"
        ),
        recommended_specialty_ar="طوارئ المستشفى والجراحة والعناية المركزة فوراً",
        linked_doc_ids=("NHS-SYS-001", "NHS-SYS-002", "NHS-GI-003"),
    ),
)

RED_FLAG_RULES: tuple[RedFlagRule, ...] = CORE_RED_FLAG_RULES + _load_slang_red_flag_rules()

# Shared negation engine for both deterministic red-flag rules and dialect normalizer.
# Handles:
# - Egyptian colloquial & MSA negators: مفيش, مافيش, معنديش, مش, عمري ما, لا يوجد, لا أشعر بـ, بدون, من غير
# - Attached preposition `بـ` and `بأي` (`باي` normalized) before the symptom
# - Fillers ("أي", "بأي", "خالص", "أبدا", "نهائيا") and punctuation ("،", ",")
# - Clause boundaries (`،`, `.`, `لكن`, `بس`, `ولكن`, `غير كده`, `دلوقتي`) preventing negation leakage
# - Multi-symptom `ولا` lists ("مفيش صداع ولا ترجيع دم", "مفيش ألم في الصدر ولا ترجيع دم")
NEGATION_WINDOW_CHARS: int = 56
_CLAUSE_BOUNDARY_RE = _compile_norm(
    r"(?:[.!?؟;؛\n]|[,،](?!\s*ولا\b)|(?<!\S)(?:لكن|ولكن|بس|غير\s+كده|دلوقتي)(?!\S))"
)
_NEGATION_BASE = (
    r"(?:مفيش|مافيش|معنديش|ماعنديش|مبحسش|ما\s+بحسش|"
    r"عمري\s+ما(?:\s+(?:جالي|حسيت|عانيت))?|"
    r"مش(?:\s+(?:حاسس|حاسه|بحس|بتحس|بيحس|بشتكي|بعاني|بكح|برجع|قادره?|عندي))?|"
    r"لا\s+يوجد|لا\s+(?:اشعر|احس)|لا\s+اعاني|بدون|من\s+غير)"
)
_NEGATION_PREFIX = _compile_norm(
    rf"(?:^|\s)(?:و)?{_NEGATION_BASE}"
    rf"(?:\s+(?:بـ?|من|في|عن|عندي|لي|ليا|اي|باي|خالص|ابدا|نهائيا|[,،]))*"
    rf"(?:\s+(?:لا\s+)?(?:\S+\s+){{1,4}}ولا)?"
    rf"(?:\s+(?:اي|باي|خالص|ابدا|بـ?))?[,،\s]*$"
)


def is_negated_match(normalized_text: str, start_idx: int) -> bool:
    """Return True if a normalized match at `start_idx` is immediately preceded by an Arabic negation."""
    window = normalized_text[max(0, start_idx - NEGATION_WINDOW_CHARS) : start_idx]
    if not window:
        return False
    # Truncate negation scope at the most recent clause boundary so negation in an earlier
    # clause (e.g. "مفيش ترجيع دم لكن صدري بيوجعني أوي وبعرق") never suppresses a later active red flag.
    last_boundary: re.Match[str] | None = None
    for boundary in _CLAUSE_BOUNDARY_RE.finditer(window):
        last_boundary = boundary
    if last_boundary is not None:
        window = window[last_boundary.end() :]
        if not window.strip():
            return False
    # Handle attached preposition `ب` directly before the matched term only when a negator precedes it.
    if window.endswith("ب") and re.search(
        _compile_norm(r"(?:لا\s+(?:اشعر|احس)|مش\s+(?:حاسس|حاسه|بحس)|عمري\s+ما\s+حسيت)\s+ب$"),
        window,
    ):
        return True
    # Also guard `"ب"` attached after `"حاسس ب"` when preceded by a negation trigger.
    padded = window if window.startswith(" ") else f" {window}"
    if _NEGATION_PREFIX.search(padded):
        return True
    # Check `"مفيش X ولا ..."` where punctuation or extra words precede `ولا`
    if re.search(
        _compile_norm(rf"(?:^|\s)(?:و)?{_NEGATION_BASE}(?:\s+\S+){{1,5}}\s+ولا[,،\s]*$"),
        padded,
    ):
        return True
    return False


@dataclass(frozen=True)
class RedFlagEvaluation:
    """Detailed outcome from the deterministic red-flag rule engine."""

    urgency_level: UrgencyLevel | None
    escalation_triggered: bool
    matched_rules: list[str]
    matched_phrases_ar: list[str]
    negated_red_flags: list[str]
    primary_category: SymptomCategory
    recommended_specialty_ar: str = "قسم الطوارئ والحالات الحرجة"
    linked_doc_ids: list[str] | None = None


def evaluate_red_flags(text: str) -> RedFlagEvaluation:
    """Evaluate input text for acute red flags, distinguishing positive matches from negated mentions."""
    if not text or not text.strip():
        return RedFlagEvaluation(
            urgency_level=None,
            escalation_triggered=False,
            matched_rules=[],
            matched_phrases_ar=[],
            negated_red_flags=[],
            primary_category=SymptomCategory.UNKNOWN,
            recommended_specialty_ar="قسم الطوارئ والحالات الحرجة",
            linked_doc_ids=[],
        )

    norm_text = normalize_arabic(text)
    matched_rules: list[str] = []
    matched_phrases_ar: list[str] = []
    negated_flags: list[str] = []
    negated_spans: list[tuple[int, int]] = []
    primary_category = SymptomCategory.UNKNOWN
    linked_doc_ids: list[str] = []

    for rule in RED_FLAG_RULES:
        for match in rule.pattern.finditer(norm_text):
            start_idx, end_idx = match.start(), match.end()
            if is_negated_match(norm_text, start_idx):
                overlaps_existing = any(
                    not (end_idx <= s or start_idx >= e) for s, e in negated_spans
                )
                if not overlaps_existing and rule.canonical_name_ar not in negated_flags:
                    negated_flags.append(rule.canonical_name_ar)
                    negated_spans.append((start_idx, end_idx))
            else:
                if rule.rule_id not in matched_rules:
                    matched_rules.append(rule.rule_id)
                if rule.canonical_name_ar not in matched_phrases_ar:
                    matched_phrases_ar.append(rule.canonical_name_ar)
                if primary_category == SymptomCategory.UNKNOWN:
                    primary_category = rule.category
                for doc_id in rule.linked_doc_ids:
                    if doc_id not in linked_doc_ids:
                        linked_doc_ids.append(doc_id)

    if matched_rules:
        resolved_specialty = resolve_emergency_specialty_ar(
            symptom_category=primary_category,
            red_flags_detected=matched_phrases_ar,
            user_input=text,
            normalized_text=norm_text,
            matched_rules=matched_rules,
        )
        return RedFlagEvaluation(
            urgency_level=UrgencyLevel.EMERGENCY_ESCALATION,
            escalation_triggered=True,
            matched_rules=matched_rules,
            matched_phrases_ar=matched_phrases_ar,
            negated_red_flags=negated_flags,
            primary_category=primary_category,
            recommended_specialty_ar=resolved_specialty,
            linked_doc_ids=linked_doc_ids,
        )

    return RedFlagEvaluation(
        urgency_level=None,
        escalation_triggered=False,
        matched_rules=[],
        matched_phrases_ar=[],
        negated_red_flags=negated_flags,
        primary_category=SymptomCategory.UNKNOWN,
        recommended_specialty_ar="قسم الطوارئ والحالات الحرجة",
        linked_doc_ids=[],
    )


_EMERGENCY_DEPARTMENTS: dict[str, tuple[str, bool]] = {
    "cardiopulmonary": ("قسم القلب والصدر", True),
    "ophthalmology": ("قسم العيون والرمد", False),
    "neurology": ("قسم المخ والأعصاب والسكتة الدماغية", True),
    "gi": ("قسم الجهاز الهضمي والمناظير والجراحة العامة", False),
    "spine": ("قسم جراحة المخ والأعصاب والعمود الفقري", False),
    "orthopedics": ("قسم جراحة العظام والكسور", False),
    "allergy_derm": ("قسم الباطنة والحساسية والجلدية", False),
    "fever_systemic": ("قسم الباطنة والحميات", False),
}

_OPHTH_KEYWORDS: tuple[str, ...] = (
    "عين",
    "بصر",
    "رويه",
    "نظر",
    "زغلل",
    "عمي",
    "ستاره",
    "هالات",
    "رمد",
)
_SPINE_KEYWORDS: tuple[str, ...] = (
    "عمود فقري",
    "ضهر",
    "ظهر",
    "رقب",
    "مقعده",
    "سقوط القدم",
    "مشط رجل",
    "عرق النسا",
    "انشل",
    "شلل",
    "تنميل في الرجلين",
    "البول بيفلت",
    "فخدين",
)
_ALLERGY_DERM_KEYWORDS: tuple[str, ...] = (
    "حساسيه",
    "تورم",
    "انتفخ",
    "طفح",
    "جلد",
    "فقاقيع",
    "بيتسلخ",
    "بيتقشر",
    "زوري قفل",
    "حلقي بيضيق",
    "اختناق تحسسي",
    "ارتكاريا",
)
_RHEUM_KEYWORDS: tuple[str, ...] = (
    "روماتيزم",
    "مفاصل",
    "مفصل",
    "ذئبه",
    "التهاب مفاصل",
)
_GI_BLEED_KEYWORDS: tuple[str, ...] = (
    "قيء",
    "ترجيع",
    "استفراغ",
    "براز",
    "اسهال",
    "شرجي",
    "معده",
    "دموي",
)
_ORTHO_TRAUMA_KEYWORDS: tuple[str, ...] = (
    "عظمه",
    "كسر",
    "اتكسرت",
    "رجل",
    "دراع",
    "طرف",
    "حوض",
)


def _coerce_symptom_category(
    symptom_category: SymptomCategory | str | None,
) -> SymptomCategory:
    """Convert an optional category enum or string into `SymptomCategory`."""
    if isinstance(symptom_category, SymptomCategory):
        return symptom_category
    if isinstance(symptom_category, str):
        cleaned = symptom_category.strip().lower()
        for member in SymptomCategory:
            if cleaned in (member.value.lower(), member.name.lower()):
                return member
    return SymptomCategory.UNKNOWN


def _department_for_rule_id(rule_id: str, combined_norm: str) -> str | None:
    """Map a deterministic red-flag rule ID to its canonical emergency department key."""
    rid = rule_id.upper()
    if rid.startswith(("RF-CARDIO-", "EG-CARDIO-")) or rid == "RF-EMERG-GENERAL-01":
        return "cardiopulmonary"
    if rid in {"RF-NEURO-04", "RF-NEURO-05", "EG-NEURO-003", "EG-NEURO-004"}:
        return "ophthalmology"
    if rid.startswith(("RF-NEURO-", "EG-NEURO-")) or rid == "RF-EMERG-NEURO-01":
        return "neurology"
    if rid.startswith(("RF-GI-", "EG-GI-")):
        return "gi"
    if rid in {"RF-MSK-01", "RF-MSK-02", "EG-MSK-001", "EG-MSK-002"}:
        return "spine"
    if rid.startswith(("RF-MSK-", "EG-MSK-")):
        return "orthopedics"
    if rid in {"RF-SYS-01", "RF-SYS-04", "EG-SYS-002", "EG-SYS-004"}:
        return "allergy_derm"
    if rid.startswith(("RF-SYS-", "EG-SYS-")):
        return "fever_systemic"
    if rid == "RF-EMERG-BLEED-01":
        if any(kw in combined_norm for kw in _GI_BLEED_KEYWORDS):
            return "gi"
        if any(kw in combined_norm for kw in _ORTHO_TRAUMA_KEYWORDS):
            return "orthopedics"
    return None


def _department_for_category(category: SymptomCategory, combined_norm: str) -> str | None:
    """Map a clinical symptom category and normalized text to its emergency department key."""
    if category == SymptomCategory.CARDIOPULMONARY:
        return "cardiopulmonary"
    if category == SymptomCategory.NEUROLOGICAL_ENT_OPHTH:
        if any(kw in combined_norm for kw in _OPHTH_KEYWORDS):
            return "ophthalmology"
        return "neurology"
    if category == SymptomCategory.GASTROINTESTINAL:
        return "gi"
    if category == SymptomCategory.MUSCULOSKELETAL:
        if any(kw in combined_norm for kw in _SPINE_KEYWORDS):
            return "spine"
        return "orthopedics"
    if category == SymptomCategory.SYSTEMIC_FEVER_DERM:
        if any(kw in combined_norm for kw in _ALLERGY_DERM_KEYWORDS):
            return "allergy_derm"
        return "fever_systemic"
    return None


def resolve_emergency_specialty_ar(
    symptom_category: SymptomCategory | str | None = None,
    red_flags_detected: Sequence[str] | None = None,
    user_input: str | None = None,
    *,
    normalized_text: str | None = None,
    matched_rules: Sequence[str] | None = None,
    fallback_specialty: str | None = None,
) -> str:
    """Resolve a concise, department-scoped Arabic Level 4 emergency referral string."""
    norm_chunks: list[str] = []
    if normalized_text:
        norm_chunks.append(normalize_arabic(normalized_text))
    if user_input:
        norm_chunks.append(normalize_arabic(user_input))
    if red_flags_detected:
        norm_chunks.append(normalize_arabic(" ".join(str(x) for x in red_flags_detected if x)))
    combined_norm = " ".join(chunk for chunk in norm_chunks if chunk).strip()

    rule_ids: Sequence[str]
    if matched_rules is not None:
        rule_ids = matched_rules
    elif user_input and user_input.strip():
        rule_ids = evaluate_red_flags(user_input).matched_rules
    elif normalized_text and normalized_text.strip():
        rule_ids = evaluate_red_flags(normalized_text).matched_rules
    else:
        rule_ids = ()

    dept_keys: list[str] = []
    for rid in rule_ids:
        dept = _department_for_rule_id(str(rid), combined_norm)
        if dept and dept not in dept_keys:
            dept_keys.append(dept)

    category = _coerce_symptom_category(symptom_category)
    if not dept_keys:
        cat_dept = _department_for_category(category, combined_norm)
        if cat_dept:
            dept_keys.append(cat_dept)

    dept_keys = dept_keys[:2]
    if not dept_keys:
        clean_fallback = (fallback_specialty or "").strip()
        return clean_fallback or EMERGENCY_SPECIALTY_LOCK_AR

    is_critical_icu = any(_EMERGENCY_DEPARTMENTS[k][1] for k in dept_keys)
    prefix = (
        EMERGENCY_SPECIALTY_LOCK_AR
        if is_critical_icu
        else "طوارئ المستشفى فوراً"
    )

    labels: list[str] = []
    for key in dept_keys:
        label = _EMERGENCY_DEPARTMENTS[key][0]
        if key == "fever_systemic" and any(kw in combined_norm for kw in _RHEUM_KEYWORDS):
            label = f"{label} والروماتيزم"
        labels.append(label)

    return f"{prefix} ({' و'.join(labels)})"


def check_red_flags(text: str) -> UrgencyLevel | None:
    """Deterministic zero-LLM rule check returning `UrgencyLevel.EMERGENCY_ESCALATION` if any red flag matches."""
    result = evaluate_red_flags(text)
    return result.urgency_level


def apply_supremacy_rule(
    rule_urgency: UrgencyLevel | None,
    llm_urgency: UrgencyLevel,
) -> UrgencyLevel:
    """Enforce the Supremacy Rule: `max(rule, llm)` so deterministic safety rules can never be downgraded."""
    if rule_urgency is None:
        return llm_urgency
    return UrgencyLevel(max(int(rule_urgency), int(llm_urgency)))
