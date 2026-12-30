import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from clips_catalog import qa_corrections as qa


def make_plan():
    return {
        "version": 1,
        "beats": [
            {
                "beat_index": 1, "beat_text": "Sinner lifts the trophy.",
                "clip_id": "TEN-000001", "placeholder": None,
                "intended_subject": "jannik-sinner", "visual_intent": "emotional",
            },
            {
                "beat_index": 2, "beat_text": "Look at this chart.",
                "clip_id": None, "placeholder": "chart",
                "intended_subject": "jannik-sinner", "visual_intent": "graphic",
            },
        ],
        "ai_review": {
            "status": "applied",
            "sections": [{
                "section_id": "section-001", "status": "ai_applied",
                "ai_choices": [
                    {"beat_index": 1, "clip_id": "TEN-000001", "placeholder": None},
                    {"beat_index": 2, "clip_id": None, "placeholder": "chart"},
                ],
                "score_delta": {"1": -3.5, "2": 0},
            }],
        },
    }


class QaCorrectionsTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.plan_path = Path(self._temp.name) / "timeline_plan.json"
        self.plan_path.write_text(json.dumps(make_plan()), encoding="utf-8")

    def test_append_creates_log_and_snapshots_beat(self):
        entry = qa.append_correction(
            self.plan_path, 1, "wrong_tone",
            replacement_clip_id="TEN-000009", note="too celebratory",
            timestamp="2026-12-30T00:00:00+00:00",
        )
        self.assertEqual("TEN-000001", entry["original_clip_id"])
        self.assertIsNone(entry["original_placeholder"])
        self.assertEqual("jannik-sinner", entry["intended_subject"])
        self.assertEqual("emotional", entry["visual_intent"])
        self.assertEqual("TEN-000009", entry["replacement_clip_id"])
        # Replaced clip was Gemini's lower-ranked choice: delta captured.
        self.assertTrue(entry["was_ai_choice"])
        self.assertEqual(-3.5, entry["ai_score_delta"])
        saved = json.loads(self.plan_path.read_text(encoding="utf-8"))
        self.assertEqual([entry], saved["qa_corrections"])
        # Beat rows are untouched: logging never changes selection.
        self.assertEqual("TEN-000001", saved["beats"][0]["clip_id"])

    def test_append_placeholder_correction_and_summary(self):
        qa.append_correction(self.plan_path, 1, "wrong_tone")
        qa.append_correction(
            self.plan_path, 2, "incorrect_placeholder",
            replacement_path="/media/graphic.png",
        )
        qa.append_correction(self.plan_path, 1, "repetitive")
        plan = qa.load_plan(self.plan_path)
        self.assertEqual(3, len(qa.list_corrections(plan)))
        summary = qa.summarize_corrections(plan)
        self.assertEqual(3, summary["total"])
        self.assertEqual(1, summary["by_category"]["wrong_tone"])
        self.assertEqual(1, summary["by_category"]["incorrect_placeholder"])
        self.assertEqual(0, summary["by_category"]["wrong_player"])
        self.assertEqual(3, summary["ai_choice_corrections"])
        self.assertEqual(2, summary["ai_lower_ranked_corrections"])
        self.assertIn("wrong_tone", qa.format_summary(summary))
        self.assertIn("incorrect_placeholder", qa.format_list(qa.list_corrections(plan)))

    def test_invalid_category_and_beat_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid QA category"):
            qa.append_correction(self.plan_path, 1, "banana")
        with self.assertRaisesRegex(ValueError, "no beat with beat_index 99"):
            qa.append_correction(self.plan_path, 99, "wrong_player")
        with self.assertRaisesRegex(ValueError, "Invalid note"):
            qa.append_correction(self.plan_path, 1, "wrong_player", note="  ")
        # Nothing was written on failure.
        saved = json.loads(self.plan_path.read_text(encoding="utf-8"))
        self.assertNotIn("qa_corrections", saved)

    def test_no_ai_review_means_not_ai_choice(self):
        plan = make_plan()
        del plan["ai_review"]
        self.plan_path.write_text(json.dumps(plan), encoding="utf-8")
        entry = qa.append_correction(self.plan_path, 1, "poor_quality")
        self.assertFalse(entry["was_ai_choice"])
        self.assertIsNone(entry["ai_score_delta"])

    def test_cli_add_list_summary(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(0, qa.main([
                "add", "--plan", str(self.plan_path), "--beat", "1",
                "--category", "doesnt_communicate", "--note", "generic rally",
            ]))
            self.assertEqual(0, qa.main(["list", "--plan", str(self.plan_path)]))
            self.assertEqual(0, qa.main(["summary", "--plan", str(self.plan_path), "--json"]))
        text = out.getvalue()
        self.assertIn("Recorded QA correction for beat 1", text)
        self.assertIn("doesnt_communicate", text)
        self.assertIn('"total": 1', text)
        self.assertEqual(2, qa.main([
            "add", "--plan", str(self.plan_path), "--beat", "99",
            "--category", "wrong_player",
        ]))


if __name__ == "__main__":
    unittest.main()
