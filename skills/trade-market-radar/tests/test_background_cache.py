#!/usr/bin/env python3
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import radar_scan  # noqa: E402


SH = ZoneInfo("Asia/Shanghai")
DAY = "2026-08-21"


def env(rows):
    return {"payload": {"rows": rows}}


def history_env():
    return env([{
        "指数简称": "光纤概念",
        "大单净买入额[20260817]": 100000000,
        "大单净买入额[20260818]": 200000000,
        "大单净买入额[20260819]": 300000000,
        "大单净买入额[20260820]": 400000000,
        "涨跌幅[20260820]": 1.2,
    }])


def window_env(name):
    return env([{
        "指数简称": name,
        "涨跌幅[20260723-20260820]": 12.5,
        "涨跌幅[20260814-20260820]": 3.2,
        "回撤幅度[20260820]": 0.04,
    }])


class BackgroundCacheTests(unittest.TestCase):
    def test_summary_reports_unique_coverage_attempts_and_failures(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = Path(tmp) / "history.json"
            windows = Path(tmp) / "windows.json"
            history.write_text(json.dumps({
                "entries": {
                    "光纤": {"name": "光纤概念", "status": "success", "attempts": 1},
                    "机器人": {"name": "机器人概念", "status": "failed", "attempts": 3},
                },
            }, ensure_ascii=False), encoding="utf-8")
            windows.write_text(json.dumps({
                "prewarm": {"status": "failed", "attempts": 2},
                "entries": {
                    "光纤": {"name": "光纤", "status": "success", "attempts": 0},
                    "存储": {"name": "存储概念", "status": "no_data", "attempts": 1},
                },
            }, ensure_ascii=False), encoding="utf-8")
            summary = radar_scan.background_cache_summary(
                DAY, paths=[history, windows]
            )
        self.assertEqual(summary["coverage_count"], 1)
        self.assertEqual(summary["attempt_count"], 7)
        self.assertEqual(summary["failure_count"], 2)
        self.assertEqual(summary["no_data_count"], 1)

    def test_history_success_is_reused_and_alias_does_not_charge_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "history.json"
            calls = []

            def fake_fetch(query, *_args, **_kwargs):
                calls.append(query)
                return history_env()

            with patch.object(radar_scan, "_fetch", side_effect=fake_fetch):
                first, errors = radar_scan.fetch_sector_history(
                    [{"name": "光纤概念"}], DAY, cache_path=cache,
                    now=datetime(2026, 8, 21, 9, 31, tzinfo=SH),
                )
                second, errors2 = radar_scan.fetch_sector_history(
                    [{"name": "光纤"}], DAY, cache_path=cache,
                    now=datetime(2026, 8, 21, 13, 31, tzinfo=SH),
                )
            self.assertEqual(len(calls), 1)
            self.assertFalse(errors)
            self.assertFalse(errors2)
            self.assertIn("光纤概念", first)
            self.assertIn("光纤", second)

    def test_new_afternoon_candidate_is_completed_without_refetching_old_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "history.json"
            calls = []

            def fake_fetch(query, *_args, **_kwargs):
                calls.append(query)
                return history_env()

            with patch.object(radar_scan, "_fetch", side_effect=fake_fetch):
                radar_scan.fetch_sector_history(
                    [{"name": "光纤概念"}], DAY, cache_path=cache,
                    now=datetime(2026, 8, 21, 9, 31, tzinfo=SH),
                )
                result, _ = radar_scan.fetch_sector_history(
                    [{"name": "机器人概念"}, {"name": "光纤概念"}], DAY,
                    cache_path=cache, now=datetime(2026, 8, 21, 13, 31, tzinfo=SH),
                )
            self.assertEqual(len(calls), 2)
            self.assertEqual(set(result), {"机器人概念", "光纤概念"})

    def test_failures_back_off_and_stop_after_three_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "history.json"
            calls = []

            def failed_fetch(query, *_args, **_kwargs):
                calls.append(query)
                return None

            start = datetime(2026, 8, 21, 9, 31, tzinfo=SH)
            with patch.object(radar_scan, "_fetch", side_effect=failed_fetch):
                for offset in (0, 5, 15, 30, 45, 60):
                    radar_scan.fetch_sector_history(
                        [{"name": "机器人概念"}], DAY, cache_path=cache,
                        now=start + timedelta(minutes=offset),
                    )
            self.assertEqual(len(calls), 3)
            state = json.loads(cache.read_text(encoding="utf-8"))
            entry = next(iter(state["entries"].values()))
            self.assertEqual(entry["attempts"], 3)
            self.assertEqual(entry["status"], "failed")

    def test_windows_prewarm_then_queries_only_new_missing_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "windows.json"
            calls = []

            def fake_fetch(query, *_args, **_kwargs):
                calls.append(query)
                if "排名前" in query:
                    return window_env("光纤概念")
                return window_env("机器人概念")

            with patch.object(radar_scan, "_fetch", side_effect=fake_fetch):
                first, _ = radar_scan.fetch_sector_windows(
                    DAY, sectors=[{"name": "光纤概念"}], cache_path=cache,
                    now=datetime(2026, 8, 21, 9, 31, tzinfo=SH),
                )
                second, _ = radar_scan.fetch_sector_windows(
                    DAY, sectors=[{"name": "光纤概念"}, {"name": "机器人概念"}],
                    cache_path=cache, now=datetime(2026, 8, 21, 13, 31, tzinfo=SH),
                )
            self.assertEqual(len(calls), 3)
            self.assertIn("光纤概念", first)
            self.assertEqual(set(second), {"光纤概念", "机器人概念"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
