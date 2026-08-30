#!/usr/bin/env python3
"""Persistent semantic state for stateful intraday intent evaluation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from radar_storage import atomic_write_json, read_verified_json


STATE_VERSION = 1


def load_semantic_state(day_dir: Path | str) -> dict[str, Any]:
    path = Path(day_dir) / "semantic-state" / "current.json"
    if not path.exists():
        return {"schema_version": STATE_VERSION, "state_version": 0, "environment": {}, "sectors": {}, "stocks": {}, "published": {}}
    return read_verified_json(path)


def persist_semantic_state(day_dir: Path | str, state: dict[str, Any]) -> Path:
    path = Path(day_dir) / "semantic-state" / "current.json"
    atomic_write_json(path, state, overwrite=path.exists())
    evaluation_id = state.get("source_evaluation_id")
    if evaluation_id:
        history = Path(day_dir) / "semantic-state" / "history" / f"{evaluation_id}.json"
        if history.exists():
            if read_verified_json(history) != state:
                raise ValueError(f"semantic state history conflicts with evaluation: {evaluation_id}")
        else:
            atomic_write_json(history, state)
    return path


def state_from_evaluation(evaluation: dict[str, Any], prior: dict[str, Any]) -> dict[str, Any]:
    """Apply only the evaluator's explicit state transitions.

    Objects omitted from a bounded packet remain in state; omission is not an
    implicit invalidation.
    """
    result = {
        "schema_version": STATE_VERSION,
        "state_version": int(prior.get("state_version", 0)) + 1,
        "updated_at": evaluation.get("frame_time"),
        "source_evaluation_id": evaluation.get("evaluation_id"),
        "source_packet_ref": evaluation.get("source_packet_ref"),
        "system_version_id": evaluation.get("system_version_id"),
        "environment": dict(prior.get("environment") or {}),
        "sectors": dict(prior.get("sectors") or {}),
        "stocks": dict(prior.get("stocks") or {}),
        "published": dict(prior.get("published") or {}),
    }
    result["environment"] = dict(evaluation.get("environment") or {})
    for sector in evaluation.get("sector_states") or []:
        key = str(sector.get("sector_id") or sector.get("display_name") or "")
        if key:
            result["sectors"][key] = dict(sector)
    for stock in evaluation.get("stock_intents") or []:
        code = str(stock.get("code") or "")
        if not code:
            continue
        previous = dict(result["stocks"].get(code) or {})
        first = previous.get("first_detected_at") or stock.get("first_detected_at")
        next_value = dict(stock)
        next_value["first_detected_at"] = first
        next_value["last_changed_at"] = evaluation.get("frame_time")
        result["stocks"][code] = next_value
        result["published"][code] = {
            "frame_time": evaluation.get("frame_time"),
            "summary": stock.get("summary"),
            "change": stock.get("change"),
        }
    return result
