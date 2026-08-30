#!/usr/bin/env python3
"""Deterministic candidate and trajectory layer for intraday intent evaluation.

This module deliberately does not label a stock as accumulated or distributed.
It selects only the small set whose multi-frame facts are worth sending to the
semantic evaluator, and keeps enough trajectory for that evaluator to judge.
"""

from __future__ import annotations

from typing import Any


MAX_HISTORY = 20
TOP_N = 5
# 板块页面只展示 Top 3/5，但个股候选不能只从同样窄的榜单截取：
# 暗盘第 6～30 名常是尚未充分兑现、却需要形成连续轨迹的对象。
CAPITAL_SOURCE_TOP_N = 10
DARK_POOL_SOURCE_TOP_N = 30
MAX_MISSING_FRAMES = 5


def _code(value: Any) -> str:
    text = str(value or "")
    digits = "".join(char for char in text if char.isdigit())
    return digits[-6:] if len(digits) >= 6 else text


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _ranked(items: Any, *, reverse: bool) -> list[dict[str, Any]]:
    rows = [item for item in items or [] if isinstance(item, dict) and item.get("name")]
    return sorted(rows, key=lambda item: float(item.get("dayu") or 0), reverse=reverse)[:TOP_N]


def _focus_match(name: str, baseline: dict[str, Any] | None) -> dict[str, Any] | None:
    if not baseline or baseline.get("status") != "AVAILABLE":
        return None
    for mainline in baseline.get("focus_mainlines") or []:
        text = f"{mainline.get('name', '')}\n{mainline.get('context', '')}"
        if len(name) >= 2 and name in text:
            return mainline
        title = str(mainline.get("name") or "")
        for token in title.replace("链", "").replace("概念", "").replace("与", "、").split("、"):
            token = token.strip()
            if len(token) >= 2 and (token in name or name in token):
                return mainline
    return None


def _event(frame_id: str, observed_at: str, entity_type: str, entity_id: str, event_type: str,
           side: str, evidence_refs: list[str], urgency: str) -> dict[str, Any]:
    return {
        "event_id": f"intent-{frame_id}-{entity_type.lower()}-{entity_id}-{event_type.lower()}",
        "frame_id": frame_id,
        "first_seen_at": observed_at,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "event_type": event_type,
        "side": side,
        "stage": "CONFIRMED",
        "novelty": "HIGH",
        "urgency": urgency,
        "confidence": "MEDIUM",
        "actionability": "UNKNOWN",
        "domain_health": "FRESH",
        "evidence_refs": evidence_refs,
        "limitations": ["候选层只确认持续事实，不直接认定主力意图"],
        "dedup_key": f"{entity_type}:{entity_id}:{event_type}:{side}",
        "rule_version": "radar-intent-context-v1",
    }


def _stock_sources(board: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}

    def add(item: dict[str, Any], source: str, side: str, amount_key: str) -> None:
        code = _code(item.get("code"))
        if not code:
            return
        entry = result.setdefault(code, {"code": code, "name": item.get("name"), "sources": [], "buy": 0, "sell": 0})
        entry["name"] = entry.get("name") or item.get("name")
        entry["sources"].append(source)
        amount = _number(item.get(amount_key)) or 0.0
        entry["buy" if side == "BUY" else "sell"] += abs(amount)

    capital = board.get("capital_flow") or {}
    for item in list(capital.get("flow_in_kings") or [])[:CAPITAL_SOURCE_TOP_N]:
        add(item, "日内大单流入", "BUY", "dayu")
    for item in list(capital.get("flow_out_kings") or [])[:CAPITAL_SOURCE_TOP_N]:
        add(item, "日内大单流出", "SELL", "dayu")
    dark = board.get("dark_pool") or {}
    for item in list(dark.get("in") or [])[:DARK_POOL_SOURCE_TOP_N]:
        add(item, "暗盘流入", "BUY", "dark_yi")
    for item in list(dark.get("out") or [])[:DARK_POOL_SOURCE_TOP_N]:
        add(item, "暗盘流出", "SELL", "dark_yi")
    return result


def _sector_ranking(board: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Accept the live board's existing sector_rotation shape during V4 rollout."""
    ranking = board.get("sector_ranking")
    if isinstance(ranking, dict):
        return ranking
    rotation = board.get("sector_rotation") or {}
    observed_by_name: dict[str, dict[str, Any]] = {}
    for item in list(rotation.get("surge") or []) + list(rotation.get("slump") or []):
        if isinstance(item, dict) and item.get("name"):
            observed_by_name[str(item["name"])] = item
    observed = list(observed_by_name.values())
    return {
        "observed": observed,
        "net_inflow": sorted(
            (item for item in observed if (_number(item.get("dayu")) or 0) > 0),
            key=lambda item: _number(item.get("dayu")) or 0,
            reverse=True,
        )[:TOP_N],
        "net_outflow": sorted(
            (item for item in observed if (_number(item.get("dayu")) or 0) < 0),
            key=lambda item: _number(item.get("dayu")) or 0,
        )[:TOP_N],
    }


def _sector_candidates(frame_id: str, observed_at: str, board: dict[str, Any], prior: dict[str, Any], evidence: dict[str, Any], premarket_baseline: dict[str, Any] | None) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    ranking = _sector_ranking(board)
    net_in = _ranked(ranking.get("net_inflow"), reverse=True)
    net_out = _ranked(ranking.get("net_outflow"), reverse=False)
    old = prior.get("sectors") or {}
    observed = {
        str(item.get("name")): item for item in ranking.get("observed", [])
        if isinstance(item, dict) and item.get("name")
    }
    old_observed = prior.get("sector_observed") or {}
    marginal = []
    for name, item in observed.items():
        current_flow = _number(item.get("dayu"))
        previous_flow = _number((old_observed.get(name) or {}).get("dayu"))
        if current_flow is None or previous_flow is None:
            continue
        marginal.append({**item, "flow_delta_yi": current_flow - previous_flow})
    improvement = sorted(marginal, key=lambda item: item["flow_delta_yi"], reverse=True)[:TOP_N]
    deterioration = sorted(marginal, key=lambda item: item["flow_delta_yi"])[:TOP_N]
    focus_observed = []
    for item in observed.values():
        match = _focus_match(str(item.get("name")), premarket_baseline)
        if match:
            focus_observed.append({**item, "focus_mainline": match.get("name"), "focus_role": match.get("role")})
    focus_observed = sorted(focus_observed, key=lambda item: abs(float(item.get("dayu") or 0)), reverse=True)[:TOP_N]
    next_state: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []

    for metric, items, side in (
        ("净流入", net_in, "ENTERING"), ("净流出", net_out, "EXITING"),
        ("边际改善", improvement, "ENTERING"), ("资金恶化", deterioration, "EXITING"),
        ("趋势重点", focus_observed, "ENTERING"),
    ):
        for rank, item in enumerate(items, start=1):
            name = str(item["name"])
            flow = _number(item.get("dayu")) or 0.0
            effective_side = "EXITING" if metric == "趋势重点" and flow < 0 else side
            key = f"{metric}:{name}"
            before = old.get(key, {})
            prior_rank = before.get("rank")
            prior_flow = _number(before.get("flow"))
            flow_delta = item.get("flow_delta_yi") if metric in {"边际改善", "资金恶化"} else (flow - prior_flow if prior_flow is not None else None)
            rank_jump = prior_rank is not None and abs(int(prior_rank) - rank) >= 2
            accelerated = flow_delta is not None and ((effective_side == "ENTERING" and flow_delta > 0) or (effective_side == "EXITING" and flow_delta < 0))
            continuous = before.get("side") == effective_side and int(before.get("streak", 0)) >= 1
            streak = int(before.get("streak", 0)) + 1 if before.get("side") == effective_side else 1
            next_state[key] = {"rank": rank, "flow": flow, "side": effective_side, "streak": streak}
            evidence_refs = [f"sector:{name}:dayu", f"sector:{name}:chg"]
            evidence[f"sector:{name}:dayu"] = flow
            evidence[f"sector:{name}:chg"] = item.get("chg")
            # Persistence is tracked in state and examined by the fixed 3-minute
            # review.  It must not create a new immediate task every scan frame.
            material = (metric in {"边际改善", "资金恶化"} and flow_delta not in (None, 0)) or prior_rank is None or rank_jump or accelerated
            if not material:
                continue
            change = "NEW" if prior_rank is None else "ACCELERATING" if accelerated else "RANK_SHIFT"
            row = {
                "direction_id": name, "display_name": name, "funding_state": effective_side,
                "change": change, "candidate_metric": metric, "rank": rank, "flow_delta_yi": flow_delta,
                "urgency": "HIGH" if change in {"NEW", "ACCELERATING"} else "MEDIUM",
                "evidence_refs": evidence_refs,
            }
            focus = _focus_match(name, premarket_baseline)
            if focus:
                row.update({"source_scope": "PREMARKET_FOCUS", "focus_mainline": focus.get("name"), "focus_role": focus.get("role")})
            else:
                row["source_scope"] = "MARKET_SENTINEL"
            rows.append(row)
            events.append(_event(
                frame_id, observed_at, "SECTOR", name,
                "SECTOR_CAPITAL_CHANGE", "OPPORTUNITY" if side == "ENTERING" else "RISK", row["evidence_refs"], row["urgency"],
            ))
    merged: dict[str, dict[str, Any]] = {}
    for row in rows:
        prior_row = merged.get(row["direction_id"])
        if prior_row is None:
            row["candidate_metrics"] = [row.pop("candidate_metric")]
            merged[row["direction_id"]] = row
            continue
        prior_row["candidate_metrics"].append(row["candidate_metric"])
        prior_row["evidence_refs"] = list(dict.fromkeys(prior_row["evidence_refs"] + row["evidence_refs"]))
        if row["urgency"] == "HIGH":
            prior_row["urgency"] = "HIGH"
            prior_row["change"] = row["change"]
    rows = sorted(merged.values(), key=lambda item: (item["urgency"] != "HIGH", item["rank"], item["direction_id"]))
    next_state["__sector_observed__"] = {name: {"dayu": item.get("dayu")} for name, item in observed.items()}
    return rows, next_state, events


def build_intent_context(*, frame_id: str, observed_at: str, board: dict[str, Any],
                         stock_features: list[dict[str, Any]], prior_state: dict[str, Any] | None = None,
                         premarket_baseline: dict[str, Any] | None = None,
                         semantic_state: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build candidates, material events and a bounded next persistent state."""
    prior_state = prior_state or {}
    evidence: dict[str, Any] = {}
    sector_prior = dict(prior_state)
    sector_prior["sector_observed"] = (prior_state.get("sectors") or {}).get("__sector_observed__", {})
    changed_sectors, sector_state, sector_events = _sector_candidates(
        frame_id, observed_at, board, sector_prior, evidence, premarket_baseline
    )
    features = {_code(item.get("code")): item for item in stock_features}
    sources = _stock_sources(board)
    old_stocks = prior_state.get("stocks") or {}
    next_stocks: dict[str, Any] = {}
    candidates: list[dict[str, Any]] = []
    stock_events: list[dict[str, Any]] = []

    active_codes = set(sources) | set(old_stocks) | set((semantic_state or {}).get("stocks") or {})
    for code in sorted(active_codes):
        source = sources.get(code, {"code": code, "name": None, "sources": [], "buy": 0, "sell": 0})
        feature = features.get(code, {})
        if not feature:
            continue
        side = "BUY" if source["buy"] > source["sell"] else "SELL" if source["sell"] > source["buy"] else "UNKNOWN"
        refs = []
        for key in ("price", "return_interval_pct", "return_day_pct", "turnover_delta_yi", "distance_from_high_pct", "distance_from_low_pct", "bid1_vol_change_pct", "ask1_vol_change_pct", "bid5_total_change_pct", "ask5_total_change_pct"):
            ref = f"stock:{code}:{key}"
            evidence[ref] = feature.get(key)
            refs.append(ref)
        evidence[f"stock:{code}:candidate_sources"] = list(source["sources"])
        refs.append(f"stock:{code}:candidate_sources")
        before = old_stocks.get(code, {})
        history = list(before.get("history") or [])[-(MAX_HISTORY - 1):]
        observation = {
            "observed_at": observed_at, "side": side, "sources": list(source["sources"]),
            "price": feature.get("price"),
            "return_day_pct": feature.get("return_day_pct"), "return_interval_pct": feature.get("return_interval_pct"),
            "turnover_delta_yi": feature.get("turnover_delta_yi"),
            "bid1_vol_change_pct": feature.get("bid1_vol_change_pct"),
            "ask1_vol_change_pct": feature.get("ask1_vol_change_pct"),
            "bid5_total_change_pct": feature.get("bid5_total_change_pct"),
            "ask5_total_change_pct": feature.get("ask5_total_change_pct"),
        }
        history.append(observation)
        missing_frames = 0 if source["sources"] else int(before.get("missing_frames", 0)) + 1
        if missing_frames <= MAX_MISSING_FRAMES:
            next_stocks[code] = {"name": source.get("name") or feature.get("name") or before.get("name"), "history": history,
                                 "missing_frames": missing_frames}
        source_count = len(set(source["sources"]))
        # 榜单排名会在相邻帧短暂掉出可见范围。用最近四帧内两次同向
        # 观察确认“重复出现”，而非要求相邻帧都在榜，避免把真实的
        # 间歇性暗盘线索误当作一次性噪声。
        continuous = (
            side != "UNKNOWN"
            and sum(item.get("side") == side for item in history[-4:]) >= 2
        )
        tracked_semantically = code in ((semantic_state or {}).get("stocks") or {})
        material = source_count >= 2 or continuous or (tracked_semantically and missing_frames <= MAX_MISSING_FRAMES)
        if not material:
            continue
        priority = source_count * 10 + (5 if continuous else 0) + (3 if tracked_semantically else 0)
        candidates.append({
            "code": code, "name": source.get("name") or feature.get("name"),
            "priority_class": "INTENT_CANDIDATE", "urgency": "HIGH" if source_count >= 2 else "MEDIUM",
            "novelty": "HIGH" if not before else "MEDIUM", "candidate_side": side,
            "candidate_sources": list(dict.fromkeys(source["sources"])), "trajectory": history,
            "tracking_status": "SOURCE_MISSING" if missing_frames else "ACTIVE",
            "feature_refs": refs, "priority_score": priority,
        })
        if source_count >= 2 or continuous:
            stock_events.append(_event(
            frame_id, observed_at, "STOCK", code, "MULTI_SOURCE_INTENT_EVIDENCE",
            "OPPORTUNITY" if side == "BUY" else "RISK", refs,
            "HIGH" if source_count >= 2 else "MEDIUM",
            ))

    candidates.sort(key=lambda item: (-item["priority_score"], item["code"]))
    state = {"schema_version": 1, "frame_id": frame_id, "observed_at": observed_at,
             "sectors": sector_state, "stocks": next_stocks}
    return {"changed_sectors": changed_sectors, "stock_candidates": candidates,
            "events": sector_events + stock_events, "evidence": evidence, "state": state}
