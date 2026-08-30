#!/usr/bin/env python3
"""Parallel board and full-market acquisition adapter for the V2 runner."""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


def _default_gateway_functions():
    gateway_root = Path(__file__).resolve().parents[2] / "trade-data-gateway"
    if str(gateway_root) not in sys.path:
        sys.path.insert(0, str(gateway_root))
    from gateway import fetch_market_snapshot, fetch_universe
    return fetch_universe, fetch_market_snapshot


def _default_board_fetcher(day: str) -> dict[str, Any]:
    """Fetch raw Wencai results; board construction waits for the parallel TDX frame."""
    from radar_scan import fetch_all
    return fetch_all(day)


def _default_board_builder(day: str, results: dict[str, Any], *,
                           snapshot_derived: dict[str, Any]) -> dict[str, Any]:
    from radar_scan import build_radar_json
    return build_radar_json(day, results, snapshot_derived=snapshot_derived)


def _default_auction_fetcher(day: str) -> dict[str, Any]:
    from radar_scan import fetch_auction
    return fetch_auction(day)


def _default_auction_builder(day: str, results: dict[str, Any]) -> dict[str, Any]:
    from radar_scan import build_auction_radar_json
    return build_auction_radar_json(day, results)


def _default_snapshot_deriver(snapshot: dict[str, Any],
                              previous_snapshot: dict[str, Any] | None) -> dict[str, Any]:
    from radar_scan import derive_snapshot_cross_section
    return derive_snapshot_cross_section(snapshot, previous_snapshot)


def _default_compact_builder(raw: dict[str, Any]) -> dict[str, Any]:
    from radar_summarize import extract_compact
    return extract_compact(raw)


def _available(compact: dict[str, Any], key: str) -> bool:
    value = compact.get(key)
    if value is None:
        return False
    if isinstance(value, (list, dict, str)):
        return bool(value)
    return True


def _board_domains(compact: dict[str, Any], observed_at: str, board_ok: bool) -> dict[str, dict[str, Any]]:
    mapping = {
        "indices": "indices",
        "breadth": "breadth",
        "direction": "sectors",
        "flow": "flow",
        "limit_up": "limit_up",
        "dark_pool": "dark_pool",
        "background": "sector_windows",
    }
    return {
        domain: {
            "observed_at": observed_at,
            "available": board_ok and _available(compact, key),
            "semantic_trusted": board_ok and not any(key in str(error) and "改写" in str(error)
                                                     for error in compact.get("fetch_errors", [])),
        }
        for domain, key in mapping.items()
    }


def _market_context(compact: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    allowed = (
        "indices", "breadth", "sectors", "sector_ranking", "flow", "limit_up", "limit_up_by_sector",
        "anomalies_flag", "sector_windows_missing", "fetch_errors", "bg_errors", "auction",
    )
    context = {key: compact[key] for key in allowed if key in compact}
    # Full observed rankings are needed only by the local cross-frame candidate
    # layer to derive marginal changes.  They are intentionally not sent to LLM.
    ranking = context.get("sector_ranking")
    if isinstance(ranking, dict):
        context["sector_ranking"] = {
            key: value for key, value in ranking.items() if key != "observed"
        }
    if errors:
        context["acquisition_errors"] = list(errors)
    return context


def _evidence(compact: dict[str, Any]) -> dict[str, Any]:
    result = {}
    breadth = compact.get("breadth")
    if breadth:
        source = compact.get("meta", {}).get("cross_section_source")
        ref = ("breadth:tdx:snapshot" if source == "tdx_market_snapshot"
               else "breadth:provider:wencai")
        result[ref] = breadth
    indices = compact.get("indices", [])
    if isinstance(indices, dict):
        indices = indices.get("items", list(indices.values()) if indices else [])
    for item in indices if isinstance(indices, list) else []:
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("index") or item.get("code")
        if name:
            result[f"index:{name}:chg"] = item.get("chg", item.get("chg_pct"))
    sectors = compact.get("sectors", {})
    for side in ("surge", "slump"):
        for item in sectors.get(side, []) if isinstance(sectors, dict) else []:
            name = item.get("name")
            if not name:
                continue
            for field in ("chg", "dayu"):
                if field in item:
                    result[f"sector:{name}:{field}"] = item[field]
    ranking = compact.get("sector_ranking", {})
    for side in ("net_inflow", "net_outflow"):
        for item in ranking.get(side, []) if isinstance(ranking, dict) else []:
            name = item.get("name")
            if not name:
                continue
            for field in ("chg", "dayu"):
                if field in item:
                    result[f"sector:{name}:{field}"] = item[field]
    return result


def _changed_directions(compact: dict[str, Any]) -> list[dict[str, Any]]:
    sectors = compact.get("sectors", {})
    if not isinstance(sectors, dict):
        return []
    result = []
    for side, urgency in (("surge", "MEDIUM"), ("slump", "HIGH")):
        for item in sectors.get(side, [])[:8]:
            if item.get("name"):
                result.append({
                    "direction_id": item["name"],
                    "urgency": urgency,
                    "source": f"board:{side}",
                    "evidence_refs": [ref for ref in (
                        f"sector:{item['name']}:chg", f"sector:{item['name']}:dayu")
                        if ref.split(":")[-1] in item],
                })
    return result


class LiveAcquirer:
    def __init__(self, *, universe_fetcher: Callable[..., dict[str, Any]] | None = None,
                 snapshot_fetcher: Callable[..., dict[str, Any]] | None = None,
                 board_fetcher: Callable[[str], dict[str, Any]] | None = None,
                 board_builder: Callable[..., dict[str, Any]] | None = None,
                 auction_fetcher: Callable[[str], dict[str, Any]] | None = None,
                 auction_builder: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
                 snapshot_deriver: Callable[..., dict[str, Any]] | None = None,
                 compact_builder: Callable[[dict[str, Any]], dict[str, Any]] | None = None):
        if universe_fetcher is None or snapshot_fetcher is None:
            default_universe, default_snapshot = _default_gateway_functions()
            universe_fetcher = universe_fetcher or default_universe
            snapshot_fetcher = snapshot_fetcher or default_snapshot
        self.universe_fetcher = universe_fetcher
        self.snapshot_fetcher = snapshot_fetcher
        self.board_fetcher = board_fetcher or _default_board_fetcher
        # A custom board_fetcher without a builder remains backward-compatible: it may
        # return an already-built board. The production default always uses two stages.
        self.board_builder = (board_builder if board_fetcher is not None
                              else board_builder or _default_board_builder)
        self.auction_fetcher = auction_fetcher or _default_auction_fetcher
        self.auction_builder = auction_builder or _default_auction_builder
        self.snapshot_deriver = snapshot_deriver or _default_snapshot_deriver
        self.compact_builder = compact_builder or _default_compact_builder
        self._universe_day: str | None = None
        self._universe: dict[str, Any] | None = None
        self._previous_snapshot: dict[str, Any] | None = None

    @staticmethod
    def _is_auction_preview(scheduled_at: datetime) -> bool:
        return (scheduled_at.hour, scheduled_at.minute, scheduled_at.second) in {
            (9, 20, 0), (9, 25, 0),
        }

    @staticmethod
    def _auction_snapshot(scheduled_at: datetime, frame_id: str, expected_count: int) -> dict[str, Any]:
        """A deliberate no-TDX sentinel: auction data must not masquerade as a full snapshot."""
        at = scheduled_at.isoformat()
        return {
            "schema_version": "1.4", "data_type": "market_snapshot", "code": "*", "ts": at,
            "source": "auction-light",
            "payload": {
                "frame_id": frame_id, "capture_started_at": at, "capture_completed_at": at,
                "capture_span_ms": 0, "expected_count": expected_count, "returned_count": 0,
                "valid_price_count": 0, "missing_codes": [], "rows": [],
            },
            "meta": {"snapshot_consistency": "UNTRUSTED", "coverage_ratio": 0.0,
                     "degraded": True, "fetch_errors": ["AUCTION_LIGHT_NO_FULL_MARKET_SNAPSHOT"]},
        }

    def prepare(self, day: str) -> dict[str, Any]:
        if self._universe_day != day or self._universe is None:
            self._universe = self.universe_fetcher(trading_date=day)
            self._universe_day = day
            self._previous_snapshot = None
        return self._universe

    def __call__(self, scheduled_at: datetime, frame_id: str) -> dict[str, Any]:
        day = scheduled_at.date().isoformat()
        universe = self.prepare(day)
        codes = [item["code"] for item in universe["payload"]["items"]]
        if self._is_auction_preview(scheduled_at):
            errors = []
            try:
                board = self.auction_builder(day, self.auction_fetcher(day))
                compact, board_ok = board, True
            except Exception as exc:
                errors.append(f"AUCTION_CHAIN_FAILED:{type(exc).__name__}:{exc}")
                board, compact, board_ok = None, {}, False
            snapshot = self._auction_snapshot(scheduled_at, frame_id, len(codes))
            observed_at = scheduled_at.isoformat()
            domains = _board_domains(compact, observed_at, board_ok)
            domains["stock"] = {"observed_at": observed_at, "available": False, "semantic_trusted": False}
            query_budget_increment = (board.get("query_budget_increment", {})
                                      if isinstance(board, dict) else {})
            return {
                "market_snapshot": snapshot, "universe": universe, "board_raw": board,
                "board_compact": compact, "domain_observations": domains,
                "market_context": _market_context(compact, errors), "changed_directions": [],
                "deep_stock_objects": [], "evidence": _evidence(compact),
                "security_master_version": universe["payload"].get("security_master_version"),
                "acquisition_errors": errors, "capture_profile": "AUCTION_LIGHT",
                "query_budget_increment": query_budget_increment,
            }
        rotation_offset = int(scheduled_at.timestamp() // 30) % max(1, len(codes))
        errors = []
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="radar-acquire") as pool:
            stock_future = pool.submit(
                self.snapshot_fetcher, codes, trading_date=day,
                frame_id=frame_id, rotation_offset=rotation_offset,
            )
            board_future = pool.submit(self.board_fetcher, day)
            try:
                snapshot = stock_future.result()
                stock_ok = snapshot.get("meta", {}).get("snapshot_consistency") != "UNTRUSTED"
            except Exception as exc:
                errors.append(f"STOCK_CHAIN_FAILED:{type(exc).__name__}:{exc}")
                stock_ok = False
                snapshot = {
                    "schema_version": "1.4", "data_type": "market_snapshot", "code": "*",
                    "ts": scheduled_at.isoformat(), "source": "tdx",
                    "payload": {
                        "frame_id": frame_id, "capture_started_at": scheduled_at.isoformat(),
                        "capture_completed_at": scheduled_at.isoformat(), "capture_span_ms": 0,
                        "expected_count": len(codes), "returned_count": 0, "valid_price_count": 0,
                        "missing_codes": codes, "rows": [],
                    },
                    "meta": {"snapshot_consistency": "UNTRUSTED", "coverage_ratio": 0.0,
                             "degraded": True, "fetch_errors": errors.copy()},
                }
            previous_snapshot = self._previous_snapshot
            self._previous_snapshot = snapshot
            try:
                board_results = board_future.result()
                if self.board_builder is not None:
                    snapshot_derived = self.snapshot_deriver(snapshot, previous_snapshot)
                    board = self.board_builder(
                        day, board_results, snapshot_derived=snapshot_derived
                    )
                else:
                    board = board_results
                compact = self.compact_builder(board)
                board_ok = True
            except Exception as exc:
                errors.append(f"BOARD_CHAIN_FAILED:{type(exc).__name__}:{exc}")
                board, compact, board_ok = None, {}, False

        observed_at = snapshot["payload"].get("capture_completed_at") or scheduled_at.isoformat()
        domains = _board_domains(compact, observed_at, board_ok)
        domains["stock"] = {
            "observed_at": observed_at,
            "available": stock_ok and snapshot["payload"].get("valid_price_count", 0) > 0,
            "semantic_trusted": stock_ok,
        }
        return {
            "market_snapshot": snapshot,
            "universe": universe,
            "board_raw": board,
            "board_compact": compact,
            "domain_observations": domains,
            "market_context": _market_context(compact, errors),
            "changed_directions": _changed_directions(compact),
            "deep_stock_objects": [],
            "evidence": _evidence(compact),
            "security_master_version": universe["payload"].get("security_master_version"),
            "acquisition_errors": errors,
        }
