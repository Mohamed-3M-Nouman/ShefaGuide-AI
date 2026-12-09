"""Real-time Zero-PHI Server-Sent Events (SSE) broadcaster for emergency escalations.

Provides an in-memory, async-safe broadcaster (`EscalationBroadcaster`) that:
1. Scrubs all string fields via `scrub_pii()` and verifies `contains_pii()` is False (SLO-08).
2. Buffers recent Level 4 escalation alerts in a bounded `collections.deque(maxlen=50)`.
3. Pushes real-time SSE frames to connected supervisor dashboard subscribers (`GET /api/v1/escalations/stream`).
4. Supports deterministic bounded streaming (`once=True`, `max_events`, `heartbeat_interval`)
   so both browser `EventSource` clients and synchronous `TestClient` tests complete without deadlocks.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from app.safety.pii_scrubber import REDACTED_TOKEN, contains_pii, scrub_pii
from app.schemas.triage import SymptomCategory, UrgencyLevel

__all__ = [
    "EscalationBroadcaster",
    "escalation_broadcaster",
    "format_sse_event",
]


def _sanitize_text(value: Any) -> str:
    """Scrub PII from any string value and guarantee 0% PHI leakage."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    scrubbed = scrub_pii(raw)
    if contains_pii(scrubbed):
        return REDACTED_TOKEN
    return scrubbed


def _sanitize_session_id(session_id: Any) -> str:
    """Ensure session_id is an opaque, non-identifying token."""
    raw = str(session_id or "session_fallback").strip()
    if contains_pii(raw):
        return "session_redacted"
    cleaned = re.sub(r"[^A-Za-z0-9_\-]", "_", raw)
    if not cleaned:
        return "session_fallback"
    return cleaned[:64]


def format_sse_event(event_name: str, data: dict[str, Any], event_id: str | None = None) -> str:
    """Format an SSE frame (`[id: <id>\\n]event: <name>\\ndata: <json>\\n\\n`)."""
    serialized = json.dumps(data, ensure_ascii=False)
    frame_id = event_id or (
        str(data["event_id"]) if event_name != "connected" and data.get("event_id") else None
    )
    if frame_id:
        return f"id: {frame_id}\nevent: {event_name}\ndata: {serialized}\n\n"
    return f"event: {event_name}\ndata: {serialized}\n\n"


class EscalationBroadcaster:
    """Thread/async-safe Zero-PHI SSE broadcaster for Level 4 emergency escalations."""

    def __init__(self, maxlen: int = 50) -> None:
        self._maxlen = maxlen
        self._recent: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()
        self._subscriber_loops: dict[
            asyncio.Queue[tuple[str, dict[str, Any]]], asyncio.AbstractEventLoop | None
        ] = {}

    @property
    def recent_events(self) -> list[dict[str, Any]]:
        """Return a snapshot list of buffered Zero-PHI escalation events."""
        return list(self._recent)

    def reset(self) -> None:
        """Clear buffered events and active subscribers (used in test isolation)."""
        self._recent.clear()
        self._subscribers.clear()
        self._subscriber_loops.clear()

    def _enqueue_for_subscribers(self, event_name: str, payload: dict[str, Any]) -> None:
        """Push an event to all subscribers safely across event loops/threads."""
        item = (event_name, payload)

        def _push(q: asyncio.Queue[tuple[str, dict[str, Any]]]) -> None:
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                try:
                    q.put_nowait(item)
                except asyncio.QueueFull:
                    pass

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        stale_queues: list[asyncio.Queue[tuple[str, dict[str, Any]]]] = []
        for queue in list(self._subscribers):
            sub_loop = self._subscriber_loops.get(queue)
            try:
                if (
                    sub_loop is not None
                    and not sub_loop.is_closed()
                    and sub_loop is not running_loop
                ):
                    sub_loop.call_soon_threadsafe(_push, queue)
                else:
                    _push(queue)
            except Exception:
                stale_queues.append(queue)

        for stale in stale_queues:
            self._subscribers.discard(stale)
            self._subscriber_loops.pop(stale, None)

    def publish_escalation(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Scrub, store, and broadcast a Level 4 emergency escalation payload."""
        raw_cat = payload.get("symptom_category", SymptomCategory.UNKNOWN.value)
        if hasattr(raw_cat, "value"):
            cat_str = str(raw_cat.value)
        else:
            cat_str = _sanitize_text(raw_cat) or SymptomCategory.UNKNOWN.value

        raw_flags = payload.get("detected_red_flags") or []
        if isinstance(raw_flags, (list, tuple, set)):
            scrubbed_flags = [_sanitize_text(f) for f in raw_flags if str(f).strip()]
        else:
            scrubbed_flags = [_sanitize_text(raw_flags)] if str(raw_flags).strip() else []
        if not scrubbed_flags:
            scrubbed_flags = ["Emergency escalation triggered"]

        raw_urg = payload.get("urgency_level", int(UrgencyLevel.EMERGENCY_ESCALATION))
        try:
            urg_int = int(raw_urg)
        except (TypeError, ValueError):
            urg_int = int(UrgencyLevel.EMERGENCY_ESCALATION)

        db_id = str(payload["id"]) if payload.get("id") else None
        event_id = str(payload.get("event_id") or db_id or uuid.uuid4())

        event: dict[str, Any] = {
            "event_id": event_id,
            "session_id": _sanitize_session_id(payload.get("session_id")),
            "timestamp": str(payload.get("timestamp") or datetime.now(UTC).isoformat()),
            "symptom_category": cat_str,
            "recommended_specialty": _sanitize_text(
                payload.get("recommended_specialty") or "طوارئ المستشفى فوراً / اتصال بالإسعاف (123)"
            ),
            "detected_red_flags": scrubbed_flags,
            "urgency_level": urg_int,
            "status": _sanitize_text(payload.get("status") or "pending") or "pending",
        }
        if db_id:
            event["id"] = db_id

        if payload.get("scrubbed_summary") is not None:
            event["scrubbed_summary"] = _sanitize_text(payload.get("scrubbed_summary"))

        self._recent.append(event)
        self._enqueue_for_subscribers("escalation", event)
        return event

    def publish_escalation_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Broadcast an escalation status transition (`acknowledged`/`resolved`) and sync `_recent`."""
        target_id = str(payload.get("id") or payload.get("event_id") or "").strip()
        new_status = _sanitize_text(payload.get("status") or "pending") or "pending"
        ack_at = payload.get("acknowledged_at")
        res_at = payload.get("resolved_at")

        if target_id:
            for item in self._recent:
                if item.get("id") == target_id or item.get("event_id") == target_id:
                    item["status"] = new_status
                    if ack_at is not None:
                        item["acknowledged_at"] = ack_at
                    if res_at is not None:
                        item["resolved_at"] = res_at

        update_event: dict[str, Any] = {
            "event_id": str(uuid.uuid4()),
            "id": target_id or str(uuid.uuid4()),
            "session_id": _sanitize_session_id(payload.get("session_id")),
            "status": new_status,
            "acknowledged_at": ack_at,
            "resolved_at": res_at,
            "timestamp": str(payload.get("timestamp") or datetime.now(UTC).isoformat()),
        }
        if payload.get("symptom_category"):
            update_event["symptom_category"] = _sanitize_text(payload.get("symptom_category"))
        self._enqueue_for_subscribers("escalation_updated", update_event)
        return update_event

    async def stream_events(
        self,
        replay_recent: bool = True,
        max_events: int | None = None,
        once: bool = False,
        heartbeat_interval: float = 15.0,
        last_event_id: str | None = None,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
        max_heartbeats: int | None = None,
    ) -> AsyncIterator[str]:
        """Yield SSE frames for connected supervisor dashboard clients."""
        # 1. Immediate handshake frame
        yield format_sse_event(
            "connected",
            {
                "status": "connected",
                "service": "ShefaGuide AI Escalation Stream",
            },
        )

        if once and not replay_recent:
            return

        # 2. Register subscriber queue BEFORE replay to eliminate concurrent publish gaps
        queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=100)
        try:
            running_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if not once:
            self._subscribers.add(queue)
            self._subscriber_loops[queue] = running_loop

        emitted = 0
        heartbeats = 0
        seen_ids: set[str] = set()

        try:
            # 3. Optional replay of buffered recent escalations (respecting Last-Event-ID)
            if replay_recent:
                recent_snapshot = list(self._recent)
                if last_event_id:
                    for idx, item in enumerate(recent_snapshot):
                        if str(item.get("event_id") or item.get("id") or "") == last_event_id:
                            recent_snapshot = recent_snapshot[idx + 1 :]
                            break
                for item in recent_snapshot:
                    if is_disconnected is not None and await is_disconnected():
                        return
                    ev_id = str(item.get("event_id") or item.get("id") or "")
                    if ev_id:
                        seen_ids.add(ev_id)
                    yield format_sse_event("escalation", item, event_id=ev_id or None)
                    emitted += 1
                    if max_events is not None and emitted >= max_events:
                        return

            # 4. Deterministic immediate termination for `once=True` (TestClient / snapshot mode)
            if once:
                return

            # 5. Live subscription loop with periodic heartbeat (heartbeats do NOT consume max_events)
            while max_events is None or emitted < max_events:
                if is_disconnected is not None and await is_disconnected():
                    return
                try:
                    event_name, event = await asyncio.wait_for(
                        queue.get(), timeout=max(0.05, float(heartbeat_interval))
                    )
                    ev_id = str(event.get("event_id") or event.get("id") or "")
                    if ev_id and ev_id in seen_ids:
                        continue
                    if ev_id:
                        seen_ids.add(ev_id)
                    yield format_sse_event(event_name, event, event_id=ev_id or None)
                    emitted += 1
                except (asyncio.TimeoutError, TimeoutError):
                    if is_disconnected is not None and await is_disconnected():
                        return
                    yield format_sse_event("heartbeat", {"type": "heartbeat"})
                    heartbeats += 1
                    if max_heartbeats is not None and heartbeats >= max_heartbeats:
                        return
        finally:
            self._subscribers.discard(queue)
            self._subscriber_loops.pop(queue, None)


escalation_broadcaster = EscalationBroadcaster(maxlen=50)
