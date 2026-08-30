#!/usr/bin/env python3
import copy
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_evaluation import validate_evaluation  # noqa: E402
from radar_packet import build_packet, freeze_packet  # noqa: E402
from radar_storage import ArchiveConflictError, read_verified_json  # noqa: E402


def health(status="VALID"):
    return {
        "status": status,
        "phase": "MORNING_CONFIRMATION",
        "capabilities": {"indices": {"status": "FRESH"}, "stock": {"status": "FRESH"}},
        "action_authorization": {
            "decision_mode": "SIGNAL_ONLY",
            "can_publish_entry_ready": status == "VALID",
        },
    }


def event(i, *, risk=False, urgent=False):
    return {
        "event_id": f"event-{i:03d}",
        "entity_type": "STOCK",
        "entity_id": f"{600000 + i:06d}",
        "event_type": "EXTREME_MOVE",
        "side": "RISK" if risk else "OPPORTUNITY",
        "stage": "CANDIDATE",
        "novelty": "HIGH" if i % 2 else "MEDIUM",
        "urgency": "CRITICAL" if urgent else "MEDIUM",
        "confidence": "LOW",
        "actionability": "UNKNOWN",
        "dedup_key": f"STOCK:{i}:EXTREME_MOVE",
        "evidence_refs": [f"stock:{600000 + i:06d}:return_interval_pct"],
    }


def stock(i, *, portfolio_risk=False):
    return {
        "code": f"{600000 + i:06d}",
        "name": f"股票{i}",
        "priority_class": "PORTFOLIO_RISK" if portfolio_risk else "NORMAL",
        "urgency": "CRITICAL" if portfolio_risk else "MEDIUM",
        "novelty": "HIGH",
        "feature_refs": [f"stock:{600000 + i:06d}:return_interval_pct"],
    }


class PacketTests(unittest.TestCase):
    def frame(self):
        evidence = {f"stock:{600000 + i:06d}:return_interval_pct": i / 10 for i in range(60)}
        evidence.update({"breadth:current": 0.62, "index:上证:chg": 0.5})
        return {
            "frame_id": "frame-20260820-100300-full-0001",
            "observed_at": "2026-08-20T10:03:02+08:00",
            "system_version_id": "radar-system-20260820-test",
            "system_version_ref": "system-versions/radar-system-20260820-test.json",
            "market_context": {"breadth": 0.62, "raw_snapshot": {"rows": [{"code": "never-send"}]}},
            "changed_directions": [{"direction_id": f"方向{i}", "urgency": "MEDIUM"} for i in range(12)],
            "deep_stock_objects": [stock(i, portfolio_risk=(i == 14)) for i in range(15)],
            "evidence": evidence,
        }

    def test_packet_is_bounded_deterministic_and_prioritizes_critical_risk(self):
        events = [event(i, risk=(i == 49), urgent=(i == 49)) for i in range(50)]
        first = build_packet(self.frame(), health(), events, state={})
        shuffled = list(events)
        random.Random(7).shuffle(shuffled)
        second = build_packet(self.frame(), health(), shuffled, state={})

        self.assertEqual(first, second)
        self.assertEqual(len(first["changed_directions"]), 3)
        self.assertEqual(len(first["event_digest"]), 12)
        self.assertEqual(len(first["deep_stock_objects"]), 6)
        self.assertIn("event-049", {item["event_id"] for item in first["event_digest"]})
        self.assertIn("600014", {item["code"] for item in first["deep_stock_objects"]})
        self.assertEqual(first["omitted_counts"], {"changed_directions": 9, "event_digest": 38, "deep_stock_objects": 9})
        self.assertNotIn("never-send", json.dumps(first, ensure_ascii=False))
        self.assertLessEqual(len(json.dumps(first, ensure_ascii=False, separators=(",", ":")).encode()), 24_576)

    def test_freeze_packet_is_verified_and_never_overwrites(self):
        packet = build_packet(self.frame(), health(), [], state={})
        with tempfile.TemporaryDirectory() as tmp:
            path = freeze_packet(packet, Path(tmp))
            self.assertEqual(read_verified_json(path)["packet_id"], packet["packet_id"])
            with self.assertRaises(ArchiveConflictError):
                freeze_packet(packet, Path(tmp))


class EvaluationGateTests(unittest.TestCase):
    def setUp(self):
        frame = PacketTests().frame()
        self.packet = build_packet(frame, health(), [], state={})

    def valid_evaluation(self):
        return {
            "evaluation_schema_version": 2,
            "evaluation_id": "evaluation-1",
            "frame_id": self.packet["basis_frame_id"],
            "system_version_id": self.packet["system_version_id"],
            "source_packet_ref": self.packet["packet_id"],
            "frame_time": self.packet["generated_at"],
            "health_status": "VALID",
            "decision_mode": "SIGNAL_ONLY",
            "environment": {
                "temperature": "ATTACK", "transition": "WARMER", "confidence": "HIGH",
                "evidence_refs": ["breadth:current"], "counter_evidence_refs": ["index:上证:chg"],
                "summary": "赚钱效应扩散但指数仍有反证",
            },
            "changes": [], "directions": [], "stock_candidates": [], "stock_decisions": [],
            "portfolio_context": {"status": "MISSING", "snapshot_ref": None},
            "hypotheses": [], "review_signals": [], "fact_highlights": [], "interpretation_note": "",
        }

    def test_valid_evaluation_passes(self):
        self.assertEqual(validate_evaluation(self.valid_evaluation(), self.packet), [])

    def test_identity_and_unknown_evidence_are_rejected(self):
        evaluation = self.valid_evaluation()
        evaluation["frame_id"] = "old-frame"
        evaluation["environment"]["evidence_refs"] = ["stock:missing:price"]
        errors = validate_evaluation(evaluation, self.packet)
        self.assertTrue(any("frame_id" in error for error in errors))
        self.assertTrue(any("unresolvable evidence_ref" in error for error in errors))

    def test_no_entry_cannot_participate_and_requires_open_hypothesis(self):
        evaluation = self.valid_evaluation()
        evaluation["directions"] = [{
            "direction_id": "白酒", "cycle_phase": "GROW", "structure": "UP", "sentiment": "NORMAL",
            "confidence": "HIGH", "tradability": "NO_ENTRY", "flat_stance": "PARTICIPATE",
            "holder_stance": "HOLD", "evidence_refs": ["breadth:current"],
            "counter_evidence_refs": [], "counter_evidence_note": "无同等级反证",
            "limitations": ["前排全封"],
        }]
        errors = validate_evaluation(evaluation, self.packet)
        self.assertTrue(any("NO_ENTRY" in error for error in errors))
        self.assertTrue(any("open hypothesis" in error for error in errors))

    def test_invalid_contract_freezes_semantic_output(self):
        packet = copy.deepcopy(self.packet)
        packet["evaluation_health"]["status"] = "INVALID"
        evaluation = self.valid_evaluation()
        evaluation["health_status"] = "INVALID"
        evaluation["environment"]["temperature"] = "DEFEND"
        evaluation["environment"]["confidence"] = "LOW"
        evaluation["directions"] = [{"direction_id": "白酒"}]
        evaluation["hypotheses"] = [{"hypothesis_id": "h1"}]
        errors = validate_evaluation(evaluation, packet)
        self.assertTrue(any("UNKNOWN" in error for error in errors))
        self.assertTrue(any("directions must be empty" in error for error in errors))
        self.assertTrue(any("hypotheses must be empty" in error for error in errors))

    def test_hypothesis_predicate_must_use_supported_resolvable_metric(self):
        evaluation = self.valid_evaluation()
        evaluation["hypotheses"] = [{
            "hypothesis_id": "h1", "direction_id": "白酒", "claim_type": "CONTINUATION",
            "claim": "资金延续", "created_at": self.packet["generated_at"],
            "baseline_ref": "breadth:current",
            "predicate": {"metric_ref": "sector:missing:flow", "operator": "MADE_UP"},
            "deadline": {"type": "TRADING_MINUTES", "value": 6},
            "display_condition": "资金继续增强", "status": "OPEN",
        }]
        errors = validate_evaluation(evaluation, self.packet)
        self.assertTrue(any("unsupported operator" in error for error in errors))
        self.assertTrue(any("unresolvable evidence_ref" in error for error in errors))

    def test_watch_direction_requires_a_reviewable_no_action_signal(self):
        evaluation = self.valid_evaluation()
        direction = {
            "direction_id": "白酒", "cycle_phase": "GROW", "structure": "UP", "sentiment": "NORMAL",
            "confidence": "HIGH", "tradability": "LIMITED", "flat_stance": "WATCH",
            "holder_stance": "HOLD", "evidence_refs": ["breadth:current"],
            "counter_evidence_note": "指数未确认", "limitations": ["尚未满足开仓条件"],
        }
        evaluation["directions"] = [direction]
        errors = validate_evaluation(evaluation, self.packet)
        self.assertTrue(any("NO_ACTION review signal" in error for error in errors))
        evaluation["review_signals"] = [{
            "signal_id": "no-action-1", "signal_kind": "NO_ACTION", "direction_id": "白酒",
            "effective_at": self.packet["generated_at"], "source_frame_id": self.packet["basis_frame_id"],
            "summary": "等待宽度继续改善", "deadline": {"type": "TRADING_MINUTES", "value": 15},
            "confirmation_predicate": {"metric_ref": "breadth:current", "operator": "GT_VALUE", "value": 0.55},
            "invalidation_predicate": {"metric_ref": "breadth:current", "operator": "LT_VALUE", "value": 0.40},
        }]
        self.assertEqual(validate_evaluation(evaluation, self.packet), [])

    def test_entry_ready_proposal_requires_latest_frame_commit_inputs(self):
        evaluation = self.valid_evaluation()
        evaluation["stock_decisions"] = [{"action": "ENTRY_READY", "code": "600000"}]
        errors = validate_evaluation(evaluation, self.packet)
        self.assertTrue(any("missing proposal field action_proposal_id" in error for error in errors))
        self.assertTrue(any("missing proposal field commit_guard" in error for error in errors))
        self.assertTrue(any("missing proposal field signal_risk_policy_ref" in error for error in errors))

    def test_v3_main_intent_contract_accepts_compact_intent_output(self):
        evaluation = {
            "evaluation_schema_version": 3,
            "evaluation_id": "evaluation-intent-1",
            "frame_id": self.packet["basis_frame_id"],
            "system_version_id": self.packet["system_version_id"],
            "source_packet_ref": self.packet["packet_id"],
            "frame_time": self.packet["generated_at"],
            "health_status": "VALID",
            "decision_mode": "SIGNAL_ONLY",
            "environment": {
                "temperature": "NEUTRAL", "confidence": "MEDIUM", "baseline_relation": "UNAVAILABLE",
                "summary": "盘中结构未明显偏离基线", "evidence_refs": ["breadth:current"],
                "counter_evidence_refs": ["index:上证:chg"],
            },
            "changes": [], "sector_states": [], "stock_decisions": [],
            "stock_intents": [{
                "code": "600000", "name": "股票", "intent": "ACCUMULATION", "change": "NEW",
                "first_detected_at": self.packet["generated_at"], "stage": "EARLY",
                "price_realization": "EARLY", "confidence": "MEDIUM", "summary": "多源资金线索初现",
                "evidence_refs": ["stock:600000:return_interval_pct"],
                "counter_evidence_note": "尚缺更长持续轨迹", "next_observation": "观察后续承接",
                "invalidation": "资金线索消失且价格回落",
            }],
        }
        self.assertEqual(validate_evaluation(evaluation, self.packet), [])

    def test_v4_requires_action_context_and_accepts_bounded_hypothesis(self):
        evaluation = {
            "evaluation_schema_version": 4, "evaluation_id": "evaluation-intent-4",
            "frame_id": self.packet["basis_frame_id"], "system_version_id": self.packet["system_version_id"],
            "source_packet_ref": self.packet["packet_id"], "frame_time": self.packet["generated_at"],
            "health_status": "VALID", "decision_mode": "SIGNAL_ONLY",
            "environment": {"temperature": "NEUTRAL", "confidence": "MEDIUM", "baseline_relation": "UNAVAILABLE",
                            "summary": "环境中性", "evidence_refs": ["breadth:current"], "counter_evidence_refs": ["index:上证:chg"]},
            "changes": [], "sector_states": [], "stock_decisions": [],
            "stock_intents": [{
                "code": "600000", "name": "股票", "intent": "UNKNOWN", "change": "WEAKENING",
                "first_detected_at": self.packet["generated_at"], "stage": "OVEREXTENDED", "price_realization": "FULL",
                "confidence": "MEDIUM", "summary": "高位资金证据冲突", "evidence_refs": ["stock:600000:return_interval_pct"],
                "counter_evidence_note": "板块仍有承接", "next_observation": "观察卖压", "invalidation": "主动买入恢复",
                "price_behavior": "PULL_UP", "environment_relation": "COUNTER_TREND_HOLDING_HIGH",
                "time_horizon": "INTRADAY_SHORT", "entry_stance": "AVOID", "holder_stance": "HOLD_TIGHT",
                "action_window": "当日余下时段",
                "leading_hypothesis": {"pattern": "疑似拉高出货", "status": "STRENGTHENING", "summary": "高位卖压增加",
                                       "confirmation": "资金继续流出", "invalidation": "承接恢复", "deadline": "下一次3分钟复核"},
            }],
        }
        self.assertEqual(validate_evaluation(evaluation, self.packet), [])
        evaluation["stock_intents"][0]["entry_stance"] = "BUY_NOW"
        self.assertTrue(any("BUY_NOW" in error for error in validate_evaluation(evaluation, self.packet)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
