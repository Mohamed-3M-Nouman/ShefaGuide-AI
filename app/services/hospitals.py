"""Nearest Egyptian hospitals lookup using Haversine distance."""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

_HOSPITALS_JSON_PATH = Path(__file__).resolve().parents[2] / "data" / "egypt_hospitals.json"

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


class NearestHospital(BaseModel):
    """Hospital candidate ranked by real-time Haversine distance."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name_ar: str
    governorate_ar: str
    address_ar: str
    type_ar: str
    phone: str
    latitude: float
    longitude: float
    distance_km: float = Field(..., ge=0.0)
    maps_url: str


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
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return radius_km * c




@lru_cache(maxsize=1)
def load_egypt_hospitals() -> tuple[dict[str, Any], ...]:
    """Load full Egyptian hospitals directory from JSON with curated fallback."""
    if _HOSPITALS_JSON_PATH.exists():
        try:
            raw = json.loads(_HOSPITALS_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, list) and raw:
                return tuple(item for item in raw if isinstance(item, dict))
        except Exception:
            pass
    return EGYPT_HOSPITALS

def get_nearest_hospitals(
    latitude: float,
    longitude: float,
    limit: int = 3,
) -> list[NearestHospital]:
    """Return the `limit` closest Egyptian hospitals to `(latitude, longitude)`."""
    ranked: list[tuple[float, dict[str, Any]]] = []
    for hosp in load_egypt_hospitals():
        dist = haversine_km(latitude, longitude, float(hosp["lat"]), float(hosp["lng"]))
        ranked.append((dist, hosp))
    ranked.sort(key=lambda item: item[0])

    results: list[NearestHospital] = []
    for dist, hosp in ranked[: max(1, min(limit, 10))]:
        h_lat = float(hosp["lat"])
        h_lng = float(hosp["lng"])
        maps_url = f"https://www.google.com/maps/dir/?api=1&destination={h_lat},{h_lng}"
        results.append(
            NearestHospital(
                id=str(hosp["id"]),
                name_ar=str(hosp["name_ar"]),
                governorate_ar=str(hosp["governorate_ar"]),
                address_ar=str(hosp["address_ar"]),
                type_ar=str(hosp["type_ar"]),
                phone=str(hosp["phone"]),
                latitude=h_lat,
                longitude=h_lng,
                distance_km=round(dist, 1),
                maps_url=maps_url,
            )
        )
    return results


def extract_coordinates_from_profile(
    patient_profile: dict[str, Any] | None,
) -> tuple[float, float] | None:
    """Safely extract valid `(latitude, longitude)` from a patient profile dict."""
    if not isinstance(patient_profile, dict):
        return None
    raw_lat = patient_profile.get("latitude")
    raw_lng = patient_profile.get("longitude")
    if raw_lat is None or raw_lng is None:
        return None
    try:
        lat = float(raw_lat)
        lng = float(raw_lng)
    except (TypeError, ValueError):
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    if math.isnan(lat) or math.isnan(lng) or math.isinf(lat) or math.isinf(lng):
        return None
    return lat, lng
