#!/usr/bin/env python3
"""Per-day Wencai budget audit, separated by normal and L2 dark pools."""

from __future__ import annotations

import fcntl
import importlib.util
import os
from pathlib import Path
from typing import Any

from radar_storage import atomic_write_json, read_verified_json


POOLS = ("normal", "dark_pool")
COUNTERS = (
    "logical_queries",
    "successful_queries",
    "failed_queries",
    "provider_attempts",
)
STATE_SCHEMA_VERSION = 1
DEFAULT_QUOTA_PER_KEY = 1000


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a positive integer") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return parsed


def _nonnegative_int(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a non-negative integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a non-negative integer") from exc
    if parsed < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return parsed


def _gateway_key_counts() -> dict[str, int]:
    """Count configured gateway pools without returning or persisting key material."""
    overrides = {}
    for pool, env_name in (
        ("normal", "WENCAI_NORMAL_KEY_COUNT"),
        ("dark_pool", "WENCAI_DARK_POOL_KEY_COUNT"),
    ):
        raw = os.environ.get(env_name)
        if raw not in (None, ""):
            overrides[pool] = _nonnegative_int(raw, env_name)

    detected: dict[str, int] = {}
    try:
        path = Path.home() / ".claude/skills/trade-data-gateway/keypool.py"
        spec = importlib.util.spec_from_file_location("_radar_gateway_keypool", path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load gateway key pool: {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        detected = {
            "normal": module.KeyPool(random_start=False).size(),
            "dark_pool": module.KeyPool(random_start=False, dark_only=True).size(),
        }
    except Exception:
        # Capacity is only an estimate. If the gateway module is unavailable, one key per
        # pool is the conservative fallback; actual acquisition health remains authoritative.
        detected = {"normal": 1, "dark_pool": 1}
    return {pool: overrides.get(pool, detected[pool]) for pool in POOLS}


def _warning_level(consumed: int, capacity: int) -> str:
    if capacity <= 0 or consumed >= capacity:
        return "EXHAUSTED"
    ratio = consumed / capacity
    if ratio >= 0.95:
        return "CRITICAL"
    if ratio >= 0.80:
        return "WARN"
    return "OK"


class BudgetLedger:
    """Checksum-verified, idempotent daily Wencai query budget ledger."""

    def __init__(self, day_dir: Path | str, quota_per_key: int | None = None,
                 key_counts: dict[str, int] | None = None):
        self.day_dir = Path(day_dir)
        self.path = self.day_dir / "query-budget.json"
        self.lock_path = self.day_dir / "query-budget.lock"
        raw_quota = (os.environ.get("WENCAI_DAILY_QUOTA_PER_KEY", DEFAULT_QUOTA_PER_KEY)
                     if quota_per_key is None else quota_per_key)
        self.quota_per_key = _positive_int(raw_quota, "quota_per_key")
        counts = _gateway_key_counts() if key_counts is None else key_counts
        if set(counts) != set(POOLS):
            raise ValueError(f"key_counts must contain exactly: {', '.join(POOLS)}")
        self.key_counts = {
            pool: _nonnegative_int(counts[pool], f"key_counts.{pool}") for pool in POOLS
        }
        # Eagerly verify an existing checksum so corruption fails before new records arrive.
        if self.path.exists():
            self._validate_state(read_verified_json(self.path))

    @staticmethod
    def _empty_state() -> dict[str, Any]:
        return {
            "budget_schema_version": STATE_SCHEMA_VERSION,
            "processed_frame_ids": [],
            "counters": {
                pool: {counter: 0 for counter in COUNTERS} for pool in POOLS
            },
        }

    @staticmethod
    def _validate_state(state: Any) -> None:
        if not isinstance(state, dict):
            raise ValueError("budget state must be an object")
        if state.get("budget_schema_version") != STATE_SCHEMA_VERSION:
            raise ValueError("unsupported budget state schema")
        frames = state.get("processed_frame_ids")
        if not isinstance(frames, list) or any(not isinstance(item, str) for item in frames):
            raise ValueError("processed_frame_ids must be a string list")
        counters = state.get("counters")
        if not isinstance(counters, dict) or set(counters) != set(POOLS):
            raise ValueError("budget state pools are invalid")
        for pool in POOLS:
            values = counters[pool]
            if not isinstance(values, dict) or set(values) != set(COUNTERS):
                raise ValueError(f"budget counters are invalid for {pool}")
            for counter in COUNTERS:
                _nonnegative_int(values[counter], f"{pool}.{counter}")

    def _read_state(self) -> dict[str, Any]:
        if not self.path.exists():
            return self._empty_state()
        state = read_verified_json(self.path)
        self._validate_state(state)
        return state

    def _public_snapshot(self, state: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {
            "budget_schema_version": STATE_SCHEMA_VERSION,
            "quota_per_key": self.quota_per_key,
            "key_counts": dict(self.key_counts),
            "processed_frame_count": len(state["processed_frame_ids"]),
        }
        for pool in POOLS:
            counters = dict(state["counters"][pool])
            capacity = self.key_counts[pool] * self.quota_per_key
            consumed = counters["provider_attempts"]
            result[pool] = counters | {
                "estimated_capacity": capacity,
                "estimated_consumed": consumed,
                "estimated_remaining": max(0, capacity - consumed),
                "warning_level": _warning_level(consumed, capacity),
            }
        return result

    def snapshot(self) -> dict[str, Any]:
        self.day_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH)
            try:
                return self._public_snapshot(self._read_state())
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def record(self, frame_id: str, increments: dict[str, dict[str, int]]) -> dict[str, Any]:
        if not isinstance(frame_id, str) or not frame_id.strip():
            raise ValueError("frame_id must be a non-empty string")
        if not isinstance(increments, dict) or not set(increments).issubset(POOLS):
            raise ValueError(f"increments may contain only: {', '.join(POOLS)}")

        normalized = {pool: {counter: 0 for counter in COUNTERS} for pool in POOLS}
        for pool, values in increments.items():
            if not isinstance(values, dict) or not set(values).issubset(COUNTERS):
                raise ValueError(f"invalid increment counters for {pool}")
            for counter, value in values.items():
                normalized[pool][counter] = _nonnegative_int(value, f"{pool}.{counter}")

        self.day_dir.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                state = self._read_state()
                if frame_id in state["processed_frame_ids"]:
                    return self._public_snapshot(state)
                for pool in POOLS:
                    for counter in COUNTERS:
                        state["counters"][pool][counter] += normalized[pool][counter]
                state["processed_frame_ids"].append(frame_id)
                atomic_write_json(self.path, state, overwrite=self.path.exists())
                return self._public_snapshot(state)
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

