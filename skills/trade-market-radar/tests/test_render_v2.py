#!/usr/bin/env python3
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_render_v2 import rebuild_html, render_entry  # noqa: E402


def evaluation(frame="frame-1", when="2026-08-20T10:03:00+08:00"):
    return {
        "evaluation_id": "eval-" + frame, "frame_id": frame, "frame_time": when,
        "health_status": "VALID",
        "environment": {"temperature": "NEUTRAL", "confidence": "MEDIUM",
                        "transition": "UNCHANGED", "summary": "宽度修复 <仍有反证>"},
        "changes": [{"summary": "白酒资金转正"}],
        "directions": [{
            "direction_id": "白酒", "display_name": "白酒方向", "cycle_phase": "GROW",
            "structure": "UP", "sentiment": "NORMAL", "confidence": "MEDIUM",
            "tradability": "LIMITED", "flat_stance": "WATCH", "holder_stance": "HOLD",
            "summary": "扩散但前排拥挤", "limitations": ["二线路径"],
        }],
        "stock_candidates": [], "stock_decisions": [], "hypotheses": [],
    }


class RenderTests(unittest.TestCase):
    def test_structured_entry_is_escaped_and_uses_one_direction_list(self):
        html = render_entry(evaluation(), {"status": "VALID", "missing_groups": [], "optional_missing": []})
        self.assertIn("宽度修复 &lt;仍有反证&gt;", html)
        self.assertIn("方向评估", html)
        self.assertNotIn("机会：", html)
        self.assertNotIn("风险：", html)
        self.assertIn("空仓: 观察", html)

    def test_invalid_entry_shows_data_failure_without_semantic_temperature(self):
        invalid = evaluation()
        invalid["health_status"] = "INVALID"
        invalid["environment"] = {"temperature": "UNKNOWN", "confidence": "INVALID", "summary": "数据不可判"}
        invalid["directions"] = []
        html = render_entry(invalid, {
            "status": "INVALID", "missing_groups": ["breadth", "direction"],
            "optional_missing": [], "last_valid_at": "2026-08-20T09:55:00+08:00", "evidence_age_minutes": 8,
        })
        self.assertIn("数据不可判", html)
        self.assertIn("breadth、direction", html)
        self.assertNotIn("进攻", html)
        self.assertNotIn("防守", html)

    def test_rebuild_is_deterministic_and_newest_first(self):
        older = evaluation("frame-1", "2026-08-20T10:03:00+08:00")
        newer = evaluation("frame-2", "2026-08-20T10:04:00+08:00")
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "radar.html"
            rebuild_html(target, [(older, {"status": "VALID"}), (newer, {"status": "VALID"})], title="2026-08-20 雷达")
            first = target.read_text(encoding="utf-8")
            rebuild_html(target, [(newer, {"status": "VALID"}), (older, {"status": "VALID"})], title="2026-08-20 雷达")
            second = target.read_text(encoding="utf-8")
        self.assertEqual(first, second)
        self.assertLess(first.index("frame-2"), first.index("frame-1"))

    def test_llm_action_proposal_is_not_rendered_without_committed_decision(self):
        proposed = evaluation()
        proposed["stock_decisions"] = [{"code": "600519", "action": "ENTRY_READY", "summary": "模型提案"}]
        without_commit = render_entry(proposed, {"status": "VALID"})
        with_commit = render_entry(proposed, {"status": "VALID"}, committed_decisions=[
            {"decision_id": "decision-1", "code": "600519", "action": "ENTRY_READY", "summary": "已通过最新帧提交"},
        ])
        self.assertNotIn("模型提案", without_commit)
        self.assertNotIn("开仓条件完备", without_commit)
        self.assertIn("已通过最新帧提交", with_commit)

    def test_page_shows_mode_separate_pool_budgets_and_background_status(self):
        runtime_state = {
            "frequency_mode": "high",
            "query_budget": {
                "normal": {
                    "successful_queries": 120, "provider_attempts": 135,
                    "estimated_capacity": 200, "estimated_remaining": 65,
                    "warning_level": "CRITICAL",
                },
                "dark_pool": {
                    "successful_queries": 24, "provider_attempts": 25,
                    "estimated_capacity": 100, "estimated_remaining": 75,
                    "warning_level": "OK",
                },
            },
            "background_cache": {
                "coverage_count": 18, "attempt_count": 7, "failure_count": 1,
            },
            "auction_preview": {
                "at": "2026-08-20T09:25:00+08:00", "leaders": 6, "limit_candidates": 2,
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "radar.html"
            rebuild_html(
                target, [(evaluation(), {"status": "VALID"})],
                title="雷达", runtime_state=runtime_state,
            )
            page = target.read_text(encoding="utf-8")
        self.assertIn("高频", page)
        self.assertIn("普通池", page)
        self.assertIn("L2 暗盘池", page)
        self.assertIn("成功 120", page)
        self.assertIn("实际尝试 135", page)
        self.assertIn("容量 200", page)
        self.assertIn("剩余 65", page)
        self.assertIn("budget-critical", page)
        self.assertIn("覆盖 18", page)
        self.assertIn("尝试 7", page)
        self.assertIn("失败 1", page)
        self.assertIn("集合竞价预览", page)
        self.assertIn("仅预警，09:30 后确认", page)
        self.assertNotIn("api_key", page.lower())
        self.assertNotIn("sk-", page.lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
