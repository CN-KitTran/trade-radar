#!/usr/bin/env python3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import radar_scan  # noqa: E402
from radar_summarize import extract_compact  # noqa: E402


def envelope(rows):
    return {"payload": {"rows": rows}}


def snapshot(consistency="COHERENT"):
    return {
        "data_type": "market_snapshot",
        "payload": {
            "capture_completed_at": "2026-08-21T09:31:02+08:00",
            "expected_count": 3,
            "rows": [
                {"code": "000001", "name": "平安银行", "price": 11.0, "pre_close": 10.0,
                 "amount_yi": 3.0},
                {"code": "600000", "name": "浦发银行", "price": 9.0, "pre_close": 10.0,
                 "amount_yi": 2.0},
                {"code": "600519", "name": "贵州茅台", "price": 10.0, "pre_close": 10.0,
                 "amount_yi": 1.0},
            ],
        },
        "meta": {"snapshot_consistency": consistency},
    }


class QueryProfileTests(unittest.TestCase):
    def test_auction_profile_has_two_normal_queries_and_builds_non_actionable_preview(self):
        jobs = radar_scan.auction_jobs("今日")
        self.assertEqual(set(jobs), {"auction_leaders", "auction_limit_candidates"})
        self.assertEqual(len(jobs), 2)
        self.assertTrue(all(radar_scan.DARK_FIELD_MARK not in query
                            for query, _domain, _limit in jobs.values()))

        def fake_fetch(query, **_kwargs):
            rows = [{
                "股票代码": "600001", "股票简称": "竞价股", "集合竞价涨幅": "5.2%",
                "集合竞价成交额": "120000000", "最新价": "10.5", "所属概念": ["测试概念"],
            }]
            return {"payload": {"rows": rows}, "meta": {"provider_attempts": 1}}

        with patch.object(radar_scan, "fetch_wencai", side_effect=fake_fetch):
            payload = radar_scan.fetch_auction("2026-08-21")
        raw = radar_scan.build_auction_radar_json("2026-08-21", payload)
        self.assertEqual(payload["query_budget_increment"]["normal"]["logical_queries"], 2)
        self.assertEqual(payload["query_budget_increment"]["dark_pool"]["logical_queries"], 0)
        self.assertEqual(raw["capture_profile"], "AUCTION_LIGHT")
        self.assertEqual(raw["auction"]["leaders"][0]["chg"], 5.2)
        self.assertIn("09:30连续竞价确认前不得生成行动信号", raw["auction"]["limitations"][1])

    def test_live_profile_has_twelve_queries_and_only_two_dark_pool_queries(self):
        jobs = radar_scan.live_jobs("今日")
        self.assertEqual(len(jobs), 12)
        self.assertEqual(
            set(jobs),
            {"indices", "all_sectors", "sector_losers", "sector_flow_board",
             "top_gainers", "flow_in_kings", "flow_out_kings", "limit_up_count",
             "broken_boards", "lianban", "dark_pool_in", "dark_pool_out"},
        )
        self.assertNotIn("breadth", jobs)
        self.assertNotIn("top_losers", jobs)
        self.assertNotIn("volume_surge", jobs)
        self.assertNotIn("seal_top", jobs)
        dark = [query for query, _domain, _limit in jobs.values()
                if radar_scan.DARK_FIELD_MARK in query]
        self.assertEqual(len(dark), 2)
        for key in ("all_sectors", "sector_losers", "sector_flow_board"):
            self.assertIn("最高价", jobs[key][0])
            self.assertIn("最低价", jobs[key][0])
        self.assertIn("涨停封单额", jobs["top_gainers"][0])
        self.assertIn("涨停封板时长", jobs["top_gainers"][0])

    def test_coherent_snapshot_derives_cross_section_and_untrusted_does_not(self):
        derived = radar_scan.derive_snapshot_cross_section(snapshot())
        self.assertTrue(derived["trusted"])
        self.assertEqual(derived["breadth"], {
            "adv": 1, "dec": 1, "flat": 1, "valid": 3,
            "denominator": 3, "coverage_ratio": 1.0,
        })
        self.assertEqual([item["code"] for item in derived["gainers"]],
                         ["000001", "600519", "600000"])
        self.assertEqual([item["code"] for item in derived["losers"]],
                         ["600000", "600519", "000001"])

        unavailable = radar_scan.derive_snapshot_cross_section(snapshot("UNTRUSTED"))
        self.assertFalse(unavailable["trusted"])
        self.assertEqual(unavailable["breadth"], {})
        self.assertEqual(unavailable["gainers"], [])
        self.assertIn("CROSS_SECTION_UNTRUSTED", unavailable["limitations"])

    def test_untrusted_previous_snapshot_cannot_seed_amount_activity(self):
        previous = snapshot("UNTRUSTED")
        current = snapshot()
        current["payload"]["capture_completed_at"] = "2026-08-21T09:32:02+08:00"
        current["payload"]["rows"][0]["amount_yi"] = 4.0
        derived = radar_scan.derive_snapshot_cross_section(current, previous)
        self.assertTrue(derived["trusted"])
        self.assertEqual(derived["activity"], [])
        self.assertIn("PREVIOUS_CROSS_SECTION_UNTRUSTED", derived["limitations"])

    def test_sector_parser_carries_high_and_low(self):
        parsed = radar_scan.parse_sectors(envelope([{
            "指数简称": "机器人概念", "涨跌幅": 2.3,
            "最高价": 123.4, "最低价": 117.2,
        }]))
        self.assertEqual(parsed[0]["high"], 123.4)
        self.assertEqual(parsed[0]["low"], 117.2)

    def test_build_uses_snapshot_movers_and_derives_seal_top_without_position_queries(self):
        results = {
            "all_sectors": envelope([{
                "指数简称": "机器人概念", "涨跌幅": 2.3,
                "最高价": 123.4, "最低价": 117.2,
                "大单净买入额": 500000000,
            }]),
            "top_gainers": envelope([
                {"股票代码": "000001", "股票简称": "平安银行", "最新涨跌幅": 10.0,
                 "所属概念": ["机器人概念"], "涨停封单额": 200000000,
                 "涨停封板时长": 1.5},
                {"股票代码": "600000", "股票简称": "浦发银行", "最新涨跌幅": 9.9,
                 "所属概念": ["银行"], "涨停封单额": 100000000,
                 "涨停封板时长": 0.5},
            ]),
        }
        derived = radar_scan.derive_snapshot_cross_section(snapshot())
        with patch.object(radar_scan, "fetch_sector_positions",
                          side_effect=AssertionError("position query must not run")), \
             patch.object(radar_scan, "fetch_sector_history", return_value=({}, [])), \
             patch.object(radar_scan, "fetch_sector_windows", return_value=({}, [])):
            raw = radar_scan.build_radar_json("2026-08-21", results, snapshot_derived=derived)
        self.assertEqual(raw["market_pulse"]["breadth"]["adv"], 1)
        self.assertEqual(raw["stock_movers"]["gainers"][0]["code"], "000001")
        self.assertEqual(raw["sector_rotation"]["surge"][0]["high"], 123.4)
        self.assertEqual(raw["market_pulse"]["seal_top"][0]["name"], "平安银行")
        self.assertEqual(raw["market_pulse"]["seal_top"][0]["seal_yi"], 2.0)
        self.assertEqual(raw["meta"]["cross_section_source"], "tdx_market_snapshot")
        self.assertEqual(extract_compact(raw)["meta"]["cross_section_source"],
                         "tdx_market_snapshot")

    def test_untrusted_snapshot_never_promotes_provider_cross_section(self):
        results = {
            "breadth": envelope([{"上涨家数": 999, "下跌家数": 1}]),
            "top_gainers": envelope([{
                "股票代码": "000001", "股票简称": "平安银行", "最新涨跌幅": 10.0,
                "涨停封单额": 200000000,
            }]),
            "top_losers": envelope([{
                "股票代码": "600000", "股票简称": "浦发银行", "最新涨跌幅": -10.0,
            }]),
            "volume_surge": envelope([{
                "股票代码": "600519", "股票简称": "贵州茅台", "量比": 9.0,
            }]),
        }
        derived = radar_scan.derive_snapshot_cross_section(snapshot("UNTRUSTED"))
        with patch.object(radar_scan, "fetch_sector_history", return_value=({}, [])), \
             patch.object(radar_scan, "fetch_sector_windows", return_value=({}, [])):
            raw = radar_scan.build_radar_json(
                "2026-08-21", results, snapshot_derived=derived
            )
        self.assertEqual(raw["market_pulse"]["breadth"], {})
        self.assertEqual(raw["stock_movers"]["gainers"], [])
        self.assertEqual(raw["stock_movers"]["losers"], [])
        self.assertEqual(raw["volume_price"]["anomalies"], [])
        self.assertEqual(raw["meta"]["cross_section_source"], "unavailable")
        self.assertIn("CROSS_SECTION_UNTRUSTED", raw["meta"]["cross_section_limitations"])

    def test_fetch_all_audits_each_pool_and_resets_for_every_frame(self):
        def fake_fetch(query, **_kwargs):
            attempts = 2 if query.startswith("上证指数") else 1
            return {"payload": {"rows": []}, "meta": {"provider_attempts": attempts}}

        with patch.object(radar_scan, "fetch_wencai", side_effect=fake_fetch):
            radar_scan.fetch_all("2026-08-21")
            first = radar_scan.query_audit_snapshot()
            radar_scan.fetch_all("2026-08-21")
            second = radar_scan.query_audit_snapshot()

        self.assertEqual(first["normal"], {
            "logical_queries": 10, "successful_queries": 10,
            "failed_queries": 0, "provider_attempts": 11,
        })
        self.assertEqual(first["dark_pool"], {
            "logical_queries": 2, "successful_queries": 2,
            "failed_queries": 0, "provider_attempts": 2,
        })
        self.assertEqual(second, first)

    def test_failed_query_audit_keeps_provider_attempt_count(self):
        class FailedQuery(RuntimeError):
            provider_attempts = 3

        radar_scan.reset_query_audit()
        with patch.object(radar_scan, "fetch_wencai", side_effect=FailedQuery("no quota")):
            result = radar_scan._fetch("主力暗盘资金", "astock", channel="dark_pool_in")
        self.assertIsNone(result)
        self.assertEqual(radar_scan.query_audit_snapshot()["dark_pool"], {
            "logical_queries": 1, "successful_queries": 0,
            "failed_queries": 1, "provider_attempts": 3,
        })

    def test_board_raw_carries_current_frame_budget_increment(self):
        with patch.object(radar_scan, "fetch_wencai", return_value={
            "payload": {"rows": []}, "meta": {"provider_attempts": 1},
        }):
            results = radar_scan.fetch_all("2026-08-21")
        with patch.object(radar_scan, "fetch_sector_history", return_value=({}, [])), \
             patch.object(radar_scan, "fetch_sector_windows", return_value=({}, [])):
            raw = radar_scan.build_radar_json("2026-08-21", results)
        self.assertEqual(raw["query_budget_increment"]["normal"]["logical_queries"], 10)
        self.assertEqual(raw["query_budget_increment"]["dark_pool"]["logical_queries"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
