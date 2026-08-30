#!/usr/bin/env python3
import copy
import random
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_outcome_sentinel import match_sentinels  # noqa: E402
from radar_replay import assert_no_lookahead, build_replay_manifest, compare_versions  # noqa: E402
from radar_review import (  # noqa: E402
    build_blind_review_packet,
    evaluate_black_swan_candidate,
    freeze_process_review,
    settle_signal_path,
    validate_outcome_attribution,
)
from radar_storage import ArchiveConflictError, read_verified_json  # noqa: E402


SH = ZoneInfo("Asia/Shanghai")
EFFECTIVE = datetime(2026, 8, 20, 10, 6, tzinfo=SH)


def signal():
    return {
        "signal_id": "signal-1",
        "signal_kind": "ACTION_OPPORTUNITY",
        "source_action": "ENTRY_READY",
        "source_frame_time": "2026-08-20T10:03:00+08:00",
        "evaluation_committed_at": "2026-08-20T10:05:50+08:00",
        "notification_ready_at": EFFECTIVE.isoformat(),
        "effective_at": EFFECTIVE.isoformat(),
        "reference_quote_at": "2026-08-20T10:06:02+08:00",
        "reference_price": 10.0,
        "tradability_at_signal": "TRADABLE",
        "system_version_id": "system-v1",
        "thesis_id": "thesis-1",
        "confirmation_predicate_ref": "thesis:entry:confirmation",
        "invalidation_predicate_ref": "thesis:entry:invalidation",
    }


class BlindReviewTests(unittest.TestCase):
    def test_blind_packet_excludes_future_path_and_rejects_late_artifacts(self):
        artifacts = [
            {"artifact_id": "packet-1", "observed_at": "2026-08-20T10:05:00+08:00", "evidence": {"fragility": "HIGH"}},
        ]
        packet = build_blind_review_packet(signal(), artifacts)
        serialized = str(packet).lower()
        self.assertNotIn("mfe", serialized)
        self.assertNotIn("d1_", serialized)
        self.assertEqual(packet["packet_cutoff_at"], EFFECTIVE.isoformat())
        late = artifacts + [{"artifact_id": "future", "observed_at": "2026-08-20T10:07:00+08:00"}]
        with self.assertRaisesRegex(ValueError, "lookahead"):
            build_blind_review_packet(signal(), late)

    def test_process_review_is_hash_frozen_and_cannot_be_overwritten(self):
        review = {
            "review_id": "blind-review-1", "review_phase": "BLIND_PROCESS_REVIEW",
            "process_verdict": "FAIL", "process_issue_candidates": ["MISSED_FRAGILITY"],
            "evidence_refs": ["direction:白酒:fragility"], "model_id": "model-x",
            "packet_cutoff_at": EFFECTIVE.isoformat(),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = freeze_process_review(review, Path(tmp))
            frozen = read_verified_json(path)
            self.assertTrue(frozen["output_hash"].startswith("sha256:"))
            with self.assertRaises(ArchiveConflictError):
                freeze_process_review(review, Path(tmp))


class PathSettlementTests(unittest.TestCase):
    def test_invalidation_first_then_next_day_recovery_stays_false(self):
        observations = [
            {"at": "2026-08-20T10:07:00+08:00", "price": 9.2, "confirmation": False,
             "invalidation": True, "trading_minutes": 1},
            {"at": "2026-08-20T14:00:00+08:00", "price": 8.8, "confirmation": False,
             "invalidation": True, "trading_minutes": 120},
            {"at": "2026-08-21T10:00:00+08:00", "price": 10.5, "confirmation": True,
             "invalidation": False, "trading_minutes": 250},
            {"at": "2026-08-21T15:00:00+08:00", "price": 11.0, "confirmation": True,
             "invalidation": False, "trading_minutes": 480},
        ]
        result = settle_signal_path(signal(), observations)
        self.assertEqual(result["first_hit"], "INVALIDATION")
        self.assertEqual(result["path_outcome"], "ADVERSE_FIRST_RECOVERED")
        self.assertEqual(result["signal_outcome"], "FALSE")
        self.assertAlmostEqual(result["mae_pct"], -12.0)
        self.assertAlmostEqual(result["mfe_pct"], 10.0)

    def test_missing_precommitted_scoring_predicates_is_unscorable(self):
        no_predicates = signal()
        no_predicates.pop("confirmation_predicate_ref")
        no_predicates.pop("invalidation_predicate_ref")
        result = settle_signal_path(no_predicates, [{
            "at": "2026-08-20T10:07:00+08:00", "price": 10.5,
            "confirmation": True, "invalidation": False, "trading_minutes": 1,
        }])
        self.assertEqual(result["signal_outcome"], "UNSCORABLE")
        self.assertEqual(result["path_outcome"], "INCONCLUSIVE")


class AttributionTests(unittest.TestCase):
    def external_event(self):
        return {
            "event_id": "external-1",
            "first_observed_at": "2026-08-20T10:10:00+08:00",
            "source_published_at": "2026-08-20T10:09:00+08:00",
            "archived_at": "2026-08-20T10:10:01+08:00",
            "source_type": "OFFICIAL",
            "source_ref": "archive://external-1",
            "content_hash": "sha256:event",
            "verification_status": "VERIFIED",
            "known_schedule": False,
            "covered_by_tail_scenario": False,
            "impact_exceeded_tail": True,
        }

    def test_visible_fragility_blocks_black_swan_candidate(self):
        result = evaluate_black_swan_candidate(
            signal(), self.external_event(),
            pre_signal_risk={"fragility": "HIGH", "same_grade_warning": True},
        )
        self.assertFalse(result["eligible"])
        self.assertIn("PRE_SIGNAL_FRAGILITY_VISIBLE", result["failed_conditions"])

    def test_incomplete_external_event_is_unverified_instead_of_crashing(self):
        result = evaluate_black_swan_candidate(
            signal(), {"event_id": "event-incomplete"}, {"fragility": "LOW"}
        )
        self.assertFalse(result["eligible"])
        self.assertIn("EXTERNAL_EVENT_UNVERIFIED", result["failed_conditions"])

    def test_even_eligible_black_swan_requires_human_approval(self):
        result = evaluate_black_swan_candidate(
            signal(), self.external_event(),
            pre_signal_risk={"fragility": "LOW", "same_grade_warning": False},
        )
        self.assertTrue(result["eligible"])
        self.assertEqual(result["attribution_status"], "PENDING_HUMAN")

    def test_outcome_pass_cannot_rewrite_frozen_process_verdict(self):
        blind = {"review_id": "blind-1", "process_verdict": "FAIL", "output_hash": "sha256:frozen"}
        outcome = {
            "review_phase": "OUTCOME_ATTRIBUTION", "blind_process_review_ref": "blind-1",
            "blind_process_review_hash": "sha256:frozen", "process_verdict": "PASS",
            "primary_attribution": "MISSED_FRAGILITY", "attribution_status": "MODEL_PROPOSED",
        }
        errors = validate_outcome_attribution(outcome, blind)
        self.assertTrue(any("cannot rewrite" in error for error in errors))


class SentinelTests(unittest.TestCase):
    def test_matching_is_deterministic_one_to_one_and_reports_duplicates(self):
        sentinels = [{
            "sentinel_id": "s1", "sentinel_version": "sentinel-v1", "entity_type": "STOCK",
            "entity_id": "600519", "opportunity_or_risk": "OPPORTUNITY",
            "earliest_observable_at": "2026-08-20T10:00:00+08:00",
            "major_path_started_at": "2026-08-20T10:05:00+08:00",
            "maturity_at": "2026-08-21T15:00:00+08:00", "excluded": False,
        }]
        signals = [
            {"event_id": "e2", "entity_type": "STOCK", "entity_id": "600519", "side": "OPPORTUNITY",
             "first_seen_at": "2026-08-20T10:04:00+08:00"},
            {"event_id": "e1", "entity_type": "STOCK", "entity_id": "600519", "side": "OPPORTUNITY",
             "first_seen_at": "2026-08-20T10:03:00+08:00"},
        ]
        policy = {"sentinel_match_version": "match-v1", "early_lead_tolerance_minutes": 5}
        first = match_sentinels(signals, sentinels, policy)
        shuffled = list(signals)
        random.Random(3).shuffle(shuffled)
        second = match_sentinels(shuffled, sentinels, policy)
        self.assertEqual(first, second)
        self.assertEqual(first["matches"][0]["event_id"], "e1")
        self.assertEqual(first["matches"][0]["detection"], "DETECTED_EARLY")
        self.assertEqual(first["metrics"]["duplicate_candidates"], 1)

    def test_wrong_side_never_matches(self):
        sentinel = [{
            "sentinel_id": "s1", "entity_type": "STOCK", "entity_id": "600519",
            "opportunity_or_risk": "RISK", "earliest_observable_at": "2026-08-20T10:00:00+08:00",
            "major_path_started_at": "2026-08-20T10:05:00+08:00",
            "maturity_at": "2026-08-21T15:00:00+08:00", "excluded": False,
        }]
        sig = [{"event_id": "e1", "entity_type": "STOCK", "entity_id": "600519", "side": "OPPORTUNITY",
                "first_seen_at": "2026-08-20T10:03:00+08:00"}]
        result = match_sentinels(sig, sentinel, {"sentinel_match_version": "match-v1", "early_lead_tolerance_minutes": 5})
        self.assertEqual(result["matches"][0]["detection"], "MISSED")
        self.assertEqual(result["unmatched_events"], ["e1"])


class ReplayTests(unittest.TestCase):
    def test_manifest_and_guard_reject_future_or_outcome_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = build_replay_manifest(
                Path(tmp), "EVALUATION_ONLY", "JUDGMENT_ONLY", {"system_version_id": "candidate-v2"},
                cutoff_at=EFFECTIVE,
            )
        assert_no_lookahead(manifest, {"artifact_id": "packet-1", "artifact_type": "EVALUATION_PACKET",
                                      "observed_at": "2026-08-20T10:05:00+08:00"})
        with self.assertRaisesRegex(ValueError, "lookahead"):
            assert_no_lookahead(manifest, {"artifact_id": "d1", "artifact_type": "EVALUATION_PACKET",
                                           "observed_at": "2026-08-21T10:00:00+08:00"})
        with self.assertRaisesRegex(ValueError, "forbidden"):
            assert_no_lookahead(manifest, {"artifact_id": "s1", "artifact_type": "OUTCOME_SENTINEL",
                                           "observed_at": "2026-08-20T10:05:00+08:00"})

    def test_judgment_comparison_requires_same_frozen_packet(self):
        current = {"system_version_id": "v1", "source_packet_hash": "sha256:same", "action": "ENTRY_WATCH"}
        candidate = {"system_version_id": "v2", "source_packet_hash": "sha256:same", "action": "ENTRY_READY"}
        result = compare_versions(current, candidate, "JUDGMENT_ONLY")
        self.assertEqual(result["action_changed"], True)
        bad = dict(candidate, source_packet_hash="sha256:other")
        with self.assertRaisesRegex(ValueError, "same frozen packet"):
            compare_versions(current, bad, "JUDGMENT_ONLY")


if __name__ == "__main__":
    unittest.main(verbosity=2)
