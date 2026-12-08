from __future__ import annotations

from scripts.enrich_hospitals import (
    GOVERNORATE_QUERY,
    GOVERNORATES,
    HOSPITAL_QUERY,
    _deduplicate_base_records,
    _is_duplicate,
    _point_in_ring,
    assign_governorate,
    build_governorates,
    map_osm_hospital,
    merge_hospitals,
)


def _region(relation_id: int, name: str, name_en: str, center: tuple[float, float]):
    lat, lon = center
    return {
        "type": "relation",
        "id": relation_id,
        "tags": {
            "boundary": "administrative",
            "admin_level": "4",
            "name:ar": name,
            "name:en": name_en,
        },
        "center": {"lat": lat, "lon": lon},
        "members": [
            {
                "type": "way",
                "role": "outer",
                "geometry": [
                    {"lat": 29.0, "lon": 30.0},
                    {"lat": 29.0, "lon": 31.0},
                    {"lat": 30.0, "lon": 31.0},
                    {"lat": 30.0, "lon": 30.0},
                    {"lat": 29.0, "lon": 30.0},
                ],
            }
        ],
    }


def _hospital(
    object_id: int,
    name: str,
    *,
    lat: float = 30.0,
    lon: float = 31.0,
    tags: dict | None = None,
):
    return {
        "type": "node",
        "id": object_id,
        "lat": lat,
        "lon": lon,
        "tags": {"amenity": "hospital", "name": name, **(tags or {})},
    }


def test_queries_fetch_hospitals_and_real_governorate_geometry() -> None:
    assert 'area["ISO3166-1"="EG"]' in HOSPITAL_QUERY
    assert '["amenity"="hospital"]' in HOSPITAL_QUERY
    assert '["healthcare"="hospital"]' in HOSPITAL_QUERY
    assert '["healthcare"="centre"]' in HOSPITAL_QUERY
    assert '["amenity"="clinic"]' in HOSPITAL_QUERY
    assert '["healthcare"="clinic"]' in HOSPITAL_QUERY
    assert "out center tags;" in HOSPITAL_QUERY
    assert '["admin_level"="4"]' in GOVERNORATE_QUERY
    assert "out body geom;" in GOVERNORATE_QUERY


def test_hospital_mapper_filters_non_hospitals_and_allows_explicit_clinic_hospitals() -> None:
    assert map_osm_hospital(_hospital(1, "El Salam Hospital", tags={"amenity": "pharmacy"})) is None
    assert (
        map_osm_hospital(_hospital(2, "Veterinary Hospital", tags={"healthcare": "veterinary"}))
        is None
    )
    assert (
        map_osm_hospital(
            _hospital(
                3,
                "Small Clinic",
                tags={"amenity": "clinic", "healthcare": "clinic"},
            )
        )
        is None
    )
    assert map_osm_hospital(_hospital(7, "Nabq Dental Clinic")) is None
    assert map_osm_hospital(_hospital(4, "Unnamed", lat=32.0)) is None
    assert map_osm_hospital(_hospital(5, "Hospital")) is None
    assert map_osm_hospital(_hospital(8, "General Hospital", tags={"name:en": "Basic"})) is None

    explicit_clinic_hospital = map_osm_hospital(
        _hospital(
            6,
            "El Noor Hospital",
            tags={"amenity": "clinic", "healthcare": "clinic"},
        )
    )
    assert explicit_clinic_hospital is not None
    assert explicit_clinic_hospital["name_en"] == "El Noor Hospital"

    explicit_centre_hospital = map_osm_hospital(
        _hospital(
            10,
            "مستشفي النور",
            tags={"amenity": "", "healthcare": "centre"},
        )
    )
    assert explicit_centre_hospital is not None
    assert explicit_centre_hospital["name_ar"] == "مستشفي النور"

    assert (
        map_osm_hospital(
            _hospital(
                11,
                "El Noor Medical Centre",
                tags={"amenity": "", "healthcare": "centre"},
            )
        )
        is None
    )
    assert (
        map_osm_hospital(
            _hospital(
                12,
                "Cairo Hospital",
                tags={"amenity": "doctors"},
            )
        )
        is None
    )
    assert (
        map_osm_hospital(
            _hospital(
                13,
                "Medical Diagnostic Laboratory",
                tags={"amenity": "clinic", "healthcare": "clinic"},
            )
        )
        is None
    )
    assert (
        map_osm_hospital(
            _hospital(
                14,
                "Hospital Radiology Centre",
                tags={"amenity": "clinic", "healthcare": "clinic"},
            )
        )
        is not None
    )

    named_hospital = map_osm_hospital(_hospital(9, "El Noor Hospital and Clinic"))
    assert named_hospital is not None
    assert named_hospital["name_en"] == "El Noor Hospital and Clinic"


def test_governorate_assignment_uses_osm_polygon_when_address_is_missing() -> None:
    relation = _region(10, "القاهرة", "Cairo", (29.5, 30.5))
    payload = {"elements": [relation]}
    regions = build_governorates(
        {
            "elements": [
                _region(
                    index,
                    name,
                    next(iter(aliases)),
                    (29.5, 30.5),
                )
                for index, (name, aliases) in enumerate(GOVERNORATES.items(), start=1)
            ]
        }
    )
    ring = [(point["lat"], point["lon"]) for point in relation["members"][0]["geometry"]]
    assert _point_in_ring(29.5, 30.5, ring)
    assert assign_governorate({"lat": 29.5, "lng": 30.5}, regions) == "القاهرة"
    assert (
        assign_governorate(
            {
                "lat": 28.0,
                "lng": 30.0,
                "source_tags": {"addr:province:en": "Cairo"},
            },
            regions,
        )
        == "القاهرة"
    )
    assert payload["elements"][0]["id"] == relation["id"]


def test_duplicate_merge_enriches_base_without_merging_nearby_distinct_hospitals() -> None:
    base = {
        "id": "curated-1",
        "name_ar": "مستشفى النور",
        "name_en": "Al Nour Hospital",
        "lat": 30.0,
        "lng": 31.0,
        "type_ar": "مستشفى جامعي",
        "governorate_ar": "القاهرة",
        "specialties": ["cardiology"],
        "source_records": [{"type": "way", "id": 20, "tags": {"name": "مستشفى النور"}}],
    }
    same_hospital = {
        "id": "osm-node-21",
        "name_ar": "Al Nour Hospital",
        "name_en": "Al Nour Hospital",
        "lat": 30.0002,
        "lng": 31.0,
        "type_ar": "مستشفى وفق تصنيف OpenStreetMap",
        "phone": "12345",
        "specialties": ["general"],
        "source_records": [{"type": "node", "id": 21, "tags": {"name": "Al Nour Hospital"}}],
    }
    nearby_distinct = {
        **same_hospital,
        "id": "osm-node-22",
        "name_ar": "مستشفى القلب",
        "name_en": "Heart Hospital",
        "source_records": [{"type": "node", "id": 22, "tags": {"name": "Heart Hospital"}}],
    }
    merged, added, duplicate_count = merge_hospitals([base], [same_hospital, nearby_distinct])
    assert duplicate_count == 1
    assert len(added) == 1
    assert len(merged) == 2
    assert merged[0]["id"] == "curated-1"
    assert merged[0]["type_ar"] == "مستشفى جامعي"
    assert merged[0]["specialties"] == ["cardiology", "general"]
    assert merged[0]["phone"] == "12345"


def test_same_named_branches_far_apart_are_not_collapsed() -> None:
    cairo = map_osm_hospital(_hospital(31, "El Salam Hospital", lat=30.0, lon=31.0))
    alexandria = map_osm_hospital(_hospital(32, "El Salam Hospital", lat=31.2, lon=29.9))
    assert cairo is not None and alexandria is not None
    assert not _is_duplicate(cairo, alexandria)


def test_base_deduplication_merges_same_hospital_and_owns_each_osm_source_once() -> None:
    first = {
        "id": "osm-node-41",
        "name_ar": "مستشفى السلام العام",
        "name_en": "El Salam General Hospital",
        "lat": 30.0,
        "lng": 31.0,
        "source_records": [
            {"type": "node", "id": 41, "tags": {"name": "El Salam General Hospital"}},
            {"type": "way", "id": 42, "tags": {"name": "El Salam General Hospital"}},
        ],
    }
    second = {
        "id": "osm-way-42",
        "name_ar": "مستشفى السلام العام",
        "name_en": "El Salam General Hospital",
        "lat": 30.0001,
        "lng": 31.0,
        "source_records": [
            {"type": "way", "id": 42, "tags": {"name": "El Salam General Hospital"}},
        ],
    }

    merged = _deduplicate_base_records([first, second])

    assert len(merged) == 1
    sources = [(source["type"], source["id"]) for source in merged[0]["source_records"]]
    assert len(sources) == len(set(sources)) == 2
