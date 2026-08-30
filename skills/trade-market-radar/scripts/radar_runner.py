#!/usr/bin/env python3
"""Archive-first V2 radar runner with a fixed acquisition clock."""

from __future__ import annotations

import argparse
import json
import os
import re
import threading
import time
from datetime import date, datetime, time as day_time, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from radar_budget import BudgetLedger
from radar_evaluation import validate_evaluation
from radar_events import EventLedger, detect_events
from radar_health import compute_health
from radar_intent_context import build_intent_context
from radar_memory import (
    now_iso,
    persist_evaluation_timing,
    persist_intent_state,
    persist_reviewable_intents,
)
from radar_packet import build_packet, freeze_packet
from radar_queue import EvaluationQueue
from radar_render_v2 import rebuild_html
from radar_semantic_state import load_semantic_state, persist_semantic_state, state_from_evaluation
from radar_stock_features import derive_stock_features
from radar_storage import (
    atomic_write_gzip_json,
    atomic_write_json,
    archive_root,
    make_id,
    read_verified_gzip_json,
    read_verified_json,
)
from radar_trend_baseline import load_trend_baseline
from radar_versions import freeze_system_bundle


SH = ZoneInfo("Asia/Shanghai")
SNAPSHOT_COLUMNS = (
    "code", "price", "pre_close", "open", "high", "low", "volume_hand", "amount_yi",
    "bid1_price", "bid1_vol_hand", "bid2_price", "bid2_vol_hand",
    "bid3_price", "bid3_vol_hand", "bid4_price", "bid4_vol_hand",
    "bid5_price", "bid5_vol_hand",
    "ask1_price", "ask1_vol_hand", "ask2_price", "ask2_vol_hand",
    "ask3_price", "ask3_vol_hand", "ask4_price", "ask4_vol_hand",
    "ask5_price", "ask5_vol_hand",
)


class RunnerAlreadyActive(RuntimeError):
    pass


class RunLock:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._owned = False

    @staticmethod
    def _alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = {"pid": os.getpid(), "started_at": datetime.now(SH).isoformat()}
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                try:
                    current = json.loads(self.path.read_text(encoding="utf-8"))
                    alive = self._alive(int(current["pid"]))
                except (OSError, ValueError, KeyError, json.JSONDecodeError):
                    alive = False
                if alive:
                    raise RunnerAlreadyActive(f"radar runner already active: {current}")
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            self._owned = True
            return
        raise RunnerAlreadyActive(f"unable to acquire runner lock: {self.path}")

    def release(self) -> None:
        if self._owned:
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
            self._owned = False

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_):
        self.release()


def _series(day: date, tz: ZoneInfo, start: day_time, end: day_time, seconds: int) -> list[datetime]:
    current = datetime.combine(day, start, tzinfo=tz)
    stop = datetime.combine(day, end, tzinfo=tz)
    result = []
    while current < stop:
        result.append(current)
        current += timedelta(seconds=seconds)
    return result


FREQUENCY_MODES = ("low", "high")


def _high_schedule_for_day(day: date, tz: ZoneInfo) -> list[datetime]:
    frames = [
        datetime.combine(day, day_time(9, 20), tzinfo=tz),
        datetime.combine(day, day_time(9, 25), tzinfo=tz),
    ]
    frames += _series(day, tz, day_time(9, 30), day_time(10, 0), 30)
    frames += _series(day, tz, day_time(10, 0), day_time(11, 30), 60)
    frames += _series(day, tz, day_time(13, 0), day_time(13, 30), 30)
    frames += _series(day, tz, day_time(13, 30), day_time(14, 30), 60)
    frames += _series(day, tz, day_time(14, 30), day_time(15, 0), 30)
    frames.append(datetime.combine(day, day_time(15, 0), tzinfo=tz))
    return sorted(set(frames))


def _low_schedule_for_day(day: date, tz: ZoneInfo) -> list[datetime]:
    frames = [
        datetime.combine(day, day_time(9, 20), tzinfo=tz),
        datetime.combine(day, day_time(9, 25), tzinfo=tz),
    ]
    frames += _series(day, tz, day_time(9, 30), day_time(11, 30), 180)
    frames += _series(day, tz, day_time(13, 0), day_time(15, 0), 180)
    frames.append(datetime.combine(day, day_time(15, 0), tzinfo=tz))
    return sorted(set(frames))


def schedule_for_day(day: date, tz: ZoneInfo = SH,
                     frequency_mode: str = "low") -> list[datetime]:
    if frequency_mode not in FREQUENCY_MODES:
        raise ValueError(
            f"unknown frequency mode: {frequency_mode!r}; expected one of {FREQUENCY_MODES}"
        )
    if frequency_mode == "high":
        return _high_schedule_for_day(day, tz)
    return _low_schedule_for_day(day, tz)


def _universe_content_key(universe: dict[str, Any]) -> tuple[Any, ...]:
    """确定性内容指纹：security_master_version 是 items 列表的 sha256，
    同版本必同内容。排除 ts / meta.latency_ms / cache_status 等每帧变化的元数据。"""
    payload = universe.get("payload", {})
    return (payload.get("security_master_version"), payload.get("trading_date"), payload.get("items"))


def _columnar_snapshot(snapshot: dict[str, Any], frame_id: str) -> dict[str, Any]:
    payload = snapshot["payload"]
    rows = payload.get("rows", [])
    columns = {field: [row.get(field) for row in rows] for field in SNAPSHOT_COLUMNS}
    return {
        "snapshot_schema_version": 2,
        "frame_id": frame_id,
        "source": snapshot.get("source"),
        "source_schema_version": snapshot.get("schema_version"),
        "capture_started_at": payload.get("capture_started_at"),
        "capture_completed_at": payload.get("capture_completed_at"),
        "capture_span_ms": payload.get("capture_span_ms"),
        "expected_count": payload.get("expected_count"),
        "returned_count": payload.get("returned_count"),
        "valid_price_count": payload.get("valid_price_count"),
        "missing_codes": payload.get("missing_codes", []),
        "security_master_version": payload.get("security_master_version"),
        "snapshot_consistency": snapshot.get("meta", {}).get("snapshot_consistency"),
        "columns": columns,
    }


def _snapshot_from_columnar(value: dict[str, Any]) -> dict[str, Any]:
    columns = value["columns"]
    count = len(columns.get("code", []))
    rows = [{key: columns[key][index] for key in columns} for index in range(count)]
    return {
        "data_type": "market_snapshot",
        "payload": {
            "frame_id": value["frame_id"],
            "capture_started_at": value.get("capture_started_at"),
            "capture_completed_at": value.get("capture_completed_at"),
            "capture_span_ms": value.get("capture_span_ms"),
            "expected_count": value.get("expected_count"),
            "returned_count": value.get("returned_count"),
            "valid_price_count": value.get("valid_price_count"),
            "missing_codes": value.get("missing_codes", []),
            "security_master_version": value.get("security_master_version"),
            "rows": rows,
        },
        "meta": {
            "snapshot_consistency": value.get("snapshot_consistency"),
            "coverage_ratio": (value.get("valid_price_count") or 0) / (value.get("expected_count") or 1),
        },
    }


def _columnar_event_features(features: dict[str, Any], frame_id: str) -> dict[str, Any]:
    stocks = features.get("stocks", [])
    return {
        "event_feature_schema_version": 1,
        "frame_id": frame_id,
        "observed_at": features.get("observed_at"),
        "columns": {
            "code": [stock.get("code") for stock in stocks],
            "amount_delta_yi": [stock.get("amount_delta_yi") for stock in stocks],
        },
    }


def _event_input_from_columnar(value: dict[str, Any]) -> dict[str, Any]:
    codes = value.get("columns", {}).get("code", [])
    deltas = value.get("columns", {}).get("amount_delta_yi", [])
    if len(codes) != len(deltas):
        raise ValueError("event feature columns have inconsistent lengths")
    return {
        "frame_id": value["frame_id"],
        "observed_at": value["observed_at"],
        "entities": [
            {
                "entity_type": "STOCK", "entity_id": code, "domain": "stock",
                "metrics": {"amount_delta_yi": delta},
                "evidence_refs": [f"stock:{code}:amount_delta_yi"],
            }
            for code, delta in zip(codes, deltas)
        ],
    }


def load_checkpoint(day_dir: Path | str) -> dict[str, Any] | None:
    path = Path(day_dir) / "checkpoint" / "current.json"
    if not path.exists():
        return None
    return read_verified_json(path)


class RadarRunner:
    def __init__(self, *, day_dir: Path | str, system_version: dict[str, Any],
                 acquire: Callable[[datetime, str], dict[str, Any]],
                 evaluator: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
                 decision_mode: str = "SIGNAL_ONLY",
                 frequency_mode: str = "low",
                 render_output: Path | str | None = None,
                 budget_ledger: BudgetLedger | None = None,
                 trend_baseline: dict[str, Any] | None = None):
        self.day_dir = Path(day_dir)
        self.day_dir.mkdir(parents=True, exist_ok=True)
        self.system_version = system_version
        self.acquire = acquire
        self.evaluator = evaluator
        self.decision_mode = decision_mode
        if frequency_mode not in FREQUENCY_MODES:
            raise ValueError(
                f"unknown frequency mode: {frequency_mode!r}; expected one of {FREQUENCY_MODES}"
            )
        self.frequency_mode = frequency_mode
        self.render_output = Path(render_output) if render_output is not None else None
        self.budget = budget_ledger or BudgetLedger(self.day_dir)
        self._capture_lock = threading.Lock()
        self.events = EventLedger(self.day_dir / "events" / "events.jsonl")
        self.trend_baseline = trend_baseline or {"status": "UNAVAILABLE", "reason": "NOT_CONFIGURED"}

    def _previous_snapshot(self) -> dict[str, Any] | None:
        checkpoint = load_checkpoint(self.day_dir)
        if not checkpoint or not checkpoint.get("snapshot_ref"):
            return None
        path = self.day_dir / checkpoint["snapshot_ref"]
        if not path.exists():
            return None
        return _snapshot_from_columnar(read_verified_gzip_json(path))

    def _previous_event_input(self) -> dict[str, Any] | None:
        checkpoint = load_checkpoint(self.day_dir)
        if not checkpoint or not checkpoint.get("event_feature_ref"):
            return None
        path = self.day_dir / checkpoint["event_feature_ref"]
        if not path.exists():
            return None
        return _event_input_from_columnar(read_verified_gzip_json(path))

    def _previous_intent_state(self) -> dict[str, Any] | None:
        path = self.day_dir / "intent-state" / "current.json"
        return read_verified_json(path) if path.exists() else None

    def _semantic_state(self) -> dict[str, Any]:
        return load_semantic_state(self.day_dir)

    def _persist_universe(self, universe: dict[str, Any] | None) -> Path | None:
        if not universe:
            return None
        version = universe.get("payload", {}).get("security_master_version")
        if not version or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(version)):
            raise ValueError("universe requires a safe security_master_version")
        relative = Path("universe") / f"{version}.json"
        target = self.day_dir / relative
        if target.exists():
            if _universe_content_key(read_verified_json(target)) != _universe_content_key(universe):
                raise ValueError(f"security master version conflicts with archive: {version}")
        else:
            atomic_write_json(target, universe)
        return relative

    def capture_frame(self, scheduled_at: datetime, sequence: int) -> dict[str, Any]:
        if not self._capture_lock.acquire(blocking=False):
            return {"status": "FRAME_SKIPPED_OVERLAP", "scheduled_at": scheduled_at.isoformat()}
        try:
            frame_id = make_id("frame", scheduled_at, sequence, subject="stock")
            acquired = self.acquire(scheduled_at, frame_id)
            capture_profile = acquired.get("capture_profile", "LIVE_FULL")
            snapshot = acquired["market_snapshot"]
            actual_master = acquired.get("universe", {}).get("payload", {}).get("security_master_version")
            expected_master = self.system_version.get("components", {}).get("security_master_version")
            if expected_master and actual_master != expected_master:
                raise ValueError(
                    f"security master mismatch: active={expected_master!r}, acquired={actual_master!r}"
                )
            universe_rel = self._persist_universe(acquired.get("universe"))
            snapshot_value = _columnar_snapshot(snapshot, frame_id)
            snapshot_rel = Path("stock-snapshots") / f"{frame_id}.json.gz"
            atomic_write_gzip_json(self.day_dir / snapshot_rel, snapshot_value)
            board_raw = acquired.get("board_raw")
            board_raw_rel = None
            if board_raw is not None:
                board_raw_rel = Path("raw") / f"{frame_id}-board.json"
                atomic_write_json(self.day_dir / board_raw_rel, board_raw)
            query_budget_increment = acquired.get("query_budget_increment")
            if query_budget_increment is None and isinstance(board_raw, dict):
                query_budget_increment = board_raw.get("query_budget_increment")
            query_budget_increment = query_budget_increment or {}
            query_budget = self.budget.record(frame_id, query_budget_increment)

            previous = self._previous_snapshot()
            features = derive_stock_features(snapshot, previous)
            event_feature_rel = Path("event-features") / f"{frame_id}.json.gz"
            atomic_write_gzip_json(
                self.day_dir / event_feature_rel,
                _columnar_event_features(features, frame_id),
            )
            captured_at = snapshot["payload"]["capture_completed_at"]
            observations = dict(acquired.get("domain_observations", {}))
            source_stock_observation = observations.get("stock", {})
            observations["stock"] = {
                "observed_at": captured_at,
                "available": bool(snapshot["payload"].get("rows"))
                and source_stock_observation.get("available", True),
                "semantic_trusted": source_stock_observation.get("semantic_trusted", True)
                and snapshot.get("meta", {}).get("snapshot_consistency") != "UNTRUSTED",
            }
            health_frame = {
                "frame_id": frame_id,
                "generated_at": captured_at,
                "domain_observations": observations,
            }
            prior_health = (load_checkpoint(self.day_dir) or {}).get("evaluation_health")
            health = compute_health(health_frame, datetime.fromisoformat(captured_at),
                                    prior_valid=prior_health, decision_mode=self.decision_mode)

            evidence = dict(acquired.get("evidence", {}))
            prior_intent_state = self._previous_intent_state() or {}
            if capture_profile == "AUCTION_LIGHT":
                intent_context = {
                    "changed_sectors": [], "stock_candidates": [], "events": [],
                    "evidence": {}, "state": prior_intent_state,
                }
            else:
                semantic_state = self._semantic_state()
                intent_context = build_intent_context(
                    frame_id=frame_id,
                    observed_at=captured_at,
                    board=acquired.get("board_raw") or {},
                    stock_features=features["stocks"],
                    prior_state=prior_intent_state,
                    premarket_baseline=self.trend_baseline,
                    semantic_state=semantic_state,
                )
                market_history = list(prior_intent_state.get("market_history") or [])[-4:]
                context = acquired.get("market_context") or {}
                market_history.append({
                    "observed_at": captured_at,
                    "indices": context.get("indices") or context.get("index"),
                    "breadth": context.get("breadth"),
                    "flow": context.get("flow"),
                    "capture_profile": capture_profile,
                })
                intent_context["state"]["market_history"] = market_history
                persist_intent_state(self.day_dir, intent_context["state"])
            evidence.update(intent_context["evidence"])
            entities = []
            for stock in features["stocks"]:
                refs = []
                for key, value in stock.items():
                    if key in {"code", "name"}:
                        continue
                    ref = f"stock:{stock['code']}:{key}"
                    evidence[ref] = value
                    refs.append(ref)
                entities.append({
                    "entity_type": "STOCK", "entity_id": stock["code"], "domain": "stock",
                    "metrics": stock, "evidence_refs": refs,
                })
            current_event_input = {"frame_id": frame_id, "observed_at": captured_at, "entities": entities}
            previous_event_input = self._previous_event_input()
            event_records = self.events.upsert(
                detect_events(current_event_input, previous_event_input, health["capabilities"])
                + intent_context["events"]
            )
            features_by_code = {item["code"]: item for item in features["stocks"]}
            promoted = []
            promoted_codes = set()
            for event in event_records:
                code = event.get("entity_id")
                if event.get("entity_type") != "STOCK" or code in promoted_codes or code not in features_by_code:
                    continue
                promoted_codes.add(code)
                stock = features_by_code[code]
                promoted.append({
                    "code": code,
                    "name": stock.get("name"),
                    "priority_class": event.get("priority_class", "NORMAL"),
                    "urgency": event.get("urgency", "MEDIUM"),
                    "novelty": event.get("novelty", "HIGH"),
                    "source_event_ids": [event["event_id"]],
                    "feature_refs": event.get("evidence_refs", []),
                    "features": stock,
                })
            deep_objects = list(intent_context["stock_candidates"]) + list(acquired.get("deep_stock_objects", []))
            existing_codes = {item.get("code") for item in deep_objects}
            deep_objects.extend(item for item in promoted if item["code"] not in existing_codes)

            compact = {
                "compact_schema_version": 2,
                "frame_id": frame_id,
                "frequency_mode": self.frequency_mode,
                "capture_profile": capture_profile,
                "scheduled_at": scheduled_at.isoformat(),
                "captured_at": captured_at,
                "snapshot_ref": str(snapshot_rel),
                "evaluation_health": health,
                "stock_features": {
                    "frame_id": features["frame_id"],
                    "observed_at": features["observed_at"],
                    "stock_count": len(features["stocks"]),
                    "breadth": features["breadth"],
                    "limitations": features["limitations"],
                },
                "market_context": acquired.get("market_context", {}) | {
                    "trajectory": intent_context.get("state", {}).get("market_history", []),
                },
                "premarket_baseline": self.trend_baseline,
                "intent_context": {
                    "changed_sector_count": len(intent_context["changed_sectors"]),
                    "stock_candidate_count": len(intent_context["stock_candidates"]),
                },
                "evidence": evidence,
                "query_budget_increment": query_budget_increment,
                "query_budget": query_budget,
            }
            compact_rel = Path("compact") / f"{frame_id}.json"
            atomic_write_json(self.day_dir / compact_rel, compact)

            packet_frame = {
                "frame_id": frame_id,
                "observed_at": captured_at,
                "system_version_id": self.system_version["system_version_id"],
                "system_version_ref": self.system_version["system_version_ref"],
                "market_context": acquired.get("market_context", {}),
                "premarket_baseline": self.trend_baseline,
                "changed_directions": intent_context["changed_sectors"],
                "deep_stock_objects": deep_objects,
                "evidence": evidence,
            }
            packet = build_packet(packet_frame, health, event_records, state={
                "portfolio_context": {"mode": self.decision_mode, "status": "MISSING"},
                "intermediate_event_summary": acquired.get("intermediate_event_summary", {}),
                "semantic_state": self._semantic_state(),
            })
            packet_path = freeze_packet(packet, self.day_dir)
            queue_result = (
                {"status": "SKIPPED_AUCTION", "current": None, "reasons": []}
                if capture_profile == "AUCTION_LIGHT"
                else EvaluationQueue(self.day_dir).enqueue(
                    packet, event_records, packet_ref=str(packet_path.relative_to(self.day_dir))
                )
            )
            checkpoint = {
                "schema_version": 2,
                "frame_id": frame_id,
                "frequency_mode": self.frequency_mode,
                "capture_profile": capture_profile,
                "scheduled_at": scheduled_at.isoformat(),
                "captured_at": captured_at,
                "snapshot_ref": str(snapshot_rel),
                "event_feature_ref": str(event_feature_rel),
                "universe_ref": str(universe_rel) if universe_rel else None,
                "compact_ref": str(compact_rel),
                "packet_ref": str(packet_path.relative_to(self.day_dir)),
                "system_version_bundle_ref": (
                    f"system-version-bundles/{self.system_version['system_version_id']}.json"
                    if (self.day_dir / "system-version-bundles" /
                        f"{self.system_version['system_version_id']}.json").exists()
                    else None
                ),
                "intent_state_ref": "intent-state/current.json" if capture_profile != "AUCTION_LIGHT" else None,
                "semantic_state_ref": "semantic-state/current.json" if (self.day_dir / "semantic-state" / "current.json").exists() else None,
                "board_raw_ref": str(board_raw_rel) if board_raw_rel else None,
                "premarket_baseline": {
                    "status": self.trend_baseline.get("status"),
                    "decision_date": self.trend_baseline.get("decision_date"),
                    "source_path": self.trend_baseline.get("source_path"),
                },
                "evaluation_health": health,
                "query_budget_increment": query_budget_increment,
                "query_budget": query_budget,
                "evaluation_queue": queue_result,
            }
            atomic_write_json(self.day_dir / "checkpoint" / "current.json", checkpoint, overwrite=True)
            if self.render_output is not None:
                rebuild_day_html(self.day_dir, self.render_output)
            return {"status": "PACKET_READY", "frame_id": frame_id,
                    "frequency_mode": self.frequency_mode, "capture_profile": capture_profile,
                    "packet": packet,
                    "packet_path": str(packet_path), "checkpoint": checkpoint,
                    "evaluation_queue": queue_result,
                    "query_budget_increment": query_budget_increment,
                    "query_budget": query_budget}
        finally:
            self._capture_lock.release()

    def run_frame(self, scheduled_at: datetime, sequence: int) -> dict[str, Any]:
        captured = self.capture_frame(scheduled_at, sequence)
        if (captured["status"] != "PACKET_READY"
                or captured.get("capture_profile") == "AUCTION_LIGHT"
                or self.evaluator is None
                # Capture is deliberately faster than semantic evaluation.  A
                # coalesced packet updates the pending task's latest facts, but
                # must not start a second evaluator for the same review window.
                # Only a newly due queue task is eligible for synchronous
                # execution in this adapter.
                or captured.get("evaluation_queue", {}).get("status") != "ENQUEUED"):
            captured.pop("packet", None)
            return captured
        packet = captured["packet"]
        evaluator_started_at = now_iso()
        queue_task = EvaluationQueue(self.day_dir).mark_started(
            packet["packet_id"], started_at=evaluator_started_at
        ) or captured.get("evaluation_queue", {}).get("current", {})
        timing = {
            "evaluation_id": None,
            "frame_id": packet["basis_frame_id"],
            "packet_id": packet["packet_id"],
            "system_version_id": packet["system_version_id"],
            "basis_frame_time": packet["generated_at"],
            "requested_at": queue_task.get("latest_at") or packet["generated_at"],
            "runtime_enqueued_at": queue_task.get("runtime_enqueued_at"),
            "evaluator_started_at": evaluator_started_at,
        }
        try:
            evaluation = self.evaluator(packet)
        except Exception as exc:
            evaluator_completed_at = now_iso()
            failure = {
                "failure_id": f"llm-failure-{captured['frame_id']}",
                "frame_id": captured["frame_id"],
                "packet_id": packet["packet_id"],
                "failure_type": "LLM_EVALUATION_FAILED",
                "error": f"{type(exc).__name__}: {exc}",
                "recorded_at": datetime.now(SH).isoformat(),
            }
            atomic_write_json(self.day_dir / "failures" / f"{failure['failure_id']}.json", failure)
            persist_evaluation_timing(self.day_dir, timing | {
                "status": "LLM_EVALUATION_FAILED",
                "evaluator_completed_at": evaluator_completed_at,
                "failed_at": failure["recorded_at"],
                "error_type": type(exc).__name__,
            })
            return {"status": "LLM_EVALUATION_FAILED", "frame_id": captured["frame_id"],
                    "frequency_mode": self.frequency_mode,
                    "packet_path": captured["packet_path"], "error": failure["error"],
                    "query_budget": captured.get("query_budget")}
        evaluator_completed_at = now_iso()
        committed = commit_evaluation(
            self.day_dir, evaluation, packet, render_output=self.render_output,
            timing=timing | {
                "evaluation_id": evaluation.get("evaluation_id"),
                "evaluator_completed_at": evaluator_completed_at,
            },
        )
        if committed["status"] == "EVALUATION_REJECTED":
            return {"status": committed["status"], "frame_id": captured["frame_id"],
                    "frequency_mode": self.frequency_mode,
                    "errors": committed["errors"],
                    "query_budget": captured.get("query_budget")}
        current = load_checkpoint(self.day_dir)
        if current and current.get("frame_id") == captured["frame_id"]:
            checkpoint = current | {
                "evaluation_ref": str(Path(committed["evaluation_path"]).relative_to(self.day_dir))
            }
            atomic_write_json(self.day_dir / "checkpoint" / "current.json", checkpoint, overwrite=True)
        return {"status": "EVALUATION_COMMITTED", "frame_id": captured["frame_id"],
                "frequency_mode": self.frequency_mode,
                "query_budget": captured.get("query_budget"),
                "evaluation_path": committed["evaluation_path"],
                "packet_path": captured["packet_path"]}


def _verified_json_files(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [read_verified_json(item) for item in sorted(path.glob("*.json"))]


def rebuild_day_html(day_dir: Path | str, output: Path | str, *, title: str | None = None) -> Path:
    root = Path(day_dir)
    decisions_by_frame: dict[str, list[dict[str, Any]]] = {}
    for decision in _verified_json_files(root / "decisions"):
        decisions_by_frame.setdefault(decision.get("basis_frame_id", ""), []).append(decision)

    entries = []
    for evaluation in _verified_json_files(root / "eval"):
        packet_id = evaluation.get("source_packet_ref")
        if not packet_id:
            raise ValueError(f"evaluation missing source_packet_ref: {evaluation.get('evaluation_id')}")
        packet = read_verified_json(root / "packets" / f"{packet_id}.json")
        proposal_ids = {
            proposal.get("action_proposal_id")
            for proposal in evaluation.get("stock_decisions", [])
            if proposal.get("action_proposal_id")
        }
        decisions = [
            item for item in decisions_by_frame.get(evaluation.get("frame_id", ""), [])
            if not proposal_ids or item.get("action_proposal_id") in proposal_ids
        ]
        entries.append((evaluation, packet["evaluation_health"], decisions))
    day = root.name
    checkpoint = load_checkpoint(root) or {}
    runtime_state = {
        "frequency_mode": checkpoint.get("frequency_mode", "low"),
        "capture_profile": checkpoint.get("capture_profile", "LIVE_FULL"),
        "query_budget": checkpoint.get("query_budget", {}),
        "evaluation_coverage": {
            "captured_frames": checkpoint.get("query_budget", {}).get("processed_frame_count", 0),
            "committed_evaluations": len(entries),
            **EvaluationQueue(root).summary(),
        },
    }
    board_ref = checkpoint.get("board_raw_ref")
    if board_ref:
        board_path = root / board_ref
        if board_path.exists():
            board = read_verified_json(board_path)
            runtime_state["background_cache"] = board.get("background_cache", {})
            if checkpoint.get("capture_profile") == "AUCTION_LIGHT":
                auction = board.get("auction", {})
                runtime_state["auction_preview"] = {
                    "at": checkpoint.get("captured_at"),
                    "leaders": len(auction.get("leaders", [])),
                    "limit_candidates": len(auction.get("limit_candidates", [])),
                }
    return rebuild_html(
        output, entries, title=title or f"{day} 雷达", runtime_state=runtime_state
    )


def _persist_review_signals(root: Path, evaluation: dict[str, Any]) -> None:
    """Persist validated observation-only signals without fabricating a trade action."""
    for signal in evaluation.get("review_signals", []):
        stored = dict(signal)
        stored.update({
            "source_evaluation_id": evaluation["evaluation_id"],
            "source_packet_ref": evaluation["source_packet_ref"],
            "system_version_id": evaluation["system_version_id"],
            "status": "OPEN",
        })
        path = root / "signals" / f"{signal['signal_id']}.json"
        if path.exists():
            if read_verified_json(path) != stored:
                raise ValueError(f"review signal conflicts with existing archive: {path}")
            continue
        atomic_write_json(path, stored)


def commit_evaluation(
    day_dir: Path | str,
    evaluation: dict[str, Any],
    packet: dict[str, Any],
    *,
    render_output: Path | str | None = None,
    timing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root = Path(day_dir)
    validation_started_at = now_iso()
    queue_current = (EvaluationQueue(root).summary().get("current") or {})
    queue_claim = {}
    packet_id = str(packet.get("packet_id") or "")
    claim_path = root / "evaluation-queue" / "claims" / f"{packet_id}.json"
    if re.fullmatch(r"[A-Za-z0-9_.-]+", packet_id) and claim_path.exists():
        queue_claim = read_verified_json(claim_path)
    timing_record = dict(timing or {})
    timing_record.update({
        "evaluation_id": evaluation.get("evaluation_id"),
        "frame_id": evaluation.get("frame_id"),
        "packet_id": packet.get("packet_id"),
        "system_version_id": evaluation.get("system_version_id"),
        "basis_frame_time": evaluation.get("frame_time"),
        "requested_at": (timing_record.get("requested_at") or queue_claim.get("requested_at")
                         or queue_current.get("latest_at") or evaluation.get("frame_time")),
        "runtime_enqueued_at": (timing_record.get("runtime_enqueued_at")
                                or queue_claim.get("runtime_enqueued_at")
                                or queue_current.get("runtime_enqueued_at")),
        "evaluator_started_at": (timing_record.get("evaluator_started_at")
                                 or queue_claim.get("evaluator_started_at")
                                 or queue_current.get("evaluator_started_at")),
        "validation_started_at": validation_started_at,
    })
    # In the external/Subagent path, receipt by commit-evaluation is the first
    # trustworthy observation that inference has finished.  Keep it separate
    # from market basis time and label the observation rather than fabricating
    # a model-reported timestamp.
    if timing_record.get("evaluator_started_at") and not timing_record.get("evaluator_completed_at"):
        timing_record["evaluator_completed_at"] = validation_started_at
        timing_record["evaluator_completion_observation"] = "COMMIT_RECEIVED"
    errors = validate_evaluation(evaluation, packet)
    if errors:
        rejected = {
            "evaluation": evaluation,
            "validation_errors": errors,
            "packet_id": packet["packet_id"],
        }
        rejected_path = root / "eval-rejected" / (
            f"{evaluation.get('evaluation_id', 'unknown')}-{packet['basis_frame_id']}.json"
        )
        atomic_write_json(rejected_path, rejected)
        rejected_at = now_iso()
        persist_evaluation_timing(root, timing_record | {
            "status": "EVALUATION_REJECTED", "failed_at": rejected_at,
            "validation_error_count": len(errors),
        })
        return {"status": "EVALUATION_REJECTED", "errors": errors,
                "rejected_path": str(rejected_path)}
    eval_path = root / "eval" / f"{evaluation['evaluation_id']}.json"
    atomic_write_json(eval_path, evaluation)
    semantic_state = state_from_evaluation(evaluation, load_semantic_state(root))
    semantic_state_path = persist_semantic_state(root, semantic_state)
    _persist_review_signals(root, evaluation)
    committed_at = now_iso()
    intent_paths = persist_reviewable_intents(
        root, evaluation, packet, recorded_at=committed_at
    )
    timing_path = persist_evaluation_timing(root, timing_record | {
        "status": "EVALUATION_COMMITTED", "committed_at": committed_at,
    })
    EvaluationQueue(root).complete(evaluation, completed_at=committed_at)
    if render_output is not None:
        rebuild_day_html(root, render_output)
    return {"status": "EVALUATION_COMMITTED", "evaluation_path": str(eval_path),
            "semantic_state_path": str(semantic_state_path),
            "timing_path": str(timing_path),
            "intent_record_paths": [str(path) for path in intent_paths]}


def run_schedule(
    runner: RadarRunner,
    instants: list[datetime],
    *,
    now_fn: Callable[[], datetime] = lambda: datetime.now(SH),
    sleep_fn: Callable[[float], None] = time.sleep,
    late_tolerance_seconds: float = 5.0,
    on_result: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    results = []
    for sequence, scheduled_at in enumerate(instants, start=1):
        delay = (scheduled_at - now_fn()).total_seconds()
        if delay < -late_tolerance_seconds:
            result = {"status": "FRAME_SKIPPED_PAST", "scheduled_at": scheduled_at.isoformat()}
            results.append(result)
            if on_result:
                on_result(result)
            continue
        if delay > 0:
            sleep_fn(delay)
        try:
            result = runner.capture_frame(scheduled_at, sequence)
            result.pop("packet", None)
        except Exception as exc:
            result = {
                "status": "FRAME_FAILED",
                "scheduled_at": scheduled_at.isoformat(),
                "error": f"{type(exc).__name__}: {exc}",
            }
            failure_id = make_id("runtime-failure", scheduled_at, sequence, subject="stock")
            atomic_write_json(runner.day_dir / "failures" / f"{failure_id}.json", result)
        results.append(result)
        if on_result:
            on_result(result)
    return results


def _load_input(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_archived_evaluation_packet(
    day_dir: Path | str,
    evaluation: dict[str, Any],
    *,
    supplied_path: Path | str | None = None,
) -> dict[str, Any]:
    packet_id = evaluation.get("source_packet_ref")
    if not packet_id or not re.fullmatch(r"[A-Za-z0-9_.-]+", str(packet_id)):
        raise ValueError("evaluation source_packet_ref is not a safe packet ID")
    archived = read_verified_json(Path(day_dir) / "packets" / f"{packet_id}.json")
    if supplied_path is not None and read_verified_json(supplied_path) != archived:
        raise ValueError("supplied packet differs from frozen day archive")
    return archived


def _resolve_day_dir(args: argparse.Namespace, day: date) -> Path:
    if getattr(args, "day_dir", None):
        return Path(args.day_dir).expanduser()
    return archive_root(day, getattr(args, "archive_root", None))


def _persist_system_version(day_dir: Path, system_version: dict[str, Any]) -> dict[str, Any]:
    version = dict(system_version)
    version_id = version.get("system_version_id")
    if not version_id:
        raise ValueError("system_version_id is required")
    relative = Path("system-versions") / f"{version_id}.json"
    version.setdefault("system_version_ref", str(relative))
    target = day_dir / relative
    if target.exists():
        if read_verified_json(target) != version:
            raise ValueError(f"system version ID conflicts with archived content: {version_id}")
    else:
        atomic_write_json(target, version)
    freeze_system_bundle(day_dir, version)
    return version


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True), flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Radar V2 fixed-clock archive-first runner")
    sub = parser.add_subparsers(dest="command", required=True)
    schedule_cmd = sub.add_parser("schedule", help="print the fixed V2 frame schedule")
    schedule_cmd.add_argument("--date", required=True)
    schedule_cmd.add_argument("--frequency-mode", choices=FREQUENCY_MODES, default="low")
    resume_cmd = sub.add_parser("resume", help="read the last verified checkpoint")
    resume_cmd.add_argument("--day-dir", required=True)
    frame_cmd = sub.add_parser("frame", help="legacy-compatible prepared-input V2 frame")
    frame_cmd.add_argument("--scheduled-at", required=True)
    frame_cmd.add_argument("--sequence", type=int, required=True)
    frame_cmd.add_argument("--day-dir", required=True)
    frame_cmd.add_argument("--system-version-json", required=True)
    frame_cmd.add_argument("--input-json", required=True)
    frame_cmd.add_argument("--output-html")
    frame_cmd.add_argument("--vault-root")

    live_cmd = sub.add_parser("live-frame", help="capture one live frame without invoking an LLM")
    live_cmd.add_argument("--scheduled-at", required=True)
    live_cmd.add_argument("--sequence", type=int, required=True)
    live_cmd.add_argument("--system-version-json", required=True)
    live_cmd.add_argument("--day-dir")
    live_cmd.add_argument("--archive-root")
    live_cmd.add_argument("--decision-mode", choices=("SIGNAL_ONLY", "PORTFOLIO_AWARE"), default="SIGNAL_ONLY")
    live_cmd.add_argument("--frequency-mode", choices=FREQUENCY_MODES, default="low")
    live_cmd.add_argument("--output-html")
    live_cmd.add_argument("--vault-root")

    day_cmd = sub.add_parser("run-day", help="run the fixed acquisition clock without waiting for an LLM")
    day_cmd.add_argument("--date", required=True)
    day_cmd.add_argument("--system-version-json", required=True)
    day_cmd.add_argument("--day-dir")
    day_cmd.add_argument("--archive-root")
    day_cmd.add_argument("--decision-mode", choices=("SIGNAL_ONLY", "PORTFOLIO_AWARE"), default="SIGNAL_ONLY")
    day_cmd.add_argument("--frequency-mode", choices=FREQUENCY_MODES, default="low")
    day_cmd.add_argument("--output-html")
    day_cmd.add_argument("--vault-root")

    commit_cmd = sub.add_parser("commit-evaluation", help="validate and archive one frozen-packet evaluation")
    commit_cmd.add_argument("--evaluation-json", required=True)
    commit_cmd.add_argument("--packet-json")
    commit_cmd.add_argument("--day-dir", required=True)
    commit_cmd.add_argument("--output-html")

    render_cmd = sub.add_parser("render", help="rebuild HTML only from verified V2 archives")
    render_cmd.add_argument("--day-dir", required=True)
    render_cmd.add_argument("--output-html", required=True)
    render_cmd.add_argument("--title")
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "schedule":
        for instant in schedule_for_day(
            date.fromisoformat(args.date), SH, frequency_mode=args.frequency_mode
        ):
            print(instant.isoformat())
        return
    if args.command == "resume":
        print(json.dumps(load_checkpoint(args.day_dir), ensure_ascii=False, indent=2))
        return
    if args.command == "render":
        path = rebuild_day_html(args.day_dir, args.output_html, title=args.title)
        _print_json({"status": "RENDERED", "output_html": str(path)})
        return
    if args.command == "commit-evaluation":
        evaluation = _load_input(args.evaluation_json)
        packet = load_archived_evaluation_packet(
            args.day_dir, evaluation,
            supplied_path=Path(args.packet_json) if args.packet_json else None,
        )
        result = commit_evaluation(
            args.day_dir, evaluation, packet, render_output=args.output_html
        )
        _print_json(result)
        if result["status"] != "EVALUATION_COMMITTED":
            raise SystemExit(2)
        return

    scheduled_at = datetime.fromisoformat(args.scheduled_at) if hasattr(args, "scheduled_at") else None
    if scheduled_at is not None and (scheduled_at.tzinfo is None or scheduled_at.utcoffset() is None):
        parser.error("--scheduled-at must be timezone-aware")
    day = date.fromisoformat(args.date) if args.command == "run-day" else scheduled_at.date()
    day_dir = _resolve_day_dir(args, day)
    system_version = _persist_system_version(day_dir, _load_input(args.system_version_json))

    vault_root = Path(args.vault_root).expanduser() if getattr(args, "vault_root", None) else None
    if vault_root is None and (Path.cwd() / "investment" / "trend").exists():
        vault_root = Path.cwd()
    trend_baseline = load_trend_baseline(vault_root, day)

    if args.command == "frame":
        acquired = _load_input(args.input_json)
        runner = RadarRunner(
            day_dir=day_dir, system_version=system_version,
            acquire=lambda _scheduled, _frame: acquired,
            frequency_mode="low",
            render_output=args.output_html,
            trend_baseline=trend_baseline,
        )
        _print_json(runner.run_frame(scheduled_at, args.sequence))
        return

    from radar_acquire import LiveAcquirer

    acquirer = LiveAcquirer()
    runner = RadarRunner(
        day_dir=day_dir, system_version=system_version, acquire=acquirer,
        evaluator=None, decision_mode=args.decision_mode,
        frequency_mode=args.frequency_mode, render_output=getattr(args, "output_html", None),
        trend_baseline=trend_baseline,
    )
    lock = RunLock(day_dir / "runner.lock")
    with lock:
        acquirer.prepare(day.isoformat())
        if args.command == "live-frame":
            result = runner.capture_frame(scheduled_at, args.sequence)
            result.pop("packet", None)
            _print_json(result)
            return
        run_schedule(
            runner,
            schedule_for_day(day, frequency_mode=args.frequency_mode),
            on_result=_print_json,
        )


if __name__ == "__main__":
    main()
