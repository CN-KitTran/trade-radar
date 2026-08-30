#!/usr/bin/env python3
"""Fast deterministic market-fact event detection and deduplicated reminders."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from radar_storage import IntegrityError, atomic_append_jsonl_many, read_verified_bytes


EVENT_RULE_VERSION = "radar-events-v2.0.0"
_STAGE_RANK = {"CANDIDATE": 0, "CONFIRMED": 1, "ACTIONABLE": 2, "REJECTED": 3, "EXPIRED": 3}
_URGENCY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}


def _domain(entity: dict[str, Any]) -> str:
    if entity.get("domain"):
        return entity["domain"]
    return {"INDEX": "indices", "SECTOR": "direction", "STOCK": "stock"}.get(entity.get("entity_type"), "direction")


def _event(frame_id: str, observed_at: str, entity: dict[str, Any], event_type: str,
           side: str, evidence_refs: list[str], magnitude: float) -> dict[str, Any]:
    dedup = f"{entity['entity_type']}:{entity['entity_id']}:{event_type}"
    suffix = hashlib.sha256(f"{frame_id}|{dedup}".encode("utf-8")).hexdigest()[:12]
    urgency = "HIGH" if magnitude >= (5 if event_type == "EXTREME_MOVE" else 30) else "MEDIUM"
    return {
        "event_id": f"event-{suffix}",
        "frame_id": frame_id,
        "first_seen_at": observed_at,
        "entity_type": entity["entity_type"],
        "entity_id": entity["entity_id"],
        "event_type": event_type,
        "side": side,
        "stage": "CANDIDATE",
        "novelty": "HIGH",
        "urgency": urgency,
        "confidence": "LOW",
        "actionability": "UNKNOWN",
        "domain_health": "FRESH",
        "evidence_refs": evidence_refs,
        "limitations": ["首次观察", "尚待时间连续或独立证据确认"],
        "dedup_key": dedup,
        "rule_version": EVENT_RULE_VERSION,
    }


def detect_events(current: dict[str, Any], previous: dict[str, Any] | None,
                  capabilities: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    previous_entities = {
        (entity.get("entity_type"), entity.get("entity_id")): entity
        for entity in (previous or {}).get("entities", [])
    }
    result = []
    for entity in current.get("entities", []):
        domain = _domain(entity)
        capability = capabilities.get(domain, {"status": "FRESH", "allow_event": True})
        if not capability.get("allow_event") or capability.get("status") != "FRESH":
            continue
        metrics = entity.get("metrics", {})
        refs = entity.get("evidence_refs", [])
        # A price move alone is a discovery clue, not an evaluation event.  This
        # keeps the high-frequency queue from being permanently occupied by
        # ordinary volatility.
        movement = metrics.get("return_interval_pct")
        if movement is None:
            movement = metrics.get("return_day_pct")
        price_confirmation = (
            movement is not None and abs(float(movement)) >= 0.8
        ) or bool(metrics.get("new_high")) or bool(metrics.get("new_low"))
        order_confirmation = any(
            value is not None and abs(float(value)) >= 25
            for value in (metrics.get("bid1_vol_change_pct"), metrics.get("ask1_vol_change_pct"))
        )
        # Turnover deltas are unsigned activity facts, not capital-flow direction.
        # Only an explicitly signed, provider-defined net-flow field may create
        # a directional flow event here.
        flow = metrics.get("signed_flow_yi")
        if (flow is not None and (float(flow) >= 20 or float(flow) <= -15)
                and (price_confirmation or order_confirmation)):
            result.append(_event(current["frame_id"], current["observed_at"], entity,
                                 "FLOW_PRICE_CONFIRMATION", "OPPORTUNITY" if flow > 0 else "RISK",
                                 refs, abs(float(flow))))
        prior = previous_entities.get((entity.get("entity_type"), entity.get("entity_id")), {}).get("metrics", {})
        prior_flow = prior.get("signed_flow_yi")
        if (flow is not None and prior_flow is not None and float(flow) * float(prior_flow) < 0
                and (price_confirmation or order_confirmation)):
            result.append(_event(current["frame_id"], current["observed_at"], entity,
                                 "FLOW_SIGN_REVERSAL", "OPPORTUNITY" if flow > 0 else "RISK",
                                 refs, abs(float(flow) - float(prior_flow))))
    result.sort(key=lambda event: (event["entity_type"], event["entity_id"], event["event_type"]))
    return result


class EventLedger:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else None
        self._latest: dict[str, dict[str, Any]] = {}
        if self.path is not None and self.path.exists():
            self._restore()

    def _restore(self) -> None:
        assert self.path is not None
        for line_number, line in enumerate(read_verified_bytes(self.path).splitlines(), start=1):
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise IntegrityError(
                    f"invalid event JSONL record at {self.path}:{line_number}: {exc}"
                ) from exc
            dedup_key = record.get("dedup_key")
            if not dedup_key:
                raise IntegrityError(f"event JSONL record missing dedup_key at {self.path}:{line_number}")
            self._latest[dedup_key] = record

    def upsert(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        committed = []
        for event in events:
            prior = self._latest.get(event["dedup_key"])
            eligible = prior is None
            if prior is not None:
                eligible = (
                    prior.get("side") != event.get("side")
                    or _STAGE_RANK.get(event.get("stage"), 0) > _STAGE_RANK.get(prior.get("stage"), 0)
                    or _URGENCY_RANK.get(event.get("urgency"), 0) > _URGENCY_RANK.get(prior.get("urgency"), 0)
                )
            record = dict(event)
            record["notification_eligible"] = eligible
            record["previous_event_id"] = prior.get("event_id") if prior else None
            self._latest[event["dedup_key"]] = record
            committed.append(record)
        if self.path is not None and committed:
            atomic_append_jsonl_many(self.path, committed)
        return committed
