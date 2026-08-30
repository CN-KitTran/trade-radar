#!/usr/bin/env python3
"""Two-pass signal review safeguards and deterministic path settlement."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from radar_storage import atomic_write_json, canonical_json_bytes, read_verified_json


SH = ZoneInfo("Asia/Shanghai")
_BLIND_FORBIDDEN_KEYS = {
    "mfe", "mae", "mfe_pct", "mae_pct", "path_outcome", "signal_outcome",
    "outcome_sentinel", "d0_close", "d1_0925", "d1_1000", "d1_close",
    "future_path", "mechanical_settlement",
}


def _time(value: str | datetime) -> datetime:
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("review timestamps must be timezone-aware")
    return result


def _find_forbidden(value: Any, path: str = "") -> list[str]:
    found = []
    if isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_find_forbidden(item, f"{path}[{index}]"))
    elif isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else key
            if key.lower() in _BLIND_FORBIDDEN_KEYS or key.lower().startswith("d1_"):
                found.append(child)
            found.extend(_find_forbidden(item, child))
    return found


def build_blind_review_packet(signal: dict[str, Any], artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    cutoff = _time(signal["effective_at"])
    safe_artifacts = []
    for artifact in artifacts:
        observed = artifact.get("observed_at") or artifact.get("generated_at")
        if not observed or _time(observed) > cutoff:
            raise ValueError(f"lookahead artifact after effective_at: {artifact.get('artifact_id')}")
        forbidden = _find_forbidden(artifact)
        if forbidden:
            raise ValueError("blind review artifact contains future outcome fields: " + ", ".join(forbidden))
        safe_artifacts.append(artifact)
    return {
        "packet_schema_version": 2,
        "mode": "DAILY_REVIEW",
        "review_phase": "BLIND_PROCESS_REVIEW",
        "signal_id": signal["signal_id"],
        "packet_cutoff_at": cutoff.isoformat(),
        "signal_at_cutoff": dict(signal),
        "pre_outcome_artifacts": sorted(safe_artifacts, key=lambda item: (item.get("observed_at", ""), item.get("artifact_id", ""))),
        "forbidden_field_policy": "blind-review-v1",
    }


def freeze_process_review(review: dict[str, Any], day_dir: Path | str) -> Path:
    if review.get("review_phase") != "BLIND_PROCESS_REVIEW":
        raise ValueError("process review must use BLIND_PROCESS_REVIEW")
    if review.get("process_verdict") not in {"PASS", "FAIL", "INCONCLUSIVE", "UNSCORABLE"}:
        raise ValueError("invalid process_verdict")
    frozen = dict(review)
    frozen["frozen_at"] = datetime.now(SH).isoformat()
    hash_basis = dict(frozen)
    hash_basis.pop("output_hash", None)
    frozen["output_hash"] = "sha256:" + hashlib.sha256(canonical_json_bytes(hash_basis)).hexdigest()
    path = Path(day_dir) / "reviews" / "blind" / f"{review['review_id']}.json"
    atomic_write_json(path, frozen)
    return path


def settle_signal_path(signal: dict[str, Any], observations: list[dict[str, Any]]) -> dict[str, Any]:
    reference = signal.get("reference_price")
    is_no_action = signal.get("signal_kind") == "NO_ACTION"
    if not observations or (not is_no_action and reference in (None, 0)):
        return {"scoreability": "UNVERIFIABLE", "signal_outcome": "UNVERIFIABLE", "path_outcome": "INCONCLUSIVE"}
    if is_no_action:
        has_predicates = signal.get("confirmation_predicate") and signal.get("invalidation_predicate")
    else:
        has_predicates = signal.get("confirmation_predicate_ref") and signal.get("invalidation_predicate_ref")
    if not has_predicates:
        return {"scoreability": "UNSCORABLE", "signal_outcome": "UNSCORABLE", "path_outcome": "INCONCLUSIVE"}

    ordered = sorted(observations, key=lambda item: (_time(item["at"]), str(item.get("observation_id", ""))))
    returns = [] if is_no_action else [(float(item["price"]) / float(reference) - 1) * 100 for item in ordered]
    mfe = max(returns) if returns else None
    mae = min(returns) if returns else None
    first_confirmation = next((item for item in ordered if item.get("confirmation") is True), None)
    first_invalidation = next((item for item in ordered if item.get("invalidation") is True), None)
    if first_confirmation and first_invalidation:
        first_hit = "CONFIRMATION" if _time(first_confirmation["at"]) < _time(first_invalidation["at"]) else "INVALIDATION"
    elif first_confirmation:
        first_hit = "CONFIRMATION"
    elif first_invalidation:
        first_hit = "INVALIDATION"
    else:
        first_hit = "NEITHER"

    recovered = False
    recovery_time = None
    if first_invalidation:
        invalidated_at = _time(first_invalidation["at"])
        recovery = next(
            (item for item in ordered
             if _time(item["at"]) > invalidated_at
             and (item.get("confirmation") is True or (
                 not is_no_action and float(item["price"]) >= float(reference)
             ))),
            None,
        )
        if recovery:
            recovered = True
            recovery_time = recovery.get("trading_minutes")

    if first_hit == "CONFIRMATION":
        path_outcome, signal_outcome = "FAVORABLE_FIRST", "VALID"
    elif first_hit == "INVALIDATION" and recovered:
        path_outcome, signal_outcome = "ADVERSE_FIRST_RECOVERED", "FALSE"
    elif first_hit == "INVALIDATION":
        path_outcome, signal_outcome = "ADVERSE_UNRECOVERED", "FALSE"
    else:
        path_outcome, signal_outcome = "INCONCLUSIVE", "UNSCORABLE"

    before_confirmation = ordered
    if first_confirmation:
        before_confirmation = [item for item in ordered if _time(item["at"]) <= _time(first_confirmation["at"])]
    adverse_before = None if is_no_action else min(
        (float(item["price"]) / float(reference) - 1) * 100 for item in before_confirmation
    )
    return {
        "owner": "SCRIPT",
        "scoreability": "SCORABLE" if signal_outcome not in {"UNSCORABLE", "UNVERIFIABLE"} else signal_outcome,
        "mfe_pct": mfe,
        "mae_pct": mae,
        "mfe_at": ordered[returns.index(mfe)]["at"] if returns else None,
        "mae_at": ordered[returns.index(mae)]["at"] if returns else None,
        "first_hit": first_hit,
        "time_to_confirmation": first_confirmation.get("trading_minutes") if first_confirmation else None,
        "time_to_invalidation": first_invalidation.get("trading_minutes") if first_invalidation else None,
        "adverse_before_confirmation_pct": adverse_before,
        "recovery_time_trading_minutes": recovery_time,
        "path_outcome": path_outcome,
        "signal_outcome": signal_outcome,
    }


def evaluate_black_swan_candidate(signal: dict[str, Any], external_event: dict[str, Any] | None,
                                   pre_signal_risk: dict[str, Any]) -> dict[str, Any]:
    failed = []
    if not external_event:
        return {"eligible": False, "failed_conditions": ["EXTERNAL_EVENT_EVIDENCE_MISSING"],
                "attribution_status": "INCONCLUSIVE"}
    required = ("event_id", "first_observed_at", "source_published_at", "archived_at", "source_type",
                "source_ref", "content_hash", "verification_status")
    if any(not external_event.get(key) for key in required) or external_event.get("verification_status") != "VERIFIED":
        return {
            "eligible": False,
            "failed_conditions": ["EXTERNAL_EVENT_UNVERIFIED"],
            "candidate_attribution": "EXTERNAL_EVENT_UNVERIFIED",
            "attribution_status": "INCONCLUSIVE",
            "external_event_id": external_event.get("event_id"),
        }
    if _time(external_event["first_observed_at"]) <= _time(signal["effective_at"]):
        failed.append("EVENT_NOT_AFTER_SIGNAL")
    if external_event.get("known_schedule") or external_event.get("covered_by_tail_scenario"):
        failed.append("EVENT_ALREADY_IN_KNOWN_RISK")
    if pre_signal_risk.get("fragility") in {"HIGH", "MEDIUM"} or pre_signal_risk.get("same_grade_warning"):
        failed.append("PRE_SIGNAL_FRAGILITY_VISIBLE")
    if external_event.get("impact_exceeded_tail") is not True:
        failed.append("IMPACT_WITHIN_TAIL_ENVELOPE")
    return {
        "eligible": not failed,
        "failed_conditions": failed,
        "candidate_attribution": "EXOGENOUS_BLACK_SWAN" if not failed else "EXTERNAL_EVENT_UNVERIFIED",
        "attribution_status": "PENDING_HUMAN" if not failed else "INCONCLUSIVE",
        "external_event_id": external_event.get("event_id"),
    }


def validate_outcome_attribution(outcome: dict[str, Any], blind_review: dict[str, Any]) -> list[str]:
    errors = []
    if outcome.get("review_phase") != "OUTCOME_ATTRIBUTION":
        errors.append("review_phase must be OUTCOME_ATTRIBUTION")
    if outcome.get("blind_process_review_ref") != blind_review.get("review_id"):
        errors.append("blind process review ref mismatch")
    if outcome.get("blind_process_review_hash") != blind_review.get("output_hash"):
        errors.append("blind process review hash mismatch")
    if "process_verdict" in outcome and outcome["process_verdict"] != blind_review.get("process_verdict"):
        errors.append("outcome attribution cannot rewrite frozen process_verdict")
    if outcome.get("primary_attribution") == "EXOGENOUS_BLACK_SWAN" \
            and outcome.get("attribution_status") != "HUMAN_APPROVED":
        errors.append("EXOGENOUS_BLACK_SWAN requires HUMAN_APPROVED")
    return errors


def _load_json(path: str) -> Any:
    target = Path(path)
    if target.with_name(target.name + ".sha256").exists():
        return read_verified_json(target)
    return json.loads(target.read_text(encoding="utf-8"))


def _write_result(path: str, value: dict[str, Any]) -> None:
    atomic_write_json(path, value)
    print(json.dumps({"status": "WRITTEN", "output": path}, ensure_ascii=False, sort_keys=True))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Radar V2 two-pass signal review")
    sub = parser.add_subparsers(dest="command", required=True)
    blind = sub.add_parser("blind-packet", help="build an outcome-free process-review packet")
    blind.add_argument("--signal-json", required=True)
    blind.add_argument("--artifacts-json", required=True)
    blind.add_argument("--output", required=True)
    freeze = sub.add_parser("freeze-blind", help="freeze a completed blind process review")
    freeze.add_argument("--review-json", required=True)
    freeze.add_argument("--day-dir", required=True)
    settle = sub.add_parser("settle", help="mechanically settle a signal path")
    settle.add_argument("--signal-json", required=True)
    settle.add_argument("--observations-json", required=True)
    settle.add_argument("--output", required=True)
    shock = sub.add_parser("black-swan", help="evaluate strict black-swan candidacy")
    shock.add_argument("--signal-json", required=True)
    shock.add_argument("--event-json")
    shock.add_argument("--pre-risk-json", required=True)
    shock.add_argument("--output", required=True)
    attribution = sub.add_parser("validate-attribution", help="validate outcome attribution against frozen blind review")
    attribution.add_argument("--outcome-json", required=True)
    attribution.add_argument("--blind-review-json", required=True)
    args = parser.parse_args(argv)

    if args.command == "blind-packet":
        _write_result(args.output, build_blind_review_packet(
            _load_json(args.signal_json), _load_json(args.artifacts_json)
        ))
    elif args.command == "freeze-blind":
        path = freeze_process_review(_load_json(args.review_json), args.day_dir)
        print(json.dumps({"status": "FROZEN", "output": str(path)}, ensure_ascii=False, sort_keys=True))
    elif args.command == "settle":
        _write_result(args.output, settle_signal_path(
            _load_json(args.signal_json), _load_json(args.observations_json)
        ))
    elif args.command == "black-swan":
        _write_result(args.output, evaluate_black_swan_candidate(
            _load_json(args.signal_json),
            _load_json(args.event_json) if args.event_json else None,
            _load_json(args.pre_risk_json),
        ))
    else:
        errors = validate_outcome_attribution(
            _load_json(args.outcome_json), _load_json(args.blind_review_json)
        )
        print(json.dumps({"status": "VALID" if not errors else "INVALID", "errors": errors},
                         ensure_ascii=False, sort_keys=True))
        if errors:
            raise SystemExit(2)


if __name__ == "__main__":
    main()
