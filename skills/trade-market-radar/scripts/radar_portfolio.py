#!/usr/bin/env python3
"""Normalize read-only portfolio snapshots and enforce A-share T+1 quantities."""

from __future__ import annotations

from datetime import datetime
from typing import Any


def _time(value: str | datetime) -> datetime:
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("portfolio timestamps must be timezone-aware")
    return result


def normalize_portfolio(snapshot: dict[str, Any] | None, as_of: datetime,
                        ttl_seconds: int = 60) -> dict[str, Any]:
    if not snapshot or snapshot.get("status") in {None, "MISSING"}:
        return {"status": "MISSING", "snapshot_id": None, "positions_by_code": {}}
    as_of = _time(as_of)
    observed = _time(snapshot["as_of"])
    age_seconds = max(0.0, (as_of - observed).total_seconds())
    positions = {}
    for raw in snapshot.get("positions", []):
        position = dict(raw)
        total = float(position.get("total_qty", 0) or 0)
        sellable = float(position.get("sellable_qty", 0) or 0)
        locked = float(position.get("locked_qty", 0) or 0)
        today_buy = float(position.get("today_buy_qty", 0) or 0)
        if min(total, sellable, locked, today_buy) < 0:
            raise ValueError(f"negative portfolio quantity for {position.get('code')}")
        if abs(total - sellable - locked) > 1e-9:
            raise ValueError(f"total_qty must equal sellable_qty + locked_qty for {position.get('code')}")
        if today_buy > locked:
            raise ValueError(f"today_buy_qty cannot exceed locked_qty for {position.get('code')}")
        code = str(position["code"])
        if code in positions:
            raise ValueError(f"duplicate portfolio position: {code}")
        positions[code] = position
    status = "FRESH" if snapshot.get("status") == "AVAILABLE" and age_seconds <= ttl_seconds else "STALE"
    return {
        "snapshot_id": snapshot.get("snapshot_id"),
        "as_of": observed.isoformat(),
        "mode": snapshot.get("mode"),
        "status": status,
        "age_seconds": age_seconds,
        "ttl_seconds": ttl_seconds,
        "positions_by_code": positions,
        "portfolio": dict(snapshot.get("portfolio", {})),
        "risk_policy_ref": snapshot.get("risk_policy_ref"),
    }
