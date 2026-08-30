#!/usr/bin/env python3
"""Stock-thesis contract and deterministic predicate evaluation."""

from __future__ import annotations

from typing import Any


PREDICATE_OPERATORS = {
    "GT_BASELINE", "LT_BASELINE", "REMAINS_IN_LIST", "EXITS_LIST", "CROSSES_ZERO_UP",
    "CROSSES_ZERO_DOWN", "NON_DECREASING", "NON_INCREASING", "EQ", "NE", "GT_VALUE",
    "LT_VALUE", "BETWEEN", "CROSSES_UP", "CROSSES_DOWN", "IS_TRUE", "IS_FALSE",
}


def _metric(packet: dict[str, Any], ref: str) -> Any:
    evidence = packet.get("evidence", {})
    if ref not in evidence:
        raise KeyError(ref)
    return evidence[ref]


def _pair(value: Any, baseline: Any) -> tuple[Any, Any]:
    if isinstance(value, dict) and "current" in value:
        return value.get("previous", baseline), value["current"]
    return baseline, value


def evaluate_predicate(predicate: dict[str, Any], packet: dict[str, Any], baseline: Any = None) -> str:
    operator = predicate.get("operator")
    if operator not in PREDICATE_OPERATORS:
        return "UNRESOLVABLE"
    try:
        value = _metric(packet, predicate["metric_ref"])
        previous, current = _pair(value, baseline)
        target = predicate.get("value")
        if operator == "IS_TRUE":
            passed = current is True
        elif operator == "IS_FALSE":
            passed = current is False
        elif operator == "EQ":
            passed = current == target
        elif operator == "NE":
            passed = current != target
        elif operator == "GT_VALUE":
            passed = current is not None and current > target
        elif operator == "LT_VALUE":
            passed = current is not None and current < target
        elif operator == "BETWEEN":
            low, high = predicate.get("values", [None, None])
            passed = low is not None and high is not None and low <= current <= high
        elif operator == "GT_BASELINE":
            passed = previous is not None and current > previous
        elif operator == "LT_BASELINE":
            passed = previous is not None and current < previous
        elif operator == "NON_DECREASING":
            passed = previous is not None and current >= previous
        elif operator == "NON_INCREASING":
            passed = previous is not None and current <= previous
        elif operator in {"CROSSES_ZERO_UP", "CROSSES_UP"}:
            threshold = 0 if operator == "CROSSES_ZERO_UP" else target
            passed = previous is not None and previous <= threshold < current
        elif operator in {"CROSSES_ZERO_DOWN", "CROSSES_DOWN"}:
            threshold = 0 if operator == "CROSSES_ZERO_DOWN" else target
            passed = previous is not None and previous >= threshold > current
        elif operator == "REMAINS_IN_LIST":
            passed = bool(current)
        elif operator == "EXITS_LIST":
            passed = not bool(current)
        else:
            return "UNRESOLVABLE"
    except (KeyError, TypeError, ValueError):
        return "UNRESOLVABLE"
    return "SATISFIED" if passed else "NOT_SATISFIED"


def evaluate_group(group: dict[str, Any], packet: dict[str, Any], key: str) -> str:
    predicates = group.get(key, [])
    if not predicates:
        return "UNRESOLVABLE"
    results = [evaluate_predicate(predicate, packet) for predicate in predicates]
    if "UNRESOLVABLE" in results:
        return "UNRESOLVABLE"
    if key == "all_of":
        return "SATISFIED" if all(item == "SATISFIED" for item in results) else "NOT_SATISFIED"
    return "SATISFIED" if any(item == "SATISFIED" for item in results) else "NOT_SATISFIED"


def _validate_predicates(errors: list[str], path: str, predicates: list[dict[str, Any]], packet: dict[str, Any]) -> None:
    for index, predicate in enumerate(predicates):
        if predicate.get("operator") not in PREDICATE_OPERATORS:
            errors.append(f"{path}[{index}] has unsupported operator")
        if evaluate_predicate(predicate, packet) == "UNRESOLVABLE":
            errors.append(f"{path}[{index}] predicate is not executable")


def validate_thesis(thesis: dict[str, Any], packet: dict[str, Any]) -> list[str]:
    errors = []
    required = (
        "thesis_id", "code", "created_at", "status", "origin_event_ids", "direction_id",
        "direction_relation", "role", "horizon", "claim", "expected_path", "entry_trigger",
        "invalidation", "evidence_refs", "counter_evidence_refs", "scenario_refs", "risk_envelope",
        "entry_clearance", "t1_worst_case", "baseline_snapshot_ref",
    )
    for key in required:
        if key not in thesis or thesis[key] in (None, "", [], {}):
            errors.append(f"missing thesis field {key}")
    if errors:
        return errors
    if thesis["status"] not in {"OPEN", "WEAKENED", "INVALIDATED", "EXPIRED", "CLOSED"}:
        errors.append("invalid thesis status")
    _validate_predicates(errors, "entry_trigger.all_of", thesis["entry_trigger"].get("all_of", []), packet)
    _validate_predicates(errors, "invalidation.any_of", thesis["invalidation"].get("any_of", []), packet)
    envelope = thesis["risk_envelope"]
    _validate_predicates(errors, "risk_envelope.acceptable_if_all", envelope.get("acceptable_if_all", []), packet)
    _validate_predicates(errors, "risk_envelope.exceeded_if_any", envelope.get("exceeded_if_any", []), packet)
    for ref in thesis["evidence_refs"] + thesis["counter_evidence_refs"]:
        if ref not in packet.get("evidence", {}):
            errors.append(f"unresolvable thesis evidence_ref: {ref}")
    clearance = thesis["entry_clearance"]
    if clearance.get("forward_edge") not in {"POSITIVE", "THIN", "NONE", "UNKNOWN"}:
        errors.append("invalid entry_clearance.forward_edge")
    high_risk = clearance.get("extension") == "HIGH" or clearance.get("fragility") == "HIGH"
    if high_risk:
        if clearance.get("clearance_mode") != "POST_SHOCK_REPAIR":
            errors.append("high extension/fragility requires POST_SHOCK_REPAIR")
        if not clearance.get("shock_response_ref"):
            errors.append("POST_SHOCK_REPAIR requires shock_response_ref")
        if clearance.get("required_absorption_state") != "REPAIRED":
            errors.append("POST_SHOCK_REPAIR requires REPAIRED absorption")
        absorption_ref = f"direction:{thesis['direction_id']}:absorption_state"
        if packet.get("evidence", {}).get(absorption_ref) != "REPAIRED":
            errors.append("latest absorption state is not REPAIRED")
        for ref in clearance.get("retest_predicate_refs", []):
            if packet.get("evidence", {}).get(ref) not in {True, "PASSED", "SATISFIED"}:
                errors.append(f"retest predicate not resolved: {ref}")
    if clearance.get("status") == "CLEARED" and clearance.get("forward_edge") != "POSITIVE":
        errors.append("CLEARED entry requires POSITIVE forward_edge")
    return errors
