import unittest

from clips_catalog.eval_clip_selection import DEFAULT_GOLDEN, evaluate, format_report
import json


class EvalClipSelectionTests(unittest.TestCase):
    def test_golden_set_metrics_meet_measured_floors(self):
        # Floors set below the measured 2026-12-29 results (all 1.000 on the
        # synthetic set) to catch regressions without brittleness.
        metrics = evaluate(json.loads(DEFAULT_GOLDEN.read_text(encoding="utf-8")))
        self.assertEqual(22, metrics["beats"])
        self.assertGreaterEqual(metrics["top1_subject_accuracy"], 0.9)
        self.assertGreaterEqual(metrics["shortlist_subject_coverage"], 0.95)
        self.assertGreaterEqual(metrics["placeholder_precision"], 0.9)
        self.assertGreaterEqual(metrics["placeholder_recall"], 0.9)
        self.assertGreaterEqual(metrics["moment_type_accuracy"], 0.9)
        self.assertGreaterEqual(metrics["moment_alternation_compliance"], 0.9)
        self.assertGreaterEqual(metrics["tone_accuracy"], 0.9)
        self.assertGreaterEqual(metrics["visual_intent_accuracy"], 0.9)
        self.assertIn("top1_subject_accuracy", format_report(metrics))


if __name__ == "__main__":
    unittest.main()
