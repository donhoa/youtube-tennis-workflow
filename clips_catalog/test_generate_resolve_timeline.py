import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clips_catalog.generate_resolve_timeline import (
    DEFAULT_OUTPUT,
    default_output_path,
    load_candidates,
    lua_quote,
    main,
    match_beats,
    parse_args,
    parse_beats,
    render_lua,
    resolve_media_path,
    select_candidates,
)


class ResolveTimelineGeneratorTests(unittest.TestCase):
    def _catalog(self, root, entries):
        media_root = root / "02_Cataloged"
        media_root.mkdir()
        records = []
        for index, entry in enumerate(entries, 1):
            relative_path = entry.get("relative_path", f"clip-{index}.mp4")
            path = resolve_media_path(relative_path, media_root)
            path.parent.mkdir(parents=True, exist_ok=True)
            if entry.get("exists", True):
                path.touch()
            records.append({
                "clip_id": entry.get("clip_id", f"TEN-{index:06d}"),
                "relative_path": relative_path,
                "clip_name": entry.get("clip_name", path.name),
                "description": entry.get("description", ""),
                "keywords": entry.get("keywords", []),
                "players": entry.get("players", []),
                "grand_slam": entry.get("grand_slam"),
                "year": entry.get("year"),
                "duration_sec": entry.get("duration_sec"),
            })
        catalog_path = root / "catalog.json"
        catalog_path.write_text(json.dumps({"clips": records}), encoding="utf-8")
        return catalog_path, media_root

    def test_script_splits_each_line_and_sentence_and_keeps_heading_context(self):
        beats = parse_beats(
            "# Wimbledon 2024\n"
            "Sinner serves first. Alcaraz answers.\n"
            "The crowd celebrates\n"
        )
        self.assertEqual(
            [
                {"section": "Wimbledon 2024", "section_role": "hook", "text": "Sinner serves first."},
                {"section": "Wimbledon 2024", "section_role": "hook", "text": "Alcaraz answers."},
                {"section": "Wimbledon 2024", "section_role": "hook", "text": "The crowd celebrates"},
            ],
            beats,
        )

    def test_path_resolution_normalizes_catalog_prefix_and_rejects_escape(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "media"
            root.mkdir()
            expected = (root / "player/clip.mp4").resolve()
            self.assertEqual(expected, resolve_media_path("02_Cataloged/player/clip.mp4", root))
            self.assertEqual(expected, resolve_media_path("player/clip.mp4", root))
            with self.assertRaisesRegex(ValueError, "unsafe relative"):
                resolve_media_path("../outside.mp4", root)
            with self.assertRaisesRegex(ValueError, "escapes media root"):
                resolve_media_path("/tmp/outside.mp4", root)

    def test_load_candidates_skips_missing_media_and_errors_when_all_paths_are_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._catalog(root, [
                {"clip_id": "present", "relative_path": "02_Cataloged/clip.mp4"},
                {"clip_id": "missing", "relative_path": "02_Cataloged/missing.mp4", "exists": False},
            ])
            with patch("sys.stderr"):
                clips = load_candidates(catalog, media_root)
            self.assertEqual(["present"], [clip["clip_id"] for clip in clips])

            catalog.write_text(
                json.dumps({"clips": [{"clip_id": "missing", "relative_path": "missing.mp4"}]}),
                encoding="utf-8",
            )
            with patch("sys.stderr"), self.assertRaisesRegex(ValueError, "no usable existing media files"):
                load_candidates(catalog, media_root)

    def test_candidate_matching_uses_metadata_and_avoids_consecutive_repeats(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._catalog(root, [
                {
                    "clip_id": "sinner-wimbledon",
                    "relative_path": "sinner.mp4",
                    "description": "Jannik Sinner hits a forehand at Wimbledon.",
                    "players": ["jannik-sinner"],
                    "grand_slam": "slam-wimbledon",
                    "keywords": ["shot-forehand"], "duration_sec": 1.4,
                },
                {
                    "clip_id": "alcaraz-us-open",
                    "relative_path": "alcaraz.mp4",
                    "description": "Carlos Alcaraz serves on a hard court.",
                    "players": ["carlos-alcaraz"],
                    "grand_slam": "slam-us-open",
                    "keywords": ["shot-serve"], "duration_sec": 1.4,
                },
                {
                    "clip_id": "generic-court",
                    "relative_path": "generic.mp4",
                    "description": "A wide shot of a tennis court.",
                    "keywords": ["wide-shot", "court-hard"], "duration_sec": 1.4,
                },
            ])
            clips = load_candidates(catalog, media_root)
            beats = parse_beats(
                "# Wimbledon\n"
                "Sinner hits a forehand. Sinner hits a forehand. Sinner hits a forehand."
            )
            matches = match_beats(beats, clips)
            ids = [match["clip"]["clip_id"] for match in matches if match.get("clip")]
            self.assertEqual("sinner-wimbledon", ids[0])
            # No adjacent exact repeats; exact reuse later is penalized but
            # allowed when the match is much better (clip = moment identity).
            self.assertTrue(all(a != b for a, b in zip(ids, ids[1:])))

    def test_scoring_does_not_add_artificial_trim_timing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._catalog(root, [{"description": "A tennis point."}])
            matches = match_beats(parse_beats("A tennis point."), load_candidates(catalog, media_root))
            self.assertNotIn("target_duration_sec", matches[0]["clip"])
            self.assertNotIn("targetDuration", render_lua(matches).split("local clips =", 1)[1].split("}", 1)[0])

    def test_matching_prefers_duration_fit_over_long_clip(self):
        # Multi-clip design: clips are never trimmed, so a 30s clip must not
        # swallow a short beat when a fitting clip exists.
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog, media_root = self._catalog(Path(temp_dir), [
                {"clip_id": "long", "relative_path": "a.mp4", "duration_sec": 30.0},
                {"clip_id": "fit", "relative_path": "z.mp4", "duration_sec": 1.2},
            ])
            matches = match_beats(
                parse_beats("A neutral point."), load_candidates(catalog, media_root)
            )
            self.assertEqual("fit", matches[0]["clip"]["clip_id"])

    def test_candidate_matching_uses_filename_and_relative_path_cues(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._catalog(root, [
                {
                    "clip_id": "filename-cues",
                    "relative_path": "02_Cataloged/jannik-sinner/slam-wimbledon-forehand.mp4",
                },
                {"clip_id": "generic", "relative_path": "02_Cataloged/tennis.mp4"},
            ])
            clips = load_candidates(catalog, media_root)
            matches = match_beats(parse_beats("# Wimbledon\nSinner hits a forehand."), clips)
            self.assertEqual("filename-cues", matches[0]["clip"]["clip_id"])

    def test_sample_selection_is_evenly_spaced_and_all_keeps_every_clip(self):
        clips = [{"clip_id": f"clip-{index}"} for index in range(7)]
        sample = select_candidates(clips, 3)
        self.assertEqual(["clip-0", "clip-3", "clip-6"], [clip["clip_id"] for clip in sample])
        self.assertEqual(clips, select_candidates(clips))
        self.assertEqual(clips, select_candidates(clips, 20))

    def test_lua_has_resolve_settings_import_append_and_safe_path_escaping(self):
        path = '/media/quote" slash\\ line\nclip.mp4'
        lua = render_lua([{"clip": {"clip_id": "TEN-000001", "file_path": path}}])
        self.assertIn('timelineFrameRate = "24"', lua)
        self.assertIn('timelineResolutionWidth = "1920"', lua)
        self.assertIn('timelineResolutionHeight = "1080"', lua)
        self.assertIn("pool:ImportMedia({clip.path})", lua)
        self.assertIn("pool:AppendToTimeline({mediaPoolItem = imported[1], recordFrame = cursor})", lua)
        self.assertNotIn("startFrame", lua)  # clips are never trimmed
        self.assertIn('print("FAILED: import " .. clip.path)', lua)
        self.assertIn('print("FAILED: append " .. clip.path)', lua)
        self.assertIn(lua_quote(path), lua)
        self.assertNotIn(path, lua)
        self.assertIn("CreateEmptyTimeline", lua)
        self.assertIn("SetCurrentTimeline", lua)
        self.assertIn("existing timelines are untouched", lua)

    def test_cli_writes_override_and_default_path_is_the_resolve_utility_script(self):
        self.assertEqual(DEFAULT_OUTPUT, parse_args(["--script", "script.txt"]).output)
        self.assertTrue(parse_args(["--script", "script.txt", "--all"]).all)
        self.assertEqual(20, parse_args(["--script", "script.txt", "--sample"]).sample)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._catalog(root, [
                {"relative_path": "02_Cataloged/clip.mp4", "description": "A tennis forehand."},
            ])
            script_path = root / "script.txt"
            script_path.write_text("A tennis forehand.", encoding="utf-8")
            output_path = root / "out" / "timeline.lua"
            self.assertEqual(
                0,
                main([
                    "--catalog", str(catalog),
                    "--script", str(script_path),
                    "--media-root", str(media_root),
                    "--output", str(output_path),
                    "--sample",
                ]),
            )
            self.assertIn("ImportMedia", output_path.read_text(encoding="utf-8"))
            self.assertIn(
                "Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/build_tennis_timeline.lua",
                DEFAULT_OUTPUT.replace("~/", ""),
            )

        with patch.dict(os.environ, {"HOME": "/tmp/test-home"}):
            self.assertEqual(
                Path("/tmp/test-home/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility/build_tennis_timeline.lua"),
                default_output_path(),
            )

    def test_cli_reports_missing_catalog_media_root_and_script_clearly(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            script_path = root / "script.txt"
            script_path.write_text("A tennis rally.", encoding="utf-8")
            with patch("sys.stderr") as stderr:
                self.assertEqual(
                    2,
                    main([
                        "--catalog", str(root / "missing.json"),
                        "--script", str(script_path),
                        "--media-root", str(root),
                        "--output", str(root / "out.lua"),
                    ]),
                )
            self.assertIn("Catalog file does not exist", str(stderr.write.call_args_list))


class PlaceholderLuaTests(unittest.TestCase):
    def test_placeholder_entry_renders_timed_blank_gap(self):
        lua = render_lua([
            {"clip": {"clip_id": "TEN-000001", "file_path": "/media/a.mp4"}},
            {"placeholder": {"kind": "injury", "reason": "sidelined",
                             "beat_index": 2, "beat_text": "He was sidelined.",
                             "target_duration_sec": 2.5}},
        ])
        self.assertIn('placeholder = "injury"', lua)
        self.assertIn("targetDuration = 2.5", lua)
        self.assertIn("PLACEHOLDER", lua)
        self.assertIn("blank gap of ", lua)
        self.assertIn("He was sidelined.", lua)
        # Timed placement: cursor based on timeline start, never frame 0;
        # placeholder advances it by its target duration without appending.
        self.assertIn("local cursor = timeline:GetStartFrame()", lua)
        self.assertIn("cursor = cursor + gapFrames", lua)
        self.assertIn("recordFrame = cursor", lua)
        self.assertIn("item:GetEnd()", lua)
        # Failures advance the cursor so later gaps do not collapse.
        self.assertIn("advanceBy(clip.sourceDuration)", lua)

    def test_placeholder_without_target_duration_estimates_from_beat_text(self):
        lua = render_lua([
            {"placeholder": {"kind": "chart", "reason": "chart",
                             "beat_index": 1,
                             "beat_text": "Look at this chart of hold percentage now."}},
        ])
        # 8 words at 162 wpm = 2.963s.
        self.assertIn("targetDuration = 2.962962962962963", lua)


if __name__ == "__main__":
    unittest.main()
