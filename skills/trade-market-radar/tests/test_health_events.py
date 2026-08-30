#!/usr/bin/env python3
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_events import EventLedger, detect_events  # noqa: E402
from radar_health import authorize_actions, compute_health, normalize_track  # noqa: E402
from radar_stock_features import derive_stock_features  # noqa: E402


SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 8, 20, 10, 3, tzinfo=SH)


def frame_with(*, missing=(), untrusted=(), age_seconds=0):
    observed = (NOW - timedelta(seconds=age_seconds)).isoformat()
    domains = {}
    for name in ("indices", "breadth", "direction", "flow", "limit_up", "stock", "dark_pool", "background"):
        domains[name] = {
            "observed_at": observed,
            "available": name not in missing,
            "semantic_trusted": name not in untrusted,
        }
    return {"frame_id": "frame-1", "generated_at": NOW.isoformat(), "domain_observations": domains}


class HealthTests(unittest.TestCase):
    def test_valid_health_ignores_optional_dark_pool_failure(self):
        health = compute_health(frame_with(missing=("dark_pool",)), NOW)
        self.assertEqual(health["status"], "VALID")
        self.assertEqual(health["optional_missing"], ["dark_pool"])
        self.assertEqual(health["capabilities"]["dark_pool"]["status"], "UNAVAILABLE")
        self.assertTrue(health["action_authorization"]["can_publish_entry_ready"])

    def test_degraded_health_blocks_new_executable_entry(self):
        health = compute_health(frame_with(missing=("breadth", "limit_up")), NOW)
        self.assertEqual(health["status"], "DEGRADED")
        auth = health["action_authorization"]
        self.assertTrue(auth["can_publish_entry_watch"])
        self.assertFalse(auth["can_publish_entry_ready"])
        self.assertIn("HEALTH_DEGRADED", auth["authorization_details"]["ENTRY_READY"]["reason_codes"])

    def test_valid_market_without_fresh_stock_data_blocks_entry_ready(self):
        health = compute_health(frame_with(missing=("stock",)), NOW)
        self.assertEqual(health["status"], "VALID")
        self.assertTrue(health["action_authorization"]["can_publish_entry_watch"])
        self.assertFalse(health["action_authorization"]["can_publish_entry_ready"])
        self.assertIn(
            "STOCK_NOT_FRESH",
            health["action_authorization"]["authorization_details"]["ENTRY_READY"]["reason_codes"],
        )

    def test_missing_index_or_untrusted_core_semantics_is_invalid(self):
        missing_index = compute_health(frame_with(missing=("indices",)), NOW)
        untrusted_flow = compute_health(frame_with(untrusted=("flow",)), NOW)
        self.assertEqual(missing_index["status"], "INVALID")
        self.assertIn("INDEX_MISSING", missing_index["reason_codes"])
        self.assertEqual(untrusted_flow["status"], "INVALID")
        self.assertIn("FIELD_SEMANTICS_UNTRUSTED", untrusted_flow["reason_codes"])

    def test_invalid_market_can_still_authorize_fresh_position_risk(self):
        caps = {
            "stock": {"status": "FRESH"},
            "portfolio": {"status": "FRESH"},
            "thesis": {"status": "FRESH"},
        }
        auth = authorize_actions(
            "INVALID", caps, decision_mode="PORTFOLIO_AWARE",
            has_original_thesis=True, portfolio={"locked_qty": 20, "sellable_qty": 80},
        )
        self.assertTrue(auth["can_publish_reduce"])
        self.assertTrue(auth["can_publish_exit"])
        self.assertTrue(auth["can_publish_locked_risk"])
        self.assertFalse(auth["can_publish_entry_watch"])


class TrackTests(unittest.TestCase):
    def test_slope_is_elapsed_time_normalized(self):
        points = [
            {"t": "2026-08-20T09:36:00+08:00", "value": 10.0, "health_status": "VALID"},
            {"t": "2026-08-20T09:39:00+08:00", "value": 18.7, "health_status": "VALID"},
        ]
        result = normalize_track(points)
        self.assertEqual(result["elapsed_minutes"], 3)
        self.assertAlmostEqual(result["delta"], 8.7)
        self.assertAlmostEqual(result["rate_per_minute"], 2.9)
        self.assertEqual(result["valid_observations"], 2)

    def test_invalid_point_and_planned_or_long_gap_do_not_extend_chain(self):
        invalid = normalize_track([
            {"t": "2026-08-20T09:36:00+08:00", "value": 10, "health_status": "VALID"},
            {"t": "2026-08-20T09:39:00+08:00", "value": 20, "health_status": "INVALID"},
        ])
        long_gap = normalize_track([
            {"t": "2026-08-20T11:29:00+08:00", "value": 10, "health_status": "VALID"},
            {"t": "2026-08-20T13:00:00+08:00", "value": 20, "health_status": "VALID"},
        ])
        planned = normalize_track([
            {"t": "2026-08-20T09:24:00+08:00", "value": 10, "health_status": "VALID"},
            {"t": "2026-08-20T09:30:00+08:00", "value": 20, "health_status": "VALID"},
        ], planned_gap=True)
        self.assertTrue(invalid["baseline_only"])
        self.assertTrue(long_gap["baseline_only"])
        self.assertTrue(planned["baseline_only"])


class EventTests(unittest.TestCase):
    def test_turnover_and_price_do_not_fabricate_directional_flow_events(self):
        current = {
            "frame_id": "frame-2",
            "observed_at": NOW.isoformat(),
            "entities": [{
                "entity_type": "STOCK", "entity_id": "600519",
                "metrics": {"return_interval_pct": -2.4, "amount_delta_yi": -16.0},
                "evidence_refs": ["stock:600519:return_interval_pct", "stock:600519:amount_delta_yi"],
            }],
        }
        events = detect_events(current, previous=None, capabilities={"stock": {"status": "FRESH", "allow_event": True}})
        self.assertEqual(events, [])
        serialized = json.dumps(events, ensure_ascii=False)
        self.assertNotIn("START", serialized)
        self.assertNotIn("ENTRY_READY", serialized)

    def test_unhealthy_domain_stops_only_its_directional_events(self):
        current = {
            "frame_id": "frame-2", "observed_at": NOW.isoformat(),
            "entities": [
                {"entity_type": "INDEX", "entity_id": "上证", "domain": "indices", "metrics": {"return_interval_pct": -2.2}},
                {"entity_type": "STOCK", "entity_id": "600519", "domain": "stock", "metrics": {"return_interval_pct": 2.3}},
            ],
        }
        events = detect_events(current, None, {
            "indices": {"status": "FRESH", "allow_event": True},
            "stock": {"status": "UNAVAILABLE", "allow_event": False},
        })
        self.assertEqual(events, [])

    def test_first_full_market_price_move_is_discovery_not_directional_event(self):
        current = {
            "frame_id": "frame-1", "observed_at": NOW.isoformat(),
            "entities": [{"entity_type": "STOCK", "entity_id": "600519", "domain": "stock",
                          "metrics": {"return_interval_pct": None, "return_day_pct": 5.0},
                          "evidence_refs": ["stock:600519:return_day_pct"]}],
        }
        events = detect_events(current, None, {"stock": {"status": "FRESH", "allow_event": True}})
        self.assertEqual(events, [])

    def test_ledger_archives_duplicate_state_without_duplicate_reminder(self):
        event = detect_events({
            "frame_id": "frame-2", "observed_at": NOW.isoformat(),
            "entities": [{"entity_type": "STOCK", "entity_id": "600519", "metrics": {"return_interval_pct": 2.3, "signed_flow_yi": 25}}],
        }, None, {"stock": {"status": "FRESH", "allow_event": True}})[0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            ledger = EventLedger(path)
            first = ledger.upsert([event])[0]
            second_event = dict(event, frame_id="frame-3", event_id=event["event_id"] + "-next")
            second = ledger.upsert([second_event])[0]
            lines = path.read_text(encoding="utf-8").splitlines()
        self.assertTrue(first["notification_eligible"])
        self.assertFalse(second["notification_eligible"])
        self.assertEqual(len(lines), 2)

    def test_ledger_restores_dedup_state_after_restart(self):
        event = detect_events({
            "frame_id": "frame-2", "observed_at": NOW.isoformat(),
            "entities": [{"entity_type": "STOCK", "entity_id": "600519",
                          "metrics": {"return_interval_pct": 2.3, "signed_flow_yi": 25}}],
        }, None, {"stock": {"status": "FRESH", "allow_event": True}})[0]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            EventLedger(path).upsert([event])
            restarted = EventLedger(path)
            repeated = restarted.upsert([
                dict(event, frame_id="frame-3", event_id=event["event_id"] + "-restart")
            ])[0]
        self.assertFalse(repeated["notification_eligible"])
        self.assertEqual(repeated["previous_event_id"], event["event_id"])


class StockFeatureTests(unittest.TestCase):
    def snapshot(self, frame_id, captured_at, price, amount, bid=100):
        return {
            "data_type": "market_snapshot",
            "payload": {
                "frame_id": frame_id,
                "capture_completed_at": captured_at,
                "expected_count": 2,
                "valid_price_count": 2,
                "rows": [
                    {"code": "600519", "name": "贵州茅台", "price": price, "pre_close": 10.0,
                     "open": 10.0, "high": max(price, 10.1), "low": min(price, 9.9),
                     "volume_hand": amount * 1000, "amount_yi": amount,
                     "bid1_price": price - 0.01, "bid1_vol_hand": bid,
                     "ask1_price": price + 0.01, "ask1_vol_hand": 120},
                    {"code": "000001", "name": "平安银行", "price": 9.8, "pre_close": 10.0,
                     "open": 10.0, "high": 10.0, "low": 9.7, "volume_hand": 1000,
                     "amount_yi": 1.0, "bid1_price": 9.79, "bid1_vol_hand": 50,
                     "ask1_price": 9.81, "ask1_vol_hand": 60},
                ],
            },
            "meta": {"snapshot_consistency": "COHERENT", "coverage_ratio": 1.0},
        }

    def test_features_use_explicit_elapsed_time_and_breadth_denominator(self):
        previous = self.snapshot("frame-1", "2026-08-20T10:02:00+08:00", 10.0, 2.0, bid=200)
        current = self.snapshot("frame-2", "2026-08-20T10:03:00+08:00", 10.5, 3.5, bid=100)
        result = derive_stock_features(current, previous)
        stock = next(row for row in result["stocks"] if row["code"] == "600519")
        self.assertAlmostEqual(stock["return_interval_pct"], 5.0)
        self.assertAlmostEqual(stock["amount_delta_yi"], 1.5)
        self.assertAlmostEqual(stock["amount_rate_yi_per_minute"], 1.5)
        self.assertAlmostEqual(stock["bid1_vol_change_pct"], -50.0)
        self.assertEqual(result["breadth"], {
            "up": 1, "down": 1, "flat": 0, "valid": 2, "denominator": 2, "coverage_ratio": 1.0,
        })

    def test_untrusted_snapshot_disables_cross_section_but_keeps_stock_rows(self):
        current = self.snapshot("frame-2", "2026-08-20T10:03:00+08:00", 10.5, 3.5)
        current["meta"]["snapshot_consistency"] = "UNTRUSTED"
        result = derive_stock_features(current)
        self.assertIsNone(result["breadth"])
        self.assertEqual(len(result["stocks"]), 2)
        self.assertIn("CROSS_SECTION_UNTRUSTED", result["limitations"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
