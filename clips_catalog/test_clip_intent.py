import unittest

from clips_catalog.clip_intent import (
    VISUAL_INTENTS, classify_beat, classify_visual_intent, extract_intent,
)


class ClipIntentTests(unittest.TestCase):
    def test_classify_beat_categories(self):
        cases = {
            "Sinner serves at Wimbledon in 2024": "player_action",
            "He won 14 titles and 70 percent of matches": "statistic",
            "The crowd erupts as he lifts the trophy in tears": "emotional",
            "Meanwhile, back in the locker room": "transition",
            "Greatness is a state of mind": "abstract",
            "A forehand winner down the line": "literal",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(expected, classify_beat(text))

    def test_extract_intent_positive_and_negative_terms(self):
        self.assertTrue({"trophy", "crowd"} <= extract_intent("Show the trophy and the crowd")["positive"])
        intent = extract_intent("A wide shot, not a close-up")
        self.assertEqual({"close-up"}, intent["negative"])
        self.assertIn("wide-shot", intent["positive"])

    def test_empty_text_is_abstract_with_no_signals(self):
        intent = extract_intent("")
        self.assertEqual("abstract", intent["category"])
        self.assertEqual(set(), intent["positive"])
        self.assertEqual(set(), intent["negative"])


class VisualIntentTests(unittest.TestCase):
    def test_each_intent(self):
        cases = [
            ("Zverev won two Grand Slams this year.", {}, "evidence"),
            ("His serve is carrying him through service games.", {}, "illustration"),
            ("Sinner is the king of the serve-plus-one winner.", {}, "technical"),
            ("Alcaraz leads the head-to-head against Sinner.",
             {"named_player_count": 2}, "comparison"),
            ("Look at the weighted title totals on this chart.",
             {"placeholder": "chart"}, "graphic"),
            ("Zverev lifting the trophy in front of the crowd.", {}, "emotional"),
        ]
        for text, kwargs, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(expected, classify_visual_intent(text, **kwargs))
                self.assertIn(expected, VISUAL_INTENTS)

    def test_precedence(self):
        # Graphic beats comparison; comparison beats technical; technical
        # beats emotional; emotional beats evidence.
        self.assertEqual("graphic", classify_visual_intent(
            "This chart compares Alcaraz versus Sinner.", placeholder="chart",
            named_player_count=2))
        self.assertEqual("comparison", classify_visual_intent(
            "Sinner's serve-plus-one is better than Alcaraz's return game.",
            named_player_count=2))
        self.assertEqual("technical", classify_visual_intent(
            "His serve-plus-one winner brings the crowd to its feet under pressure."))
        self.assertEqual("emotional", classify_visual_intent(
            "He won the title and fell to his knees in tears."))
        self.assertEqual("comparison", classify_visual_intent(
            "Player A has seven titles and Player B has seven too.",
            placeholder="blind_hook"))
        self.assertEqual("evidence", classify_visual_intent(
            "Agassi in 1999 remains the benchmark.", placeholder="historical",
            named_player_count=1))

    def test_empty_and_plain_text_are_illustration(self):
        self.assertEqual("illustration", classify_visual_intent(""))
        self.assertEqual("illustration", classify_visual_intent("Greatness is a state of mind."))


if __name__ == "__main__":
    unittest.main()
