#!/usr/bin/env python3
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_acquire import LiveAcquirer  # noqa: E402


SH = ZoneInfo("Asia/Shanghai")
AT = datetime(2026, 8, 20, 10, 3, tzinfo=SH)


def universe():
    return {"payload": {"security_master_version": "sm-v1", "items": [
        {"code": "600519", "name": "贵州茅台"}, {"code": "000001", "name": "平安银行"},
    ]}}


def market_snapshot(codes, **_):
    return {
        "schema_version": "1.4", "data_type": "market_snapshot", "source": "tdx",
        "payload": {"frame_id": "f", "capture_started_at": AT.isoformat(),
                    "capture_completed_at": AT.isoformat(), "capture_span_ms": 5,
                    "expected_count": 2, "returned_count": 2, "valid_price_count": 2,
                    "missing_codes": [], "rows": [
                        {"code": "600519", "name": "贵州茅台", "price": 11.0,
                         "pre_close": 10.0, "amount_yi": 2.0},
                        {"code": "000001", "name": "平安银行", "price": 9.0,
                         "pre_close": 10.0, "amount_yi": 1.0},
                    ]},
        "meta": {"snapshot_consistency": "COHERENT", "coverage_ratio": 1.0},
    }


def board_raw():
    return {"meta": {"generated_at": "2026-08-20 10:03"}, "fetch_errors": []}


def board_compact(_raw):
    return {
        "indices": [{"name": "上证", "chg": 0.3}],
        "breadth": {"up_pct": 55.0},
        "sectors": {"surge": [{"name": "白酒", "chg": 2.0, "dayu": 3.0}], "slump": []},
        "flow": {"in": [{"code": "600519", "dayu": 1.0}], "out": []},
        "limit_up": {"count": 30}, "dark_pool": {"in": [], "out": []},
        "sector_windows": {}, "multi_day": {}, "fetch_errors": [], "bg_errors": [],
    }


class AcquisitionTests(unittest.TestCase):
    def test_auction_preview_uses_light_query_chain_without_full_market_snapshot(self):
        calls = {"snapshot": 0, "auction": []}
        increment = {
            "normal": {"logical_queries": 2, "successful_queries": 2,
                       "failed_queries": 0, "provider_attempts": 2},
            "dark_pool": {"logical_queries": 0, "successful_queries": 0,
                          "failed_queries": 0, "provider_attempts": 0},
        }

        def no_snapshot(*_args, **_kwargs):
            calls["snapshot"] += 1
            raise AssertionError("auction preview must not fetch the full market snapshot")

        def fetch_auction(day):
            calls["auction"].append(day)
            return {"results": {}, "query_budget_increment": increment, "fetch_errors": []}

        def build_auction(day, payload):
            return {
                "capture_profile": "AUCTION_LIGHT", "meta": {"date": day},
                "auction": {"leaders": [{"code": "600001"}], "limit_candidates": []},
                "query_budget_increment": payload["query_budget_increment"],
            }

        acquirer = LiveAcquirer(
            universe_fetcher=lambda **_: universe(), snapshot_fetcher=no_snapshot,
            auction_fetcher=fetch_auction, auction_builder=build_auction,
        )
        at = datetime(2026, 8, 20, 9, 20, tzinfo=SH)
        result = acquirer(at, "auction-frame")
        self.assertEqual(calls["snapshot"], 0)
        self.assertEqual(calls["auction"], ["2026-08-20"])
        self.assertEqual(result["capture_profile"], "AUCTION_LIGHT")
        self.assertEqual(result["market_snapshot"]["source"], "auction-light")
        self.assertFalse(result["domain_observations"]["stock"]["available"])
        self.assertEqual(result["market_context"]["auction"]["leaders"][0]["code"], "600001")
        self.assertEqual(result["query_budget_increment"], increment)

    def test_prepare_caches_universe_and_both_chains_merge(self):
        calls = {"universe": 0, "snapshot": []}
        def get_universe(**_):
            calls["universe"] += 1
            return universe()
        def get_snapshot(codes, **kwargs):
            calls["snapshot"].append(list(codes))
            return market_snapshot(codes, **kwargs)
        acquirer = LiveAcquirer(
            universe_fetcher=get_universe, snapshot_fetcher=get_snapshot,
            board_fetcher=lambda _day: board_raw(), compact_builder=board_compact,
        )
        acquirer.prepare("2026-08-20")
        result = acquirer(AT, "frame-1")
        acquirer.prepare("2026-08-20")
        self.assertEqual(calls["universe"], 1)
        self.assertEqual(calls["snapshot"], [["600519", "000001"]])
        self.assertTrue(result["domain_observations"]["stock"]["available"])
        self.assertTrue(result["domain_observations"]["direction"]["available"])
        self.assertEqual(result["changed_directions"][0]["direction_id"], "白酒")
        self.assertIn("breadth:provider:wencai", result["evidence"])
        self.assertEqual(result["universe"]["payload"]["security_master_version"], "sm-v1")

    def test_board_failure_does_not_discard_stock_snapshot(self):
        def broken_board(_day):
            raise RuntimeError("board unavailable")
        acquirer = LiveAcquirer(
            universe_fetcher=lambda **_: universe(), snapshot_fetcher=market_snapshot,
            board_fetcher=broken_board, compact_builder=board_compact,
        )
        result = acquirer(AT, "frame-1")
        self.assertEqual(result["market_snapshot"]["meta"]["snapshot_consistency"], "COHERENT")
        self.assertFalse(result["domain_observations"]["direction"]["available"])
        self.assertIn("BOARD_CHAIN_FAILED", result["acquisition_errors"][0])

    def test_stock_failure_does_not_discard_board_context(self):
        def broken_snapshot(*_, **__):
            raise RuntimeError("tdx unavailable")
        acquirer = LiveAcquirer(
            universe_fetcher=lambda **_: universe(), snapshot_fetcher=broken_snapshot,
            board_fetcher=lambda _day: board_raw(), compact_builder=board_compact,
        )
        result = acquirer(AT, "frame-1")
        self.assertEqual(result["market_snapshot"]["meta"]["snapshot_consistency"], "UNTRUSTED")
        self.assertFalse(result["domain_observations"]["stock"]["available"])
        self.assertTrue(result["domain_observations"]["direction"]["available"])
        self.assertEqual(result["market_context"]["breadth"]["up_pct"], 55.0)

    def test_consecutive_high_frequency_frames_fetch_wencai_results_twice(self):
        calls = []
        acquirer = LiveAcquirer(
            universe_fetcher=lambda **_: universe(), snapshot_fetcher=market_snapshot,
            board_fetcher=lambda day: calls.append(day) or board_raw(),
            compact_builder=board_compact,
        )
        acquirer(AT, "frame-1")
        acquirer(AT + timedelta(seconds=30), "frame-2")
        self.assertEqual(calls, ["2026-08-20", "2026-08-20"])

    def test_coherent_snapshot_derived_breadth_is_supplied_to_board_builder(self):
        captured = []

        def build_board(_day, _results, *, snapshot_derived):
            captured.append(snapshot_derived)
            return {
                "meta": {"cross_section_source": "tdx_market_snapshot"},
                "breadth": snapshot_derived["breadth"], "fetch_errors": [],
            }

        acquirer = LiveAcquirer(
            universe_fetcher=lambda **_: universe(), snapshot_fetcher=market_snapshot,
            board_fetcher=lambda _day: {"provider_breadth": {"adv": 999}},
            board_builder=build_board,
            compact_builder=lambda raw: {
                "breadth": raw["breadth"], "meta": raw["meta"],
            },
        )
        result = acquirer(AT, "frame-1")
        self.assertTrue(captured[0]["trusted"])
        self.assertEqual(result["board_raw"]["breadth"]["adv"], 1)
        self.assertEqual(result["board_raw"]["breadth"]["dec"], 1)
        self.assertIn("breadth:tdx:snapshot", result["evidence"])
        self.assertNotIn("breadth:provider:wencai", result["evidence"])

    def test_untrusted_snapshot_does_not_supply_trusted_cross_section(self):
        def untrusted(codes, **kwargs):
            value = market_snapshot(codes, **kwargs)
            value["meta"]["snapshot_consistency"] = "UNTRUSTED"
            return value

        captured = []

        def build_board(_day, results, *, snapshot_derived):
            captured.append(snapshot_derived)
            breadth = (snapshot_derived["breadth"] if snapshot_derived["trusted"]
                       else results["provider_breadth"])
            return {"breadth": breadth, "fetch_errors": []}

        acquirer = LiveAcquirer(
            universe_fetcher=lambda **_: universe(), snapshot_fetcher=untrusted,
            board_fetcher=lambda _day: {"provider_breadth": {"adv": 999}},
            board_builder=build_board,
            compact_builder=lambda raw: {"breadth": raw["breadth"]},
        )
        result = acquirer(AT, "frame-1")
        self.assertFalse(captured[0]["trusted"])
        self.assertEqual(result["board_raw"]["breadth"], {"adv": 999})

    def test_previous_snapshot_is_used_for_amount_activity_deltas(self):
        captures = []
        snapshots = {"count": 0}

        def changing_snapshot(codes, **kwargs):
            value = market_snapshot(codes, **kwargs)
            offset = snapshots["count"]
            at = AT + timedelta(seconds=30 * offset)
            value["payload"]["capture_completed_at"] = at.isoformat()
            value["payload"]["rows"][0]["amount_yi"] = 2.0 + offset
            snapshots["count"] += 1
            return value

        def build_board(_day, _results, *, snapshot_derived):
            captures.append(snapshot_derived)
            return {"fetch_errors": []}

        acquirer = LiveAcquirer(
            universe_fetcher=lambda **_: universe(), snapshot_fetcher=changing_snapshot,
            board_fetcher=lambda _day: {}, board_builder=build_board,
            compact_builder=lambda _raw: {},
        )
        acquirer(AT, "frame-1")
        acquirer(AT + timedelta(seconds=30), "frame-2")
        self.assertEqual(captures[0]["activity"], [])
        self.assertEqual(captures[1]["activity"][0]["code"], "600519")
        self.assertEqual(captures[1]["activity"][0]["amount_delta_yi"], 1.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
