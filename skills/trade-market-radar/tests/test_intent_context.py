import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_intent_context import build_intent_context  # noqa: E402


def feature(code="600000", name="测试股"):
    return {
        "code": code, "name": name, "return_day_pct": 1.2,
        "return_interval_pct": 0.3, "turnover_delta_yi": 0.4,
        "distance_from_high_pct": -0.5, "distance_from_low_pct": 1.1,
        "bid1_vol_change_pct": 5.0, "ask1_vol_change_pct": -3.0,
        "bid5_total_change_pct": 6.0, "ask5_total_change_pct": -2.0,
    }


class IntentContextTests(unittest.TestCase):
    def test_focus_mainline_is_prioritized_even_without_top_inflow_rank(self):
        board = {
            "sector_ranking": {
                "net_inflow": [], "net_outflow": [],
                "observed": [{"name": "农业种植", "dayu": 1.2, "chg": 0.8}],
            },
            "capital_flow": {}, "dark_pool": {},
        }
        baseline = {
            "status": "AVAILABLE",
            "focus_mainlines": [{
                "name": "农业与粮食安全链", "role": "OPPORTUNITY", "context": "农业种植获得资金承接",
            }],
        }
        result = build_intent_context(
            frame_id="f1", observed_at="2026-08-29T10:00:00+08:00", board=board,
            stock_features=[], prior_state={}, premarket_baseline=baseline,
        )
        row = next(item for item in result["changed_sectors"] if item["direction_id"] == "农业种植")
        self.assertEqual(row["source_scope"], "PREMARKET_FOCUS")
        self.assertEqual(row["focus_mainline"], "农业与粮食安全链")

    def test_live_sector_rotation_shape_is_normalized(self):
        result = build_intent_context(
            frame_id="f-live", observed_at="2026-08-29T10:00:00+08:00",
            board={
                "sector_rotation": {
                    "surge": [{"name": "小金属概念", "dayu": 8.15, "chg": 0.91}],
                    "slump": [{"name": "共封装光学(CPO)", "dayu": -18.15, "chg": -0.91}],
                },
                "capital_flow": {}, "dark_pool": {},
            },
            stock_features=[], prior_state={},
        )
        rows = {item["direction_id"]: item for item in result["changed_sectors"]}
        self.assertEqual(rows["小金属概念"]["funding_state"], "ENTERING")
        self.assertEqual(rows["共封装光学(CPO)"]["funding_state"], "EXITING")

    def test_semantically_tracked_stock_survives_temporary_source_absence(self):
        result = build_intent_context(
            frame_id="f2", observed_at="2026-08-29T10:03:00+08:00",
            board={"sector_ranking": {}, "capital_flow": {}, "dark_pool": {}},
            stock_features=[feature()], prior_state={"stocks": {}},
            semantic_state={"stocks": {"600000": {"intent": "ACCUMULATION"}}},
        )
        candidate = result["stock_candidates"][0]
        self.assertEqual(candidate["code"], "600000")
        self.assertEqual(candidate["tracking_status"], "SOURCE_MISSING")
        self.assertEqual(result["state"]["stocks"]["600000"]["missing_frames"], 1)

    def test_dark_pool_candidate_uses_archived_top30_not_display_top5(self):
        dark_in = [
            {"code": f"6000{i:02d}", "name": f"股{i}", "dark_yi": 1.0}
            for i in range(8)
        ]
        target = dark_in[7]
        result = build_intent_context(
            frame_id="f-dark", observed_at="2026-08-29T10:00:00+08:00",
            board={"sector_ranking": {}, "capital_flow": {}, "dark_pool": {"in": dark_in, "out": []}},
            stock_features=[feature(target["code"], target["name"])], prior_state={
                "stocks": {target["code"]: {"name": target["name"], "history": [{"side": "BUY"}]}}
            },
        )
        self.assertEqual(result["stock_candidates"][0]["code"], target["code"])
        self.assertIn("暗盘流入", result["stock_candidates"][0]["candidate_sources"])


if __name__ == "__main__":
    unittest.main()
