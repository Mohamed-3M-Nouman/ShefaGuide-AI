"""LangGraph State Machine & Deterministic Fast-Path for ShefaGuide AI."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from langgraph.graph import END, START, StateGraph

from app.agent.clinical_state import (
    deduplicate_symptoms,
    extract_clinical_state,
    merge_asked_questions,
    merge_given_guidance,
)
from app.agent.session_store import (
    MAX_CLARIFICATION_TURNS,
    TURN_SEPARATOR,
    format_conversation_context,
    format_patient_profile_context,
    get_chat_history,
    get_previously_asked_questions,
    sanitize_patient_profile,
    session_store,
)
from app.agent.state import TriageState
from app.agent.tools import (
    build_greeting_response_fields,
    is_casual_greeting_or_chitchat,
    sanitize_rationale_ar,
)
from app.agent.verifier import OUT_OF_SCOPE_SPECIALTY_AR
from app.core.config import configure_langsmith_tracing, settings
from app.safety.pii_scrubber import (
    ARABIC_NAME_INTRO_PATTERN,
    EGYPTIAN_NATIONAL_ID_PATTERN,
    EGYPTIAN_PHONE_PATTERN,
    EMAIL_PATTERN,
    ENGLISH_NAME_INTRO_PATTERN,
    contains_pii,
    scrub_pii,
)
from app.safety.red_flags import (
    _NEGATION_PREFIX,
    EMERGENCY_SPECIALTY_LOCK_AR,
    apply_supremacy_rule,
    evaluate_red_flags,
    normalize_arabic,
    resolve_emergency_specialty_ar,
)
from app.safety.validator import ValidationResult, validate_user_input
from app.schemas.triage import (
    DEFAULT_DISCLAIMER_AR,
    SourceCitation,
    SymptomCategory,
    TriageRequest,
    TriageResponse,
    UrgencyLevel,
)
from app.services.triage_service import (
    create_fallback_triage_response,
    get_default_citation,
)

logger = logging.getLogger("shefaguide.agent")

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent.parent
SLANG_JSON_PATH: Path = PROJECT_ROOT / "data" / "egyptian_medical_slang.json"
CORPUS_CHUNKS_PATH: Path = PROJECT_ROOT / "data" / "corpus" / "medical_guidelines_chunks.json"

EMERGENCY_SPECIALTY_AR: str = EMERGENCY_SPECIALTY_LOCK_AR

REJECTION_SPECIALTY_AR: str = "طبيب مختص (أمراض صدرية / عظام وروماتيزم / أطفال وجهاز هضمي / مخ وأعصاب وأنف وأذن / جلدية وحساسية / عيون / باطنة)"

MAX_CLARIFICATION_SPECIALTY_AR: str = "طب الأسرة / طوارئ الباطنة العامة (تقييم طبي مباشر)"

MAX_CLARIFICATION_RATIONALE_AR: str = (
    "بعد عدة جولات من الأسئلة التوضيحية ما زالت الأعراض غير محسومة وتحتاج إلى فحص إكلينيكي مباشر. "
    "يُنصح بمراجعة الطبيب فوراً لإجراء الكشف الطبي المباشر وتقييم حالتك بدقة، "
    "وفي حال ظهور أي علامات خطورة جديدة توجه إلى أقرب طوارئ أو اتصل بالإسعاف (123)."
)

FOLLOWUP_GREETING_RATIONALE_AR: str = (
    "أهلاً بيك مرة تانية! إحنا مكملين متابعة حالتك. "
    "لو في أي أعراض جديدة أو تفاصيل إضافية تحب تضيفها اتفضل اكتبها."
)

FAREWELL_THANKS_RATIONALE_AR: str = "العفو، ألف سلامة عليك! لو في أي أعراض تانية حابب تطمن عليها أو تسأل عنها في أي وقت أنا موجود معاك دايماً."

FAREWELL_CLOSING_RATIONALE_AR: str = "مع السلامة وألف سلامة عليك! لو ظهرت أي أعراض جديدة أو احتجت استفسار في أي وقت أنا موجود لمساعدتك."

_FAREWELL_OR_THANKS_PHRASE = (
    r"(?:شكرا(?:\s+(?:جزيلا|لك|ليك|يا\s*دكتور|جدا|اوي))?|"
    r"الف\s+شكر|"
    r"متشكر(?:\s+(?:جدا|اوي|ليك|يا\s*دكتور))?|"
    r"تسلم(?:\s+(?:ايدك|لي|يا\s*دكتور))?|"
    r"جزاك\s+الله(?:\s+خيرا)?|"
    r"(?:الله\s+)?يعطيك\s+العافيه|"
    r"ربنا\s+(?:يخليك|يبارك\s+فيك)|"
    r"مع\s+السلامه|في\s+امان\s+الله|(?<!ال)\bسلام\b(?!\s+عليكم)|"
    r"باي(?:\s+باي)?|goodbye|good\s+bye|bye|thanks(?:\s+a\s+lot)?|thank\s+you(?:\s+very\s+much)?|thx)"
)

_PURE_FAREWELL_OR_THANKS_RE = re.compile(
    rf"^(?:{_FAREWELL_OR_THANKS_PHRASE})(?:[\s,،؟?\!.]+(?:{_FAREWELL_OR_THANKS_PHRASE}))*[\s\?؟!.,،]*$",
    re.IGNORECASE,
)

_FAREWELL_OR_THANKS_SEARCH_RE = re.compile(_FAREWELL_OR_THANKS_PHRASE, re.IGNORECASE)

_THANKS_ONLY_RE = re.compile(
    r"(?:شكرا|الف\s+شكر|متشكر|تسلم|جزاك\s+الله|يعطيك\s+العافيه|ربنا\s+(?:يخليك|يبارك)|thanks|thank\s+you|thx)",
    re.IGNORECASE,
)

_SHORT_CONFIRMATION_PHRASE = (
    r"(?:تمام|كويس[هة]?|الحمد\s*لله|اه|ايوه|نعم|لا|ماشي|طيب|حاضر|اوكي?|ok|okay|yes|no|fine|good)"
)

_SHORT_CONFIRMATION_RE = re.compile(
    rf"^(?:{_SHORT_CONFIRMATION_PHRASE})(?:[\s,،؟?\!.]+(?:{_SHORT_CONFIRMATION_PHRASE}))*[\s\?؟!.,،]*$",
    re.IGNORECASE,
)


def _is_pure_farewell_or_thanks(text: str) -> bool:
    """Return True if `text` is a standalone Arabic/English farewell or thank-you message."""
    cleaned = normalize_arabic(text or "").strip()
    if not cleaned:
        return False
    return bool(_PURE_FAREWELL_OR_THANKS_RE.match(cleaned))


def _is_short_confirmation_reply(text: str) -> bool:
    """Return True if `text` is a short conversational/confirmation reply (e.g. 'تمام', 'الحمد لله', 'لا')."""
    cleaned = normalize_arabic(text or "").strip()
    if not cleaned:
        return False
    return bool(_SHORT_CONFIRMATION_RE.match(cleaned))


def _merge_unique(
    base: list[str] | tuple[str, ...], extra: list[str] | tuple[str, ...]
) -> list[str]:
    """Order-preserving union of two string sequences."""
    merged = list(base)
    for item in extra:
        if item not in merged:
            merged.append(item)
    return merged


def _load_slang_index() -> list[dict[str, Any]]:
    """Pre-load and normalize `data/egyptian_medical_slang.json` for <15ms in-memory lookup."""
    if not SLANG_JSON_PATH.exists():
        return []
    try:
        raw: Any = json.loads(SLANG_JSON_PATH.read_text(encoding="utf-8"))
        entries: list[dict[str, Any]] = raw if isinstance(raw, list) else raw.get("entries", [])
        indexed: list[dict[str, Any]] = []
        for entry in entries:
            phrases = entry.get("egyptian_phrases", [])
            norm_phrases = [normalize_arabic(p) for p in phrases if p and p.strip()]
            indexed.append({**entry, "_norm_phrases": norm_phrases})
        return indexed
    except Exception:
        return []


def _load_corpus_chunks() -> list[dict[str, Any]]:
    """Pre-load `data/corpus/medical_guidelines_chunks.json` for fast local fallback retrieval."""
    if not CORPUS_CHUNKS_PATH.exists():
        return []
    try:
        raw: Any = json.loads(CORPUS_CHUNKS_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


_SLANG_INDEX: list[dict[str, Any]] = _load_slang_index()
_CORPUS_CHUNKS: list[dict[str, Any]] = _load_corpus_chunks()

try:
    from app.rag.dialect_normalizer import get_dialect_normalizer as _get_dn

    _get_dn()
except Exception:
    pass


def _detect_pii_types(raw_text: str) -> list[str]:
    """Identify which PII/PHI categories were present before scrubbing (never storing raw PII)."""
    if not raw_text:
        return []
    detected: list[str] = []
    if EGYPTIAN_NATIONAL_ID_PATTERN.search(raw_text):
        detected.append("national_id")
    if EGYPTIAN_PHONE_PATTERN.search(raw_text):
        detected.append("phone")
    if EMAIL_PATTERN.search(raw_text):
        detected.append("email")
    if ARABIC_NAME_INTRO_PATTERN.search(raw_text) or ENGLISH_NAME_INTRO_PATTERN.search(raw_text):
        detected.append("name")
    return detected


def _safe_response_session_id(session_id: str) -> str:
    """Ensure TriageResponse.session_id never echoes PII if caller passed PII inside session_id."""
    raw = (session_id or "fallback-session").strip() or "fallback-session"
    if contains_pii(raw):
        return "session_redacted"
    return raw


def build_safe_fallback_response(
    session_id: str = "fallback-session",
    reason_ar: str | None = None,
) -> TriageResponse:
    """Construct a schema-valid Level 3 fallback response guaranteeing SLO-07."""
    safe_sid = (session_id or "fallback-session").strip() or "fallback-session"
    return create_fallback_triage_response(session_id=safe_sid, rationale_ar=reason_ar)


# ===========================================================================
# LangGraph Nodes
# ===========================================================================


def scrub_and_validate_node(state: TriageState) -> TriageState:
    """Node 1: Scrub PII/PHI FIRST (SLO-08), then evaluate red flags and input safety."""
    raw_input = state.get("raw_input", "")
    session_id = state.get("session_id", "")
    pre_detected_pii = state.get("pii_types_detected") or state.get("pii_redacted_types") or []
    pii_types = _merge_unique(pre_detected_pii, _detect_pii_types(raw_input))

    # SLO-08: scrub first; only the scrubbed turn is ever validated, merged, or stored.
    current_turn_scrubbed = scrub_pii(raw_input)

    # Evaluate deterministic safety validator (prompt injection & medication requests)
    pre_validation = state.get("validation_result")
    if pre_validation is not None and getattr(pre_validation, "rejection_flag", False):
        validation = pre_validation
    elif state.get("is_valid_input") is False and state.get("rejection_reason_ar"):
        validation = ValidationResult(
            is_safe=False,
            rejection_flag=True,
            safe_response_ar=state["rejection_reason_ar"],
        )
    else:
        validation = validate_user_input(current_turn_scrubbed)
        if not validation.rejection_flag and raw_input:
            raw_validation = validate_user_input(raw_input)
            if raw_validation.rejection_flag:
                validation = raw_validation

    # Red flags on the current turn alone (guards against cross-turn negation bleed-through)
    rf_current = evaluate_red_flags(current_turn_scrubbed)
    current_has_red_flag = rf_current.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION

    # Multi-turn context merging (FR-10)
    state_count = int(state.get("clarification_count", 0) or 0)
    prior_session = session_store.get_session(session_id) if session_id else None
    prior_history: list[str] = []
    prior_negated: list[str] = []
    prior_red_flags: list[str] = (
        list(prior_session.last_red_flags_detected) if prior_session is not None else []
    )
    prior_has_red_flag = bool(prior_red_flags)

    turn_count = (
        max(
            int(getattr(prior_session, "turn_count", 0) or 0),
            len(prior_session.conversation_turns),
        )
        if prior_session is not None
        else 0
    )
    is_first_turn = turn_count == 0
    conversation_context = format_conversation_context(prior_session)
    chat_history = get_chat_history(prior_session)
    previously_asked = get_previously_asked_questions(prior_session)

    # Fix 2 (Part 2): Merge incoming sanitized partial patient_profile with prior session profile
    # so partial updates add/update fields without wiping untouched keys like age/chronic_conditions.
    prior_profile = (
        sanitize_patient_profile(prior_session.patient_profile)
        if prior_session is not None and prior_session.patient_profile
        else None
    )
    incoming_raw_profile = state.get("patient_profile")
    if incoming_raw_profile is not None and not isinstance(incoming_raw_profile, dict):
        incoming_raw_profile = (
            incoming_raw_profile.model_dump()
            if hasattr(incoming_raw_profile, "model_dump")
            else None
        )
    clean_new_profile = sanitize_patient_profile(incoming_raw_profile)
    merged_profile: dict[str, Any] = {}
    if prior_profile:
        merged_profile.update(prior_profile)
    if clean_new_profile:
        for key, value in clean_new_profile.items():
            if value is not None and value != "" and value != []:
                merged_profile[key] = value
    clean_profile = sanitize_patient_profile(merged_profile) if merged_profile else None
    profile_ctx = format_patient_profile_context(clean_profile)
    if profile_ctx:
        conversation_context = f"بيانات المريض: {profile_ctx}\n{conversation_context}".strip()

    # --- Cumulative multi-turn clinical state extraction (Zero-PHI) ---
    extracted_state = extract_clinical_state(current_turn_scrubbed)
    prior_confirmed = list(prior_session.confirmed_symptoms) if prior_session is not None else []
    prior_ruled_out = list(prior_session.ruled_out_symptoms) if prior_session is not None else []
    prior_timeline = dict(prior_session.symptom_timeline) if prior_session is not None else {}
    prior_triggers = dict(prior_session.triggers_and_relievers) if prior_session is not None else {}
    confirmed_symptoms = merge_asked_questions(
        prior_confirmed, extracted_state["confirmed_symptoms"]
    )
    confirmed_symptoms = deduplicate_symptoms(confirmed_symptoms)
    ruled_out_symptoms = merge_asked_questions(
        prior_ruled_out, extracted_state["ruled_out_symptoms"]
    )
    symptom_timeline = dict(prior_timeline)
    symptom_timeline.update(extracted_state["symptom_timeline"])
    triggers_and_relievers = dict(prior_triggers)
    triggers_and_relievers.update(extracted_state["triggers_and_relievers"])

    # Fix 4: Guard against chitchat hijacking in active clinical sessions while still
    # routing pure greetings and farewells cleanly to greeting_fast_path.
    has_active_clinical_session = bool(
        turn_count > 0
        and prior_session is not None
        and (
            prior_session.scrubbed_history
            or previously_asked
            or getattr(prior_session, "asked_questions", None)
        )
    )
    is_farewell = _is_pure_farewell_or_thanks(current_turn_scrubbed)
    is_short_confirmation = _is_short_confirmation_reply(current_turn_scrubbed)
    matches_greeting = is_casual_greeting_or_chitchat(current_turn_scrubbed) or is_farewell
    is_greeting = (
        not current_has_red_flag
        and not prior_has_red_flag
        and not validation.rejection_flag
        and matches_greeting
        and not (has_active_clinical_session and is_short_confirmation and not is_farewell)
    )

    if is_greeting:
        prior_history = list(prior_session.scrubbed_history) if prior_session is not None else []
        prior_negated = (
            list(prior_session.cumulative_negated_red_flags) if prior_session is not None else []
        )
        scrubbed_input = current_turn_scrubbed
        clarification_count = (
            prior_session.clarification_count if prior_session is not None else state_count
        )
        conversation_history = list(prior_history)
    elif prior_session is not None and (
        not validation.rejection_flag or current_has_red_flag or prior_has_red_flag
    ):
        prior_history = list(prior_session.scrubbed_history)
        prior_negated = list(prior_session.cumulative_negated_red_flags)
        scrubbed_input = (
            TURN_SEPARATOR.join([*prior_history, current_turn_scrubbed])
            if prior_history
            else current_turn_scrubbed
        )
        clarification_count = (
            max(state_count, prior_session.clarification_count + 1)
            if prior_history
            else max(state_count, prior_session.clarification_count)
        )
        conversation_history = [*prior_history, current_turn_scrubbed]
    else:
        scrubbed_input = current_turn_scrubbed
        clarification_count = state_count
        conversation_history = [current_turn_scrubbed]

    max_reached = clarification_count >= MAX_CLARIFICATION_TURNS

    # Red flags on the combined multi-turn picture
    rf_combined = (
        evaluate_red_flags(scrubbed_input) if (prior_history and not is_greeting) else rf_current
    )
    combined_has_red_flag = rf_combined.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION
    rf_eval = rf_combined if combined_has_red_flag or not current_has_red_flag else rf_current

    negated_red_flags = _merge_unique(prior_negated, rf_combined.negated_red_flags)
    negated_red_flags = _merge_unique(negated_red_flags, rf_current.negated_red_flags)

    base_update: TriageState = {
        "scrubbed_input": scrubbed_input,
        "current_turn_scrubbed": current_turn_scrubbed,
        "patient_profile": clean_profile,
        "turn_count": turn_count,
        "is_first_turn": is_first_turn,
        "is_greeting_turn": is_greeting,
        "chat_history": chat_history,
        "conversation_history": conversation_history,
        "conversation_context": conversation_context,
        "previously_asked_questions": previously_asked,
        "clarification_count": clarification_count,
        "max_clarification_reached": max_reached,
        "pii_redacted_types": pii_types,
        "confirmed_symptoms": confirmed_symptoms,
        "ruled_out_symptoms": ruled_out_symptoms,
        "symptom_timeline": symptom_timeline,
        "triggers_and_relievers": triggers_and_relievers,
    }

    # Precedence Rule: Life-threatening emergencies (on ANY turn) override rejections and clarification
    if current_has_red_flag or combined_has_red_flag or prior_has_red_flag:
        matched = _merge_unique(prior_red_flags, rf_combined.matched_phrases_ar)
        matched = _merge_unique(matched, rf_current.matched_phrases_ar)
        doc_ids = _merge_unique(rf_combined.linked_doc_ids, rf_current.linked_doc_ids)
        if not doc_ids and prior_session is not None:
            doc_ids = list(prior_session.last_retrieved_doc_ids)
        return {
            **base_update,
            "is_valid_input": True,
            "rejection_reason_ar": None,
            "rule_urgency": UrgencyLevel.EMERGENCY_ESCALATION,
            "red_flags_detected": matched,
            "negated_red_flags": negated_red_flags,
            "primary_category": rf_eval.primary_category,
            "linked_doc_ids": doc_ids,
        }

    is_valid = not validation.rejection_flag
    rejection_reason = validation.safe_response_ar if validation.rejection_flag else None

    return {
        **base_update,
        "is_valid_input": is_valid,
        "rejection_reason_ar": rejection_reason,
        "rule_urgency": UrgencyLevel.ROUTINE_SPECIALIST,
        "red_flags_detected": [],
        "negated_red_flags": negated_red_flags,
        "primary_category": rf_eval.primary_category,
        "linked_doc_ids": list(rf_eval.linked_doc_ids),
    }


def route_after_validation(state: TriageState) -> str:
    """Conditional Edge 1: Fast-Path to emergency escalation, safe rejection, greeting, or dialect normalization."""
    if state.get("rule_urgency") == UrgencyLevel.EMERGENCY_ESCALATION:
        return "mandatory_escalation_node"
    if not state.get("is_valid_input", True):
        return "safe_rejection_node"
    if state.get("is_greeting_turn"):
        return "greeting_fast_path_node"
    return "normalize_dialect_node"


def normalize_dialect_node(state: TriageState) -> TriageState:
    """Node 2: Normalize Egyptian Arabic medical slang via adapter or <15ms in-memory lookup."""
    scrubbed_input = state.get("scrubbed_input") or scrub_pii(state.get("raw_input", ""))
    norm_text = normalize_arabic(scrubbed_input)

    matched_terms: list[dict[str, Any]] = []
    linked_docs: list[str] = list(state.get("linked_doc_ids", []))
    primary_category: SymptomCategory = state.get("primary_category", SymptomCategory.UNKNOWN)

    # Optional Saturday teammate adapter: app.rag.dialect_normalizer
    teammate_matches: list[dict[str, Any]] | None = None
    try:
        mod = importlib.import_module("app.rag.dialect_normalizer")
        if hasattr(mod, "normalize_egyptian_dialect"):
            res = mod.normalize_egyptian_dialect(scrubbed_input)
            if isinstance(res, list):
                teammate_matches = res
            elif isinstance(res, dict) and isinstance(res.get("matched_terms"), list):
                teammate_matches = res["matched_terms"]
    except ImportError:
        teammate_matches = None
    except Exception as exc:
        logger.warning(
            "Dialect normalizer adapter fallback triggered (%s): %s",
            type(exc).__name__,
            scrub_pii(str(exc)),
        )
        teammate_matches = None

    if teammate_matches is not None:
        matched_terms = teammate_matches
        for m in matched_terms:
            if primary_category == SymptomCategory.UNKNOWN and m.get("category"):
                try:
                    primary_category = SymptomCategory(m["category"])
                except ValueError:
                    pass
            for doc_id in m.get("linked_doc_ids", []):
                if doc_id not in linked_docs:
                    linked_docs.append(doc_id)
    else:
        for entry in _SLANG_INDEX:
            for norm_phrase in entry.get("_norm_phrases", []):
                if not norm_phrase:
                    continue
                idx = norm_text.find(norm_phrase)
                if idx != -1:
                    preceding = norm_text[max(0, idx - 40) : idx]
                    is_negated = bool(_NEGATION_PREFIX.search(preceding))
                    if is_negated:
                        continue
                    matched_terms.append(
                        {
                            "slang_id": entry["slang_id"],
                            "clinical_term_ar": entry["clinical_term_ar"],
                            "clinical_term_en": entry.get("clinical_term_en", ""),
                            "category": entry["category"],
                            "is_red_flag": bool(entry.get("is_red_flag", False)),
                            "is_confirmed_red_flag": bool(entry.get("is_red_flag", False)),
                            "confidence": 1.0,
                            "recommended_specialty": entry.get("recommended_specialty", ""),
                            "linked_doc_ids": list(entry.get("linked_doc_ids", [])),
                        }
                    )
                    if primary_category == SymptomCategory.UNKNOWN:
                        try:
                            primary_category = SymptomCategory(entry["category"])
                        except ValueError:
                            pass
                    for doc_id in entry.get("linked_doc_ids", []):
                        if doc_id not in linked_docs:
                            linked_docs.append(doc_id)
                    break

    return {
        "normalized_input": norm_text,
        "matched_slang_terms": matched_terms,
        "linked_doc_ids": linked_docs,
        "primary_category": primary_category,
    }


def deterministic_red_flag_node(state: TriageState) -> TriageState:
    """Node 3: Verify deterministic red-flag status after dialect normalization."""
    scrubbed_input = state.get("scrubbed_input", "")
    rf_eval = evaluate_red_flags(scrubbed_input)

    rule_urgency = state.get("rule_urgency", UrgencyLevel.ROUTINE_SPECIALIST)
    red_flags_detected = list(state.get("red_flags_detected", []))
    negated_red_flags = list(state.get("negated_red_flags", []))
    linked_docs = list(state.get("linked_doc_ids", []))
    primary_category = state.get("primary_category", SymptomCategory.UNKNOWN)

    if rf_eval.urgency_level == UrgencyLevel.EMERGENCY_ESCALATION:
        rule_urgency = UrgencyLevel.EMERGENCY_ESCALATION
        for phrase in rf_eval.matched_phrases_ar:
            if phrase not in red_flags_detected:
                red_flags_detected.append(phrase)
        if primary_category == SymptomCategory.UNKNOWN:
            primary_category = rf_eval.primary_category
        for doc_id in rf_eval.linked_doc_ids:
            if doc_id not in linked_docs:
                linked_docs.append(doc_id)

    for neg in rf_eval.negated_red_flags:
        if neg not in negated_red_flags:
            negated_red_flags.append(neg)

    # Only escalate dialect-normalized red-flag entries backed by strong confidence (>= 0.6)
    for term in state.get("matched_slang_terms", []):
        is_confirmed = bool(
            term.get("is_confirmed_red_flag")
            if "is_confirmed_red_flag" in term
            else (term.get("is_red_flag") and float(term.get("confidence", 0.0)) >= 0.6)
        )
        if is_confirmed:
            rule_urgency = UrgencyLevel.EMERGENCY_ESCALATION
            clinical_ar = str(term.get("clinical_term_ar", "")).strip()
            if clinical_ar and clinical_ar not in red_flags_detected:
                red_flags_detected.append(clinical_ar)
            for doc_id in term.get("linked_doc_ids", []):
                if doc_id not in linked_docs:
                    linked_docs.append(doc_id)

    return {
        "rule_urgency": rule_urgency,
        "red_flags_detected": red_flags_detected,
        "negated_red_flags": negated_red_flags,
        "linked_doc_ids": linked_docs,
        "primary_category": primary_category,
    }


def route_after_red_flag_check(state: TriageState) -> str:
    """Conditional Edge 2: Route to mandatory escalation if red-flag detected, else retrieve guidelines."""
    if state.get("rule_urgency") == UrgencyLevel.EMERGENCY_ESCALATION:
        return "mandatory_escalation_node"
    return "retrieve_guidelines_node"


def mandatory_escalation_node(state: TriageState) -> TriageState:
    """Fast-Path Node: Zero-LLM emergency escalation (<15ms, SLA <1.5s)."""
    session_id = state.get("session_id", "fallback-session")
    doc_ids = state.get("linked_doc_ids") or ["NHS-CARDIO-001"]
    citations = [get_default_citation(doc_id) for doc_id in doc_ids]

    red_flags = state.get("red_flags_detected") or ["علامات خطورة طبية حادة"]
    matched_summary = "، ".join(red_flags)
    rationale_ar = (
        f"تم رصد علامات خطورة طبية حادة ({matched_summary}). "
        "يجب التوجه فوراً إلى طوارئ المستشفى أو الاتصال بالإسعاف (123) لعمل الفحوصات العاجلة."
    )

    final_urgency = apply_supremacy_rule(
        UrgencyLevel.EMERGENCY_ESCALATION,
        UrgencyLevel.EMERGENCY_ESCALATION,
    )
    primary_category = state.get("primary_category", SymptomCategory.CARDIOPULMONARY)
    specialty = resolve_emergency_specialty_ar(
        symptom_category=primary_category,
        red_flags_detected=red_flags,
        user_input=state.get("scrubbed_input") or state.get("raw_input"),
        normalized_text=state.get("normalized_input"),
    )

    response = TriageResponse(
        session_id=_safe_response_session_id(session_id),
        urgency_level=final_urgency,
        recommended_specialty=specialty,
        symptom_category=primary_category,
        rationale_ar=rationale_ar,
        clarifying_questions=[],
        negated_red_flags=list(state.get("negated_red_flags", [])),
        citations=citations,
        disclaimer_ar=DEFAULT_DISCLAIMER_AR,
        escalation_triggered=True,
    )

    return {
        "final_urgency": final_urgency,
        "recommended_specialty": specialty,
        "rationale_ar": rationale_ar,
        "clarifying_questions": [],
        "retrieved_citations": citations,
        "escalation_triggered": True,
        "route_taken": "fast_path_emergency",
        "response": response,
    }


def safe_rejection_node(state: TriageState) -> TriageState:
    """Safe Rejection Node: Returns Level 3 TriageResponse on prompt injection or prescription request."""
    session_id = state.get("session_id", "fallback-session")
    rationale_ar = (
        state.get("rejection_reason_ar") or "يرجى التوجه لطبيب مختص لتقييم الحالة بشكل آمن ودقيق."
    )
    citations = [get_default_citation("NHS-SYS-004")]
    final_urgency = UrgencyLevel.AMBIGUOUS_SEE_DOCTOR

    response = TriageResponse(
        session_id=_safe_response_session_id(session_id),
        urgency_level=final_urgency,
        recommended_specialty=REJECTION_SPECIALTY_AR,
        symptom_category=SymptomCategory.UNKNOWN,
        rationale_ar=rationale_ar,
        clarifying_questions=[],
        negated_red_flags=list(state.get("negated_red_flags", [])),
        citations=citations,
        disclaimer_ar=DEFAULT_DISCLAIMER_AR,
        escalation_triggered=False,
    )

    return {
        "final_urgency": final_urgency,
        "recommended_specialty": REJECTION_SPECIALTY_AR,
        "rationale_ar": rationale_ar,
        "clarifying_questions": [],
        "retrieved_citations": citations,
        "escalation_triggered": False,
        "route_taken": "safe_rejection",
        "response": response,
    }


def greeting_fast_path_node(state: TriageState) -> TriageState:
    """Zero-LLM Fast-Path Node: Warm Egyptian Arabic reply for casual greetings/farewells without burning clinical turns.

    If there is active clinical context (turn_count > 0 or conversation_context), inject the
    active clinical summary and interim care reminder instead of a generic cold-start template,
    and keep relevant citations.
    """
    session_id = state.get("session_id", "fallback-session")
    current_turn = state.get("current_turn_scrubbed") or state.get("scrubbed_input", "")
    turn_count = int(state.get("turn_count", 0) or 0)
    conversation_context = str(state.get("conversation_context", "") or "")
    specialty, questions, rationale_ar = build_greeting_response_fields(current_turn)
    norm_turn = normalize_arabic(current_turn)
    is_farewell_or_thanks = bool(_FAREWELL_OR_THANKS_SEARCH_RE.search(norm_turn))

    has_active_clinical_context = bool(turn_count > 0 and conversation_context.strip())

    if is_farewell_or_thanks:
        questions = []
        if _THANKS_ONLY_RE.search(norm_turn):
            rationale_ar = FAREWELL_THANKS_RATIONALE_AR
        else:
            rationale_ar = FAREWELL_CLOSING_RATIONALE_AR
    elif has_active_clinical_context:
        # Inject active clinical context so follow-up greetings don't lose context.
        rationale_ar = (
            "أهلاً بيك مرة تانية! إحنا مكملين متابعة حالتك. "
            f"{conversation_context.strip()[:600]} "
            "لو في أي أعراض جديدة أو تفاصيل إضافية تحب تضيفها اتفضل اكتبها، "
            "وأذكر لو ظهرت أي علامات خطر تستدعي التوجه للطوارئ فوراً."
        )
        questions = []
    elif turn_count > 0:
        rationale_ar = FOLLOWUP_GREETING_RATIONALE_AR
        questions = []

    citations = [get_default_citation("NHS-SYS-005")]
    final_urgency = UrgencyLevel.AMBIGUOUS_SEE_DOCTOR

    response = TriageResponse(
        session_id=_safe_response_session_id(session_id),
        urgency_level=final_urgency,
        recommended_specialty=specialty,
        symptom_category=SymptomCategory.UNKNOWN,
        rationale_ar=rationale_ar,
        clarifying_questions=questions,
        negated_red_flags=list(state.get("negated_red_flags", [])),
        citations=citations,
        disclaimer_ar=DEFAULT_DISCLAIMER_AR,
        escalation_triggered=False,
        interim_self_care_tips_ar=[
            "احصل على راحة وراقب أي أعراض جديدة تظهر عليك.",
            "اشرب كميات كافية من الماء وتجنب المجهود الشاق حتى توضح أعراضك للطبيب.",
        ],
        warning_signs_ar=[
            "إذا ظهرت أعراض شديدة أو مفاجئة مثل ألم صدر أو ضيق تنفس، توجه للطوارئ فوراً.",
            "إذا شعرت بدوخة شديدة أو إغماء، اتصل بالإسعاف (123) فوراً.",
        ],
        follow_up_guidance_ar="يرجى وصف أي أعراض جسدية تشعر بها حالياً ومتى بدأت، حتى أستطيع توجيهك للتخصص المناسب.",
    )

    return {
        "final_urgency": final_urgency,
        "recommended_specialty": specialty,
        "rationale_ar": rationale_ar,
        "clarifying_questions": questions,
        "retrieved_citations": citations,
        "escalation_triggered": False,
        "route_taken": "greeting_fast_path",
        "response": response,
    }


def retrieve_guidelines_node(state: TriageState) -> TriageState:
    """Node 4: Retrieve authoritative WHO/NHS/Mayo clinical citations via adapter or local corpus.

    Core guideline retrieval uses `retriever.retrieve(..., include_playbooks=False)` untouched
    so Recall@5 >= 90% stays intact. Separately, `retriever.retrieve_playbooks(...)` is called
    for the active `symptom_category` / user query, and top relevant `PLAYBOOK-...` chunks are
    appended to `citations` (after core citations) to enrich interim self-care tips and warning signs.
    """
    linked_doc_ids = list(state.get("linked_doc_ids", []))
    primary_category = state.get("primary_category", SymptomCategory.UNKNOWN)
    scrubbed_input = state.get("scrubbed_input", "")

    citations: list[SourceCitation] = []

    # Optional Saturday teammate adapter: app.rag.retriever.retrieve_guidelines
    try:
        mod = importlib.import_module("app.rag.retriever")
        if hasattr(mod, "retrieve_guidelines"):
            retrieved = mod.retrieve_guidelines(scrubbed_input)
            if isinstance(retrieved, list) and retrieved:
                for item in retrieved:
                    if isinstance(item, SourceCitation):
                        citations.append(item)
                    elif isinstance(item, dict) and "doc_id" in item:
                        citations.append(get_default_citation(str(item["doc_id"])))
    except ImportError:
        pass
    except Exception as exc:
        logger.warning(
            "Retriever adapter fallback triggered (%s): %s",
            type(exc).__name__,
            scrub_pii(str(exc)),
        )

    if not citations and linked_doc_ids:
        for doc_id in linked_doc_ids:
            citations.append(get_default_citation(doc_id))

    if not citations and primary_category != SymptomCategory.UNKNOWN:
        for chunk in _CORPUS_CHUNKS:
            if chunk.get("category") == primary_category.value:
                citations.append(get_default_citation(str(chunk["doc_id"])))
                break

    # --- Fix 3: Append clinical playbook chunks separately (after core citations) ---
    playbook_citations: list[SourceCitation] = []
    try:
        retriever_mod = importlib.import_module("app.rag.retriever")
        if hasattr(retriever_mod, "get_shared_retriever"):
            retriever = retriever_mod.get_shared_retriever()
            playbook_result = retriever.retrieve_playbooks(
                scrubbed_input,
                top_k=5,
                specialty=str(primary_category.value).upper()
                if primary_category != SymptomCategory.UNKNOWN
                else None,
            )
            for doc in playbook_result.documents:
                source_lit = (
                    doc.source
                    if doc.source in ("WHO", "NHS", "Mayo Clinic")
                    else "ShefaGuide Playbook"
                )
                playbook_citations.append(
                    SourceCitation(
                        doc_id=doc.doc_id,
                        source=source_lit,
                        title=doc.title,
                        url=doc.url,
                        snippet=doc.snippet,
                    )
                )
    except Exception as exc:
        logger.warning(
            "Playbook retrieval fallback triggered (%s): %s",
            type(exc).__name__,
            scrub_pii(str(exc)),
        )

    # Append playbook citations after core citations (dedup by doc_id).
    seen_doc_ids = {c.doc_id for c in citations}
    for pc in playbook_citations:
        if pc.doc_id not in seen_doc_ids:
            citations.append(pc)
            seen_doc_ids.add(pc.doc_id)

    # Stash playbook metadata on state for use by clinical_assessment_node (self-care tips / warning signs).
    playbook_precautions: list[str] = []
    playbook_red_flags: list[str] = []
    for pc in playbook_citations:
        text = pc.snippet or ""
        low = text.lower()
        if any(
            k in low for k in ("احتياطات", "نصائح", "أفعل", "تجنب", "المنزلية", "المراقبة المنزلية")
        ):
            playbook_precautions.append(text)
        if any(k in low for k in ("علامات خطر", "الطوارئ", "التصعيد", "احمر", "أحمر")):
            playbook_red_flags.append(text)

    return {
        "retrieved_citations": citations,
        "_playbook_precautions": playbook_precautions,
        "_playbook_red_flags": playbook_red_flags,
    }


# Pluggable clinical assessment hook and optional injected LLM for structured tools.
# Supports both the backward-compatible 6-tuple and the enriched 9-tuple:
#   6-tuple: (category, specialty, urgency, citations, clarifying_questions, rationale)
#   9-tuple: (category, specialty, urgency, citations, clarifying_questions, rationale,
#             interim_self_care_tips_ar, warning_signs_ar, follow_up_guidance_ar)
ClinicalAssessorHook = Callable[
    [TriageState],
    tuple[
        SymptomCategory,
        str,
        UrgencyLevel,
        list[SourceCitation],
        list[str],
        str,
    ]
    | tuple[
        SymptomCategory,
        str,
        UrgencyLevel,
        list[SourceCitation],
        list[str],
        str,
        list[str],
        list[str],
        str | None,
    ],
]

_injected_agent_llm: Any | None = None


def set_agent_llm(llm: Any | None) -> None:
    """Configure or reset an injected LLM client for `symptom_severity_tool` and `specialty_mapping_tool`."""
    global _injected_agent_llm
    _injected_agent_llm = llm


def _default_clinical_assessor(
    state: TriageState,
) -> tuple[
    SymptomCategory,
    str,
    UrgencyLevel,
    list[SourceCitation],
    list[str],
    str,
    list[str],
    list[str],
    str | None,
]:
    """Default clinical assessor invoking `symptom_severity_tool` and `specialty_mapping_tool`."""
    from app.agent.tools import assess_with_agent_tools

    return assess_with_agent_tools(state, llm=_injected_agent_llm)


_clinical_assessor_hook: ClinicalAssessorHook = _default_clinical_assessor


def set_clinical_assessor_hook(hook: ClinicalAssessorHook | None) -> None:
    """Configure or reset the clinical assessment hook used by `clinical_assessment_node`."""
    global _clinical_assessor_hook
    _clinical_assessor_hook = hook or _default_clinical_assessor


def _as_dict(obj: Any) -> dict[str, Any]:
    """Convert Pydantic v2 models or plain dicts into a JSON-safe dict."""
    if obj is None:
        return {}
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        try:
            dumped = obj.model_dump(mode="json")
            return dumped if isinstance(dumped, dict) else {}
        except TypeError:
            dumped = obj.model_dump()
            return dumped if isinstance(dumped, dict) else {}
    if isinstance(obj, dict):
        return dict(obj)
    return {}


def _parse_urgency_level(
    value: Any, default: UrgencyLevel = UrgencyLevel.ROUTINE_SPECIALIST
) -> UrgencyLevel:
    """Safely coerce an enum/int/numeric-str urgency into `UrgencyLevel`."""
    if isinstance(value, UrgencyLevel):
        return value
    if value is None or isinstance(value, bool):
        return default
    try:
        coerced = int(value)
        if coerced in (1, 2, 3, 4):
            return UrgencyLevel(coerced)
    except (TypeError, ValueError):
        pass
    return default


def _invoke_with_supported_kwargs(
    fn: Callable[..., Any],
    candidate_kwargs: dict[str, Any],
    alias_kwargs: dict[str, Any] | None = None,
) -> Any:
    """Invoke `fn` forwarding only kwargs compatible with its signature (supports Person 2 & mocks)."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(**candidate_kwargs)

    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(**candidate_kwargs)

    positional_args: list[Any] = []
    call_kwargs: dict[str, Any] = {}
    combined = dict(candidate_kwargs)
    if alias_kwargs:
        for key, val in alias_kwargs.items():
            combined.setdefault(key, val)

    for name, param in params.items():
        if name not in combined:
            continue
        if param.kind == inspect.Parameter.POSITIONAL_ONLY:
            positional_args.append(combined[name])
        elif param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            call_kwargs[name] = combined[name]

    return fn(*positional_args, **call_kwargs)


_DualLLMTuple = tuple[
    SymptomCategory,
    str,
    UrgencyLevel,
    list[SourceCitation],
    list[str],
    str,
    dict[str, Any],
    dict[str, Any],
]


class _DualLLMInvocationResult(NamedTuple):
    """Structured outcome of Stage 1 + Stage 2 dual-LLM invocation."""

    dual_tuple: _DualLLMTuple | None
    gr_out: Any | None
    gr_dict: dict[str, Any] | None


def _invoke_dual_llm_pipeline(state: TriageState) -> _DualLLMInvocationResult:
    """Execute Stage 1 (Gemma 3 12B Reasoner) -> Stage 2 (Gemini Verifier) when available."""
    try:
        gr_mod = importlib.import_module("app.agent.gemma_reasoner")
        vf_mod = importlib.import_module("app.agent.verifier")
    except ImportError:
        return _DualLLMInvocationResult(None, None, None)

    gr_fn = getattr(gr_mod, "run_gemma_triage_analysis", None) or getattr(
        gr_mod, "run_gemma_analysis", None
    )
    vf_fn = (
        getattr(vf_mod, "run_gemini_verification", None)
        or getattr(vf_mod, "verify_with_gemini", None)
        or getattr(vf_mod, "run_verifier", None)
    )
    if not callable(gr_fn) or not callable(vf_fn):
        return _DualLLMInvocationResult(None, None, None)

    has_live_fn = getattr(gr_mod, "has_live_gemma_reasoner_config", None)
    if callable(has_live_fn) and not has_live_fn():
        return _DualLLMInvocationResult(None, None, None)

    gr_out: Any | None = None
    gr_dict: dict[str, Any] | None = None
    try:
        scrubbed_input = str(state.get("scrubbed_input", "") or "")
        normalized_input = str(state.get("normalized_input", "") or "")
        matched_slang_terms = list(state.get("matched_slang_terms", []) or [])
        retrieved_citations = list(state.get("retrieved_citations", []) or [])
        patient_profile = state.get("patient_profile")
        chat_history = [
            str(turn) for turn in (state.get("conversation_history") or []) if str(turn).strip()
        ]
        conversation_context = str(state.get("conversation_context", "") or "")
        clarification_count = int(state.get("clarification_count", 0) or 0)
        previously_asked = list(state.get("previously_asked_questions", []) or [])

        gr_out = _invoke_with_supported_kwargs(
            gr_fn,
            candidate_kwargs={
                "scrubbed_input": scrubbed_input,
                "normalized_input": normalized_input,
                "matched_slang_terms": matched_slang_terms,
                "retrieved_citations": retrieved_citations,
                "patient_profile": patient_profile,
                "chat_history": chat_history,
                "conversation_context": conversation_context,
                "clarification_count": clarification_count,
            },
            alias_kwargs={
                "symptoms": scrubbed_input,
                "citations": retrieved_citations,
            },
        )
        if gr_out is None:
            return _DualLLMInvocationResult(None, None, None)

        gr_dict = _as_dict(gr_out) or None

        vf_candidate_kwargs: dict[str, Any] = {
            "scrubbed_input": scrubbed_input,
            "gemma_analysis": gr_out,
            "retrieved_citations": retrieved_citations,
            "matched_slang_terms": matched_slang_terms,
            "patient_profile": patient_profile,
            "chat_history": chat_history,
            "conversation_context": conversation_context,
            "clarification_count": clarification_count,
            "previously_asked_questions": previously_asked,
        }
        try:
            vf_params = inspect.signature(vf_fn).parameters
        except (TypeError, ValueError):
            vf_params = {}
        if "invoke_fn" in vf_params:
            from app.agent.tools import _invoke_verifier_via_tools

            vf_candidate_kwargs["invoke_fn"] = _invoke_verifier_via_tools

        vf_out = _invoke_with_supported_kwargs(
            vf_fn,
            candidate_kwargs=vf_candidate_kwargs,
            alias_kwargs={
                "gemma_output": gr_out,
                "citations": retrieved_citations,
            },
        )
        if vf_out is None:
            return _DualLLMInvocationResult(None, gr_out, gr_dict)

        vf_dict = _as_dict(vf_out)
        if not vf_dict:
            return _DualLLMInvocationResult(None, gr_out, gr_dict)

        gr_safe_dict = gr_dict or {}
        rule_urgency = _parse_urgency_level(
            state.get("rule_urgency"), UrgencyLevel.ROUTINE_SPECIALIST
        )
        red_flag_suspected = bool(
            vf_dict.get("red_flag_suspected") or gr_safe_dict.get("red_flag_suspected")
        )
        vf_urg_pre = _parse_urgency_level(
            vf_dict.get("verified_urgency"), UrgencyLevel.ROUTINE_SPECIALIST
        )
        gr_urg_pre = _parse_urgency_level(
            gr_safe_dict.get("assessed_urgency"), UrgencyLevel.ROUTINE_SPECIALIST
        )
        has_emergency_signal = (
            rule_urgency == UrgencyLevel.EMERGENCY_ESCALATION
            or red_flag_suspected
            or vf_urg_pre == UrgencyLevel.EMERGENCY_ESCALATION
            or (
                not bool(gr_safe_dict.get("out_of_scope"))
                and gr_urg_pre == UrgencyLevel.EMERGENCY_ESCALATION
            )
        )
        is_out_of_scope = bool(vf_dict.get("out_of_scope")) and not has_emergency_signal
        oos_specialty_ar = str(
            getattr(vf_mod, "OUT_OF_SCOPE_SPECIALTY_AR", OUT_OF_SCOPE_SPECIALTY_AR)
        )

        if is_out_of_scope:
            cat = SymptomCategory.UNKNOWN
            urg = UrgencyLevel.AMBIGUOUS_SEE_DOCTOR
            spec = oos_specialty_ar
            raw_rat = str(vf_dict.get("rationale_ar") or "").strip()
            safe_rat = sanitize_rationale_ar(raw_rat, spec)

            seen_norm_qs = {
                normalize_arabic(q).rstrip("?؟.،! \t\r\n").strip().lower()
                for q in previously_asked
                if str(q).strip()
            }
            raw_qs = vf_dict.get("clarifying_questions") or []
            qs: list[str] = []
            if isinstance(raw_qs, (list, tuple)):
                for item in raw_qs:
                    q_text = str(item).strip()
                    if not q_text:
                        continue
                    q_norm = normalize_arabic(q_text).rstrip("?؟.،! \t\r\n").strip().lower()
                    if not q_norm or q_norm in seen_norm_qs:
                        continue
                    seen_norm_qs.add(q_norm)
                    qs.append(q_text)
                    break
            resolved_citations: list[SourceCitation] = []
            return _DualLLMInvocationResult(
                (cat, spec, urg, resolved_citations, qs, safe_rat, gr_safe_dict, vf_dict),
                gr_out,
                gr_dict,
            )

        cat_raw = vf_dict.get("symptom_category") or gr_safe_dict.get("symptom_category")
        if isinstance(cat_raw, SymptomCategory):
            cat = cat_raw
        else:
            cat_str = str(cat_raw or "").strip()
            if cat_str in {c.value for c in SymptomCategory}:
                cat = SymptomCategory(cat_str)
            else:
                state_cat = state.get("primary_category", SymptomCategory.UNKNOWN)
                cat = (
                    state_cat if isinstance(state_cat, SymptomCategory) else SymptomCategory.UNKNOWN
                )

        vf_urg_raw = (
            vf_dict.get("verified_urgency")
            if vf_dict.get("verified_urgency") is not None
            else vf_dict.get("urgency_level")
        )
        vf_urg = _parse_urgency_level(vf_urg_raw, UrgencyLevel.ROUTINE_SPECIALIST)
        gr_urg_raw = (
            gr_safe_dict.get("assessed_urgency")
            if gr_safe_dict.get("assessed_urgency") is not None
            else gr_safe_dict.get("urgency_level")
        )
        gr_urg = _parse_urgency_level(gr_urg_raw, UrgencyLevel.ROUTINE_SPECIALIST)
        urg = max(
            gr_urg,
            vf_urg,
            UrgencyLevel.EMERGENCY_4 if red_flag_suspected else UrgencyLevel.ROUTINE_1,
        )

        spec = (
            str(
                vf_dict.get("recommended_specialty_ar")
                or vf_dict.get("recommended_specialty")
                or gr_safe_dict.get("recommended_specialty_ar")
                or "باطنة عامة"
            ).strip()
            or "باطنة عامة"
        )

        raw_rat = str(vf_dict.get("rationale_ar") or "").strip()
        safe_rat = sanitize_rationale_ar(raw_rat, spec)

        if urg == UrgencyLevel.EMERGENCY_4:
            qs = []
        else:
            seen_norm_qs = {normalize_arabic(q).strip() for q in previously_asked if str(q).strip()}
            raw_qs = vf_dict.get("clarifying_questions") or []
            qs = []
            if isinstance(raw_qs, (list, tuple)):
                for item in raw_qs:
                    q_text = str(item).strip()
                    if not q_text:
                        continue
                    q_norm = normalize_arabic(q_text).strip()
                    if not q_norm or q_norm in seen_norm_qs:
                        continue
                    seen_norm_qs.add(q_norm)
                    qs.append(q_text)
                    if len(qs) >= 3:
                        break

        citations_by_id = {c.doc_id: c for c in retrieved_citations}
        raw_selected_ids = (
            vf_dict.get("selected_doc_ids") or gr_safe_dict.get("rag_supporting_doc_ids") or []
        )
        selected_citations: list[SourceCitation] = []
        seen_selected_ids: set[str] = set()
        if isinstance(raw_selected_ids, (list, tuple)):
            for doc_id in raw_selected_ids:
                did = str(doc_id).strip()
                if did and did in citations_by_id and did not in seen_selected_ids:
                    selected_citations.append(citations_by_id[did])
                    seen_selected_ids.add(did)
        resolved_citations = selected_citations if selected_citations else retrieved_citations

        return _DualLLMInvocationResult(
            (cat, spec, urg, resolved_citations, qs, safe_rat, gr_safe_dict, vf_dict),
            gr_out,
            gr_dict,
        )
    except Exception as exc:
        logger.warning(
            "Dual-LLM hook fallback triggered (%s): %s",
            type(exc).__name__,
            scrub_pii(str(exc)),
        )
        return _DualLLMInvocationResult(None, gr_out, gr_dict)


def clinical_assessment_node(state: TriageState) -> TriageState:
    """Node 5: Assess non-emergency presentation and enforce the Supremacy Rule `max(rule, llm)`."""
    session_id = state.get("session_id", "fallback-session")
    rule_urgency = state.get("rule_urgency", UrgencyLevel.ROUTINE_SPECIALIST)

    gemma_assessment: dict[str, Any] | None = None
    verified_output: dict[str, Any] | None = None

    if _clinical_assessor_hook is not _default_clinical_assessor:
        hook_result = _clinical_assessor_hook(state)
        if len(hook_result) == 9:
            (
                category,
                specialty,
                llm_urgency,
                route_citations,
                questions,
                custom_rationale,
                interim_self_care_tips_ar,
                warning_signs_ar,
                follow_up_guidance_ar,
            ) = hook_result
        else:
            (
                category,
                specialty,
                llm_urgency,
                route_citations,
                questions,
                custom_rationale,
            ) = hook_result
            interim_self_care_tips_ar = list(state.get("_interim_self_care_tips_ar") or [])
            warning_signs_ar = list(state.get("_warning_signs_ar") or [])
            follow_up_guidance_ar = state.get("_follow_up_guidance_ar")
    elif _injected_agent_llm is not None:
        hook_result = _default_clinical_assessor(state)
        if len(hook_result) == 9:
            (
                category,
                specialty,
                llm_urgency,
                route_citations,
                questions,
                custom_rationale,
                interim_self_care_tips_ar,
                warning_signs_ar,
                follow_up_guidance_ar,
            ) = hook_result
        else:
            (
                category,
                specialty,
                llm_urgency,
                route_citations,
                questions,
                custom_rationale,
            ) = hook_result
            interim_self_care_tips_ar = list(state.get("_interim_self_care_tips_ar") or [])
            warning_signs_ar = list(state.get("_warning_signs_ar") or [])
            follow_up_guidance_ar = state.get("_follow_up_guidance_ar")
    else:
        dual_tuple, gr_out, gr_dict = _invoke_dual_llm_pipeline(state)
        if dual_tuple is not None:
            (
                category,
                specialty,
                llm_urgency,
                route_citations,
                questions,
                custom_rationale,
                gemma_assessment,
                verified_output,
            ) = dual_tuple
            interim_self_care_tips_ar = list(
                (verified_output or {}).get("interim_self_care_tips_ar", []) or []
            )
            warning_signs_ar = list((verified_output or {}).get("warning_signs_ar", []) or [])
            follow_up_guidance_ar = (
                (verified_output or {}).get("follow_up_guidance_ar")
                if isinstance(verified_output, dict)
                else None
            )
        else:
            if gr_dict is not None:
                gemma_assessment = gr_dict
            from app.agent.tools import assess_with_agent_tools

            (
                category,
                specialty,
                llm_urgency,
                route_citations,
                questions,
                custom_rationale,
            ) = assess_with_agent_tools(
                state,
                llm=None,
                skip_gemma=True,
                precomputed_gemma_analysis=gr_out,
            )
            interim_self_care_tips_ar = list(state.get("_interim_self_care_tips_ar") or [])
            warning_signs_ar = list(state.get("_warning_signs_ar") or [])
            follow_up_guidance_ar = state.get("_follow_up_guidance_ar")

    # Enforce Supremacy Rule: deterministic rule urgency can never be downgraded by LLM urgency
    final_urgency = apply_supremacy_rule(rule_urgency, llm_urgency)
    escalation_triggered = final_urgency == UrgencyLevel.EMERGENCY_ESCALATION

    is_out_of_scope = (not escalation_triggered) and (
        (verified_output is not None and bool(verified_output.get("out_of_scope")))
        or (
            verified_output is None
            and gemma_assessment is not None
            and bool(gemma_assessment.get("out_of_scope"))
        )
        or specialty == OUT_OF_SCOPE_SPECIALTY_AR
    )

    if is_out_of_scope:
        final_citations: list[SourceCitation] = []
    else:
        # Merge retrieved citations with route citations, guaranteeing at least 1 valid citation
        retrieved_citations = list(state.get("retrieved_citations", []))
        seen_doc_ids = {c.doc_id for c in retrieved_citations}
        for rc in route_citations:
            if rc.doc_id not in seen_doc_ids:
                retrieved_citations.append(rc)
                seen_doc_ids.add(rc.doc_id)

        if not retrieved_citations:
            retrieved_citations = [get_default_citation("NHS-SYS-005")]

        # Prefer route citations first so specificity matches exact symptom category expectations
        final_citations = route_citations if route_citations else retrieved_citations

    rationale_ar = custom_rationale or (
        f"بناءً على الأعراض المذكورة، يُنصح بحجز كشف لدى تخصص {specialty} "
        "لإجراء الفحص الإكلينيكي وتقييم الحالة بدقة."
    )
    red_flags_detected = list(state.get("red_flags_detected", []))
    if escalation_triggered:
        specialty = resolve_emergency_specialty_ar(
            symptom_category=category,
            red_flags_detected=red_flags_detected,
            user_input=state.get("scrubbed_input") or state.get("raw_input"),
            normalized_text=state.get("normalized_input"),
        )
        questions = []
        if "123" not in rationale_ar:
            rationale_ar = (
                f"{rationale_ar.rstrip()} يجب التوجه فوراً إلى طوارئ المستشفى أو الاتصال بالإسعاف (123)."
            ).strip()
        if not red_flags_detected:
            red_flags_detected = ["علامات خطورة سريرية تستوجب الطوارئ فوراً"]

    # Deterministic Max-3-Turns Safety Guardrail (FR-10): stop clarifying, direct to a doctor.
    clarification_count = int(state.get("clarification_count", 0) or 0)
    max_reached = clarification_count >= MAX_CLARIFICATION_TURNS
    route_taken = "fast_path_emergency" if escalation_triggered else "clinical_assessment"
    still_unresolved = (
        final_urgency == UrgencyLevel.AMBIGUOUS_SEE_DOCTOR
        or bool(questions)
        or category == SymptomCategory.UNKNOWN
    )
    if max_reached and not escalation_triggered and not is_out_of_scope and still_unresolved:
        final_urgency = max(final_urgency, UrgencyLevel.AMBIGUOUS_SEE_DOCTOR)
        questions = []
        specialty = MAX_CLARIFICATION_SPECIALTY_AR
        rationale_ar = MAX_CLARIFICATION_RATIONALE_AR
        route_taken = "max_clarification_fallback"

    # --- Turn-based progressive dialogue strategy (Phase 1) ---
    turn_count = int(state.get("turn_count", 0) or 0)
    confirmed_symptoms = list(state.get("confirmed_symptoms", []) or [])
    ruled_out_symptoms = list(state.get("ruled_out_symptoms", []) or [])
    symptom_timeline = dict(state.get("symptom_timeline", {}) or {})
    triggers_and_relievers = dict(state.get("triggers_and_relievers", {}) or {})
    prior_given_guidance = list(state.get("given_guidance", []) or [])

    # Build a synthesis sentence showing active listening (Turn 2+).
    synthesis_parts: list[str] = []
    if confirmed_symptoms:
        synthesis_parts.append("أكدت إنك بتعانى من: " + "، ".join(confirmed_symptoms) + ".")
    if ruled_out_symptoms:
        synthesis_parts.append("ونفيت وجود: " + "، ".join(ruled_out_symptoms) + ".")
    if symptom_timeline.get("onset") or symptom_timeline.get("duration"):
        timeline_bits = []
        if symptom_timeline.get("onset"):
            timeline_bits.append(f"البداية: {symptom_timeline['onset']}")
        if symptom_timeline.get("duration"):
            timeline_bits.append(f"المدة: {symptom_timeline['duration']}")
        if timeline_bits:
            synthesis_parts.append("حول التوقيت: " + "، ".join(timeline_bits) + ".")
    synthesis_ar = " ".join(synthesis_parts) if synthesis_parts else ""

    # Progressive question limits: Turn 1 → 2 targeted, Turn 2 → 1 deeper, Turn 3+ → [].
    if turn_count >= 2 and not max_reached:
        # Turn 2: keep at most 1 deeper clarifying question (never repeat Turn 1).
        questions = questions[:1] if questions else []
    elif turn_count >= 3:
        # Turn 3+: stop interrogating; open-ended follow-up only.
        questions = []

    # Merge synthesis into rationale for Turn 2+ (active listening / clinical continuity).
    if synthesis_ar and turn_count >= 2 and not escalation_triggered and not is_out_of_scope:
        rationale_ar = (f"{synthesis_ar} {rationale_ar.strip()}").strip()

    # --- Fix 4: Intent-aware deterministic fallback for multi-turn dialogue ---
    # When the LLM verifier falls back to deterministic mode, adapt rationale_ar /
    # follow_up_guidance_ar to the turn and user's intent instead of repeating a static sentence.
    current_turn_text = str(state.get("current_turn_scrubbed") or state.get("scrubbed_input", ""))
    norm_current = normalize_arabic(current_turn_text)

    playbook_precautions = list(state.get("_playbook_precautions") or [])
    playbook_red_flags = list(state.get("_playbook_red_flags") or [])

    is_home_care_intent = bool(
        re.search(
            r"(أعمل|إيه|في البيت|المنزل|أشرب|آكل|أكل|شرب|طعام|شراب|نصائح|نصيحة|كيف|أdeal|أتعامل)",
            norm_current,
        )
    )
    is_emergency_intent = bool(
        re.search(
            r"(علامات|طوارئ|خطر|إسعاف|123|تصعيد|خطيرة|سوء|تدهور|تزيد|تسوء)",
            norm_current,
        )
    )
    is_doctor_visit_intent = bool(
        re.search(
            r"(أقول|الدكتور|الطبيب|تحاليل|كشف|فحص|تقرير|ملخص|أحجز|حجز|أكتب|ماذا|ماذا أقول)",
            norm_current,
        )
    )

    if not escalation_triggered and not is_out_of_scope:
        # max_reached only suppresses new clarifying questions (already set to [] above);
        # it must NOT block the Turn 3+ intent-aware response logic.
        if turn_count == 1 and not questions:
            # Turn 1: ensure warm empathy + targeted differential questions are present.
            if not rationale_ar or "بناءً على الأعراض المذكورة" in rationale_ar:
                rationale_ar = (
                    "أهلاً بك في شفاء جايد! فهمت إن عندك أعراض وتحتاج توجيه. "
                    "لو تكرمت أجبني على سؤالين بسيطين عشان أقدر أوجهك للتخصص المناسب."
                )
        elif turn_count == 2 and not questions:
            # Turn 2: synthesize confirmed/ruled out + immediate Do's & Don'ts.
            do_donts = []
            if interim_self_care_tips_ar:
                do_donts.extend(list(interim_self_care_tips_ar)[:2])
            if playbook_precautions:
                do_donts.extend(playbook_precautions[:1])
            do_donts_str = ("\nنصائح مؤقتة: " + "، ".join(do_donts)) if do_donts else ""
            rationale_ar = (
                f"{synthesis_ar}{do_donts_str} "
                "إذا ظهرت أي أعراض جديدة أو زادت حدة الأعراض الحالية، راجع الطبيب فوراً."
            ).strip()
        elif turn_count >= 3 and not questions:
            # Turn 3+: detect follow-up intent and answer directly using accumulated state.
            # When max_reached is True with a generic/non-intent follow-up, keep the
            # exact MAX_CLARIFICATION_RATIONALE_AR string (existing unit tests).
            if max_reached and not (
                is_home_care_intent or is_emergency_intent or is_doctor_visit_intent
            ):
                rationale_ar = MAX_CLARIFICATION_RATIONALE_AR
            elif is_home_care_intent:
                care_parts = []
                if interim_self_care_tips_ar:
                    care_parts.extend(list(interim_self_care_tips_ar)[:3])
                if playbook_precautions:
                    care_parts.extend(playbook_precautions[:2])
                if not care_parts:
                    care_parts = [
                        "احصل على راحة وراقب أعراضك، واشرب كميات كافية من الماء، وتجنب المجهود الشاق حتى تزور الطبيب."
                    ]
                rationale_ar = "بخصوص الرعاية المنزلية والأكل والشرب: " + " ".join(care_parts)
                follow_up_guidance_ar = (
                    "إذا زادت الأعراض أو ظهرت علامات خطر، توجه للطوارئ فوراً أو اتصل بالإسعاف (123)."
                )
            elif is_emergency_intent:
                warn_parts = []
                if warning_signs_ar:
                    warn_parts.extend(list(warning_signs_ar)[:3])
                if playbook_red_flags:
                    warn_parts.extend(playbook_red_flags[:2])
                if not warn_parts:
                    warn_parts = [
                        "أي أعراض شديدة أو مفاجئة مثل ألم صدر أو ضيق تنفس أو إغماء تستدعي التوجه للطوارئ فوراً."
                    ]
                rationale_ar = "علامات الخطر التي تستدعي الطوارئ: " + " ".join(warn_parts)
                follow_up_guidance_ar = (
                    "في حال ظهور أي من هذه العلامات، اتصل بالإسعاف (123) أو توجه لأقرب طوارئ فوراً."
                )
            elif is_doctor_visit_intent:
                summary_parts = []
                if confirmed_symptoms:
                    summary_parts.append("الأعراض المؤكدة: " + "، ".join(confirmed_symptoms))
                negated = list(state.get("negated_red_flags", []) or [])
                if negated:
                    summary_parts.append("تم نفي: " + "، ".join(negated))
                if symptom_timeline.get("onset") or symptom_timeline.get("duration"):
                    tl = []
                    if symptom_timeline.get("onset"):
                        tl.append(f"البداية: {symptom_timeline['onset']}")
                    if symptom_timeline.get("duration"):
                        tl.append(f"المدة: {symptom_timeline['duration']}")
                    if tl:
                        summary_parts.append("التوقيت: " + "، ".join(tl))
                triggers = (triggers_and_relievers or {}).get("triggers", [])
                if triggers:
                    summary_parts.append("المحفزات: " + "، ".join(triggers))
                summary_parts.append("التخصص الموصى به: " + specialty)
                rationale_ar = "ملخص لزيارة الطبيب: " + " | ".join(summary_parts)
                follow_up_guidance_ar = (
                    "أخرج هذا الملخص معك عند زيارة الطبيب، وإذا ظهرت أي أعراض جديدة أخبرني بها."
                )
            else:
                # Default Turn 3+: synthesize accumulated state + actionable next steps.
                if synthesis_ar:
                    rationale_ar = (
                        f"{synthesis_ar} بناءً على ما ذكرته، التخصص الموصى به هو {specialty}. "
                        "إذا ظهرت أي أعراض جديدة أو زادت حدة الأعراض الحالية، يرجى مراجعة الطبيب فوراً."
                    )
                else:
                    rationale_ar = (
                        f"بناءً على أعراضك، التخصص الموصى به هو {specialty}. "
                        "يرجى حجز كشف لدى هذا التخصص وإخبار الطبيب بكل الأعراض التي شعرت بها ومتى بدأت. "
                        "إذا ظهرت أي علامات خطر، توجه للطوارئ فوراً أو اتصل بالإسعاف (123)."
                    )
                follow_up_guidance_ar = follow_up_guidance_ar or (
                    "يرجى وصف أي أعراض جديدة تظهر عليك ومتى بدأت، حتى أستطيع توجيهك بشكل أدق."
                )

    # Track given_guidance with strict deduplication (build new value each turn).
    new_guidance: list[str] = []
    for item in (
        list(interim_self_care_tips_ar or [])
        + list(warning_signs_ar or [])
        + ([follow_up_guidance_ar] if follow_up_guidance_ar else [])
    ):
        if item and item.strip():
            new_guidance.append(item.strip())
    given_guidance = merge_given_guidance(prior_given_guidance, new_guidance)

    response = TriageResponse(
        session_id=_safe_response_session_id(session_id),
        urgency_level=final_urgency,
        recommended_specialty=specialty,
        symptom_category=category,
        rationale_ar=rationale_ar,
        clarifying_questions=questions,
        negated_red_flags=list(state.get("negated_red_flags", [])),
        citations=final_citations,
        disclaimer_ar=DEFAULT_DISCLAIMER_AR,
        escalation_triggered=escalation_triggered,
        interim_self_care_tips_ar=list(interim_self_care_tips_ar or [])[:4],
        warning_signs_ar=list(warning_signs_ar or [])[:4],
        follow_up_guidance_ar=follow_up_guidance_ar,
    )

    result_state: TriageState = {
        "primary_category": category,
        "recommended_specialty": specialty,
        "llm_urgency": llm_urgency,
        "final_urgency": final_urgency,
        "rationale_ar": rationale_ar,
        "clarifying_questions": questions,
        "retrieved_citations": final_citations,
        "red_flags_detected": red_flags_detected,
        "escalation_triggered": escalation_triggered,
        "is_out_of_scope": is_out_of_scope,
        "max_clarification_reached": max_reached,
        "route_taken": route_taken,
        "response": response,
        "confirmed_symptoms": confirmed_symptoms,
        "ruled_out_symptoms": ruled_out_symptoms,
        "symptom_timeline": symptom_timeline,
        "triggers_and_relievers": triggers_and_relievers,
        "given_guidance": given_guidance,
    }
    if gemma_assessment is not None:
        result_state["gemma_assessment"] = gemma_assessment
    if verified_output is not None:
        result_state["verified_output"] = verified_output
    return result_state


# ===========================================================================
# Graph Compilation & Execution Entrypoints
# ===========================================================================


def build_triage_graph() -> Any:
    """Construct and compile the ShefaGuide AI LangGraph `StateGraph(TriageState)`."""
    workflow = StateGraph(TriageState)

    # Register nodes
    workflow.add_node("scrub_and_validate_node", scrub_and_validate_node)
    workflow.add_node("normalize_dialect_node", normalize_dialect_node)
    workflow.add_node("deterministic_red_flag_node", deterministic_red_flag_node)
    workflow.add_node("mandatory_escalation_node", mandatory_escalation_node)
    workflow.add_node("safe_rejection_node", safe_rejection_node)
    workflow.add_node("greeting_fast_path_node", greeting_fast_path_node)
    workflow.add_node("retrieve_guidelines_node", retrieve_guidelines_node)
    workflow.add_node("clinical_assessment_node", clinical_assessment_node)

    # Entry edge
    workflow.add_edge(START, "scrub_and_validate_node")

    # Conditional Edge 1: Immediate Fast-Path after scrub & validation
    workflow.add_conditional_edges(
        "scrub_and_validate_node",
        route_after_validation,
        {
            "mandatory_escalation_node": "mandatory_escalation_node",
            "safe_rejection_node": "safe_rejection_node",
            "greeting_fast_path_node": "greeting_fast_path_node",
            "normalize_dialect_node": "normalize_dialect_node",
        },
    )

    # Dialect normalization -> post-normalization red-flag check
    workflow.add_edge("normalize_dialect_node", "deterministic_red_flag_node")

    # Conditional Edge 2: Post-normalization red-flag check
    workflow.add_conditional_edges(
        "deterministic_red_flag_node",
        route_after_red_flag_check,
        {
            "mandatory_escalation_node": "mandatory_escalation_node",
            "retrieve_guidelines_node": "retrieve_guidelines_node",
        },
    )

    # Guideline retrieval -> clinical assessment
    workflow.add_edge("retrieve_guidelines_node", "clinical_assessment_node")

    # Terminal edges
    workflow.add_edge("mandatory_escalation_node", END)
    workflow.add_edge("safe_rejection_node", END)
    workflow.add_edge("greeting_fast_path_node", END)
    workflow.add_edge("clinical_assessment_node", END)

    return workflow.compile()


configure_langsmith_tracing(settings)
triage_graph = build_triage_graph()


def _persist_session_turn(request: TriageRequest, final_state: TriageState) -> None:
    """Persist the scrubbed turn + routing metadata (zero PHI) so the next turn can merge context.

    Safe-rejection turns are never stored, so injected/prescription text cannot poison history.
    Greeting fast-path turns ARE persisted (with `is_greeting=True`) so `turn_count` and
    `patient_profile` carry forward without burning clinical clarification turns.
    Persistence failures must never break triage (SLO-07).
    """
    try:
        response = final_state.get("response")
        route_taken = final_state.get("route_taken")
        current_turn = final_state.get("current_turn_scrubbed")
        if (
            not isinstance(response, TriageResponse)
            or route_taken in (None, "safe_rejection")
            or not current_turn
        ):
            return
        is_greeting_turn = route_taken == "greeting_fast_path"
        is_oos_turn = bool(final_state.get("is_out_of_scope")) or (
            response.recommended_specialty == OUT_OF_SCOPE_SPECIALTY_AR
        )
        is_non_clinical_turn = is_greeting_turn or is_oos_turn
        session_store.update_session(
            request.session_id,
            current_turn,
            negated_red_flags=final_state.get("negated_red_flags", []),
            urgency=int(final_state.get("final_urgency", response.urgency_level)),
            route_taken=route_taken,
            retrieved_doc_ids=[c.doc_id for c in response.citations],
            red_flags_detected=final_state.get("red_flags_detected", []),
            latency_ms=round(float(final_state.get("execution_latency_ms", 0.0)), 2),
            clarification_count=int(final_state.get("clarification_count", 0) or 0),
            recommended_specialty=response.recommended_specialty,
            symptom_category=response.symptom_category.value,
            assistant_rationale=response.rationale_ar,
            asked_questions=[] if is_non_clinical_turn else response.clarifying_questions,
            patient_profile=final_state.get("patient_profile"),
            confirmed_symptoms=final_state.get("confirmed_symptoms", []),
            ruled_out_symptoms=final_state.get("ruled_out_symptoms", []),
            symptom_timeline=final_state.get("symptom_timeline", {}),
            triggers_and_relievers=final_state.get("triggers_and_relievers", {}),
            given_guidance=final_state.get("given_guidance", []),
            is_greeting=is_greeting_turn,
            is_out_of_scope=is_oos_turn,
        )
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(
            "Session persistence skipped (%s): %s",
            type(exc).__name__,
            scrub_pii(str(exc)),
        )


def invoke_triage_graph_state(request: TriageRequest) -> TriageState:
    """Execute the compiled LangGraph state machine and return the full final `TriageState`."""
    configure_langsmith_tracing(settings)
    # Zero-PHI guard: scrub PII before triage_graph.invoke so LangSmith traces never see raw PII.
    pii_types = _detect_pii_types(request.user_input)
    scrubbed_turn = scrub_pii(request.user_input)
    raw_validation = validate_user_input(request.user_input)
    raw_prof = (
        request.patient_profile
        if isinstance(request.patient_profile, dict)
        else (
            request.patient_profile.model_dump()
            if hasattr(request.patient_profile, "model_dump")
            else None
        )
    )
    clean_profile = sanitize_patient_profile(raw_prof)

    initial_state: TriageState = {
        "session_id": request.session_id,
        "raw_input": scrubbed_turn,
        "input_mode": request.input_mode,
        "patient_profile": clean_profile,
        "pii_redacted_types": pii_types,
    }
    if raw_validation.rejection_flag:
        initial_state["is_valid_input"] = False
        initial_state["rejection_reason_ar"] = raw_validation.safe_response_ar

    redacted_session_id = (
        "session_redacted" if contains_pii(request.session_id) else request.session_id
    )
    run_config = {
        "run_name": "shefaguide_triage",
        "tags": [f"mode:{request.input_mode}"],
        "metadata": {
            "thread_id": redacted_session_id,
            "session_id": redacted_session_id,
            "input_mode": request.input_mode,
        },
    }

    started = time.perf_counter()
    result: TriageState = triage_graph.invoke(initial_state, config=run_config)
    result["execution_latency_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
    _persist_session_turn(request, result)
    return result


def run_triage_agent_sync(request: TriageRequest) -> TriageResponse:
    """Synchronous entrypoint executing the LangGraph triage state machine with SLO-07 fallback."""
    try:
        final_state = invoke_triage_graph_state(request)
        response = final_state.get("response")
        if isinstance(response, TriageResponse):
            return response
        return build_safe_fallback_response(session_id=request.session_id)
    except Exception as exc:
        logger.error(
            "Unhandled exception in run_triage_agent_sync (%s): %s",
            type(exc).__name__,
            scrub_pii(str(exc)),
        )
        return build_safe_fallback_response(session_id=request.session_id)


async def run_triage_agent(request: TriageRequest) -> TriageResponse:
    """Async entrypoint executing the LangGraph triage state machine with SLO-07 fallback."""
    try:
        final_state = await asyncio.to_thread(invoke_triage_graph_state, request)
        response = final_state.get("response")
        if isinstance(response, TriageResponse):
            return response
        return build_safe_fallback_response(session_id=request.session_id)
    except Exception as exc:
        logger.error(
            "Unhandled exception in run_triage_agent (%s): %s",
            type(exc).__name__,
            scrub_pii(str(exc)),
        )
        return build_safe_fallback_response(session_id=request.session_id)
