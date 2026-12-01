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

Configuration (environment variables, read here so `app/core/config.py` stays untouched):

    JWT_SECRET_KEY          signing secret (required in production; random per process if unset)
    JWT_EXPIRE_MINUTES      token lifetime, default 1440 (24 h)
    ADMIN_EMAIL / ADMIN_PASSWORD / ADMIN_NAME   optional bootstrap admin created at startup
"""

from __future__ import annotations

import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Literal

import bcrypt
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.crud import (
    create_session_factory,
    create_user,
    ensure_admin_user,
    get_user_by_email,
    get_user_by_id,
)
from app.db.models import User, UserRole

logger = logging.getLogger("shefaguide.auth")

JWT_ALGORITHM: str = "HS256"
DEFAULT_TOKEN_EXPIRE_MINUTES: int = 24 * 60
BCRYPT_ROUNDS: int = 12
BCRYPT_MAX_PASSWORD_BYTES: int = 72
MIN_PASSWORD_LENGTH: int = 8

INVALID_CREDENTIALS_MESSAGE: str = "Invalid email or password"


# --------------------------------------------------------------------------- settings


@lru_cache(maxsize=1)
def _generated_secret() -> str:
    logger.warning(
        "SECURITY WARNING: JWT_SECRET_KEY is unset; using a random per-process secret. "
        "Tokens will stop working on restart. Set JWT_SECRET_KEY in production."
    )
    return secrets.token_urlsafe(48)


def get_jwt_secret() -> str:
    secret = (os.getenv("JWT_SECRET_KEY") or "").strip()
    return secret or _generated_secret()


def get_token_expire_minutes() -> int:
    try:
        minutes = int(os.getenv("JWT_EXPIRE_MINUTES", DEFAULT_TOKEN_EXPIRE_MINUTES))
    except ValueError:
        return DEFAULT_TOKEN_EXPIRE_MINUTES
    return minutes if minutes > 0 else DEFAULT_TOKEN_EXPIRE_MINUTES


# --------------------------------------------------------------------------- passwords


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(BCRYPT_ROUNDS)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except ValueError:
        return False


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


def is_admin_token(token: str | None) -> bool:
    """Signature/expiry/role check only (no DB). Used by the legacy supervisor-key dependency."""
    if not token:
        return False
    claims = decode_access_token(token)
    return claims is not None and claims.role is UserRole.ADMIN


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

    @field_validator("chronic_conditions", "allergies")
    @classmethod
    def _clean_items(cls, items: list[str]) -> list[str]:
        cleaned = [item.strip() for item in items if item and item.strip()]
        if any(len(item) > 120 for item in cleaned):
            raise ValueError("each item must be at most 120 characters")
        return cleaned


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


# --------------------------------------------------------------------------- dependencies

_bearer = HTTPBearer(auto_error=False)


def get_db_engine(request: Request) -> AsyncEngine:
    engine = getattr(request.app.state, "db_engine", None)
    if engine is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Account database is unavailable",
        )
    return engine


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
    async with create_session_factory(engine)() as session:
        user = await get_user_by_id(session, claims.user_id)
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
    response_model=AuthResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a patient account with its medical profile",
)
async def signup(body: SignupRequest, engine: AsyncEngine = Depends(get_db_engine)) -> AuthResponse:
    password_hash = hash_password(body.password)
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
            )
    except IntegrityError as exc:  # concurrent sign-up with the same email
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email is already registered"
        ) from exc
    return _auth_response(user)


@router.post("/login", response_model=AuthResponse, summary="Log in with email and password")
async def login(body: LoginRequest, engine: AsyncEngine = Depends(get_db_engine)) -> AuthResponse:
    async with create_session_factory(engine)() as session:
        user = await get_user_by_email(session, body.email)
    if user is None:
        verify_password(body.password, _dummy_hash())
        raise _unauthorized(INVALID_CREDENTIALS_MESSAGE)
    if not verify_password(body.password, user.password_hash) or not user.is_active:
        raise _unauthorized(INVALID_CREDENTIALS_MESSAGE)
    return _auth_response(user)


@router.get("/me", response_model=UserOut, summary="The logged-in account and medical profile")
async def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.from_user(user)


# --------------------------------------------------------------------------- admin bootstrap


async def seed_admin_from_env(engine: AsyncEngine | None) -> bool:
    """Create (or promote) the admin from ADMIN_EMAIL / ADMIN_PASSWORD. Never raises."""
    email = (os.getenv("ADMIN_EMAIL") or "").strip()
    password = os.getenv("ADMIN_PASSWORD") or ""
    if engine is None or not email or not password:
        return False
    if len(password) < MIN_PASSWORD_LENGTH or len(password.encode()) > BCRYPT_MAX_PASSWORD_BYTES:
        logger.warning("ADMIN_PASSWORD must be 8-72 bytes; admin bootstrap skipped.")
        return False
    try:
        async with create_session_factory(engine)() as session, session.begin():
            _, created = await ensure_admin_user(
                session,
                name=(os.getenv("ADMIN_NAME") or "Admin").strip() or "Admin",
                email=email,
                password_hash=hash_password(password),
            )
        logger.info("Bootstrap admin %s.", "created" if created else "already present")
        return True
    except Exception as exc:  # noqa: BLE001 - startup must not fail on the bootstrap
        logger.warning("Admin bootstrap skipped: %s", type(exc).__name__)
        return False
