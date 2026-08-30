#!/usr/bin/env python3
"""Build bounded immutable packets for LLM evaluation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from radar_storage import atomic_write_json


DEFAULT_LIMITS = {
    "max_bytes": 24_576,
    "max_changed_directions": 3,
    "max_events": 12,
    "max_deep_stocks": 6,
    "max_followups": 3,
    "max_omitted_event_ids": 64,
}
_LEVEL = {"UNKNOWN": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
_STOCK_CLASS = {"NORMAL": 0, "DIRECTION_DRILLDOWN": 1, "INTENT_CANDIDATE": 2, "THESIS": 3, "PORTFOLIO_RISK": 4}


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _safe_context(value: Any) -> Any:
    if isinstance(value, list):
        return [_safe_context(item) for item in value]
    if not isinstance(value, dict):
        return value
    blocked = {"raw_snapshot", "rows", "full_universe", "raw", "all_events"}
    return {key: _safe_context(item) for key, item in value.items() if key not in blocked}


def _direction_key(item: dict[str, Any]) -> tuple:
    return (
        -_LEVEL.get(item.get("urgency", "LOW"), 0),
        -int(item.get("source_scope") == "PREMARKET_FOCUS"),
        int(item.get("rank", 9_999)),
        str(item.get("direction_id", "")),
    )


def _event_key(item: dict[str, Any]) -> tuple:
    return (
        -int(item.get("priority_class") == "PORTFOLIO_RISK"),
        -int(item.get("priority_class") == "THESIS"),
        -_LEVEL.get(item.get("urgency", "LOW"), 0),
        -int(item.get("side") == "RISK"),
        -_LEVEL.get(item.get("novelty", "LOW"), 0),
        str(item.get("event_id", "")),
    )


def _stock_key(item: dict[str, Any]) -> tuple:
    return (
        -_STOCK_CLASS.get(item.get("priority_class", "NORMAL"), 0),
        -_LEVEL.get(item.get("urgency", "LOW"), 0),
        -float(item.get("priority_score", 0)),
        -_LEVEL.get(item.get("novelty", "LOW"), 0),
        str(item.get("code", "")),
    )


def _refs(value: Any) -> set[str]:
    found = set()
    if isinstance(value, list):
        for item in value:
            found.update(_refs(item))
    elif isinstance(value, dict):
        for key, item in value.items():
            if key.endswith("_refs") and isinstance(item, list):
                found.update(str(ref) for ref in item)
            else:
                found.update(_refs(item))
    return found


def _select_evidence(all_evidence: dict[str, Any], packet: dict[str, Any]) -> dict[str, Any]:
    needed = _refs(packet)
    needed.update(ref for ref in all_evidence if not ref.startswith(("stock:", "direction:")))
    return {ref: all_evidence[ref] for ref in sorted(needed) if ref in all_evidence}


def _semantic_capsule(state: dict[str, Any], stocks: list[dict[str, Any]], directions: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep prior conclusions for selected objects; never ship an unbounded day state."""
    selected_codes = {str(item.get("code")) for item in stocks if item.get("code")}
    selected_sectors = {str(item.get("direction_id")) for item in directions if item.get("direction_id")}
    all_stocks = state.get("stocks") or {}
    all_sectors = state.get("sectors") or {}
    return {
        "state_version": state.get("state_version", 0),
        "updated_at": state.get("updated_at"),
        "environment": _safe_context(state.get("environment", {})),
        "stocks": {code: _safe_context(all_stocks[code]) for code in sorted(selected_codes) if code in all_stocks},
        "sectors": {name: _safe_context(all_sectors[name]) for name in sorted(selected_sectors) if name in all_sectors},
        "published": {code: _safe_context((state.get("published") or {}).get(code)) for code in sorted(selected_codes) if code in (state.get("published") or {})},
    }


def build_packet(frame: dict[str, Any], health: dict[str, Any], events: list[dict[str, Any]],
                 state: dict[str, Any], limits: dict[str, int] | None = None,
                 mode: str = "RUNTIME_EVALUATION") -> dict[str, Any]:
    effective_limits = dict(DEFAULT_LIMITS)
    if limits:
        effective_limits.update(limits)
    directions_all = sorted(frame.get("changed_directions", []), key=_direction_key)
    events_all = sorted(events, key=_event_key)
    stocks_all = sorted(frame.get("deep_stock_objects", []), key=_stock_key)
    directions = directions_all[:effective_limits["max_changed_directions"]]
    selected_events = events_all[:effective_limits["max_events"]]
    stocks = stocks_all[:effective_limits["max_deep_stocks"]]
    # 省略事件只抽样保留 ID 列表（总数由 omitted_counts 表达），防止全量 ID 撑爆 packet 硬预算
    omitted_event_ids = [
        item["event_id"]
        for item in events_all[len(selected_events):][:effective_limits["max_omitted_event_ids"]]
    ]

    identity = f"{frame['frame_id']}|{frame['system_version_id']}|{mode}"
    suffix = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:10]
    packet = {
        "packet_schema_version": 2,
        "mode": mode,
        "packet_id": f"packet-{frame['frame_id']}-{suffix}",
        "basis_frame_id": frame["frame_id"],
        "generated_at": frame["observed_at"],
        "system_version_id": frame["system_version_id"],
        "system_version_ref": frame["system_version_ref"],
        "evaluation_health": health,
        "action_authorization": health.get("action_authorization", {}),
        "market_context": _safe_context(frame.get("market_context", {})),
        "premarket_baseline": _safe_context(frame.get("premarket_baseline", {})),
        "changed_directions": directions,
        "event_digest": selected_events,
        "deep_stock_objects": stocks,
        "semantic_state": _semantic_capsule(state.get("semantic_state", {}), stocks, directions),
        "portfolio_context": _safe_context(state.get("portfolio_context", {"mode": "SIGNAL_ONLY", "status": "MISSING"})),
        "intermediate_event_summary": _safe_context(state.get("intermediate_event_summary", {})),
        "packet_limits": effective_limits,
        "omitted_counts": {
            "changed_directions": len(directions_all) - len(directions),
            "event_digest": len(events_all) - len(selected_events),
            "deep_stock_objects": len(stocks_all) - len(stocks),
        },
        "omitted_event_ids": omitted_event_ids,
    }
    packet["evidence"] = _select_evidence(frame.get("evidence", {}), packet)

    while _json_size(packet) > effective_limits["max_bytes"]:
        if packet["event_digest"]:
            removed = packet["event_digest"].pop()
            if len(packet["omitted_event_ids"]) < effective_limits["max_omitted_event_ids"]:
                packet["omitted_event_ids"].insert(0, removed["event_id"])
            packet["omitted_counts"]["event_digest"] += 1
        elif packet["deep_stock_objects"]:
            packet["deep_stock_objects"].pop()
            packet["omitted_counts"]["deep_stock_objects"] += 1
        elif packet["changed_directions"]:
            packet["changed_directions"].pop()
            packet["omitted_counts"]["changed_directions"] += 1
        else:
            raise ValueError("packet semantic state and market context exceed max_bytes")
        # The semantic capsule is selected-object context, not an independent
        # archive.  Keep it exactly aligned with the objects that survived the
        # hard-budget pass; otherwise a removed candidate could still consume
        # packet budget and accidentally bias the evaluator.
        packet["semantic_state"] = _semantic_capsule(
            state.get("semantic_state", {}),
            packet["deep_stock_objects"],
            packet["changed_directions"],
        )
        packet["evidence"] = _select_evidence(frame.get("evidence", {}), packet)
    packet["packet_limits"] = dict(effective_limits, actual_bytes=_json_size(packet))
    return packet


def freeze_packet(packet: dict[str, Any], day_dir: Path | str) -> Path:
    path = Path(day_dir) / "packets" / f"{packet['packet_id']}.json"
    atomic_write_json(path, packet)
    return path
