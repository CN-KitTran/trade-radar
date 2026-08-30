#!/usr/bin/env python3
"""Deterministic domain health, action authorization, and time-normalized tracks."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from radar_storage import market_phase


DOMAIN_TTLS = {
    "indices": 60,
    "breadth": 60,
    "direction": 180,
    "flow": 180,
    "limit_up": 180,
    "stock": 60,
    "portfolio": 60,
    "thesis": 86_400,
    "dark_pool": 180,
    "background": 21_600,
}
CORE_GROUPS = ("indices", "breadth", "direction", "flow", "limit_up")
OPTIONAL_GROUPS = ("dark_pool", "background")


def _parse_time(value: str | datetime) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("health timestamps must be timezone-aware")
    return parsed


def _capability(name: str, observation: dict[str, Any] | None, now: datetime) -> dict[str, Any]:
    ttl = DOMAIN_TTLS[name]
    if not observation or not observation.get("available", False):
        status = "UNAVAILABLE"
        age = None
    elif not observation.get("semantic_trusted", True):
        status = "UNTRUSTED"
        age = None
    else:
        observed_at = _parse_time(observation["observed_at"])
        age = max(0.0, (now - observed_at).total_seconds())
        status = "FRESH" if age <= ttl else "STALE"
    return {
        "status": status,
        "ttl_seconds": ttl,
        "age_seconds": age,
        "allow_event": status == "FRESH",
    }


def _detail(allowed: bool, reasons: list[str], domains: list[str]) -> dict[str, Any]:
    return {"allowed": allowed, "reason_codes": reasons, "required_domains": domains}


def authorize_actions(health_status: str, capabilities: dict[str, dict[str, Any]], *,
                      decision_mode: str = "SIGNAL_ONLY", has_original_thesis: bool = False,
                      portfolio: dict[str, Any] | None = None) -> dict[str, Any]:
    if decision_mode not in {"SIGNAL_ONLY", "PORTFOLIO_AWARE"}:
        raise ValueError(f"unknown decision mode: {decision_mode}")
    portfolio = portfolio or {}

    new_allowed = health_status == "VALID"
    watch_allowed = health_status in {"VALID", "DEGRADED"}
    stock_fresh = capabilities.get("stock", {}).get("status") == "FRESH"
    entry_ready_allowed = new_allowed and stock_fresh
    target_fresh = all(capabilities.get(name, {}).get("status") == "FRESH"
                       for name in ("stock", "thesis", "portfolio"))
    market_holder_allowed = health_status in {"VALID", "DEGRADED"} and has_original_thesis
    actual_risk_allowed = (decision_mode == "PORTFOLIO_AWARE" and has_original_thesis and target_fresh)
    risk_allowed = market_holder_allowed or actual_risk_allowed
    locked_allowed = actual_risk_allowed and float(portfolio.get("locked_qty", 0) or 0) > 0

    entry_ready_reasons = [] if new_allowed else [f"HEALTH_{health_status}"]
    if not stock_fresh:
        entry_ready_reasons.append("STOCK_NOT_FRESH")
    if decision_mode == "PORTFOLIO_AWARE" and capabilities.get("portfolio", {}).get("status") != "FRESH":
        entry_ready_reasons.append("PORTFOLIO_STALE")
    details = {
        "CREATE_THESIS": _detail(new_allowed, [] if new_allowed else [f"HEALTH_{health_status}"], list(CORE_GROUPS)),
        "ENTRY_WATCH": _detail(watch_allowed, [] if watch_allowed else [f"HEALTH_{health_status}"], ["indices", "direction"]),
        "ENTRY_READY": _detail(entry_ready_allowed, entry_ready_reasons, [*CORE_GROUPS, "stock"]),
        "HOLD": _detail(market_holder_allowed, [] if market_holder_allowed else ["ORIGINAL_THESIS_REQUIRED"], ["thesis"]),
        "REDUCE": _detail(risk_allowed, [] if risk_allowed else ["TARGET_RISK_CONTEXT_INSUFFICIENT"], ["stock", "thesis"]),
        "EXIT": _detail(risk_allowed, [] if risk_allowed else ["TARGET_RISK_CONTEXT_INSUFFICIENT"], ["stock", "thesis"]),
        "LOCKED_RISK": _detail(locked_allowed, [] if locked_allowed else ["LOCKED_POSITION_REQUIRED"], ["stock", "thesis", "portfolio"]),
    }
    return {
        "decision_mode": decision_mode,
        "can_create_thesis": details["CREATE_THESIS"]["allowed"],
        "can_publish_entry_watch": details["ENTRY_WATCH"]["allowed"],
        "can_publish_entry_ready": details["ENTRY_READY"]["allowed"],
        "can_publish_hold": details["HOLD"]["allowed"],
        "can_publish_reduce": details["REDUCE"]["allowed"],
        "can_publish_exit": details["EXIT"]["allowed"],
        "can_publish_locked_risk": details["LOCKED_RISK"]["allowed"],
        "authorization_details": details,
    }


def compute_health(frame: dict[str, Any], now: datetime, *, prior_valid: dict[str, Any] | None = None,
                   decision_mode: str = "SIGNAL_ONLY", portfolio: dict[str, Any] | None = None,
                   has_original_thesis: bool = False) -> dict[str, Any]:
    now = _parse_time(now)
    observations = frame.get("domain_observations", {})
    capabilities = {name: _capability(name, observations.get(name), now)
                    for name in DOMAIN_TTLS}
    available = [name for name in CORE_GROUPS if capabilities[name]["status"] == "FRESH"]
    missing = [name for name in CORE_GROUPS if name not in available]
    optional_missing = [name for name in OPTIONAL_GROUPS
                        if capabilities[name]["status"] != "FRESH"]
    reasons = []

    if capabilities["indices"]["status"] != "FRESH":
        reasons.append("INDEX_MISSING")
    if any(capabilities[name]["status"] == "UNTRUSTED" for name in CORE_GROUPS):
        reasons.append("FIELD_SEMANTICS_UNTRUSTED")
    non_index_count = sum(name in available for name in ("breadth", "direction", "flow", "limit_up"))
    if non_index_count < 2:
        reasons.append("CORE_GROUPS_INSUFFICIENT")
    stale_non_index = [capabilities[name]["age_seconds"] for name in ("breadth", "direction", "flow", "limit_up")
                       if capabilities[name]["age_seconds"] is not None]
    if stale_non_index and min(stale_non_index) > 360:
        reasons.append("CORE_EVIDENCE_STALE")

    valid = (not reasons and all(name in available for name in ("indices", "breadth", "direction"))
             and ("flow" in available or "limit_up" in available))
    if valid:
        status = "VALID"
    elif reasons:
        status = "INVALID"
    elif "indices" in available and non_index_count >= 2:
        status = "DEGRADED"
    else:
        status = "INVALID"
        if "CORE_GROUPS_INSUFFICIENT" not in reasons:
            reasons.append("CORE_GROUPS_INSUFFICIENT")

    if "dark_pool" in optional_missing:
        reasons_optional = ["DARK_POOL_UNAVAILABLE"]
    else:
        reasons_optional = []
    if "background" in optional_missing:
        reasons_optional.append("BACKGROUND_MISSING")

    last_valid_at = now.isoformat() if status == "VALID" else (prior_valid or {}).get("last_valid_at")
    evidence_age = 0.0 if status == "VALID" else None
    if last_valid_at:
        evidence_age = max(0.0, (now - _parse_time(last_valid_at)).total_seconds() / 60)
    authorization = authorize_actions(
        status, capabilities, decision_mode=decision_mode,
        has_original_thesis=has_original_thesis, portfolio=portfolio,
    )
    return {
        "status": status,
        "phase": market_phase(now),
        "generated_at": now.isoformat(),
        "last_valid_at": last_valid_at,
        "evidence_age_minutes": evidence_age,
        "expected_groups": list(CORE_GROUPS),
        "available_groups": available,
        "missing_groups": missing,
        "optional_missing": optional_missing,
        "reason_codes": reasons,
        "optional_reason_codes": reasons_optional,
        "action_authorization": authorization,
        "capabilities": capabilities,
    }


def normalize_track(points: list[dict[str, Any]], planned_gap: bool = False) -> dict[str, Any]:
    valid = [point for point in points if point.get("health_status") != "INVALID"]
    if len(valid) < 2:
        return {"baseline_only": True, "valid_observations": len(valid), "gap_minutes": 0}
    previous, current = valid[-2:]
    start = _parse_time(previous["t"])
    end = _parse_time(current["t"])
    elapsed = (end - start).total_seconds() / 60
    if elapsed <= 0:
        raise ValueError("track timestamps must be strictly increasing")
    if planned_gap or elapsed > 6:
        return {
            "baseline_only": True,
            "valid_observations": 1,
            "gap_minutes": elapsed,
            "from": previous["t"],
            "to": current["t"],
        }
    delta = float(current["value"]) - float(previous["value"])
    return {
        "baseline_only": False,
        "from": previous["t"],
        "to": current["t"],
        "elapsed_minutes": elapsed,
        "delta": delta,
        "rate_per_minute": delta / elapsed,
        "valid_observations": len(valid),
        "continuous_minutes": elapsed,
        "gap_minutes": 0,
    }
