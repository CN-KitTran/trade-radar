#!/usr/bin/env python3
"""Latest-frame action commit gate. LLM proposals are not decisions until this passes."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from radar_storage import ArchiveConflictError, atomic_write_json, read_verified_json
from radar_thesis import evaluate_group, validate_thesis


_AUTH_KEY = {
    "ENTRY_WATCH": "can_publish_entry_watch",
    "ENTRY_READY": "can_publish_entry_ready",
    "HOLD": "can_publish_hold",
    "REDUCE": "can_publish_reduce",
    "EXIT": "can_publish_exit",
    "LOCKED_RISK": "can_publish_locked_risk",
}
SH = ZoneInfo("Asia/Shanghai")


def load_current_packet(
    day_dir: Path | str,
    *,
    supplied: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root = Path(day_dir).resolve()
    checkpoint = read_verified_json(root / "checkpoint" / "current.json")
    packet_ref = checkpoint.get("packet_ref")
    if not packet_ref:
        raise ValueError("current checkpoint has no packet_ref")
    packet_path = (root / packet_ref).resolve()
    if not packet_path.is_relative_to(root):
        raise ValueError("checkpoint packet_ref escapes day archive")
    current = read_verified_json(packet_path)
    if current.get("basis_frame_id") != checkpoint.get("frame_id"):
        raise ValueError("current checkpoint and packet frame mismatch")
    if supplied is not None and (
        supplied.get("packet_id") != current.get("packet_id")
        or supplied.get("basis_frame_id") != current.get("basis_frame_id")
    ):
        raise ValueError("latest packet mismatch: caller did not supply checkpoint current packet")
    return current


def valid_signal_risk_policy(policy: dict[str, Any] | None, expected_ref: str | None) -> bool:
    return bool(
        policy
        and expected_ref
        and policy.get("policy_ref") == expected_ref
        and policy.get("policy_type") == "NON_PERSONAL_SIGNAL_BASELINE"
        and policy.get("status") == "ACTIVE"
    )


def unresolved_risk_flags(packet: dict[str, Any], code: str) -> list[dict[str, Any]]:
    result = []
    for flag in packet.get("risk_fact_flags", []):
        if flag.get("code") not in (None, code):
            continue
        unresolved = flag.get("resolution_status") in {"UNRESOLVED", "UNKNOWN", None}
        if unresolved and (flag.get("severity") == "CRITICAL" or flag.get("requires_resolution", True)):
            result.append(flag)
    return result


def _decision(proposal: dict[str, Any], latest: dict[str, Any], action: str, now: datetime,
              *, thesis: dict[str, Any] | None = None,
              position_scope: str | None = None) -> dict[str, Any]:
    thesis = thesis or {}
    source = f"{proposal['action_proposal_id']}|{latest['basis_frame_id']}|{action}"
    decision_id = "decision-" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]
    return {
        "decision_id": decision_id,
        "decision_version": 1,
        "action_proposal_id": proposal["action_proposal_id"],
        "basis_frame_id": proposal["basis_frame_id"],
        "committed_against_frame_id": latest["basis_frame_id"],
        "committed_against_packet_id": latest.get("packet_id"),
        "system_version_id": latest.get("system_version_id"),
        "action_authorization_ref": f"{latest.get('packet_id')}#action_authorization",
        "risk_fact_resolution_ref": f"{latest.get('packet_id')}#risk_fact_flags",
        "evaluation_committed_at": now.isoformat(),
        "frame_time": latest["generated_at"],
        "code": proposal["code"],
        "name": proposal.get("name"),
        "summary": proposal.get("summary", ""),
        "thesis_id": proposal["thesis_id"],
        "perspective": proposal.get("perspective", "FLAT"),
        "position_scope": position_scope or proposal.get("position_scope", "FLAT"),
        "portfolio_snapshot_ref": proposal.get("portfolio_snapshot_ref"),
        "signal_risk_policy_ref": proposal.get("signal_risk_policy_ref"),
        "action": action,
        "urgency": proposal.get("urgency", "MEDIUM"),
        "horizon": proposal.get("horizon", thesis.get("horizon")),
        "trigger_status": "SATISFIED" if action == "ENTRY_READY" else proposal.get("trigger_status"),
        "invalidation_status": "NOT_TRIGGERED",
        "entry_clearance_status": thesis.get("entry_clearance", {}).get("status"),
        "evidence_refs": proposal.get("evidence_refs", thesis.get("evidence_refs", [])),
        "counter_evidence_refs": proposal.get(
            "counter_evidence_refs", thesis.get("counter_evidence_refs", [])
        ),
        "scenario_refs": proposal.get("scenario_refs", thesis.get("scenario_refs", [])),
        "t1_risk": proposal.get("t1_risk") or {
            "same_day_exit_available": False,
            "worst_case": thesis.get("t1_worst_case"),
        },
        "limitations": proposal.get("limitations", []),
        "expires_at": proposal.get("expires_at", (now + timedelta(minutes=15)).isoformat()),
        "idempotency_key": decision_id,
    }


def _downgrade_entry(
    proposal: dict[str, Any],
    latest_packet: dict[str, Any],
    authorization: dict[str, Any],
    failed: list[str],
    now: datetime,
    thesis: dict[str, Any],
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "DOWNGRADED",
        "failed_gates": failed,
        "downgraded_action": "ENTRY_WATCH",
    }
    if authorization.get("can_publish_entry_watch") is True:
        result["decision"] = _decision(
            proposal, latest_packet, "ENTRY_WATCH", now, thesis=thesis
        )
    return result


def commit_proposal(proposal: dict[str, Any], basis_packet: dict[str, Any], latest_packet: dict[str, Any],
                    thesis: dict[str, Any], authorization: dict[str, Any], risk_policy: dict[str, Any] | None,
                    *, now: datetime, portfolio: dict[str, Any] | None = None) -> dict[str, Any]:
    action = proposal.get("proposed_action", proposal.get("action"))
    failed = []
    if proposal.get("basis_frame_id") != basis_packet.get("basis_frame_id"):
        return {"status": "REJECTED_STALE", "failed_gates": ["BASIS_FRAME_MISMATCH"]}
    if proposal.get("thesis_id") != thesis.get("thesis_id"):
        return {"status": "REJECTED_INVALIDATED", "failed_gates": ["THESIS_ID_MISMATCH"]}
    if latest_packet.get("evaluation_health", {}).get("capabilities", {}).get("stock", {}).get("status") != "FRESH":
        return {"status": "REJECTED_STALE", "failed_gates": ["STOCK_DOMAIN_NOT_FRESH"]}

    if action == "EXIT" and portfolio and portfolio.get("status") == "FRESH":
        position = portfolio.get("positions_by_code", {}).get(proposal.get("code"), {})
        if float(position.get("sellable_qty", 0) or 0) == 0 and float(position.get("locked_qty", 0) or 0) > 0:
            if authorization.get("can_publish_locked_risk"):
                return {
                    "status": "DOWNGRADED",
                    "failed_gates": ["T1_EXIT_LOCKED"],
                    "decision": _decision(
                        proposal, latest_packet, "LOCKED_RISK", now,
                        thesis=thesis, position_scope="LOCKED",
                    ),
                }
            return {"status": "REJECTED_INVALIDATED", "failed_gates": ["T1_EXIT_LOCKED"]}

    auth_key = _AUTH_KEY.get(action)
    if not auth_key or authorization.get(auth_key) is not True:
        if action == "ENTRY_READY":
            return _downgrade_entry(
                proposal, latest_packet, authorization, ["ACTION_NOT_AUTHORIZED"], now, thesis
            )
        return {"status": "DOWNGRADED", "failed_gates": ["ACTION_NOT_AUTHORIZED"]}

    thesis_errors = validate_thesis(thesis, latest_packet)
    if thesis_errors:
        return {"status": "REJECTED_STALE", "failed_gates": ["THESIS_NOT_EXECUTABLE"], "errors": thesis_errors}
    invalidation = evaluate_group(thesis["invalidation"], latest_packet, "any_of")
    envelope_exceeded = evaluate_group(thesis["risk_envelope"], latest_packet, "exceeded_if_any")
    if invalidation == "SATISFIED" or envelope_exceeded == "SATISFIED":
        return {"status": "REJECTED_INVALIDATED", "failed_gates": ["THESIS_INVALIDATED"]}

    if action == "ENTRY_READY":
        if latest_packet.get("evaluation_health", {}).get("status") != "VALID":
            failed.append("HEALTH_NOT_VALID")
        if evaluate_group(thesis["entry_trigger"], latest_packet, "all_of") != "SATISFIED":
            return {"status": "REJECTED_STALE", "failed_gates": ["ENTRY_TRIGGER_NOT_SATISFIED"]}
        if evaluate_group(proposal.get("commit_guard", {}), latest_packet, "all_of") != "SATISFIED":
            return {"status": "REJECTED_STALE", "failed_gates": ["COMMIT_GUARD_NOT_SATISFIED"]}
        if latest_packet.get("evidence", {}).get(f"stock:{proposal['code']}:tradable") is not True:
            failed.append("STOCK_NOT_TRADABLE")
        if thesis["entry_clearance"].get("status") != "CLEARED":
            failed.append("ENTRY_CLEARANCE_NOT_CLEARED")
        if not valid_signal_risk_policy(risk_policy, proposal.get("signal_risk_policy_ref")):
            failed.append("SIGNAL_RISK_POLICY_INVALID")
        flags = unresolved_risk_flags(latest_packet, proposal["code"])
        if flags:
            failed.append("CRITICAL_RISK_FACT_UNRESOLVED")
        if latest_packet.get("evaluation_health", {}).get("phase") == "CLOSE_CALL_AUCTION":
            failed.append("CLOSE_CALL_AUCTION_ENTRY_BLOCKED")
        if latest_packet.get("intermediate_event_summary", {}).get("risk_escalated"):
            failed.append("RISK_ESCALATED_SINCE_BASIS")
        if failed:
            return _downgrade_entry(
                proposal, latest_packet, authorization, failed, now, thesis
            )

    return {
        "status": "COMMITTED",
        "failed_gates": [],
        "decision": _decision(proposal, latest_packet, action, now, thesis=thesis),
    }


def _write_idempotent(path: Path, value: dict[str, Any]) -> None:
    if path.exists():
        if read_verified_json(path) != value:
            raise ArchiveConflictError(f"archived object conflicts with existing ID: {path}")
        return
    atomic_write_json(path, value)


def persist_commit(
    day_dir: Path | str,
    proposal: dict[str, Any],
    basis_packet: dict[str, Any],
    latest_packet: dict[str, Any],
    thesis: dict[str, Any],
    authorization: dict[str, Any],
    risk_policy: dict[str, Any] | None,
    *,
    now: datetime,
    portfolio: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root = Path(day_dir)
    proposal_path = root / "proposals" / f"{proposal['action_proposal_id']}.json"
    _write_idempotent(proposal_path, proposal)
    thesis_path = root / "theses" / f"{thesis['thesis_id']}.json"
    _write_idempotent(thesis_path, thesis)
    result = commit_proposal(
        proposal, basis_packet, latest_packet, thesis, authorization, risk_policy,
        now=now, portfolio=portfolio,
    )
    result = dict(result)
    result["proposal_ref"] = str(proposal_path.relative_to(root))
    result["thesis_ref"] = str(thesis_path.relative_to(root))
    result["idempotent_replay"] = False
    decision = result.get("decision")
    if decision:
        decision_path = root / "decisions" / f"{decision['decision_id']}.json"
        if decision_path.exists():
            existing = read_verified_json(decision_path)
            identity = ("decision_id", "action_proposal_id", "committed_against_frame_id", "action")
            if any(existing.get(key) != decision.get(key) for key in identity):
                raise ArchiveConflictError(f"decision ID conflicts with existing decision: {decision_path}")
            decision = existing
            result["decision"] = existing
            result["idempotent_replay"] = True
        else:
            atomic_write_json(decision_path, decision)
        result["decision_ref"] = str(decision_path.relative_to(root))

    attempt_basis = (
        f"{proposal['action_proposal_id']}|{latest_packet['basis_frame_id']}|{now.isoformat()}"
    )
    attempt_id = "commit-attempt-" + hashlib.sha256(attempt_basis.encode("utf-8")).hexdigest()[:16]
    audit = {
        "attempt_id": attempt_id,
        "attempted_at": now.isoformat(),
        "basis_packet_id": basis_packet.get("packet_id"),
        "latest_packet_id": latest_packet.get("packet_id"),
        "result": result,
    }
    audit_path = root / "action-audit" / f"{attempt_id}.json"
    atomic_write_json(audit_path, audit)
    result["audit_ref"] = str(audit_path.relative_to(root))
    return result


def _load_json(path: str) -> dict[str, Any]:
    target = Path(path)
    if target.with_name(target.name + ".sha256").exists():
        return read_verified_json(target)
    return json.loads(target.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Commit a V2 action proposal against the latest frame")
    parser.add_argument("--day-dir", required=True)
    parser.add_argument("--proposal-json", required=True)
    parser.add_argument("--basis-packet", required=True)
    parser.add_argument("--latest-packet")
    parser.add_argument("--thesis-json", required=True)
    parser.add_argument("--risk-policy-json")
    parser.add_argument("--portfolio-json")
    parser.add_argument("--now")
    parser.add_argument("--output-html")
    args = parser.parse_args(argv)
    latest = load_current_packet(
        args.day_dir,
        supplied=_load_json(args.latest_packet) if args.latest_packet else None,
    )
    now = datetime.fromisoformat(args.now) if args.now else datetime.now(SH)
    result = persist_commit(
        args.day_dir,
        _load_json(args.proposal_json),
        _load_json(args.basis_packet),
        latest,
        _load_json(args.thesis_json),
        latest.get("action_authorization", {}),
        _load_json(args.risk_policy_json) if args.risk_policy_json else None,
        now=now,
        portfolio=_load_json(args.portfolio_json) if args.portfolio_json else None,
    )
    if args.output_html:
        from radar_runner import rebuild_day_html
        rebuild_day_html(args.day_dir, args.output_html)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
