"""FastAPI Gateway Core for ShefaGuide AI.

Exposes health endpoints, deterministic clinical triage, fault-tolerant bi-directional
voice endpoints, real-time Zero-PHI SSE escalation streaming, in-memory sliding-window
rate limiting, and global safe fallback handlers.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from datetime import time as datetime_time
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Header, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.agent.session_store import SessionRecord, session_store
from app.agent.summary import _safe_empty_summary, summary_router
from app.api.auth import (
    bearer_token_from_header,
    ensure_db_engine,
    get_current_user,
    is_active_admin_token,
    jwt_auth_configured,
    require_admin,
)
from app.api.auth import router as auth_router
from app.core.config import configure_langsmith_tracing, settings
from app.core.rate_limiter import extract_client_ip, rate_limiter
from app.core.regions import normalize_governorate
from app.core.sse import escalation_broadcaster
from app.safety.pii_scrubber import REDACTED_TOKEN, contains_pii, scrub_pii
from app.schemas.admin import (
    AdminAnalyticsResponse,
    AdminHospitalItem,
    AdminUserItem,
    AdminUserRoleUpdate,
    HospitalReviewUpdate,
)
from app.schemas.triage import (
    DEFAULT_DISCLAIMER_AR,
    AuditDocReference,
    AuditLogItem,
    AuditLogsResponse,
    EscalationItem,
    EscalationListResponse,
    EscalationUpdateRequest,
    NearestHospitalsRequest,
    SymptomCategory,
    SynthesisResult,
    TranscriptionResult,
    TriageRequest,
    TriageResponse,
    UrgencyLevel,
    VoiceSynthesizeRequest,
    VoiceTranscribeRequest,
    VoiceTriageRequest,
    VoiceTriageResponse,
)
from app.db.models import User
from app.services import triage_service
from app.services import email_service
from app.services.triage_service import create_fallback_triage_response
from app.voice import decode_audio_base64, ensure_spoken_disclaimer, voice_adapter

logger = logging.getLogger("shefaguide.gateway")

HTTP_422_STATUS = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422)

SSE_STREAM_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _is_sse_stream_path(path: str) -> bool:
    return path.rstrip("/").endswith("/escalations/stream")


async def require_supervisor_key(
    request: Request,
    x_supervisor_key: str | None = Header(default=None, alias="X-Supervisor-Key"),
    supervisor_key: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
    access_token: str | None = Query(default=None),
) -> None:
    """Supervisor dashboard auth (FR-11): an active admin JWT or the X-Supervisor-Key.

    * Admin JWT: `Authorization: Bearer <token>`. Only the SSE stream also takes it as the
      `access_token` query parameter, because EventSource cannot send headers. The account
      must still be an active admin in the database.
    * X-Supervisor-Key: compared in constant time when SUPERVISOR_API_KEY is set.
    * With SUPERVISOR_API_KEY blank, the routes require an admin JWT whenever JWT_SECRET_KEY is
      configured. Only when neither is configured (local dev) do they stay open, as before.
    """
    token = bearer_token_from_header(authorization)
    if token is None and access_token and _is_sse_stream_path(request.url.path):
        token = access_token
    if token:
        engine = getattr(request.app.state, "db_engine", None)
        if engine is None:
            engine = await ensure_db_engine(request.app.state)
        if await is_active_admin_token(token, engine):
            return
    expected = (settings.SUPERVISOR_API_KEY or "").strip()
    if not expected:
        if not jwt_auth_configured():
            return
        raise StarletteHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    provided = (x_supervisor_key or supervisor_key or "").strip()
    if not provided or not secrets.compare_digest(provided, expected):
        raise StarletteHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Supervisor-Key header",
            headers={"WWW-Authenticate": 'ApiKey realm="Supervisor Dashboard"'},
        )


def _format_datetime(dt: Any) -> str | None:
    """Safely format datetime instances to UTC-aware ISO 8601 strings across all database drivers."""
    if dt is None:
        return None
    if hasattr(dt, "isoformat"):
        if getattr(dt, "tzinfo", None) is None and hasattr(dt, "replace"):
            from datetime import UTC

            dt = dt.replace(tzinfo=UTC)
        return dt.isoformat()
    return str(dt)


def _safe_str_list(val: Any) -> list[str]:
    """Safely convert database JSON or collection values into a clean list of strings."""
    if val is None:
        return []
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
            return [str(parsed)]
        except Exception:
            return [val]
    if isinstance(val, (list, tuple, set)):
        return [str(x) for x in val]
    return [str(val)]


def _scrub_trace_value(value: Any) -> Any:
    """Recursively PII-scrub every string in a traceability payload (SLO-08 defense in depth)."""
    if isinstance(value, str):
        scrubbed = scrub_pii(value)
        return REDACTED_TOKEN if contains_pii(scrubbed) else scrubbed
    if isinstance(value, dict):
        return {k: _scrub_trace_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_scrub_trace_value(v) for v in value]
    return value


def _iter_trace_strings(value: Any) -> Any:
    """Yield every string contained in a nested traceability payload."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _iter_trace_strings(v)
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            yield from _iter_trace_strings(v)


def _normalize_audit_session_id(session_id: str) -> str:
    """Mirror the Zero-PHI session_id sanitization applied by `persist_audit_log` for DB lookups."""
    raw = str(session_id or "session_fallback").strip()
    if contains_pii(raw):
        return "session_redacted"
    safe_sid = re.sub(r"[^A-Za-z0-9_\-]", "_", raw) or "session_fallback"
    return safe_sid[:64]


def _build_traceability_payload(
    session_id: str,
    record: SessionRecord | None,
    audit_rows: list[Any],
) -> dict[str, Any]:
    """Assemble the NFR-04 Zero-PHI traceability payload from RAM state and audit rows."""
    latest = audit_rows[0] if audit_rows else None

    scrubbed_history: list[str]
    if record is not None:
        scrubbed_history = list(record.scrubbed_history)
    else:
        scrubbed_history = [str(r.scrubbed_input) for r in reversed(audit_rows)]

    route_taken = record.last_route_taken if record is not None else None
    if route_taken is None and latest is not None:
        # Audit rows do not persist the LangGraph route; derive the only unambiguous case.
        route_taken = (
            "fast_path_emergency" if latest.escalation_triggered else "clinical_assessment"
        )

    urgency = record.last_urgency if record is not None else None
    if urgency is None and latest is not None:
        urgency = int(latest.urgency_level)

    specialty = record.recommended_specialty if record is not None else None
    if specialty is None and latest is not None:
        specialty = latest.recommended_specialty

    category = record.symptom_category if record is not None else None
    if category is None and latest is not None:
        category = latest.symptom_category

    doc_ids = list(record.last_retrieved_doc_ids) if record is not None else []
    if not doc_ids and latest is not None:
        doc_ids = _safe_str_list(latest.retrieved_doc_ids)

    latency = record.last_latency_ms if record is not None and record.last_latency_ms else None
    if latency is None and latest is not None and latest.latency_ms is not None:
        latency = float(latest.latency_ms)

    if record is not None:
        clarification_count = record.clarification_count
    else:
        clarification_count = max(len(audit_rows) - 1, 0)

    sources = []
    if record is not None:
        sources.append("session_store")
    if audit_rows:
        sources.append("audit_log")

    audit_records = [
        {
            "id": str(r.id),
            "created_at": _format_datetime(r.created_at),
            "scrubbed_input": r.scrubbed_input,
            "symptom_category": r.symptom_category,
            "urgency_level": int(r.urgency_level),
            "recommended_specialty": r.recommended_specialty,
            "retrieved_doc_ids": _safe_str_list(r.retrieved_doc_ids),
            "escalation_triggered": bool(r.escalation_triggered),
            "latency_ms": round(float(r.latency_ms), 2) if r.latency_ms is not None else None,
        }
        for r in audit_rows
    ]

    payload: dict[str, Any] = {
        "session_id": session_id,
        "trace_found": True,
        "trace_source": "+".join(sources),
        "clarification_count": clarification_count,
        "scrubbed_history": scrubbed_history,
        "route_taken": route_taken,
        "urgency_level": urgency,
        "recommended_specialty": specialty,
        "symptom_category": category,
        "red_flags_detected": list(record.last_red_flags_detected) if record is not None else [],
        "negated_red_flags": (
            list(record.cumulative_negated_red_flags) if record is not None else []
        ),
        "retrieved_doc_ids": doc_ids,
        "execution_latency_ms": round(float(latency), 2) if latency is not None else 0.0,
        "audit_log_records": audit_records,
    }

    # SLO-08: scrub every string, then verify; zero_phi_verified is computed after sanitization.
    payload = _scrub_trace_value(payload)
    payload["zero_phi_verified"] = not any(contains_pii(s) for s in _iter_trace_strings(payload))
    return payload


def _resolve_detected_red_flags(
    session_id: str,
    user_input: str,
    detected_red_flags: list[str] | None = None,
) -> list[str]:
    """Resolve non-empty Zero-PHI red-flag labels from graph state, session store, or rules."""
    if detected_red_flags:
        return [scrub_pii(str(f)) for f in detected_red_flags if str(f).strip()]
    record = session_store.get_session(session_id)
    if record is not None and record.last_red_flags_detected:
        return [scrub_pii(str(f)) for f in record.last_red_flags_detected if str(f).strip()]
    try:
        from app.safety.red_flags import evaluate_red_flags

        rf_eval = evaluate_red_flags(scrub_pii(user_input or ""))
        if rf_eval.matched_phrases_ar:
            return list(rf_eval.matched_phrases_ar)
    except Exception as exc:
        logger.warning("Red-flag extraction fallback triggered: %s", scrub_pii(str(exc)))
    return ["Emergency escalation triggered"]


def _publish_sse_escalation_if_needed(
    session_id: str,
    user_input: str,
    response: Any,
    escalation_id: str | None = None,
    detected_red_flags: list[str] | None = None,
) -> None:
    """Immediately broadcast a Zero-PHI SSE alert when a Level 4 emergency escalation occurs."""
    try:
        escalated = bool(getattr(response, "escalation_triggered", False))
        urg = getattr(response, "urgency_level", UrgencyLevel.AMBIGUOUS_SEE_DOCTOR)
        try:
            urg_int = int(urg)
        except (TypeError, ValueError):
            urg_int = int(UrgencyLevel.AMBIGUOUS_SEE_DOCTOR)

        if not escalated and urg_int != int(UrgencyLevel.EMERGENCY_ESCALATION):
            return

        scrubbed_input = scrub_pii(user_input or "")
        detected_flags = _resolve_detected_red_flags(
            session_id=session_id,
            user_input=user_input,
            detected_red_flags=detected_red_flags,
        )

        cat = getattr(response, "symptom_category", SymptomCategory.UNKNOWN)
        rec_spec = getattr(response, "recommended_specialty", None)

        payload_dict: dict[str, Any] = {
            "session_id": session_id,
            "symptom_category": cat.value if hasattr(cat, "value") else str(cat),
            "recommended_specialty": rec_spec,
            "detected_red_flags": detected_flags,
            "urgency_level": int(UrgencyLevel.EMERGENCY_ESCALATION),
            "status": "pending",
            "scrubbed_summary": scrubbed_input[:280] if scrubbed_input else None,
        }
        if escalation_id:
            payload_dict["id"] = escalation_id
            payload_dict["event_id"] = escalation_id

        escalation_broadcaster.publish_escalation(payload_dict)
    except Exception as exc:
        logger.warning("Zero-PHI SSE escalation broadcast skipped: %s", scrub_pii(str(exc)))


async def persist_audit_log(
    session_id: str,
    user_input: str,
    response: Any,
    latency_ms: float | None = None,
    detected_red_flags: list[str] | None = None,
    db_engine: Any | None = None,
    governorate: str | None = None,
) -> str | None:
    """Asynchronously persist audit log and human escalation, returning EscalationQueue ID if created."""
    try:
        from app.db.crud import (
            AuditLogCreate,
            create_session_factory,
            log_interaction,
        )

        engine = db_engine if db_engine is not None else getattr(app.state, "db_engine", None)
        if engine is None:
            return None

        session_factory = create_session_factory(engine)
        doc_ids = []
        if hasattr(response, "citations") and response.citations:
            doc_ids = [c.doc_id for c in response.citations]

        safe_sid = _normalize_audit_session_id(session_id)

        cat = getattr(response, "symptom_category", SymptomCategory.UNKNOWN)
        if isinstance(cat, str):
            try:
                cat = SymptomCategory(cat)
            except ValueError:
                cat = SymptomCategory.UNKNOWN

        urg = getattr(response, "urgency_level", UrgencyLevel.AMBIGUOUS_SEE_DOCTOR)
        if isinstance(urg, int) and not isinstance(urg, UrgencyLevel):
            try:
                urg = UrgencyLevel(urg)
            except ValueError:
                urg = UrgencyLevel.AMBIGUOUS_SEE_DOCTOR

        rec_spec = getattr(response, "recommended_specialty", None)
        rationale = getattr(response, "rationale_ar", None)
        escalated = bool(getattr(response, "escalation_triggered", False))
        scrubbed_user_input = scrub_pii(user_input or "") or "no_input"

        audit_data = AuditLogCreate(
            session_id=safe_sid,
            user_input=scrubbed_user_input,
            symptom_category=cat,
            urgency_level=urg,
            recommended_specialty=rec_spec,
            rationale=rationale,
            retrieved_doc_ids=doc_ids,
            tool_calls=[],
            escalation_triggered=escalated,
            latency_ms=round(float(latency_ms), 2) if latency_ms is not None else None,
        )

        detected_flags: list[str] = []
        if escalated or urg == UrgencyLevel.EMERGENCY_ESCALATION:
            detected_flags = _resolve_detected_red_flags(
                session_id=session_id,
                user_input=user_input,
                detected_red_flags=detected_red_flags,
            )

        async with session_factory() as session, session.begin():
            _, escalation_row = await log_interaction(
                session, audit_data, detected_red_flags=detected_flags
            )
            safe_governorate = normalize_governorate(governorate)
            if safe_governorate:
                from app.db.crud import increment_governorate_daily_activity

                await increment_governorate_daily_activity(
                    session, governorate=safe_governorate
                )
            return str(escalation_row.id) if escalation_row is not None else None
    except Exception as exc:
        logger.warning("Audit DB interaction logging skipped: %s", scrub_pii(str(exc)))
        return None


async def _load_disabled_hospital_ids(db_engine: Any | None) -> set[str] | None:
    """Load admin-disabled hospitals; None means the review state is unavailable."""
    if db_engine is None:
        logger.warning(
            "Hospital review overrides unavailable; returning source-directory results without overrides."
        )
        return None
    try:
        from app.db.crud import create_session_factory, list_disabled_hospital_ids

        async with create_session_factory(db_engine)() as session:
            return await list_disabled_hospital_ids(session)
    except SQLAlchemyError as exc:
        logger.warning(
            "Hospital review overrides unavailable; returning source-directory results without overrides: %s",
            type(exc).__name__,
        )
        return None


class ErrorLogItem(BaseModel):
    """One row of `GET /api/v1/admin/errors` (team data contract)."""

    id: int
    timestamp: str
    endpoint: str | None = None
    error_type: str
    message: str
    session_id: str | None = None
    source: str = "server"


def _format_utc_z(dt: Any) -> str:
    """ISO 8601 in UTC with a trailing `Z` (e.g. 2026-12-01T21:00:00Z)."""
    from datetime import UTC

    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _is_auth_path(path: str) -> bool:
    return path.rstrip("/").startswith(f"{settings.API_V1_PREFIX}/auth")


async def _record_model_error(
    engine: Any, exc: BaseException, endpoint: str, session_id: str | None
) -> None:
    """Record a triage/agent pipeline failure that was answered with a safe fallback (#13)."""
    from app.db.crud import record_error

    await record_error(
        engine,
        error_type=type(exc).__name__,
        message=str(exc) or type(exc).__name__,
        endpoint=endpoint,
        session_id=session_id,
        source="model",
    )


async def _record_gateway_error(request: Request, exc: BaseException) -> None:
    """Best-effort write to `error_logs` (#13); never raises and never blocks the fallback."""
    try:
        from app.db.crud import record_error

        session_id = None
        if _is_triage_path(request.url.path) or _is_voice_triage_path(request.url.path):
            session_id = _extract_session_id_safely(request)
        await record_error(
            getattr(request.app.state, "db_engine", None),
            error_type=type(exc).__name__,
            message=str(exc) or type(exc).__name__,
            endpoint=request.url.path,
            session_id=session_id,
            source="server",
        )
    except Exception:  # noqa: BLE001
        pass


class HealthResponse(BaseModel):
    """Health check response contract matching Walking-Skeleton specification."""

    status: str = Field(default="ok", description="Service health status.")
    service: str = Field(default=settings.APP_NAME, description="Application service name.")
    phase: str = Field(default=settings.PHASE, description="Deployment phase.")


def _is_summary_path(path: str) -> bool:
    """Check if the request path targets an AI Doctor Summary endpoint."""
    norm = path.rstrip("/")
    return (
        norm == f"{settings.API_V1_PREFIX}/triage/summary"
        or norm == f"{settings.API_V1_PREFIX}/doctor-summary"
        or norm == "/doctor-summary"
        or (norm.startswith(f"{settings.API_V1_PREFIX}/triage/") and norm.endswith("/summary"))
    )


def _is_triage_path(path: str) -> bool:
    """Check if the request path targets clinical text triage."""
    if _is_summary_path(path):
        return False
    return (
        path == "/triage"
        or path == f"{settings.API_V1_PREFIX}/triage"
        or path.startswith(f"{settings.API_V1_PREFIX}/triage/")
    )


async def _enforce_rate_limit(request: Request) -> None:
    """Enforce path-aware sliding-window rate limiting on auth and dashboard routes."""
    client_ip = extract_client_ip(request)
    allowed, retry_after = rate_limiter.is_allowed(client_ip, path=request.url.path)
    if not allowed:
        raise StarletteHTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )


def _is_voice_triage_path(path: str) -> bool:
    """Check if the request path targets clinical voice triage."""
    return (
        path == "/voice/triage"
        or path == f"{settings.API_V1_PREFIX}/voice/triage"
        or path.startswith(f"{settings.API_V1_PREFIX}/voice/triage/")
    )


def _is_voice_transcribe_path(path: str) -> bool:
    """Check if the request path targets voice STT transcription."""
    return path == "/voice/transcribe" or path == f"{settings.API_V1_PREFIX}/voice/transcribe"


def _is_voice_synthesize_path(path: str) -> bool:
    """Check if the request path targets voice TTS synthesis."""
    return path == "/voice/synthesize" or path == f"{settings.API_V1_PREFIX}/voice/synthesize"


def create_fallback_voice_triage_response(
    session_id: str = "fallback-session",
    rationale_ar: str | None = None,
    error_reason_ar: str | None = None,
) -> VoiceTriageResponse:
    """Construct a schema-valid Level 3 VoiceTriageResponse when voice processing fails."""
    if not rationale_ar or not rationale_ar.strip():
        rationale_ar = (
            "تعذر سماع أو تحويل التسجيل الصوتي إلى نص واضح. للحفاظ على سلامتك، "
            "يرجى كتابة الأعراض التي تشعر بها نصياً أو التوجه مباشرة لاستشارة طبيب مختص."
        )
    fallback_triage = create_fallback_triage_response(
        session_id=session_id,
        rationale_ar=rationale_ar,
    )
    fallback_transcription = TranscriptionResult(
        success=False,
        text="",
        provider="fallback_text",
        fallback_to_text=True,
        latency_ms=0.0,
        error_reason_ar=error_reason_ar or "تعذر معالجة التسجيل الصوتي؛ تم التحويل للإدخال النصي.",
    )
    fallback_synthesis = SynthesisResult(
        success=False,
        spoken_text_ar=ensure_spoken_disclaimer(
            fallback_triage.rationale_ar, include_disclaimer=True
        ),
        audio_base64=None,
        mime_type="audio/wav",
        provider=settings.TTS_PROVIDER,
        fallback_to_text=True,
        latency_ms=0.0,
        error_reason_ar=error_reason_ar or "يتم عرض التوجيهات الطبية نصياً.",
    )
    return VoiceTriageResponse(
        triage=fallback_triage,
        transcription=fallback_transcription,
        synthesis=fallback_synthesis,
    )


def _extract_session_id_safely(request: Request) -> str:
    """Safely extract session_id from cached request body without stream deadlocks."""
    try:
        raw = getattr(request, "_body", None)
        if raw:
            text = raw.decode("utf-8", errors="ignore")
            match = re.search(r'"session_id"\s*:\s*"([^"]+)"', text)
            if match:
                return match.group(1).strip()
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict) and parsed.get("session_id"):
                    return str(parsed["session_id"]).strip()
            except Exception:
                pass
    except Exception:
        pass
    return "fallback-session"


def create_app() -> FastAPI:
    """Create and configure the core FastAPI application instance."""
    configure_langsmith_tracing(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from app.agent.tools import log_gemini_startup_status

        configure_langsmith_tracing(settings)
        log_gemini_startup_status()
        if not (settings.SUPERVISOR_API_KEY or "").strip() and jwt_auth_configured():
            logger.info("SUPERVISOR_API_KEY is blank; supervisor routes require an admin JWT.")
        elif not (settings.SUPERVISOR_API_KEY or "").strip():
            logger.warning(
                "SECURITY WARNING: SUPERVISOR_API_KEY is unset or blank; supervisor dashboard "
                "endpoints are running fail-open without authentication."
            )
        if os.getenv("SKIP_QDRANT_AUTO_INGEST", "").lower() not in ("1", "true", "yes"):
            try:
                from app.rag.ingest import ingest_corpus
                from app.rag.vector_store import RAGSettings, create_qdrant_client

                rag_cfg = RAGSettings()
                q_client = create_qdrant_client(rag_cfg)
                try:
                    needs_ingest = not q_client.collection_exists(rag_cfg.collection_name)
                    if not needs_ingest:
                        info = q_client.get_collection(rag_cfg.collection_name)
                        needs_ingest = (info.points_count or 0) == 0
                    if needs_ingest:
                        indexed = ingest_corpus(q_client, rag_cfg)
                        logger.info(
                            "Auto-ingested %d medical guideline passages into Qdrant.", indexed
                        )
                finally:
                    q_client.close()
            except Exception as exc:
                logger.warning("Qdrant auto-ingest skipped on startup: %s", exc)
        injected = getattr(app.state, "db_engine", None) is not None
        if not injected:
            await ensure_db_engine(app.state)
        yield
        if not injected and getattr(app.state, "db_engine", None) is not None:
            try:
                await app.state.db_engine.dispose()
            except Exception:
                pass
            app.state.db_engine = None
        try:
            from app.rag.retriever import close_shared_retriever

            close_shared_retriever()
        except Exception:
            pass

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description="Clinical Pre-Care & Specialist Referral Triage Gateway for Egyptian Arabic Patients.",
        lifespan=lifespan,
    )

    # Attach shared rate limiter and SSE broadcaster to application state
    app.state.rate_limiter = rate_limiter
    app.state.escalation_broadcaster = escalation_broadcaster

    # CORS Middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Exception Handlers for SLO-07 (0% Unhandled Exceptions)
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Catch malformed payloads or schema validation errors and return safe fallbacks."""
        path = request.url.path
        if _is_summary_path(path):
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=_safe_empty_summary().model_dump(mode="json"),
            )
        if _is_triage_path(path):
            session_id = _extract_session_id_safely(request)
            fallback = create_fallback_triage_response(
                session_id=session_id,
                rationale_ar=(
                    "تعذر معالجة البيانات المدخلة لوجود خطأ في صياغة الطلب أو نقص في البيانات. "
                    "للحفاظ على سلامتك، يرجى التوجه للفحص الطبي المباشر لدى طبيب مختص."
                ),
            )
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fallback.model_dump(mode="json"),
            )
        if _is_voice_triage_path(path):
            session_id = _extract_session_id_safely(request)
            fb_voice = create_fallback_voice_triage_response(session_id=session_id)
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fb_voice.model_dump(mode="json"),
            )
        if _is_voice_transcribe_path(path):
            fb_stt = TranscriptionResult(
                success=False,
                text="",
                provider="fallback_text",
                fallback_to_text=True,
                latency_ms=0.0,
                error_reason_ar="بيانات الطلب الصوتي غير مكتملة؛ يرجى كتابة الأعراض نصياً.",
            )
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fb_stt.model_dump(mode="json"),
            )
        if _is_voice_synthesize_path(path):
            fb_tts = SynthesisResult(
                success=False,
                spoken_text_ar=DEFAULT_DISCLAIMER_AR,
                audio_base64=None,
                mime_type="audio/wav",
                provider=settings.TTS_PROVIDER,
                fallback_to_text=True,
                latency_ms=0.0,
                error_reason_ar="بيانات طلب النطق الصوتي غير صالحة؛ يتم عرض التنبيه الطبي نصياً.",
            )
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fb_tts.model_dump(mode="json"),
            )
        if _is_auth_path(path):
            # Never echo submitted values (passwords, emails) back in auth validation errors.
            safe_errors = [
                {
                    "loc": list(err.get("loc", [])),
                    "msg": err.get("msg", ""),
                    "type": err.get("type", ""),
                }
                for err in exc.errors()
            ]
            return JSONResponse(status_code=HTTP_422_STATUS, content={"detail": safe_errors})
        return JSONResponse(
            status_code=HTTP_422_STATUS,
            content={"detail": exc.errors()},
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Handle HTTP errors on triage and voice routes safely."""
        path = request.url.path
        if exc.status_code >= 500 and exc.status_code != status.HTTP_503_SERVICE_UNAVAILABLE:
            await _record_gateway_error(request, exc)
        if _is_triage_path(path):
            session_id = _extract_session_id_safely(request)
            if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                fallback = create_fallback_triage_response(
                    session_id=session_id,
                    rationale_ar=(
                        "تم تجاوز الحد الأقصى للطلبات المسموح بها (15 طلب في الدقيقة). "
                        "للحفاظ على سلامتك، يرجى التوجه للفحص الطبي المباشر أو الانتظار قبل المحاولة مرة أخرى."
                    ),
                )
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content=fallback.model_dump(mode="json"),
                    headers={"Retry-After": "60"},
                )
            if exc.status_code in (
                status.HTTP_400_BAD_REQUEST,
                HTTP_422_STATUS,
            ):
                fallback = create_fallback_triage_response(
                    session_id=session_id,
                    rationale_ar=(
                        "تعذر معالجة البيانات المدخلة لوجود خطأ في الطلب. "
                        "للحفاظ على سلامتك، يرجى التوجه للفحص الطبي المباشر لدى طبيب مختص."
                    ),
                )
                return JSONResponse(
                    status_code=status.HTTP_200_OK,
                    content=fallback.model_dump(mode="json"),
                )
        if _is_voice_triage_path(path) and exc.status_code in (
            status.HTTP_400_BAD_REQUEST,
            HTTP_422_STATUS,
        ):
            session_id = _extract_session_id_safely(request)
            fb_voice = create_fallback_voice_triage_response(session_id=session_id)
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fb_voice.model_dump(mode="json"),
            )
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Global catch-all exception handler enforcing SLO-07 safe fallback."""
        logger.error(
            "Unhandled gateway exception on %s: %s",
            scrub_pii(request.url.path),
            scrub_pii(str(exc)),
        )
        await _record_gateway_error(request, exc)
        path = request.url.path
        if _is_summary_path(path):
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=_safe_empty_summary().model_dump(mode="json"),
            )
        if _is_triage_path(path):
            session_id = _extract_session_id_safely(request)
            fallback = create_fallback_triage_response(
                session_id=session_id,
                rationale_ar=(
                    "حدث خطأ غير متوقع في النظام. للحفاظ على سلامتك، يرجى التوجه للفحص "
                    "الطبي المباشر لدى طبيب مختص أو أقرب مركز رعاية صحية فوراً."
                ),
            )
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fallback.model_dump(mode="json"),
            )
        if _is_voice_triage_path(path):
            session_id = _extract_session_id_safely(request)
            fb_voice = create_fallback_voice_triage_response(session_id=session_id)
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fb_voice.model_dump(mode="json"),
            )
        if _is_voice_transcribe_path(path):
            fb_stt = TranscriptionResult(
                success=False,
                text="",
                provider="fallback_text",
                fallback_to_text=True,
                latency_ms=0.0,
                error_reason_ar="حدث خطأ غير متوقع أثناء معالجة الصوت؛ يرجى كتابة الأعراض نصياً.",
            )
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fb_stt.model_dump(mode="json"),
            )
        if _is_voice_synthesize_path(path):
            fb_tts = SynthesisResult(
                success=False,
                spoken_text_ar=DEFAULT_DISCLAIMER_AR,
                audio_base64=None,
                mime_type="audio/wav",
                provider=settings.TTS_PROVIDER,
                fallback_to_text=True,
                latency_ms=0.0,
                error_reason_ar="حدث خطأ غير متوقع أثناء توليد الصوت؛ يتم عرض الإرشادات نصياً.",
            )
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fb_tts.model_dump(mode="json"),
            )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal Server Error"},
        )

    # Health Endpoints (Synchronous to avoid anyio portal overhead/deadlocks)
    @app.get(
        "/health",
        response_model=HealthResponse,
        summary="Service Health Check",
        tags=["System"],
    )
    def health_root() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service=settings.APP_NAME,
            phase=settings.PHASE,
        )

    # API v1 Router
    api_v1_router = APIRouter(prefix=settings.API_V1_PREFIX, tags=["Triage API v1"])

    @api_v1_router.get(
        "/health",
        response_model=HealthResponse,
        summary="API v1 Health Check",
    )
    def health_v1() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service=settings.APP_NAME,
            phase=settings.PHASE,
        )

    @api_v1_router.post(
        "/triage",
        response_model=TriageResponse,
        summary="Clinical Pre-Care Triage & Specialist Referral",
    )
    async def triage_endpoint(
        request: Request,
        payload: TriageRequest,
        background_tasks: BackgroundTasks,
    ) -> Any:
        client_ip = extract_client_ip(request)
        allowed, retry_after = rate_limiter.is_allowed(client_ip, path=request.url.path)

        sync_mode = getattr(app.state, "sync_audit", True)
        if (
            request.headers.get("X-Sync-Audit", "").lower() == "false"
            or request.query_params.get("sync_audit", "").lower() == "false"
        ):
            sync_mode = False
        elif (
            request.headers.get("X-Sync-Audit", "").lower() == "true"
            or request.query_params.get("sync_audit", "").lower() == "true"
        ):
            sync_mode = True

        async def _persist_then_publish(
            raw_text: str, resp_obj: Any, lat_ms: float | None = None
        ) -> None:
            escalation_id = await persist_audit_log(
                session_id=payload.session_id,
                user_input=raw_text,
                response=resp_obj,
                latency_ms=lat_ms,
                db_engine=getattr(app.state, "db_engine", None),
                governorate=(payload.patient_profile or {}).get("governorate"),
            )
            _publish_sse_escalation_if_needed(
                session_id=payload.session_id,
                user_input=raw_text,
                response=resp_obj,
                escalation_id=escalation_id,
            )

        async def _schedule_audit(resp_obj: Any, lat_ms: float | None = None) -> None:
            if sync_mode:
                await _persist_then_publish(payload.user_input, resp_obj, lat_ms)
            else:
                background_tasks.add_task(
                    _persist_then_publish,
                    payload.user_input,
                    resp_obj,
                    lat_ms,
                )

        if not allowed:
            fallback = create_fallback_triage_response(
                session_id=payload.session_id,
                rationale_ar=(
                    "تم تجاوز الحد الأقصى للطلبات المسموح بها (15 طلب في الدقيقة). "
                    "للحفاظ على سلامتك، يرجى التوجه للفحص الطبي المباشر لدى طبيب مختص أو الانتظار قبل المحاولة مرة أخرى."
                ),
            )
            await _schedule_audit(fallback)
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content=fallback.model_dump(mode="json"),
                headers={"Retry-After": str(retry_after)},
            )
        try:
            start_t = time.perf_counter()
            disabled_hospital_ids = await _load_disabled_hospital_ids(
                getattr(app.state, "db_engine", None)
            )
            response = await triage_service.process_triage(
                payload,
                disabled_hospital_ids=disabled_hospital_ids,
            )
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
            await _schedule_audit(response, elapsed_ms)
            return response
        except Exception as exc:
            logger.error("Internal triage exception: %s", scrub_pii(str(exc)))
            if sync_mode:
                await _record_model_error(
                    getattr(app.state, "db_engine", None), exc, request.url.path, payload.session_id
                )
            else:
                background_tasks.add_task(
                    _record_model_error,
                    getattr(app.state, "db_engine", None),
                    exc,
                    request.url.path,
                    payload.session_id,
                )
            fallback = triage_service.create_fallback_triage_response(
                session_id=payload.session_id,
                rationale_ar=(
                    "حدث خطأ غير متوقع أثناء معالجة الطلب. للحفاظ على سلامتك، "
                    "يرجى التوجه للفحص الطبي المباشر لدى طبيب مختص."
                ),
            )
            await _schedule_audit(fallback)
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content=fallback.model_dump(mode="json"),
            )

    # =======================================================================
    # Fault-Tolerant Bi-Directional Voice Endpoints (Step 1 Voice Module)
    # =======================================================================

    @api_v1_router.post(
        "/voice/transcribe",
        response_model=TranscriptionResult,
        summary="In-Memory Speech-to-Text Transcription with 2.5s Timeout & Graceful Fallback",
        tags=["Voice Triage"],
    )
    async def voice_transcribe_endpoint(
        request: Request,
        payload: VoiceTranscribeRequest,
    ) -> Any:
        client_ip = extract_client_ip(request)
        allowed, retry_after = rate_limiter.is_allowed(client_ip, path=request.url.path)
        if not allowed:
            fb_stt = TranscriptionResult(
                success=False,
                text="",
                provider="rate_limited",
                fallback_to_text=True,
                latency_ms=0.0,
                error_reason_ar=(
                    "تم تجاوز الحد الأقصى للطلبات المسموح بها (15 طلب في الدقيقة). "
                    "يرجى كتابة الأعراض نصياً أو الانتظار قبل المحاولة مرة أخرى."
                ),
            )
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content=fb_stt.model_dump(mode="json"),
                headers={"Retry-After": str(retry_after)},
            )

        audio_bytes = decode_audio_base64(payload.audio_base64)
        return await voice_adapter.transcribe_audio(
            audio_bytes=audio_bytes,
            filename=payload.filename,
            language=payload.language,
            fallback_text=payload.fallback_text,
        )

    @api_v1_router.post(
        "/voice/synthesize",
        response_model=SynthesisResult,
        summary="In-Memory Arabic Text-to-Speech Synthesis Guaranteeing Disclaimer Compliance",
        tags=["Voice Triage"],
    )
    async def voice_synthesize_endpoint(
        request: Request,
        payload: VoiceSynthesizeRequest,
    ) -> Any:
        client_ip = extract_client_ip(request)
        allowed, retry_after = rate_limiter.is_allowed(client_ip, path=request.url.path)
        if not allowed:
            fb_tts = SynthesisResult(
                success=False,
                spoken_text_ar=ensure_spoken_disclaimer(
                    payload.text, include_disclaimer=payload.include_disclaimer
                ),
                audio_base64=None,
                mime_type="audio/wav",
                provider=settings.TTS_PROVIDER,
                fallback_to_text=True,
                latency_ms=0.0,
                error_reason_ar="تم تجاوز الحد الأقصى للطلبات المسموح بها (15 طلب في الدقيقة).",
            )
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content=fb_tts.model_dump(mode="json"),
                headers={"Retry-After": str(retry_after)},
            )

        return await voice_adapter.synthesize_speech(
            text=payload.text,
            include_disclaimer=payload.include_disclaimer,
        )

    @api_v1_router.post(
        "/voice/triage",
        response_model=VoiceTriageResponse,
        summary="End-to-End Voice Triage (STT -> Triage Pipeline -> optional TTS)",
        tags=["Voice Triage"],
    )
    async def voice_triage_endpoint(
        request: Request,
        payload: VoiceTriageRequest,
        background_tasks: BackgroundTasks,
    ) -> Any:
        client_ip = extract_client_ip(request)
        allowed, retry_after = rate_limiter.is_allowed(client_ip, path=request.url.path)

        sync_mode = getattr(app.state, "sync_audit", True)
        if (
            request.headers.get("X-Sync-Audit", "").lower() == "false"
            or request.query_params.get("sync_audit", "").lower() == "false"
        ):
            sync_mode = False
        elif (
            request.headers.get("X-Sync-Audit", "").lower() == "true"
            or request.query_params.get("sync_audit", "").lower() == "true"
        ):
            sync_mode = True

        async def _persist_then_publish_voice(
            raw_input_text: str, resp_obj: Any, lat_ms: float | None = None
        ) -> None:
            escalation_id = await persist_audit_log(
                session_id=payload.session_id,
                user_input=raw_input_text,
                response=resp_obj,
                latency_ms=lat_ms,
                db_engine=getattr(app.state, "db_engine", None),
                governorate=(payload.patient_profile or {}).get("governorate"),
            )
            _publish_sse_escalation_if_needed(
                session_id=payload.session_id,
                user_input=raw_input_text,
                response=resp_obj,
                escalation_id=escalation_id,
            )

        async def _schedule_voice_audit(
            raw_input_text: str, resp_obj: Any, lat_ms: float | None = None
        ) -> None:
            if sync_mode:
                await _persist_then_publish_voice(raw_input_text, resp_obj, lat_ms)
            else:
                background_tasks.add_task(
                    _persist_then_publish_voice,
                    raw_input_text,
                    resp_obj,
                    lat_ms,
                )

        if not allowed:
            fb_voice = create_fallback_voice_triage_response(
                session_id=payload.session_id,
                rationale_ar=(
                    "تم تجاوز الحد الأقصى للطلبات المسموح بها (15 طلب في الدقيقة). "
                    "للحفاظ على سلامتك، يرجى التوجه للفحص الطبي المباشر لدى طبيب مختص أو الانتظار قبل المحاولة مرة أخرى."
                ),
                error_reason_ar="تم تجاوز الحد الأقصى للطلبات المسموح بها (15 طلب في الدقيقة).",
            )
            await _schedule_voice_audit("rate_limited_voice", fb_voice.triage)
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content=fb_voice.model_dump(mode="json"),
                headers={"Retry-After": str(retry_after)},
            )

        # Step A: Run STT transcription with strict 2.5s timeout
        audio_bytes = decode_audio_base64(payload.audio_base64)
        transcription = await voice_adapter.transcribe_audio(
            audio_bytes=audio_bytes,
            filename=payload.filename,
            language=payload.language,
            fallback_text=payload.fallback_text,
        )

        # Step B & Step C: Run clinical triage pipeline or construct safe Level 3 fallback
        start_t = time.perf_counter()
        transcribed_text = (transcription.text or "").strip()
        if transcribed_text and len(transcribed_text) >= 2:
            try:
                triage_req = TriageRequest(
                    session_id=payload.session_id,
                    user_input=transcribed_text[:1500],
                    input_mode="voice",
                    patient_profile=payload.patient_profile,
                )
                triage_response = await triage_service.process_triage(triage_req)
                elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
                await _schedule_voice_audit(transcribed_text, triage_response, elapsed_ms)
            except Exception as exc:
                logger.error("Voice triage pipeline exception: %s", scrub_pii(str(exc)))
                if sync_mode:
                    await _record_model_error(
                        getattr(app.state, "db_engine", None),
                        exc,
                        request.url.path,
                        payload.session_id,
                    )
                else:
                    background_tasks.add_task(
                        _record_model_error,
                        getattr(app.state, "db_engine", None),
                        exc,
                        request.url.path,
                        payload.session_id,
                    )
                triage_response = create_fallback_triage_response(
                    session_id=payload.session_id,
                    rationale_ar=(
                        "حدث خطأ غير متوقع أثناء معالجة الأعراض الصوتية. للحفاظ على سلامتك، "
                        "يرجى كتابة الأعراض نصياً أو التوجه للفحص الطبي المباشر لدى طبيب مختص."
                    ),
                )
                elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
                await _schedule_voice_audit(transcribed_text, triage_response, elapsed_ms)
        else:
            # Step C: STT failed/timed out and no fallback_text is available -> Level 3 safe fallback
            triage_response = create_fallback_triage_response(
                session_id=payload.session_id,
                rationale_ar=(
                    "تعذر سماع أو تحويل التسجيل الصوتي إلى نص واضح. للحفاظ على سلامتك، "
                    "يرجى كتابة الأعراض التي تشعر بها نصياً أو التوجه مباشرة لاستشارة طبيب مختص."
                ),
            )
            elapsed_ms = round((time.perf_counter() - start_t) * 1000.0, 2)
            await _schedule_voice_audit("voice_stt_fallback", triage_response, elapsed_ms)

        if payload.include_synthesis:
            synthesis = await voice_adapter.synthesize_speech(
                text=triage_response.rationale_ar,
                include_disclaimer=True,
            )
        else:
            synthesis = SynthesisResult(
                success=False,
                spoken_text_ar=ensure_spoken_disclaimer(
                    triage_response.rationale_ar,
                    include_disclaimer=True,
                ),
                audio_base64=None,
                mime_type="audio/wav",
                provider="on-demand",
                fallback_to_text=True,
                latency_ms=0.0,
                error_reason_ar="سيتم تجهيز الصوت عند طلب الاستماع.",
            )

        return VoiceTriageResponse(
            triage=triage_response,
            transcription=transcription,
            synthesis=synthesis,
        )

    @api_v1_router.get(
        "/escalations/stream",
        summary="Real-Time Zero-PHI Server-Sent Events (SSE) Emergency Escalation Stream",
        tags=["Supervisor Dashboard"],
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def stream_escalations(
        request: Request,
        replay_recent: bool = Query(default=True),
        max_events: int | None = Query(default=None, ge=1, le=100),
        once: bool = Query(default=False),
        heartbeat_interval: float = Query(default=15.0, ge=0.1, le=60.0),
    ) -> StreamingResponse:
        last_event_id = request.headers.get("last-event-id")
        return StreamingResponse(
            escalation_broadcaster.stream_events(
                replay_recent=replay_recent,
                max_events=max_events,
                once=once,
                heartbeat_interval=heartbeat_interval,
                last_event_id=last_event_id,
                is_disconnected=request.is_disconnected,
            ),
            media_type="text/event-stream",
            headers=dict(SSE_STREAM_HEADERS),
        )

    @api_v1_router.get(
        "/escalations",
        response_model=EscalationListResponse,
        summary="List Zero-PHI Escalations for Supervisor Dashboard",
        tags=["Supervisor Dashboard"],
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def get_escalations(
        status_filter: str | None = Query(default=None, alias="status"),
        limit: int = Query(default=50, ge=1, le=500),
        start_date: date | None = Query(default=None),
        end_date: date | None = Query(default=None),
        urgency_level: int | None = Query(default=None, ge=1, le=4),
    ) -> EscalationListResponse:
        if start_date and end_date and end_date < start_date:
            raise StarletteHTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="end_date must be on or after start_date",
            )
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            return EscalationListResponse(items=[], count=0)
        try:
            from app.db.crud import create_session_factory, list_escalations

            norm_status = status_filter.strip().lower() if status_filter else None
            if norm_status in ("all", ""):
                norm_status = None
            start_at = (
                datetime.combine(start_date, datetime_time.min, UTC) if start_date else None
            )
            end_at = (
                datetime.combine(end_date, datetime_time.max, UTC) if end_date else None
            )

            session_factory = create_session_factory(engine)
            async with session_factory() as session:
                records = await list_escalations(
                    session,
                    status=norm_status,
                    limit=limit,
                    start_at=start_at,
                    end_at=end_at,
                    urgency_level=urgency_level,
                )
                items = [
                    EscalationItem(
                        id=str(r.id),
                        audit_log_id=str(r.audit_log_id),
                        session_id=r.session_id,
                        created_at=_format_datetime(r.created_at) or "",
                        symptom_category=r.symptom_category,
                        urgency_level=r.audit_log.urgency_level,
                        detected_red_flags=_safe_str_list(r.detected_red_flags),
                        scrubbed_summary=r.scrubbed_summary,
                        status=r.status,
                        acknowledged_at=_format_datetime(r.acknowledged_at),
                        resolved_at=_format_datetime(r.resolved_at),
                    )
                    for r in records
                ]
                return EscalationListResponse(items=items, count=len(items))
        except Exception as exc:
            logger.warning("Fail-safe: error fetching escalations: %s", exc)
            return EscalationListResponse(items=[], count=0)

    @api_v1_router.patch(
        "/escalations/{escalation_id}",
        response_model=EscalationItem,
        summary="Acknowledge or Resolve Escalation Alert",
        tags=["Supervisor Dashboard"],
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def patch_escalation(
        escalation_id: str,
        payload: EscalationUpdateRequest,
    ) -> Any:
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Audit database is currently unavailable",
            )
        import uuid

        from app.db.crud import (
            acknowledge_escalation,
            create_session_factory,
            resolve_escalation,
        )

        try:
            target_uuid = uuid.UUID(str(escalation_id).strip())
        except ValueError:
            raise StarletteHTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Escalation {escalation_id} not found",
            )

        try:
            session_factory = create_session_factory(engine)
            async with session_factory() as session, session.begin():
                if payload.status == "acknowledged":
                    updated = await acknowledge_escalation(session, target_uuid)
                elif payload.status == "resolved":
                    updated = await resolve_escalation(session, target_uuid)
                else:
                    raise StarletteHTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Invalid status transition",
                    )

                item = EscalationItem(
                    id=str(updated.id),
                    audit_log_id=str(updated.audit_log_id),
                    session_id=updated.session_id,
                    created_at=_format_datetime(updated.created_at) or "",
                    symptom_category=updated.symptom_category,
                    urgency_level=updated.audit_log.urgency_level,
                    detected_red_flags=_safe_str_list(updated.detected_red_flags),
                    scrubbed_summary=updated.scrubbed_summary,
                    status=updated.status,
                    acknowledged_at=_format_datetime(updated.acknowledged_at),
                    resolved_at=_format_datetime(updated.resolved_at),
                )
                escalation_broadcaster.publish_escalation_update(
                    {
                        "id": item.id,
                        "session_id": item.session_id,
                        "status": item.status,
                        "acknowledged_at": item.acknowledged_at,
                        "resolved_at": item.resolved_at,
                        "symptom_category": item.symptom_category,
                    }
                )
                return item
        except LookupError:
            raise StarletteHTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Escalation {escalation_id} not found",
            )
        except ValueError as val_err:
            raise StarletteHTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=str(val_err),
            )
        except StarletteHTTPException:
            raise
        except SQLAlchemyError as db_err:
            logger.error(
                "DB operational error updating escalation %s: %s",
                escalation_id,
                scrub_pii(str(db_err)),
            )
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Audit database is currently unavailable",
            )
        except Exception as exc:
            logger.error("Error updating escalation %s: %s", escalation_id, scrub_pii(str(exc)))
            raise StarletteHTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to update escalation status.",
            )

    @api_v1_router.get(
        "/audit-logs",
        response_model=AuditLogsResponse,
        summary="List Zero-PHI Anonymized Interaction Audit Logs",
        tags=["Supervisor Dashboard"],
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def get_audit_logs(
        limit: int = Query(default=50, ge=1, le=500),
        escalated_only: bool = Query(default=False),
    ) -> AuditLogsResponse:
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            return AuditLogsResponse(items=[], total_count=0, escalated_count=0, avg_latency_ms=0.0)
        try:
            from app.db.crud import create_session_factory, list_audit_logs
            from app.services.triage_service import get_default_citation

            session_factory = create_session_factory(engine)
            async with session_factory() as session:
                records, total_cnt, esc_cnt, avg_lat = await list_audit_logs(
                    session, limit=limit, escalated_only=escalated_only
                )
                items = []
                for r in records:
                    doc_ids = _safe_str_list(r.retrieved_doc_ids)
                    doc_refs = [
                        AuditDocReference(
                            doc_id=did,
                            url=cit.url,
                            title=cit.title,
                            source=cit.source,
                        )
                        for did in doc_ids
                        for cit in (get_default_citation(did),)
                    ]
                    items.append(
                        AuditLogItem(
                            id=str(r.id),
                            session_id=r.session_id,
                            created_at=_format_datetime(r.created_at) or "",
                            scrubbed_input=r.scrubbed_input,
                            symptom_category=r.symptom_category,
                            urgency_level=r.urgency_level,
                            recommended_specialty=r.recommended_specialty,
                            retrieved_doc_ids=doc_ids,
                            retrieved_docs=doc_refs,
                            escalation_triggered=r.escalation_triggered,
                            latency_ms=round(float(r.latency_ms), 2)
                            if r.latency_ms is not None
                            else None,
                        )
                    )
                return AuditLogsResponse(
                    items=items,
                    total_count=total_cnt,
                    escalated_count=esc_cnt,
                    avg_latency_ms=avg_lat,
                )
        except Exception as exc:
            logger.warning("Fail-safe: error fetching audit logs: %s", exc)
            return AuditLogsResponse(items=[], total_count=0, escalated_count=0, avg_latency_ms=0.0)

    @api_v1_router.get(
        "/traceability/{session_id}",
        summary="NFR-04 Zero-PHI Clinical Decision Traceability (LangGraph route -> doc_ids)",
        tags=["Supervisor Dashboard"],
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def get_traceability(session_id: str) -> JSONResponse:
        record = session_store.get_session(session_id)

        audit_rows: list[Any] = []
        engine = getattr(app.state, "db_engine", None)
        if engine is not None:
            try:
                from app.db.crud import create_session_factory, list_audit_logs_for_session

                session_factory = create_session_factory(engine)
                async with session_factory() as db_session:
                    audit_rows = await list_audit_logs_for_session(
                        db_session, _normalize_audit_session_id(session_id)
                    )
            except Exception as exc:
                logger.warning("Traceability DB lookup degraded to session_store: %s", exc)
                audit_rows = []

        if record is None and not audit_rows:
            return JSONResponse(
                status_code=status.HTTP_404_NOT_FOUND,
                content={
                    "detail": "No traceability record found for session_id",
                    "session_id": _scrub_trace_value(session_id),
                    "trace_found": False,
                },
            )

        try:
            payload = _build_traceability_payload(session_id, record, audit_rows)
        except Exception as exc:
            logger.warning("Traceability payload build degraded to session_store only: %s", exc)
            payload = _build_traceability_payload(session_id, record, [])
        return JSONResponse(status_code=status.HTTP_200_OK, content=payload)

    @api_v1_router.get(
        "/admin/errors",
        response_model=list[ErrorLogItem],
        summary="Server and model errors (admin JWT only)",
        tags=["Admin"],
        dependencies=[Depends(_enforce_rate_limit)],
    )
    async def get_admin_errors(
        limit: int = Query(default=100, ge=1, le=500),
        source: str | None = Query(default=None, max_length=32),
        _admin: Any = Depends(require_admin),
    ) -> list[ErrorLogItem]:
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            return []
        from app.db.crud import create_session_factory, list_error_logs

        try:
            async with create_session_factory(engine)() as session:
                rows = await list_error_logs(session, limit=limit, source=source)
        except SQLAlchemyError as exc:
            logger.warning("Fail-safe: error fetching error logs: %s", type(exc).__name__)
            return []
        return [
            ErrorLogItem(
                id=row.id,
                timestamp=_format_utc_z(row.timestamp),
                endpoint=row.endpoint,
                error_type=row.error_type,
                message=row.message,
                session_id=row.session_id,
                source=row.source,
            )
            for row in rows
        ]

    @api_v1_router.get(
        "/admin/analytics",
        response_model=AdminAnalyticsResponse,
        summary="Aggregated admin assessment metrics",
        tags=["Admin"],
        dependencies=[Depends(_enforce_rate_limit)],
    )
    async def get_admin_analytics(
        start_date: date | None = Query(default=None),
        end_date: date | None = Query(default=None),
        _admin: Any = Depends(require_admin),
    ) -> AdminAnalyticsResponse:
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Analytics database is currently unavailable",
            )
        effective_end = end_date or datetime.now(UTC).date()
        effective_start = start_date or (effective_end - timedelta(days=29))
        if effective_end < effective_start:
            raise StarletteHTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="end_date must be on or after start_date",
            )
        start_at = datetime.combine(effective_start, datetime_time.min, UTC)
        end_at = datetime.combine(effective_end, datetime_time.max, UTC)
        from app.db.crud import (
            create_session_factory,
            get_triage_dashboard_metrics,
            list_governorate_activity,
        )

        try:
            async with create_session_factory(engine)() as session:
                metrics = await get_triage_dashboard_metrics(
                    session,
                    start_at=start_at,
                    end_at=end_at,
                )
                regions = await list_governorate_activity(
                    session,
                    start_day=effective_start,
                    end_day=effective_end,
                    limit=5,
                )
        except SQLAlchemyError as exc:
            logger.warning("Admin analytics query failed: %s", type(exc).__name__)
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Analytics database is currently unavailable",
            ) from exc
        return AdminAnalyticsResponse(
            **metrics,
            active_governorates=[
                {"governorate": governorate, "count": count}
                for governorate, count in regions
            ],
        )

    @api_v1_router.get(
        "/admin/hospitals",
        summary="List hospitals and admin review status",
        tags=["Admin"],
        dependencies=[Depends(_enforce_rate_limit)],
    )
    async def get_admin_hospitals(
        query: str = Query(default="", max_length=120),
        status_filter: str = Query(default="all", alias="status"),
        _admin: Any = Depends(require_admin),
    ) -> dict[str, Any]:
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Hospital review database is unavailable",
            )
        normalized_status = status_filter.strip().lower()
        if normalized_status not in {"all", "active", "inactive"}:
            raise StarletteHTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="status must be all, active, or inactive",
            )
        from app.db.crud import create_session_factory, list_hospital_review_overrides
        from app.services.hospitals import load_egypt_hospitals

        try:
            async with create_session_factory(engine)() as session:
                overrides = await list_hospital_review_overrides(session)
        except SQLAlchemyError as exc:
            logger.warning("Hospital review status query failed: %s", type(exc).__name__)
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Hospital review database is unavailable",
            ) from exc
        search = query.strip().casefold()
        items: list[AdminHospitalItem] = []
        for hospital in load_egypt_hospitals():
            hospital_id = str(hospital.get("id", ""))
            if not hospital_id:
                continue
            override = overrides.get(hospital_id)
            is_active = override.is_active if override is not None else True
            if normalized_status == "active" and not is_active:
                continue
            if normalized_status == "inactive" and is_active:
                continue
            if search and not any(
                search in str(hospital.get(field) or "").casefold()
                for field in ("id", "name_ar", "name_en", "governorate_ar")
            ):
                continue
            items.append(
                AdminHospitalItem(
                    id=hospital_id,
                    name_ar=str(hospital.get("name_ar") or "اسم غير متاح"),
                    name_en=hospital.get("name_en"),
                    governorate_ar=hospital.get("governorate_ar"),
                    address_ar=hospital.get("address_ar"),
                    source_url=hospital.get("source_url"),
                    is_active=is_active,
                    review_note=override.review_note if override else None,
                    updated_at=override.updated_at if override else None,
                )
            )
        items.sort(key=lambda item: (item.governorate_ar or "", item.name_ar))
        return {"items": items, "count": len(items)}

    @api_v1_router.get(
        "/admin/users",
        summary="List registered users and their roles",
        tags=["Admin"],
        dependencies=[Depends(_enforce_rate_limit)],
    )
    async def get_admin_users(
        _admin: Any = Depends(require_admin),
    ) -> dict[str, Any]:
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database is unavailable",
            )
        from app.db.crud import create_session_factory, list_users

        try:
            async with create_session_factory(engine)() as session:
                users = await list_users(session)
        except SQLAlchemyError as exc:
            logger.warning("Admin user list query failed: %s", type(exc).__name__)
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database is unavailable",
            ) from exc
        items = [
            AdminUserItem(
                id=user.id,
                name=user.name,
                email=user.email,
                role=user.role,  # type: ignore[arg-type]
                is_active=user.is_active,
                created_at=user.created_at,
            )
            for user in users
        ]
        return {"items": items, "count": len(items)}

    @api_v1_router.patch(
        "/admin/users/{user_id}/role",
        response_model=AdminUserItem,
        summary="Promote or demote a user's role",
        tags=["Admin"],
        dependencies=[Depends(_enforce_rate_limit)],
    )
    async def patch_admin_user_role(
        user_id: int,
        payload: AdminUserRoleUpdate,
        admin: Any = Depends(require_admin),
    ) -> AdminUserItem:
        if user_id == admin.id and payload.role != "admin":
            raise StarletteHTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="لا يمكنك إزالة صلاحية المشرف عن حسابك الحالي.",
            )
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database is unavailable",
            )
        from app.db.crud import create_session_factory, get_user_by_id

        try:
            async with create_session_factory(engine)() as session, session.begin():
                target_user = await get_user_by_id(session, user_id)
                if target_user is None:
                    raise StarletteHTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="User not found",
                    )
                target_user.role = payload.role
                await session.flush()
                return AdminUserItem(
                    id=target_user.id,
                    name=target_user.name,
                    email=target_user.email,
                    role=target_user.role,  # type: ignore[arg-type]
                    is_active=target_user.is_active,
                    created_at=target_user.created_at,
                )
        except SQLAlchemyError as exc:
            logger.warning("Admin user role update failed: %s", type(exc).__name__)
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Account database is unavailable",
            ) from exc

    @api_v1_router.patch(
        "/admin/hospitals/{hospital_id}",
        response_model=AdminHospitalItem,
        summary="Enable or disable a hospital recommendation",
        tags=["Admin"],
        dependencies=[Depends(_enforce_rate_limit)],
    )
    async def patch_admin_hospital(
        hospital_id: str,
        payload: HospitalReviewUpdate,
        admin: Any = Depends(require_admin),
    ) -> AdminHospitalItem:
        from app.db.crud import create_session_factory, set_hospital_review_status
        from app.services.hospitals import load_egypt_hospitals

        hospital = next(
            (
                item
                for item in load_egypt_hospitals()
                if str(item.get("id")) == hospital_id
            ),
            None,
        )
        if hospital is None:
            raise StarletteHTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Hospital record not found",
            )
        engine = getattr(app.state, "db_engine", None)
        if engine is None:
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Hospital review database is unavailable",
            )
        note = payload.review_note.strip() if payload.review_note else None
        try:
            async with create_session_factory(engine)() as session, session.begin():
                override = await set_hospital_review_status(
                    session,
                    hospital_id=hospital_id,
                    is_active=payload.is_active,
                    review_note=note or None,
                    admin_user_id=admin.id,
                )
        except SQLAlchemyError as exc:
            logger.warning("Hospital review update failed: %s", type(exc).__name__)
            raise StarletteHTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Hospital review database is unavailable",
            ) from exc
        return AdminHospitalItem(
            id=hospital_id,
            name_ar=str(hospital.get("name_ar") or "اسم غير متاح"),
            name_en=hospital.get("name_en"),
            governorate_ar=hospital.get("governorate_ar"),
            address_ar=hospital.get("address_ar"),
            source_url=hospital.get("source_url"),
            is_active=override.is_active,
            review_note=override.review_note,
            updated_at=override.updated_at,
        )

    @api_v1_router.post(
        "/hospitals/nearest",
        summary="Return the nearest Egyptian hospitals for ephemeral GPS coordinates (Zero-PHI POST body)",
        tags=["Hospitals"],
        dependencies=[Depends(_enforce_rate_limit)],
    )
    async def nearest_hospitals_endpoint(
        payload: NearestHospitalsRequest,
    ) -> dict[str, Any]:
        from app.services.hospitals import find_nearest_hospitals_tool

        disabled_hospital_ids = await _load_disabled_hospital_ids(
            getattr(app.state, "db_engine", None)
        )
        items = find_nearest_hospitals_tool(
            payload.latitude,
            payload.longitude,
            urgency_level=payload.urgency_level,
            specialty_hint=payload.specialty_hint,
            limit=payload.limit,
            disabled_hospital_ids=disabled_hospital_ids,
        )
        return {
            "count": len(items),
            "hospitals": [item.model_dump(mode="json") for item in items],
            "hospital_review_status": (
                "available" if disabled_hospital_ids is not None else "unavailable"
            ),
        }

    # Authentication: /api/v1/auth/signup, /api/v1/auth/login, /api/v1/auth/me
    api_v1_router.include_router(auth_router, dependencies=[Depends(_enforce_rate_limit)])

    class SendTriageSummaryEmailRequest(BaseModel):
        """Authenticated request to email a triage/guidance report to the user."""

        model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

        triage: TriageResponse
        follow_up_note: str | None = Field(default=None, max_length=500)
        follow_up_remind_at: str | None = Field(default=None, max_length=64)

    class SendTriageSummaryEmailResponse(BaseModel):
        success: bool
        message: str

    @api_v1_router.post(
        "/consultations/send-summary-email",
        response_model=SendTriageSummaryEmailResponse,
        summary="Email a copy of the preliminary triage report and optional follow-up reminder",
        dependencies=[Depends(_enforce_rate_limit)],
    )
    async def send_triage_summary_email_endpoint(
        request: Request,
        user: User = Depends(get_current_user),
    ) -> SendTriageSummaryEmailResponse:
        try:
            raw = await request.json()
        except Exception:  # noqa: BLE001
            raw = {}
        body = SendTriageSummaryEmailRequest.model_validate(raw)
        if not user.is_verified:
            raise StarletteHTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="يجب تأكيد بريدك الإلكتروني أولاً.",
            )
        follow_up: dict[str, object] | None = None
        if body.follow_up_note or body.follow_up_remind_at:
            follow_up = {
                "note": body.follow_up_note,
                "remind_at": body.follow_up_remind_at,
            }
        subject, text_body, html_body = email_service.build_triage_summary_email(
            body.triage.model_dump(mode="json"), follow_up
        )
        email_service.send_email(user.email, subject, text_body, html_body)
        return SendTriageSummaryEmailResponse(
            success=True,
            message="تم إرسال نسخة من التقرير إلى بريدك الإلكتروني.",
        )

    # Mount API v1 router and AI Doctor Summary router
    app.include_router(api_v1_router)
    app.include_router(summary_router)

    @app.get(
        "/traceability/{session_id}",
        include_in_schema=False,
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def traceability_alias(session_id: str) -> JSONResponse:
        return await get_traceability(session_id=session_id)

    # Optional alias: POST /triage -> delegates to triage_endpoint
    @app.post(
        "/triage",
        response_model=TriageResponse,
        include_in_schema=False,
    )
    async def triage_alias(
        request: Request,
        payload: TriageRequest,
        background_tasks: BackgroundTasks,
    ) -> Any:
        return await triage_endpoint(
            request=request, payload=payload, background_tasks=background_tasks
        )

    # Root alias paths for Voice Endpoints
    @app.post(
        "/voice/transcribe",
        response_model=TranscriptionResult,
        include_in_schema=False,
    )
    async def voice_transcribe_alias(
        request: Request,
        payload: VoiceTranscribeRequest,
    ) -> Any:
        return await voice_transcribe_endpoint(request=request, payload=payload)

    @app.post(
        "/voice/synthesize",
        response_model=SynthesisResult,
        include_in_schema=False,
    )
    async def voice_synthesize_alias(
        request: Request,
        payload: VoiceSynthesizeRequest,
    ) -> Any:
        return await voice_synthesize_endpoint(request=request, payload=payload)

    @app.post(
        "/voice/triage",
        response_model=VoiceTriageResponse,
        include_in_schema=False,
    )
    async def voice_triage_alias(
        request: Request,
        payload: VoiceTriageRequest,
        background_tasks: BackgroundTasks,
    ) -> Any:
        return await voice_triage_endpoint(
            request=request, payload=payload, background_tasks=background_tasks
        )

    # Root alias paths for Supervisor Dashboard & Audit API
    @app.get(
        "/escalations/stream",
        include_in_schema=False,
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def stream_escalations_alias(
        request: Request,
        replay_recent: bool = Query(default=True),
        max_events: int | None = Query(default=None, ge=1, le=100),
        once: bool = Query(default=False),
        heartbeat_interval: float = Query(default=15.0, ge=0.1, le=60.0),
    ) -> StreamingResponse:
        return await stream_escalations(
            request=request,
            replay_recent=replay_recent,
            max_events=max_events,
            once=once,
            heartbeat_interval=heartbeat_interval,
        )

    @app.get(
        "/escalations",
        response_model=EscalationListResponse,
        include_in_schema=False,
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def escalations_alias(
        status: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
        start_date: date | None = Query(default=None),
        end_date: date | None = Query(default=None),
        urgency_level: int | None = Query(default=None, ge=1, le=4),
    ) -> EscalationListResponse:
        return await get_escalations(
            status_filter=status,
            limit=limit,
            start_date=start_date,
            end_date=end_date,
            urgency_level=urgency_level,
        )

    @app.patch(
        "/escalations/{escalation_id}",
        response_model=EscalationItem,
        include_in_schema=False,
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def patch_escalation_alias(
        escalation_id: str,
        payload: EscalationUpdateRequest,
    ) -> Any:
        return await patch_escalation(escalation_id=escalation_id, payload=payload)

    @app.get(
        "/audit-logs",
        response_model=AuditLogsResponse,
        include_in_schema=False,
        dependencies=[Depends(_enforce_rate_limit), Depends(require_supervisor_key)],
    )
    async def audit_logs_alias(
        limit: int = Query(default=50, ge=1, le=500),
        escalated_only: bool = Query(default=False),
    ) -> AuditLogsResponse:
        return await get_audit_logs(limit=limit, escalated_only=escalated_only)

    return app


app = create_app()
