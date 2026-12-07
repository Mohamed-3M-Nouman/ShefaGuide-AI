"""Tests for Person 1: patient DB (#1), sign up / login / me with JWT (#2), admin error log (#13).

Runs on a temporary SQLite file by default. Set TEST_DATABASE_URL to run on PostgreSQL, e.g.
postgresql+asyncpg://shefaguide:shefaguide_secret@localhost:5433/shefaguide_audit
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import NullPool

from app.api import auth
from app.core.config import settings
from app.core.rate_limiter import rate_limiter
from app.db.crud import (
    AuditLogCreate,
    create_engine,
    create_session_factory,
    increment_governorate_daily_activity,
    list_error_logs,
    log_interaction,
    record_error,
)
from app.db.models import Base, User
from app.main import create_app
from app.safety.pii_scrubber import contains_pii
from app.schemas.triage import SymptomCategory, UrgencyLevel
from app.services import triage_service

TEST_SECRET = "test-jwt-secret-for-pytest-only-0123456789"
ADMIN_EMAIL = "admin@shefaguide.test"
ADMIN_PASSWORD = "Admin-Pass-123"
SUPERVISOR_KEY = "test-supervisor-key"

PATIENT = {
    "name": "Mona Patient",
    "email": "Mona@Example.com",
    "password": "s3cret-pass",
    "age": 28,
    "gender": "female",
    "chronic_conditions": ["سكر", "  ضغط  ", ""],
    "allergies": ["penicillin"],
}


def _run(coro: Any) -> Any:
    # asyncio.Runner, not asyncio.run: eval/run_eval.py patches asyncio.run globally on import.
    with asyncio.Runner() as runner:
        return runner.run(coro)


async def db_crud_get_user_by_email(session: Any, email: str) -> Any:
    from app.db.crud import get_user_by_email

    return await get_user_by_email(session, email)


@pytest.fixture
def engine(tmp_path: Path) -> Generator[AsyncEngine, None, None]:
    url = os.getenv("TEST_DATABASE_URL") or f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}"
    # NullPool: the engine is used from several event loops (setup, TestClient, teardown).
    eng = create_engine(url, poolclass=NullPool)

    async def _reset() -> None:
        async with eng.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)

    _run(_reset())
    yield eng
    _run(eng.dispose())


@pytest.fixture
def app(engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", TEST_SECRET)
    monkeypatch.setattr(settings, "ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setattr(settings, "ADMIN_NAME", "Clinic Admin")
    monkeypatch.setattr(settings, "SUPERVISOR_API_KEY", SUPERVISOR_KEY)
    rate_limiter.reset()
    application = create_app()
    application.state.db_engine = engine  # injected: lifespan skips init, so seed explicitly
    application.state.sync_audit = True
    _run(auth.seed_admin_from_env(engine))

    def boom(phone: str = "") -> None:
        raise RuntimeError(f"LLM provider failed for patient Ahmed, phone {phone}")

    application.add_api_route("/api/v1/_test/boom", boom, methods=["GET"])
    return application


@pytest.fixture
def client(app: FastAPI) -> Generator[TestClient, None, None]:
    # headers={} so the conftest default X-Supervisor-Key is NOT sent: auth must come from us.
    with TestClient(app, headers={}, raise_server_exceptions=False) as test_client:
        yield test_client


_CAPTURED_VERIFICATION_OTP: dict[str, str] = {}


def _install_otp_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    """Capture the plaintext verification OTP the app tries to email (no real send)."""
    real_build = auth.email_service.build_verification_email

    def _capture_build(otp: str, expire_minutes: int) -> tuple[str, str, str]:
        _CAPTURED_VERIFICATION_OTP["otp"] = otp
        return real_build(otp, expire_minutes)

    monkeypatch.setattr(auth.email_service, "build_verification_email", _capture_build)
    monkeypatch.setattr(auth.email_service, "send_email", lambda *a, **k: None)


def _signup(client: TestClient, **overrides: Any) -> Any:
    return client.post("/api/v1/auth/signup", json={**PATIENT, **overrides})


def _signup_verified(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, **overrides: Any
) -> Any:
    """Sign up, capture the verification OTP, verify, and return the login AuthResponse JSON."""
    _CAPTURED_VERIFICATION_OTP.clear()
    signup_res = _signup(client, **overrides)
    assert signup_res.status_code == 201, signup_res.text
    otp = _CAPTURED_VERIFICATION_OTP.get("otp")
    assert otp is not None, "verification OTP was not generated"
    verify_res = client.post(
        "/api/v1/auth/verify-email",
        json={"email": overrides.get("email", PATIENT["email"]), "otp": otp},
    )
    assert verify_res.status_code == 200, verify_res.text
    return verify_res.json()


def _login(client: TestClient, email: str, password: str) -> Any:
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _admin_token(client: TestClient) -> str:
    response = _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def test_account_workspace_is_restored_only_for_its_authenticated_owner(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    first = _signup_verified(client, monkeypatch, **PATIENT)
    second = _signup_verified(
        client,
        monkeypatch,
        name="Other Patient",
        email="other@example.com",
        password="s3cret-pass",
    )
    assert first["user"]["id"] != second["user"]["id"]
    second_headers = _bearer(second["access_token"])
    second_workspace_before = client.get(
        "/api/v1/auth/workspace",
        headers=second_headers,
    )
    assert second_workspace_before.status_code == 200
    assert second_workspace_before.json()["workspace_initialized"] is False
    headers = _bearer(first["access_token"])
    workspace = {
        "sessions": [
            {
                "id": "owned-session-1",
                "title": "زيارة الطبيب",
                "messages": [{"role": "user", "content": "أعاني من صداع متكرر"}],
            }
        ],
        "active_session_id": "owned-session-1",
        "saved_passes": [{"id": "pass-1", "summary": "ملخص صحي"}],
        "medical_profile": {
            "age": 28,
            "gender": "female",
            "chronic_conditions": ["سكر"],
            "allergies": ["penicillin"],
            "medications": ["دواء منتظم"],
            "governorate": "القاهرة",
        },
    }

    saved = client.put("/api/v1/auth/workspace", json=workspace, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.json()["workspace_initialized"] is True
    assert saved.json()["medical_profile"]["medications"] == ["دواء منتظم"]
    assert saved.json()["medical_profile"]["governorate"] == "القاهرة"

    restored = client.get("/api/v1/auth/workspace", headers=headers)
    assert restored.status_code == 200
    assert restored.json()["sessions"] == workspace["sessions"]
    assert restored.json()["saved_passes"] == workspace["saved_passes"]

    other_workspace = client.get(
        "/api/v1/auth/workspace",
        headers=second_headers,
    )
    assert other_workspace.status_code == 200
    assert other_workspace.json()["workspace_initialized"] is False
    assert other_workspace.json()["sessions"] == []
    assert other_workspace.json()["saved_passes"] == []
    assert client.get("/api/v1/auth/workspace").status_code == 401


def test_admin_analytics_and_hospital_review_require_admin_and_persist(
    client: TestClient,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_otp_capture(monkeypatch)
    patient = _signup_verified(client, monkeypatch, **PATIENT)
    patient_headers = _bearer(patient["access_token"])
    assert client.get("/api/v1/admin/analytics", headers=patient_headers).status_code == 403

    today = datetime.now(UTC).date()

    async def seed_analytics() -> None:
        async with create_session_factory(engine)() as session, session.begin():
            await log_interaction(
                session,
                AuditLogCreate(
                    session_id="analytics-critical-1",
                    user_input="حالة طوارئ للاختبار",
                    symptom_category=SymptomCategory.CARDIOPULMONARY,
                    urgency_level=UrgencyLevel.EMERGENCY_ESCALATION,
                    recommended_specialty="طوارئ القلب",
                    escalation_triggered=True,
                ),
            )
            await increment_governorate_daily_activity(
                session,
                governorate="القاهرة",
                activity_day=today,
            )

    _run(seed_analytics())
    admin_headers = _bearer(_admin_token(client))
    analytics = client.get(
        "/api/v1/admin/analytics",
        params={"start_date": today.isoformat(), "end_date": today.isoformat()},
        headers=admin_headers,
    )
    assert analytics.status_code == 200, analytics.text
    assert analytics.json()["total_assessments"] == 1
    assert analytics.json()["critical_assessments"] == 1
    assert analytics.json()["critical_percentage"] == 100
    assert analytics.json()["active_governorates"] == [{"governorate": "القاهرة", "count": 1}]

    critical_alerts = client.get(
        "/api/v1/escalations",
        params={
            "start_date": today.isoformat(),
            "end_date": today.isoformat(),
            "urgency_level": 4,
        },
        headers=admin_headers,
    )
    assert critical_alerts.status_code == 200, critical_alerts.text
    assert critical_alerts.json()["count"] == 1
    assert critical_alerts.json()["items"][0]["urgency_level"] == 4
    assert client.get(
        "/api/v1/escalations",
        params={
            "start_date": (today + timedelta(days=1)).isoformat(),
            "end_date": today.isoformat(),
        },
        headers=admin_headers,
    ).status_code == 422

    hospitals = client.get("/api/v1/admin/hospitals", headers=admin_headers)
    assert hospitals.status_code == 200, hospitals.text
    first_hospital = hospitals.json()["items"][0]
    hospital_id = first_hospital["id"]
    disabled = client.patch(
        f"/api/v1/admin/hospitals/{hospital_id}",
        json={"is_active": False, "review_note": "تم تعطيله للاختبار"},
        headers=admin_headers,
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["is_active"] is False
    assert disabled.json()["review_note"] == "تم تعطيله للاختبار"
    inactive = client.get(
        "/api/v1/admin/hospitals",
        params={"status": "inactive", "query": hospital_id},
        headers=admin_headers,
    )
    assert inactive.status_code == 200
    assert [item["id"] for item in inactive.json()["items"]] == [hospital_id]
    assert (
        client.get("/api/v1/admin/hospitals", headers=patient_headers).status_code
        == 403
    )


# --------------------------------------------------------------------------- #1 + #2 sign up


def test_signup_returns_contract_and_stores_profile(
    client: TestClient, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    response = _signup(client, role="admin")  # a client-sent role must be ignored
    assert response.status_code == 201, response.text
    body = response.json()

    assert set(body) == {"verification_required", "message", "email"}
    assert body["verification_required"] is True
    assert body["email"] == "Mona@example.com"

    otp = _CAPTURED_VERIFICATION_OTP["otp"]
    verified = client.post(
        "/api/v1/auth/verify-email", json={"email": "mona@example.com", "otp": otp}
    )
    assert verified.status_code == 200, verified.text
    vbody = verified.json()
    assert set(vbody) == {"access_token", "token_type", "role", "user"}
    assert vbody["role"] == "patient"
    assert vbody["token_type"] == "bearer"
    user = vbody["user"]
    assert isinstance(user["id"], int)
    assert user == {
        "id": user["id"],
        "name": "Mona Patient",
        "email": "mona@example.com",
        "age": 28,
        "gender": "female",
        "chronic_conditions": ["سكر", "ضغط"],
        "allergies": ["penicillin"],
    }
    claims = jwt.decode(vbody["access_token"], TEST_SECRET, algorithms=["HS256"])
    assert claims["sub"] == str(user["id"]) and claims["role"] == "patient"

    async def _row() -> tuple[str, str, bool]:
        async with create_session_factory(engine)() as session:
            row = await session.scalar(select(User).where(User.id == user["id"]))
            return row.password_hash, row.role, row.is_verified

    password_hash, role, is_verified = _run(_row())
    assert role == "patient"
    assert is_verified is True
    assert password_hash.startswith("$2b$") and PATIENT["password"] not in password_hash


def test_signup_duplicate_email_is_409_case_insensitive(client: TestClient) -> None:
    assert _signup(client).status_code == 201
    duplicate = _signup(client, email="MONA@example.COM")
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "Email is already registered"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("password", "pw1"),
        ("password", "x" * 73),
        ("email", "not-an-email"),
        ("gender", "other"),
        ("age", 200),
        ("name", " "),
    ],
)
def test_signup_validation_errors_do_not_echo_input(
    client: TestClient, field: str, value: Any
) -> None:
    response = _signup(client, **{field: value})
    assert response.status_code == 422
    raw = response.text
    assert "s3cret-pass" not in raw
    if field == "password":
        assert value not in raw
    assert all("input" not in err for err in response.json()["detail"])


def test_signup_profile_is_optional(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    response = client.post(
        "/api/v1/auth/signup",
        json={"name": "Omar", "email": "omar@example.com", "password": "another-pass"},
    )
    assert response.status_code == 201
    assert response.json()["verification_required"] is True
    otp = _CAPTURED_VERIFICATION_OTP["otp"]
    verified = client.post(
        "/api/v1/auth/verify-email", json={"email": "omar@example.com", "otp": otp}
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["user"] | {"id": 0} == {
        "id": 0,
        "name": "Omar",
        "email": "omar@example.com",
        "age": None,
        "gender": None,
        "chronic_conditions": [],
        "allergies": [],
    }


# --------------------------------------------------------------------------- #2 login / me


def test_login_and_me(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_otp_capture(monkeypatch)
    created = _signup_verified(client, monkeypatch)["user"]
    response = _login(client, "  MONA@example.com ".strip(), PATIENT["password"])
    assert response.status_code == 200
    body = response.json()
    assert body["role"] == "patient" and body["user"] == created

    me = client.get("/api/v1/auth/me", headers=_bearer(body["access_token"]))
    assert me.status_code == 200
    assert me.json() == created


def test_login_failures_are_generic(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_otp_capture(monkeypatch)
    _signup_verified(client, monkeypatch)
    wrong_password = _login(client, PATIENT["email"], "wrong-password")
    unknown_email = _login(client, "nobody@example.com", PATIENT["password"])
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json() == {"detail": "Invalid email or password"}


def test_me_rejects_missing_bad_expired_and_forged_tokens(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    user_id = _signup_verified(client, monkeypatch)["user"]["id"]
    now = datetime.now(UTC)
    expired = jwt.encode(
        {"sub": str(user_id), "role": "patient", "exp": now - timedelta(minutes=1)},
        TEST_SECRET,
        algorithm="HS256",
    )
    forged = jwt.encode(
        {"sub": str(user_id), "role": "admin", "exp": now + timedelta(hours=1)},
        "attacker-secret-attacker-secret-attacker",
        algorithm="HS256",
    )
    unknown_user = jwt.encode(
        {"sub": "999999", "role": "patient", "exp": now + timedelta(hours=1)},
        TEST_SECRET,
        algorithm="HS256",
    )
    assert client.get("/api/v1/auth/me").status_code == 401
    for token in ("garbage", expired, forged, unknown_user):
        assert client.get("/api/v1/auth/me", headers=_bearer(token)).status_code == 401


def test_auth_returns_503_without_database(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        settings, "DATABASE_URL", "postgresql+asyncpg://invalid:invalid@127.0.0.1:1/unreachable"
    )
    app.state.db_engine = None
    with TestClient(app, headers={}, raise_server_exceptions=False) as test_client:
        assert _signup(test_client).status_code == 503
        assert _login(test_client, PATIENT["email"], PATIENT["password"]).status_code == 503


# --------------------------------------------------------------------------- admin bootstrap


def test_admin_bootstrap_login_has_admin_role(client: TestClient) -> None:
    response = _login(client, ADMIN_EMAIL, ADMIN_PASSWORD)
    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    assert response.json()["user"]["name"] == "Clinic Admin"


def test_admin_bootstrap_is_idempotent(client: TestClient, engine: AsyncEngine) -> None:
    assert _run(auth.seed_admin_from_env(engine)) is True  # second run: no duplicate

    async def _count() -> int:
        async with create_session_factory(engine)() as session:
            return len((await session.scalars(select(User))).all())

    assert _run(_count()) == 1
    assert _login(client, ADMIN_EMAIL, ADMIN_PASSWORD).json()["role"] == "admin"


def test_admin_bootstrap_takes_over_existing_account(
    client: TestClient, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A patient who registered ADMIN_EMAIL first must NOT become admin with their own password."""
    _install_otp_capture(monkeypatch)
    _signup(client)
    _set_user_fields(engine, PATIENT["email"], is_active=False)
    monkeypatch.setattr(settings, "ADMIN_EMAIL", PATIENT["email"])
    assert _run(auth.seed_admin_from_env(engine)) is True

    assert _login(client, PATIENT["email"], PATIENT["password"]).status_code == 401
    taken_over = _login(client, PATIENT["email"], ADMIN_PASSWORD)
    assert taken_over.status_code == 200
    assert taken_over.json()["role"] == "admin"  # active again, with the env password


# --------------------------------------------------------------------------- #13 error log


def test_admin_errors_requires_admin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    patient_token = _signup_verified(client, monkeypatch)["access_token"]
    assert client.get("/api/v1/admin/errors").status_code == 401
    assert (
        client.get("/api/v1/admin/errors", headers={"X-Supervisor-Key": SUPERVISOR_KEY}).status_code
        == 401
    )
    assert client.get("/api/v1/admin/errors", headers=_bearer(patient_token)).status_code == 403
    ok = client.get("/api/v1/admin/errors", headers=_bearer(_admin_token(client)))
    assert ok.status_code == 200
    assert ok.json() == []


def test_unhandled_error_is_logged_scrubbed_and_listed(client: TestClient) -> None:
    crash = client.get("/api/v1/_test/boom", params={"phone": "01012345678"})
    assert crash.status_code == 500
    assert crash.json() == {"detail": "Internal Server Error"}

    response = client.get("/api/v1/admin/errors", headers=_bearer(_admin_token(client)))
    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1
    item = items[0]
    assert set(item) == {
        "id",
        "timestamp",
        "endpoint",
        "error_type",
        "message",
        "session_id",
        "source",
    }
    assert isinstance(item["id"], int)
    assert item["endpoint"] == "/api/v1/_test/boom"
    assert item["error_type"] == "RuntimeError"
    assert item["source"] == "server"
    assert item["timestamp"].endswith("Z")
    datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00"))
    assert "01012345678" not in item["message"]
    assert "[REDACTED]" in item["message"]
    assert not contains_pii(item["message"])


def test_record_error_helper_for_model_errors(client: TestClient, engine: AsyncEngine) -> None:
    assert _run(record_error(None, error_type="X", message="y")) is False
    stored = _run(
        record_error(
            engine,
            error_type="LLMTimeoutError",
            message="Gemma reasoner timed out for 29001011234567 / user@mail.com",
            endpoint="/api/v1/triage",
            session_id="sess_abc12345",
            source="model",
        )
    )
    assert stored is True
    _run(record_error(engine, error_type="ValueError", message="server side", source="server"))

    admin = _bearer(_admin_token(client))
    model_only = client.get("/api/v1/admin/errors", params={"source": "model"}, headers=admin)
    assert [e["error_type"] for e in model_only.json()] == ["LLMTimeoutError"]
    message = model_only.json()[0]["message"]
    assert "29001011234567" not in message and "user@mail.com" not in message
    assert len(client.get("/api/v1/admin/errors", headers=admin).json()) == 2

    async def _raw_rows() -> list[str]:
        async with engine.connect() as conn:
            rows = (await conn.execute(text("SELECT message, session_id FROM error_logs"))).all()
            return [str(value) for row in rows for value in row if value is not None]

    assert not any(contains_pii(value) for value in _run(_raw_rows()))

    async def _listed() -> int:
        async with create_session_factory(engine)() as session:
            return len(await list_error_logs(session, limit=1))

    assert _run(_listed()) == 1


# --------------------------------------------------------------------------- supervisor routes


def test_supervisor_routes_accept_admin_jwt(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    patient_token = _signup_verified(client, monkeypatch)["access_token"]
    admin_token = _admin_token(client)

    assert client.get("/api/v1/audit-logs").status_code == 401
    assert client.get("/api/v1/audit-logs", headers=_bearer(patient_token)).status_code == 401
    assert client.get("/api/v1/audit-logs", headers=_bearer(admin_token)).status_code == 200
    assert client.get("/api/v1/escalations", headers=_bearer(admin_token)).status_code == 200
    assert (
        client.get("/api/v1/audit-logs", headers={"X-Supervisor-Key": SUPERVISOR_KEY}).status_code
        == 200
    )
    sse = client.get(
        "/api/v1/escalations/stream",
        params={"once": "true", "replay_recent": "false", "access_token": admin_token},
    )
    assert sse.status_code == 200


# --------------------------------------------------------------------------- review hardening


def _set_user_fields(engine: AsyncEngine, email: str, **fields: Any) -> None:
    async def _update() -> None:
        async with create_session_factory(engine)() as session, session.begin():
            user = await session.scalar(select(User).where(User.email == email.lower()))
            for key, value in fields.items():
                setattr(user, key, value)

    _run(_update())


def test_deactivated_or_demoted_admin_token_is_rejected(
    client: TestClient, engine: AsyncEngine
) -> None:
    admin = _bearer(_admin_token(client))
    assert client.get("/api/v1/escalations", headers=admin).status_code == 200

    _set_user_fields(engine, ADMIN_EMAIL, is_active=False)
    assert client.get("/api/v1/escalations", headers=admin).status_code == 401
    assert client.get("/api/v1/audit-logs", headers=admin).status_code == 401
    assert client.get("/api/v1/admin/errors", headers=admin).status_code == 401

    _set_user_fields(engine, ADMIN_EMAIL, is_active=True, role="patient")
    assert client.get("/api/v1/escalations", headers=admin).status_code == 401
    assert client.get("/api/v1/admin/errors", headers=admin).status_code == 403


def test_access_token_query_only_works_on_sse_stream(client: TestClient) -> None:
    token = _admin_token(client)
    assert client.get("/api/v1/audit-logs", params={"access_token": token}).status_code == 401
    assert client.get("/api/v1/escalations", params={"access_token": token}).status_code == 401
    sse = client.get(
        "/api/v1/escalations/stream",
        params={"once": "true", "replay_recent": "false", "access_token": token},
    )
    assert sse.status_code == 200


def test_blank_supervisor_key_requires_admin_jwt_when_jwt_configured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "SUPERVISOR_API_KEY", "")
    _install_otp_capture(monkeypatch)
    patient = _bearer(_signup_verified(client, monkeypatch)["access_token"])
    admin = _bearer(_admin_token(client))
    assert client.get("/api/v1/escalations").status_code == 401
    assert client.get("/api/v1/escalations", headers=patient).status_code == 401
    assert client.get("/api/v1/escalations", headers=admin).status_code == 200

    # Local dev with neither secret configured keeps the previous open behaviour.
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", "")
    assert client.get("/api/v1/escalations").status_code == 200


def test_auth_returns_503_when_database_dies_after_startup(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    dead = create_engine("postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none", poolclass=NullPool)
    app.state.db_engine = dead
    token = auth.create_access_token(1, "patient")
    try:
        with TestClient(app, headers={}, raise_server_exceptions=False) as test_client:
            assert _signup(test_client).status_code == 503
            assert _login(test_client, PATIENT["email"], PATIENT["password"]).status_code == 503
            me = test_client.get("/api/v1/auth/me", headers=_bearer(token))
            assert me.status_code == 503
            assert me.json() == {"detail": "Account database is unavailable"}
    finally:
        _run(dead.dispose())


def test_overlong_password_login_is_401_not_500(client: TestClient) -> None:
    _signup(client)
    assert auth.verify_password("x" * 100, auth.hash_password("short-pass")) is False
    assert _login(client, PATIENT["email"], "x" * 100).status_code == 401


def test_triage_pipeline_failure_is_logged_as_model_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _crash(*_args: Any, **_kwargs: Any) -> Any:
        raise TimeoutError("Gemini verifier timed out for 01012345678")

    monkeypatch.setattr(triage_service, "process_triage", _crash)
    triage = client.post(
        "/api/v1/triage",
        json={"session_id": "sess_model_err1", "user_input": "عندي صداع", "input_mode": "text"},
    )
    assert triage.status_code == 200  # the patient still gets the safe fallback
    voice = client.post(
        "/api/v1/voice/triage",
        json={"session_id": "sess_model_err2", "fallback_text": "عندي كحة"},
    )
    assert voice.status_code == 200

    errors = client.get(
        "/api/v1/admin/errors", params={"source": "model"}, headers=_bearer(_admin_token(client))
    ).json()
    by_endpoint = {e["endpoint"]: e for e in errors}
    assert set(by_endpoint) == {"/api/v1/triage", "/api/v1/voice/triage"}
    for item in errors:
        assert item["error_type"] == "TimeoutError" and item["source"] == "model"
        assert "01012345678" not in item["message"] and "[REDACTED]" in item["message"]
    assert by_endpoint["/api/v1/triage"]["session_id"] == "sess_model_err1"


def test_error_log_drops_sql_and_scrubs_every_column(engine: AsyncEngine) -> None:
    message = (
        "(asyncpg.exceptions.UniqueViolationError) duplicate key\n"
        "[SQL: INSERT INTO users (name, email) VALUES ($1, $2)]\n"
        "[parameters: ('Mona Ahmed', 'mona@example.com')]\n"
        "(Background on this error at: https://sqlalche.me/e/20/gkpj)"
    )
    assert _run(
        record_error(
            engine,
            error_type="IntegrityError 01012345678",
            message=message,
            endpoint="/api/v1/x/01012345678",
            session_id="sess_abc12345",
            source="model 01012345678",
        )
    )

    async def _raw() -> tuple[Any, ...]:
        async with engine.connect() as conn:
            return (
                await conn.execute(
                    text("SELECT error_type, message, endpoint, session_id, source FROM error_logs")
                )
            ).one()

    error_type, stored_message, endpoint, _session_id, source = _run(_raw())
    assert stored_message == "(asyncpg.exceptions.UniqueViolationError) duplicate key"
    assert "Mona" not in stored_message and "mona@example.com" not in stored_message
    for value in (error_type, endpoint, source):
        assert "01012345678" not in value and not contains_pii(value)


def test_prepare_async_engine_args_normalizes_neon_url() -> None:
    from app.db.crud import DEFAULT_DATABASE_URL, _prepare_async_engine_args

    assert (
        DEFAULT_DATABASE_URL
        == "postgresql+asyncpg://shefaguide:shefaguide_secret@localhost:5432/shefaguide_audit"
    )
    clean_url, engine_kwargs = _prepare_async_engine_args(
        "postgresql://user:pass@ep-demo.aws.neon.tech/neondb?sslmode=require&channel_binding=require",
        {},
    )
    assert clean_url == "postgresql+asyncpg://user:pass@ep-demo.aws.neon.tech/neondb"
    assert engine_kwargs["pool_pre_ping"] is True
    assert engine_kwargs["connect_args"] == {"ssl": "require"}


def test_ensure_db_engine_disposes_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from app.db import crud as db_crud

    disposed = False

    class _FakeEngine:
        async def dispose(self) -> None:
            nonlocal disposed
            disposed = True

    async def _boom(_engine: Any) -> None:
        raise ConnectionRefusedError("DB still booting")

    monkeypatch.setattr(db_crud, "create_engine", lambda _url: _FakeEngine())
    monkeypatch.setattr(db_crud, "init_db", _boom)

    state = SimpleNamespace(db_engine=None)
    result = _run(auth.ensure_db_engine(state))
    assert result is None
    assert state.db_engine is None
    assert disposed is True


def test_auth_lazily_recovers_after_startup_db_failure(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db import crud as db_crud

    monkeypatch.setattr(settings, "JWT_SECRET_KEY", TEST_SECRET)
    monkeypatch.setattr(settings, "ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setattr(settings, "ADMIN_NAME", "Clinic Admin")
    rate_limiter.reset()

    attempts = 0
    create_calls = 0

    def _fake_create_engine(_url: str) -> Any:
        nonlocal create_calls
        create_calls += 1
        return engine

    async def _flaky_init_db(target_engine: AsyncEngine) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionRefusedError("DB starting up")
        async with target_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    monkeypatch.setattr(db_crud, "create_engine", _fake_create_engine)
    monkeypatch.setattr(db_crud, "init_db", _flaky_init_db)

    application = create_app()
    with TestClient(application, headers={}, raise_server_exceptions=False) as test_client:
        # Startup failed once, so db_engine is None until DB recovers on a subsequent request.
        assert getattr(application.state, "db_engine", None) is None
        res = _signup(test_client)
        assert res.status_code == 201, res.text
        assert application.state.db_engine is engine
        assert create_calls == 2
        # Admin bootstrap also ran during lazy recovery.
        assert _login(test_client, ADMIN_EMAIL, ADMIN_PASSWORD).status_code == 200


def test_forgot_password_and_reset_flow(
    client: TestClient,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.delenv("MAILJET_API_KEY", raising=False)
    monkeypatch.delenv("MAILJET_SECRET_KEY", raising=False)
    monkeypatch.setattr(settings, "SMTP_USER", "")
    monkeypatch.setattr(settings, "SMTP_PASS", "")

    _install_otp_capture(monkeypatch)
    assert _signup(client).status_code == 201
    # Activate the account so it can log in after the password reset.
    verify_res = client.post(
        "/api/v1/auth/verify-email",
        json={"email": PATIENT["email"], "otp": _CAPTURED_VERIFICATION_OTP["otp"]},
    )
    assert verify_res.status_code == 200, verify_res.text

    # Unknown email still returns generic 200 OK without leaking account existence.
    unknown_res = client.post(
        "/api/v1/auth/forgot-password", json={"email": "nobody@example.com"}
    )
    assert unknown_res.status_code == 200

    # Known email generates a 6-digit OTP and logs it when SMTP is unconfigured locally.
    captured: list[str] = []
    orig_send = auth.send_password_reset_email

    async def _capture_email(recipient: str, otp: str) -> None:
        captured.append(otp)
        await orig_send(recipient, otp)

    with caplog.at_level("INFO", logger="shefaguide.auth"):
        monkeypatch.setattr(auth, "send_password_reset_email", _capture_email)
        known_res = client.post(
            "/api/v1/auth/forgot-password", json={"email": "mona@example.com"}
        )
    assert known_res.status_code == 200
    assert known_res.json()["message"] == unknown_res.json()["message"]
    assert len(captured) == 1
    otp = captured[0]
    assert len(otp) == 6 and otp.isdigit()
    assert otp in caplog.text

    # Wrong OTP fails with 400.
    bad_otp = "000000" if otp != "000000" else "111111"
    bad_res = client.post(
        "/api/v1/auth/reset-password",
        json={"email": "mona@example.com", "otp": bad_otp, "new_password": "new-s3cret-pass"},
    )
    assert bad_res.status_code == 400

    # Reusing the current password fails with 400 and does not consume the OTP.
    same_res = client.post(
        "/api/v1/auth/reset-password",
        json={"email": "mona@example.com", "otp": otp, "new_password": PATIENT["password"]},
    )
    assert same_res.status_code == 400
    assert same_res.json()["detail"] == "كلمة المرور الجديدة يجب أن تختلف عن كلمة المرور الحالية."

    # Valid OTP updates password and logs in with new password.
    ok_res = client.post(
        "/api/v1/auth/reset-password",
        json={"email": "mona@example.com", "otp": otp, "new_password": "new-s3cret-pass"},
    )
    assert ok_res.status_code == 200

    assert _login(client, PATIENT["email"], PATIENT["password"]).status_code == 401
    assert _login(client, PATIENT["email"], "new-s3cret-pass").status_code == 200

    # Reusing the consumed OTP fails with 400.
    reuse_res = client.post(
        "/api/v1/auth/reset-password",
        json={"email": "mona@example.com", "otp": otp, "new_password": "another-password"},
    )
    assert reuse_res.status_code == 400


def test_reset_password_rejects_expired_otp(
    client: TestClient,
    engine: AsyncEngine,
) -> None:
    from app.db import crud as db_crud

    assert _signup(client).status_code == 201

    async def _seed_expired_otp() -> None:
        async with create_session_factory(engine)() as session, session.begin():
            user = await db_crud.get_user_by_email(session, PATIENT["email"])
            assert user is not None
            await db_crud.create_password_reset_otp(
                session,
                user_id=user.id,
                otp_hash=auth._hash_reset_otp(user.id, "123456"),
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )

    _run(_seed_expired_otp())
    res = client.post(
        "/api/v1/auth/reset-password",
        json={"email": PATIENT["email"], "otp": "123456", "new_password": "new-s3cret-pass"},
    )
    assert res.status_code == 400


def test_send_password_reset_email_uses_mailjet_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAILJET_API_KEY", "mj-pub-key")
    monkeypatch.setenv("MAILJET_SECRET_KEY", "mj-sec-key")
    monkeypatch.setattr(settings, "SMTP_FROM", "")
    monkeypatch.setattr(settings, "SMTP_USER", "smtp@example.com")
    monkeypatch.setattr(settings, "SMTP_PASS", "smtp-pass")

    calls: list[dict[str, object]] = []

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

    def _fake_post(url: str, **kwargs: object) -> _FakeResponse:
        calls.append({"url": url, **kwargs})
        return _FakeResponse()

    def _fail_smtp(*args: object, **kwargs: object) -> None:
        raise AssertionError("smtplib should not be called when Mailjet keys are set")

    monkeypatch.setattr(auth.httpx, "post", _fake_post)
    monkeypatch.setattr(auth.smtplib, "SMTP", _fail_smtp)
    monkeypatch.setattr(auth.smtplib, "SMTP_SSL", _fail_smtp)

    _run(auth.send_password_reset_email("patient@example.com", "654321"))

    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == "https://api.mailjet.com/v3.1/send"
    assert call["auth"] == ("mj-pub-key", "mj-sec-key")
    payload = call["json"]
    assert isinstance(payload, dict)
    messages = payload["Messages"]
    assert len(messages) == 1
    msg = messages[0]
    assert msg["From"] == {"Email": "shefaguide.ai@gmail.com", "Name": "ShefaGuide AI"}
    assert msg["To"] == [{"Email": "patient@example.com"}]
    assert "654321" in msg["TextPart"]
    assert "654321" in msg["HTMLPart"]


def test_send_password_reset_email_mailjet_uses_smtp_from_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAILJET_API_KEY", "mj-pub-key")
    monkeypatch.setenv("MAILJET_SECRET_KEY", "mj-sec-key")
    monkeypatch.setattr(settings, "SMTP_FROM", "noreply@shefaguide.ai")

    captured_from: list[dict[str, str]] = []

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

    def _fake_post(url: str, **kwargs: object) -> _FakeResponse:
        payload = kwargs["json"]
        assert isinstance(payload, dict)
        captured_from.append(payload["Messages"][0]["From"])
        return _FakeResponse()

    monkeypatch.setattr(auth.httpx, "post", _fake_post)

    _run(auth.send_password_reset_email("patient@example.com", "112233"))

    assert captured_from == [{"Email": "noreply@shefaguide.ai", "Name": "ShefaGuide AI"}]


# --------------------------------------------------------------------------- email verification flow


def test_signup_sends_verification_otp_and_blocks_login_until_verified(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    signup_res = _signup(client)
    assert signup_res.status_code == 201
    body = signup_res.json()
    assert body["verification_required"] is True
    otp = _CAPTURED_VERIFICATION_OTP.get("otp")
    assert otp is not None and len(otp) == 6 and otp.isdigit()

    # No token is issued before verification.
    assert "access_token" not in body

    # Login is blocked with a machine-readable code the frontend can act on.
    blocked = _login(client, PATIENT["email"], PATIENT["password"])
    assert blocked.status_code == 403
    detail = blocked.json()["detail"]
    assert detail["code"] == auth.EMAIL_NOT_VERIFIED_CODE

    # Wrong OTP is rejected.
    bad_otp = "000000" if otp != "000000" else "111111"
    bad = client.post(
        "/api/v1/auth/verify-email", json={"email": PATIENT["email"], "otp": bad_otp}
    )
    assert bad.status_code == 400

    # Correct OTP activates the account and returns a session.
    verified = client.post(
        "/api/v1/auth/verify-email", json={"email": PATIENT["email"], "otp": otp}
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["role"] == "patient"
    assert verified.json()["access_token"]

    # Login now succeeds.
    assert _login(client, PATIENT["email"], PATIENT["password"]).status_code == 200


def test_verify_email_sends_welcome_email(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    _signup(client)
    otp = _CAPTURED_VERIFICATION_OTP["otp"]

    welcome: list[tuple[str, str, str]] = []
    real_build = auth.email_service.build_welcome_email

    def _capture_welcome() -> tuple[str, str, str]:
        content = real_build()
        welcome.append(content)
        return content

    monkeypatch.setattr(auth.email_service, "build_welcome_email", _capture_welcome)

    res = client.post(
        "/api/v1/auth/verify-email", json={"email": PATIENT["email"], "otp": otp}
    )
    assert res.status_code == 200
    assert len(welcome) == 1
    subject, text_body, html_body = welcome[0]
    assert "مرحباً" in subject
    assert "email-logo.png" in html_body


def test_resend_verification_issues_new_otp(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    _signup(client)
    first_otp = _CAPTURED_VERIFICATION_OTP.get("otp")
    assert first_otp is not None

    res = client.post(
        "/api/v1/auth/resend-verification", json={"email": PATIENT["email"]}
    )
    assert res.status_code == 200
    assert res.json()["verification_required"] is True
    second_otp = _CAPTURED_VERIFICATION_OTP.get("otp")
    assert second_otp is not None and len(second_otp) == 6

    # The newest OTP verifies successfully.
    verified = client.post(
        "/api/v1/auth/verify-email", json={"email": PATIENT["email"], "otp": second_otp}
    )
    assert verified.status_code == 200


def test_resend_verification_is_generic_for_unknown_email(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    _CAPTURED_VERIFICATION_OTP.clear()
    res = client.post(
        "/api/v1/auth/resend-verification", json={"email": "nobody@example.com"}
    )
    assert res.status_code == 200
    assert res.json()["verification_required"] is True
    assert "otp" not in _CAPTURED_VERIFICATION_OTP


# --------------------------------------------------------------------------- triage summary email


def _verified_patient_headers(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    _install_otp_capture(monkeypatch)
    return _bearer(_signup_verified(client, monkeypatch)["access_token"])


def _sample_triage_payload() -> dict[str, Any]:
    return {
        "session_id": "summary-session-1",
        "urgency_level": 2,
        "recommended_specialty": "طبيب عام",
        "symptom_category": "systemic_fever_derm",
        "rationale_ar": "الأعراض بسيطة وغير مقلقة، يُنصح بمراجعة طبيب عام للمتابعة.",
        "clarifying_questions": [],
        "negated_red_flags": [],
        "citations": [
            {
                "doc_id": "doc-1",
                "source": "NHS",
                "title": "Fever in adults",
                "url": "https://www.nhs.uk/conditions/fever-in-adults/",
                "snippet": "Rest and fluids.",
            }
        ],
        "escalation_triggered": False,
        "nearest_hospitals": [],
    }


def test_send_triage_summary_email_requires_auth(client: TestClient) -> None:
    res = client.post(
        "/api/v1/consultations/send-summary-email",
        json={"triage": _sample_triage_payload()},
    )
    assert res.status_code == 401


def test_send_triage_summary_email_sends_to_registered_address(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _verified_patient_headers(client, monkeypatch)

    sent: list[tuple[str, str, str, str]] = []
    real_build = auth.email_service.build_triage_summary_email

    def _capture(triage: dict[str, object], follow_up: dict[str, object] | None = None) -> Any:
        content = real_build(triage, follow_up)
        sent.append((content[0], content[1], content[2], str(follow_up)))
        return content

    monkeypatch.setattr(auth.email_service, "build_triage_summary_email", _capture)
    monkeypatch.setattr(auth.email_service, "send_email", lambda *a, **k: None)

    res = client.post(
        "/api/v1/consultations/send-summary-email",
        json={
            "triage": _sample_triage_payload(),
            "follow_up_note": "أعد المتابعة بعد يومين",
            "follow_up_remind_at": "2026-12-09",
        },
        headers=headers,
    )
    assert res.status_code == 200, res.text
    assert res.json()["success"] is True
    assert len(sent) == 1
    _subject, _text, html_body, follow_up_repr = sent[0]
    assert "email-logo.png" in html_body
    assert "أعد المتابعة بعد يومين" in html_body
    assert "2026-12-09" in follow_up_repr


def test_send_triage_summary_email_rejects_unverified_user(
    client: TestClient, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_otp_capture(monkeypatch)
    _signup(client)
    # Forge a valid token for the still-unverified user.
    async def _user_id() -> int:
        async with create_session_factory(engine)() as session:
            user = await db_crud_get_user_by_email(session, PATIENT["email"])
            assert user is not None
            return user.id

    user_id = _run(_user_id())
    token = auth.create_access_token(user_id, "patient")
    res = client.post(
        "/api/v1/consultations/send-summary-email",
        json={"triage": _sample_triage_payload()},
        headers=_bearer(token),
    )
    assert res.status_code == 403
