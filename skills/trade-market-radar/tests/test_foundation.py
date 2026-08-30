#!/usr/bin/env python3
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_storage import (  # noqa: E402
    ArchiveConflictError,
    IntegrityError,
    archive_root,
    atomic_append_jsonl,
    atomic_append_jsonl_many,
    atomic_write_json,
    make_id,
    market_phase,
    read_verified_json,
)
from radar_versions import build_system_version, freeze_system_bundle  # noqa: E402


SH = ZoneInfo("Asia/Shanghai")


def at(hhmmss: str) -> datetime:
    hour, minute, second = map(int, hhmmss.split(":"))
    return datetime(2026, 8, 20, hour, minute, second, tzinfo=SH)


class StorageTests(unittest.TestCase):
    def test_archive_root_is_month_and_day_partitioned(self):
        with tempfile.TemporaryDirectory() as tmp:
            got = archive_root("2026-08-20", root=Path(tmp))
            self.assertEqual(got, Path(tmp) / "2026-08" / "2026-08-20")
            self.assertTrue(got.is_dir())

    def test_atomic_json_is_verified_and_cannot_overwrite_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "raw" / "frame.json"
            meta = atomic_write_json(target, {"frame_id": "frame-1", "value": 7})

            self.assertEqual(read_verified_json(target)["value"], 7)
            self.assertEqual(meta["sha256"], (target.with_name(target.name + ".sha256")).read_text().strip())
            self.assertFalse(target.with_name(target.name + ".partial").exists())
            with self.assertRaises(ArchiveConflictError):
                atomic_write_json(target, {"frame_id": "frame-2"})

    def test_checksum_detects_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "frame.json"
            atomic_write_json(target, {"value": 1})
            target.write_text(json.dumps({"value": 2}), encoding="utf-8")
            with self.assertRaises(IntegrityError):
                read_verified_json(target)

    def test_jsonl_append_keeps_each_committed_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "events" / "events.jsonl"
            atomic_append_jsonl(target, {"event_id": "event-1"})
            atomic_append_jsonl(target, {"event_id": "event-2"})
            rows = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([row["event_id"] for row in rows], ["event-1", "event-2"])
            self.assertTrue(target.with_name(target.name + ".sha256").exists())

    def test_jsonl_batch_append_commits_one_frame_in_one_verified_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "events" / "events.jsonl"
            result = atomic_append_jsonl_many(
                target, [{"event_id": "event-1"}, {"event_id": "event-2"}]
            )
            rows = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(result["records_appended"], 2)
            self.assertEqual([row["event_id"] for row in rows], ["event-1", "event-2"])

    def test_id_is_stable_and_includes_subject_and_sequence(self):
        first = make_id("frame", at("10:03:00"), 7, subject="full")
        second = make_id("frame", at("10:03:00"), 7, subject="full")
        self.assertEqual(first, "frame-20260820-100300-full-0007")
        self.assertEqual(first, second)


class MarketPhaseTests(unittest.TestCase):
    def test_all_a_share_phase_boundaries(self):
        cases = {
            "09:14:59": "PRE_OPEN",
            "09:15:00": "CALL_AUCTION",
            "09:24:59": "CALL_AUCTION",
            "09:25:00": "AUCTION_FREEZE",
            "09:29:59": "AUCTION_FREEZE",
            "09:30:00": "OPEN_DISCOVERY",
            "10:00:00": "MORNING_CONFIRMATION",
            "11:00:00": "PRE_LUNCH",
            "11:30:00": "MIDDAY_BREAK",
            "13:00:00": "AFTERNOON_REOPEN",
            "13:30:00": "AFTERNOON_CONFIRMATION",
            "14:30:00": "PRE_CLOSE",
            "14:57:00": "CLOSE_CALL_AUCTION",
            "15:00:00": "CLOSED",
        }
        for instant, expected in cases.items():
            with self.subTest(instant=instant):
                self.assertEqual(market_phase(at(instant)), expected)

    def test_naive_time_is_rejected(self):
        with self.assertRaises(ValueError):
            market_phase(datetime(2026, 8, 20, 10, 0, 0))


class VersionTests(unittest.TestCase):
    def components(self):
        return {
            "skill_hash": "sha256:skill",
            "script_bundle_hash": "sha256:scripts",
            "evaluation_schema_version": 2,
            "model_id": "model-x",
            "prompt_hash": "sha256:prompt",
            "inference_config_hash": "sha256:inference",
            "gateway_version": "gateway-v2",
            "adapter_versions": {"tdx": "tdx-v2", "wencai": "wencai-v1"},
            "source_config_hash": "sha256:sources",
            "security_master_version": "security-master-20260820-v1",
            "membership_snapshot_version": "membership-20260820-v1",
            "trading_calendar_version": "cn-calendar-2026-v1",
            "threshold_set_version": "radar-thresholds-v1",
            "signal_risk_policy_ref": "a-share-signal-baseline-v1",
            "sentinel_match_version": "sentinel-match-v1",
            "feature_flags_hash": "sha256:flags",
        }

    def test_version_fingerprint_is_order_independent(self):
        components = self.components()
        reverse_order = dict(reversed(list(components.items())))
        one = build_system_version(components, created_at=at("08:50:00"))
        two = build_system_version(reverse_order, created_at=at("08:50:00"))
        self.assertEqual(one["system_version_id"], two["system_version_id"])
        self.assertEqual(one["fingerprint"], two["fingerprint"])
        self.assertEqual(one["components"], components)

    def test_missing_version_component_is_rejected(self):
        components = self.components()
        del components["sentinel_match_version"]
        with self.assertRaisesRegex(ValueError, "sentinel_match_version"):
            build_system_version(components, created_at=at("08:50:00"))

    def test_exact_runtime_bundle_is_frozen_with_system_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(__file__).resolve().parents[1]
            version = build_system_version(self.components(), created_at=at("08:50:00"))
            target = freeze_system_bundle(tmp, version, skill_root=root)
            bundle = read_verified_json(target)
            self.assertEqual(bundle["system_version_id"], version["system_version_id"])
            self.assertEqual(bundle["source_files"]["SKILL.md"]["content"],
                             (root / "SKILL.md").read_text(encoding="utf-8"))
            self.assertIn("scripts/radar_runner.py", bundle["source_files"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
