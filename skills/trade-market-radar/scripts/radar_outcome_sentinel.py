#!/usr/bin/env python3
"""Versioned deterministic one-to-one outcome-sentinel matching."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from radar_storage import atomic_write_json, read_verified_json


def _time(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("sentinel timestamps must be timezone-aware")
    return result


def match_sentinels(events: list[dict[str, Any]], sentinels: list[dict[str, Any]],
                    policy: dict[str, Any]) -> dict[str, Any]:
    version = policy.get("sentinel_match_version")
    if not version:
        raise ValueError("sentinel_match_version is required")
    lead = timedelta(minutes=float(policy.get("early_lead_tolerance_minutes", 0)))
    ordered_events = sorted(events, key=lambda item: (_time(item["first_seen_at"]), item["event_id"]))
    ordered_sentinels = sorted(sentinels, key=lambda item: (item.get("entity_type", ""), item.get("entity_id", ""), item["sentinel_id"]))
    used = set()
    matches = []
    rejected = []
    duplicate_candidates = 0

    for sentinel in ordered_sentinels:
        if sentinel.get("excluded"):
            matches.append({"sentinel_id": sentinel["sentinel_id"], "event_id": None, "detection": "EXCLUDED"})
            continue
        if sentinel.get("data_complete", True) is False:
            matches.append({"sentinel_id": sentinel["sentinel_id"], "event_id": None, "detection": "UNVERIFIABLE"})
            continue
        earliest = _time(sentinel["earliest_observable_at"])
        maturity = _time(sentinel["maturity_at"])
        candidates = []
        for event in ordered_events:
            if event["event_id"] in used:
                continue
            same_entity = (event.get("entity_type") == sentinel.get("entity_type")
                           and event.get("entity_id") == sentinel.get("entity_id"))
            same_side = event.get("side") == sentinel.get("opportunity_or_risk")
            seen = _time(event["first_seen_at"])
            if not same_entity:
                continue
            if not same_side:
                rejected.append({"sentinel_id": sentinel["sentinel_id"], "event_id": event["event_id"], "reason": "SIDE_MISMATCH"})
                continue
            if seen < earliest - lead:
                rejected.append({"sentinel_id": sentinel["sentinel_id"], "event_id": event["event_id"], "reason": "TOO_EARLY"})
                continue
            if seen > maturity:
                rejected.append({"sentinel_id": sentinel["sentinel_id"], "event_id": event["event_id"], "reason": "AFTER_MATURITY"})
                continue
            candidates.append(event)
        if not candidates:
            matches.append({"sentinel_id": sentinel["sentinel_id"], "event_id": None, "detection": "MISSED"})
            continue
        chosen = candidates[0]
        duplicate_candidates += max(0, len(candidates) - 1)
        used.add(chosen["event_id"])
        detection = "DETECTED_EARLY" if _time(chosen["first_seen_at"]) <= _time(sentinel["major_path_started_at"]) else "DETECTED_LATE"
        matches.append({
            "sentinel_id": sentinel["sentinel_id"],
            "event_id": chosen["event_id"],
            "detection": detection,
            "lead_minutes": (_time(sentinel["major_path_started_at"]) - _time(chosen["first_seen_at"])).total_seconds() / 60,
        })

    unmatched = sorted(event["event_id"] for event in ordered_events if event["event_id"] not in used)
    evaluable = sum(match["detection"] not in {"EXCLUDED", "UNVERIFIABLE"} for match in matches)
    matched = sum(match["detection"] in {"DETECTED_EARLY", "DETECTED_LATE"} for match in matches)
    return {
        "sentinel_match_version": version,
        "matches": matches,
        "unmatched_events": unmatched,
        "rejected_candidates": rejected,
        "metrics": {
            "sentinel_total": len(sentinels),
            "evaluable_denominator": evaluable,
            "matched": matched,
            "missed": sum(match["detection"] == "MISSED" for match in matches),
            "duplicate_candidates": duplicate_candidates,
            "recall": matched / evaluable if evaluable else None,
        },
    }


def _load_json(path: str) -> Any:
    target = Path(path)
    if target.with_name(target.name + ".sha256").exists():
        return read_verified_json(target)
    return json.loads(target.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Match Radar V2 events to outcome sentinels")
    parser.add_argument("--events-json", required=True)
    parser.add_argument("--sentinels-json", required=True)
    parser.add_argument("--policy-json", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    result = match_sentinels(
        _load_json(args.events_json), _load_json(args.sentinels_json), _load_json(args.policy_json)
    )
    atomic_write_json(args.output, result)
    print(json.dumps({"status": "WRITTEN", "output": args.output}, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
