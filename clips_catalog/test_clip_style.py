import unittest

from clips_catalog import clip_style


class ClipStyleTests(unittest.TestCase):
    def test_infers_moment_shot_tone_and_actions_from_description(self):
        style = clip_style.infer_style(
            "Sinner lifts the trophy, calm close-up reaction after a serve-plus-one winner"
        )
        self.assertEqual({"trophy-lift"}, style["moment_types"])
        self.assertIn("close-up", style["shot_types"])
        self.assertIn("reaction", style["shot_types"])
        self.assertIn("controlled", style["tones"])
        self.assertIn("serve-plus-one", style["style_actions"])
        self.assertIn("serve", style["style_actions"])

    def test_structured_fields_take_precedence_over_description(self):
        style = clip_style.infer_style(
            "wild chaotic celebration",
            moment=["winning-moment"], shot="wide-shot", tone=["controlled"],
        )
        self.assertEqual({"winning-moment"}, style["moment_types"])
        self.assertEqual({"wide-rally"}, style["shot_types"])
        self.assertEqual({"controlled"}, style["tones"])

    def test_no_signal_is_empty_not_guessed(self):
        style = clip_style.infer_style("A tennis clip from last season")
        self.assertEqual(set(), style["moment_types"])
        self.assertEqual(set(), style["tones"])

    def test_beat_tone_archetypes(self):
        self.assertIn("volatile", clip_style.beat_tones("the chaos engine section"))
        self.assertIn("controlled", clip_style.beat_tones("a safe hold machine"))
        self.assertIn("relentless", clip_style.beat_tones("relentless volume king"))
        self.assertEqual(set(), clip_style.beat_tones("a neutral statistic about the season"))

    def test_beat_actions_specificity(self):
        self.assertEqual({"serve-plus-one"}, clip_style.beat_actions("king of the serve-plus-one"))
        self.assertIn("double-fault", clip_style.beat_actions("then a double fault arrives"))


if __name__ == "__main__":
    unittest.main()
