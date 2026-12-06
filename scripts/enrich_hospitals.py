"""Merge a fresh, auditable OpenStreetMap hospital extract into the app directory."""

from __future__ import annotations

import argparse
import copy
import difflib
import json
import math
import re
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HOSPITALS_PATH = ROOT / "data" / "egypt_hospitals.json"
METADATA_PATH = ROOT / "data" / "egypt_hospitals.metadata.json"
RAW_PATH = ROOT / "data" / "osm_hospitals_raw.json"
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

HOSPITAL_QUERY = """[out:json][timeout:180];
area["ISO3166-1"="EG"]->.egypt;
(
  nwr["amenity"="hospital"](area.egypt);
  nwr["healthcare"="hospital"](area.egypt);
  nwr["healthcare"="centre"](area.egypt);
  nwr["building"="hospital"](area.egypt);
  nwr["amenity"="clinic"](area.egypt);
  nwr["healthcare"="clinic"](area.egypt);
);
out center tags;"""

GOVERNORATE_QUERY = """[out:json][timeout:180];
area["ISO3166-1"="EG"]->.egypt;
relation["boundary"="administrative"]["admin_level"="4"](area.egypt);
out body geom;"""

GOVERNORATES = {
    "القاهرة": ("cairo", "cairo governorate"),
    "الجيزة": ("giza", "aj jiza", "giza governorate"),
    "الإسكندرية": ("alexandria", "alexandria governorate", "الاسكندرية"),
    "الدقهلية": ("dakahlia", "dakahlia governorate"),
    "الشرقية": ("sharqia", "al sharqia", "al sharqia governorate"),
    "القليوبية": ("qalyubia", "al qalyubiya", "qalyubia governorate"),
    "المنوفية": ("monufia", "menoufia", "monufia governorate"),
    "الغربية": ("gharbia", "gharbiyya", "gharbia governorate"),
    "البحيرة": ("beheira", "al beheira"),
    "كفر الشيخ": ("kafr el sheikh", "kafr ash shaykh", "kafr el-sheikh"),
    "دمياط": ("damietta", "dumyat"),
    "بورسعيد": ("port said", "bur said"),
    "الإسماعيلية": ("ismailia", "al ismailiya", "ismailiya", "الاسماعيلية"),
    "السويس": ("suez",),
    "شمال سيناء": ("north sinai",),
    "جنوب سيناء": ("south sinai",),
    "بني سويف": ("beni suef", "bani sweif", "bani suwayf", "بنى سويف"),
    "الفيوم": ("faiyum", "fayoum"),
    "أسيوط": ("asyut", "assiut"),
    "الوادي الجديد": ("new valley", "wadi al jadid"),
    "سوهاج": ("sohag", "suhaj"),
    "قنا": ("qena", "kena"),
    "الأقصر": ("luxor",),
    "أسوان": ("aswan",),
    "البحر الأحمر": ("red sea", "red sea governorate"),
    "مطروح": ("matruh", "matrouh"),
    "المنيا": ("minya", "al minya", "menia"),
}

EGYPT_BOUNDS = (22.0, 31.7, 24.7, 37.0)
DEDUP_DISTANCE_METERS = 250.0
ARABIC_HOSPITAL_RE = re.compile(r"مستشفى|مستشفي", re.IGNORECASE)
ENGLISH_HOSPITAL_RE = re.compile(r"\bhospital\b", re.IGNORECASE)
PHARMACY_OR_VET_NAME_RE = re.compile(
    r"(?:صيدلي|pharm\w*|phrmacy|farmacy|farmecy|drugstore|chemist|"
    r"بيطر|veterinar\w*|\bvet\b|animal\s+(?:hospital|clinic|shelter)|"
    r"pet\s+(?:hospital|clinic|shop))",
    re.IGNORECASE,
)
CLINIC_NAME_RE = re.compile(
    r"(?:\bclinics?\b|\bdoctors?\b|\bdentists?\b|عياد[هة]|عيادات|كلينيك|dentistry)",
    re.IGNORECASE,
)
LAB_OR_RADIOLOGY_NAME_RE = re.compile(
    r"(?:\blabs?\b|\blaborator(?:y|ies)\b|\bdiagnostic(?:s)?\b|"
    r"\bradiolog\w*\b|\bimaging\b|\bscan(?:ning)?\b|معمل|تحاليل|أشع|اشع)",
    re.IGNORECASE,
)

_NON_HOSPITAL_CLASSIFICATIONS = {
    "pharmacy",
    "pharmacies",
    "phrmacy",
    "pharmecy",
    "pharmancy",
    "farmacy",
    "farmecy",
    "drugstore",
    "chemist",
    "صيدلية",
    "صيدليه",
    "veterinary",
    "veterinarian",
    "veterinary_clinic",
    "animal_hospital",
    "animal_shelter",
    "pet",
    "pet_clinic",
    "pet_grooming",
}
_CLINIC_CLASSIFICATIONS = {
    "clinic",
    "clinics",
    "centre",
    "centres",
}
_INDIVIDUAL_CARE_CLASSIFICATIONS = {
    "doctor",
    "doctors",
    "dentist",
    "health_post",
    "physiotherapist",
}
_LAB_OR_RADIOLOGY_CLASSIFICATIONS = {
    "lab",
    "laboratory",
    "medical_laboratory",
    "diagnostic",
    "diagnostics",
    "radiology",
    "imaging",
    "medical_imaging",
}
_GENERIC_NAMES = {
    "hospital",
    "مستشفى",
    "مستشفي",
    "مستشفى عام",
    "مستشفى العام",
    "general hospital",
    "basic",
    "clinic",
    "عياده",
}


def _normalize_location(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    text = re.sub(r"محافظة|governorate(?:\s+of)?", " ", text, flags=re.IGNORECASE)
    text = (
        text.replace("أ", "ا")
        .replace("إ", "ا")
        .replace("آ", "ا")
        .replace("ٱ", "ا")
        .replace("ى", "ي")
        .replace("ة", "ه")
    )
    text = "".join(
        character
        for character in text
        if not unicodedata.category(character).startswith("M")
    )
    return "".join(character for character in text if character.isalnum())


def _governorate_alias_index() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for canonical, alternatives in GOVERNORATES.items():
        for alias in (canonical, *alternatives):
            aliases[_normalize_location(alias)] = canonical
    return aliases


GOVERNORATE_ALIASES = _governorate_alias_index()


def _canonical_governorate(value: object) -> str | None:
    return GOVERNORATE_ALIASES.get(_normalize_location(value))


def _coordinates(element: dict[str, Any]) -> tuple[float, float] | None:
    raw = element if element.get("type") == "node" else element.get("center", {})
    try:
        latitude = float(raw.get("lat"))
        longitude = float(raw.get("lon"))
    except (AttributeError, TypeError, ValueError):
        return None
    min_lat, max_lat, min_lon, max_lon = EGYPT_BOUNDS
    if not (min_lat <= latitude <= max_lat and min_lon <= longitude <= max_lon):
        return None
    return latitude, longitude


def _name_values(tags: dict[str, Any]) -> list[str]:
    values = [
        tags.get("name:ar"),
        tags.get("name"),
        tags.get("name:en"),
        tags.get("official_name"),
        tags.get("alt_name"),
        tags.get("short_name"),
    ]
    return [value.strip() for value in values if isinstance(value, str) and value.strip()]


def _has_clear_name(tags: dict[str, Any]) -> bool:
    for value in _name_values(tags):
        normalized = _normalize_location(value)
        if (
            len(normalized) >= 3
            and normalized not in {_normalize_location(name) for name in _GENERIC_NAMES}
            and re.search(r"[a-z\u0600-\u06ff]{3}", value, re.IGNORECASE)
        ):
            return True
    return False


def _is_explicit_hospital_name(tags: dict[str, Any]) -> bool:
    return any(
        ARABIC_HOSPITAL_RE.search(value) or ENGLISH_HOSPITAL_RE.search(value)
        for value in (
            tags.get("name:ar"),
            tags.get("name"),
            tags.get("name:en"),
        )
        if isinstance(value, str)
    )


def _is_non_hospital(tags: dict[str, Any]) -> bool:
    classifications = {
        str(tags.get(key, "")).strip().lower().replace("-", "_")
        for key in ("amenity", "healthcare", "shop")
    }
    specialities = {
        value.strip().lower().replace("-", "_")
        for value in re.split(r"[;,|]", str(tags.get("healthcare:speciality", "")))
        if value.strip()
    }
    names = _name_values(tags)

    if classifications.intersection(_NON_HOSPITAL_CLASSIFICATIONS):
        return True
    if specialities.intersection(_NON_HOSPITAL_CLASSIFICATIONS):
        return True
    if any(PHARMACY_OR_VET_NAME_RE.search(name) for name in names):
        return True

    if (
        classifications.intersection(_INDIVIDUAL_CARE_CLASSIFICATIONS)
        or specialities.intersection(_INDIVIDUAL_CARE_CLASSIFICATIONS)
    ):
        return True

    explicit_hospital_name = _is_explicit_hospital_name(tags)
    clinic_classification = bool(
        classifications.intersection(_CLINIC_CLASSIFICATIONS)
        or specialities.intersection(_CLINIC_CLASSIFICATIONS)
    )
    if clinic_classification and not explicit_hospital_name:
        return True

    if (
        classifications.intersection(_LAB_OR_RADIOLOGY_CLASSIFICATIONS)
        or specialities.intersection(_LAB_OR_RADIOLOGY_CLASSIFICATIONS)
        or any(LAB_OR_RADIOLOGY_NAME_RE.search(name) for name in names)
    ) and not explicit_hospital_name:
        return True

    clinic_name = any(CLINIC_NAME_RE.search(name) for name in names)
    return clinic_name and not explicit_hospital_name


def map_osm_hospital(
    element: dict[str, Any],
    governorates: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Map one qualifying OSM object without deriving hospital data."""
    tags = element.get("tags")
    if not isinstance(tags, dict) or _is_non_hospital(tags) or not _has_clear_name(tags):
        return None

    amenity = str(tags.get("amenity", "")).strip().lower()
    healthcare = str(tags.get("healthcare", "")).strip().lower()
    building = str(tags.get("building", "")).strip().lower()
    if not (
        amenity == "hospital"
        or healthcare == "hospital"
        or building == "hospital"
        or (
            amenity == "clinic"
            and _is_explicit_hospital_name(tags)
        )
        or (
            healthcare in {"clinic", "centre"}
            and _is_explicit_hospital_name(tags)
        )
    ):
        return None

    coordinates = _coordinates(element)
    if coordinates is None:
        return None
    latitude, longitude = coordinates

    name_ar = (
        str(tags.get("name:ar") or "").strip()
        or str(tags.get("name") or "").strip()
        or str(tags.get("name:en") or "").strip()
    )
    name_en = str(tags.get("name:en") or "").strip()
    if not name_en and tags.get("name") and not re.search(
        r"[\u0600-\u06ff]", str(tags["name"])
    ):
        name_en = str(tags["name"]).strip()

    governorate = None
    for key in (
        "addr:province",
        "addr:province:en",
        "addr:state",
        "addr:state:en",
        "addr:city",
        "addr:city:en",
        "addr:city:ar",
    ):
        governorate = _canonical_governorate(tags.get(key))
        if governorate:
            break
    if not governorate and governorates:
        governorate = assign_governorate(
            {"lat": latitude, "lng": longitude, "source_tags": tags},
            governorates,
        )

    address = str(tags.get("addr:full") or "").strip()
    if not address:
        address = "، ".join(
            str(tags[key]).strip()
            for key in (
                "addr:street",
                "addr:place",
                "addr:suburb",
                "addr:city",
                "addr:state",
            )
            if tags.get(key)
        )
    specialties = sorted(
        {
            value.strip().lower()
            for value in re.split(
                r"[;,|]", str(tags.get("healthcare:speciality", ""))
            )
            if value.strip()
        }
    )
    emergency_value = str(tags.get("emergency", "")).strip().lower()
    emergency = (
        True
        if emergency_value in {"yes", "true", "1", "24/7", "24_7"}
        else False
        if emergency_value in {"no", "false", "0"}
        else None
    )
    object_type = str(element.get("type", ""))
    object_id = element.get("id")
    source_url = f"https://www.openstreetmap.org/{object_type}/{object_id}"
    return {
        "id": f"osm-{object_type}-{object_id}",
        "name_ar": name_ar,
        "name_en": name_en or None,
        "governorate_ar": governorate,
        "address_ar": address or None,
        "type_ar": "مستشفى وفق تصنيف OpenStreetMap",
        "phone": str(tags.get("phone") or tags.get("contact:phone") or "").strip()
        or None,
        "lat": latitude,
        "lng": longitude,
        "emergency": emergency,
        "specialties": specialties,
        "source": "OpenStreetMap",
        "source_url": source_url,
        "source_location_kind": "point" if object_type == "node" else "geometry_center",
        "source_tags": tags,
        "source_records": [
            {"type": object_type, "id": object_id, "url": source_url, "tags": tags}
        ],
    }


def _geometry_lines(element: dict[str, Any]) -> list[tuple[str, list[tuple[float, float]]]]:
    result = []
    for member in element.get("members", []):
        geometry = member.get("geometry")
        if not isinstance(geometry, list):
            continue
        points = []
        for point in geometry:
            try:
                points.append((float(point["lat"]), float(point["lon"])))
            except (KeyError, TypeError, ValueError):
                points = []
                break
        if len(points) >= 2:
            result.append((str(member.get("role", "outer")), points))
    return result


def _same_point(first: tuple[float, float], second: tuple[float, float]) -> bool:
    return abs(first[0] - second[0]) < 1e-7 and abs(first[1] - second[1]) < 1e-7


def _stitch_rings(lines: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    pending = [list(line) for line in lines]
    rings: list[list[tuple[float, float]]] = []
    while pending:
        ring = pending.pop()
        changed = True
        while changed and not _same_point(ring[0], ring[-1]):
            changed = False
            for index, line in enumerate(pending):
                if _same_point(ring[-1], line[0]):
                    ring.extend(line[1:])
                elif _same_point(ring[-1], line[-1]):
                    ring.extend(reversed(line[:-1]))
                elif _same_point(ring[0], line[-1]):
                    ring = line[:-1] + ring
                elif _same_point(ring[0], line[0]):
                    ring = list(reversed(line[1:])) + ring
                else:
                    continue
                pending.pop(index)
                changed = True
                break
        if len(ring) >= 4 and _same_point(ring[0], ring[-1]):
            rings.append(ring)
    return rings


def _ring_centroid(ring: list[tuple[float, float]]) -> tuple[float, float] | None:
    cross_sum = 0.0
    longitude_sum = 0.0
    latitude_sum = 0.0
    for (lat1, lon1), (lat2, lon2) in zip(ring, ring[1:]):
        cross = lon1 * lat2 - lon2 * lat1
        cross_sum += cross
        longitude_sum += (lon1 + lon2) * cross
        latitude_sum += (lat1 + lat2) * cross
    if abs(cross_sum) < 1e-12:
        return None
    return latitude_sum / (3.0 * cross_sum), longitude_sum / (3.0 * cross_sum)


def _centroid(
    rings: list[list[tuple[float, float]]],
    fallback: tuple[float, float] | None,
) -> tuple[float, float]:
    weighted_latitude = 0.0
    weighted_longitude = 0.0
    total_weight = 0.0
    for ring in rings:
        center = _ring_centroid(ring)
        if center is None:
            continue
        area = abs(
            sum(
                lon1 * lat2 - lon2 * lat1
                for (lat1, lon1), (lat2, lon2) in zip(ring, ring[1:])
            )
        )
        weighted_latitude += center[0] * area
        weighted_longitude += center[1] * area
        total_weight += area
    if total_weight:
        return weighted_latitude / total_weight, weighted_longitude / total_weight
    if fallback is not None:
        return fallback
    raise ValueError("OSM governorate boundary has no usable centroid geometry.")


def build_governorates(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build governorate polygons and centroids only from OSM boundary geometry."""
    result: dict[str, dict[str, Any]] = {}
    for element in payload.get("elements", []):
        tags = element.get("tags", {})
        if (
            element.get("type") != "relation"
            or tags.get("boundary") != "administrative"
            or str(tags.get("admin_level")) != "4"
        ):
            continue
        canonical = next(
            (
                _canonical_governorate(tags.get(key))
                for key in ("name:ar", "name", "name:en", "official_name")
                if _canonical_governorate(tags.get(key))
            ),
            None,
        )
        if not canonical:
            continue
        lines_by_role: dict[str, list[list[tuple[float, float]]]] = {
            "outer": [],
            "inner": [],
        }
        for role, line in _geometry_lines(element):
            lines_by_role["inner" if role == "inner" else "outer"].append(line)
        outer_rings = _stitch_rings(lines_by_role["outer"])
        inner_rings = _stitch_rings(lines_by_role["inner"])
        fallback = _coordinates(element)
        if fallback is None and isinstance(element.get("bounds"), dict):
            bounds = element["bounds"]
            try:
                fallback = (
                    (float(bounds["minlat"]) + float(bounds["maxlat"])) / 2,
                    (float(bounds["minlon"]) + float(bounds["maxlon"])) / 2,
                )
            except (KeyError, TypeError, ValueError):
                fallback = None
        center = _centroid(outer_rings, fallback)
        result[canonical] = {
            "name": canonical,
            "osm_id": element.get("id"),
            "source_url": f"https://www.openstreetmap.org/relation/{element.get('id')}",
            "centroid": center,
            "outer_rings": outer_rings,
            "inner_rings": inner_rings,
        }

    missing = sorted(set(GOVERNORATES) - set(result))
    if missing:
        raise ValueError(
            "OSM did not return usable admin_level=4 boundaries for: "
            + ", ".join(missing)
        )
    return result


def _point_in_ring(
    latitude: float, longitude: float, ring: list[tuple[float, float]]
) -> bool:
    inside = False
    x, y = longitude, latitude
    for (lat1, lon1), (lat2, lon2) in zip(ring, ring[1:]):
        if _point_on_segment(x, y, lon1, lat1, lon2, lat2):
            return True
        if (lat1 > y) != (lat2 > y):
            crossing_x = (lon2 - lon1) * (y - lat1) / (lat2 - lat1) + lon1
            if x < crossing_x:
                inside = not inside
    return inside


def _point_on_segment(
    x: float,
    y: float,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> bool:
    cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1)
    if abs(cross) > 1e-9:
        return False
    return (
        min(x1, x2) - 1e-9 <= x <= max(x1, x2) + 1e-9
        and min(y1, y2) - 1e-9 <= y <= max(y1, y2) + 1e-9
    )


def _haversine_meters(
    first_lat: float,
    first_lng: float,
    second_lat: float,
    second_lng: float,
) -> float:
    radians = math.radians
    lat1, lat2 = radians(first_lat), radians(second_lat)
    delta_lat = lat2 - lat1
    delta_lng = radians(second_lng - first_lng)
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lng / 2) ** 2
    )
    return 6_371_000 * 2 * math.atan2(
        math.sqrt(haversine), math.sqrt(max(0.0, 1 - haversine))
    )


def assign_governorate(
    record: dict[str, Any], governorates: dict[str, dict[str, Any]]
) -> str:
    """Use source address tags, then polygon containment, then the OSM centroid."""
    existing = _canonical_governorate(record.get("governorate_ar"))
    if existing:
        return existing

    tag_sets = [record.get("source_tags", {})]
    tag_sets.extend(
        source.get("tags", {})
        for source in record.get("source_records", [])
        if isinstance(source, dict)
    )
    for tags in tag_sets:
        if not isinstance(tags, dict):
            continue
        for key in (
            "addr:province",
            "addr:province:en",
            "addr:state",
            "addr:state:en",
            "addr:city",
            "addr:city:en",
            "addr:city:ar",
        ):
            canonical = _canonical_governorate(tags.get(key))
            if canonical:
                return canonical

    latitude = float(record["lat"])
    longitude = float(record["lng"])
    for name, boundary in governorates.items():
        is_inside_outer = any(
            _point_in_ring(latitude, longitude, ring)
            for ring in boundary["outer_rings"]
        )
        is_inside_hole = any(
            _point_in_ring(latitude, longitude, ring)
            for ring in boundary["inner_rings"]
        )
        if is_inside_outer and not is_inside_hole:
            return name

    return min(
        governorates,
        key=lambda name: _haversine_meters(
            latitude,
            longitude,
            *governorates[name]["centroid"],
        ),
    )


def _normalized_hospital_names(record: dict[str, Any]) -> set[str]:
    values = [record.get("name_ar"), record.get("name_en")]
    for source in record.get("source_records", []):
        tags = source.get("tags", {}) if isinstance(source, dict) else {}
        values.extend(_name_values(tags))
    result = set()
    for value in values:
        if not isinstance(value, str):
            continue
        for part in re.split(r"[;,|]", value):
            name = part.lower()
            name = re.sub(r"مستشف(?:ى|ي|يات)|\bhospitals?\b", "", name)
            name = _normalize_location(name)
            if len(name) >= 5:
                result.add(name)
    return result


def _names_similar(first: dict[str, Any], second: dict[str, Any]) -> bool:
    first_names = _normalized_hospital_names(first)
    second_names = _normalized_hospital_names(second)
    for left in first_names:
        for right in second_names:
            shorter = min(len(left), len(right))
            if left == right or (
                shorter >= 7 and (left in right or right in left)
            ):
                return True
            if shorter >= 8 and difflib.SequenceMatcher(None, left, right).ratio() >= 0.92:
                return True
    return False


def _same_osm_object(first: dict[str, Any], second: dict[str, Any]) -> bool:
    if first.get("id") and first.get("id") == second.get("id"):
        return True
    first_sources = {
        (source.get("type"), str(source.get("id")))
        for source in first.get("source_records", [])
        if isinstance(source, dict)
    }
    return any(
        (source.get("type"), str(source.get("id"))) in first_sources
        for source in second.get("source_records", [])
        if isinstance(source, dict)
    )


def _is_duplicate(first: dict[str, Any], second: dict[str, Any]) -> bool:
    if _same_osm_object(first, second):
        return True
    try:
        distance = _haversine_meters(
            float(first["lat"]),
            float(first["lng"]),
            float(second["lat"]),
            float(second["lng"]),
        )
    except (KeyError, TypeError, ValueError):
        return False
    return distance <= DEDUP_DISTANCE_METERS and _names_similar(first, second)


def _richness(record: dict[str, Any]) -> int:
    return (
        2 * bool(record.get("name_en"))
        + 2 * bool(record.get("phone"))
        + 2 * bool(record.get("address_ar"))
        + 2 * bool(record.get("governorate_ar"))
        + 2 * (record.get("emergency") is not None)
        + len(record.get("specialties") or [])
        + len(record.get("source_tags") or {})
        + len(record.get("source_records") or [])
    )


def merge_duplicate(
    existing: dict[str, Any],
    incoming: dict[str, Any],
    *,
    preserve_existing_classification: bool = False,
) -> dict[str, Any]:
    """Keep the richer OSM record while retaining approved base fields and provenance."""
    preferred, other = (
        (incoming, existing)
        if _richness(incoming) > _richness(existing)
        else (existing, incoming)
    )
    merged = copy.deepcopy(preferred)
    for key, value in other.items():
        if not merged.get(key) and value:
            merged[key] = copy.deepcopy(value)

    sources: dict[tuple[str, str], dict[str, Any]] = {}
    for source in (*existing.get("source_records", []), *incoming.get("source_records", [])):
        if not isinstance(source, dict):
            continue
        key = (str(source.get("type", "")), str(source.get("id", "")))
        sources[key] = copy.deepcopy(source)
    if sources:
        merged["source_records"] = list(sources.values())

    specialties = list(
        dict.fromkeys(
            [
                *(existing.get("specialties") or []),
                *(incoming.get("specialties") or []),
            ]
        )
    )
    if specialties:
        merged["specialties"] = specialties

    existing_point = existing.get("source_location_kind") == "point"
    incoming_point = incoming.get("source_location_kind") == "point"
    if existing_point or incoming_point:
        point = existing if existing_point else incoming
        merged["lat"], merged["lng"] = point["lat"], point["lng"]
        merged["source_location_kind"] = "point"
        merged["source_url"] = point.get("source_url") or merged.get("source_url")

    if preserve_existing_classification:
        for key in ("id", "type_ar", "emergency", "governorate_ar"):
            if existing.get(key) is not None:
                merged[key] = copy.deepcopy(existing[key])
    return merged


def _deduplicate_source_records(
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep each OSM object attached only to the matching hospital record."""
    owners: dict[tuple[str, str], set[int]] = {}
    for index, record in enumerate(records):
        for source in record.get("source_records", []):
            if not isinstance(source, dict):
                continue
            key = (str(source.get("type", "")), str(source.get("id", "")))
            owners.setdefault(key, set()).add(index)

    canonical_owners: dict[tuple[str, str], int] = {}
    for (object_type, object_id), owner_indices in owners.items():
        indices = sorted(owner_indices)
        if len(indices) == 1:
            canonical_owners[(object_type, object_id)] = indices[0]
            continue
        expected_id = f"osm-{object_type}-{object_id}"
        matching = [index for index in indices if records[index].get("id") == expected_id]
        if len(matching) != 1:
            raise ValueError(
                f"OSM source {object_type}/{object_id} is attached to multiple "
                "hospital records and has no unique canonical owner."
            )
        canonical_owners[(object_type, object_id)] = matching[0]

    result = copy.deepcopy(records)
    for index, record in enumerate(result):
        unique_sources = []
        seen_sources = set()
        for source in record.get("source_records", []):
            if not isinstance(source, dict):
                unique_sources.append(source)
                continue
            key = (str(source.get("type", "")), str(source.get("id", "")))
            if canonical_owners[key] == index and key not in seen_sources:
                unique_sources.append(source)
                seen_sources.add(key)
        record["source_records"] = unique_sources
    return result


def _deduplicate_base_records(
    base_records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for record in _deduplicate_source_records(base_records):
        match_index = next(
            (
                index
                for index, existing in enumerate(result)
                if _is_duplicate(existing, record)
            ),
            None,
        )
        if match_index is None:
            result.append(record)
            continue
        result[match_index] = merge_duplicate(
            result[match_index],
            record,
            preserve_existing_classification=True,
        )
    return result


def merge_hospitals(
    base_records: list[dict[str, Any]],
    osm_records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    merged = _deduplicate_base_records(base_records)
    is_base = [True] * len(merged)
    added: list[dict[str, Any]] = []
    duplicate_count = 0

    for incoming in osm_records:
        match_index = next(
            (
                index
                for index, record in enumerate(merged)
                if _is_duplicate(record, incoming)
            ),
            None,
        )
        if match_index is None:
            merged.append(copy.deepcopy(incoming))
            is_base.append(False)
            added.append(incoming)
            continue
        duplicate_count += 1
        merged[match_index] = merge_duplicate(
            merged[match_index],
            incoming,
            preserve_existing_classification=is_base[match_index],
        )

    return merged, added, duplicate_count


def _fetch_overpass(
    query: str,
    endpoints: tuple[str, ...] = OVERPASS_ENDPOINTS,
) -> tuple[dict[str, Any], str]:
    body = urllib.parse.urlencode({"data": query}).encode("utf-8")
    failures: list[str] = []
    for endpoint in endpoints:
        for attempt in range(3):
            request = urllib.request.Request(
                endpoint,
                data=body,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "ShefaGuide-AI hospital directory enrichment",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=240) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if payload.get("remark") or not isinstance(payload.get("elements"), list):
                    raise RuntimeError(
                        "Overpass returned an incomplete response: "
                        + str(payload.get("remark") or "missing elements")
                    )
                return payload, endpoint
            except urllib.error.HTTPError as error:
                failures.append(f"{endpoint}: HTTP {error.code}")
                if attempt < 2:
                    retry_after = error.headers.get("Retry-After")
                    delay = (
                        float(retry_after)
                        if retry_after and retry_after.isdigit()
                        else 2**attempt
                    )
                    time.sleep(min(delay, 30))
            except (
                urllib.error.URLError,
                TimeoutError,
                json.JSONDecodeError,
                RuntimeError,
            ) as error:
                failures.append(f"{endpoint}: {error}")
                if attempt < 2:
                    time.sleep(2**attempt)
    raise RuntimeError(
        "All configured Overpass endpoints failed: " + "; ".join(failures)
    )


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temp_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        temp_path.replace(path)
    finally:
        if temp_path and temp_path.exists():
            temp_path.unlink()


def _load_base_records() -> tuple[list[dict[str, Any]], Counter[str]]:
    with HOSPITALS_PATH.open(encoding="utf-8") as handle:
        source_records = json.load(handle)
    if not isinstance(source_records, list) or not all(
        isinstance(item, dict) for item in source_records
    ):
        raise ValueError(f"Hospital source file has an invalid shape: {HOSPITALS_PATH}")
    records = []
    counts: Counter[str] = Counter()
    for record in source_records:
        if not _has_clear_name(
            {
                "name:ar": record.get("name_ar"),
                "name:en": record.get("name_en"),
            }
        ):
            counts["base_excluded_unnamed"] += 1
            continue
        source_tags = dict(record.get("source_tags") or {})
        source_tags.setdefault("name", record.get("name_ar"))
        source_tags.setdefault("name:en", record.get("name_en"))
        if _is_non_hospital(source_tags):
            counts["base_excluded_non_hospital"] += 1
            continue
        if _coordinates(
            {"type": "node", "lat": record.get("lat"), "lon": record.get("lng")}
        ) is None:
            counts["base_excluded_out_of_bounds_or_missing_coordinates"] += 1
            continue
        records.append(record)
    counts["base_records_loaded"] = len(records)
    return records, counts


def _extract_osm_records(
    payload: dict[str, Any],
    governorates: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], Counter[str]]:
    elements = {
        (str(element.get("type")), str(element.get("id"))): element
        for element in payload.get("elements", [])
        if isinstance(element, dict)
    }
    counts: Counter[str] = Counter()
    records = []
    for element in elements.values():
        tags = element.get("tags", {})
        if not any(
            tags.get(key) == value
            for key, value in (
                ("amenity", "hospital"),
                ("healthcare", "hospital"),
                ("building", "hospital"),
                ("amenity", "clinic"),
                ("healthcare", "clinic"),
                ("healthcare", "centre"),
            )
        ):
            continue
        counts["hospital_classified_objects"] += 1
        if _is_non_hospital(tags):
            counts["excluded_non_hospital"] += 1
            continue
        if not _has_clear_name(tags):
            counts["excluded_unnamed"] += 1
            continue
        if _coordinates(element) is None:
            counts["excluded_out_of_bounds_or_missing_coordinates"] += 1
            continue
        record = map_osm_hospital(element, governorates)
        if record is None:
            counts["excluded_invalid_classification"] += 1
            continue
        counts["eligible_named_hospitals"] += 1
        records.append(record)
    return records, counts


def _report_by_governorate(records: list[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(record.get("governorate_ar") for record in records)
    return {name: counts.get(name, 0) for name in GOVERNORATES}


def run_enrichment(*, dry_run: bool = False, use_raw_snapshot: bool = False) -> dict[str, Any]:
    if use_raw_snapshot:
        with RAW_PATH.open(encoding="utf-8") as handle:
            raw_payload = json.load(handle)
        hospital_payload = raw_payload["hospital_response"]
        governorate_payload = raw_payload["governorate_response"]
        hospital_endpoint = raw_payload["hospital_endpoint"]
        governorate_endpoint = raw_payload["governorate_endpoint"]
        retrieved_at = raw_payload["retrieved_at"]
        hospital_query = raw_payload.get("hospital_query", HOSPITAL_QUERY)
    else:
        hospital_payload, hospital_endpoint = _fetch_overpass(HOSPITAL_QUERY)
        time.sleep(1)
        governorate_payload, governorate_endpoint = _fetch_overpass(GOVERNORATE_QUERY)
        retrieved_at = datetime.now(UTC).isoformat()
        hospital_query = HOSPITAL_QUERY
        raw_payload = {
            "source": "OpenStreetMap",
            "license": "ODbL-1.0",
            "attribution": "© OpenStreetMap contributors",
            "retrieved_at": retrieved_at,
            "hospital_query": hospital_query,
            "hospital_endpoint": hospital_endpoint,
            "hospital_response": hospital_payload,
            "governorate_query": GOVERNORATE_QUERY,
            "governorate_endpoint": governorate_endpoint,
            "governorate_response": governorate_payload,
        }
        _write_json_atomic(RAW_PATH, raw_payload)

    governorates = build_governorates(governorate_payload)
    base_records_before = len(json.loads(HOSPITALS_PATH.read_text(encoding="utf-8")))
    base_records, base_quality_counts = _load_base_records()
    base_missing_governorate = sum(
        not record.get("governorate_ar") for record in base_records
    )
    for record in base_records:
        record["governorate_ar"] = assign_governorate(record, governorates)

    osm_records, quality_counts = _extract_osm_records(
        hospital_payload, governorates
    )
    merged, added, duplicate_count = merge_hospitals(base_records, osm_records)
    base_duplicates_merged = len(base_records) - (len(merged) - len(added))
    for record in merged:
        record["governorate_ar"] = assign_governorate(record, governorates)

    if any(not record.get("governorate_ar") for record in merged):
        raise ValueError("The merged directory contains hospitals without a governorate.")
    if any(
        _coordinates(
            {"type": "node", "lat": record.get("lat"), "lon": record.get("lng")}
        )
        is None
        for record in merged
    ):
        raise ValueError("The merged directory contains invalid coordinates.")

    governorate_counts = _report_by_governorate(merged)
    covered_governorates = sum(count > 0 for count in governorate_counts.values())
    unique_osm_objects = {
        (str(element.get("type")), str(element.get("id")))
        for element in hospital_payload.get("elements", [])
        if isinstance(element, dict)
    }
    report = {
        "source": "OpenStreetMap",
        "retrieved_at": retrieved_at,
        "base_count": len(base_records),
        "base_count_before_filters": base_records_before,
        "base_duplicates_merged": base_duplicates_merged,
        "base_quality_counts": dict(base_quality_counts),
        "base_records_missing_governorate": base_missing_governorate,
        "osm_objects_received": len(hospital_payload.get("elements", [])),
        "osm_objects_eligible": len(osm_records),
        "duplicates_merged": duplicate_count,
        "new_records_added": len(added),
        "final_count": len(merged),
        "governorates_with_records": covered_governorates,
        "governorates_total": len(GOVERNORATES),
        "all_governorates_covered": covered_governorates == len(GOVERNORATES),
        "target_1100_met": len(merged) >= 1100,
        "per_governorate": governorate_counts,
        "examples_added": [
            {
                "id": record["id"],
                "name_ar": record["name_ar"],
                "name_en": record.get("name_en"),
                "governorate_ar": record["governorate_ar"],
                "source_url": record["source_url"],
            }
            for record in added[:20]
        ],
        "quality_counts": {
            **dict(base_quality_counts),
            **dict(quality_counts),
        },
        "raw_snapshot": str(RAW_PATH.relative_to(ROOT)),
        "hospital_endpoint": hospital_endpoint,
        "governorate_endpoint": governorate_endpoint,
        "dry_run": dry_run,
        "used_raw_snapshot": use_raw_snapshot,
    }

    if not dry_run:
        _write_json_atomic(HOSPITALS_PATH, merged)
        metadata = {}
        if METADATA_PATH.exists():
            with METADATA_PATH.open(encoding="utf-8") as handle:
                metadata = json.load(handle)
        initial_directory_records = metadata.get(
            "initial_directory_records",
            metadata.get("base_records_before_filters", base_records_before),
        )
        metadata.update(
            {
                "source": "OpenStreetMap",
                "source_url": "https://www.openstreetmap.org/",
                "retrieved_at": retrieved_at,
                "query_endpoint": hospital_endpoint,
                "license": "Open Data Commons Open Database License (ODbL) 1.0",
                "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
                "attribution": "© OpenStreetMap contributors",
                "hospital_query_endpoint": hospital_endpoint,
                "governorate_query_endpoint": governorate_endpoint,
                "hospital_query": hospital_query,
                "governorate_query": GOVERNORATE_QUERY,
                "query": hospital_query,
                "raw_snapshot": RAW_PATH.name,
                "initial_directory_records": initial_directory_records,
                "base_records_before_merge": len(base_records),
                "base_records_before_filters": base_records_before,
                "base_duplicates_merged": base_duplicates_merged,
                "base_quality_counts": dict(base_quality_counts),
                "osm_objects_received": report["osm_objects_received"],
                "source_objects_total": report["osm_objects_received"],
                "source_objects_unique": len(unique_osm_objects),
                "osm_records_eligible": len(osm_records),
                "named_hospitals_before_deduplication": len(osm_records),
                "duplicates_merged": duplicate_count,
                "duplicate_objects_merged": duplicate_count,
                "new_records_added": len(added),
                "records_total": len(merged),
                "records_with_phone": sum(bool(item.get("phone")) for item in merged),
                "records_with_specialties": sum(
                    bool(item.get("specialties")) for item in merged
                ),
                "records_with_emergency_tag": sum(
                    item.get("emergency") is not None for item in merged
                ),
                "records_with_emergency_yes": sum(
                    item.get("emergency") is True for item in merged
                ),
                "records_with_emergency_no": sum(
                    item.get("emergency") is False for item in merged
                ),
                "governorates_with_records": covered_governorates,
                "governorates_total": len(GOVERNORATES),
                "per_governorate": governorate_counts,
                "records_without_governorate": 0,
                "independently_verified": False,
            }
        )
        _write_json_atomic(METADATA_PATH, metadata)

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and report OSM data without replacing the official directory.",
    )
    parser.add_argument(
        "--use-raw-snapshot",
        action="store_true",
        help="Process the saved OSM responses instead of making new API requests.",
    )
    args = parser.parse_args()
    report = run_enrichment(
        dry_run=args.dry_run,
        use_raw_snapshot=args.use_raw_snapshot,
    )
    print(json.dumps(report, ensure_ascii=True, indent=2))
    if not report["target_1100_met"]:
        print(
            "WARNING: OpenStreetMap currently does not provide enough unique "
            "eligible records to reach 1,100; no records were fabricated."
        )


if __name__ == "__main__":
    main()
