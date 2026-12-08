"""Tests for nearest Egyptian hospitals lookup, Gemini Stage 2 tool ownership, and Zero-PHI GPS."""

from __future__ import annotations

import math
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent.gemma_reasoner import GemmaTriageAnalysis
from app.agent.session_store import sanitize_patient_profile, session_store
from app.agent.tools import reset_llm_circuit_breakers
from app.agent.verifier import (
    HOSPITAL_LOOKUP_SPECIALTY_AR,
    OUT_OF_SCOPE_RATIONALE_AR,
    OUT_OF_SCOPE_SPECIALTY_AR,
    VerifiedTriageOutput,
    build_verifier_prompt,
    run_gemini_verification,
)
from app.core.rate_limiter import rate_limiter
from app.db.crud import create_session_factory, init_db, list_audit_logs, list_escalations
from app.db.models import PatientProfile
from app.main import create_app
from app.schemas.triage import (
    DEFAULT_DISCLAIMER_AR,
    SourceCitation,
    SymptomCategory,
    TriageRequest,
    TriageResponse,
    UrgencyLevel,
)
from app.services import triage_service
from app.services.hospitals import (
    _is_non_hospital_facility,
    extract_coordinates_from_profile,
    find_nearest_hospitals_tool,
    format_hospital_candidates_for_verifier,
    haversine_km,
    is_hospital_lookup_intent,
    load_egypt_hospitals,
)

_EXPLICIT_HOSPITAL_NAME_RE = re.compile(
    r"مستشفى|مستشفي|\bhospital\b",
    re.IGNORECASE,
)


@pytest.fixture(autouse=True)
def _reset_state() -> None:
    session_store.reset()
    rate_limiter.reset()
    reset_llm_circuit_breakers()


# ===========================================================================
# 1. Haversine, Directory Loading, Intent Detection & Tool Ranking
# ===========================================================================


def test_haversine_and_load_egypt_hospitals() -> None:
    assert haversine_km(30.0444, 31.2357, 30.0444, 31.2357) == pytest.approx(0.0, abs=1e-6)
    # Cairo -> Alexandria is roughly 175-185 km straight-line
    cairo_alex = haversine_km(30.0444, 31.2357, 31.2001, 29.9187)
    assert 170.0 <= cairo_alex <= 190.0

    hospitals = load_egypt_hospitals()
    assert len(hospitals) >= 20
    assert all("lat" in h and "lng" in h and "name_ar" in h for h in hospitals)


def test_is_hospital_lookup_intent_detection() -> None:
    assert is_hospital_lookup_intent("فين أقرب مستشفى ليا؟") is True
    assert is_hospital_lookup_intent("اقرب مستشفي مني") is True
    assert is_hospital_lookup_intent("عايز مستشفى قريبة") is True
    assert is_hospital_lookup_intent("أقرب طوارئ") is True
    assert is_hospital_lookup_intent("مستشفيات قريبة مني") is True
    assert is_hospital_lookup_intent("nearest hospital please") is True

    # Non-lookup queries must return False
    assert is_hospital_lookup_intent("إيه أحلى مطعم في القاهرة؟") is False
    assert is_hospital_lookup_intent("رحت المستشفى امبارح وعملت تحليل") is False
    assert is_hospital_lookup_intent("عندي صداع خفيف من الصبح") is False


def test_find_nearest_hospitals_tool_rejects_invalid_coordinates() -> None:
    assert find_nearest_hospitals_tool(math.nan, 31.2357) == []
    assert find_nearest_hospitals_tool(30.0444, math.inf) == []
    assert find_nearest_hospitals_tool(-math.inf, 31.2357) == []
    assert find_nearest_hospitals_tool(95.0, 31.2357) == []
    assert find_nearest_hospitals_tool(30.0444, -185.0) == []
    assert extract_coordinates_from_profile({"latitude": float("nan"), "longitude": 31.2}) is None
    assert extract_coordinates_from_profile({"latitude": True, "longitude": 31.2}) is None
    assert extract_coordinates_from_profile({"latitude": 91.0, "longitude": 31.2}) is None


def test_find_nearest_hospitals_tool_specialty_and_proximity_bounds() -> None:
    # Central Cairo coordinates near Kasr Al-Ainy / Imbaba / Heart Institute
    hospitals_l4 = find_nearest_hospitals_tool(
        30.0315,
        31.2296,
        urgency_level=4,
        specialty_hint="طوارئ القلب والأوعية الدموية",
        limit=3,
    )
    assert 3 <= len(hospitals_l4) <= 5
    assert not any(h.emergency_alternative for h in hospitals_l4[:3])
    assert all(h.emergency_alternative for h in hospitals_l4[3:])
    assert [h.distance_km for h in hospitals_l4[:3]] == sorted(
        h.distance_km for h in hospitals_l4[:3]
    )
    # Every recommended hospital must remain within Cairo/Giza proximity (never Aswan/Alexandria)
    assert all(h.distance_km <= 20.0 for h in hospitals_l4)

    # Alexandria coordinates: must never recommend a Cairo heart hospital over Alexandria hospitals
    alex_hospitals = find_nearest_hospitals_tool(
        31.2036,
        29.9087,
        urgency_level=4,
        specialty_hint="طوارئ القلب",
        limit=3,
    )
    assert 3 <= len(alex_hospitals) <= 5
    assert [h.distance_km for h in alex_hospitals[:3]] == sorted(
        h.distance_km for h in alex_hospitals[:3]
    )
    assert all(h.distance_km <= 25.0 for h in alex_hospitals)


def test_specialty_matching_excludes_known_unrelated_hospitals_and_falls_back_to_general(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hospitals = (
        {
            "id": "eye",
            "name_ar": "مستشفى العيون",
            "type_ar": "مستشفى",
            "lat": 30.0002,
            "lng": 31.0,
            "specialties": ["ophthalmology"],
        },
        {
            "id": "psychiatry",
            "name_ar": "مستشفى الصحة النفسية",
            "type_ar": "مستشفى",
            "lat": 30.0004,
            "lng": 31.0,
            "specialties": ["psychiatry"],
        },
        {
            "id": "conflicting-tags",
            "name_ar": "مركز جراحات النساء والتوليد",
            "type_ar": "مستشفى",
            "lat": 30.0006,
            "lng": 31.0,
            "specialties": ["cardiology", "gynaecology"],
        },
        {
            "id": "nearest-general",
            "name_ar": "مستشفى عام قريب",
            "type_ar": "مستشفى",
            "lat": 30.0001,
            "lng": 31.0,
            "specialties": [],
        },
        {
            "id": "general",
            "name_ar": "مستشفى عام",
            "type_ar": "مستشفى عام",
            "lat": 30.008,
            "lng": 31.0,
            "specialties": ["general"],
        },
        {
            "id": "cardiology",
            "name_ar": "مستشفى القلب",
            "type_ar": "مستشفى",
            "lat": 30.003,
            "lng": 31.0,
            "specialties": ["cardiology"],
        },
    )
    monkeypatch.setattr(
        "app.services.hospitals.load_egypt_hospitals",
        lambda: hospitals,
    )

    results = find_nearest_hospitals_tool(
        30.0,
        31.0,
        specialty_hint="Cardiology",
        limit=4,
    )

    assert [hospital.id for hospital in results] == [
        "nearest-general",
        "cardiology",
        "general",
    ]


def test_specialty_matching_returns_no_known_mismatch_when_no_general_fallback_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hospitals = (
        {
            "id": "eye",
            "name_ar": "مستشفى العيون",
            "type_ar": "مستشفى",
            "lat": 30.001,
            "lng": 31.0,
            "specialties": ["ophthalmology"],
        },
    )
    monkeypatch.setattr(
        "app.services.hospitals.load_egypt_hospitals",
        lambda: hospitals,
    )

    assert (
        find_nearest_hospitals_tool(
            30.0,
            31.0,
            specialty_hint="أمراض القلب",
        )
        == []
    )


def test_respiratory_hint_does_not_match_psychiatric_hospitals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hospitals = (
        {
            "id": "psychiatry",
            "name_ar": "مستشفى الصحة النفسية",
            "type_ar": "مستشفى",
            "lat": 30.0001,
            "lng": 31.0,
            "specialties": ["psychiatry"],
        },
        {
            "id": "general",
            "name_ar": "مستشفى عام",
            "type_ar": "مستشفى عام",
            "lat": 30.001,
            "lng": 31.0,
            "specialties": [],
        },
        {
            "id": "pulmonology",
            "name_ar": "مستشفى الأمراض الصدرية والجهاز التنفسي",
            "type_ar": "مستشفى",
            "lat": 30.003,
            "lng": 31.0,
            "specialties": ["pulmonology"],
        },
    )
    monkeypatch.setattr(
        "app.services.hospitals.load_egypt_hospitals",
        lambda: hospitals,
    )

    results = find_nearest_hospitals_tool(
        30.0,
        31.0,
        specialty_hint="الأمراض الصدرية والجهاز التنفسي",
        limit=3,
    )

    assert [hospital.id for hospital in results] == ["general", "pulmonology"]


def test_pharmacies_and_veterinary_facilities_are_never_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hospitals = (
        {
            "id": "arabic-pharmacy",
            "name_ar": "صيدلية الشوا - Elshawwa Pharmacy",
            "type_ar": "مستشفى وفق تصنيف OpenStreetMap",
            "lat": 30.0001,
            "lng": 31.0,
            "source_records": [
                {
                    "tags": {
                        "amenity": "صيدلية",
                        "healthcare": "hospital",
                        "healthcare:speciality": "phrmacy",
                    }
                }
            ],
        },
        {
            "id": "english-pharmacy",
            "name_ar": "Ibrahim Shaaban Pharmacy",
            "type_ar": "مستشفى",
            "lat": 30.0002,
            "lng": 31.0,
            "source_tags": {"amenity": "hospital", "name": "Pharmancy"},
        },
        {
            "id": "veterinary-hospital",
            "name_ar": "مستشفى بيطري",
            "name_en": "German Veterinary Hospital Egypt",
            "type_ar": "مستشفى",
            "lat": 30.0003,
            "lng": 31.0,
            "source_tags": {"amenity": "hospital", "healthcare": "hospital"},
        },
        {
            "id": "tagged-veterinary",
            "name_ar": "مستشفى الرحمة",
            "type_ar": "مستشفى",
            "lat": 30.0004,
            "lng": 31.0,
            "source_records": [{"tags": {"amenity": "hospital", "healthcare": "veterinary"}}],
        },
        {
            "id": "general-hospital",
            "name_ar": "مستشفى عام",
            "type_ar": "مستشفى عام",
            "lat": 30.001,
            "lng": 31.0,
            "source_tags": {"amenity": "hospital"},
        },
    )
    monkeypatch.setattr(
        "app.services.hospitals.load_egypt_hospitals",
        lambda: hospitals,
    )

    results = find_nearest_hospitals_tool(30.0, 31.0)

    assert [hospital.id for hospital in results] == ["general-hospital"]


def test_emergency_priority_uses_only_explicit_emergency_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hospitals = (
        {
            "id": "university",
            "name_ar": "مستشفى جامعي",
            "type_ar": "مستشفى جامعي",
            "lat": 30.0005,
            "lng": 31.0,
            "emergency": None,
        },
        {
            "id": "tagged-emergency",
            "name_ar": "مستشفى قريب للطوارئ",
            "type_ar": "مستشفى",
            "lat": 30.01,
            "lng": 31.0,
            "emergency": True,
        },
    )
    monkeypatch.setattr(
        "app.services.hospitals.load_egypt_hospitals",
        lambda: hospitals,
    )

    results = find_nearest_hospitals_tool(
        30.0,
        31.0,
        urgency_level=4,
        limit=2,
    )

    assert [hospital.id for hospital in results] == ["university", "tagged-emergency"]
    assert all(not hospital.emergency_alternative for hospital in results)

    routine_results = find_nearest_hospitals_tool(
        30.0,
        31.0,
        urgency_level=2,
        limit=2,
    )
    assert [hospital.id for hospital in routine_results] == ["university", "tagged-emergency"]


def test_level_four_returns_nearest_three_then_two_unique_nearby_emergency_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hospitals = (
        {
            "id": "nearest-1",
            "name_ar": "مستشفى 1",
            "type_ar": "مستشفى",
            "lat": 30.0001,
            "lng": 31.0,
        },
        {
            "id": "emergency-1",
            "name_ar": "مستشفى طوارئ 1",
            "type_ar": "مستشفى",
            "lat": 30.0002,
            "lng": 31.0,
            "emergency": True,
        },
        {
            "id": "nearest-2",
            "name_ar": "مستشفى 2",
            "type_ar": "مستشفى",
            "lat": 30.0003,
            "lng": 31.0,
        },
        {
            "id": "emergency-2",
            "name_ar": "مستشفى طوارئ 2",
            "type_ar": "مستشفى",
            "lat": 30.0004,
            "lng": 31.0,
            "emergency": True,
        },
        {
            "id": "emergency-3",
            "name_ar": "مستشفى طوارئ 3",
            "type_ar": "مستشفى",
            "lat": 30.0005,
            "lng": 31.0,
            "emergency": True,
        },
        {
            "id": "far-emergency",
            "name_ar": "طوارئ بعيدة",
            "type_ar": "مستشفى",
            "lat": 30.3,
            "lng": 31.0,
            "emergency": True,
        },
    )
    monkeypatch.setattr(
        "app.services.hospitals.load_egypt_hospitals",
        lambda: hospitals,
    )

    results = find_nearest_hospitals_tool(30.0, 31.0, urgency_level=4, limit=3)

    assert [hospital.id for hospital in results] == [
        "nearest-1",
        "emergency-1",
        "nearest-2",
        "emergency-2",
        "emergency-3",
    ]
    assert [hospital.emergency_alternative for hospital in results] == [
        False,
        False,
        False,
        True,
        True,
    ]
    assert len({hospital.id for hospital in results}) == len(results)


def test_osm_snapshot_records_have_traceable_sources_and_valid_coordinates() -> None:
    hospitals = load_egypt_hospitals()

    assert hospitals
    assert len({hospital["id"] for hospital in hospitals}) == len(hospitals)
    assert all(hospital.get("source") == "OpenStreetMap" for hospital in hospitals)
    assert all(
        hospital.get("source_url", "").startswith("https://www.openstreetmap.org/")
        for hospital in hospitals
    )
    assert all(hospital.get("source_records") for hospital in hospitals)
    assert all(not _is_non_hospital_facility(hospital) for hospital in hospitals)
    assert all(
        extract_coordinates_from_profile(
            {"latitude": hospital.get("lat"), "longitude": hospital.get("lng")}
        )
        is not None
        for hospital in hospitals
    )
    for hospital in hospitals:
        for source in hospital["source_records"]:
            tags = source.get("tags", {})
            names = " ".join(str(tags.get(key) or "") for key in ("name", "name:ar", "name:en"))
            explicit_hospital_name = bool(_EXPLICIT_HOSPITAL_NAME_RE.search(names))
            assert tags.get("healthcare") not in {
                "doctor",
                "dentist",
                "pharmacy",
                "health_post",
                "physiotherapist",
            }
            assert tags.get("amenity") != "doctors"
            if tags.get("amenity") == "clinic" or tags.get("healthcare") in {"clinic", "centre"}:
                assert explicit_hospital_name
            assert (
                tags.get("amenity") == "hospital"
                or tags.get("healthcare") == "hospital"
                or tags.get("building") == "hospital"
                or explicit_hospital_name
            )
    source_ids = [
        (source.get("type"), source.get("id"))
        for hospital in hospitals
        for source in hospital["source_records"]
    ]
    assert len(source_ids) == len(set(source_ids))
    assert any(hospital.get("phone") is None for hospital in hospitals)


def test_osm_snapshot_has_no_nearby_arabic_english_nbe_duplicates() -> None:
    hospitals = load_egypt_hospitals()
    assert len(hospitals) > 555

    def is_nbe_hospital(hospital: dict[str, Any]) -> bool:
        names = " ".join(str(hospital.get(field) or "") for field in ("name_ar", "name_en")).lower()
        arabic_name = (
            names.replace("أ", "ا")
            .replace("إ", "ا")
            .replace("آ", "ا")
            .replace("ى", "ي")
            .replace("ة", "ه")
        )
        english_name = "".join(char for char in names if char.isascii() and char.isalnum())
        return (
            ("بنك" in arabic_name and "اهلي" in arabic_name)
            or ("bank" in english_name and ("ahly" in english_name or "ahli" in english_name))
            or "nationalbankofegypt" in english_name
            or english_name.startswith("nbehospital")
        )

    nbe_hospitals = [hospital for hospital in hospitals if is_nbe_hospital(hospital)]
    assert nbe_hospitals
    for index, first in enumerate(nbe_hospitals):
        for second in nbe_hospitals[index + 1 :]:
            assert (
                haversine_km(
                    first["lat"],
                    first["lng"],
                    second["lat"],
                    second["lng"],
                )
                > 0.3
            )


# ===========================================================================
# 2. Hardened POST /api/v1/hospitals/nearest Endpoint
# ===========================================================================


def test_post_nearest_hospitals_endpoint_validation_and_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SKIP_QDRANT_AUTO_INGEST", "1")
    app = create_app()
    app.state.db_engine = None
    client = TestClient(app, raise_server_exceptions=False)

    # GET must NOT be allowed (prevents GPS coordinates in URL access logs)
    get_resp = client.get("/api/v1/hospitals/nearest?lat=30.0444&lng=31.2357")
    assert get_resp.status_code == 405

    # Valid POST
    ok_resp = client.post(
        "/api/v1/hospitals/nearest",
        json={
            "latitude": 30.0315,
            "longitude": 31.2296,
            "limit": 3,
            "urgency_level": 4,
            "specialty_hint": "طوارئ",
        },
    )
    assert ok_resp.status_code == 200
    data = ok_resp.json()
    assert data["count"] == len(data["hospitals"])
    assert 3 <= data["count"] <= 5
    assert data["hospital_review_status"] == "unavailable"
    assert not any(hospital["emergency_alternative"] for hospital in data["hospitals"][:3])
    assert all(hospital["emergency_alternative"] for hospital in data["hospitals"][3:])
    # Raw user coordinates are not echoed in the top-level response
    assert "latitude" not in data
    assert "longitude" not in data

    # Invalid coordinates -> 422
    bad_range = client.post(
        "/api/v1/hospitals/nearest",
        json={"latitude": 120.0, "longitude": 31.23},
    )
    assert bad_range.status_code == 422

    # Extra unknown field -> 422 (extra="forbid")
    bad_extra = client.post(
        "/api/v1/hospitals/nearest",
        json={"latitude": 30.03, "longitude": 31.23, "unexpected": "x"},
    )
    assert bad_extra.status_code == 422

    # Boolean coordinates -> 422 (never coerced to 1.0 / 0.0)
    bad_bool = client.post(
        "/api/v1/hospitals/nearest",
        json={"latitude": True, "longitude": False},
    )
    assert bad_bool.status_code == 422

    # Rate limit enforcement
    rate_limiter.reset()
    monkeypatch.setattr(rate_limiter, "is_allowed", lambda _ip, path=None: (False, 42))
    rl_resp = client.post(
        "/api/v1/hospitals/nearest",
        json={"latitude": 30.0315, "longitude": 31.2296},
    )
    assert rl_resp.status_code == 429
    assert rl_resp.headers.get("retry-after") == "42"


# ===========================================================================
# 3. Gemini Stage 2 Verifier Ownership & Zero-PHI Prompt Boundary
# ===========================================================================


def test_verifier_prompt_never_contains_raw_gps_coordinates() -> None:
    raw_lat = 30.031542
    raw_lng = 31.229619
    hospitals = find_nearest_hospitals_tool(raw_lat, raw_lng, limit=3)
    candidates = format_hospital_candidates_for_verifier(hospitals)

    # Even if someone passes raw latitude/longitude inside patient_profile or candidate dicts,
    # build_verifier_prompt must strip them completely.
    dirty_candidates = [{**c, "latitude": raw_lat, "longitude": raw_lng} for c in candidates]
    prompt = build_verifier_prompt(
        "عندي كحة ناشفة من يومين",
        patient_profile={"age": 35, "latitude": raw_lat, "longitude": raw_lng},
        candidate_hospitals=dirty_candidates,
    )

    assert str(raw_lat) not in prompt
    assert str(raw_lng) not in prompt
    assert "30.031542" not in prompt
    assert "31.229619" not in prompt
    assert "include_nearest_hospitals" in prompt
    assert hospitals[0].name_ar in prompt


def test_verifier_include_nearest_hospitals_true_and_false() -> None:
    citation = SourceCitation(
        doc_id="NHS-CARDIO-002",
        source="NHS",
        title="Cough guidance",
        url="https://www.nhs.uk/conditions/cough/",
        snippet="Persistent cough evaluation guidance.",
    )
    gemma = GemmaTriageAnalysis(
        out_of_scope=False,
        assessed_urgency=UrgencyLevel.ROUTINE_SPECIALIST,
        symptom_category=SymptomCategory.CARDIOPULMONARY,
        red_flag_suspected=False,
        recommended_specialty_en="Pulmonology",
        recommended_specialty_ar="الأمراض الصدرية",
        rag_supporting_doc_ids=["NHS-CARDIO-002"],
        missing_clinical_info=[],
        clinical_reasoning_notes="Mild cough.",
    )

    def _invoke_true(_schema: Any, _prompt: str) -> tuple[dict[str, Any], str]:
        return (
            {
                "out_of_scope": False,
                "verified_urgency": 1,
                "symptom_category": "cardiopulmonary",
                "red_flag_suspected": False,
                "recommended_specialty_ar": "الأمراض الصدرية",
                "rationale_ar": "ألف سلامة عليك! الأفضل تحجز كشف صدرية للاطمئنان على الكحة.",
                "clarifying_questions": [],
                "selected_doc_ids": ["NHS-CARDIO-002"],
                "rag_grounded": True,
                "include_nearest_hospitals": True,
            },
            "gemini",
        )

    out_true = run_gemini_verification(
        "عندي كحة ناشفة من يومين",
        gemma_analysis=gemma,
        retrieved_citations=[citation],
        invoke_fn=_invoke_true,
    )
    assert out_true is not None
    assert out_true.include_nearest_hospitals is True

    def _invoke_false(_schema: Any, _prompt: str) -> tuple[dict[str, Any], str]:
        return (
            {
                "out_of_scope": False,
                "verified_urgency": 3,
                "symptom_category": "unknown",
                "red_flag_suspected": False,
                "recommended_specialty_ar": "باطنة عامة",
                "rationale_ar": "ألف سلامة عليك! ممكن توضحلي بتحس بإيه بالظبط ومن امتى؟",
                "clarifying_questions": ["الأعراض بدأت من امتى؟"],
                "selected_doc_ids": ["NHS-CARDIO-002"],
                "rag_grounded": True,
                "include_nearest_hospitals": False,
            },
            "gemini",
        )

    out_false = run_gemini_verification(
        "حاسس إني تعبان ومش فاهم ليه",
        gemma_analysis=None,
        retrieved_citations=[citation],
        invoke_fn=_invoke_false,
    )
    assert out_false is not None
    assert out_false.include_nearest_hospitals is False


# ===========================================================================
# 4. Standalone Hospital Lookup, Out-of-Scope, and Level 4 Fast-Path
# ===========================================================================


@pytest.mark.asyncio
async def test_standalone_hospital_lookup_with_and_without_coords(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Disable live external LLM calls so we deterministically verify Gemini helper fallback too
    monkeypatch.setattr(
        "app.agent.tools._invoke_verifier_via_tools",
        lambda _schema, _prompt: None,
    )

    # A) With coordinates -> returns 3 hospitals, urgency 1, NOT out_of_scope
    req_with_gps = TriageRequest(
        session_id="sess-hosp-gps",
        user_input="فين أقرب مستشفى ليا؟",
        patient_profile={"latitude": 30.0315, "longitude": 31.2296},
    )
    resp_with_gps = await triage_service.process_triage(req_with_gps)
    assert resp_with_gps.urgency_level == UrgencyLevel.ROUTINE_SPECIALIST
    assert resp_with_gps.recommended_specialty == HOSPITAL_LOOKUP_SPECIALTY_AR
    assert resp_with_gps.recommended_specialty != OUT_OF_SCOPE_SPECIALTY_AR
    assert 3 <= len(resp_with_gps.nearest_hospitals) <= 5
    assert resp_with_gps.disclaimer_ar == DEFAULT_DISCLAIMER_AR

    # B) Without coordinates -> returns empty list + polite Arabic GPS prompt, NOT out_of_scope
    req_no_gps = TriageRequest(
        session_id="sess-hosp-nogps",
        user_input="فين أقرب مستشفى ليا؟",
    )
    resp_no_gps = await triage_service.process_triage(req_no_gps)
    assert resp_no_gps.urgency_level == UrgencyLevel.ROUTINE_SPECIALIST
    assert resp_no_gps.recommended_specialty == HOSPITAL_LOOKUP_SPECIALTY_AR
    assert resp_no_gps.recommended_specialty != OUT_OF_SCOPE_SPECIALTY_AR
    assert resp_no_gps.nearest_hospitals == []
    assert "تحديد موقعي GPS" in resp_no_gps.rationale_ar
    assert resp_no_gps.disclaimer_ar == DEFAULT_DISCLAIMER_AR


@pytest.mark.asyncio
async def test_genuine_out_of_scope_with_coords_never_returns_hospitals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _mock_oos_agent(req: TriageRequest) -> TriageResponse:
        return TriageResponse(
            session_id=req.session_id,
            urgency_level=UrgencyLevel.AMBIGUOUS_SEE_DOCTOR,
            recommended_specialty=OUT_OF_SCOPE_SPECIALTY_AR,
            symptom_category=SymptomCategory.UNKNOWN,
            rationale_ar=OUT_OF_SCOPE_RATIONALE_AR,
            clarifying_questions=["تحب تحكيلي بتحس بأي أعراض جسدية دلوقتي؟"],
            negated_red_flags=[],
            citations=[],
            disclaimer_ar=DEFAULT_DISCLAIMER_AR,
            escalation_triggered=False,
        )

    monkeypatch.setattr("app.agent.graph.run_triage_agent", _mock_oos_agent)

    req = TriageRequest(
        session_id="sess-oos-gps",
        user_input="إيه أحلى مطعم في القاهرة؟",
        patient_profile={"latitude": 30.0315, "longitude": 31.2296},
    )
    resp = await triage_service.process_triage(req)
    assert resp.recommended_specialty == OUT_OF_SCOPE_SPECIALTY_AR
    assert resp.nearest_hospitals == []


@pytest.mark.asyncio
async def test_level4_emergency_fast_path_attaches_hospitals_without_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ensure Gemini / Gemma are completely unavailable
    monkeypatch.setattr("app.agent.tools._invoke_verifier_via_tools", lambda *a, **kw: None)
    monkeypatch.setattr("app.agent.gemma_reasoner.has_live_gemma_reasoner_config", lambda: False)

    req = TriageRequest(
        session_id="sess-l4-geo",
        user_input="عندي ألم شديد في الصدر ومش قادر آخد نفسي ورايح لدراعي الشمال",
        patient_profile={"latitude": 30.0315, "longitude": 31.2296},
    )
    resp = await triage_service.process_triage(req)
    assert resp.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION
    assert resp.escalation_triggered is True
    assert "طوارئ" in resp.recommended_specialty
    assert 3 <= len(resp.nearest_hospitals) <= 5
    assert resp.nearest_hospitals[0].distance_km <= 5.0


# ===========================================================================
# 5. Server-Side Zero-PHI Guarantees (Session Store, DB Models, Audit & Escalation)
# ===========================================================================


@pytest.mark.asyncio
async def test_zero_phi_gps_stripped_from_session_store_and_db_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. PatientProfile ORM model must NOT define latitude or longitude columns
    assert not hasattr(PatientProfile, "latitude")
    assert not hasattr(PatientProfile, "longitude")

    # 2. sanitize_patient_profile strips latitude/longitude
    sanitized = sanitize_patient_profile(
        {"age": 42, "gender": "male", "latitude": 30.0315, "longitude": 31.2296}
    )
    assert sanitized == {"age": 42, "gender": "male"}
    assert "latitude" not in sanitized
    assert "longitude" not in sanitized

    # 3. Full triage request with GPS must NOT store coords in EphemeralSessionStore,
    #    audit_logs, or escalation_queue.
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    await init_db(engine)
    monkeypatch.setenv("SKIP_QDRANT_AUTO_INGEST", "1")
    app = create_app()
    app.state.db_engine = engine
    app.state.sync_audit = True

    client = TestClient(app, raise_server_exceptions=False)

    # PATCH /api/v1/auth/location must NOT exist
    patch_loc = client.patch(
        "/api/v1/auth/location",
        json={"latitude": 30.0315, "longitude": 31.2296},
    )
    assert patch_loc.status_code in (404, 405)

    triage_resp = client.post(
        "/api/v1/triage",
        json={
            "session_id": "sess-zerophi-gps",
            "user_input": "عندي ألم شديد في صدري ومش قادر أتنفس",
            "patient_profile": {
                "age": 50,
                "latitude": 30.031542,
                "longitude": 31.229619,
            },
        },
    )
    assert triage_resp.status_code == 200
    body = triage_resp.json()
    assert body["urgency_level"] == 4
    assert 3 <= len(body["nearest_hospitals"]) <= 5

    # Verify EphemeralSessionStore has NO coordinates
    rec = session_store.get_session("sess-zerophi-gps")
    assert rec is not None
    assert rec.patient_profile is not None
    assert "latitude" not in rec.patient_profile
    assert "longitude" not in rec.patient_profile
    assert "30.031542" not in str(rec)
    assert "31.229619" not in str(rec)

    # Verify audit_logs and escalation_queue have NO coordinates
    async with create_session_factory(engine)() as db_sess:
        audits, _, _, _ = await list_audit_logs(db_sess, limit=10)
        escalations = await list_escalations(db_sess, limit=10)
        assert len(audits) >= 1
        assert len(escalations) >= 1
        for row in audits:
            blob = f"{row.scrubbed_input} {row.recommended_specialty} {row.rationale}"
            assert "30.031542" not in blob
            assert "31.229619" not in blob
        for esc in escalations:
            blob = f"{esc.scrubbed_summary} {esc.detected_red_flags}"
            assert "30.031542" not in blob
            assert "31.229619" not in blob

    await engine.dispose()


def test_verified_triage_output_backward_compatible_default() -> None:
    """Ensure existing callers constructing VerifiedTriageOutput without include_nearest_hospitals still work."""
    out = VerifiedTriageOutput(
        verified_urgency=UrgencyLevel.ROUTINE_SPECIALIST,
        rationale_ar="ألف سلامة عليك، يرجى متابعة طبيب باطنة.",
    )
    assert out.include_nearest_hospitals is False


def test_hospitals_module_has_no_utf8_bom() -> None:
    """Ensure app/services/hospitals.py has no leading UTF-8 BOM."""
    from pathlib import Path

    raw = (Path(__file__).resolve().parents[1] / "app" / "services" / "hospitals.py").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")


@pytest.mark.asyncio
async def test_end_to_end_langgraph_verifier_hospital_ownership_and_zero_phi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Zero-PHI hospital candidates propagate through LangGraph into Gemini Stage 2
    and that process_triage honors Gemini's include_nearest_hospitals=False vs True decision."""
    from app.agent import gemma_reasoner as gr_mod
    from app.agent import tools as tools_mod
    from app.rag import retriever as ret_mod

    monkeypatch.setattr(ret_mod, "retrieve_guidelines", lambda *a, **kw: [])
    monkeypatch.setattr(gr_mod, "has_live_gemma_reasoner_config", lambda: True)

    def _fake_gemma(scrubbed_input: str = "", **_kw: Any) -> GemmaTriageAnalysis:
        return GemmaTriageAnalysis(
            out_of_scope=False,
            assessed_urgency=UrgencyLevel.ROUTINE_SPECIALIST,
            symptom_category=SymptomCategory.CARDIOPULMONARY,
            red_flag_suspected=False,
            recommended_specialty_en="Pulmonology",
            recommended_specialty_ar="الأمراض الصدرية",
            rag_supporting_doc_ids=[],
            missing_clinical_info=[],
            clinical_reasoning_notes="Mild dry cough.",
        )

    monkeypatch.setattr(gr_mod, "run_gemma_triage_analysis", _fake_gemma)
    monkeypatch.setattr(gr_mod, "run_gemma_analysis", _fake_gemma)

    captured_prompts: list[str] = []

    def _make_verifier(include_flag: bool):
        def _fake_invoke(_schema: Any, prompt: str) -> tuple[dict[str, Any], str]:
            captured_prompts.append(prompt)
            return (
                {
                    "out_of_scope": False,
                    "verified_urgency": 1,
                    "symptom_category": "cardiopulmonary",
                    "red_flag_suspected": False,
                    "recommended_specialty_ar": "الأمراض الصدرية",
                    "rationale_ar": "ألف سلامة عليك! يرجى مراجعة طبيب صدرية للاطمئنان على الكحة.",
                    "clarifying_questions": [],
                    "selected_doc_ids": [],
                    "rag_grounded": True,
                    "include_nearest_hospitals": include_flag,
                },
                "gemini",
            )

        return _fake_invoke

    # 1. Gemini decides include_nearest_hospitals=False -> 0 hospitals attached
    monkeypatch.setattr(tools_mod, "_invoke_verifier_via_tools", _make_verifier(False))
    req_false = TriageRequest(
        session_id="sess-e2e-hosp-false",
        user_input="عندي كحة ناشفة من يومين ومفيش ضيق نفس ولا سخونية",
        patient_profile={"age": 30, "latitude": 30.031542, "longitude": 31.229619},
    )
    resp_false = await triage_service.process_triage(req_false)
    assert len(captured_prompts) == 1
    assert "Nearest Hospital Tool Candidates" in captured_prompts[0]
    assert "30.031542" not in captured_prompts[0]
    assert "31.229619" not in captured_prompts[0]
    assert resp_false.nearest_hospitals == []

    # 2. Gemini decides include_nearest_hospitals=True -> 3 hospitals attached
    monkeypatch.setattr(tools_mod, "_invoke_verifier_via_tools", _make_verifier(True))
    req_true = TriageRequest(
        session_id="sess-e2e-hosp-true",
        user_input="عندي كحة ناشفة من يومين ومفيش ضيق نفس ولا سخونية",
        patient_profile={"age": 30, "latitude": 30.031542, "longitude": 31.229619},
    )
    resp_true = await triage_service.process_triage(req_true)
    assert len(captured_prompts) == 2
    assert 3 <= len(resp_true.nearest_hospitals) <= 5
