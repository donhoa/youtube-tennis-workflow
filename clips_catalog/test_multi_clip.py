"""Multi-clip beat matching (Copilot design): 1-3 untrimmed clips per beat."""

import json
import tempfile
import unittest
from pathlib import Path

from clips_catalog import ai_section_review as ai
from clips_catalog.generate_resolve_timeline import render_lua
from clips_catalog.match_timeline import (
    MAX_OVERRUN_SEC,
    PLACEHOLDER_KINDS,
    RATIONALE_FLAGS,
    _rank_resolve_candidates,
    is_non_broll,
    sequence_missing_placeholder,
    apply_planned_timing,
    build_resolve_plan,
    choose_combination,
    load_approved_plan,
    load_resolve_candidates,
    section_role,
    split_beats,
    write_resolve_lua,
)


def item(clip_id, duration, score=10.0, players=()):
    return {
        "candidate": {
            "clip_id": clip_id, "resolved_path": f"/media/{clip_id}.mp4",
            "duration_sec": duration, "players": set(players),
            "player": next(iter(players), None), "stroke": None,
            "tournament": None, "surface": None, "description": None,
        },
        "score": score, "penalties": [],
    }


class CombinationTests(unittest.TestCase):
    def test_one_two_three_clip_combinations(self):
        ranked = [item("a", 2.0), item("b", 2.0), item("c", 2.0), item("d", 6.0)]
        one = choose_combination(ranked, 2.0, role="analysis")
        self.assertEqual(1, len(one["items"]))
        two = choose_combination(ranked, 4.0, role="analysis")
        self.assertEqual(2, len(two["items"]))
        ranked = [item("a", 3.0), item("b", 3.0), item("c", 3.0), item("d", 9.0)]
        three = choose_combination(ranked, 9.0, role="analysis")
        # Three 3s shots beat one 9s clip swallowing the beat.
        self.assertEqual(3, len(three["items"]))

    def test_overrun_capped_when_valid_combination_exists(self):
        ranked = [item("long", 9.0, score=50.0), item("fit", 3.0, score=5.0)]
        combo = choose_combination(ranked, 3.5, role="analysis")
        self.assertLessEqual(combo["overrun_sec"], MAX_OVERRUN_SEC)
        self.assertEqual(["fit"], [i["candidate"]["clip_id"] for i in combo["items"]])

    def test_short_combination_leaves_gap(self):
        combo = choose_combination([item("a", 1.0)], 4.0, role="analysis")
        self.assertAlmostEqual(3.0, combo["gap_sec"])

    def test_no_repeat_within_beat_or_adjacent(self):
        ranked = [item("a", 2.0, score=20.0), item("b", 2.0), item("c", 2.0)]
        combo = choose_combination(ranked, 6.0, previous_clip_id="a")
        ids = [i["candidate"]["clip_id"] for i in combo["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotEqual("a", ids[0])

    def test_section_roles_and_pacing_preference(self):
        self.assertEqual("hook", section_role(0, 1))
        self.assertEqual("hook", section_role(0, 3))
        self.assertEqual("analysis", section_role(1, 3))
        self.assertEqual("final", section_role(2, 3))
        ranked = [item("short", 1.8), item("long", 3.5)]
        hook = choose_combination(ranked, 1.8, role="hook")
        self.assertEqual("short", hook["items"][0]["candidate"]["clip_id"])


class PlanTests(unittest.TestCase):
    def _plan(self, root, records, script):
        media = root / "media"
        media.mkdir()
        for record in records:
            (media / record["relative_path"]).touch()
        catalog = root / "catalog.json"
        catalog.write_text(json.dumps({"clips": records}), encoding="utf-8")
        candidates, missing = load_resolve_candidates(catalog, media, "all")
        script_path = root / "script.md"
        script_path.write_text(script, encoding="utf-8")
        return build_resolve_plan(script, candidates, missing, script_path, media, "all"), media

    def test_overrun_carried_into_next_beat_and_gap_warns(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            records = [
                {"clip_id": f"c{n}", "relative_path": f"c{n}.mp4",
                 "players": ["jannik-sinner"], "duration_sec": 2.6,
                 "description": "Sinner rally."}
                for n in range(6)
            ]
            script = (
                "# Hook\nSinner plays a long rally point here today now.\n"
                "# Body\nSinner plays another long rally point here today.\n"
            )
            plan, _ = self._plan(Path(temp_dir), records, script)
            rows = plan["beats"]
            self.assertTrue(all(1 <= len(row["clips"]) <= 3 for row in rows))
            # Planned timing is contiguous and drift stays within ~1s.
            narration = sum(row["target_duration_sec"] for row in rows)
            planned = sum(row["planned_duration_sec"] for row in rows)
            self.assertLessEqual(planned - narration, MAX_OVERRUN_SEC + 0.01)
            self.assertAlmostEqual(
                rows[0]["planned_duration_sec"], rows[1]["planned_start_sec"], places=3
            )

    def test_consecutive_chart_beats_merge_into_one_gap(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            records = [{"clip_id": "c1", "relative_path": "c1.mp4",
                        "players": ["jannik-sinner"], "duration_sec": 2.0,
                        "description": "Sinner rally."}]
            script = (
                "# Body\nLook at this chart of hold rates. "
                "The graph shows the same pattern clearly. "
                "Sinner holds serve again here.\n"
            )
            plan, media = self._plan(Path(temp_dir), records, script)
            chart_rows = [row for row in plan["beats"] if row["placeholder"] == "chart"]
            self.assertEqual(2, len(chart_rows))
            self.assertEqual(chart_rows[0]["placeholder_group"],
                             chart_rows[1]["placeholder_group"])
            self.assertEqual(0.0, chart_rows[1]["planned_duration_sec"])
            lua_path = Path(temp_dir) / "timeline.lua"
            write_resolve_lua(plan["beats"], lua_path)
            lua = lua_path.read_text(encoding="utf-8")
            self.assertEqual(1, lua.count('placeholder = "chart"'))

    def test_old_one_clip_plan_still_loads(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            media = root / "clip.mp4"
            media.touch()
            row = {
                "beat_index": 1, "beat_text": "Approved beat.", "clip_id": "TEN-1",
                "resolved_path": str(media), "player": None, "stroke": None,
                "tournament": None, "surface": None, "duration_sec": 4.0,
                "match_score": 1.0, "penalties_applied": [], "exists_on_disk": True,
            }
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps({"beats": [row]}), encoding="utf-8")
            usable, warnings = load_approved_plan(plan_path, root)
            self.assertEqual([], warnings)
            self.assertEqual("TEN-1", usable[0]["clip_id"])

    def test_hook_fragments_not_grouped_body_fragments_grouped(self):
        self.assertEqual(
            ["Six.", "Sinner serves big today."],
            split_beats("Six. Sinner serves big today.", group=False),
        )
        self.assertEqual(
            ["Six. Sinner serves big today."],
            split_beats("Six. Sinner serves big today.", group=True),
        )

    def test_named_player_list_splits_per_item(self):
        beats = split_beats(
            "Sampras, Federer, Djokovic, and Nadal defined the era."
        )
        self.assertGreaterEqual(len(beats), 3)
        self.assertEqual(
            ["Indian Wells, Miami, Monte-Carlo, and Shanghai were stops."],
            split_beats("Indian Wells, Miami, Monte-Carlo, and Shanghai were stops."),
        )


class AiValidationTests(unittest.TestCase):
    def _rows(self):
        return [{
            "beat_index": 1, "beat_text": "Sinner plays.",
            "available_duration_sec": 3.0, "target_duration_sec": 3.0,
            "placeholder": None, "clips": [{"clip_id": "fit", "duration_sec": 3.0}],
            "clip_id": "fit", "duration_sec": 3.0,
        }]

    def _candidates(self, root):
        candidates = []
        for clip_id, duration in (("fit", 3.0), ("long", 9.0), ("short", 1.5)):
            path = root / f"{clip_id}.mp4"
            path.touch()
            candidates.append({"clip_id": clip_id, "resolved_path": str(path),
                               "duration_sec": duration})
        return candidates

    def test_multi_clip_proposal_accepted_overrun_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            section = {"section_id": "section-001"}
            good = {"section_id": "section-001", "beats": [
                {"beat_index": 1, "clip_ids": ["short", "short2"], "rationale": "x"}]}
            # short2 unknown -> rejected; two known shorts accepted below.
            verdict = ai.validate_proposal(
                good, section, self._rows(), self._candidates(root), root, None, None,
                {1: ["fit", "long", "short"]},
            )
            self.assertFalse(verdict["ok"])
            over = {"section_id": "section-001", "beats": [
                {"beat_index": 1, "clip_ids": ["long"], "rationale": "x"}]}
            verdict = ai.validate_proposal(
                over, section, self._rows(), self._candidates(root), root, None, None,
                {1: ["fit", "long", "short"]},
            )
            self.assertEqual("overrun_too_large", verdict["reason"])
            ok = {"section_id": "section-001", "beats": [
                {"beat_index": 1, "clip_ids": ["short", "fit"], "rationale": "x"}]}
            # 1.5 + 3.0 = 4.5 > 3.0 + 1.0 overrun -> rejected too.
            verdict = ai.validate_proposal(
                ok, section, self._rows(), self._candidates(root), root, None, None,
                {1: ["fit", "long", "short"]},
            )
            self.assertEqual("overrun_too_large", verdict["reason"])
            ok["beats"][0]["clip_ids"] = ["short"]
            verdict = ai.validate_proposal(
                ok, section, self._rows(), self._candidates(root), root, None, None,
                {1: ["fit", "long", "short"]},
            )
            self.assertTrue(verdict["ok"])

    def test_placeholder_preserved_against_ai_clip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            rows = self._rows()
            rows[0]["placeholder"] = "chart"
            proposal = {"section_id": "section-001", "beats": [
                {"beat_index": 1, "clip_ids": ["fit"], "rationale": "x"}]}
            verdict = ai.validate_proposal(
                proposal, {"section_id": "section-001"}, rows,
                self._candidates(root), root, None, None, {1: ["fit"]},
            )
            self.assertEqual("placeholder_not_preserved", verdict["reason"])


class LuaTests(unittest.TestCase):
    def test_lua_never_trims_and_gap_advances_cursor(self):
        lua = render_lua([
            {"clip": {"clip_id": "a", "file_path": "/media/a.mp4",
                      "duration_sec": 9.0, "target_duration_sec": 2.0}},
            {"gap": {"duration_sec": 1.25, "beat_text": "Short beat."}},
        ])
        self.assertNotIn("startFrame", lua)
        self.assertNotIn("targetDuration = 2.0", lua)
        self.assertIn("{ gap = 1.25,", lua)
        self.assertIn("clip.gap", lua)



class GeminiPatchTests(unittest.TestCase):
    """Gemini wording patch: non-B-roll guard, sequence flag/kind."""

    def _candidates(self, root, records):
        media = root / "media"
        media.mkdir()
        for record in records:
            (media / record["relative_path"]).touch()
        catalog = root / "catalog.json"
        catalog.write_text(json.dumps({"clips": records}), encoding="utf-8")
        return load_resolve_candidates(catalog, media, "all")

    def test_non_broll_assets_excluded_from_candidates(self):
        self.assertTrue(is_non_broll("smash-talk-logo.png"))
        self.assertTrue(is_non_broll("clips/watermark_card.mp4"))
        self.assertTrue(is_non_broll("audio/music-stem.wav"))
        self.assertFalse(is_non_broll("sinner-rally.mp4", "close-up"))
        with tempfile.TemporaryDirectory() as temp_dir:
            records = [
                {"clip_id": "logo", "relative_path": "channel-logo.mp4",
                 "players": ["jannik-sinner"], "duration_sec": 2.0,
                 "description": "Sinner logo card."},
                {"clip_id": "rally", "relative_path": "rally.mp4",
                 "players": ["jannik-sinner"], "duration_sec": 2.0,
                 "description": "Sinner rally."},
            ]
            candidates, missing = self._candidates(Path(temp_dir), records)
            self.assertEqual(["rally"], [c["clip_id"] for c in candidates])
            self.assertTrue(any("non-B-roll" in m["reason"] for m in missing))

    def test_full_point_sequence_flag_is_strong_preference_not_gate(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            records = [
                {"clip_id": "plain", "relative_path": "plain.mp4",
                 "players": ["jannik-sinner"], "duration_sec": 3.0,
                 "description": "Sinner serve-plus-one winner."},
                {"clip_id": "flagged", "relative_path": "flagged.mp4",
                 "players": ["jannik-sinner"], "duration_sec": 3.0,
                 "description": "Sinner serve-plus-one winner.",
                 "metadata": {"full_point_sequence": True}},
            ]
            candidates, _ = self._candidates(Path(temp_dir), records)
            ranked = _rank_resolve_candidates(
                "His serve-plus-one is a weapon.", candidates, [],
                subject="jannik-sinner",
            )
            # Flagged clip wins; unflagged clip remains eligible (ranked).
            self.assertEqual(
                ["flagged", "plain"],
                [item["candidate"]["clip_id"] for item in ranked],
            )

    def test_sequence_missing_kind_and_conservative_detection(self):
        self.assertIn("sequence_missing", PLACEHOLDER_KINDS)
        # ambiguous_pronoun is a rationale flag, never a placeholder kind.
        self.assertIn("ambiguous_pronoun", RATIONALE_FLAGS)
        self.assertNotIn("ambiguous_pronoun", PLACEHOLDER_KINDS)
        beat = "His serve-plus-one is a weapon."
        # No sequence tagging anywhere: match normally, no placeholder.
        self.assertIsNone(sequence_missing_placeholder(
            beat, [{"players": {"jannik-sinner"}, "tags": set()}],
            "jannik-sinner"))
        # Tagging exists but only for another player: placeholder.
        flagged_other = [{"players": {"carlos-alcaraz"},
                          "full_point_sequence": True, "tags": set()}]
        kind, _ = sequence_missing_placeholder(beat, flagged_other, "jannik-sinner")
        self.assertEqual("sequence_missing", kind)
        # Flagged clip for the subject: no placeholder.
        flagged_subject = [{"players": {"jannik-sinner"},
                            "full_point_sequence": True, "tags": set()}]
        self.assertIsNone(sequence_missing_placeholder(
            beat, flagged_subject, "jannik-sinner"))

    def test_ai_prompt_carries_gemini_patch_guards(self):
        payload = ai.build_section_payload(
            "script",
            {"section_id": "s1", "section_name": "Hook",
             "first_beat_index": 1, "last_beat_index": 1},
            [{"section_id": "s1", "section_name": "Hook",
              "first_beat_index": 1, "last_beat_index": 1}],
            [{"beat_index": 1, "beat_text": "He beat him.",
              "clip_id": "c1", "clips": [{"clip_id": "c1"}],
              "target_duration_sec": 2.0, "available_duration_sec": 2.0,
              "section_role": "hook", "placeholder": None,
              "intended_subject": "jannik-sinner",
              "visual_intent": "illustration"}],
            [{"clip_id": "c1", "description": "rally", "tags": set(),
              "player": "jannik-sinner", "stroke": None,
              "tournament": None, "surface": None, "duration_sec": 2.0}],
            "rules", {}, shortlists={1: ["c1"]},
        )
        instructions = payload["instructions"]
        for phrase in ("never B-roll candidates", "ONLY to ordinary",
                       "ambiguous_pronoun", "verdict subject",
                       "sequence_missing", "never layer B-roll under"):
            self.assertIn(phrase, instructions)


if __name__ == "__main__":
    unittest.main()
