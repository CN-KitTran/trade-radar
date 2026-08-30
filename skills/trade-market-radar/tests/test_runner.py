#!/usr/bin/env python3
import copy
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_runner import (  # noqa: E402
    RadarRunner,
    RunLock,
    RunnerAlreadyActive,
    load_archived_evaluation_packet,
    rebuild_day_html,
    load_checkpoint,
    run_schedule,
    schedule_for_day,
)
from radar_storage import atomic_write_json, read_verified_gzip_json, read_verified_json  # noqa: E402
from radar_budget import BudgetLedger  # noqa: E402


SH = ZoneInfo("Asia/Shanghai")
SCHEDULED = datetime(2026, 8, 20, 10, 3, tzinfo=SH)


def snapshot():
    return {
        "schema_version": "1.4", "data_type": "market_snapshot", "code": "*",
        "ts": "2026-08-20T10:03:02+08:00", "source": "tdx",
        "payload": {
            "frame_id": "gateway-frame", "capture_started_at": "2026-08-20T10:03:00+08:00",
            "capture_completed_at": "2026-08-20T10:03:02+08:00", "capture_span_ms": 2000,
            "expected_count": 2, "returned_count": 2, "valid_price_count": 2, "missing_codes": [],
            "rows": [
                {"code": "600519", "name": "贵州茅台", "price": 10.5, "pre_close": 10.0,
                 "open": 10.0, "high": 10.5, "low": 9.9, "volume_hand": 1000, "amount_yi": 2.0,
                 "bid1_price": 10.49, "bid1_vol_hand": 100,
                 "bid2_price": 10.48, "bid2_vol_hand": 80,
                 "bid3_price": 10.47, "bid3_vol_hand": 70,
                 "bid4_price": 10.46, "bid4_vol_hand": 60,
                 "bid5_price": 10.45, "bid5_vol_hand": 50,
                 "ask1_price": 10.5, "ask1_vol_hand": 120,
                 "ask2_price": 10.51, "ask2_vol_hand": 90,
                 "ask3_price": 10.52, "ask3_vol_hand": 80,
                 "ask4_price": 10.53, "ask4_vol_hand": 70,
                 "ask5_price": 10.54, "ask5_vol_hand": 60},
                {"code": "000001", "name": "平安银行", "price": 9.8, "pre_close": 10.0,
                 "open": 10.0, "high": 10.0, "low": 9.8, "volume_hand": 900, "amount_yi": 1.0,
                 "bid1_price": 9.79, "bid1_vol_hand": 80, "ask1_price": 9.8, "ask1_vol_hand": 90},
            ],
        },
        "meta": {"snapshot_consistency": "COHERENT", "coverage_ratio": 1.0,
                 "degraded": False, "fetch_errors": []},
    }


def acquisition():
    observed = "2026-08-20T10:03:02+08:00"
    domains = {name: {"observed_at": observed, "available": True, "semantic_trusted": True}
               for name in ("indices", "breadth", "direction", "flow", "limit_up", "dark_pool", "background")}
    return {
        "market_snapshot": snapshot(),
        "universe": {
            "schema_version": "1.4", "data_type": "universe", "source": "tdx",
            "payload": {"security_master_version": "security-master-test", "items": [
                {"code": "600519", "name": "贵州茅台"},
                {"code": "000001", "name": "平安银行"},
            ]},
        },
        "board_raw": {
            "frame": "board-facts", "fetch_errors": [],
            "query_budget_increment": {
                "normal": {
                    "logical_queries": 10, "successful_queries": 9,
                    "failed_queries": 1, "provider_attempts": 11,
                },
                "dark_pool": {
                    "logical_queries": 2, "successful_queries": 2,
                    "failed_queries": 0, "provider_attempts": 2,
                },
            },
        },
        "domain_observations": domains,
        "market_context": {"index": {"上证": 0.3}},
        "changed_directions": [],
        "deep_stock_objects": [],
        "evidence": {"breadth:current": 0.5, "index:上证:chg": 0.3},
    }


def auction_acquisition():
    observed = "2026-08-20T09:20:00+08:00"
    domains = {name: {"observed_at": observed, "available": False, "semantic_trusted": False}
               for name in ("indices", "breadth", "direction", "flow", "limit_up", "dark_pool", "background")}
    return {
        "market_snapshot": {
            "schema_version": "1.4", "data_type": "market_snapshot", "code": "*",
            "ts": observed, "source": "auction-light",
            "payload": {
                "frame_id": "auction-frame", "capture_started_at": observed,
                "capture_completed_at": observed, "capture_span_ms": 0,
                "expected_count": 2, "returned_count": 0, "valid_price_count": 0,
                "missing_codes": [], "rows": [],
            },
            "meta": {"snapshot_consistency": "UNTRUSTED", "coverage_ratio": 0.0,
                     "degraded": True, "fetch_errors": ["AUCTION_LIGHT_NO_FULL_MARKET_SNAPSHOT"]},
        },
        "universe": {
            "schema_version": "1.4", "data_type": "universe", "source": "tdx",
            "payload": {"security_master_version": "security-master-test", "items": [
                {"code": "600519", "name": "贵州茅台"},
                {"code": "000001", "name": "平安银行"},
            ]},
        },
        "board_raw": {
            "capture_profile": "AUCTION_LIGHT",
            "auction": {"leaders": [{"code": "600001", "name": "竞价股"}], "limit_candidates": []},
            "query_budget_increment": {
                "normal": {
                    "logical_queries": 2, "successful_queries": 2,
                    "failed_queries": 0, "provider_attempts": 2,
                },
                "dark_pool": {
                    "logical_queries": 0, "successful_queries": 0,
                    "failed_queries": 0, "provider_attempts": 0,
                },
            },
        },
        "domain_observations": domains,
        "market_context": {"auction": {"leaders": [{"code": "600001"}]}},
        "changed_directions": [], "deep_stock_objects": [], "evidence": {},
        "capture_profile": "AUCTION_LIGHT",
    }


def valid_evaluation(packet):
    return {
        "evaluation_schema_version": 2, "evaluation_id": "evaluation-test-1",
        "frame_id": packet["basis_frame_id"], "system_version_id": packet["system_version_id"],
        "source_packet_ref": packet["packet_id"], "frame_time": packet["generated_at"],
        "health_status": packet["evaluation_health"]["status"], "decision_mode": "SIGNAL_ONLY",
        "environment": {"temperature": "ATTACK", "transition": "WARMER", "confidence": "HIGH",
                        "evidence_refs": ["breadth:current"], "counter_evidence_refs": ["index:上证:chg"],
                        "summary": "宽度稳定，指数存在反证"},
        "changes": [], "directions": [], "stock_candidates": [], "stock_decisions": [],
        "portfolio_context": {"status": "MISSING", "snapshot_ref": None},
        "hypotheses": [], "review_signals": [], "fact_highlights": [], "interpretation_note": "",
    }


class RunnerFrameTests(unittest.TestCase):
    def runner(self, root, evaluator):
        return RadarRunner(
            day_dir=Path(root),
            system_version={"system_version_id": "system-v2", "system_version_ref": "system-versions/system-v2.json"},
            acquire=lambda scheduled_at, frame_id: acquisition(),
            evaluator=evaluator,
        )

    def test_model_failure_keeps_persisted_columnar_facts_and_packet(self):
        def broken(_packet):
            raise TimeoutError("model timeout")

        with tempfile.TemporaryDirectory() as tmp:
            result = self.runner(tmp, broken).run_frame(SCHEDULED, sequence=1)
            self.assertEqual(result["status"], "LLM_EVALUATION_FAILED")
            snapshot_files = list((Path(tmp) / "stock-snapshots").glob("*.json.gz"))
            compact_files = list((Path(tmp) / "compact").glob("*.json"))
            packet_files = list((Path(tmp) / "packets").glob("*.json"))
            failure_files = list((Path(tmp) / "failures").glob("*.json"))
            board_files = list((Path(tmp) / "raw").glob("*-board.json"))
            feature_files = list((Path(tmp) / "event-features").glob("*.json.gz"))
            universe_files = list((Path(tmp) / "universe").glob("*.json"))
            self.assertEqual(
                [len(snapshot_files), len(compact_files), len(packet_files), len(failure_files),
                 len(board_files), len(feature_files), len(universe_files)],
                [1, 1, 1, 1, 1, 1, 1],
            )
            columns = read_verified_gzip_json(snapshot_files[0])["columns"]
            self.assertEqual(columns["code"], ["600519", "000001"])
            self.assertEqual(columns["bid5_price"], [10.45, None])
            self.assertEqual(columns["ask5_vol_hand"], [60, None])
            self.assertNotIn("name", columns)
            compact = read_verified_json(compact_files[0])
            self.assertEqual(compact["evaluation_health"]["status"], "VALID")
            self.assertNotIn("stocks", compact["stock_features"])
            self.assertEqual(compact["stock_features"]["stock_count"], 2)
            feature_columns = read_verified_gzip_json(feature_files[0])["columns"]
            self.assertEqual(set(feature_columns), {"code", "amount_delta_yi"})
            self.assertEqual(read_verified_json(board_files[0])["frame"], "board-facts")

    def test_budget_increment_is_persisted_once_and_returned_with_frequency_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = RadarRunner(
                day_dir=root,
                system_version={
                    "system_version_id": "system-v2",
                    "system_version_ref": "system-versions/system-v2.json",
                },
                acquire=lambda scheduled_at, frame_id: acquisition(),
                frequency_mode="high",
            )
            result = runner.capture_frame(SCHEDULED, sequence=1)

            self.assertEqual(result["frequency_mode"], "high")
            self.assertEqual(result["query_budget"]["normal"]["logical_queries"], 10)
            self.assertEqual(result["query_budget"]["normal"]["provider_attempts"], 11)
            self.assertEqual(result["query_budget"]["dark_pool"]["logical_queries"], 2)
            compact = read_verified_json(
                root / result["checkpoint"]["compact_ref"]
            )
            checkpoint = load_checkpoint(root)
            self.assertEqual(compact["query_budget"], result["query_budget"])
            self.assertEqual(checkpoint["query_budget"], result["query_budget"])

            duplicate = BudgetLedger(root).record(
                result["frame_id"], acquisition()["board_raw"]["query_budget_increment"]
            )
            self.assertEqual(duplicate["normal"]["logical_queries"], 10)
            self.assertEqual(duplicate["dark_pool"]["logical_queries"], 2)

    def test_capture_queues_evaluation_and_renders_coverage_without_waiting_for_llm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "view" / "radar.html"
            runner = RadarRunner(
                day_dir=root,
                system_version={"system_version_id": "system-v2", "system_version_ref": "system-versions/system-v2.json"},
                acquire=lambda scheduled_at, frame_id: acquisition(), evaluator=None, render_output=output,
            )
            result = runner.run_frame(SCHEDULED, sequence=1)
            queue = result["evaluation_queue"]
            self.assertEqual(result["status"], "PACKET_READY")
            self.assertEqual(queue["status"], "ENQUEUED")
            self.assertEqual(queue["current"]["latest_frame_id"], result["frame_id"])
            self.assertIn("评估覆盖", output.read_text(encoding="utf-8"))
            self.assertIn("待评估", output.read_text(encoding="utf-8"))

    def test_auction_light_frame_never_invokes_evaluator_or_uses_l2(self):
        calls = []
        at = datetime(2026, 8, 20, 9, 20, tzinfo=SH)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = RadarRunner(
                day_dir=root,
                system_version={"system_version_id": "system-v2", "system_version_ref": "system-versions/system-v2.json"},
                acquire=lambda scheduled_at, frame_id: auction_acquisition(),
                evaluator=lambda packet: calls.append(packet) or valid_evaluation(packet),
            )
            result = runner.run_frame(at, sequence=1)
            checkpoint = load_checkpoint(root)
        self.assertEqual(result["status"], "PACKET_READY")
        self.assertEqual(result["capture_profile"], "AUCTION_LIGHT")
        self.assertEqual(result["evaluation_queue"]["status"], "SKIPPED_AUCTION")
        self.assertEqual(calls, [])
        self.assertEqual(result["query_budget"]["normal"]["logical_queries"], 2)
        self.assertEqual(result["query_budget"]["dark_pool"]["logical_queries"], 0)
        self.assertEqual(checkpoint["evaluation_health"]["status"], "INVALID")

    def test_valid_evaluation_is_committed_but_invalid_output_is_only_audited(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = self.runner(tmp, valid_evaluation).run_frame(SCHEDULED, sequence=1)
            self.assertEqual(good["status"], "EVALUATION_COMMITTED")
            self.assertEqual(len(list((Path(tmp) / "eval").glob("*.json"))), 1)
            timing = read_verified_json(Path(tmp) / "evaluation-timing" / "evaluation-test-1.json")
            self.assertEqual(timing["status"], "EVALUATION_COMMITTED")
            self.assertIsNotNone(timing["evaluator_latency_ms"])
            self.assertIsNotNone(timing["end_to_end_latency_ms"])
            self.assertEqual(len(list((Path(tmp) / "intent-state" / "history").glob("*.json"))), 1)
        with tempfile.TemporaryDirectory() as tmp:
            def invalid(packet):
                result = valid_evaluation(packet)
                result["frame_id"] = "stale-frame"
                return result
            bad = self.runner(tmp, invalid).run_frame(SCHEDULED, sequence=1)
            self.assertEqual(bad["status"], "EVALUATION_REJECTED")
            self.assertEqual(len(list((Path(tmp) / "eval").glob("*.json"))), 0)
            self.assertEqual(len(list((Path(tmp) / "eval-rejected").glob("*.json"))), 1)

    def test_coalesced_frame_does_not_start_a_second_evaluator(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            runner = self.runner(tmp, lambda packet: calls.append(packet["packet_id"]) or valid_evaluation(packet))
            first = runner.run_frame(SCHEDULED, sequence=1)
            def one_minute_later(_scheduled_at, _frame_id):
                value = copy.deepcopy(acquisition())
                payload = value["market_snapshot"]["payload"]
                payload["capture_started_at"] = "2026-08-20T10:04:00+08:00"
                payload["capture_completed_at"] = "2026-08-20T10:04:02+08:00"
                value["domain_observations"] = {
                    name: {**item, "observed_at": "2026-08-20T10:04:02+08:00"}
                    for name, item in value["domain_observations"].items()
                }
                return value
            runner.acquire = one_minute_later
            # One minute later is still not due for the three-minute review.
            # It must remain a
            # fact capture, rather than running the evaluator again.
            second = runner.run_frame(SCHEDULED, sequence=2)
        self.assertEqual(first["status"], "EVALUATION_COMMITTED")
        self.assertEqual(second["status"], "PACKET_READY")
        self.assertEqual(second["evaluation_queue"]["status"], "NOT_DUE")
        self.assertEqual(len(calls), 1)

    def test_no_action_review_signal_is_persisted_with_committed_evaluation(self):
        def watch(packet):
            result = valid_evaluation(packet)
            result["directions"] = [{
                "direction_id": "测试方向", "cycle_phase": "GROW", "structure": "UP", "sentiment": "NORMAL",
                "confidence": "HIGH", "tradability": "LIMITED", "flat_stance": "WATCH",
                "holder_stance": "HOLD", "evidence_refs": ["breadth:current"],
                "counter_evidence_note": "指数尚未确认", "limitations": ["等待确认"],
            }]
            result["review_signals"] = [{
                "signal_id": "no-action-test-1", "signal_kind": "NO_ACTION", "direction_id": "测试方向",
                "effective_at": packet["generated_at"], "source_frame_id": packet["basis_frame_id"],
                "summary": "等待宽度确认", "deadline": {"type": "TRADING_MINUTES", "value": 15},
                "confirmation_predicate": {"metric_ref": "breadth:current", "operator": "GT_VALUE", "value": 0.55},
                "invalidation_predicate": {"metric_ref": "breadth:current", "operator": "LT_VALUE", "value": 0.40},
            }]
            return result

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            result = self.runner(root, watch).run_frame(SCHEDULED, sequence=1)
            signal = read_verified_json(root / "signals" / "no-action-test-1.json")
            self.assertEqual(result["status"], "EVALUATION_COMMITTED")
            self.assertEqual(signal["status"], "OPEN")
            self.assertEqual(signal["source_evaluation_id"], "evaluation-test-1")

    def test_evaluation_commit_rebuilds_html_without_rendering_action_proposal(self):
        def proposed(packet):
            result = valid_evaluation(packet)
            result["stock_decisions"] = [{
                "action_proposal_id": "proposal-1", "code": "600519",
                "action": "ENTRY_WATCH", "summary": "模型提案不可直接显示",
                "basis_frame_id": packet["basis_frame_id"],
                "evaluation_ready_at": packet["generated_at"],
                "thesis_id": "thesis-1", "perspective": "FLAT", "position_scope": "FLAT",
                "expires_at": "2026-08-20T10:18:02+08:00",
            }]
            return result

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "view" / "radar.html"
            runner = RadarRunner(
                day_dir=root,
                system_version={"system_version_id": "system-v2", "system_version_ref": "system-versions/system-v2.json"},
                acquire=lambda scheduled_at, frame_id: acquisition(),
                evaluator=proposed,
                render_output=output,
            )
            result = runner.run_frame(SCHEDULED, sequence=1)
            first = output.read_text(encoding="utf-8")
            atomic_write_json(root / "decisions" / "decision-1.json", {
                "decision_id": "decision-1", "action_proposal_id": "proposal-1",
                "basis_frame_id": result["frame_id"], "code": "600519",
                "action": "ENTRY_WATCH", "summary": "提交门已通过",
            })
            rebuild_day_html(root, output)
            second = output.read_text(encoding="utf-8")
        self.assertNotIn("模型提案不可直接显示", first)
        self.assertNotIn("开仓观察", first)
        self.assertIn("低频（3 分钟）", first)
        self.assertIn("普通池", first)
        self.assertIn("L2 暗盘池", first)
        self.assertIn("提交门已通过", second)

    def test_fixed_schedule_capture_never_waits_for_evaluator(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = self.runner(tmp, lambda _packet: self.fail("schedule must not invoke evaluator"))
            results = run_schedule(
                runner,
                [SCHEDULED],
                now_fn=lambda: SCHEDULED,
                sleep_fn=lambda _seconds: self.fail("already-due frame must not sleep"),
            )
        self.assertEqual(results[0]["status"], "PACKET_READY")

    def test_security_master_must_match_active_system_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = RadarRunner(
                day_dir=Path(tmp),
                system_version={
                    "system_version_id": "system-v2",
                    "system_version_ref": "system-versions/system-v2.json",
                    "components": {"security_master_version": "different-master"},
                },
                acquire=lambda scheduled_at, frame_id: acquisition(), evaluator=None,
            )
            with self.assertRaisesRegex(ValueError, "security master"):
                runner.capture_frame(SCHEDULED, sequence=1)
            self.assertEqual(list((Path(tmp) / "stock-snapshots").glob("*.json.gz")), [])

    def test_untrusted_partial_stock_snapshot_cannot_be_upgraded_by_runner(self):
        value = acquisition()
        value["market_snapshot"]["meta"]["snapshot_consistency"] = "UNTRUSTED"
        value["market_snapshot"]["payload"]["expected_count"] = 2
        value["market_snapshot"]["payload"]["valid_price_count"] = 1
        value["market_snapshot"]["payload"]["rows"] = value["market_snapshot"]["payload"]["rows"][:1]
        value["domain_observations"]["stock"] = {
            "observed_at": "2026-08-20T10:03:02+08:00",
            "available": True,
            "semantic_trusted": False,
        }
        with tempfile.TemporaryDirectory() as tmp:
            runner = RadarRunner(
                day_dir=Path(tmp),
                system_version={"system_version_id": "system-v2", "system_version_ref": "system-versions/system-v2.json"},
                acquire=lambda scheduled_at, frame_id: value, evaluator=None,
            )
            result = runner.capture_frame(SCHEDULED, sequence=1)
        health = result["checkpoint"]["evaluation_health"]
        self.assertEqual(health["capabilities"]["stock"]["status"], "UNTRUSTED")
        self.assertFalse(health["action_authorization"]["can_publish_entry_ready"])

    def test_evaluation_packet_loader_rejects_external_or_forged_packet(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archived = {"packet_id": "packet-1", "basis_frame_id": "frame-1"}
            atomic_write_json(root / "packets" / "packet-1.json", archived)
            forged_path = root / "forged.json"
            atomic_write_json(forged_path, {"packet_id": "packet-1", "basis_frame_id": "forged"})
            evaluation = {"source_packet_ref": "packet-1"}
            with self.assertRaisesRegex(ValueError, "supplied packet differs"):
                load_archived_evaluation_packet(root, evaluation, supplied_path=forged_path)
            self.assertEqual(
                load_archived_evaluation_packet(root, evaluation)["basis_frame_id"], "frame-1"
            )

    def test_capture_overlap_is_skipped_without_starting_second_source_call(self):
        calls = []
        runner = self.runner(tempfile.mkdtemp(), None)
        runner.acquire = lambda scheduled_at, frame_id: calls.append(frame_id) or acquisition()
        runner._capture_lock.acquire()
        try:
            result = runner.capture_frame(SCHEDULED, sequence=2)
        finally:
            runner._capture_lock.release()
        self.assertEqual(result["status"], "FRAME_SKIPPED_OVERLAP")
        self.assertEqual(calls, [])

    def test_plain_price_move_is_not_promoted_without_cross_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.runner(tmp, None).run_frame(SCHEDULED, sequence=1)
            packet = read_verified_json(Path(result["packet_path"]))
            self.assertNotIn("600519", {item["code"] for item in packet["deep_stock_objects"]})
            self.assertLessEqual(len(packet["deep_stock_objects"]), 6)

    def test_cross_frame_turnover_changes_do_not_fabricate_flow_reversal(self):
        captured = [
            (datetime(2026, 8, 20, 10, 1, tzinfo=SH), 3.0),
            (datetime(2026, 8, 20, 10, 2, tzinfo=SH), 2.0),
            (datetime(2026, 8, 20, 10, 3, tzinfo=SH), 4.0),
        ]

        def acquire(at, _frame_id):
            value = acquisition()
            completed = (at.replace(second=2)).isoformat()
            value["market_snapshot"]["payload"]["capture_started_at"] = at.isoformat()
            value["market_snapshot"]["payload"]["capture_completed_at"] = completed
            value["market_snapshot"]["payload"]["rows"][0]["amount_yi"] = dict(captured)[at]
            if at.minute == 3:
                value["market_snapshot"]["payload"]["rows"][0]["price"] = 11.0
                value["market_snapshot"]["payload"]["rows"][0]["high"] = 11.0
            for observation in value["domain_observations"].values():
                observation["observed_at"] = completed
            return value

        with tempfile.TemporaryDirectory() as tmp:
            runner = RadarRunner(
                day_dir=Path(tmp),
                system_version={"system_version_id": "system-v2", "system_version_ref": "system-versions/system-v2.json"},
                acquire=acquire,
                evaluator=None,
            )
            for sequence, (at, _amount) in enumerate(captured, start=1):
                result = runner.run_frame(at, sequence)
            packet = read_verified_json(Path(result["packet_path"]))
        self.assertNotIn("FLOW_SIGN_REVERSAL", {item["event_type"] for item in packet["event_digest"]})


class LockAndScheduleTests(unittest.TestCase):
    def test_process_lock_rejects_second_live_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = RunLock(Path(tmp) / "runner.lock")
            second = RunLock(Path(tmp) / "runner.lock")
            first.acquire()
            try:
                with self.assertRaises(RunnerAlreadyActive):
                    second.acquire()
            finally:
                first.release()

    def test_low_schedule_is_default_and_runs_every_three_minutes(self):
        schedule = schedule_for_day(date(2026, 8, 20), SH)
        hhmmss = [item.strftime("%H:%M:%S") for item in schedule]
        self.assertEqual(len(schedule), 83)
        self.assertEqual(hhmmss[0], "09:20:00")
        self.assertEqual(hhmmss[1], "09:25:00")
        self.assertEqual(hhmmss[2], "09:30:00")
        self.assertEqual(hhmmss[-1], "15:00:00")
        self.assertNotIn("09:30:30", hhmmss)
        morning = [item for item in schedule if "09:30:00" <= item.strftime("%H:%M:%S") < "11:30:00"]
        afternoon = [item for item in schedule if "13:00:00" <= item.strftime("%H:%M:%S") < "15:00:00"]
        self.assertTrue(all((b - a).total_seconds() == 180 for a, b in zip(morning, morning[1:])))
        self.assertTrue(all((b - a).total_seconds() == 180 for a, b in zip(afternoon, afternoon[1:])))
        self.assertFalse(any("11:30:00" <= value < "13:00:00" for value in hhmmss))
        self.assertEqual(schedule, sorted(set(schedule)))

    def test_high_schedule_retains_v2_boundaries(self):
        schedule = schedule_for_day(date(2026, 8, 20), SH, frequency_mode="high")
        hhmmss = {item.strftime("%H:%M:%S") for item in schedule}
        self.assertEqual(len(schedule), 333)
        self.assertIn("09:20:00", hhmmss)
        self.assertIn("09:25:00", hhmmss)
        self.assertIn("09:30:00", hhmmss)
        self.assertIn("09:30:30", hhmmss)
        self.assertIn("13:00:00", hhmmss)
        self.assertIn("14:57:00", hhmmss)
        self.assertIn("14:59:30", hhmmss)
        self.assertIn("15:00:00", hhmmss)
        self.assertFalse(any("11:30:00" <= value < "13:00:00" for value in hhmmss))
        self.assertEqual(schedule, sorted(set(schedule)))

    def test_unknown_frequency_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "frequency mode"):
            schedule_for_day(date(2026, 8, 20), SH, frequency_mode="turbo")

    def test_resume_uses_verified_checkpoint_and_ignores_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = RadarRunner(
                day_dir=root,
                system_version={"system_version_id": "system-v2", "system_version_ref": "system-versions/system-v2.json"},
                acquire=lambda scheduled_at, frame_id: acquisition(), evaluator=None,
            )
            result = runner.run_frame(SCHEDULED, sequence=1)
            self.assertEqual(result["status"], "PACKET_READY")
            (root / "checkpoint" / "current.json.partial").write_text("corrupt", encoding="utf-8")
            checkpoint = load_checkpoint(root)
            self.assertEqual(checkpoint["frame_id"], result["frame_id"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
