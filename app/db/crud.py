"""Async CRUD for the zero-PHI audit log, escalation queue, user accounts and admin error log.

Every write path runs patient-derived text through `scrub_pii()` before the row is built and
verifies with `contains_pii()` that nothing identifiable remains (fail-fast). The
`ScrubbedText` / `ScrubbedJSON` column types in `app.db.models` scrub again at bind time as a
safety net.

Functions take an `AsyncSession` and only `flush()`. The caller owns the transaction:

    async with session_factory() as session, session.begin():
        await log_interaction(session, AuditLogCreate(...), detected_red_flags=[...])
"""

from __future__ import annotations

import logging
import os
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import selectinload

from app.db.models import (
    AccountWorkspace,
    AuditLog,
    Base,
    EmailVerificationOTP,
    ErrorLog,
    EscalationQueue,
    EscalationStatus,
    GovernorateDailyActivity,
    HospitalReviewOverride,
    PasswordResetOTP,
    PatientProfile,
    User,
    UserRole,
    scrub_value,
)
from app.safety.pii_scrubber import contains_pii, scrub_pii
from app.schemas.triage import SymptomCategory, UrgencyLevel

logger = logging.getLogger("shefaguide.db")

DEFAULT_DATABASE_URL: str = (
    "postgresql+asyncpg://shefaguide:shefaguide_secret@localhost:5432/shefaguide_audit"
)

_ASYNCPG_SSL_MODES: frozenset[str] = frozenset(
    {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}
)


class PHILeakError(RuntimeError):
    """Raised when text still contains PII after scrubbing; the write is aborted."""


# --------------------------------------------------------------------------- engine / session


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


def _prepare_async_engine_args(
    raw_url: str, kwargs: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    """Normalize PostgreSQL URLs and libpq query params for SQLAlchemy + asyncpg."""
    engine_kwargs = dict(kwargs)
    engine_kwargs.setdefault("pool_pre_ping", True)

    parsed = urlsplit(raw_url)
    scheme = parsed.scheme
    if scheme in ("postgres", "postgresql"):
        scheme = "postgresql+asyncpg"

    if scheme != "postgresql+asyncpg":
        return raw_url, engine_kwargs

    engine_kwargs.setdefault("pool_recycle", 300)

    ssl_mode: str | None = None
    filtered_query: list[tuple[str, str]] = []
    for key, val in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered in ("sslmode", "ssl"):
            ssl_mode = val.strip().lower()
            continue
        if lowered == "channel_binding":
            continue
        filtered_query.append((key, val))

    clean_url = urlunsplit(
        (scheme, parsed.netloc, parsed.path, urlencode(filtered_query), parsed.fragment)
    )

    if ssl_mode:
        connect_args = dict(engine_kwargs.get("connect_args") or {})
        if "ssl" not in connect_args:
            if ssl_mode == "disable":
                connect_args["ssl"] = False
            elif ssl_mode in _ASYNCPG_SSL_MODES:
                connect_args["ssl"] = ssl_mode
            else:
                connect_args["ssl"] = "require"
        engine_kwargs["connect_args"] = connect_args

    return clean_url, engine_kwargs


def create_engine(url: str | None = None, **kwargs: Any) -> AsyncEngine:
    """Create the async engine (asyncpg for PostgreSQL)."""
    target_url, engine_kwargs = _prepare_async_engine_args(url or get_database_url(), kwargs)
    return create_async_engine(target_url, **engine_kwargs)


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def init_db(engine: AsyncEngine) -> None:
    """Create all tables if missing and apply safe in-place column migrations.

    ``create_all`` covers brand-new databases. Existing deployments (e.g. Railway
    PostgreSQL) that predate a column need an idempotent ``ADD COLUMN IF NOT EXISTS``
    so startup never fails and never drops data.
    """
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.run_sync(_apply_column_migrations)


def _apply_column_migrations(connection: Any) -> None:
    """Idempotently add columns introduced after the initial schema (safe on SQLite/PG)."""
    from sqlalchemy import inspect, text

    inspector = inspect(connection)
    if "users" not in inspector.get_table_names():
        return
    user_columns = {column["name"] for column in inspector.get_columns("users")}
    if "is_verified" not in user_columns:
        connection.execute(
            text("ALTER TABLE users ADD COLUMN is_verified BOOLEAN DEFAULT TRUE")
        )
        connection.execute(text("UPDATE users SET is_verified = TRUE WHERE is_verified IS NULL"))


# --------------------------------------------------------------------------- input schemas


class AuditLogCreate(BaseModel):
    """Data for one triage interaction. Text fields may contain raw patient input; they are scrubbed."""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_\-]+$")
    user_input: str = Field(..., min_length=1)
    symptom_category: SymptomCategory = SymptomCategory.UNKNOWN
    urgency_level: UrgencyLevel
    recommended_specialty: str | None = None
    rationale: str | None = None
    retrieved_doc_ids: list[str] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    escalation_triggered: bool = False
    latency_ms: float | None = Field(default=None, ge=0)

    @field_validator("session_id")
    @classmethod
    def _session_id_must_not_be_identifying(cls, value: str) -> str:
        if contains_pii(value):
            raise ValueError("session_id must be an opaque token, not identifying data")
        return value


# --------------------------------------------------------------------------- PHI guard


def scrub_text(text: str | None) -> str | None:
    """Scrub PII from text and fail fast if anything identifiable survives."""
    if text is None:
        return None
    scrubbed = scrub_pii(text)
    if contains_pii(scrubbed):
        raise PHILeakError("PII detected after scrubbing; refusing to persist")
    return scrubbed


def scrub_json(value: Any) -> Any:
    """Recursively scrub every string in a JSON-compatible structure, failing fast on leaks."""
    scrubbed = scrub_value(value)
    _assert_no_pii(scrubbed)
    return scrubbed


def _assert_no_pii(value: Any) -> None:
    if isinstance(value, str):
        if contains_pii(value):
            raise PHILeakError("PII detected after scrubbing; refusing to persist")
    elif isinstance(value, dict):
        for key, item in value.items():
            _assert_no_pii(key)
            _assert_no_pii(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _assert_no_pii(item)


# --------------------------------------------------------------------------- writes


async def create_audit_log(session: AsyncSession, data: AuditLogCreate) -> AuditLog:
    """Persist one anonymized interaction. `user_input` and all other text go through `scrub_pii()`."""
    row = AuditLog(
        session_id=data.session_id,
        scrubbed_input=scrub_text(data.user_input),
        symptom_category=data.symptom_category.value,
        urgency_level=int(data.urgency_level),
        recommended_specialty=scrub_text(data.recommended_specialty),
        rationale=scrub_text(data.rationale),
        retrieved_doc_ids=scrub_json(list(data.retrieved_doc_ids)),
        tool_calls=scrub_json(list(data.tool_calls)),
        escalation_triggered=data.escalation_triggered,
        latency_ms=data.latency_ms,
    )
    session.add(row)
    await session.flush()
    return row


async def enqueue_escalation(
    session: AsyncSession,
    audit_log: AuditLog,
    detected_red_flags: Sequence[str] = (),
    summary: str | None = None,
) -> EscalationQueue:
    """Add an urgent case to the escalation queue, linked to its audit log entry."""
    row = EscalationQueue(
        audit_log_id=audit_log.id,
        session_id=audit_log.session_id,
        symptom_category=audit_log.symptom_category,
        detected_red_flags=scrub_json(list(detected_red_flags)),
        scrubbed_summary=scrub_text(summary),
        status=EscalationStatus.PENDING.value,
    )
    session.add(row)
    await session.flush()
    return row


async def log_interaction(
    session: AsyncSession,
    data: AuditLogCreate,
    detected_red_flags: Sequence[str] = (),
) -> tuple[AuditLog, EscalationQueue | None]:
    """Write the audit log and, for escalated or emergency-level cases, enqueue an escalation.

    Both rows are written in the caller's transaction, so an escalation is never recorded
    without its audit trail.
    """
    audit_log = await create_audit_log(session, data)
    escalation = None
    if data.escalation_triggered or data.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION:
        escalation = await enqueue_escalation(
            session, audit_log, detected_red_flags=detected_red_flags, summary=data.user_input
        )
    return audit_log, escalation


async def update_escalation_status(
    session: AsyncSession,
    escalation_id: uuid.UUID | str,
    status: EscalationStatus | str,
) -> EscalationQueue:
    """Move an escalation through pending -> acknowledged -> resolved."""
    if isinstance(escalation_id, str):
        escalation_id = uuid.UUID(escalation_id)
    if isinstance(status, str):
        status = EscalationStatus(status.lower())
    row = await session.get(
        EscalationQueue,
        escalation_id,
        options=[selectinload(EscalationQueue.audit_log)],
    )
    if row is None:
        raise LookupError(f"Escalation {escalation_id} not found")

    current_status = EscalationStatus(str(row.status).strip().lower())
    # Enforce monotonic transitions: pending -> acknowledged -> resolved (or pending -> resolved)
    # Reject backward transitions (e.g., resolved -> acknowledged)
    if current_status is EscalationStatus.RESOLVED and status is not EscalationStatus.RESOLVED:
        raise ValueError(
            f"Cannot transition escalation {escalation_id} from 'resolved' back to '{status.value}'."
        )
    if current_status is status:
        # Idempotent no-op: preserve original acknowledged_at / resolved_at timestamps
        return row

    now = datetime.now(UTC)
    row.status = status.value
    if status is EscalationStatus.ACKNOWLEDGED:
        if row.acknowledged_at is None:
            row.acknowledged_at = now
    elif status is EscalationStatus.RESOLVED:
        row.acknowledged_at = row.acknowledged_at or now
        if row.resolved_at is None:
            row.resolved_at = now
    await session.flush()
    return row


async def acknowledge_escalation(
    session: AsyncSession, escalation_id: uuid.UUID | str
) -> EscalationQueue:
    """Transition an alert from pending to acknowledged."""
    return await update_escalation_status(session, escalation_id, EscalationStatus.ACKNOWLEDGED)


async def resolve_escalation(
    session: AsyncSession, escalation_id: uuid.UUID | str
) -> EscalationQueue:
    """Transition an alert to resolved."""
    return await update_escalation_status(session, escalation_id, EscalationStatus.RESOLVED)


# --------------------------------------------------------------------------- reads


async def get_audit_log(session: AsyncSession, audit_log_id: uuid.UUID | str) -> AuditLog | None:
    if isinstance(audit_log_id, str):
        audit_log_id = uuid.UUID(audit_log_id)
    return await session.get(AuditLog, audit_log_id)


async def get_escalation(
    session: AsyncSession, escalation_id: uuid.UUID | str
) -> EscalationQueue | None:
    if isinstance(escalation_id, str):
        escalation_id = uuid.UUID(escalation_id)
    return await session.get(EscalationQueue, escalation_id)


async def list_escalations(
    session: AsyncSession,
    status: EscalationStatus | str | None = EscalationStatus.PENDING,
    limit: int = 50,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    urgency_level: int | None = None,
) -> list[EscalationQueue]:
    """Escalations for the internal dashboard, newest first."""
    limit = max(1, min(int(limit), 500))
    query = (
        select(EscalationQueue)
        .join(AuditLog, EscalationQueue.audit_log_id == AuditLog.id)
        .options(selectinload(EscalationQueue.audit_log))
        .order_by(EscalationQueue.created_at.desc())
        .limit(limit)
    )
    if start_at is not None:
        query = query.where(EscalationQueue.created_at >= start_at)
    if end_at is not None:
        query = query.where(EscalationQueue.created_at <= end_at)
    if urgency_level is not None:
        query = query.where(AuditLog.urgency_level == urgency_level)
    if status is not None:
        status_val = (
            status.value if isinstance(status, EscalationStatus) else str(status).strip().lower()
        )
        if status_val in ("all", ""):
            status_val = None
        if status_val:
            query = query.where(EscalationQueue.status == status_val)
    return list((await session.scalars(query)).all())


async def list_audit_logs(
    session: AsyncSession,
    limit: int = 50,
    escalated_only: bool = False,
) -> tuple[list[AuditLog], int, int, float]:
    """Retrieve anonymized interaction audit logs and summary metrics (FR-12, SLO-08)."""
    limit = max(1, min(int(limit), 500))
    query = select(AuditLog).order_by(AuditLog.created_at.desc())
    if escalated_only:
        query = query.where(AuditLog.escalation_triggered.is_(True))
    items = list((await session.scalars(query.limit(limit))).all())

    summary_stmt = select(
        func.count(AuditLog.id),
        func.count(case((AuditLog.escalation_triggered.is_(True), 1))),
        func.avg(AuditLog.latency_ms),
    )
    summary_res = (await session.execute(summary_stmt)).one()
    total_count = int(summary_res[0] or 0)
    escalated_count = int(summary_res[1] or 0)
    avg_latency = summary_res[2]
    avg_latency_ms = round(float(avg_latency), 2) if avg_latency is not None else 0.0

    return items, total_count, escalated_count, avg_latency_ms


async def list_audit_logs_for_session(
    session: AsyncSession,
    session_id: str,
    limit: int = 20,
) -> list[AuditLog]:
    """Retrieve Zero-PHI audit rows for one session, most recent first (NFR-04 traceability)."""
    limit = max(1, min(int(limit), 100))
    query = (
        select(AuditLog)
        .where(AuditLog.session_id == session_id)
        .order_by(AuditLog.created_at.desc())
        .limit(limit)
    )
    return list((await session.scalars(query)).all())


# --------------------------------------------------------------------------- users (#1, #2)


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == normalize_email(email)))


async def get_user_by_id(session: AsyncSession, user_id: int) -> User | None:
    return await session.get(User, user_id)


async def list_users(session: AsyncSession) -> list[User]:
    """Return all registered accounts ordered newest-first."""
    query = select(User).order_by(User.created_at.desc(), User.id.desc())
    return list((await session.scalars(query)).all())


async def create_user(
    session: AsyncSession,
    *,
    name: str,
    email: str,
    password_hash: str,
    role: UserRole = UserRole.PATIENT,
    age: int | None = None,
    gender: str | None = None,
    chronic_conditions: Sequence[str] = (),
    allergies: Sequence[str] = (),
    medications: Sequence[str] = (),
    governorate: str | None = None,
    is_verified: bool = True,
) -> User:
    """Create an account plus its patient profile. The caller hashes the password.

    Raises `sqlalchemy.exc.IntegrityError` on a duplicate email (checked by the unique index).
    """
    user = User(
        name=name.strip(),
        email=normalize_email(email),
        password_hash=password_hash,
        role=UserRole(role).value,
        is_verified=is_verified,
        profile=PatientProfile(
            age=age,
            gender=gender,
            chronic_conditions=[c.strip() for c in chronic_conditions if c and c.strip()],
            allergies=[a.strip() for a in allergies if a and a.strip()],
        ),
    )
    session.add(user)
    await session.flush()
    session.add(
        AccountWorkspace(
            user_id=user.id,
            medical_profile={
                "medications": [item.strip() for item in medications if item and item.strip()],
                "governorate": (governorate or "").strip(),
            },
        )
    )
    await session.flush()
    return user


async def ensure_admin_user(
    session: AsyncSession, *, name: str, email: str, password_hash: str
) -> tuple[User, bool]:
    """Create the bootstrap admin, or reset the account that already uses `email`.

    Returns (user, created). An existing account is made an active admin and its password is
    replaced with `password_hash`, so its previous owner's password stops working.
    """
    existing = await get_user_by_email(session, email)
    if existing is not None:
        existing.role = UserRole.ADMIN.value
        existing.is_active = True
        existing.is_verified = True
        existing.password_hash = password_hash
        await session.flush()
        return existing, False
    user = await create_user(
        session, name=name, email=email, password_hash=password_hash, role=UserRole.ADMIN
    )
    return user, True


async def create_password_reset_otp(
    session: AsyncSession,
    *,
    user_id: int,
    otp_hash: str,
    expires_at: datetime,
) -> PasswordResetOTP:
    """Invalidate any prior unused OTPs for `user_id` and store a fresh hashed OTP."""
    now = datetime.now(UTC)
    await session.execute(
        update(PasswordResetOTP)
        .where(PasswordResetOTP.user_id == user_id, PasswordResetOTP.used_at.is_(None))
        .values(used_at=now)
    )
    row = PasswordResetOTP(
        user_id=user_id,
        otp_hash=otp_hash,
        expires_at=expires_at,
    )
    session.add(row)
    await session.flush()
    return row


async def get_latest_active_password_reset_otp(
    session: AsyncSession, *, user_id: int
) -> PasswordResetOTP | None:
    """Return the most recent unused password reset OTP for `user_id`, if any."""
    statement = (
        select(PasswordResetOTP)
        .where(PasswordResetOTP.user_id == user_id, PasswordResetOTP.used_at.is_(None))
        .order_by(PasswordResetOTP.created_at.desc(), PasswordResetOTP.id.desc())
        .limit(1)
    )
    return await session.scalar(statement)


async def consume_password_reset_otp(session: AsyncSession, otp_row: PasswordResetOTP) -> None:
    """Mark a password reset OTP as used."""
    otp_row.used_at = datetime.now(UTC)
    await session.flush()


async def update_user_password_hash(
    session: AsyncSession, *, user: User, password_hash: str
) -> None:
    """Update a user's stored password hash."""
    user.password_hash = password_hash
    await session.flush()


async def create_email_verification_otp(
    session: AsyncSession,
    *,
    user_id: int,
    otp_hash: str,
    expires_at: datetime,
) -> EmailVerificationOTP:
    """Invalidate any prior unused verification OTPs for `user_id` and store a fresh one."""
    now = datetime.now(UTC)
    await session.execute(
        update(EmailVerificationOTP)
        .where(EmailVerificationOTP.user_id == user_id, EmailVerificationOTP.used_at.is_(None))
        .values(used_at=now)
    )
    row = EmailVerificationOTP(
        user_id=user_id,
        otp_hash=otp_hash,
        expires_at=expires_at,
    )
    session.add(row)
    await session.flush()
    return row


async def get_latest_active_email_verification_otp(
    session: AsyncSession, *, user_id: int
) -> EmailVerificationOTP | None:
    """Return the most recent unused account verification OTP for `user_id`, if any."""
    statement = (
        select(EmailVerificationOTP)
        .where(EmailVerificationOTP.user_id == user_id, EmailVerificationOTP.used_at.is_(None))
        .order_by(EmailVerificationOTP.created_at.desc(), EmailVerificationOTP.id.desc())
        .limit(1)
    )
    return await session.scalar(statement)


async def consume_email_verification_otp(
    session: AsyncSession, otp_row: EmailVerificationOTP
) -> None:
    """Mark an account verification OTP as used."""
    otp_row.used_at = datetime.now(UTC)
    await session.flush()


async def mark_user_verified(session: AsyncSession, *, user: User) -> None:
    """Set a user's account as verified."""
    user.is_verified = True
    await session.flush()


# --------------------------------------------------------------------------- error log (#13)

_MAX_ERROR_MESSAGE_CHARS: int = 2000


# SQLAlchemy DBAPIError messages embed the failing statement and its bound values, e.g.
# "...\n[SQL: INSERT INTO users ...]\n[parameters: ('Mona', 'mona@x.com', ...)]". The values can
# hold a patient's name or condition, so everything from the first such marker is dropped.
_SQL_DETAIL_MARKER = re.compile(r"\[(?:SQL|parameters|Background on this error)\b", re.IGNORECASE)


def _strip_sql_details(text: str) -> str:
    match = _SQL_DETAIL_MARKER.search(text)
    return text[: match.start()].rstrip() if match else text


def _scrub_error_text(value: str | None, max_chars: int = _MAX_ERROR_MESSAGE_CHARS) -> str | None:
    """Strip SQL details, scrub PII and truncate. Never raises: if PII survives, it is dropped."""
    if value is None:
        return None
    scrubbed = scrub_pii(_strip_sql_details(str(value)))[:max_chars]
    if contains_pii(scrubbed):
        return "[REDACTED]"
    return scrubbed


async def create_error_log(
    session: AsyncSession,
    *,
    error_type: str,
    message: str,
    endpoint: str | None = None,
    session_id: str | None = None,
    source: str = "server",
) -> ErrorLog:
    """Persist one server/model error. All text is PII-scrubbed (zero-PHI)."""
    row = ErrorLog(
        endpoint=_scrub_error_text(endpoint, 256),
        error_type=(_scrub_error_text(error_type, 128) or "UnknownError"),
        message=_scrub_error_text(message) or "",
        session_id=_scrub_error_text(session_id, 64),
        source=_scrub_error_text(source or "server", 32) or "server",
    )
    session.add(row)
    await session.flush()
    return row


async def record_error(
    engine: AsyncEngine | None,
    *,
    error_type: str,
    message: str,
    endpoint: str | None = None,
    session_id: str | None = None,
    source: str = "server",
) -> bool:
    """Best-effort error logging for any module (gateway, agent, LLM clients, voice).

    Opens its own transaction, never raises, and returns False when the database is
    unavailable. Typical use from a model client:

        await record_error(app.state.db_engine, error_type=type(exc).__name__,
                           message=str(exc), endpoint="/api/v1/triage", source="model")
    """
    if engine is None:
        return False
    try:
        factory = create_session_factory(engine)
        async with factory() as session, session.begin():
            await create_error_log(
                session,
                error_type=error_type,
                message=message,
                endpoint=endpoint,
                session_id=session_id,
                source=source,
            )
        return True
    except Exception as exc:  # noqa: BLE001 - error logging must never break a request
        logger.warning("Error log write skipped: %s", type(exc).__name__)
        return False


async def list_error_logs(
    session: AsyncSession, limit: int = 100, source: str | None = None
) -> list[ErrorLog]:
    """Most recent errors first, for the admin dashboard."""
    limit = max(1, min(int(limit), 500))
    query = select(ErrorLog).order_by(ErrorLog.timestamp.desc(), ErrorLog.id.desc())
    if source:
        query = query.where(ErrorLog.source == source)
    return list((await session.scalars(query.limit(limit))).all())


# --------------------------------------------------------------------------- account workspace


async def get_account_workspace(
    session: AsyncSession, user_id: int
) -> AccountWorkspace | None:
    return await session.get(AccountWorkspace, user_id)


async def save_account_workspace(
    session: AsyncSession,
    *,
    user_id: int,
    sessions: list[dict[str, Any]],
    saved_passes: list[dict[str, Any]],
    active_session_id: str | None,
    medical_profile: dict[str, Any],
) -> AccountWorkspace:
    row = await session.get(AccountWorkspace, user_id)
    if row is None:
        row = AccountWorkspace(user_id=user_id)
        session.add(row)
    row.sessions = sessions
    row.saved_passes = saved_passes
    row.active_session_id = active_session_id
    row.medical_profile = medical_profile
    await session.flush()
    return row


# --------------------------------------------------------------------------- hospital moderation


async def list_hospital_review_overrides(
    session: AsyncSession,
) -> dict[str, HospitalReviewOverride]:
    rows = (await session.scalars(select(HospitalReviewOverride))).all()
    return {row.hospital_id: row for row in rows}


async def list_disabled_hospital_ids(session: AsyncSession) -> set[str]:
    rows = await session.scalars(
        select(HospitalReviewOverride.hospital_id).where(
            HospitalReviewOverride.is_active.is_(False)
        )
    )
    return set(rows.all())


async def set_hospital_review_status(
    session: AsyncSession,
    *,
    hospital_id: str,
    is_active: bool,
    review_note: str | None,
    admin_user_id: int,
) -> HospitalReviewOverride:
    row = await session.get(HospitalReviewOverride, hospital_id)
    if row is None:
        row = HospitalReviewOverride(
            hospital_id=hospital_id,
            is_active=is_active,
            review_note=review_note,
            updated_by=admin_user_id,
        )
        session.add(row)
    else:
        row.is_active = is_active
        row.review_note = review_note
        row.updated_by = admin_user_id
    await session.flush()
    return row


# --------------------------------------------------------------------------- privacy-preserving regional analytics


async def increment_governorate_daily_activity(
    session: AsyncSession,
    *,
    governorate: str,
    activity_day: date | None = None,
) -> None:
    normalized = str(governorate or "").strip()
    if not normalized:
        return
    target_day = activity_day or datetime.now(UTC).date()
    table = GovernorateDailyActivity.__table__
    values = {"day": target_day, "governorate": normalized, "assessment_count": 1}
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert

        statement = insert(table).values(**values)
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[table.c.day, table.c.governorate],
                set_={"assessment_count": table.c.assessment_count + 1},
            )
        )
    elif dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert

        statement = insert(table).values(**values)
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[table.c.day, table.c.governorate],
                set_={"assessment_count": table.c.assessment_count + 1},
            )
        )
    else:
        row = await session.get(
            GovernorateDailyActivity, {"day": target_day, "governorate": normalized}
        )
        if row is None:
            session.add(GovernorateDailyActivity(**values))
        else:
            row.assessment_count += 1
        await session.flush()


async def list_governorate_activity(
    session: AsyncSession,
    *,
    start_day: date,
    end_day: date,
    limit: int = 10,
) -> list[tuple[str, int]]:
    statement = (
        select(
            GovernorateDailyActivity.governorate,
            func.sum(GovernorateDailyActivity.assessment_count),
        )
        .where(
            GovernorateDailyActivity.day >= start_day,
            GovernorateDailyActivity.day <= end_day,
        )
        .group_by(GovernorateDailyActivity.governorate)
        .order_by(func.sum(GovernorateDailyActivity.assessment_count).desc())
        .limit(max(1, min(int(limit), 27)))
    )
    rows = (await session.execute(statement)).all()
    return [(str(governorate), int(count)) for governorate, count in rows]


async def get_triage_dashboard_metrics(
    session: AsyncSession,
    *,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
) -> dict[str, Any]:
    filters = []
    if start_at is not None:
        filters.append(AuditLog.created_at >= start_at)
    if end_at is not None:
        filters.append(AuditLog.created_at <= end_at)
    total_stmt = select(func.count(AuditLog.id)).where(*filters)
    critical_stmt = select(func.count(AuditLog.id)).where(
        *filters, AuditLog.urgency_level >= 4
    )
    total_count = int((await session.scalar(total_stmt)) or 0)
    critical_count = int((await session.scalar(critical_stmt)) or 0)
    specialty_stmt = (
        select(AuditLog.recommended_specialty, func.count(AuditLog.id))
        .where(*filters, AuditLog.recommended_specialty.is_not(None))
        .group_by(AuditLog.recommended_specialty)
        .order_by(func.count(AuditLog.id).desc())
        .limit(5)
    )
    specialties = [
        {"specialty": str(specialty), "count": int(count)}
        for specialty, count in (await session.execute(specialty_stmt)).all()
        if specialty
    ]
    return {
        "total_assessments": total_count,
        "critical_assessments": critical_count,
        "critical_percentage": round(critical_count * 100 / total_count, 2)
        if total_count
        else 0.0,
        "top_specialties": specialties,
    }
