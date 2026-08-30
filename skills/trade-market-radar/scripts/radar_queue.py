#!/usr/bin/env python3
"""Persistent, coalescing queue for slow LLM evaluations.

The acquisition clock writes every packet first.  This module keeps at most one
unstarted evaluation task pointing at the newest packet, while preserving the
intervening material-event summary in an append-only audit log.
"""

from __future__ import annotations

import fcntl
import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from radar_storage import atomic_append_jsonl, atomic_write_json, read_verified_json


QUEUE_SCHEMA_VERSION = 1
DEFAULT_INTERVAL_SECONDS = 3 * 60
_CLOSE_PHASES = {"PRE_CLOSE", "CLOSE_CALL_AUCTION", "CLOSED"}


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _empty() -> dict[str, Any]:
    return {
        "queue_schema_version": QUEUE_SCHEMA_VERSION,
        "current": None,
        "last_completed": None,
        "metrics": {"enqueued": 0, "coalesced": 0, "completed": 0},
    }


class EvaluationQueue:
    def __init__(self, day_dir: Path | str, *, interval_seconds: int = DEFAULT_INTERVAL_SECONDS):
        self.root = Path(day_dir)
        self.interval_seconds = interval_seconds
        self.dir = self.root / "evaluation-queue"
        self.state_path = self.dir / "current.json"
        self.history_path = self.dir / "history.jsonl"
        self.lock_path = self.dir / "queue.lock"

    def _load(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return _empty()
        state = read_verified_json(self.state_path)
        if state.get("queue_schema_version") != QUEUE_SCHEMA_VERSION:
            raise ValueError("unsupported evaluation queue schema")
        return state

    def _save(self, state: dict[str, Any]) -> None:
        atomic_write_json(self.state_path, state, overwrite=self.state_path.exists())

    def _reasons(self, packet: dict[str, Any], events: list[dict[str, Any]], state: dict[str, Any]) -> list[str]:
        reasons = []
        now = _parse_time(packet.get("generated_at"))
        completed = state.get("last_completed") or {}
        last = _parse_time(completed.get("basis_time") or completed.get("completed_at"))
        if last is None or (now is not None and (now - last).total_seconds() >= self.interval_seconds):
            reasons.append("INTERVAL_3M")
        if any(event.get("notification_eligible") for event in events):
            reasons.append("MATERIAL_CHANGE")
        if packet.get("evaluation_health", {}).get("phase") in _CLOSE_PHASES:
            reasons.append("FORCED_CLOSE")
        return reasons

    @staticmethod
    def _event_summary(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {"event_id": event.get("event_id"), "event_type": event.get("event_type"),
             "side": event.get("side"), "urgency": event.get("urgency")}
            for event in events
            if event.get("event_id")
        ]

    def enqueue(self, packet: dict[str, Any], events: list[dict[str, Any]], *, packet_ref: str) -> dict[str, Any]:
        """Queue a packet if due; pending work is coalesced to this newest packet."""
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            state = self._load()
            current = state.get("current")
            reasons = self._reasons(packet, events, state)
            now = packet["generated_at"]
            runtime_now = datetime.now().astimezone().isoformat()
            summary = self._event_summary(events)
            if current and current.get("status") == "PENDING":
                current["latest_frame_id"] = packet["basis_frame_id"]
                current["latest_packet_id"] = packet["packet_id"]
                current["latest_packet_ref"] = packet_ref
                current["latest_at"] = now
                current["reasons"] = sorted(set(current.get("reasons", []) + reasons + ["FOLLOW_LATEST"]))
                known = {item.get("event_id") for item in current.get("intermediate_events", [])}
                current["intermediate_events"] = current.get("intermediate_events", []) + [
                    item for item in summary if item.get("event_id") not in known
                ]
                state["metrics"]["coalesced"] += 1
                audit_kind = "COALESCED"
            elif reasons:
                current = {
                    "task_id": f"evaluation-task-{packet['basis_frame_id']}",
                    "status": "PENDING",
                    "requested_at": now,
                    "runtime_enqueued_at": runtime_now,
                    "latest_at": now,
                    "basis_frame_id": packet["basis_frame_id"],
                    "packet_id": packet["packet_id"],
                    "packet_ref": packet_ref,
                    "latest_frame_id": packet["basis_frame_id"],
                    "latest_packet_id": packet["packet_id"],
                    "latest_packet_ref": packet_ref,
                    "reasons": reasons,
                    "intermediate_events": summary,
                }
                state["current"] = current
                state["metrics"]["enqueued"] += 1
                audit_kind = "ENQUEUED"
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                return {"status": "NOT_DUE", "current": None, "reasons": []}
            self._save(state)
            atomic_append_jsonl(self.history_path, {
                "kind": audit_kind, "at": now, "task_id": current["task_id"],
                "latest_frame_id": current["latest_frame_id"], "reasons": current["reasons"],
            })
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            return {"status": audit_kind, "current": current, "reasons": current["reasons"]}

    def mark_started(self, packet_id: str, *, started_at: str | None = None) -> dict[str, Any] | None:
        """Record the real evaluator start time without changing the market-time basis."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", packet_id):
            raise ValueError("packet_id is not safe")
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            state = self._load()
            current = state.get("current") or {}
            if current.get("status") != "PENDING" or current.get("latest_packet_id") != packet_id:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                return None
            claim_path = self.dir / "claims" / f"{packet_id}.json"
            if claim_path.exists():
                claim = read_verified_json(claim_path)
            else:
                claim = {
                    "claim_schema_version": 1,
                    "task_id": current.get("task_id"),
                    "packet_id": packet_id,
                    "frame_id": current.get("latest_frame_id"),
                    "packet_ref": current.get("latest_packet_ref"),
                    "requested_at": current.get("latest_at"),
                    "runtime_enqueued_at": current.get("runtime_enqueued_at"),
                    "evaluator_started_at": started_at or datetime.now().astimezone().isoformat(),
                }
                atomic_write_json(claim_path, claim)
                atomic_append_jsonl(self.history_path, {
                    "kind": "STARTED", "at": claim["evaluator_started_at"],
                    "task_id": current.get("task_id"), "packet_id": packet_id,
                })
            current["evaluator_started_at"] = claim["evaluator_started_at"]
            current["evaluator_started_packet_id"] = packet_id
            state["current"] = current
            self._save(state)
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            return dict(current)

    def complete(self, evaluation: dict[str, Any], *, completed_at: str | None = None) -> bool:
        """Mark the matching latest queued packet complete after evaluation validation."""
        self.dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            state = self._load()
            current = state.get("current") or {}
            if current.get("status") != "PENDING" or current.get("latest_packet_id") != evaluation.get("source_packet_ref"):
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                return False
            runtime_completed_at = completed_at or datetime.now().astimezone().isoformat()
            state["last_completed"] = {
                "evaluation_id": evaluation.get("evaluation_id"),
                "frame_id": evaluation.get("frame_id"),
                "basis_time": evaluation.get("frame_time"),
                "completed_at": runtime_completed_at,
            }
            state["current"] = None
            state["metrics"]["completed"] += 1
            self._save(state)
            atomic_append_jsonl(self.history_path, {
                "kind": "COMPLETED", "at": runtime_completed_at,
                "task_id": current.get("task_id"), "evaluation_id": evaluation.get("evaluation_id"),
            })
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            return True

    def summary(self) -> dict[str, Any]:
        state = self._load()
        return {"current": state.get("current"), "last_completed": state.get("last_completed"),
                "metrics": state.get("metrics", {})}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Inspect the coalescing Radar V2 slow-evaluation queue")
    parser.add_argument("command", choices=("status", "next", "claim"))
    parser.add_argument("--day-dir", required=True)
    parser.add_argument("--packet-id")
    args = parser.parse_args(argv)
    queue = EvaluationQueue(args.day_dir)
    summary = queue.summary()
    if args.command == "claim":
        current = summary.get("current") or {}
        packet_id = args.packet_id or current.get("latest_packet_id")
        if not packet_id:
            raise SystemExit("no pending packet to claim")
        claimed = queue.mark_started(packet_id)
        if claimed is None:
            raise SystemExit("pending packet changed before claim")
        print(json.dumps(claimed, ensure_ascii=False, sort_keys=True))
        return
    if args.command == "next":
        print(json.dumps(summary.get("current"), ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
