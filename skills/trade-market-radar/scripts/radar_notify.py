#!/usr/bin/env python3
"""Delivery-time authorization for committed radar decisions."""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from radar_action_commit import load_current_packet, unresolved_risk_flags, valid_signal_risk_policy
from radar_storage import atomic_write_json, read_verified_json
from radar_thesis import evaluate_group


_AUTH_KEY = {
    "ENTRY_WATCH": "can_publish_entry_watch", "ENTRY_READY": "can_publish_entry_ready",
    "HOLD": "can_publish_hold", "REDUCE": "can_publish_reduce", "EXIT": "can_publish_exit",
    "LOCKED_RISK": "can_publish_locked_risk",
}
SH = ZoneInfo("Asia/Shanghai")


def _time(value: str | datetime) -> datetime:
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("delivery timestamps must be timezone-aware")
    return result


def reauthorize_delivery(committed: dict[str, Any], latest_packet: dict[str, Any],
                         authorization: dict[str, Any], now: datetime, *,
                         thesis: dict[str, Any], risk_policy: dict[str, Any] | None) -> dict[str, Any]:
    now = _time(now)
    if now > _time(committed["expires_at"]):
        return {"status": "SUPPRESSED_EXPIRED", "decision_id": committed["decision_id"]}
    action = committed["action"]
    if committed["decision_id"] in latest_packet.get("superseded_decision_ids", []):
        return {"status": "SUPPRESSED_INVALIDATED", "decision_id": committed["decision_id"]}
    stock_status = latest_packet.get("evaluation_health", {}).get("capabilities", {}).get("stock", {}).get("status")
    if stock_status != "FRESH":
        return {"status": "SUPPRESSED_STALE", "decision_id": committed["decision_id"]}
    invalidation = evaluate_group(thesis.get("invalidation", {}), latest_packet, "any_of")
    envelope = evaluate_group(thesis.get("risk_envelope", {}), latest_packet, "exceeded_if_any")
    if invalidation == "SATISFIED" or envelope == "SATISFIED" or unresolved_risk_flags(latest_packet, committed["code"]):
        return {"status": "SUPPRESSED_INVALIDATED", "decision_id": committed["decision_id"]}
    if action == "ENTRY_READY" and not valid_signal_risk_policy(risk_policy, committed.get("signal_risk_policy_ref")):
        return {"status": "SUPPRESSED_INVALIDATED", "decision_id": committed["decision_id"]}
    auth_key = _AUTH_KEY.get(action)
    if not auth_key or authorization.get(auth_key) is not True:
        if action == "ENTRY_READY" and authorization.get("can_publish_entry_watch"):
            return {
                "status": "DOWNGRADED_DELIVERED",
                "decision_id": committed["decision_id"],
                "delivered_action": "ENTRY_WATCH",
                "reason_codes": ["DELIVERY_AUTHORIZATION_DOWNGRADED"],
                "delivery_authorized_at": now.isoformat(),
            }
        return {"status": "SUPPRESSED_STALE", "decision_id": committed["decision_id"]}
    return {
        "status": "DELIVERED",
        "decision_id": committed["decision_id"],
        "delivered_action": action,
        "idempotency_key": committed["idempotency_key"],
        "delivery_authorized_at": now.isoformat(),
    }


def persist_delivery_check(
    day_dir: Path | str,
    committed: dict[str, Any],
    latest_packet: dict[str, Any],
    authorization: dict[str, Any],
    now: datetime,
    *,
    thesis: dict[str, Any],
    risk_policy: dict[str, Any] | None,
) -> dict[str, Any]:
    result = reauthorize_delivery(
        committed, latest_packet, authorization, now,
        thesis=thesis, risk_policy=risk_policy,
    )
    basis = f"{committed['decision_id']}|{latest_packet['basis_frame_id']}|{now.isoformat()}"
    check_id = "delivery-check-" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
    audit = {
        "delivery_check_id": check_id,
        "checked_at": now.isoformat(),
        "decision_id": committed["decision_id"],
        "latest_packet_id": latest_packet.get("packet_id"),
        "result": result,
    }
    path = Path(day_dir) / "delivery-audit" / f"{check_id}.json"
    atomic_write_json(path, audit)
    return result | {"delivery_audit_ref": str(path.relative_to(Path(day_dir)))}


def record_visible_delivery(
    day_dir: Path | str,
    delivery_audit: dict[str, Any],
    *,
    visible_at: datetime,
) -> dict[str, Any]:
    result = delivery_audit.get("result", {})
    if result.get("status") not in {"DELIVERED", "DOWNGRADED_DELIVERED"}:
        raise ValueError("only an authorized delivery can become visible")
    authorized_at = _time(result.get("delivery_authorized_at"))
    visible_at = _time(visible_at)
    if visible_at < authorized_at:
        raise ValueError("notification_ready_at cannot precede delivery authorization")
    decision_id = delivery_audit.get("decision_id") or result.get("decision_id")
    receipt = {
        "notification_id": f"notification-{decision_id}",
        "decision_id": decision_id,
        "delivery_check_id": delivery_audit.get("delivery_check_id"),
        "delivered_action": result.get("delivered_action"),
        "delivery_authorized_at": authorized_at.isoformat(),
        "notification_ready_at": visible_at.isoformat(),
        "idempotency_key": result.get("idempotency_key", decision_id),
    }
    root = Path(day_dir)
    path = root / "notifications" / f"{receipt['notification_id']}.json"
    if path.exists():
        receipt = read_verified_json(path)
    else:
        atomic_write_json(path, receipt)
    return {"status": "VISIBLE_RECORDED", "notification_ref": str(path.relative_to(root)),
            "receipt": receipt}


def _load_json(path: str) -> dict[str, Any]:
    target = Path(path)
    if target.with_name(target.name + ".sha256").exists():
        return read_verified_json(target)
    return json.loads(target.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Reauthorize a committed Radar V2 decision before delivery")
    parser.add_argument("--day-dir", required=True)
    parser.add_argument("--decision-json")
    parser.add_argument("--latest-packet")
    parser.add_argument("--thesis-json")
    parser.add_argument("--risk-policy-json")
    parser.add_argument("--now")
    parser.add_argument("--record-visible-from", help="verified delivery-audit JSON")
    parser.add_argument("--visible-at")
    args = parser.parse_args(argv)
    if args.record_visible_from:
        if not args.visible_at:
            parser.error("--record-visible-from requires --visible-at")
        result = record_visible_delivery(
            args.day_dir, _load_json(args.record_visible_from),
            visible_at=datetime.fromisoformat(args.visible_at),
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return
    if not all((args.decision_json, args.thesis_json)):
        parser.error("authorization requires --decision-json and --thesis-json")
    latest = load_current_packet(
        args.day_dir,
        supplied=_load_json(args.latest_packet) if args.latest_packet else None,
    )
    result = persist_delivery_check(
        args.day_dir,
        _load_json(args.decision_json),
        latest,
        latest.get("action_authorization", {}),
        datetime.fromisoformat(args.now) if args.now else datetime.now(SH),
        thesis=_load_json(args.thesis_json),
        risk_policy=_load_json(args.risk_policy_json) if args.risk_policy_json else None,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    if result["status"].startswith("SUPPRESSED"):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
