"""Ephemeral Zero-PHI in-memory session store for the multi-turn clarification loop.

Satisfies NFR-01 (Zero PHI caching & privacy) and FR-10 (multi-turn clarifying agent):

* Only PII-scrubbed symptom turns are ever stored (never raw user text).
* Sessions expire after a TTL (default 15 minutes) and the store is capped (LRU/oldest eviction).
* Nothing is persisted to disk; the store lives only in process memory.
"""

from __future__ import annotations

import copy
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from threading import RLock
from typing import Any

from app.safety.pii_scrubber import REDACTED_TOKEN, contains_pii, scrub_pii
from app.safety.validator import validate_user_input

DEFAULT_TTL_SECONDS: float = 900.0
DEFAULT_MAX_SESSIONS: int = 1000
MAX_CLARIFICATION_TURNS: int = 3
TURN_SEPARATOR: str = " | "
MAX_HISTORY_TURNS: int = 12
MIN_CLINICAL_AGE: int = 0
MAX_CLINICAL_AGE: int = 120
MAX_PROFILE_LIST_ITEMS: int = 15
MAX_PROFILE_ITEM_CHARS: int = 80

_ARABIC_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_GENDER_ALLOWLIST: dict[str, str] = {
    "male": "male",
    "m": "male",
    "ذكر": "male",
    "رجل": "male",
    "female": "female",
    "f": "female",
    "أنثى": "female",
    "انثى": "female",
    "انثي": "female",
    "أنثي": "female",
    "سيدة": "female",
    "other": "other",
    "آخر": "other",
    "اخر": "other",
}


@dataclass
class SessionRecord:
    """Zero-PHI state retained for one multi-turn triage conversation."""

    session_id: str
    scrubbed_history: list[str] = field(default_factory=list)
    conversation_turns: list[dict[str, Any]] = field(default_factory=list)
    clarification_count: int = 0
    cumulative_negated_red_flags: list[str] = field(default_factory=list)
    last_urgency: int | None = None
    last_route_taken: str | None = None
    last_retrieved_doc_ids: list[str] = field(default_factory=list)
    last_red_flags_detected: list[str] = field(default_factory=list)
    last_latency_ms: float = 0.0
    recommended_specialty: str | None = None
    symptom_category: str | None = None
    turn_count: int = 0
    patient_profile: dict[str, Any] | None = None
    updated_at: float = 0.0

    # --- Cumulative multi-turn clinical state (Zero-PHI) ---
    confirmed_symptoms: list[str] = field(default_factory=list)
    ruled_out_symptoms: list[str] = field(default_factory=list)
    symptom_timeline: dict[str, Any] = field(default_factory=dict)
    triggers_and_relievers: dict[str, Any] = field(default_factory=dict)
    asked_questions: list[str] = field(default_factory=list)
    given_guidance: list[str] = field(default_factory=list)


def _guard_scrubbed(text: str) -> str:
    """Scrub `text` and enforce SLO-08: the result must never contain detectable PII/PHI."""
    scrubbed = scrub_pii(text or "")
    if contains_pii(scrubbed):
        # Defensive second pass; if PII still survives, drop the whole turn rather than store PHI.
        scrubbed = scrub_pii(scrubbed)
    if contains_pii(scrubbed):
        scrubbed = REDACTED_TOKEN
    return scrubbed


def _merge_unique(base: Iterable[str], extra: Iterable[str] | None) -> list[str]:
    merged = list(base)
    for item in extra or ():
        if item not in merged:
            merged.append(item)
    return merged


def _copy_record(record: SessionRecord) -> SessionRecord:
    return replace(
        record,
        scrubbed_history=list(record.scrubbed_history),
        conversation_turns=copy.deepcopy(record.conversation_turns),
        cumulative_negated_red_flags=list(record.cumulative_negated_red_flags),
        last_retrieved_doc_ids=list(record.last_retrieved_doc_ids),
        last_red_flags_detected=list(record.last_red_flags_detected),
        patient_profile=(
            copy.deepcopy(record.patient_profile) if record.patient_profile is not None else None
        ),
        confirmed_symptoms=list(record.confirmed_symptoms),
        ruled_out_symptoms=list(record.ruled_out_symptoms),
        symptom_timeline=copy.deepcopy(record.symptom_timeline),
        triggers_and_relievers=copy.deepcopy(record.triggers_and_relievers),
        asked_questions=list(record.asked_questions),
        given_guidance=list(record.given_guidance),
    )


def format_conversation_context(record: SessionRecord | None) -> str:
    """Format scrubbed multi-turn Q&A history for LLM/deterministic context awareness.

    Retains up to the last 10 turns, increases rationale truncation from 180 to 500 chars,
    and preserves active clinical context (symptoms, recommended specialty, urgency level,
    and previously asked questions) so follow-up questions never lose context.
    """
    if record is None or not record.conversation_turns:
        return ""
    clinical_turns = [t for t in record.conversation_turns if not t.get("is_out_of_scope")]
    if not clinical_turns:
        return ""
    lines: list[str] = []
    for idx, turn in enumerate(clinical_turns[-10:], start=1):
        u = str(turn.get("user", "")).strip()
        if u:
            lines.append(f"جولة {idx} - المريض: {u}")
        qs = [str(q).strip() for q in turn.get("asked_questions", []) if str(q).strip()]
        if qs:
            lines.append(f"جولة {idx} - أسئلة المساعد: {' | '.join(qs)}")
        elif turn.get("assistant_rationale"):
            rat = str(turn.get("assistant_rationale", "")).strip()
            if rat:
                lines.append(f"جولة {idx} - رد المساعد: {rat[:500]}")
        if turn.get("recommended_specialty"):
            lines.append(f"جولة {idx} - التخصص المبدئي: {turn['recommended_specialty']}")
        if turn.get("urgency") is not None:
            lines.append(f"جولة {idx} - مستوى الاستعجال: {turn['urgency']}")
    # Preserve active clinical context from the most recent clinical turn for follow-up continuity.
    last = clinical_turns[-1]
    active_ctx: list[str] = []
    if last.get("recommended_specialty"):
        active_ctx.append(f"التخصص النشط: {last['recommended_specialty']}")
    if last.get("symptom_category"):
        active_ctx.append(f"تصنيف الأعراض النشط: {last['symptom_category']}")
    if last.get("urgency") is not None:
        active_ctx.append(f"مستوى الاستعجال النشط: {last['urgency']}")
    if active_ctx:
        lines.append("السياق السريري النشط: " + " | ".join(active_ctx))
    return "\n".join(lines)


def _parse_age(raw_age: Any) -> int | None:
    """Strictly parse a clinical age integer in [0, 120], rejecting bools, floats, and invalid text."""
    if raw_age is None or isinstance(raw_age, bool):
        return None
    if isinstance(raw_age, int):
        age = raw_age
    elif isinstance(raw_age, str):
        normalized = raw_age.strip().translate(_ARABIC_DIGIT_TRANS)
        if not normalized or not (normalized.isascii() and normalized.isdigit()):
            return None
        age = int(normalized)
    else:
        return None
    if MIN_CLINICAL_AGE <= age <= MAX_CLINICAL_AGE:
        return age
    return None


def _sanitize_profile_list(raw_values: Any) -> list[str]:
    """Sanitize a list/tuple of clinical profile strings (Zero-PHI, safety-validated, bounded)."""
    if not isinstance(raw_values, (list, tuple)):
        return []
    cleaned_items: list[str] = []
    for item in raw_values:
        if not isinstance(item, str):
            continue
        raw_text = item.strip()
        if not raw_text:
            continue
        # Validate before scrubbing/truncation so prompt injections or prescription requests are dropped.
        raw_validation = validate_user_input(raw_text)
        if not raw_validation.is_safe or raw_validation.rejection_flag:
            continue
        scrubbed = _guard_scrubbed(raw_text).strip()
        if not scrubbed:
            continue
        if scrubbed != raw_text:
            scrubbed_validation = validate_user_input(scrubbed)
            if not scrubbed_validation.is_safe or scrubbed_validation.rejection_flag:
                continue
        bounded = scrubbed[:MAX_PROFILE_ITEM_CHARS].strip()
        if not bounded:
            continue
        if contains_pii(bounded):
            bounded = REDACTED_TOKEN
        if bounded not in cleaned_items:
            cleaned_items.append(bounded)
        if len(cleaned_items) >= MAX_PROFILE_LIST_ITEMS:
            break
    return cleaned_items


def sanitize_patient_profile(profile: dict[str, Any] | None) -> dict[str, Any] | None:
    """Strictly whitelist, validate, and Zero-PHI-scrub patient profile metadata."""
    if not profile or not isinstance(profile, dict):
        return None
    clean: dict[str, Any] = {}

    parsed_age = _parse_age(profile.get("age"))
    if parsed_age is not None:
        clean["age"] = parsed_age

    raw_gender = profile.get("gender")
    if isinstance(raw_gender, str):
        normalized_gender = _GENDER_ALLOWLIST.get(raw_gender.strip().lower())
        if normalized_gender is not None:
            clean["gender"] = normalized_gender

    for key in ("chronic_conditions", "allergies"):
        cleaned_list = _sanitize_profile_list(profile.get(key))
        if cleaned_list:
            clean[key] = cleaned_list

    return clean or None


def format_patient_profile_context(profile: dict[str, Any] | None) -> str:
    c = sanitize_patient_profile(profile)
    if not c:
        return ""
    out: list[str] = []
    if "age" in c:
        out.append(f"السن: {c['age']} سنة")
    if "gender" in c:
        out.append(f"النوع: {c['gender']}")
    if c.get("chronic_conditions"):
        out.append(f"أمراض مزمنة: {'، '.join(c['chronic_conditions'])}")
    if c.get("allergies"):
        out.append(f"حساسية: {'، '.join(c['allergies'])}")
    return " | ".join(out)


def get_chat_history(record: SessionRecord | None) -> list[dict[str, Any]]:
    if record is None:
        return []
    return [
        {
            "user": str(t.get("user", "")),
            "assistant_rationale": str(t.get("assistant_rationale", "")),
            "asked_questions": list(t.get("asked_questions", [])),
        }
        for t in record.conversation_turns
        if not t.get("is_out_of_scope")
    ]


def get_previously_asked_questions(record: SessionRecord | None) -> list[str]:
    """Return deduplicated list of clarifying questions already asked in this session."""
    if record is None:
        return []
    asked: list[str] = []
    for turn in record.conversation_turns:
        for q in turn.get("asked_questions", []):
            q_str = str(q).strip()
            if q_str and q_str not in asked:
                asked.append(q_str)
    return asked


class EphemeralSessionStore:
    """Thread-safe in-memory session store with TTL expiry and a bounded session count."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        max_clarification_turns: int = MAX_CLARIFICATION_TURNS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_sessions = max(1, int(max_sessions))
        self.max_clarification_turns = max_clarification_turns
        self._clock = clock
        # Ordered oldest-updated -> most-recently-updated.
        self._sessions: OrderedDict[str, SessionRecord] = OrderedDict()
        self._lock = RLock()

    # ------------------------------------------------------------------ internals
    def _is_expired(self, record: SessionRecord, now: float) -> bool:
        return (now - record.updated_at) > self.ttl_seconds

    def _purge_expired(self, now: float) -> None:
        expired = [sid for sid, rec in self._sessions.items() if self._is_expired(rec, now)]
        for sid in expired:
            del self._sessions[sid]

    # ------------------------------------------------------------------ public API
    def get_session(self, session_id: str) -> SessionRecord | None:
        """Return a copy of the live session, purging any expired sessions first."""
        with self._lock:
            self._purge_expired(self._clock())
            record = self._sessions.get(session_id)
            return _copy_record(record) if record is not None else None

    def update_session(
        self,
        session_id: str,
        scrubbed_turn: str,
        *,
        negated_red_flags: Iterable[str] | None = None,
        urgency: int | None = None,
        route_taken: str | None = None,
        retrieved_doc_ids: Iterable[str] | None = None,
        red_flags_detected: Iterable[str] | None = None,
        latency_ms: float = 0.0,
        clarification_count: int | None = None,
        recommended_specialty: str | None = None,
        symptom_category: str | None = None,
        assistant_rationale: str | None = None,
        asked_questions: Iterable[str] | None = None,
        patient_profile: dict[str, Any] | None = None,
        is_greeting: bool = False,
        is_out_of_scope: bool = False,
        confirmed_symptoms: Iterable[str] | None = None,
        ruled_out_symptoms: Iterable[str] | None = None,
        symptom_timeline: dict[str, Any] | None = None,
        triggers_and_relievers: dict[str, Any] | None = None,
        given_guidance: Iterable[str] | None = None,
    ) -> SessionRecord:
        """Append a scrubbed turn (creating the session on first use) and return a copy of the record.

        First clinical message: `clarification_count = 0`. Each later clinical message increments
        it by 1 (or adopts `clarification_count` when a higher explicit value is supplied).
        When `is_greeting=True` or `is_out_of_scope=True`, the turn is recorded in
        `conversation_turns` and increments `turn_count` monotonically (and merges sanitized
        `patient_profile`) without mutating clinical `scrubbed_history`, `clarification_count`,
        or `asked_questions`.
        """
        is_non_clinical = bool(is_greeting or is_out_of_scope)
        safe_turn = _guard_scrubbed(scrubbed_turn)
        safe_rationale = _guard_scrubbed(assistant_rationale or "") if assistant_rationale else ""
        safe_questions = (
            []
            if is_non_clinical
            else [_guard_scrubbed(str(q)) for q in (asked_questions or ()) if str(q).strip()]
        )
        turn_entry: dict[str, Any] = {
            "user": safe_turn,
            "assistant_rationale": safe_rationale,
            "asked_questions": safe_questions,
            "recommended_specialty": _guard_scrubbed(recommended_specialty) if recommended_specialty else None,
            "symptom_category": symptom_category,
            "urgency": int(urgency) if urgency is not None else None,
        }
        if is_out_of_scope:
            turn_entry["is_out_of_scope"] = True
        with self._lock:
            now = self._clock()
            self._purge_expired(now)
            record = self._sessions.get(session_id)
            if record is None:
                record = SessionRecord(
                    session_id=session_id,
                    scrubbed_history=[] if is_non_clinical else [safe_turn],
                    conversation_turns=[turn_entry],
                    clarification_count=0 if is_non_clinical else max(0, clarification_count or 0),
                )
            else:
                had_clinical_turns = bool(record.scrubbed_history)
                if not is_non_clinical:
                    record.scrubbed_history.append(safe_turn)
                    if len(record.scrubbed_history) > MAX_HISTORY_TURNS:
                        record.scrubbed_history = record.scrubbed_history[-MAX_HISTORY_TURNS:]
                record.conversation_turns.append(turn_entry)
                if len(record.conversation_turns) > MAX_HISTORY_TURNS:
                    record.conversation_turns = record.conversation_turns[-MAX_HISTORY_TURNS:]
                if not is_non_clinical:
                    if had_clinical_turns:
                        record.clarification_count = max(
                            record.clarification_count + 1, clarification_count or 0
                        )
                    else:
                        record.clarification_count = max(
                            record.clarification_count, clarification_count or 0
                        )

            if not is_non_clinical:
                record.cumulative_negated_red_flags = _merge_unique(
                    record.cumulative_negated_red_flags, negated_red_flags
                )
                if retrieved_doc_ids is not None:
                    record.last_retrieved_doc_ids = list(retrieved_doc_ids)
                if red_flags_detected is not None:
                    record.last_red_flags_detected = list(red_flags_detected)
                if recommended_specialty is not None:
                    record.recommended_specialty = _guard_scrubbed(recommended_specialty)
                if symptom_category is not None:
                    record.symptom_category = symptom_category

            # Merge cumulative multi-turn clinical state (Zero-PHI, strict deduplication).
            if not is_non_clinical:
                if confirmed_symptoms is not None:
                    record.confirmed_symptoms = _merge_unique(
                        record.confirmed_symptoms, confirmed_symptoms
                    )
                if ruled_out_symptoms is not None:
                    record.ruled_out_symptoms = _merge_unique(
                        record.ruled_out_symptoms, ruled_out_symptoms
                    )
                if symptom_timeline is not None:
                    record.symptom_timeline.update(copy.deepcopy(symptom_timeline))
                if triggers_and_relievers is not None:
                    merged_triggers = _merge_unique(
                        record.triggers_and_relievers.get("triggers", []),
                        triggers_and_relievers.get("triggers", []),
                    )
                    merged_relievers = _merge_unique(
                        record.triggers_and_relievers.get("relieving_factors", []),
                        triggers_and_relievers.get("relieving_factors", []),
                    )
                    record.triggers_and_relievers = {
                        "triggers": merged_triggers,
                        "relieving_factors": merged_relievers,
                    }
                if given_guidance is not None:
                    record.given_guidance = _merge_unique(
                        record.given_guidance, given_guidance
                    )

            if urgency is not None:
                record.last_urgency = int(urgency)
            if route_taken is not None:
                record.last_route_taken = route_taken

            clean_prof = sanitize_patient_profile(patient_profile)
            if clean_prof:
                merged_profile = (
                    copy.deepcopy(record.patient_profile) if record.patient_profile else {}
                )
                merged_profile.update(copy.deepcopy(clean_prof))
                record.patient_profile = merged_profile

            record.turn_count += 1
            record.last_latency_ms = round(float(latency_ms), 2)
            record.updated_at = now

            self._sessions[session_id] = record
            self._sessions.move_to_end(session_id)
            while len(self._sessions) > self.max_sessions:
                self._sessions.popitem(last=False)
            return _copy_record(record)

    def get_combined_scrubbed_input(
        self, session_id: str, new_scrubbed_input: str
    ) -> tuple[str, int]:
        """Return `(combined_scrubbed_text, projected_clarification_count)` for the next turn."""
        new_text = _guard_scrubbed(new_scrubbed_input)
        record = self.get_session(session_id)
        if record is None or not record.scrubbed_history:
            return new_text, 0
        combined = TURN_SEPARATOR.join([*record.scrubbed_history, new_text])
        return combined, record.clarification_count + 1

    def clear_session(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def reset(self) -> None:
        """Drop every session (deterministic test isolation)."""
        with self._lock:
            self._sessions.clear()

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired(self._clock())
            return len(self._sessions)


session_store = EphemeralSessionStore()

__all__ = [
    "DEFAULT_MAX_SESSIONS",
    "DEFAULT_TTL_SECONDS",
    "MAX_CLARIFICATION_TURNS",
    "EphemeralSessionStore",
    "SessionRecord",
    "format_conversation_context",
    "format_patient_profile_context",
    "get_chat_history",
    "get_previously_asked_questions",
    "sanitize_patient_profile",
    "session_store",
]
