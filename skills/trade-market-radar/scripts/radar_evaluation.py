#!/usr/bin/env python3
"""Validate structured V2 LLM evaluations against their frozen packet."""

from __future__ import annotations

from typing import Any

from radar_thesis import PREDICATE_OPERATORS


_TEMPERATURES = {"ATTACK", "NEUTRAL", "DEFEND", "UNKNOWN"}
_CONFIDENCE = {"HIGH", "MEDIUM", "LOW", "INVALID"}
_CYCLE = {"START", "GROW", "RUSH", "FADE", "EBB"}
_CYCLE_ORDER = {value: index for index, value in enumerate(("START", "GROW", "RUSH", "FADE", "EBB"))}
_STRUCTURE = {"UP", "RANGE", "DOWN", "UNKNOWN"}
_SENTIMENT = {"HOT", "NORMAL", "ICE", "UNKNOWN"}
_TRADABILITY = {"TRADABLE", "LIMITED", "NO_ENTRY", "UNKNOWN"}
_FLAT = {"WATCH", "PROBE", "PARTICIPATE", "AVOID", "UNKNOWN"}
_HOLDER = {"HOLD", "REDUCE", "EXIT", "WATCH", "UNKNOWN"}
_REVIEW_SIGNAL_KINDS = {"NO_ACTION"}
_INTENT = {"ACCUMULATION", "TESTING", "MARKUP", "DISTRIBUTION", "EXIT", "UNKNOWN"}
_INTENT_CHANGE = {"NEW", "STRENGTHENING", "WEAKENING", "REVERSAL", "INVALIDATED", "UNCHANGED"}
_INTENT_STAGE = {"EARLY", "DEVELOPING", "ACCELERATING", "OVEREXTENDED", "EXHAUSTED", "UNKNOWN"}
_REALIZATION = {"EARLY", "PARTIAL", "FULL", "UNKNOWN"}
_SECTOR_STATE = {"ENTERING", "EXPANDING", "DIVERGING", "EXITING", "UNKNOWN"}
_BASELINE_RELATION = {"CONFIRMS", "STRONGER_THAN_EXPECTED", "WEAKER_THAN_EXPECTED", "DIVERGES", "INVALIDATES", "NEW", "UNAVAILABLE"}
_PRICE_BEHAVIOR = {"PULL_UP", "HOLDING_HIGH", "ROTATION", "DOWN_PRESS", "BREAKDOWN", "UNKNOWN"}
_ENVIRONMENT_RELATION = {"MARKET_FOLLOWING", "SECTOR_CONFIRMED", "STOCK_SPECIFIC", "COUNTER_TREND_SUPPORT", "COUNTER_TREND_HOLDING_HIGH", "UNKNOWN"}
_TIME_HORIZON = {"INTRADAY_SHORT", "INTRADAY_PERSISTENT", "CROSS_DAY_HYPOTHESIS", "UNKNOWN"}
_ENTRY_STANCE = {"BUY_NOW", "WAIT_TRIGGER", "NO_CHASE", "AVOID", "UNKNOWN_ACTION"}
_HOLDER_STANCE_V4 = {"HOLD", "HOLD_TIGHT", "REDUCE", "EXIT", "UNKNOWN_ACTION"}
_HYPOTHESIS_STATUS = {"SUSPECTED", "STRENGTHENING", "CONFIRMED", "WEAKENING", "REJECTED"}


def resolve_evidence_ref(ref: str, packet: dict[str, Any]) -> Any:
    evidence = packet.get("evidence", {})
    if ref not in evidence:
        raise KeyError(ref)
    return evidence[ref]


def _all_refs(value: Any) -> list[str]:
    refs = []
    if isinstance(value, list):
        for item in value:
            refs.extend(_all_refs(item))
    elif isinstance(value, dict):
        for key, item in value.items():
            if key.endswith("_refs") and isinstance(item, list):
                refs.extend(str(ref) for ref in item)
            elif key == "metric_ref" and isinstance(item, str):
                refs.append(item)
            else:
                refs.extend(_all_refs(item))
    return refs


def _enum(errors: list[str], path: str, value: Any, allowed: set[str]) -> None:
    if value not in allowed:
        errors.append(f"{path} has invalid value {value!r}")


def _validate_v3(evaluation: dict[str, Any], packet: dict[str, Any]) -> list[str]:
    """Validate the compact main-intent contract without legacy NO_ACTION output."""
    errors: list[str] = []
    required = (
        "evaluation_schema_version", "evaluation_id", "frame_id", "system_version_id",
        "source_packet_ref", "frame_time", "health_status", "decision_mode", "environment",
        "changes", "sector_states", "stock_intents", "stock_decisions",
    )
    for key in required:
        if key not in evaluation:
            errors.append(f"missing required field {key}")
    if errors:
        return errors
    identity = {
        "frame_id": packet.get("basis_frame_id"),
        "system_version_id": packet.get("system_version_id"),
        "source_packet_ref": packet.get("packet_id"),
        "health_status": packet.get("evaluation_health", {}).get("status"),
    }
    for key, expected in identity.items():
        if evaluation.get(key) != expected:
            errors.append(f"{key} mismatch: expected {expected!r}")
    mode = packet.get("action_authorization", {}).get("decision_mode")
    if mode and evaluation.get("decision_mode") != mode:
        errors.append(f"decision_mode mismatch: expected {mode!r}")
    environment = evaluation.get("environment") or {}
    _enum(errors, "environment.temperature", environment.get("temperature"), _TEMPERATURES)
    _enum(errors, "environment.confidence", environment.get("confidence"), _CONFIDENCE)
    _enum(errors, "environment.baseline_relation", environment.get("baseline_relation"), _BASELINE_RELATION)
    if not environment.get("summary"):
        errors.append("environment.summary is required")
    for ref in sorted(set(_all_refs(evaluation))):
        try:
            resolve_evidence_ref(ref, packet)
        except KeyError:
            errors.append(f"unresolvable evidence_ref: {ref}")
    if evaluation.get("stock_decisions"):
        errors.append("V3 main-intent evaluation cannot publish stock_decisions")
    if len(evaluation.get("sector_states", [])) > 3:
        errors.append("V3 allows at most 3 sector_states")
    if len(evaluation.get("stock_intents", [])) > 6:
        errors.append("V3 allows at most 6 stock_intents")
    if evaluation.get("health_status") == "INVALID":
        if environment.get("temperature") != "UNKNOWN":
            errors.append("INVALID environment temperature must be UNKNOWN")
        if environment.get("confidence") != "INVALID":
            errors.append("INVALID environment confidence must be INVALID")
        if evaluation.get("sector_states") or evaluation.get("stock_intents"):
            errors.append("INVALID V3 evaluation must not contain sector or stock conclusions")
        return errors
    for index, sector in enumerate(evaluation.get("sector_states", [])):
        path = f"sector_states[{index}]"
        for key in ("sector_id", "funding_state", "summary", "confidence", "evidence_refs"):
            if sector.get(key) in (None, "", [], {}):
                errors.append(f"{path}: missing field {key}")
        _enum(errors, path + ".funding_state", sector.get("funding_state"), _SECTOR_STATE)
        _enum(errors, path + ".confidence", sector.get("confidence"), _CONFIDENCE - {"INVALID"})
        _enum(errors, path + ".baseline_relation", sector.get("baseline_relation", "UNAVAILABLE"), _BASELINE_RELATION)
        if not sector.get("counter_evidence_refs") and not sector.get("counter_evidence_note"):
            errors.append(f"{path}: counter evidence or explicit absence note required")
    for index, intent in enumerate(evaluation.get("stock_intents", [])):
        path = f"stock_intents[{index}]"
        for key in (
            "code", "intent", "change", "first_detected_at", "stage", "price_realization",
            "confidence", "summary", "evidence_refs", "next_observation", "invalidation",
        ):
            if intent.get(key) in (None, "", [], {}):
                errors.append(f"{path}: missing field {key}")
        _enum(errors, path + ".intent", intent.get("intent"), _INTENT)
        _enum(errors, path + ".change", intent.get("change"), _INTENT_CHANGE)
        _enum(errors, path + ".stage", intent.get("stage"), _INTENT_STAGE)
        _enum(errors, path + ".price_realization", intent.get("price_realization"), _REALIZATION)
        _enum(errors, path + ".confidence", intent.get("confidence"), _CONFIDENCE - {"INVALID"})
        if not intent.get("counter_evidence_refs") and not intent.get("counter_evidence_note"):
            errors.append(f"{path}: counter evidence or explicit absence note required")
    return errors


def _validate_v4(evaluation: dict[str, Any], packet: dict[str, Any]) -> list[str]:
    """V4 adds environment attribution, bounded hypotheses and action signals."""
    errors = _validate_v3(evaluation, packet)
    if errors:
        return errors
    for index, intent in enumerate(evaluation.get("stock_intents", [])):
        path = f"stock_intents[{index}]"
        for key in ("price_behavior", "environment_relation", "time_horizon", "entry_stance", "holder_stance", "action_window"):
            if intent.get(key) in (None, "", [], {}):
                errors.append(f"{path}: missing field {key}")
        _enum(errors, path + ".price_behavior", intent.get("price_behavior"), _PRICE_BEHAVIOR)
        _enum(errors, path + ".environment_relation", intent.get("environment_relation"), _ENVIRONMENT_RELATION)
        _enum(errors, path + ".time_horizon", intent.get("time_horizon"), _TIME_HORIZON)
        _enum(errors, path + ".entry_stance", intent.get("entry_stance"), _ENTRY_STANCE)
        _enum(errors, path + ".holder_stance", intent.get("holder_stance"), _HOLDER_STANCE_V4)
        hypothesis = intent.get("leading_hypothesis")
        if hypothesis:
            for key in ("pattern", "status", "summary", "confirmation", "invalidation", "deadline"):
                if hypothesis.get(key) in (None, "", [], {}):
                    errors.append(f"{path}.leading_hypothesis: missing field {key}")
            _enum(errors, path + ".leading_hypothesis.status", hypothesis.get("status"), _HYPOTHESIS_STATUS)
        if intent.get("entry_stance") == "BUY_NOW" and intent.get("price_realization") == "FULL":
            errors.append(f"{path}: BUY_NOW cannot use FULL price realization")
        if intent.get("entry_stance") == "BUY_NOW" and intent.get("intent") in {"DISTRIBUTION", "EXIT", "UNKNOWN"}:
            errors.append(f"{path}: BUY_NOW conflicts with current intent")
    return errors


def validate_evaluation(evaluation: dict[str, Any], packet: dict[str, Any],
                        prior_state: dict[str, Any] | None = None) -> list[str]:
    if evaluation.get("evaluation_schema_version") == 4:
        return _validate_v4(evaluation, packet)
    if evaluation.get("evaluation_schema_version") == 3:
        return _validate_v3(evaluation, packet)
    errors = []
    required = (
        "evaluation_schema_version", "evaluation_id", "frame_id", "system_version_id",
        "source_packet_ref", "frame_time", "health_status", "decision_mode", "environment",
        "directions", "stock_decisions", "hypotheses", "review_signals",
    )
    for key in required:
        if key not in evaluation:
            errors.append(f"missing required field {key}")
    if errors:
        return errors
    if evaluation["evaluation_schema_version"] != 2:
        errors.append("evaluation_schema_version must be 2")
    identity = {
        "frame_id": packet.get("basis_frame_id"),
        "system_version_id": packet.get("system_version_id"),
        "source_packet_ref": packet.get("packet_id"),
        "health_status": packet.get("evaluation_health", {}).get("status"),
    }
    for key, expected in identity.items():
        if evaluation.get(key) != expected:
            errors.append(f"{key} mismatch: expected {expected!r}")
    packet_mode = packet.get("action_authorization", {}).get("decision_mode")
    if packet_mode and evaluation.get("decision_mode") != packet_mode:
        errors.append(f"decision_mode mismatch: expected {packet_mode!r}")

    environment = evaluation.get("environment", {})
    _enum(errors, "environment.temperature", environment.get("temperature"), _TEMPERATURES)
    _enum(errors, "environment.confidence", environment.get("confidence"), _CONFIDENCE)
    for ref in sorted(set(_all_refs(evaluation))):
        try:
            resolve_evidence_ref(ref, packet)
        except KeyError:
            errors.append(f"unresolvable evidence_ref: {ref}")

    health_status = evaluation.get("health_status")
    if health_status == "INVALID":
        if environment.get("temperature") != "UNKNOWN":
            errors.append("INVALID environment temperature must be UNKNOWN")
        if environment.get("confidence") != "INVALID":
            errors.append("INVALID environment confidence must be INVALID")
        if evaluation.get("directions"):
            errors.append("INVALID directions must be empty")
        if evaluation.get("hypotheses"):
            errors.append("INVALID hypotheses must be empty")

    open_hypothesis_directions = {
        item.get("direction_id") for item in evaluation.get("hypotheses", [])
        if item.get("status", "OPEN") == "OPEN"
    }
    for index, hypothesis in enumerate(evaluation.get("hypotheses", [])):
        path = f"hypotheses[{index}]"
        required_hypothesis = (
            "hypothesis_id", "direction_id", "claim", "created_at", "baseline_ref",
            "predicate", "deadline", "display_condition", "status",
        )
        for key in required_hypothesis:
            if hypothesis.get(key) in (None, "", [], {}):
                errors.append(f"{path}: missing hypothesis field {key}")
        predicate = hypothesis.get("predicate", {})
        if predicate.get("operator") not in PREDICATE_OPERATORS:
            errors.append(f"{path}.predicate has unsupported operator")
        baseline_ref = hypothesis.get("baseline_ref")
        if baseline_ref and baseline_ref not in packet.get("evidence", {}):
            errors.append(f"unresolvable evidence_ref: {baseline_ref}")
    for index, direction in enumerate(evaluation.get("directions", [])):
        path = f"directions[{index}]"
        _enum(errors, path + ".cycle_phase", direction.get("cycle_phase"), _CYCLE)
        _enum(errors, path + ".structure", direction.get("structure"), _STRUCTURE)
        _enum(errors, path + ".sentiment", direction.get("sentiment"), _SENTIMENT)
        _enum(errors, path + ".confidence", direction.get("confidence"), _CONFIDENCE - {"INVALID"})
        _enum(errors, path + ".tradability", direction.get("tradability"), _TRADABILITY)
        _enum(errors, path + ".flat_stance", direction.get("flat_stance"), _FLAT)
        _enum(errors, path + ".holder_stance", direction.get("holder_stance"), _HOLDER)
        stance = direction.get("flat_stance")
        if direction.get("tradability") == "NO_ENTRY" and stance in {"PROBE", "PARTICIPATE"}:
            errors.append(f"{path}: NO_ENTRY cannot use {stance}")
        if direction.get("sentiment") == "ICE" and stance == "PARTICIPATE":
            errors.append(f"{path}: ICE cannot use PARTICIPATE")
        if stance in {"PROBE", "PARTICIPATE"} and direction.get("direction_id") not in open_hypothesis_directions:
            errors.append(f"{path}: {stance} requires an open hypothesis")
        if health_status == "DEGRADED" and stance in {"PROBE", "PARTICIPATE"}:
            errors.append(f"{path}: DEGRADED new direction cannot exceed WATCH")
        if not direction.get("evidence_refs"):
            errors.append(f"{path}: non-UNKNOWN direction requires supporting evidence")
        if not direction.get("counter_evidence_refs") and not direction.get("counter_evidence_note"):
            errors.append(f"{path}: counter evidence or explicit absence note required")
        if not direction.get("limitations"):
            errors.append(f"{path}: at least one limitation or invalidation condition required")
        transition = direction.get("transition", {})
        before, after = transition.get("from"), transition.get("to")
        if before in _CYCLE_ORDER and after in _CYCLE_ORDER and abs(_CYCLE_ORDER[before] - _CYCLE_ORDER[after]) >= 2:
            if not direction.get("transition_reason_refs"):
                errors.append(f"{path}: multi-stage transition requires transition_reason_refs")

    directions_requiring_review = {
        item.get("direction_id") for item in evaluation.get("directions", [])
        if item.get("flat_stance") in {"WATCH", "AVOID"}
    }
    reviewed_directions = set()
    for index, signal in enumerate(evaluation.get("review_signals", [])):
        path = f"review_signals[{index}]"
        for key in (
            "signal_id", "signal_kind", "direction_id", "effective_at", "source_frame_id",
            "summary", "confirmation_predicate", "invalidation_predicate", "deadline",
        ):
            if signal.get(key) in (None, "", [], {}):
                errors.append(f"{path}: missing field {key}")
        _enum(errors, path + ".signal_kind", signal.get("signal_kind"), _REVIEW_SIGNAL_KINDS)
        if signal.get("source_frame_id") != packet.get("basis_frame_id"):
            errors.append(f"{path}: source_frame_id mismatch")
        if signal.get("effective_at") != evaluation.get("frame_time"):
            errors.append(f"{path}: effective_at must equal frame_time")
        if signal.get("direction_id") not in {item.get("direction_id") for item in evaluation.get("directions", [])}:
            errors.append(f"{path}: direction_id is not evaluated in this frame")
        for predicate_key in ("confirmation_predicate", "invalidation_predicate"):
            predicate = signal.get(predicate_key, {})
            if predicate.get("operator") not in PREDICATE_OPERATORS:
                errors.append(f"{path}.{predicate_key} has unsupported operator")
            if not predicate.get("metric_ref"):
                errors.append(f"{path}.{predicate_key} missing metric_ref")
        reviewed_directions.add(signal.get("direction_id"))
    missing_reviews = directions_requiring_review - reviewed_directions
    if health_status != "INVALID" and missing_reviews:
        errors.append("WATCH/AVOID directions require a NO_ACTION review signal: " + ", ".join(sorted(missing_reviews)))

    mode = evaluation.get("decision_mode")
    authorization = packet.get("action_authorization", {})
    auth_keys = {
        "ENTRY_WATCH": "can_publish_entry_watch", "ENTRY_READY": "can_publish_entry_ready",
        "HOLD": "can_publish_hold", "REDUCE": "can_publish_reduce", "EXIT": "can_publish_exit",
        "LOCKED_RISK": "can_publish_locked_risk",
    }
    for index, decision in enumerate(evaluation.get("stock_decisions", [])):
        action = decision.get("action", decision.get("proposed_action"))
        path = f"stock_decisions[{index}]"
        proposal_fields = (
            "action_proposal_id", "basis_frame_id", "evaluation_ready_at", "code",
            "thesis_id", "perspective", "position_scope", "expires_at",
        )
        for key in proposal_fields:
            if decision.get(key) in (None, "", [], {}):
                errors.append(f"{path}: missing proposal field {key}")
        if decision.get("basis_frame_id") not in (None, packet.get("basis_frame_id")):
            errors.append(f"{path}: basis_frame_id mismatch")
        auth_key = auth_keys.get(action)
        if auth_key and authorization.get(auth_key) is not True:
            errors.append(f"stock_decisions[{index}]: action {action} is not authorized")
        if action == "LOCKED_RISK" and mode != "PORTFOLIO_AWARE":
            errors.append(f"stock_decisions[{index}]: SIGNAL_ONLY cannot publish LOCKED_RISK")
        if decision.get("perspective") == "HYPOTHETICAL_HOLDER" and decision.get("position_scope") != "CONDITIONAL":
            errors.append(f"stock_decisions[{index}]: hypothetical holder must be CONDITIONAL")
        if action == "ENTRY_READY":
            for key in ("commit_guard", "signal_risk_policy_ref", "t1_risk"):
                if decision.get(key) in (None, "", [], {}):
                    errors.append(f"{path}: missing proposal field {key}")
            predicates = decision.get("commit_guard", {}).get("all_of", [])
            if not predicates:
                errors.append(f"{path}: commit_guard.all_of must not be empty")
            for predicate_index, predicate in enumerate(predicates):
                if predicate.get("operator") not in PREDICATE_OPERATORS:
                    errors.append(
                        f"{path}.commit_guard.all_of[{predicate_index}] has unsupported operator"
                    )
    return errors
