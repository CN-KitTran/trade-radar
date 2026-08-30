import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from radar_semantic_state import load_semantic_state, persist_semantic_state, state_from_evaluation  # noqa: E402


class SemanticStateTests(unittest.TestCase):
    def test_omitted_stock_remains_and_updated_stock_keeps_first_detection(self):
        prior = {
            "state_version": 2, "environment": {}, "sectors": {}, "published": {},
            "stocks": {"600000": {"intent": "ACCUMULATION", "first_detected_at": "09:40"},
                       "000001": {"intent": "MARKUP", "first_detected_at": "09:45"}},
        }
        evaluation = {
            "frame_time": "10:00", "environment": {"temperature": "NEUTRAL"}, "sector_states": [],
            "stock_intents": [{"code": "600000", "intent": "MARKUP", "first_detected_at": "09:59", "summary": "推进"}],
        }
        state = state_from_evaluation(evaluation, prior)
        self.assertEqual(state["stocks"]["600000"]["first_detected_at"], "09:40")
        self.assertIn("000001", state["stocks"])

    def test_state_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            persist_semantic_state(root, {
                "schema_version": 1, "state_version": 1, "environment": {}, "sectors": {},
                "stocks": {}, "published": {}, "source_evaluation_id": "evaluation-1",
            })
            self.assertEqual(load_semantic_state(root)["state_version"], 1)
            self.assertTrue((root / "semantic-state" / "history" / "evaluation-1.json").exists())


if __name__ == "__main__":
    unittest.main()
