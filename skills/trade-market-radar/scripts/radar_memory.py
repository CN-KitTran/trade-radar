#!/usr/bin/env python3
"""Durable audit records used by later review and skill optimization."""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from radar_storage import atomic_append_jsonl, atomic_write_json, read_verified_json


SH = ZoneInfo("Asia/Shanghai")
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def _safe(value: Any) -> str:
    result = _SAFE.sub("-", str(value or "unknown")).strip("-")
    return result or "unknown"


def now_iso() -> str:
    return datetime.now(SH).isoformat()


def elapsed_ms(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    return max(0, round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000))


def persist_intent_state(day_dir: Path | str, state: dict[str, Any]) -> tuple[Path, Path]:
    """Persist latest deterministic state and one immutable per-frame copy."""
    root = Path(day_dir)
    current = root / "intent-state" / "current.json"
    frame_id = _safe(state.get("frame_id"))
    history = root / "intent-state" / "history" / f"{frame_id}.json"
    atomic_write_json(current, state, overwrite=current.exists())
    if history.exists():
        if read_verified_json(history) != state:
            raise ValueError(f"intent state history conflicts with archived frame: {frame_id}")
    else:
        atomic_write_json(history, state)
    return current, history


def persist_evaluation_timing(day_dir: Path | str, record: dict[str, Any]) -> Path:
    value = dict(record)
    value.setdefault("timing_schema_version", 1)
    value["evaluator_latency_ms"] = elapsed_ms(
        value.get("evaluator_started_at"), value.get("evaluator_completed_at")
    )
    value["end_to_end_latency_ms"] = elapsed_ms(
        value.get("runtime_enqueued_at"), value.get("committed_at") or value.get("failed_at")
    )
    identity = _safe(value.get("evaluation_id") or value.get("frame_id"))
    path = Path(day_dir) / "evaluation-timing" / f"{identity}.json"
    if path.exists():
        if read_verified_json(path) != value:
            raise ValueError(f"evaluation timing conflicts with archive: {identity}")
    else:
        atomic_write_json(path, value)
    return path


def _reference_price(packet: dict[str, Any], code: str) -> float | None:
    direct = packet.get("evidence", {}).get(f"stock:{code}:price")
    if isinstance(direct, (int, float)):
        return float(direct)
    for item in packet.get("deep_stock_objects", []):
        if str(item.get("code")) != code:
            continue
        price = (item.get("features") or {}).get("price")
        if isinstance(price, (int, float)):
            return float(price)
        trajectory = item.get("trajectory") or []
        if trajectory and isinstance(trajectory[-1].get("price"), (int, float)):
            return float(trajectory[-1]["price"])
    return None


def persist_reviewable_intents(
    day_dir: Path | str,
    evaluation: dict[str, Any],
    packet: dict[str, Any],
    *,
    recorded_at: str,
) -> list[Path]:
    """Freeze every published V4 stock intent as an independently reviewable unit."""
    paths = []
    for intent in evaluation.get("stock_intents") or []:
        code = str(intent.get("code") or "")
        if not code:
            continue
        record_id = f"intent-{_safe(evaluation.get('evaluation_id'))}-{_safe(code)}"
        hypothesis = intent.get("leading_hypothesis") or {}
        record = {
            "intent_record_schema_version": 1,
            "intent_record_id": record_id,
            "evaluation_id": evaluation.get("evaluation_id"),
            "system_version_id": evaluation.get("system_version_id"),
            "source_packet_ref": evaluation.get("source_packet_ref"),
            "basis_frame_id": evaluation.get("frame_id"),
            "effective_at": evaluation.get("frame_time"),
            "recorded_at": recorded_at,
            "code": code,
            "name": intent.get("name"),
            "reference_price": _reference_price(packet, code),
            "intent": intent.get("intent"),
            "change": intent.get("change"),
            "stage": intent.get("stage"),
            "price_realization": intent.get("price_realization"),
            "confidence": intent.get("confidence"),
            "entry_stance": intent.get("entry_stance"),
            "holder_stance": intent.get("holder_stance"),
            "time_horizon": intent.get("time_horizon"),
            "summary": intent.get("summary"),
            "evidence_refs": list(intent.get("evidence_refs") or []),
            "counter_evidence_refs": list(intent.get("counter_evidence_refs") or []),
            "counter_evidence_note": intent.get("counter_evidence_note"),
            "confirmation_condition": hypothesis.get("confirmation") or intent.get("next_observation"),
            "invalidation_condition": hypothesis.get("invalidation") or intent.get("invalidation"),
            "hypothesis_deadline": hypothesis.get("deadline"),
            "review_status": "PENDING",
            "scoreability": "TEXT_CONDITIONS_ONLY",
        }
        path = Path(day_dir) / "intent-records" / f"{record_id}.json"
        if path.exists():
            if read_verified_json(path) != record:
                raise ValueError(f"intent record conflicts with archive: {record_id}")
        else:
            atomic_write_json(path, record)
        paths.append(path)
    return paths


def append_review_annotation(
    day_dir: Path | str,
    *,
    intent_record_id: str,
    label: str,
    note: str,
    created_at: str | None = None,
) -> Path:
    record_path = Path(day_dir) / "intent-records" / f"{_safe(intent_record_id)}.json"
    if not record_path.exists():
        raise ValueError(f"unknown intent record: {intent_record_id}")
    path = Path(day_dir) / "review-annotations" / "annotations.jsonl"
    timestamp = created_at or now_iso()
    atomic_append_jsonl(path, {
        "annotation_schema_version": 1,
        "annotation_id": f"annotation-{_safe(intent_record_id)}-{_safe(timestamp)}",
        "intent_record_id": intent_record_id,
        "label": label,
        "note": note,
        "created_at": timestamp,
    })
    return path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Persist review feedback for a radar intent record")
    sub = parser.add_subparsers(dest="command", required=True)
    annotate = sub.add_parser("annotate")
    annotate.add_argument("--day-dir", required=True)
    annotate.add_argument("--intent-record-id", required=True)
    annotate.add_argument("--label", required=True)
    annotate.add_argument("--note", required=True)
    annotate.add_argument("--created-at")
    args = parser.parse_args(argv)
    path = append_review_annotation(
        args.day_dir, intent_record_id=args.intent_record_id, label=args.label,
        note=args.note, created_at=args.created_at,
    )
    print(json.dumps({"status": "RECORDED", "path": str(path)}, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
