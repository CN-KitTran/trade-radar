#!/usr/bin/env python3
"""Cheap stock-path and market-breadth facts derived from market snapshots."""

from __future__ import annotations

from datetime import datetime
from typing import Any


def _parse_time(value: str) -> datetime:
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("snapshot capture time must be timezone-aware")
    return result


def _pct(current: float | None, previous: float | None) -> float | None:
    if current is None or previous in (None, 0):
        return None
    return (float(current) / float(previous) - 1) * 100


def _change_pct(current: float | None, previous: float | None) -> float | None:
    if current is None or previous in (None, 0):
        return None
    return (float(current) - float(previous)) / abs(float(previous)) * 100


def _depth_total(row: dict[str, Any], side: str) -> float | None:
    values = [row.get(f"{side}{level}_vol_hand") for level in range(1, 6)]
    present = [float(value) for value in values if isinstance(value, (int, float))]
    return sum(present) if present else None


def derive_stock_features(snapshot: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    if snapshot.get("data_type") != "market_snapshot":
        raise ValueError("stock features require a market_snapshot envelope")
    payload = snapshot["payload"]
    previous_payload = (previous or {}).get("payload", {})
    previous_rows = {row["code"]: row for row in previous_payload.get("rows", [])}
    elapsed_minutes = None
    if previous:
        elapsed_minutes = (
            _parse_time(payload["capture_completed_at"])
            - _parse_time(previous_payload["capture_completed_at"])
        ).total_seconds() / 60
        if elapsed_minutes <= 0:
            raise ValueError("snapshot times must increase")

    stocks = []
    for row in payload.get("rows", []):
        prior = previous_rows.get(row["code"], {})
        amount_delta = None
        volume_delta = None
        if prior and row.get("amount_yi") is not None and prior.get("amount_yi") is not None:
            amount_delta = float(row["amount_yi"]) - float(prior["amount_yi"])
        if prior and row.get("volume_hand") is not None and prior.get("volume_hand") is not None:
            volume_delta = float(row["volume_hand"]) - float(prior["volume_hand"])
        stocks.append({
            "code": row["code"],
            "name": row.get("name"),
            "price": row.get("price"),
            "return_interval_pct": _pct(row.get("price"), prior.get("price")),
            "return_open_pct": _pct(row.get("price"), row.get("open")),
            "return_day_pct": _pct(row.get("price"), row.get("pre_close")),
            "distance_from_high_pct": _pct(row.get("price"), row.get("high")),
            "distance_from_low_pct": _pct(row.get("price"), row.get("low")),
            "new_high": bool(prior and row.get("high") is not None and prior.get("high") is not None
                             and row["high"] > prior["high"]),
            "new_low": bool(prior and row.get("low") is not None and prior.get("low") is not None
                            and row["low"] < prior["low"]),
            "amount_delta_yi": amount_delta,
            "turnover_delta_yi": amount_delta,
            "volume_delta_hand": volume_delta,
            "amount_rate_yi_per_minute": amount_delta / elapsed_minutes
            if amount_delta is not None and elapsed_minutes else None,
            "bid1_vol_change_pct": _change_pct(row.get("bid1_vol_hand"), prior.get("bid1_vol_hand")),
            "ask1_vol_change_pct": _change_pct(row.get("ask1_vol_hand"), prior.get("ask1_vol_hand")),
            "bid5_total_vol_hand": _depth_total(row, "bid"),
            "ask5_total_vol_hand": _depth_total(row, "ask"),
            "bid5_total_change_pct": _change_pct(_depth_total(row, "bid"), _depth_total(prior, "bid")),
            "ask5_total_change_pct": _change_pct(_depth_total(row, "ask"), _depth_total(prior, "ask")),
            "elapsed_minutes": elapsed_minutes,
            "limit_state": "UNKNOWN",
        })

    limitations = []
    consistency = snapshot.get("meta", {}).get("snapshot_consistency")
    if consistency != "COHERENT":
        breadth = None
        limitations.append("CROSS_SECTION_UNTRUSTED")
    else:
        up = down = flat = 0
        for row in payload.get("rows", []):
            change = _pct(row.get("price"), row.get("pre_close"))
            if change is None:
                continue
            if change > 0:
                up += 1
            elif change < 0:
                down += 1
            else:
                flat += 1
        valid = up + down + flat
        denominator = int(payload.get("expected_count", valid))
        breadth = {
            "up": up,
            "down": down,
            "flat": flat,
            "valid": valid,
            "denominator": denominator,
            "coverage_ratio": valid / denominator if denominator else 0.0,
        }
    return {
        "frame_id": payload["frame_id"],
        "observed_at": payload["capture_completed_at"],
        "stocks": stocks,
        "breadth": breadth,
        "limitations": limitations,
    }
