#!/usr/bin/env python3
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class SkillContractTests(unittest.TestCase):
    def test_top_level_skill_is_a_small_v2_router(self):
        skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(skill.splitlines()), 180)
        self.assertIn("references/runtime.md", skill)
        self.assertIn("references/review.md", skill)
        self.assertIn("references/replay.md", skill)
        self.assertIn("SIGNAL_ONLY", skill)
        self.assertIn("proposal", skill)
        self.assertIn("低频", skill)
        self.assertIn("高频", skill)
        self.assertIn("3 分钟", skill)
        self.assertNotIn("radar_next.py", skill)
        self.assertNotIn("/tmp", skill)

    def test_operational_references_are_split_by_mode(self):
        runtime = (ROOT / "references" / "runtime.md").read_text(encoding="utf-8")
        review = (ROOT / "references" / "review.md").read_text(encoding="utf-8")
        replay = (ROOT / "references" / "replay.md").read_text(encoding="utf-8")
        self.assertIn("run-day", runtime)
        self.assertIn("commit-evaluation", runtime)
        self.assertIn("radar_action_commit.py", runtime)
        self.assertIn("assets/a-share-signal-risk-policy-v1.json", runtime)
        self.assertIn("~/Projects/radar-data", runtime)
        self.assertIn("--frequency-mode low", runtime)
        self.assertIn("--frequency-mode high", runtime)
        self.assertIn("query_budget", runtime)
        self.assertIn("BLIND_PROCESS_REVIEW", review)
        self.assertIn("OUTCOME_ATTRIBUTION", review)
        self.assertIn("assert_no_lookahead", replay)
        self.assertIn("JUDGMENT_ONLY", replay)
        self.assertNotIn("radar_next.py", runtime)
        self.assertTrue((ROOT / "assets" / "a-share-signal-risk-policy-v1.json").is_file())

    def test_management_no_longer_treats_tmp_as_v2_source_of_truth(self):
        management = (ROOT / "references" / "management.md").read_text(encoding="utf-8")
        self.assertIn("run-day", management)
        self.assertIn("archive_radar.py", management)
        self.assertIn("--legacy-v1", management)
        self.assertIn("--frequency-mode low", management)
        self.assertIn("--frequency-mode high", management)
        self.assertIn("手动停止", management)
        self.assertNotIn("归档是唯一持久层", management)
        self.assertNotIn("自链", management)

    def test_scheduling_declares_v2_fixed_clocks_and_v1_legacy_boundary(self):
        scheduling = (ROOT / "references" / "scheduling.md").read_text(encoding="utf-8")
        self.assertIn("83", scheduling)
        self.assertIn("333", scheduling)
        self.assertIn("09:20", scheduling)
        self.assertIn("集合竞价", scheduling)
        self.assertIn("180 秒", scheduling)
        self.assertIn("30/60 秒", scheduling)
        self.assertIn("V1 legacy", scheduling)
        self.assertIn("预算预警", scheduling)


if __name__ == "__main__":
    unittest.main(verbosity=2)
