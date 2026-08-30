#!/usr/bin/env python3
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_budget import BudgetLedger  # noqa: E402
from radar_storage import IntegrityError  # noqa: E402


class BudgetLedgerTests(unittest.TestCase):
    def test_tracks_normal_and_dark_pool_separately_using_provider_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = BudgetLedger(
                tmp, quota_per_key=100, key_counts={"normal": 2, "dark_pool": 1}
            )
            snapshot = ledger.record("frame-1", {
                "normal": {
                    "logical_queries": 10,
                    "successful_queries": 9,
                    "failed_queries": 1,
                    "provider_attempts": 12,
                },
                "dark_pool": {
                    "logical_queries": 2,
                    "successful_queries": 2,
                    "failed_queries": 0,
                    "provider_attempts": 2,
                },
            })

        normal = snapshot["normal"]
        dark = snapshot["dark_pool"]
        self.assertEqual(normal["logical_queries"], 10)
        self.assertEqual(normal["successful_queries"], 9)
        self.assertEqual(normal["failed_queries"], 1)
        self.assertEqual(normal["provider_attempts"], 12)
        self.assertEqual(normal["estimated_capacity"], 200)
        self.assertEqual(normal["estimated_consumed"], 12)
        self.assertEqual(normal["estimated_remaining"], 188)
        self.assertEqual(dark["estimated_capacity"], 100)
        self.assertEqual(dark["estimated_remaining"], 98)

    def test_thresholds_are_informational_at_80_95_and_100_percent(self):
        cases = ((79, "OK"), (80, "WARN"), (94, "WARN"),
                 (95, "CRITICAL"), (99, "CRITICAL"),
                 (100, "EXHAUSTED"), (101, "EXHAUSTED"))
        for attempts, expected in cases:
            with self.subTest(attempts=attempts), tempfile.TemporaryDirectory() as tmp:
                ledger = BudgetLedger(
                    tmp, quota_per_key=100, key_counts={"normal": 1, "dark_pool": 1}
                )
                snapshot = ledger.record("frame-1", {
                    "normal": {"provider_attempts": attempts},
                })
                self.assertEqual(snapshot["normal"]["warning_level"], expected)
                self.assertEqual(snapshot["normal"]["estimated_remaining"], max(0, 100 - attempts))

    def test_default_quota_is_environment_overridable_and_must_be_positive(self):
        with patch.dict(os.environ, {"WENCAI_DAILY_QUOTA_PER_KEY": "321"}):
            with tempfile.TemporaryDirectory() as tmp:
                snapshot = BudgetLedger(
                    tmp, key_counts={"normal": 2, "dark_pool": 1}
                ).snapshot()
            self.assertEqual(snapshot["quota_per_key"], 321)
            self.assertEqual(snapshot["normal"]["estimated_capacity"], 642)

        for bad in ("0", "-1", "not-an-int"):
            with self.subTest(value=bad), patch.dict(
                os.environ, {"WENCAI_DAILY_QUOTA_PER_KEY": bad}
            ), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ValueError):
                    BudgetLedger(tmp, key_counts={"normal": 1, "dark_pool": 1})

    def test_persists_with_checksum_and_duplicate_frame_is_idempotent(self):
        increments = {
            "normal": {
                "logical_queries": 1, "successful_queries": 1,
                "failed_queries": 0, "provider_attempts": 2,
            },
            "dark_pool": {
                "logical_queries": 1, "successful_queries": 0,
                "failed_queries": 1, "provider_attempts": 1,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = BudgetLedger(
                root, quota_per_key=100, key_counts={"normal": 1, "dark_pool": 1}
            )
            first.record("same-frame", increments)
            duplicate = first.record("same-frame", increments)
            restored = BudgetLedger(
                root, quota_per_key=100, key_counts={"normal": 1, "dark_pool": 1}
            ).snapshot()

            self.assertEqual(duplicate["normal"]["provider_attempts"], 2)
            self.assertEqual(restored["normal"]["provider_attempts"], 2)
            self.assertEqual(restored["dark_pool"]["failed_queries"], 1)
            state_path = root / "query-budget.json"
            self.assertTrue(state_path.exists())
            self.assertTrue((root / "query-budget.json.sha256").exists())
            encoded = state_path.read_text(encoding="utf-8")
            self.assertNotIn("api_key", encoded.lower())
            self.assertNotIn("sk-", encoded.lower())
            self.assertEqual(json.loads(encoded)["processed_frame_ids"], ["same-frame"])

            state_path.write_text(encoded + " ", encoding="utf-8")
            with self.assertRaises(IntegrityError):
                BudgetLedger(
                    root, quota_per_key=100,
                    key_counts={"normal": 1, "dark_pool": 1},
                )

    def test_rejects_unknown_pools_and_negative_increments(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = BudgetLedger(
                tmp, quota_per_key=100, key_counts={"normal": 1, "dark_pool": 1}
            )
            with self.assertRaises(ValueError):
                ledger.record("frame-1", {"other": {"provider_attempts": 1}})
            with self.assertRaises(ValueError):
                ledger.record("frame-2", {"normal": {"provider_attempts": -1}})


if __name__ == "__main__":
    unittest.main()
