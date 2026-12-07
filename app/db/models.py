"""SQLAlchemy 2.0 models for the zero-PHI audit log and escalation queue (PostgreSQL / asyncpg).

ERD:

    audit_logs (1) ──────────────< (0..1) escalation_queue
    ─────────────────────────────          ─────────────────────────────
    id                 UUID PK             id                  UUID PK
    session_id         VARCHAR(64) idx     audit_log_id        UUID FK -> audit_logs.id, unique
    created_at         TIMESTAMPTZ idx     session_id          VARCHAR(64) idx
    scrubbed_input     TEXT                created_at          TIMESTAMPTZ idx
    symptom_category   VARCHAR(32)         symptom_category    VARCHAR(32)
    urgency_level      SMALLINT 1..4       detected_red_flags  JSONB (list[str])
    recommended_spec.  TEXT                scrubbed_summary    TEXT
    rationale          TEXT                status              VARCHAR(16) idx
    retrieved_doc_ids  JSONB (list[str])                       pending | acknowledged | resolved
    tool_calls         JSONB (list[obj])   acknowledged_at     TIMESTAMPTZ
    escalation_trig.   BOOLEAN             resolved_at         TIMESTAMPTZ
    latency_ms         DOUBLE PRECISION

Accounts, patient medical profile and admin error log:

    users (1) ─────────────────< (0..1) patient_profiles        error_logs
    ─────────────────────────           ──────────────────────    ─────────────────────────
    id             INTEGER PK           user_id   INT PK/FK       id          INTEGER PK
    name           VARCHAR(120)         age       SMALLINT 0..130 timestamp   TIMESTAMPTZ idx
    email          VARCHAR(254) unique  gender    male | female   endpoint    TEXT (scrubbed)
    password_hash  VARCHAR(128) bcrypt  chronic_conditions JSONB  error_type  TEXT scrubbed idx
    role           patient | admin      allergies          JSONB  message     TEXT (scrubbed)
    is_active      BOOLEAN              updated_at TIMESTAMPTZ    session_id  TEXT (scrubbed)
    created_at     TIMESTAMPTZ                                    source      TEXT scrubbed

Covers FR-11 (urgent escalation dashboard), FR-12 (anonymized interaction logging) and
NFR-04 (traceability to tool state and RAG document IDs).

PHI boundary: `users` and `patient_profiles` are the ONLY tables that hold identifiable data,
on purpose (account + medical profile the patient gave us). They are never joined to
`audit_logs` / `escalation_queue`, which stay anonymous and keyed by opaque session IDs.
`error_logs` is zero-PHI like the audit tables: its free-text columns use `ScrubbedText`.

Zero-PHI: every free-text column uses `ScrubbedText` and every JSON column uses
`ScrubbedJSON`. Both run `scrub_pii()` at bind time, so no write path, including raw ORM use
that bypasses `app.db.crud`, can persist identifiable data. The CRUD layer also scrubs
explicitly before it builds the rows.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from enum import Enum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    TypeDecorator,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.safety.pii_scrubber import scrub_pii


def _utcnow() -> datetime:
    return datetime.now(UTC)


def scrub_value(value: Any) -> Any:
    """Recursively apply `scrub_pii` to every string in a JSON-compatible structure."""
    if isinstance(value, str):
        return scrub_pii(value)
    if isinstance(value, dict):
        return {scrub_value(key): scrub_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_value(item) for item in value]
    return value


class ScrubbedText(TypeDecorator[str]):
    """TEXT column that always stores the PII-scrubbed version of its value."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Any) -> str | None:
        return None if value is None else scrub_pii(str(value))


class ScrubbedJSON(TypeDecorator[Any]):
    """JSON column (JSONB on PostgreSQL) whose string values are PII-scrubbed before storage."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return None if value is None else scrub_value(value)


class EscalationStatus(str, Enum):
    """Lifecycle of an urgent case on the internal escalation dashboard."""

    PENDING = "pending"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"


class Base(DeclarativeBase):
    """Declarative base for all ShefaGuide tables."""


class AuditLog(Base):
    """One anonymized triage interaction (FR-12)."""

    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint("urgency_level BETWEEN 1 AND 4", name="ck_audit_logs_urgency_level"),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="ck_audit_logs_latency"),
        Index("ix_audit_logs_session_created", "session_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, index=True
    )
    scrubbed_input: Mapped[str] = mapped_column(ScrubbedText, nullable=False)
    symptom_category: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    urgency_level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    recommended_specialty: Mapped[str | None] = mapped_column(ScrubbedText)
    rationale: Mapped[str | None] = mapped_column(ScrubbedText)
    retrieved_doc_ids: Mapped[list[str]] = mapped_column(ScrubbedJSON, nullable=False, default=list)
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(
        ScrubbedJSON, nullable=False, default=list
    )
    escalation_triggered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    latency_ms: Mapped[float | None] = mapped_column(Float)

    escalation: Mapped[EscalationQueue | None] = relationship(
        back_populates="audit_log", uselist=False, cascade="all, delete-orphan"
    )


class EscalationQueue(Base):
    """An urgent / red-flag case awaiting supervisor action (FR-10, FR-11)."""

    __tablename__ = "escalation_queue"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'acknowledged', 'resolved')", name="ck_escalation_queue_status"
        ),
        Index("ix_escalation_queue_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    audit_log_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("audit_logs.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    session_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, index=True
    )
    symptom_category: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    detected_red_flags: Mapped[list[str]] = mapped_column(
        ScrubbedJSON, nullable=False, default=list
    )
    scrubbed_summary: Mapped[str | None] = mapped_column(ScrubbedText)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=EscalationStatus.PENDING.value, index=True
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    audit_log: Mapped[AuditLog] = relationship(back_populates="escalation")


# --------------------------------------------------------------------------- accounts & errors


class PlainJSON(TypeDecorator[Any]):
    """JSON column (JSONB on PostgreSQL) stored as-is (no scrubbing; for the patient profile)."""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


class UserRole(str, Enum):
    """Account type carried in the JWT `role` claim."""

    PATIENT = "patient"
    ADMIN = "admin"


class Gender(str, Enum):
    MALE = "male"
    FEMALE = "female"


class User(Base):
    """A patient or admin account (#2). Holds identifiable data by design; see the PHI boundary."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('patient', 'admin')", name="ck_users_role"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False, default=UserRole.PATIENT.value)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )

    profile: Mapped[PatientProfile | None] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan", lazy="selectin"
    )


class PasswordResetOTP(Base):
    """Hashed 6-digit email OTP for password reset with 10-minute expiry."""

    __tablename__ = "password_reset_otps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    otp_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class EmailVerificationOTP(Base):
    """Hashed 6-digit email OTP for account verification with 10-minute expiry."""

    __tablename__ = "email_verification_otps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    otp_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class PatientProfile(Base):
    """Medical profile of a patient account (#1): age, gender, chronic conditions, allergies."""

    __tablename__ = "patient_profiles"
    __table_args__ = (
        CheckConstraint("age IS NULL OR age BETWEEN 0 AND 130", name="ck_patient_profiles_age"),
        CheckConstraint(
            "gender IS NULL OR gender IN ('male', 'female')", name="ck_patient_profiles_gender"
        ),
    )

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    age: Mapped[int | None] = mapped_column(SmallInteger)
    gender: Mapped[str | None] = mapped_column(String(16))
    chronic_conditions: Mapped[list[str]] = mapped_column(PlainJSON, nullable=False, default=list)
    allergies: Mapped[list[str]] = mapped_column(PlainJSON, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )

    user: Mapped[User] = relationship(back_populates="profile")


class ErrorLog(Base):
    """A server or model error, shown to admins only (#13). Zero-PHI: text is scrubbed."""

    __tablename__ = "error_logs"
    __table_args__ = (Index("ix_error_logs_source_timestamp", "source", "timestamp"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, index=True
    )
    endpoint: Mapped[str | None] = mapped_column(ScrubbedText)
    error_type: Mapped[str] = mapped_column(ScrubbedText, nullable=False, index=True)
    message: Mapped[str] = mapped_column(ScrubbedText, nullable=False)
    session_id: Mapped[str | None] = mapped_column(ScrubbedText)
    source: Mapped[str] = mapped_column(ScrubbedText, nullable=False, default="server")


class AccountWorkspace(Base):
    """Authenticated user's cross-device workspace, including user-owned clinical content."""

    __tablename__ = "account_workspaces"

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    sessions: Mapped[list[dict[str, Any]]] = mapped_column(PlainJSON, nullable=False, default=list)
    saved_passes: Mapped[list[dict[str, Any]]] = mapped_column(
        PlainJSON, nullable=False, default=list
    )
    active_session_id: Mapped[str | None] = mapped_column(String(64))
    medical_profile: Mapped[dict[str, Any]] = mapped_column(
        PlainJSON, nullable=False, default=dict
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class HospitalReviewOverride(Base):
    """Admin-controlled availability override for a source hospital record."""

    __tablename__ = "hospital_review_overrides"

    hospital_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    review_note: Mapped[str | None] = mapped_column(String(500))
    updated_by: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class GovernorateDailyActivity(Base):
    """Daily assessment counts aggregated by governorate, without user/session identifiers."""

    __tablename__ = "governorate_daily_activity"
    __table_args__ = (
        CheckConstraint("assessment_count >= 0", name="ck_governorate_activity_nonnegative"),
    )

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    governorate: Mapped[str] = mapped_column(String(80), primary_key=True)
    assessment_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
