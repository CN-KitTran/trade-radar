#!/usr/bin/env python3
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_memory import (  # noqa: E402
    append_review_annotation,
    persist_evaluation_timing,
    persist_intent_state,
    persist_reviewable_intents,
)
from radar_queue import EvaluationQueue  # noqa: E402
from radar_storage import read_verified_json  # noqa: E402


class RadarMemoryTests(unittest.TestCase):
    def test_evaluator_claim_freezes_first_real_start_for_packet(self):
        packet = {
            "basis_frame_id": "frame-1", "packet_id": "packet-1",
            "generated_at": "2026-08-20T10:03:02+08:00",
            "evaluation_health": {"phase": "MORNING_CONFIRMATION"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            queue = EvaluationQueue(tmp)
            queue.enqueue(packet, [], packet_ref="packets/packet-1.json")
            first = queue.mark_started("packet-1", started_at="2026-08-20T10:03:04+08:00")
            second = queue.mark_started("packet-1", started_at="2026-08-20T10:03:20+08:00")
            claim = read_verified_json(Path(tmp) / "evaluation-queue" / "claims" / "packet-1.json")
            self.assertEqual(first["evaluator_started_at"], "2026-08-20T10:03:04+08:00")
            self.assertEqual(second["evaluator_started_at"], "2026-08-20T10:03:04+08:00")
            self.assertEqual(claim["evaluator_started_at"], "2026-08-20T10:03:04+08:00")

    def test_intent_state_keeps_latest_and_immutable_frame_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = {"frame_id": "frame-1", "market_history": [], "stock_histories": {}}
            current, history = persist_intent_state(tmp, state)
            self.assertEqual(read_verified_json(current), state)
            self.assertEqual(read_verified_json(history), state)

    def test_published_stock_intent_is_reviewable_and_user_feedback_is_append_only(self):
        evaluation = {
            "evaluation_id": "evaluation-1", "system_version_id": "system-1",
            "source_packet_ref": "packet-1", "frame_id": "frame-1",
            "frame_time": "2026-08-20T10:03:02+08:00",
            "stock_intents": [{
                "code": "600519", "name": "贵州茅台", "intent": "DISTRIBUTION",
                "change": "NEW", "stage": "OVEREXTENDED", "price_realization": "FULL",
                "confidence": "MEDIUM", "entry_stance": "AVOID", "holder_stance": "REDUCE",
                "time_horizon": "INTRADAY_SHORT", "summary": "疑似拉高出货",
                "evidence_refs": ["stock:600519:price"], "counter_evidence_refs": [],
                "counter_evidence_note": "板块仍有承接",
                "leading_hypothesis": {
                    "confirmation": "卖压继续增强", "invalidation": "承接恢复",
                    "deadline": "下一次3分钟复核",
                },
            }],
        }
        packet = {"evidence": {"stock:600519:price": 10.5}, "deep_stock_objects": []}
        with tempfile.TemporaryDirectory() as tmp:
            paths = persist_reviewable_intents(
                tmp, evaluation, packet, recorded_at="2026-08-20T10:03:40+08:00"
            )
            record = read_verified_json(paths[0])
            self.assertEqual(record["reference_price"], 10.5)
            self.assertEqual(record["review_status"], "PENDING")
            annotation_path = append_review_annotation(
                tmp, intent_record_id=record["intent_record_id"], label="过早",
                note="后续三帧未确认", created_at="2026-08-20T15:10:00+08:00",
            )
            rows = [json.loads(line) for line in annotation_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0]["intent_record_id"], record["intent_record_id"])
            self.assertEqual(rows[0]["label"], "过早")

    def test_evaluation_timing_keeps_market_basis_separate_from_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = persist_evaluation_timing(tmp, {
                "evaluation_id": "evaluation-1", "frame_id": "frame-1",
                "basis_frame_time": "2026-08-20T10:03:02+08:00",
                "runtime_enqueued_at": "2026-08-20T10:03:03+08:00",
                "evaluator_started_at": "2026-08-20T10:03:04+08:00",
                "evaluator_completed_at": "2026-08-20T10:03:34+08:00",
                "committed_at": "2026-08-20T10:03:36+08:00",
            })
            timing = read_verified_json(path)
            self.assertEqual(timing["evaluator_latency_ms"], 30000)
            self.assertEqual(timing["end_to_end_latency_ms"], 33000)
            self.assertEqual(timing["basis_frame_time"], "2026-08-20T10:03:02+08:00")


if __name__ == "__main__":
    unittest.main(verbosity=2)
