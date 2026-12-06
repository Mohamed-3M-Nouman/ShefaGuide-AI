"""Nearest Egyptian hospitals lookup using Haversine distance and Zero-PHI verifier helpers."""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_ARABIC_DIACRITICS_RE = re.compile(r"[\u064B-\u065F\u0670\u0640]")


def _normalize_ar(text: str) -> str:
    """Lightweight Arabic normalizer (avoids circular imports with app.safety.red_flags)."""
    cleaned = _ARABIC_DIACRITICS_RE.sub("", text or "")
    cleaned = (
        cleaned.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ى", "ي")
        .replace("ة", "ه")
        .replace("ؤ", "و")
        .replace("ئ", "ي")
    )
    return re.sub(r"\s+", " ", cleaned).strip().lower()

_HOSPITALS_JSON_PATH = Path(__file__).resolve().parents[2] / "data" / "egypt_hospitals.json"

_NON_HOSPITAL_CLASSIFICATION_VALUES = frozenset(
    {
        "pharmacy",
        "pharmacies",
        "phrmacy",
        "pharmecy",
        "pharmancy",
        "farmacy",
        "farmecy",
        "drugstore",
        "chemist",
        "صيدليه",
        "veterinary",
        "veterinarian",
        "vet",
        "veterinary_clinic",
        "animal_hospital",
        "animal_shelter",
        "pet",
        "pet_clinic",
        "pet_grooming",
        "pet_shop",
        "chemist",
        "drugstore",
    }
)
_NON_HOSPITAL_NAME_RE = re.compile(
    r"(?:صيدليه|pharm\w*|phrmacy|farmecy|farmacy|veterinar\w*|"
    r"\bvet\b|بيطر|animal\s+(?:hospital|clinic|shelter)|pet\s+(?:hospital|clinic|shop))",
    re.IGNORECASE,
)

EGYPT_HOSPITALS: tuple[dict[str, Any], ...] = (
    # Cairo
    {
        "id": "eg-cai-kasr",
        "name_ar": "مستشفى قصر العيني التعليمي (القصر العيني)",
        "governorate_ar": "القاهرة",
        "address_ar": "المنيل، القاهرة",
        "type_ar": "مستشفى جامعي وطوارئ 24 ساعة",
        "phone": "0223646394",
        "lat": 30.0315,
        "lng": 31.2296,
    },
    {
        "id": "eg-cai-demerdash",
        "name_ar": "مستشفى الدمرداش الجامعي (عين شمس)",
        "governorate_ar": "القاهرة",
        "address_ar": "شارع رمسيس، العباسية، القاهرة",
        "type_ar": "مستشفى جامعي وطوارئ 24 ساعة",
        "phone": "0224821894",
        "lat": 30.0771,
        "lng": 31.2775,
    },
    {
        "id": "eg-cai-nasr",
        "name_ar": "مستشفى دار الفؤاد - مدينة نصر",
        "governorate_ar": "القاهرة",
        "address_ar": "تقاطع طريق النصر مع يوسف عباس، مدينة نصر",
        "type_ar": "مستشفى خاص وطوارئ",
        "phone": "16370",
        "lat": 30.0626,
        "lng": 31.3263,
    },
    {
        "id": "eg-cai-maadi",
        "name_ar": "مستشفى السلام الدولي - المعادي",
        "governorate_ar": "القاهرة",
        "address_ar": "كورنيش النيل، المعادي، القاهرة",
        "type_ar": "مستشفى خاص وطوارئ",
        "phone": "19885",
        "lat": 29.9768,
        "lng": 31.2427,
    },
    {
        "id": "eg-cai-heliopolis",
        "name_ar": "مستشفى هليوبوليس العام",
        "governorate_ar": "القاهرة",
        "address_ar": "ميدان هليوبوليس، مصر الجديدة، القاهرة",
        "type_ar": "مستشفى عام وطوارئ",
        "phone": "0226334918",
        "lat": 30.1047,
        "lng": 31.3401,
    },
    # Giza
    {
        "id": "eg-giz-6oct",
        "name_ar": "مستشفى دار الفؤاد - 6 أكتوبر",
        "governorate_ar": "الجيزة",
        "address_ar": "المحور المركزي، مدينة 6 أكتوبر، الجيزة",
        "type_ar": "مستشفى خاص وطوارئ",
        "phone": "16370",
        "lat": 29.9967,
        "lng": 30.9658,
    },
    {
        "id": "eg-giz-embaba",
        "name_ar": "مستشفى إمبابة العام",
        "governorate_ar": "الجيزة",
        "address_ar": "شارع الوحدة، إمبابة، الجيزة",
        "type_ar": "مستشفى عام وطوارئ",
        "phone": "0233115644",
        "lat": 30.0754,
        "lng": 31.2071,
    },
    {
        "id": "eg-giz-haram",
        "name_ar": "مستشفى الهرم التخصصي",
        "governorate_ar": "الجيزة",
        "address_ar": "شارع الهرم، الجيزة",
        "type_ar": "مستشفى عام وطوارئ",
        "phone": "0233863271",
        "lat": 29.9921,
        "lng": 31.1489,
    },
    # Alexandria
    {
        "id": "eg-alx-miri",
        "name_ar": "المستشفى الرئيسي الجامعي (الميري) - الإسكندرية",
        "governorate_ar": "الإسكندرية",
        "address_ar": "الأزاريطة، وسط الإسكندرية",
        "type_ar": "مستشفى جامعي وطوارئ 24 ساعة",
        "phone": "034862506",
        "lat": 31.2036,
        "lng": 29.9087,
    },
    {
        "id": "eg-alx-smouha",
        "name_ar": "مستشفى سموحة الجامعي للطوارئ",
        "governorate_ar": "الإسكندرية",
        "address_ar": "سموحة، الإسكندرية",
        "type_ar": "مستشفى جامعي للطوارئ",
        "phone": "034250141",
        "lat": 31.2156,
        "lng": 29.9478,
    },
    {
        "id": "eg-alx-andalusia",
        "name_ar": "مستشفى أندلسية الشلالات",
        "governorate_ar": "الإسكندرية",
        "address_ar": "شارع السلطان حسين، الشلالات، الإسكندرية",
        "type_ar": "مستشفى خاص وطوارئ",
        "phone": "16781",
        "lat": 31.1984,
        "lng": 29.9142,
    },
    # Dakahlia (Mansoura & Sherbin)
    {
        "id": "eg-dak-sherbin",
        "name_ar": "مستشفى شربين المركزي",
        "governorate_ar": "الدقهلية",
        "address_ar": "مدينة شربين، محافظة الدقهلية",
        "type_ar": "مستشفى مركزي وطوارئ",
        "phone": "0503920115",
        "lat": 31.1969,
        "lng": 31.5243,
    },
    {
        "id": "eg-dak-mansoura-em",
        "name_ar": "مستشفى الطوارئ الجامعي بالمنصورة",
        "governorate_ar": "الدقهلية",
        "address_ar": "شارع جيهان، المنصورة، الدقهلية",
        "type_ar": "مستشفى طوارئ 24 ساعة",
        "phone": "0502202834",
        "lat": 31.0419,
        "lng": 31.3568,
    },
    {
        "id": "eg-dak-mansoura-int",
        "name_ar": "مستشفى المنصورة الدولي",
        "governorate_ar": "الدقهلية",
        "address_ar": "توريل، المنصورة، الدقهلية",
        "type_ar": "مستشفى عام وطوارئ",
        "phone": "0502316671",
        "lat": 31.0445,
        "lng": 31.3912,
    },
    # Delta & Canal Governorates
    {
        "id": "eg-qal-benha",
        "name_ar": "مستشفى بنها الجامعي",
        "governorate_ar": "القليوبية",
        "address_ar": "شارع فريد ندا، بنها، القليوبية",
        "type_ar": "مستشفى جامعي وطوارئ",
        "phone": "0133225491",
        "lat": 30.4628,
        "lng": 31.1823,
    },
    {
        "id": "eg-mnf-shebin",
        "name_ar": "مستشفى شبين الكوم التعليمي",
        "governorate_ar": "المنوفية",
        "address_ar": "شبين الكوم، المنوفية",
        "type_ar": "مستشفى تعليمي وطوارئ",
        "phone": "0482326810",
        "lat": 30.5612,
        "lng": 31.0114,
    },
    {
        "id": "eg-mnf-sadat",
        "name_ar": "مستشفى السادات المركزي",
        "governorate_ar": "المنوفية",
        "address_ar": "مدينة السادات، المنوفية",
        "type_ar": "مستشفى مركزي وطوارئ",
        "phone": "0482601234",
        "lat": 30.3653,
        "lng": 30.5262,
    },
    {
        "id": "eg-ghr-tanta",
        "name_ar": "مستشفى الطوارئ الجامعي بطنطا",
        "governorate_ar": "الغربية",
        "address_ar": "شارع البحر، طنطا، الغربية",
        "type_ar": "مستشفى جامعي وطوارئ",
        "phone": "0403337544",
        "lat": 30.7931,
        "lng": 30.9964,
    },
    {
        "id": "eg-shr-zagazig",
        "name_ar": "مستشفى الزقازيق الجامعي",
        "governorate_ar": "الشرقية",
        "address_ar": "الزقازيق، الشرقية",
        "type_ar": "مستشفى جامعي وطوارئ",
        "phone": "0552362030",
        "lat": 30.5877,
        "lng": 31.4820,
    },
    {
        "id": "eg-ism-suezcanal",
        "name_ar": "مستشفى جامعة قناة السويس التخصصي",
        "governorate_ar": "الإسماعيلية",
        "address_ar": "الطريق الدائري، الإسماعيلية",
        "type_ar": "مستشفى جامعي وطوارئ",
        "phone": "0643208543",
        "lat": 30.6214,
        "lng": 32.2683,
    },
    # Upper Egypt
    {
        "id": "eg-asy-univ",
        "name_ar": "مستشفى أسيوط الجامعي الرئيسي",
        "governorate_ar": "أسيوط",
        "address_ar": "الحرم الجامعي، أسيوط",
        "type_ar": "مستشفى جامعي وطوارئ",
        "phone": "0882413620",
        "lat": 27.1856,
        "lng": 31.1686,
    },
    {
        "id": "eg-asw-univ",
        "name_ar": "مستشفى أسوان الجامعي",
        "governorate_ar": "أسوان",
        "address_ar": "كسر الحجر، أسوان",
        "type_ar": "مستشفى جامعي وطوارئ",
        "phone": "0972430767",
        "lat": 24.0875,
        "lng": 32.8998,
    },
)

# Explicit Egyptian/MSA Arabic + English patterns requesting nearest hospitals / ERs
_HOSPITAL_LOOKUP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:اقرب|قريب[هة]?)\s+(?:مستشف[يي]|مستشفيات|طوار[ئيي]|مركز\s+طوار[ئيي]|مركز\s+طبي)"),
    re.compile(r"(?:مستشف[يي]|مستشفيات|طوار[ئيي])\s+(?:قريب[هة]?|جنبي|حواليا|بالقرب|مني)"),
    re.compile(r"(?:فين|وين|اين)\s+(?:اقرب\s+)?(?:ال)?(?:مستشف[يي]|مستشفيات|طوار[ئيي])"),
    re.compile(
        r"(?:عايز|محتاج|دورلي\s+علي|ابحث\s+عن|اروح\s+(?:انهي|اي|فين))\s+"
        r"(?:اقرب\s+)?(?:مستشف[يي]|مستشفيات|طوار[ئيي])"
    ),
    re.compile(r"\b(?:nearest|closest|nearby)\s+(?:hospital|hospitals|er|emergency)\b", re.IGNORECASE),
)

# Specialty hint groups: (hint trigger regex, hospital name/type match regex)
_SPECIALTY_BOOST_RULES: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (
        re.compile(r"(?:طوار[ئيي]|اسعاف|حرج[هة]?|عاجل)"),
        re.compile(r"(?:طوار[ئيي]|جامعي|24\s*ساع[هة])"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?قلب|(?:اوعي[هة]\s+دموي[هة])"),
        re.compile(r"(?:^|\s)(?:ال|لل)?قلب"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:رمد|عيون|عين)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?(?:رمد|عيون)"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:اطفال|طفل)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?اطفال"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:نساء|نسا|توليد|ولاد[هة]|حمل|حامل)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?(?:نساء|نسائي[هة]|توليد|ولاد[هة])"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:صدر|صدري[هة]|تنفس)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?صدر"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:عظام|كسور)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?عظام"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:اورام|سرطان)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?(?:اورام|سرطان)"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?حميات"),
        re.compile(r"(?:^|\s)(?:ال|لل)?حميات"),
    ),
    # New specialty rules for expanded hospital types
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:مسالك|كلى|كلية|حصى|تفتيت)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?(?:مسالك|كلى|كلية)"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:انف|انف واذن|اذن|حنجرة|سمعيات)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?(?:انف|اذن|حنجرة)"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:اسنان|اسنان|تقويم|زراعة\s+اسنان)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?اسنان"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:جلدية|تناسلية|ليزر\s+جلدية)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?جلدية"),
    ),
    (
        re.compile(r"(?:^|\s)(?:ال)?(?:نفسية|نفسي|ادمان|صحة\s+نفسية)"),
        re.compile(r"(?:^|\s)(?:ال|لل)?(?:نفسية|نفسي)"),
    ),
)

_MAX_PROXIMITY_DELTA_KM = 12.0

_SPECIALTY_RULES: tuple[
    tuple[str, re.Pattern[str], re.Pattern[str], frozenset[str]], ...
] = (
    (
        "cardiology",
        re.compile(r"(?:قلب|اوعي[هة]\s+دموي[هة]|cardiology|cardiac|heart)"),
        re.compile(r"(?:قلب|اوعي[هة]\s+دموي[هة]|cardiology|cardiac|heart)"),
        frozenset({"cardiology", "cardiothoracic_surgery", "vascular_surgery"}),
    ),
    (
        "ophthalmology",
        re.compile(r"(?:رمد|عيون|عين|ophthalm|\beye\b)"),
        re.compile(r"(?:رمد|عيون|ophthalm|\beye\b)"),
        frozenset({"ophthalmology"}),
    ),
    (
        "pediatrics",
        re.compile(r"(?:اطفال|طفل|paediatrics|pediatrics|children)"),
        re.compile(r"(?:اطفال|طفل|paediatrics|pediatrics|children)"),
        frozenset({"paediatrics", "pediatrics"}),
    ),
    (
        "obstetrics_gynecology",
        re.compile(r"(?:نساء|نسا|توليد|ولاد[هة]|حمل|حامل|obstetric|gynaecolog|gynecolog|maternity)"),
        re.compile(r"(?:نساء|نسا|توليد|ولاد[هة]|obstetric|gynaecolog|gynecolog|maternity)"),
        frozenset({"obstetrics", "gynaecology", "gynecology", "maternity"}),
    ),
    (
        "pulmonology",
        re.compile(r"(?:صدر|صدري[هة]|تنفس|pulmon|respiratory|chest)"),
        re.compile(r"(?:صدر|صدري[هة]|تنفس|pulmon|respiratory|chest)"),
        frozenset({"pulmonology", "respiratory", "chest"}),
    ),
    (
        "orthopedics",
        re.compile(r"(?:عظام|كسور|orthop|orthopaed)"),
        re.compile(r"(?:عظام|كسور|orthop|orthopaed)"),
        frozenset({"orthopaedics", "orthopedics", "orthopaedic_surgery", "orthopedic_surgery"}),
    ),
    (
        "oncology",
        re.compile(r"(?:اورام|سرطان|oncolog|cancer)"),
        re.compile(r"(?:اورام|سرطان|oncolog|cancer)"),
        frozenset({"oncology"}),
    ),
    (
        "infectious_disease",
        re.compile(r"(?:حميات|infectious|infection|tropical)"),
        re.compile(r"(?:حميات|infectious|infection|tropical)"),
        frozenset({"infectious_diseases", "infectious_disease", "tropical_medicine"}),
    ),
    (
        "urology",
        re.compile(r"(?:مسالك|urolog)"),
        re.compile(r"(?:مسالك|urolog)"),
        frozenset({"urology"}),
    ),
    (
        "nephrology",
        re.compile(r"(?:كلى|كلوي|nephrolog|renal)"),
        re.compile(r"(?:كلى|كلوي|nephrolog|renal)"),
        frozenset({"nephrology"}),
    ),
    (
        "otolaryngology",
        re.compile(r"(?:انف|اذن|حنجرة|سمعيات|otolaryng|\bent\b)"),
        re.compile(r"(?:انف|اذن|حنجرة|سمعيات|otolaryng|\bent\b)"),
        frozenset({"otolaryngology", "ent"}),
    ),
    (
        "dentistry",
        re.compile(r"(?:اسنان|تقويم|dental|dentist|dentistry)"),
        re.compile(r"(?:اسنان|تقويم|dental|dentist|dentistry)"),
        frozenset({"dentist", "dentistry", "dental"}),
    ),
    (
        "dermatology",
        re.compile(r"(?:جلدية|dermatolog)"),
        re.compile(r"(?:جلدية|dermatolog)"),
        frozenset({"dermatology", "dermatovenereology"}),
    ),
    (
        "psychiatry",
        re.compile(
            r"(?:صحه\s+(?:ال)?نفسيه?|(?<!\w)(?:ال)?نفسيه?(?!\w)|"
            r"(?<!\w)(?:ال)?ادمان(?!\w)|psychiatr|mental.health|addiction)"
        ),
        re.compile(
            r"(?:صحه\s+(?:ال)?نفسيه?|(?<!\w)(?:ال)?نفسيه?(?!\w)|"
            r"(?<!\w)(?:ال)?ادمان(?!\w)|psychiatr|mental.health|addiction)"
        ),
        frozenset({"psychiatry", "child_psychiatry", "mental_health", "addiction"}),
    ),
    (
        "gastroenterology",
        re.compile(r"(?:جهاز\s+هضمي|معد[هة]|gastroenterolog)"),
        re.compile(r"(?:جهاز\s+هضمي|معد[هة]|gastroenterolog)"),
        frozenset({"gastroenterology"}),
    ),
    (
        "neurology",
        re.compile(r"(?:مخ\s+واعصاب|اعصاب|neurolog|neurosurg)"),
        re.compile(r"(?:مخ\s+واعصاب|اعصاب|neurolog|neurosurg)"),
        frozenset({"neurology", "neurosurgery"}),
    ),
)


class NearestHospital(BaseModel):
    """Hospital candidate ranked by real-time Haversine distance."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name_ar: str
    governorate_ar: str | None
    address_ar: str | None
    type_ar: str
    phone: str | None
    latitude: float
    longitude: float
    distance_km: float = Field(..., ge=0.0)
    maps_url: str
    emergency: bool | None = None
    emergency_alternative: bool = False
    specialties: list[str] = Field(default_factory=list)
    source_url: str | None = None


def _validate_coordinates(latitude: Any, longitude: Any) -> tuple[float, float] | None:
    """Validate WGS84 coordinates, rejecting None, bool, NaN, inf, and out-of-range values."""
    if latitude is None or longitude is None:
        return None
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        return None
    try:
        lat = float(latitude)
        lng = float(longitude)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lng)):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    return lat, lng


def is_hospital_lookup_intent(text: str) -> bool:
    """Detect explicit Egyptian/MSA Arabic (or English) requests for nearest hospitals."""
    norm = _normalize_ar(text or "")
    if not norm:
        return False
    return any(pattern.search(norm) for pattern in _HOSPITAL_LOOKUP_PATTERNS)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in kilometers between two WGS84 coordinates."""
    radius_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    a = max(0.0, min(1.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return radius_km * c


@lru_cache(maxsize=1)
def load_egypt_hospitals() -> tuple[dict[str, Any], ...]:
    """Load the attributed hospital snapshot; invalid or missing data is an explicit error."""
    if not _HOSPITALS_JSON_PATH.exists():
        raise FileNotFoundError(f"Hospital dataset is missing: {_HOSPITALS_JSON_PATH}")
    try:
        raw = json.loads(_HOSPITALS_JSON_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Unable to read hospital dataset: {_HOSPITALS_JSON_PATH}") from exc
    if not isinstance(raw, list) or not raw or any(not isinstance(item, dict) for item in raw):
        raise ValueError(f"Hospital dataset has an invalid shape: {_HOSPITALS_JSON_PATH}")
    return tuple(raw)


def _hospital_specialty_values(hospital: dict[str, Any]) -> list[str]:
    specialties = hospital.get("specialties", [])
    if isinstance(specialties, str):
        values = [
            value.strip()
            for value in re.split(r"[;,|]", specialties)
            if value.strip()
        ]
    elif isinstance(specialties, (list, tuple, set)):
        values = [
            str(value).strip()
            for value in specialties
            if str(value).strip()
        ]
    else:
        values = []
    return values


def _is_non_hospital_facility(hospital: dict[str, Any]) -> bool:
    """Reject pharmacies and veterinary facilities, including misclassified OSM records."""
    source_tags = [hospital.get("source_tags")]
    source_records = hospital.get("source_records")
    if isinstance(source_records, list):
        source_tags.extend(
            record.get("tags")
            for record in source_records
            if isinstance(record, dict)
        )

    names = [
        str(hospital.get(key) or "")
        for key in ("name_ar", "name_en", "type_ar")
    ]
    classifications: list[str] = []
    for tags in source_tags:
        if not isinstance(tags, dict):
            continue
        names.extend(
            str(value)
            for key, value in tags.items()
            if key == "name"
            or key.startswith("name:")
            or key in {"alt_name", "official_name", "short_name"}
        )
        for key in ("amenity", "healthcare", "healthcare:speciality", "shop"):
            value = tags.get(key)
            if isinstance(value, str):
                classifications.extend(re.split(r"[;,|]", value))

    if any(_NON_HOSPITAL_NAME_RE.search(_normalize_ar(name)) for name in names):
        return True

    return any(
        _normalize_ar(value).replace("-", "_").replace(" ", "_")
        in _NON_HOSPITAL_CLASSIFICATION_VALUES
        for value in classifications
    )


def _hospital_specialty_categories(hospital: dict[str, Any]) -> set[str]:
    specialty_tags = {
        value.lower().replace("-", "_")
        for value in _hospital_specialty_values(hospital)
    }

    name_searchable = _normalize_ar(
        " ".join(
            str(hospital.get(key) or "")
            for key in ("name_ar", "name_en", "type_ar")
        )
    )
    name_categories = {
        category
        for category, _hint_pattern, hospital_pattern, _osm_tags in _SPECIALTY_RULES
        if hospital_pattern.search(name_searchable)
    }
    if name_categories:
        return name_categories
    return {
        category
        for category, _hint_pattern, _hospital_pattern, osm_tags in _SPECIALTY_RULES
        if not specialty_tags.isdisjoint(osm_tags)
    }


def _active_specialty_categories(specialty_hint: str | None) -> set[str]:
    normalized_hint = _normalize_ar(specialty_hint or "")
    return {
        category
        for category, hint_pattern, _hospital_pattern, _osm_tags in _SPECIALTY_RULES
        if hint_pattern.search(normalized_hint)
    }


def _build_nearest_hospital(
    hosp: dict[str, Any],
    dist_km: float,
    *,
    emergency_alternative: bool = False,
) -> NearestHospital:
    h_lat = float(hosp["lat"])
    h_lng = float(hosp["lng"])
    maps_url = f"https://www.google.com/maps/dir/?api=1&destination={h_lat},{h_lng}"
    return NearestHospital(
        id=str(hosp["id"]),
        name_ar=str(hosp["name_ar"]),
        governorate_ar=hosp.get("governorate_ar"),
        address_ar=hosp.get("address_ar"),
        type_ar=str(hosp["type_ar"]),
        phone=hosp.get("phone"),
        latitude=h_lat,
        longitude=h_lng,
        distance_km=round(dist_km, 1),
        maps_url=maps_url,
        emergency=hosp.get("emergency"),
        emergency_alternative=emergency_alternative,
        specialties=_hospital_specialty_values(hosp),
        source_url=hosp.get("source_url"),
    )


def find_nearest_hospitals_tool(
    latitude: float,
    longitude: float,
    *,
    urgency_level: int | None = None,
    specialty_hint: str | None = None,
    limit: int = 3,
    disabled_hospital_ids: set[str] | None = None,
) -> list[NearestHospital]:
    """Return nearby source-listed hospitals without asserting untagged capabilities.

    Rejects NaN, inf, or out-of-range coordinates cleanly by returning `[]`.
    """
    validated = _validate_coordinates(latitude, longitude)
    if validated is None:
        return []
    lat, lng = validated
    safe_limit = max(1, min(int(limit), 10))

    raw_ranked: list[tuple[float, dict[str, Any]]] = []
    for hosp in load_egypt_hospitals():
        if _is_non_hospital_facility(hosp):
            continue
        if disabled_hospital_ids and str(hosp.get("id")) in disabled_hospital_ids:
            continue
        h_coords = _validate_coordinates(hosp.get("lat"), hosp.get("lng"))
        if h_coords is None:
            continue
        dist = haversine_km(lat, lng, h_coords[0], h_coords[1])
        raw_ranked.append((dist, hosp))

    if not raw_ranked:
        return []

    raw_ranked.sort(key=lambda item: item[0])
    active_categories = _active_specialty_categories(specialty_hint)
    candidates = [
        (dist, hospital, _hospital_specialty_categories(hospital))
        for dist, hospital in raw_ranked
    ]
    if active_categories:
        candidates = [
            item
            for item in candidates
            if not item[2] or not item[2].isdisjoint(active_categories)
        ]
    if not candidates:
        return []

    proximity_cap_km = candidates[0][0] + _MAX_PROXIMITY_DELTA_KM
    is_emergency = urgency_level == 4
    nearest = candidates[:safe_limit]
    results = [
        _build_nearest_hospital(hospital, distance)
        for distance, hospital, _categories in nearest
    ]
    if not is_emergency:
        return results

    nearest_ids = {hospital.id for hospital in results}
    emergency_alternatives = [
        (distance, hospital)
        for distance, hospital, _categories in candidates
        if hospital.get("emergency") is True
        and distance <= proximity_cap_km
        and str(hospital.get("id")) not in nearest_ids
    ][: min(2, max(0, 10 - len(results)))]
    results.extend(
        _build_nearest_hospital(
            hospital,
            distance,
            emergency_alternative=True,
        )
        for distance, hospital in emergency_alternatives
    )
    return results


def get_nearest_hospitals(
    latitude: float,
    longitude: float,
    limit: int = 3,
) -> list[NearestHospital]:
    """Return the `limit` closest Egyptian hospitals to `(latitude, longitude)`."""
    return find_nearest_hospitals_tool(latitude, longitude, limit=limit)


def extract_coordinates_from_profile(
    patient_profile: dict[str, Any] | None,
) -> tuple[float, float] | None:
    """Safely extract valid `(latitude, longitude)` from a patient profile dict."""
    if not isinstance(patient_profile, dict):
        return None
    return _validate_coordinates(
        patient_profile.get("latitude"),
        patient_profile.get("longitude"),
    )


def format_hospital_candidates_for_verifier(
    hospitals: list[NearestHospital] | None,
) -> list[dict[str, Any]]:
    """Build strictly Zero-PHI public hospital summaries for Gemini Stage 2 Verifier context.

    NEVER includes raw user or hospital latitude/longitude or maps URLs.
    """
    if not hospitals:
        return []
    summaries: list[dict[str, Any]] = []
    for hosp in hospitals[:5]:
        summaries.append(
            {
                "name_ar": str(hosp.name_ar),
                "governorate_ar": str(hosp.governorate_ar),
                "type_ar": str(hosp.type_ar),
                "distance_km": round(float(hosp.distance_km), 1),
            }
        )
    return summaries
