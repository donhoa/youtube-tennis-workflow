import unittest

from clips_catalog.clip_intent import classify_beat, extract_intent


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


if __name__ == "__main__":
    unittest.main()
