"""Patient / admin authentication: sign up, log in, and the current user (#2).

Endpoints (mounted under `/api/v1` by `app.main`):

    POST /auth/signup   create a patient account + medical profile  -> 201 AuthResponse
    POST /auth/login    email + password                            -> 200 AuthResponse
    GET  /auth/me       Bearer token                                -> 200 UserOut

AuthResponse (team data contract):

    {"access_token": "<jwt>", "token_type": "bearer", "role": "patient",
     "user": {"id": 1, "name": "...", "email": "...", "age": 28, "gender": "male",
              "chronic_conditions": [], "allergies": []}}

Security:
  * Passwords are hashed with bcrypt (cost 12). bcrypt only reads 72 bytes, so longer
    passwords are rejected instead of being silently truncated.
  * JWT: HS256, claims `sub` (user id), `role`, `iat`, `exp`. Decoding pins the algorithm.
  * Sign-up always creates a `patient`; a `role` sent by the client is ignored. Admins come
    from the ADMIN_EMAIL / ADMIN_PASSWORD bootstrap (`seed_admin_from_env`).
  * Login failures return one generic message, and unknown emails still run a bcrypt check,
    so the endpoint does not reveal which emails are registered.

  * A live database failure returns 503 (never a 500); only the exception type is logged.
  * bcrypt runs in a worker thread so hashing never blocks the event loop.

Configuration (`app.core.config.Settings`, so values load from `.env` under uvicorn):

    JWT_SECRET_KEY          signing secret (required in production; random per process if unset)
    JWT_EXPIRE_MINUTES      token lifetime, default 1440 (24 h)
    ADMIN_EMAIL / ADMIN_PASSWORD / ADMIN_NAME   optional bootstrap admin created (or reset) at startup
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import smtplib
import tempfile
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import bcrypt
import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import settings
from app.core.regions import EGYPT_GOVERNORATES
from app.db import crud as db_crud
from app.db.crud import (
    create_email_verification_otp,
    create_session_factory,
    create_user,
    consume_email_verification_otp,
    ensure_admin_user,
    get_latest_active_email_verification_otp,
    get_user_by_email,
    get_user_by_id,
    mark_user_verified,
)
from app.db.models import PatientProfile, User, UserRole
from app.services import email_service

logger = logging.getLogger("shefaguide.auth")

JWT_ALGORITHM: str = "HS256"
DEFAULT_TOKEN_EXPIRE_MINUTES: int = 7 * 24 * 60
BCRYPT_ROUNDS: int = 12
BCRYPT_MAX_PASSWORD_BYTES: int = 72
MIN_PASSWORD_LENGTH: int = 8
OTP_EXPIRE_MINUTES: int = 10

INVALID_CREDENTIALS_MESSAGE: str = "Invalid email or password"
EMAIL_NOT_VERIFIED_CODE: str = "EMAIL_NOT_VERIFIED"
EMAIL_NOT_VERIFIED_MESSAGE: str = (
    "يجب تأكيد بريدك الإلكتروني أولاً. أدخل رمز التحقق المكون من 6 أرقام لتفعيل حسابك."
)


# --------------------------------------------------------------------------- settings


@lru_cache(maxsize=1)
def _generated_secret() -> str:
    logger.warning(
        "SECURITY WARNING: JWT_SECRET_KEY is unset; using a stable local fallback secret. "
        "Set JWT_SECRET_KEY in production."
    )
    candidate_dirs = [Path(".cache"), Path(tempfile.gettempdir()) / "shefaguide"]
    for directory in candidate_dirs:
        key_path = directory / "jwt_fallback_secret"
        try:
            if key_path.is_file():
                existing = key_path.read_text(encoding="utf-8").strip()
                if len(existing) >= 32:
                    return existing
            directory.mkdir(parents=True, exist_ok=True)
            generated = secrets.token_urlsafe(48)
            key_path.write_text(generated, encoding="utf-8")
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
            return generated
        except OSError:
            continue
    seed = f"{settings.DATABASE_URL}|{settings.SUPERVISOR_API_KEY}|shefaguide-jwt-fallback"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def jwt_auth_configured() -> bool:
    """True when a real JWT_SECRET_KEY is set (tokens survive restarts; JWT auth is enforced)."""
    return bool((settings.JWT_SECRET_KEY or "").strip())


def get_jwt_secret() -> str:
    secret = (settings.JWT_SECRET_KEY or "").strip()
    return secret or _generated_secret()


def get_token_expire_minutes() -> int:
    try:
        minutes = int(settings.JWT_EXPIRE_MINUTES)
    except (TypeError, ValueError):
        return DEFAULT_TOKEN_EXPIRE_MINUTES
    return minutes if minutes > 0 else DEFAULT_TOKEN_EXPIRE_MINUTES


# --------------------------------------------------------------------------- passwords


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(BCRYPT_ROUNDS)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    password_bytes = password.encode("utf-8")
    # No stored password can be longer than 72 bytes (sign-up rejects them), and bcrypt 5
    # raises on longer input instead of truncating: treat it as a plain mismatch.
    if len(password_bytes) > BCRYPT_MAX_PASSWORD_BYTES:
        return False
    try:
        return bcrypt.checkpw(password_bytes, password_hash.encode("ascii"))
    except ValueError:
        return False


async def hash_password_async(password: str) -> str:
    return await asyncio.to_thread(hash_password, password)


async def verify_password_async(password: str, password_hash: str) -> bool:
    return await asyncio.to_thread(verify_password, password, password_hash)


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    """Hash checked for unknown emails so login timing does not reveal registered accounts."""
    return hash_password(secrets.token_urlsafe(16))


# --------------------------------------------------------------------------- tokens


class TokenClaims(BaseModel):
    user_id: int
    role: UserRole


def create_access_token(
    user_id: int, role: UserRole | str, expires_minutes: int | None = None
) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "role": UserRole(role).value,
        "iat": now,
        "exp": now + timedelta(minutes=expires_minutes or get_token_expire_minutes()),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> TokenClaims | None:
    """Return the claims of a valid, unexpired token, or None."""
    try:
        payload = jwt.decode(
            token,
            get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "role", "exp"]},
        )
        return TokenClaims(user_id=int(payload["sub"]), role=UserRole(payload["role"]))
    except (jwt.PyJWTError, ValueError, KeyError, TypeError):
        return None


async def is_active_admin_token(token: str | None, engine: AsyncEngine | None) -> bool:
    """True only for a valid token of an account that is STILL an active admin in the database.

    A deactivated or demoted admin is rejected even while the token has not expired. Without a
    database the role cannot be confirmed, so the token is rejected. Never raises.
    """
    if not token or engine is None:
        return False
    claims = decode_access_token(token)
    if claims is None or claims.role is not UserRole.ADMIN:
        return False
    try:
        async with create_session_factory(engine)() as session:
            user = await get_user_by_id(session, claims.user_id)
    except (SQLAlchemyError, OSError) as exc:
        logger.warning("Admin token check failed: %s", type(exc).__name__)
        return False
    return user is not None and user.is_active and user.role == UserRole.ADMIN.value


def bearer_token_from_header(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


# --------------------------------------------------------------------------- schemas


class PatientProfileIn(BaseModel):
    age: int | None = Field(default=None, ge=0, le=130)
    gender: Literal["male", "female"] | None = None
    chronic_conditions: list[str] = Field(default_factory=list, max_length=50)
    allergies: list[str] = Field(default_factory=list, max_length=50)
    medications: list[str] = Field(default_factory=list, max_length=50)
    governorate: str = Field(default="", max_length=80)

    @field_validator("chronic_conditions", "allergies")
    @classmethod
    def _clean_items(cls, items: list[str]) -> list[str]:
        cleaned = [item.strip() for item in items if item and item.strip()]
        if any(len(item) > 120 for item in cleaned):
            raise ValueError("each item must be at most 120 characters")
        return cleaned

    @field_validator("medications")
    @classmethod
    def _clean_medications(cls, items: list[str]) -> list[str]:
        cleaned = [item.strip() for item in items if item and item.strip()]
        if any(len(item) > 120 for item in cleaned):
            raise ValueError("each item must be at most 120 characters")
        return cleaned

    @field_validator("governorate")
    @classmethod
    def _clean_governorate(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned and cleaned not in EGYPT_GOVERNORATES:
            raise ValueError("governorate must be an Egyptian governorate from the supported list")
        return cleaned


class AccountWorkspacePayload(BaseModel):
    """Bounded account-owned clinical workspace sync request."""

    model_config = ConfigDict(extra="forbid")

    sessions: list[dict[str, Any]] = Field(default_factory=list, max_length=200)
    saved_passes: list[dict[str, Any]] = Field(default_factory=list, max_length=500)
    active_session_id: str | None = Field(default=None, max_length=64)
    medical_profile: PatientProfileIn = Field(default_factory=PatientProfileIn)

    @model_validator(mode="after")
    def _validate_workspace_size(self) -> AccountWorkspacePayload:
        encoded = json.dumps(self.model_dump(mode="json"), ensure_ascii=False).encode("utf-8")
        if len(encoded) > 5 * 1024 * 1024:
            raise ValueError("account workspace must be no larger than 5 MB")
        for item in self.sessions:
            if not isinstance(item.get("id"), str) or not item["id"].strip():
                raise ValueError("every session must have a non-empty id")
            messages = item.get("messages", [])
            if not isinstance(messages, list) or len(messages) > 1000:
                raise ValueError("each session must contain at most 1000 messages")
        return self


class AccountWorkspaceOut(BaseModel):
    workspace_initialized: bool = False
    sessions: list[dict[str, Any]] = Field(default_factory=list)
    saved_passes: list[dict[str, Any]] = Field(default_factory=list)
    active_session_id: str | None = None
    medical_profile: PatientProfileIn = Field(default_factory=PatientProfileIn)


class SignupRequest(PatientProfileIn):
    # Unknown fields (e.g. a client-sent "role") are ignored, never applied.
    model_config = ConfigDict(extra="ignore")

    name: str = Field(..., min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(..., min_length=MIN_PASSWORD_LENGTH)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, name: str) -> str:
        name = name.strip()
        if len(name) < 2:
            raise ValueError("name must be at least 2 characters")
        return name

    @field_validator("password")
    @classmethod
    def _password_fits_bcrypt(cls, password: str) -> str:
        if len(password.encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
            raise ValueError(f"password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes")
        return password


class LoginRequest(BaseModel):
    # Plain string on purpose: a malformed email is just a failed login (generic 401), and
    # bootstrap admin emails on internal domains (e.g. admin@clinic.local) must still log in.
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=256)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    message: str


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    otp: str = Field(..., min_length=6, max_length=6, pattern=r"^\d{6}$")
    new_password: str = Field(..., min_length=MIN_PASSWORD_LENGTH)

    @field_validator("otp", mode="before")
    @classmethod
    def _strip_otp(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("new_password")
    @classmethod
    def _new_password_fits_bcrypt(cls, password: str) -> str:
        if len(password.encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
            raise ValueError(f"password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes")
        return password


class ResetPasswordResponse(BaseModel):
    message: str


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    otp: str = Field(..., min_length=6, max_length=6, pattern=r"^\d{6}$")

    @field_validator("otp", mode="before")
    @classmethod
    def _strip_otp(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class VerificationNoticeResponse(BaseModel):
    """Response for register/resend: verification required, no token issued yet."""

    verification_required: bool = True
    message: str
    email: EmailStr


class UserOut(BaseModel):
    id: int
    name: str
    email: str
    age: int | None = None
    gender: Literal["male", "female"] | None = None
    chronic_conditions: list[str] = Field(default_factory=list)
    allergies: list[str] = Field(default_factory=list)

    @classmethod
    def from_user(cls, user: User) -> UserOut:
        profile = user.profile
        return cls(
            id=user.id,
            name=user.name,
            email=user.email,
            age=profile.age if profile else None,
            gender=profile.gender if profile else None,
            chronic_conditions=list(profile.chronic_conditions or []) if profile else [],
            allergies=list(profile.allergies or []) if profile else [],
        )


class AuthResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    role: Literal["patient", "admin"]
    user: UserOut


def _auth_response(user: User) -> AuthResponse:
    return AuthResponse(
        access_token=create_access_token(user.id, user.role),
        role=user.role,  # type: ignore[arg-type]
        user=UserOut.from_user(user),
    )


# --------------------------------------------------------------------------- password reset OTP


def _hash_reset_otp(user_id: int, otp: str) -> str:
    """Compute a deterministic HMAC-SHA256 digest bound to the user ID and server secret."""
    return hmac.new(
        get_jwt_secret().encode("utf-8"),
        f"{user_id}:{otp}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _normalize_utc(dt: datetime) -> datetime:
    """Ensure datetimes loaded from SQLite (naive) or PostgreSQL (aware) are UTC-aware."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _build_password_reset_email_content(otp: str) -> tuple[str, str, str]:
    """Build (subject, text_body, html_body) for the password reset OTP email."""
    subject = "ShefaGuide AI — رمز التحقق لإعادة تعيين كلمة المرور"
    text_body = (
        f"مرحباً،\n\n"
        f"رمز التحقق الخاص بإعادة تعيين كلمة المرور في شفاء جايد (ShefaGuide AI) هو: {otp}\n"
        f"هذا الرمز صالح لمدة {OTP_EXPIRE_MINUTES} دقائق فقط.\n\n"
        f"Hello,\n"
        f"Your ShefaGuide AI password reset verification code is: {otp}\n"
        f"This code expires in {OTP_EXPIRE_MINUTES} minutes.\n\n"
        f"إذا لم تطلب هذا الرمز، يمكنك تجاهل هذه الرسالة بأمان. للدعم: shefaguide.ai@gmail.com\n"
        f"If you did not request this code, you can safely ignore this email. Support: shefaguide.ai@gmail.com\n"
    )
    html_body = f"""
        <div dir="rtl" style="font-family: Arial, sans-serif; max-width: 520px; margin: 0 auto; padding: 20px; border: 1px solid #e2e8f0; border-radius: 12px;">
          <img src="https://shefa-guide-ai.vercel.app/email-logo.png" alt="ShefaGuide AI" width="68" height="68" style="display:block; margin:0 auto 12px auto; border-radius:14px;" />
          <h2 style="color: #0D9488; margin-top: 0;">شفاء جايد AI — إعادة تعيين كلمة المرور</h2>
          <p style="color: #334155; font-size: 15px;">استخدم رمز التحقق التالي لإعادة تعيين كلمة المرور الخاصة بحسابك:</p>
          <div style="background: #f0fdfa; border: 1px dashed #0D9488; border-radius: 10px; padding: 14px; text-align: center; font-size: 28px; font-weight: bold; letter-spacing: 6px; color: #0f172a; direction: ltr;">
            {otp}
          </div>
          <p style="color: #64748b; font-size: 13px; margin-top: 14px;">الرمز صالح لمدة {OTP_EXPIRE_MINUTES} دقائق فقط. إذا لم تطلب هذا الرمز، يمكنك تجاهل هذه الرسالة.</p>
          <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 16px 0;" />
          <p dir="ltr" style="color: #475569; font-size: 13px;">Your ShefaGuide AI password reset code is <strong>{otp}</strong> (valid for {OTP_EXPIRE_MINUTES} minutes).</p>
          <hr style="border: none; border-top: 1px solid #e2e8f0; margin: 16px 0;" />
          <p style="color: #64748b; font-size: 12px; margin: 0;">إذا لم تطلب هذا الرمز، يمكنك تجاهل هذه الرسالة بأمان. للدعم: shefaguide.ai@gmail.com</p>
          <p dir="ltr" style="color: #64748b; font-size: 12px; margin: 6px 0 0 0;">If you did not request this code, you can safely ignore this email. Support: shefaguide.ai@gmail.com</p>
        </div>
        """
    return subject, text_body, html_body


def _send_password_reset_email_sync(recipient_email: str, otp: str) -> None:
    """Send the 6-digit OTP via Mailjet HTTP API, falling back to SMTP or local logging."""
    mailjet_api_key = os.getenv("MAILJET_API_KEY", "").strip()
    mailjet_secret_key = os.getenv("MAILJET_SECRET_KEY", "").strip()

    if mailjet_api_key and mailjet_secret_key:
        from_email = (
            (settings.SMTP_FROM or os.getenv("SMTP_FROM", "")).strip()
            or "shefaguide.ai@gmail.com"
        )
        subject, text_body, html_body = _build_password_reset_email_content(otp)
        response = httpx.post(
            "https://api.mailjet.com/v3.1/send",
            auth=(mailjet_api_key, mailjet_secret_key),
            json={
                "Messages": [
                    {
                        "From": {"Email": from_email, "Name": "ShefaGuide AI"},
                        "Reply-To": from_email,
                        "To": [{"Email": recipient_email}],
                        "Subject": subject,
                        "TextPart": text_body,
                        "HTMLPart": html_body,
                    }
                ]
            },
            timeout=15.0,
        )
        response.raise_for_status()
        return

    smtp_host = (settings.SMTP_HOST or "").strip()
    smtp_user = (settings.SMTP_USER or "").strip()
    smtp_pass = (settings.SMTP_PASS or "").strip()
    smtp_from = (settings.SMTP_FROM or "").strip() or smtp_user
    smtp_port = int(settings.SMTP_PORT or 587)

    if not smtp_host or not smtp_user or not smtp_pass:
        logger.info(
            "SMTP credentials not configured; local password reset OTP for %s: %s (valid %d min)",
            recipient_email,
            otp,
            OTP_EXPIRE_MINUTES,
        )
        return

    subject, text_body, html_body = _build_password_reset_email_content(otp)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = recipient_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
            server.starttls()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)


async def send_password_reset_email(recipient_email: str, otp: str) -> None:
    try:
        await asyncio.to_thread(_send_password_reset_email_sync, recipient_email, otp)
    except Exception as exc:  # noqa: BLE001 - never leak SMTP internals or account existence
        logger.warning("Failed to send password reset email: %s", type(exc).__name__)


# --------------------------------------------------------------------------- dependencies

_bearer = HTTPBearer(auto_error=False)


def _get_db_init_lock(state: Any) -> asyncio.Lock:
    """Return an asyncio.Lock bound to the currently running event loop."""
    loop = asyncio.get_running_loop()
    lock = getattr(state, "db_init_lock", None)
    lock_loop = getattr(state, "_db_init_lock_loop", None)
    if lock is None or lock_loop is not loop:
        lock = asyncio.Lock()
        state.db_init_lock = lock
        state._db_init_lock_loop = loop
    return lock


async def ensure_db_engine(state: Any) -> AsyncEngine | None:
    """Initialize the DB engine, schema, and bootstrap admin under an asyncio.Lock.

    Disposes any partially created engine on failure so failed probes do not leak pools.
    """
    engine = getattr(state, "db_engine", None)
    if engine is not None:
        return engine
    async with _get_db_init_lock(state):
        engine = getattr(state, "db_engine", None)
        if engine is not None:
            return engine
        candidate: AsyncEngine | None = None
        try:
            candidate = db_crud.create_engine(settings.DATABASE_URL)
            await db_crud.init_db(candidate)
            await seed_admin_from_env(candidate)
            state.db_engine = candidate
            logger.info("Zero-PHI audit database initialized successfully.")
            return candidate
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Audit DB init deferred / unreachable (%s): %s",
                type(exc).__name__,
                exc,
            )
            if candidate is not None:
                try:
                    await candidate.dispose()
                except Exception:  # noqa: BLE001
                    pass
            state.db_engine = None
            return None


async def get_db_engine(request: Request) -> AsyncEngine:
    engine = getattr(request.app.state, "db_engine", None)
    if engine is None:
        engine = await ensure_db_engine(request.app.state)
    if engine is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account database is unavailable",
        )
    return engine


def _db_unavailable(exc: BaseException) -> HTTPException:
    logger.warning("Account database error: %s", type(exc).__name__)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Account database is unavailable",
    )


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    engine: AsyncEngine = Depends(get_db_engine),
) -> User:
    """Resolve the Bearer token to an active account (401 otherwise)."""
    if credentials is None or not credentials.credentials:
        raise _unauthorized()
    claims = decode_access_token(credentials.credentials)
    if claims is None:
        raise _unauthorized("Invalid or expired token")
    try:
        async with create_session_factory(engine)() as session:
            user = await get_user_by_id(session, claims.user_id)
    except (SQLAlchemyError, OSError) as exc:
        raise _db_unavailable(exc) from exc
    if user is None or not user.is_active:
        raise _unauthorized("Invalid or expired token")
    return user


async def require_admin(user: User = Depends(get_current_user)) -> User:
    """Allow only admin accounts (403 for patients). The role is re-read from the database."""
    if user.role != UserRole.ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


# --------------------------------------------------------------------------- routes

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post(
    "/signup",
    response_model=VerificationNoticeResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a patient account and send an email verification OTP",
)
async def signup(
    body: SignupRequest, engine: AsyncEngine = Depends(get_db_engine)
) -> VerificationNoticeResponse:
    password_hash = await hash_password_async(body.password)
    otp_to_send: str | None = None
    recipient_email: str | None = None
    try:
        async with create_session_factory(engine)() as session, session.begin():
            if await get_user_by_email(session, body.email) is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT, detail="Email is already registered"
                )
            user = await create_user(
                session,
                name=body.name,
                email=body.email,
                password_hash=password_hash,
                role=UserRole.PATIENT,
                age=body.age,
                gender=body.gender,
                chronic_conditions=body.chronic_conditions,
                allergies=body.allergies,
                medications=body.medications,
                governorate=body.governorate,
                is_verified=False,
            )
            otp_to_send = f"{secrets.randbelow(1_000_000):06d}"
            recipient_email = user.email
            await create_email_verification_otp(
                session,
                user_id=user.id,
                otp_hash=_hash_reset_otp(user.id, otp_to_send),
                expires_at=datetime.now(UTC) + timedelta(minutes=OTP_EXPIRE_MINUTES),
            )
    except IntegrityError as exc:  # concurrent sign-up with the same email
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email is already registered"
        ) from exc
    except (SQLAlchemyError, OSError) as exc:
        raise _db_unavailable(exc) from exc

    if otp_to_send and recipient_email:
        subject, text_body, html_body = email_service.build_verification_email(
            otp_to_send, OTP_EXPIRE_MINUTES
        )
        email_service.send_email(recipient_email, subject, text_body, html_body)

    return VerificationNoticeResponse(
        message="تم إنشاء حسابك. أدخل رمز التحقق المرسل إلى بريدك الإلكتروني لتفعيل الحساب.",
        email=body.email,
    )


@router.post("/login", response_model=AuthResponse, summary="Log in with email and password")
async def login(body: LoginRequest, engine: AsyncEngine = Depends(get_db_engine)) -> AuthResponse:
    try:
        async with create_session_factory(engine)() as session:
            user = await get_user_by_email(session, body.email)
    except (SQLAlchemyError, OSError) as exc:
        raise _db_unavailable(exc) from exc
    if user is None:
        await verify_password_async(body.password, _dummy_hash())
        raise _unauthorized(INVALID_CREDENTIALS_MESSAGE)
    if not await verify_password_async(body.password, user.password_hash) or not user.is_active:
        raise _unauthorized(INVALID_CREDENTIALS_MESSAGE)
    if not user.is_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": EMAIL_NOT_VERIFIED_CODE, "message": EMAIL_NOT_VERIFIED_MESSAGE},
        )
    return _auth_response(user)


async def _issue_verification_otp(
    engine: AsyncEngine, user: User
) -> tuple[str, str] | None:
    """Create and send a fresh verification OTP for `user`; returns (otp, email) or None."""
    otp_to_send = f"{secrets.randbelow(1_000_000):06d}"
    try:
        async with create_session_factory(engine)() as session, session.begin():
            db_user = await get_user_by_id(session, user.id)
            if db_user is None or not db_user.is_active:
                return None
            await create_email_verification_otp(
                session,
                user_id=db_user.id,
                otp_hash=_hash_reset_otp(db_user.id, otp_to_send),
                expires_at=datetime.now(UTC) + timedelta(minutes=OTP_EXPIRE_MINUTES),
            )
            recipient_email = db_user.email
    except (SQLAlchemyError, OSError) as exc:
        raise _db_unavailable(exc) from exc

    subject, text_body, html_body = email_service.build_verification_email(
        otp_to_send, OTP_EXPIRE_MINUTES
    )
    email_service.send_email(recipient_email, subject, text_body, html_body)
    return otp_to_send, recipient_email


@router.post(
    "/verify-email",
    response_model=AuthResponse,
    summary="Verify the 6-digit email OTP, activate the account and issue a session",
)
async def verify_email(
    body: VerifyEmailRequest, engine: AsyncEngine = Depends(get_db_engine)
) -> AuthResponse:
    invalid_otp_exc = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="رمز التحقق غير صحيح أو منتهي الصلاحية.",
    )
    verified_user: User | None = None
    try:
        async with create_session_factory(engine)() as session, session.begin():
            user = await get_user_by_email(session, str(body.email))
            if user is None or not user.is_active:
                raise invalid_otp_exc
            otp_row = await get_latest_active_email_verification_otp(session, user_id=user.id)
            if otp_row is None:
                raise invalid_otp_exc
            if _normalize_utc(otp_row.expires_at) < datetime.now(UTC):
                raise invalid_otp_exc
            expected_hash = _hash_reset_otp(user.id, body.otp)
            if not hmac.compare_digest(otp_row.otp_hash, expected_hash):
                raise invalid_otp_exc
            await consume_email_verification_otp(session, otp_row)
            await mark_user_verified(session, user=user)
            verified_user = user
    except HTTPException:
        raise
    except (SQLAlchemyError, OSError) as exc:
        raise _db_unavailable(exc) from exc

    assert verified_user is not None
    subject, text_body, html_body = email_service.build_welcome_email()
    email_service.send_email(verified_user.email, subject, text_body, html_body)
    return _auth_response(verified_user)


@router.post(
    "/resend-verification",
    response_model=VerificationNoticeResponse,
    summary="Resend the account verification OTP",
)
async def resend_verification(
    body: ResendVerificationRequest, engine: AsyncEngine = Depends(get_db_engine)
) -> VerificationNoticeResponse:
    otp_to_send: str | None = None
    recipient_email: str | None = None
    try:
        async with create_session_factory(engine)() as session, session.begin():
            user = await get_user_by_email(session, str(body.email))
            if user is not None and user.is_active and not user.is_verified:
                otp_to_send = f"{secrets.randbelow(1_000_000):06d}"
                recipient_email = user.email
                await create_email_verification_otp(
                    session,
                    user_id=user.id,
                    otp_hash=_hash_reset_otp(user.id, otp_to_send),
                    expires_at=datetime.now(UTC) + timedelta(minutes=OTP_EXPIRE_MINUTES),
                )
    except (SQLAlchemyError, OSError) as exc:
        raise _db_unavailable(exc) from exc

    if otp_to_send and recipient_email:
        subject, text_body, html_body = email_service.build_verification_email(
            otp_to_send, OTP_EXPIRE_MINUTES
        )
        email_service.send_email(recipient_email, subject, text_body, html_body)

    return VerificationNoticeResponse(
        message="إذا كان البريد الإلكتروني مسجلاً وغير مفعّل، فقد تم إرسال رمز تحقق جديد.",
        email=body.email,
    )


@router.post(
    "/forgot-password",
    response_model=ForgotPasswordResponse,
    summary="Request a 6-digit email OTP for password reset",
)
async def forgot_password(
    body: ForgotPasswordRequest, engine: AsyncEngine = Depends(get_db_engine)
) -> ForgotPasswordResponse:
    otp_to_send: str | None = None
    recipient_email: str | None = None
    try:
        async with create_session_factory(engine)() as session, session.begin():
            user = await get_user_by_email(session, str(body.email))
            if user is not None and user.is_active:
                otp_to_send = f"{secrets.randbelow(1_000_000):06d}"
                recipient_email = user.email
                await db_crud.create_password_reset_otp(
                    session,
                    user_id=user.id,
                    otp_hash=_hash_reset_otp(user.id, otp_to_send),
                    expires_at=datetime.now(UTC) + timedelta(minutes=OTP_EXPIRE_MINUTES),
                )
    except (SQLAlchemyError, OSError) as exc:
        raise _db_unavailable(exc) from exc

    if otp_to_send and recipient_email:
        await send_password_reset_email(recipient_email, otp_to_send)

    return ForgotPasswordResponse(
        message="إذا كان البريد الإلكتروني مسجلاً لدينا، فقد تم إرسال رمز التحقق المكون من 6 أرقام."
    )


@router.post(
    "/reset-password",
    response_model=ResetPasswordResponse,
    summary="Verify 6-digit OTP and reset the account password",
)
async def reset_password(
    body: ResetPasswordRequest, engine: AsyncEngine = Depends(get_db_engine)
) -> ResetPasswordResponse:
    invalid_otp_exc = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="رمز التحقق غير صحيح أو منتهي الصلاحية.",
    )
    new_hash = await hash_password_async(body.new_password)
    try:
        async with create_session_factory(engine)() as session, session.begin():
            user = await get_user_by_email(session, str(body.email))
            if user is None or not user.is_active:
                raise invalid_otp_exc
            otp_row = await db_crud.get_latest_active_password_reset_otp(session, user_id=user.id)
            if otp_row is None:
                raise invalid_otp_exc
            if _normalize_utc(otp_row.expires_at) < datetime.now(UTC):
                raise invalid_otp_exc
            expected_hash = _hash_reset_otp(user.id, body.otp)
            if not hmac.compare_digest(otp_row.otp_hash, expected_hash):
                raise invalid_otp_exc
            if await verify_password_async(body.new_password, user.password_hash):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="كلمة المرور الجديدة يجب أن تختلف عن كلمة المرور الحالية.",
                )
            await db_crud.update_user_password_hash(session, user=user, password_hash=new_hash)
            await db_crud.consume_password_reset_otp(session, otp_row)
    except HTTPException:
        raise
    except (SQLAlchemyError, OSError) as exc:
        raise _db_unavailable(exc) from exc

    return ResetPasswordResponse(
        message="تم تحديث كلمة المرور بنجاح. يمكنك تسجيل الدخول الآن."
    )


@router.get("/me", response_model=UserOut, summary="The logged-in account and medical profile")
async def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.from_user(user)


@router.get(
    "/workspace",
    response_model=AccountWorkspaceOut,
    summary="Load the authenticated user's chats, archive and medical profile",
)
async def account_workspace(
    user: User = Depends(get_current_user),
    engine: AsyncEngine = Depends(get_db_engine),
) -> AccountWorkspaceOut:
    try:
        async with create_session_factory(engine)() as session:
            row = await db_crud.get_account_workspace(session, user.id)
            profile = user.profile
            extras = row.medical_profile if row is not None else {}
            return AccountWorkspaceOut(
                workspace_initialized=bool(
                    row and (row.active_session_id or row.sessions or row.saved_passes)
                ),
                sessions=list(row.sessions or []) if row else [],
                saved_passes=list(row.saved_passes or []) if row else [],
                active_session_id=row.active_session_id if row else None,
                medical_profile=PatientProfileIn(
                    age=profile.age if profile else None,
                    gender=profile.gender if profile else None,
                    chronic_conditions=list(profile.chronic_conditions or []) if profile else [],
                    allergies=list(profile.allergies or []) if profile else [],
                    medications=extras.get("medications", []) if isinstance(extras, dict) else [],
                    governorate=extras.get("governorate", "") if isinstance(extras, dict) else "",
                ),
            )
    except SQLAlchemyError as exc:
        raise _db_unavailable(exc) from exc


@router.put(
    "/workspace",
    response_model=AccountWorkspaceOut,
    summary="Save the authenticated user's chats, archive and medical profile",
)
async def save_account_workspace(
    body: AccountWorkspacePayload,
    user: User = Depends(get_current_user),
    engine: AsyncEngine = Depends(get_db_engine),
) -> AccountWorkspaceOut:
    profile_payload = body.medical_profile
    try:
        async with create_session_factory(engine)() as session, session.begin():
            db_user = await get_user_by_id(session, user.id)
            if db_user is None or not db_user.is_active:
                raise _unauthorized("Invalid or expired token")
            if db_user.profile is None:
                db_user.profile = PatientProfile(
                    age=profile_payload.age,
                    gender=profile_payload.gender,
                    chronic_conditions=profile_payload.chronic_conditions,
                    allergies=profile_payload.allergies,
                )
            else:
                db_user.profile.age = profile_payload.age
                db_user.profile.gender = profile_payload.gender
                db_user.profile.chronic_conditions = profile_payload.chronic_conditions
                db_user.profile.allergies = profile_payload.allergies
            row = await db_crud.save_account_workspace(
                session,
                user_id=user.id,
                sessions=body.sessions,
                saved_passes=body.saved_passes,
                active_session_id=body.active_session_id,
                medical_profile={
                    "medications": profile_payload.medications,
                    "governorate": profile_payload.governorate,
                },
            )
            await session.flush()
            return AccountWorkspaceOut(
                workspace_initialized=bool(
                    row.active_session_id or row.sessions or row.saved_passes
                ),
                sessions=list(row.sessions or []),
                saved_passes=list(row.saved_passes or []),
                active_session_id=row.active_session_id,
                medical_profile=profile_payload,
            )
    except SQLAlchemyError as exc:
        raise _db_unavailable(exc) from exc


# --------------------------------------------------------------------------- admin bootstrap


async def seed_admin_from_env(engine: AsyncEngine | None) -> bool:
    """Create the admin from ADMIN_EMAIL / ADMIN_PASSWORD, or reset an existing account to it.

    The environment is the source of truth: an existing account with ADMIN_EMAIL becomes an
    active admin whose password is ADMIN_PASSWORD, so a patient who registered that email
    first cannot keep logging in as admin with their own password. Never raises.
    """
    email = (settings.ADMIN_EMAIL or "").strip()
    password = settings.ADMIN_PASSWORD or ""
    if engine is None or not email or not password:
        return False
    if len(password) < MIN_PASSWORD_LENGTH or len(password.encode()) > BCRYPT_MAX_PASSWORD_BYTES:
        logger.warning("ADMIN_PASSWORD must be 8-72 bytes; admin bootstrap skipped.")
        return False
    try:
        async with create_session_factory(engine)() as session, session.begin():
            _, created = await ensure_admin_user(
                session,
                name=(settings.ADMIN_NAME or "Admin").strip() or "Admin",
                email=email,
                password_hash=await hash_password_async(password),
            )
        logger.info("Bootstrap admin %s.", "created" if created else "already present")
        return True
    except Exception as exc:  # noqa: BLE001 - startup must not fail on the bootstrap
        logger.warning("Admin bootstrap skipped: %s", type(exc).__name__)
        return False
