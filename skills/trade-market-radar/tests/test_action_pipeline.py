#!/usr/bin/env python3
import copy
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_action_commit import commit_proposal, load_current_packet, persist_commit  # noqa: E402
from radar_notify import record_visible_delivery, reauthorize_delivery  # noqa: E402
from radar_portfolio import normalize_portfolio  # noqa: E402
from radar_thesis import evaluate_predicate, validate_thesis  # noqa: E402
from radar_storage import atomic_write_json, read_verified_json  # noqa: E402


SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 8, 20, 10, 6, tzinfo=SH)


def authorization(valid=True, locked=False):
    return {
        "decision_mode": "SIGNAL_ONLY" if not locked else "PORTFOLIO_AWARE",
        "can_publish_entry_watch": True,
        "can_publish_entry_ready": valid,
        "can_publish_hold": valid,
        "can_publish_reduce": valid,
        "can_publish_exit": valid,
        "can_publish_locked_risk": locked,
    }


def packet(frame_id, when=NOW, *, valid=True, clearance="CLEARED", tradable=True):
    code = "600519"
    evidence = {
        f"stock:{code}:entry_trigger": True,
        f"stock:{code}:entry_clearance": clearance,
        f"stock:{code}:tradable": tradable,
        f"stock:{code}:relative_strength": 1.2,
        "direction:白酒:absorption_state": "REPAIRED",
        f"stock:{code}:retest_status": "PASSED",
        f"stock:{code}:forward_edge": "POSITIVE",
        "direction:白酒:cycle_phase": "GROW",
    }
    return {
        "packet_id": f"packet-{frame_id}",
        "basis_frame_id": frame_id,
        "generated_at": when.isoformat(),
        "evaluation_health": {
            "status": "VALID" if valid else "DEGRADED",
            "phase": "MORNING_CONFIRMATION",
            "capabilities": {"stock": {"status": "FRESH"}, "direction": {"status": "FRESH"}},
        },
        "action_authorization": authorization(valid),
        "evidence": evidence,
        "risk_fact_flags": [],
        "intermediate_event_summary": {},
    }


def thesis():
    code = "600519"
    return {
        "thesis_id": "thesis-600519-01",
        "revision_of": None,
        "code": code,
        "name": "贵州茅台",
        "created_at": "2026-08-20T10:05:00+08:00",
        "status": "OPEN",
        "origin_event_ids": ["event-1"],
        "direction_id": "白酒",
        "direction_relation": "CORE",
        "role": "CORE",
        "horizon": {"type": "INTRADAY_TO_NEXT_DAY", "deadline": "2026-08-21T10:00:00+08:00"},
        "claim": "方向扩散和个股相对强势延续",
        "expected_path": "回踩复测后重新增强",
        "entry_trigger": {"all_of": [
            {"metric_ref": f"stock:{code}:entry_trigger", "operator": "IS_TRUE"},
            {"metric_ref": f"stock:{code}:tradable", "operator": "IS_TRUE"},
        ]},
        "invalidation": {"any_of": [
            {"metric_ref": "direction:白酒:absorption_state", "operator": "EQ", "value": "BROKEN"},
        ]},
        "evidence_refs": [f"stock:{code}:relative_strength", "direction:白酒:cycle_phase"],
        "counter_evidence_refs": ["direction:白酒:absorption_state"],
        "scenario_refs": ["白酒-PRIMARY", "白酒-TAIL"],
        "risk_envelope": {
            "expected_adverse_path": "短暂回踩但方向不得破坏",
            "acceptable_if_all": [{"metric_ref": f"stock:{code}:relative_strength", "operator": "GT_VALUE", "value": 0}],
            "exceeded_if_any": [{"metric_ref": "direction:白酒:absorption_state", "operator": "EQ", "value": "BROKEN"}],
            "max_unresolved_shock_trading_minutes": 6,
            "tail_scenario_ref": "白酒-TAIL",
        },
        "entry_clearance": {
            "extension": "HIGH", "fragility": "HIGH", "forward_edge": "POSITIVE",
            "clearance_mode": "POST_SHOCK_REPAIR", "shock_response_ref": "shock-1",
            "required_absorption_state": "REPAIRED",
            "retest_predicate_refs": [f"stock:{code}:retest_status"], "status": "CLEARED",
        },
        "t1_worst_case": "午后方向破坏时当日无法退出并承受隔夜重定价",
        "baseline_snapshot_ref": "stock-frame-1",
    }


def proposal(basis="frame-1", action="ENTRY_READY"):
    return {
        "action_proposal_id": "proposal-1",
        "basis_frame_id": basis,
        "evaluation_ready_at": NOW.isoformat(),
        "proposed_action": action,
        "code": "600519",
        "perspective": "FLAT",
        "position_scope": "FLAT",
        "thesis_id": "thesis-600519-01",
        "signal_risk_policy_ref": "a-share-signal-baseline-v1",
        "commit_guard": {"all_of": [
            {"metric_ref": "stock:600519:entry_trigger", "operator": "IS_TRUE"},
            {"metric_ref": "stock:600519:entry_clearance", "operator": "EQ", "value": "CLEARED"},
        ]},
        "expires_at": (NOW + timedelta(minutes=15)).isoformat(),
    }


def risk_policy(active=True):
    return {
        "policy_ref": "a-share-signal-baseline-v1",
        "policy_type": "NON_PERSONAL_SIGNAL_BASELINE",
        "status": "ACTIVE" if active else "RETIRED",
    }


class PortfolioTests(unittest.TestCase):
    def test_t1_quantities_are_validated_and_staleness_is_explicit(self):
        raw = {
            "snapshot_id": "portfolio-1", "as_of": NOW.isoformat(), "mode": "FILE_WATCH", "status": "AVAILABLE",
            "positions": [{"code": "600519", "total_qty": 100, "sellable_qty": 60,
                           "locked_qty": 40, "today_buy_qty": 40, "avg_cost": 10.0}],
            "portfolio": {}, "risk_policy_ref": None,
        }
        fresh = normalize_portfolio(raw, NOW)
        stale = normalize_portfolio(raw, NOW + timedelta(minutes=3), ttl_seconds=60)
        self.assertEqual(fresh["status"], "FRESH")
        self.assertEqual(fresh["positions_by_code"]["600519"]["locked_qty"], 40)
        self.assertEqual(stale["status"], "STALE")
        broken = copy.deepcopy(raw)
        broken["positions"][0]["locked_qty"] = 30
        with self.assertRaisesRegex(ValueError, "total_qty"):
            normalize_portfolio(broken, NOW)


class ThesisTests(unittest.TestCase):
    def test_predicates_are_deterministic_and_high_fragility_requires_real_repair(self):
        latest = packet("frame-2")
        self.assertEqual(evaluate_predicate(
            {"metric_ref": "stock:600519:relative_strength", "operator": "GT_VALUE", "value": 0}, latest),
            "SATISFIED")
        self.assertEqual(validate_thesis(thesis(), latest), [])
        uncleared = thesis()
        uncleared["entry_clearance"]["clearance_mode"] = "NORMAL"
        errors = validate_thesis(uncleared, latest)
        self.assertTrue(any("POST_SHOCK_REPAIR" in error for error in errors))


class CommitTests(unittest.TestCase):
    def test_entry_ready_commits_only_against_latest_frame(self):
        result = commit_proposal(
            proposal(), packet("frame-1", NOW - timedelta(minutes=1)), packet("frame-2"),
            thesis(), authorization(), risk_policy(), now=NOW,
        )
        self.assertEqual(result["status"], "COMMITTED")
        self.assertEqual(result["decision"]["action"], "ENTRY_READY")
        self.assertEqual(result["decision"]["committed_against_frame_id"], "frame-2")
        self.assertEqual(result["decision"]["committed_against_packet_id"], "packet-frame-2")
        self.assertEqual(
            result["decision"]["action_authorization_ref"],
            "packet-frame-2#action_authorization",
        )
        self.assertEqual(result["decision"]["t1_risk"]["worst_case"], thesis()["t1_worst_case"])

    def test_latest_trigger_failure_rejects_old_proposal_as_stale(self):
        latest = packet("frame-2")
        latest["evidence"]["stock:600519:entry_trigger"] = False
        result = commit_proposal(proposal(), packet("frame-1"), latest, thesis(), authorization(), risk_policy(), now=NOW)
        self.assertEqual(result["status"], "REJECTED_STALE")
        self.assertIn("ENTRY_TRIGGER_NOT_SATISFIED", result["failed_gates"])

    def test_invalid_or_personal_risk_policy_cannot_publish_entry_ready(self):
        personal = dict(risk_policy(), policy_type="PERSONAL_PORTFOLIO")
        result = commit_proposal(proposal(), packet("frame-1"), packet("frame-2"), thesis(), authorization(), personal, now=NOW)
        self.assertEqual(result["status"], "DOWNGRADED")
        self.assertIn("SIGNAL_RISK_POLICY_INVALID", result["failed_gates"])
        self.assertEqual(result["decision"]["action"], "ENTRY_WATCH")

    def test_unresolved_critical_risk_fact_mechanically_downgrades(self):
        latest = packet("frame-2")
        latest["risk_fact_flags"] = [{
            "flag_id": "high-extension", "code": "600519", "severity": "CRITICAL",
            "evidence_refs": ["stock:600519:relative_strength"],
            "resolution_predicate_ref": "stock:600519:retest_status", "resolution_status": "UNRESOLVED",
        }]
        result = commit_proposal(proposal(), packet("frame-1"), latest, thesis(), authorization(), risk_policy(), now=NOW)
        self.assertEqual(result["status"], "DOWNGRADED")
        self.assertIn("CRITICAL_RISK_FACT_UNRESOLVED", result["failed_gates"])

    def test_t1_locked_position_cannot_commit_immediate_exit(self):
        exit_proposal = proposal(action="EXIT")
        exit_proposal.update(perspective="ACTUAL_HOLDER", position_scope="ALL", portfolio_snapshot_ref="portfolio-1")
        portfolio = {"snapshot_id": "portfolio-1", "status": "FRESH", "positions_by_code": {
            "600519": {"total_qty": 40, "sellable_qty": 0, "locked_qty": 40, "today_buy_qty": 40},
        }}
        auth = authorization(valid=True, locked=True)
        result = commit_proposal(exit_proposal, packet("frame-1"), packet("frame-2"), thesis(), auth,
                                 risk_policy(), now=NOW, portfolio=portfolio)
        self.assertEqual(result["status"], "DOWNGRADED")
        self.assertEqual(result["decision"]["action"], "LOCKED_RISK")
        self.assertEqual(result["decision"]["position_scope"], "LOCKED")

    def test_commit_persistence_is_audited_and_decision_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = persist_commit(
                tmp, proposal(), packet("frame-1"), packet("frame-2"), thesis(),
                authorization(), risk_policy(), now=NOW,
            )
            second = persist_commit(
                tmp, proposal(), packet("frame-1"), packet("frame-2"), thesis(),
                authorization(), risk_policy(), now=NOW + timedelta(seconds=1),
            )
            decision_files = list((Path(tmp) / "decisions").glob("*.json"))
            proposal_files = list((Path(tmp) / "proposals").glob("*.json"))
            thesis_files = list((Path(tmp) / "theses").glob("*.json"))
            audit_files = list((Path(tmp) / "action-audit").glob("*.json"))
            decision = read_verified_json(decision_files[0])
        self.assertEqual(first["decision"]["decision_id"], second["decision"]["decision_id"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(decision["evaluation_committed_at"], NOW.isoformat())
        self.assertEqual(
            [len(decision_files), len(proposal_files), len(thesis_files), len(audit_files)],
            [1, 1, 1, 2],
        )

    def test_cli_latest_packet_loader_rejects_caller_supplied_old_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            latest = packet("frame-2")
            atomic_write_json(root / "packets" / "packet-frame-2.json", latest)
            atomic_write_json(root / "checkpoint" / "current.json", {
                "frame_id": "frame-2", "packet_ref": "packets/packet-frame-2.json",
            })
            with self.assertRaisesRegex(ValueError, "latest packet mismatch"):
                load_current_packet(root, supplied=packet("frame-1"))
            self.assertEqual(load_current_packet(root)["basis_frame_id"], "frame-2")


class DeliveryTests(unittest.TestCase):
    def committed(self):
        return commit_proposal(
            proposal(), packet("frame-1", NOW - timedelta(minutes=1)), packet("frame-2"),
            thesis(), authorization(), risk_policy(), now=NOW,
        )["decision"]

    def test_expired_action_is_never_late_delivered(self):
        result = reauthorize_delivery(
            self.committed(), packet("frame-3", NOW + timedelta(minutes=16)),
            authorization(), NOW + timedelta(minutes=16), thesis=thesis(), risk_policy=risk_policy(),
        )
        self.assertEqual(result["status"], "SUPPRESSED_EXPIRED")

    def test_degraded_latest_frame_delivers_only_downgraded_watch(self):
        latest = packet("frame-3", valid=False)
        auth = authorization(valid=False)
        result = reauthorize_delivery(
            self.committed(), latest, auth, NOW + timedelta(minutes=1), thesis=thesis(), risk_policy=risk_policy(),
        )
        self.assertEqual(result["status"], "DOWNGRADED_DELIVERED")
        self.assertEqual(result["delivered_action"], "ENTRY_WATCH")

    def test_notification_ready_time_is_written_only_after_visible_receipt(self):
        authorized = reauthorize_delivery(
            self.committed(), packet("frame-3"), authorization(), NOW + timedelta(seconds=5),
            thesis=thesis(), risk_policy=risk_policy(),
        )
        self.assertNotIn("notification_ready_at", authorized)
        audit = {
            "delivery_check_id": "delivery-check-1",
            "decision_id": authorized["decision_id"],
            "result": authorized,
        }
        with tempfile.TemporaryDirectory() as tmp:
            receipt = record_visible_delivery(
                tmp, audit, visible_at=NOW + timedelta(seconds=7)
            )
            stored = read_verified_json(Path(tmp) / receipt["notification_ref"])
        self.assertEqual(stored["notification_ready_at"], (NOW + timedelta(seconds=7)).isoformat())


if __name__ == "__main__":
    unittest.main(verbosity=2)
