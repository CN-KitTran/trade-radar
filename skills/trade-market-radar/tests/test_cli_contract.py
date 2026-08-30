#!/usr/bin/env python3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from archive_radar import verify_archive_day  # noqa: E402
from radar_storage import atomic_write_json  # noqa: E402


class CliContractTests(unittest.TestCase):
    def help_text(self, script):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / script), "--help"],
            text=True, capture_output=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_runtime_commands_are_exposed_as_atomic_cli_operations(self):
        runner = self.help_text("radar_runner.py")
        self.assertIn("live-frame", runner)
        self.assertIn("run-day", runner)
        self.assertIn("commit-evaluation", runner)
        self.assertIn("render", runner)
        self.assertIn("--proposal-json", self.help_text("radar_action_commit.py"))
        self.assertIn("--decision-json", self.help_text("radar_notify.py"))
        self.assertIn("--legacy-v1", self.help_text("radar_append.py"))
        review = self.help_text("radar_review.py")
        self.assertIn("blind-packet", review)
        self.assertIn("freeze-blind", review)
        self.assertIn("settle", review)
        self.assertIn("--events-json", self.help_text("radar_outcome_sentinel.py"))
        replay = self.help_text("radar_replay.py")
        self.assertIn("manifest", replay)
        self.assertIn("guard", replay)
        self.assertIn("compare", replay)
        self.assertIn("--components-json", self.help_text("radar_versions.py"))

    def test_v2_archive_verification_never_removes_partial_or_formal_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            atomic_write_json(root / "compact" / "frame-1.json", {"frame_id": "frame-1"})
            partial = root / "stock-snapshots" / "frame-2.json.gz.partial"
            partial.parent.mkdir(parents=True)
            partial.write_bytes(b"unfinished")
            report = verify_archive_day(root)
            self.assertTrue((root / "compact" / "frame-1.json").exists())
            self.assertTrue(partial.exists())
        self.assertEqual(report["status"], "INCOMPLETE")
        self.assertEqual(report["verified_files"], 1)
        self.assertEqual(report["partial_files"], ["stock-snapshots/frame-2.json.gz.partial"])

    def test_legacy_tmp_copy_is_never_the_default_archive_mode(self):
        help_text = self.help_text("archive_radar.py")
        self.assertIn("--legacy-v1", help_text)
        self.assertIn("V2", help_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
