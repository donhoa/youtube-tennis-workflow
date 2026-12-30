import io
import json
import os
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from clips_catalog import clip_intent
from clips_catalog.test_ai_section_review import SCRIPT as AI_SCRIPT, World, proposal_for
from clips_catalog.match_timeline import (
    DEFAULT_CATALOG,
    DEFAULT_LUA_OUT,
    RESOLVE_PLAN_FIELDS,
    SAMPLE_CLIP_IDS,
    Section,
    allocate_frames,
    apply_review_response,
    beat_features,
    build_resolve_plan,
    clip_features,
    load_clips,
    load_approved_plan,
    load_resolve_candidates,
    main,
    match_beats,
    pair_sections_and_audio,
    parse_script,
    parse_args,
    probe_duration_sec,
    SubjectTracker,
    _intent_adjustment,
    _rank_resolve_candidates,
    detect_placeholder,
    write_resolve_lua,
    write_shot_list,
    score_candidates,
    split_beats,
)


class TimelineMatcherTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("GEMINI_API_KEY", None)

    def test_ffprobe_uses_local_path_and_keeps_exact_duration(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            wav = Path(temp_dir) / "01 voice.wav"
            wav.touch()
            result = subprocess.CompletedProcess(args=[], returncode=0, stdout="60.123456\n", stderr="")
            with patch("clips_catalog.match_timeline.subprocess.run", return_value=result) as run:
                self.assertEqual(60.123456, probe_duration_sec(wav))
            run.assert_called_once_with(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", str(wav),
                ],
                capture_output=True,
                text=True,
                check=True,
            )

    def test_numeric_section_audio_pairing_and_count_mismatch_are_explicit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            audio = root / "audio"
            audio.mkdir()
            (audio / "02_take.wav").touch()
            (audio / "01_take.wav").touch()
            sections = parse_script("# 1 First\nA first beat.\n\n# 2 Second\nA second beat.")
            with patch("clips_catalog.match_timeline.probe_duration_sec", side_effect=[2.5, 3.25]):
                paired = pair_sections_and_audio(sections, audio)
            self.assertEqual(["01_take.wav", "02_take.wav"], [s.audio_path.name for s in paired])
            self.assertEqual([2.5, 3.25], [s.audio_duration_sec for s in paired])

            with self.assertRaisesRegex(ValueError, "counts differ"):
                with patch("clips_catalog.match_timeline.probe_duration_sec"):
                    pair_sections_and_audio(sections[:1], audio)

    def test_beat_frame_allocation_matches_rounded_audio_duration(self):
        beats = ["A short line.", "This next beat has more words.", "Final point."]
        frames = allocate_frames(beats, 10.037, 30)
        self.assertEqual(round(10.037 * 30), sum(frames))
        self.assertTrue(all(frame > 0 for frame in frames))

    def test_splitter_preserves_tournament_names_and_em_dash_text(self):
        beats = split_beats("The U.S. Open is intense — a memorable final.")
        self.assertEqual(
            ["The U.S. Open is intense — a memorable final."],
            beats,
        )
        self.assertIn("slam-us-open", beat_features(beats[0])["slams"])

    def test_abstract_beats_always_receive_an_existing_clip_and_repeats_are_penalized(self):
        clips = []
        for path, description, keywords in (
            ("/tmp/tennis-a.mp4", "A dramatic tennis rally.", ["rally", "cinematic"]),
            ("/tmp/tennis-b.mp4", "A wide shot of the tennis court.", ["wide-shot", "court-hard"]),
        ):
            clip = {
                "file_path": path,
                "duration_sec": 12.0,
                "source_frames": 288,
                "description": description,
                "keywords": keywords,
                "year": None,
                "grand_slam": None,
                "players": [],
            }
            clip["features"] = clip_features(clip)
            clips.append(clip)
        section = Section("section-001", "Abstract", "The numbers reveal an unexpected pattern.", None)
        section.audio_path = Path("/tmp/01.wav")
        section.audio_duration_sec = 2.0
        beats, _ = match_beats([section], clips, 24)
        self.assertTrue(beats[0]["chosen"]["file_path"])
        self.assertIn(beats[0]["chosen"]["file_path"], {clip["file_path"] for clip in clips})
        usage = {beats[0]["chosen"]["file_path"]: 1}
        ranked = score_candidates("A neutral point about statistics.", 2.0, clips, usage)
        self.assertEqual("/tmp/tennis-b.mp4", ranked[0]["file_path"])
        self.assertIn("repeat penalized while unused clips remain", ranked[1]["rationale"])

    def test_reviewer_swap_guard_accepts_only_runner_up(self):
        beat = {
            "beat_id": "b1",
            "chosen": {"file_path": "/media/primary.mp4", "duration_sec": 5, "source_frames": 120},
            "runner_ups": [
                {"file_path": "/media/alternate.mp4", "duration_sec": 8, "source_frames": 192},
                {"file_path": "/media/other.mp4", "duration_sec": 6, "source_frames": 144},
            ],
            "duration_sec": 4,
            "duration_frames": 96,
            "review_flags": [],
            "review_notes": [],
            "segments": [],
        }
        apply_review_response(beat, {
            "swap_to": "/media/alternate.mp4",
            "flags": ["era mismatch"],
            "notes": ["Alternate better fits the era."],
        })
        self.assertEqual("/media/alternate.mp4", beat["chosen"]["file_path"])
        self.assertEqual("/media/primary.mp4", beat["runner_ups"][0]["file_path"])

        apply_review_response(beat, {"swap_to": "/outside/not-a-candidate.mp4"})
        self.assertEqual("/media/alternate.mp4", beat["chosen"]["file_path"])
        self.assertIn("Rejected reviewer swap", beat["review_notes"][-1])

    def _fixture(self, root: Path):
        catalog_dir = root / "catalog"
        audio_dir = root / "audio"
        catalog_dir.mkdir()
        audio_dir.mkdir()
        clips = []
        for index, (name, description, keywords, duration) in enumerate(
            [
                ("sinner.mp4", "Jannik Sinner plays a Wimbledon forehand.", ["player-jannik-sinner", "slam-wimbledon", "shot-forehand"], 3.5),
                ("court.mp4", "A cinematic wide shot of a tennis court.", ["cinematic", "wide-shot", "court-hard"], 8.0),
                ("celebrate.mp4", "A player celebrates a trophy victory.", ["celebration", "trophy"], 5.0),
            ],
            1,
        ):
            path = catalog_dir / name
            path.touch()
            clips.append({
                "clip_id": f"TEN-{index:06d}",
                "relative_path": name,
                "clip_name": name,
                "duration_sec": duration,
                "description": description,
                "keywords": keywords,
                "players": [],
                "year": 2019 if index == 1 else None,
                "grand_slam": "slam-wimbledon" if index == 1 else None,
            })
        (catalog_dir / "catalog.json").write_text(json.dumps({"clips": clips}), encoding="utf-8")
        (root / "script.md").write_text(
            "# 1 Wimbledon 2019\nJannik Sinner finds the forehand. He takes the trophy.\n\n"
            "# 2 The numbers\nAn abstract pattern emerges from the statistics.",
            encoding="utf-8",
        )
        (audio_dir / "01_voice.wav").touch()
        (audio_dir / "02_voice.wav").touch()
        return root / "catalog" / "catalog.json", root / "script.md", audio_dir

    def _run_cli(self, root, include_audio=False, review=False, provider=None):
        catalog, script, audio = self._fixture(root)
        output_xml = root / "out" / "timeline.fcpxml"
        shotlist = root / "out" / "shots.md"
        draft = root / "out" / "draft.json"
        argv = [
            "--catalog", str(catalog), "--script", str(script), "--audio-dir", str(audio),
            "--output-fcpxml", str(output_xml), "--output-shotlist", str(shotlist),
            "--draft-json", str(draft), "--fps", "30",
        ]
        if include_audio:
            argv.append("--include-audio")
        if review:
            argv.append("--review")
        with patch(
            "clips_catalog.match_timeline.probe_duration_sec",
            side_effect=[10.003, 8.667],
        ):
            self.assertEqual(0, main(argv, reviewer_provider=provider))
        return output_xml, shotlist, draft

    def test_generated_xml_json_and_shotlist_without_review_or_audio(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            xml_path, shotlist_path, draft_path = self._run_cli(Path(temp_dir))
            root = ET.parse(xml_path).getroot()
            self.assertEqual("fcpxml", root.tag)
            self.assertFalse(any(asset.get("hasVideo") == "0" for asset in root.findall(".//asset")))
            self.assertTrue(all(
                media.get("src", "").startswith("file://")
                for media in root.findall(".//media-rep")
            ))
            self.assertTrue(all(
                "/" in clip.get("duration", "")
                for clip in root.findall(".//asset-clip")
            ))
            plan = json.loads(draft_path.read_text(encoding="utf-8"))
            self.assertEqual("not_requested", plan["review"]["status"])
            self.assertEqual(round((10.003 + 8.667) * 30), plan["total_frames"])
            self.assertTrue(all(beat["chosen"]["file_path"] for beat in plan["beats"]))
            self.assertIn("An abstract pattern emerges", shotlist_path.read_text(encoding="utf-8"))

    def test_generated_xml_includes_audio_and_review_noop_is_transparent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            xml_path, shotlist_path, draft_path = self._run_cli(
                Path(temp_dir), include_audio=True, review=True
            )
            root = ET.parse(xml_path).getroot()
            self.assertEqual(2, len([asset for asset in root.findall(".//asset") if asset.get("hasVideo") == "0"]))
            plan = json.loads(draft_path.read_text(encoding="utf-8"))
            self.assertEqual("skipped", plan["review"]["status"])
            self.assertIn("no provider is configured", plan["review"]["notes"][0])
            self.assertIn("no model review was performed", shotlist_path.read_text(encoding="utf-8"))

    def test_review_payload_has_candidates_and_rejects_unprovided_swap(self):
        def fake_provider(payload, model=None):
            self.assertIn("beat_text", payload)
            self.assertIn("duration_sec", payload)
            self.assertIn("file_path", payload["chosen"])
            self.assertIn("duration_sec", payload["chosen"])
            self.assertTrue(payload["runner_ups"])
            self.assertNotIn("media_bytes", payload)
            return {"swap_to": "/not-an-allowed-path.mp4", "flags": ["duration mismatch"]}

        with tempfile.TemporaryDirectory() as temp_dir:
            _, _, draft_path = self._run_cli(Path(temp_dir), review=True, provider=fake_provider)
            plan = json.loads(draft_path.read_text(encoding="utf-8"))
            self.assertEqual("completed", plan["review"]["status"])
            self.assertTrue(any("Rejected reviewer swap" in note for beat in plan["beats"] for note in beat["review_notes"]))
            self.assertTrue(any("duration mismatch" in beat["review_flags"] for beat in plan["beats"]))

    def test_missing_clip_paths_and_bad_probe_durations_fail_clearly(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = Path(temp_dir) / "catalog.json"
            catalog.write_text(json.dumps({"clips": [{"description": "no path"}]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "no usable existing clip paths"):
                load_clips(catalog, 24)

        failures = [
            subprocess.CalledProcessError(1, ["ffprobe"], stderr="bad media"),
            subprocess.CompletedProcess(args=[], returncode=0, stdout="NaN", stderr=""),
        ]
        for failure in failures:
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp_dir:
                media = Path(temp_dir) / "audio.wav"
                media.touch()
                patch_args = (
                    {"return_value": failure}
                    if isinstance(failure, subprocess.CompletedProcess)
                    else {"side_effect": failure}
                )
                with patch("clips_catalog.match_timeline.subprocess.run", **patch_args):
                    with self.assertRaises((RuntimeError, ValueError)):
                        probe_duration_sec(media)

    def _resolve_catalog(self, root, entries):
        media_root = root / "02_Cataloged"
        media_root.mkdir()
        records = []
        for index, entry in enumerate(entries, 1):
            relative_path = entry.get("relative_path", f"clip-{index}.mp4")
            disk_path = media_root / relative_path.removeprefix("02_Cataloged/")
            disk_path.parent.mkdir(parents=True, exist_ok=True)
            if entry.get("exists", True):
                disk_path.touch()
            records.append({
                key: value for key, value in entry.items()
                if key != "exists"
            } | {"relative_path": relative_path})
        catalog_path = root / "catalog.json"
        catalog_path.write_text(json.dumps({"clips": records}), encoding="utf-8")
        return catalog_path, media_root

    def test_resolve_cli_defaults_and_fixed_sample_ids(self):
        args = parse_args(["--script", "script.md"])
        self.assertEqual(DEFAULT_CATALOG, args.catalog)
        self.assertEqual("timeline_plan.json", args.plan_out)
        self.assertEqual(DEFAULT_LUA_OUT, args.lua_out)
        self.assertEqual("all", args.candidate_mode)
        self.assertEqual("all", parse_args(["--script", "script.md", "--all"]).candidate_mode)
        self.assertEqual("sample", parse_args(["--script", "script.md", "--sample"]).candidate_mode)
        with patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                parse_args(["--script", "script.md", "--sample", "--all"])
            with self.assertRaises(SystemExit):
                parse_args(["--from-plan", "approved.json", "--all"])

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            entries = [
                {"clip_id": clip_id, "relative_path": f"{clip_id}.mp4"}
                for clip_id in (*SAMPLE_CLIP_IDS, "TEN-999999")
            ]
            catalog, media_root = self._resolve_catalog(root, entries)
            candidates, missing = load_resolve_candidates(catalog, media_root, "sample")
            self.assertEqual(list(SAMPLE_CLIP_IDS), [candidate["clip_id"] for candidate in candidates])
            self.assertEqual([], missing)

    def test_resolve_media_path_prefix_and_missing_files_are_audited(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._resolve_catalog(root, [
                {"clip_id": "present", "relative_path": "02_Cataloged/player/clip.mp4"},
                {"clip_id": "missing", "relative_path": "missing.mp4", "exists": False},
            ])
            candidates, missing = load_resolve_candidates(catalog, media_root, "all")
            self.assertEqual(str((media_root / "player/clip.mp4").resolve()), candidates[0]["resolved_path"])
            self.assertEqual(
                [{"clip_id": "missing", "source_path": "missing.mp4",
                  "resolved_path": str((media_root / "missing.mp4").resolve()),
                  "exists_on_disk": False, "reason": "media file does not exist"}],
                missing,
            )

    def test_resolve_matching_blocks_adjacent_clip_and_applies_recent_and_streak_penalties(self):
        def candidate(clip_id, *, surface=None, tournament=None, stroke=None, angles=()):
            return {
                "clip_id": clip_id,
                "resolved_path": f"/media/{clip_id}.mp4",
                "player": None,
                "players": set(),
                "stroke": stroke,
                "strokes": {stroke} if stroke else set(),
                "tournament": tournament,
                "surface": surface,
                "duration_sec": 4.0,
                "tokens": set(),
                "angles": set(angles),
                "tags": set(),
            }

        repeated = candidate("repeat")
        self.assertEqual([], _rank_resolve_candidates("A neutral beat.", [repeated], [{"clip_id": "repeat"}]))

        repeat_penalty = _rank_resolve_candidates(
            "A neutral beat.",
            [repeated, candidate("other")],
            [{"clip_id": "repeat"}, {"clip_id": "other"}],
        )
        repeat = next(item for item in repeat_penalty if item["candidate"]["clip_id"] == "repeat")
        self.assertIn(
            "recent repeat with recency decay (1 in last 2 selections): -12",
            repeat["penalties"],
        )
        older_repeat = _rank_resolve_candidates(
            "A neutral beat.",
            [repeated, candidate("fresh")],
            [
                {"clip_id": "repeat"},
                {"clip_id": "older"},
                {"clip_id": "newer"},
                {"clip_id": "fresh"},
            ],
        )
        older = next(item for item in older_repeat if item["candidate"]["clip_id"] == "repeat")
        self.assertIn(
            "recent repeat with recency decay (1 in last 4 selections): -8",
            older["penalties"],
        )

        history = [
            {"clip_id": "hard-1", "surface": "hard", "tournament": "Wimbledon", "stroke": "forehand", "angles": {"wide-shot"}},
            {"clip_id": "hard-2", "surface": "hard", "tournament": "Wimbledon", "stroke": "forehand", "angles": {"wide-shot"}},
        ]
        ranked = _rank_resolve_candidates(
            "A neutral point.",
            [
                candidate("hard-next", surface="hard", tournament="Wimbledon", stroke="forehand", angles=("wide-shot",)),
                candidate("clay-other", surface="clay", tournament="French Open", stroke="backhand", angles=("close-up",)),
            ],
            history,
        )
        same = next(item for item in ranked if item["candidate"]["clip_id"] == "hard-next")
        self.assertIn("surface streak (3+ same surface while alternatives exist): -5", same["penalties"])
        self.assertIn("tournament streak (2+ same tournament while alternatives exist): -4", same["penalties"])
        self.assertIn("identical consecutive stroke tag: -2", same["penalties"])
        self.assertIn("identical consecutive angle tag (wide-shot): -2", same["penalties"])

    def test_resolve_low_score_does_not_prefer_generic_reaction(self):
        def candidate(clip_id, players=(), tags=(), tokens=()):
            return {
                "clip_id": clip_id,
                "resolved_path": f"/media/{clip_id}.mp4",
                "player": next(iter(players), None),
                "players": set(players),
                "stroke": None,
                "strokes": set(),
                "tournament": None,
                "surface": None,
                "duration_sec": 4.0,
                "tokens": set(tokens),
                "angles": set(),
                "tags": set(tags),
            }

        history = [
            {"clip_id": "sinner", "surface": None, "tournament": None, "stroke": None, "angles": set()},
            {"clip_id": "other", "surface": None, "tournament": None, "stroke": None, "angles": set()},
            {"clip_id": "sinner", "surface": None, "tournament": None, "stroke": None, "angles": set()},
            {"clip_id": "other", "surface": None, "tournament": None, "stroke": None, "angles": set()},
        ]
        player_ranked = _rank_resolve_candidates(
            "Sinner describes a neutral statistic.",
            [candidate("sinner", players=("jannik-sinner",)), candidate("generic")],
            history,
        )
        self.assertEqual("sinner", player_ranked[0]["candidate"]["clip_id"])

        broll_ranked = _rank_resolve_candidates(
            "An abstract statistic.",
            [candidate("ordinary"), candidate("reaction", tags=("reaction",))],
            [],
        )
        self.assertEqual("ordinary", broll_ranked[0]["candidate"]["clip_id"])

    def test_resolve_plan_has_exact_ordered_row_shape_and_is_written_before_lua(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._resolve_catalog(root, [
                {
                "clip_id": "TEN-000014",
                "relative_path": "02_Cataloged/sinner.mp4",
                "players": ["jannik-sinner"],
                "keywords": ["shot-forehand", "slam-wimbledon"],
                "tournament": "Wimbledon",
                "court_surface": ["court-grass"],
                "duration_sec": 5.25,
                },
                {"clip_id": "TEN-000011", "relative_path": "court.mp4", "keywords": ["b-roll"]},
                {"clip_id": "TEN-000003", "relative_path": "gone.mp4", "exists": False},
            ])
            script = root / "script.md"
            script.write_text("# Wimbledon\nSinner hits a forehand. An abstract statistic about the season.", encoding="utf-8")
            candidates, missing = load_resolve_candidates(catalog, media_root, "sample")
            plan = build_resolve_plan(
                script.read_text(encoding="utf-8"), candidates, missing,
                script, media_root, "sample",
            )
            self.assertEqual([1, 2], [row["beat_index"] for row in plan["beats"]])
            self.assertTrue(all(tuple(row) == RESOLVE_PLAN_FIELDS for row in plan["beats"]))
            self.assertEqual(
                ["TEN-000003", "TEN-000013", "TEN-000016", "TEN-000018"],
                [item["clip_id"] for item in plan["missing_candidates"]],
            )

            plan_path = root / "plan.json"
            lua_path = root / "out" / "timeline.lua"

            def assert_plan_precedes_lua(rows, output):
                self.assertTrue(plan_path.is_file())
                self.assertEqual(lua_path, output)

            with patch("clips_catalog.match_timeline.write_resolve_lua", side_effect=assert_plan_precedes_lua):
                self.assertEqual(0, main([
                    "--script", str(script), "--catalog", str(catalog),
                    "--media-root", str(media_root), "--all",
                    "--plan-out", str(plan_path), "--lua-out", str(lua_path),
                ]))
            saved = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual([1, 2], [row["beat_index"] for row in saved["beats"]])

    def test_from_plan_bypasses_scoring_and_skips_missing_media(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            media_root = root / "02_Cataloged"
            media_root.mkdir()
            existing = media_root / 'quoted" clip.mp4'
            existing.touch()
            rows = [
                {
                    "beat_index": index,
                    "beat_text": "Approved beat.",
                    "clip_id": f"TEN-{index:06d}",
                    "resolved_path": str(path),
                    "player": None,
                    "stroke": None,
                    "tournament": None,
                    "surface": None,
                    "duration_sec": 4.0,
                    "match_score": 1.0,
                    "penalties_applied": [],
                    "exists_on_disk": True,
                }
                for index, path in enumerate([existing, media_root / "missing.mp4"], 1)
            ]
            plan_path = root / "approved.json"
            plan_path.write_text(json.dumps({"beats": rows}), encoding="utf-8")
            lua_path = root / "timeline.lua"
            with patch("clips_catalog.match_timeline._rank_resolve_candidates", side_effect=AssertionError):
                with patch("sys.stderr"):
                    self.assertEqual(0, main([
                        "--from-plan", str(plan_path),
                        "--media-root", str(media_root),
                        "--lua-out", str(lua_path),
                    ]))
            lua = lua_path.read_text(encoding="utf-8")
            self.assertIn('quoted\\" clip.mp4', lua)
            self.assertNotIn("missing.mp4", lua)
            self.assertIn('timelineFrameRate = "24"', lua)
            self.assertIn('timelineResolutionWidth = "1920"', lua)
            self.assertIn("CreateEmptyTimeline", lua)
            self.assertIn("pool:ImportMedia({clip.path})", lua)
            self.assertIn("recordFrame = cursor", lua)
            self.assertIn('print("FAILED: import " .. clip.path)', lua)
            self.assertIn('print("FAILED: append " .. clip.path)', lua)

    def test_no_media_still_writes_auditable_plan_and_does_not_write_lua(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._resolve_catalog(root, [
                {"clip_id": "TEN-000014", "relative_path": "missing.mp4", "exists": False},
            ])
            script = root / "script.md"
            script.write_text("A tennis point.", encoding="utf-8")
            plan_path = root / "plan.json"
            lua_path = root / "timeline.lua"
            with patch("sys.stderr"):
                self.assertEqual(2, main([
                    "--script", str(script),
                    "--catalog", str(catalog),
                    "--media-root", str(media_root),
                    "--all",
                    "--plan-out", str(plan_path),
                    "--lua-out", str(lua_path),
                ]))
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertFalse(lua_path.exists())
            self.assertFalse(plan["beats"][0]["exists_on_disk"])
            self.assertIsNone(plan["beats"][0]["clip_id"])
            self.assertEqual(["TEN-000014"], [item["clip_id"] for item in plan["missing_candidates"]])

    def test_from_plan_rejects_rows_outside_the_exact_approved_shape(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            media_root = root / "02_Cataloged"
            media_root.mkdir()
            plan_path = root / "invalid.json"
            plan_path.write_text(json.dumps({"beats": [{"beat_index": 1, "unexpected": True}]}), encoding="utf-8")
            lua_path = root / "timeline.lua"
            with patch("sys.stderr"):
                self.assertEqual(2, main([
                    "--from-plan", str(plan_path),
                    "--media-root", str(media_root),
                    "--lua-out", str(lua_path),
                ]))
            self.assertFalse(lua_path.exists())

    def _plan_row(self, path, **overrides):
        row = {
            "beat_index": 1, "beat_text": "Approved beat.", "clip_id": "TEN-000001",
            "resolved_path": str(path), "player": None, "stroke": None, "tournament": None,
            "surface": None, "duration_sec": 4.0, "match_score": 1.0,
            "penalties_applied": [], "exists_on_disk": True,
        }
        row.update(overrides)
        return row

    def _plan_for(self, root, records, script_text="Sinner hits a forehand."):
        catalog, media_root = self._resolve_catalog(root, records)
        script = root / "script.md"
        script.write_text(script_text, encoding="utf-8")
        candidates, missing = load_resolve_candidates(catalog, media_root, "all")
        return build_resolve_plan(script_text, candidates, missing, script, media_root, "all")

    def test_resolve_prefers_clip_that_fits_estimated_beat_duration(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "a-long", "relative_path": "long.mp4", "players": ["jannik-sinner"], "duration_sec": 30},
                {"clip_id": "b-short", "relative_path": "short.mp4", "players": ["jannik-sinner"], "duration_sec": 1},
                {"clip_id": "z-fit", "relative_path": "fit.mp4", "players": ["jannik-sinner"], "duration_sec": 4},
            ], "Sinner calmly explains how this match changed his entire career.")
            self.assertEqual("z-fit", plan["beats"][0]["clip_id"])
            self.assertEqual(4.0, plan["beats"][0].get("target_duration_sec"))

    def test_explicit_player_and_event_conflicts_lose_to_matching_player(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "wrong", "relative_path": "wrong.mp4", "players": ["jannik-sinner"],
                 "grand_slam": "slam-wimbledon", "court_surface": ["court-grass"], "year": 2022,
                 "description": "A trophy title win on the court."},
                {"clip_id": "correct", "relative_path": "correct.mp4", "players": ["carlos-alcaraz"]},
            ], "Alcaraz wins the title on clay at Roland Garros in 2024.")
            self.assertEqual("correct", plan["beats"][0]["clip_id"])

    def test_explicit_conflicts_are_worse_than_unknown_metadata(self):
        cases = [
            ("Alcaraz wins.", {"players": ["jannik-sinner"]}),
            ("A clay court match.", {"court_surface": ["court-grass"]}),
            ("A Roland Garros match.", {"grand_slam": "slam-wimbledon"}),
            ("The 2024 match.", {"year": 2022}),
        ]
        for beat, metadata in cases:
            with self.subTest(beat=beat), tempfile.TemporaryDirectory() as temp_dir:
                plan = self._plan_for(Path(temp_dir), [
                    {"clip_id": "a-conflict", "relative_path": "wrong.mp4", **metadata},
                    {"clip_id": "z-unknown", "relative_path": "unknown.mp4"},
                ], beat)
                self.assertEqual("z-unknown", plan["beats"][0]["clip_id"])

    def test_surface_conflict_is_found_after_indoor_tag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "a-grass", "relative_path": "grass.mp4",
                 "court_surface": ["court-indoor", "court-grass"]},
                {"clip_id": "z-unknown", "relative_path": "unknown.mp4"},
            ], "A clay court match.")
            self.assertEqual("z-unknown", plan["beats"][0]["clip_id"])

    def test_return_of_serve_description_does_not_create_serve_stroke(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._resolve_catalog(root, [{
                "clip_id": "return", "relative_path": "return.mp4",
                "actions": ["shot-return"], "description": "A return of serve.",
            }])
            candidates, _ = load_resolve_candidates(catalog, media_root, "all")
            self.assertEqual({"return"}, candidates[0]["strokes"])

    def test_learned_player_alias_is_recognized_in_script(self):
        self.assertIn("auger-aliassime", beat_features("Aliassime hits a forehand.")["entities"])

    def test_multiword_player_alias_accepts_spaces(self):
        self.assertIn("alex-de-minaur", beat_features("De Minaur wins.")["entities"])

    def test_discarded_clip_is_not_a_candidate_even_if_file_exists(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._resolve_catalog(root, [
                {"clip_id": "trash", "relative_path": "trash.mp4", "discarded": True},
                {"clip_id": "keep", "relative_path": "keep.mp4"},
            ])
            candidates, _ = load_resolve_candidates(catalog, media_root, "all")
            self.assertEqual(["keep"], [candidate["clip_id"] for candidate in candidates])

    def test_low_score_plan_explicitly_flags_no_good_match(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "generic", "relative_path": "generic.mp4", "keywords": ["b-roll"]},
            ], "An abstract statistic.")
            self.assertTrue(any("no good match" in note for note in plan["beats"][0]["penalties_applied"]))

    def test_quality_flags_penalize_uncertain_clips(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "a-uncertain", "relative_path": "uncertain.mp4",
                 "metadata": {"players": ["jannik-sinner"], "confidence": "low", "needs_review": True}},
                {"clip_id": "z-clean", "relative_path": "clean.mp4",
                 "metadata": {"players": ["jannik-sinner"], "confidence": "high", "needs_review": False}},
            ], "Sinner plays a match.")
            self.assertEqual("z-clean", plan["beats"][0]["clip_id"])

    def test_matching_year_is_preferred_over_unknown_year(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "a-unknown", "relative_path": "unknown.mp4"},
                {"clip_id": "z-year", "relative_path": "year.mp4", "metadata": {"year": 2024}},
            ], "The 2024 match.")
            self.assertEqual("z-year", plan["beats"][0]["clip_id"])

    def test_first_beat_prefers_structured_cinematic_hook(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "a-plain", "relative_path": "plain.mp4"},
                {"clip_id": "z-cinematic", "relative_path": "cinematic.mp4",
                 "metadata": {"cinematic": True}},
            ], "A surprising moment.")
            self.assertEqual("z-cinematic", plan["beats"][0]["clip_id"])

    def test_explicit_energy_and_slow_motion_use_structured_metadata(self):
        cases = [
            ("An intense point.", {"pacing": "fast-pace", "is_quick_cuts": True}),
            ("A slow motion point.", {"format": "slowmo"}),
        ]
        for beat, metadata in cases:
            with self.subTest(beat=beat), tempfile.TemporaryDirectory() as temp_dir:
                plan = self._plan_for(Path(temp_dir), [
                    {"clip_id": "a-plain", "relative_path": "plain.mp4"},
                    {"clip_id": "z-fit", "relative_path": "fit.mp4", "metadata": metadata},
                ], beat)
                self.assertEqual("z-fit", plan["beats"][0]["clip_id"])

    def test_scarce_player_stroke_clip_is_reserved_for_later_beat(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "a-backhand", "relative_path": "one.mp4",
                 "players": ["jannik-sinner"], "actions": ["shot-backhand"]},
                {"clip_id": "z-general", "relative_path": "two.mp4",
                 "players": ["jannik-sinner"], "actions": ["rally"]},
            ], "Sinner plays a point. Sinner hits a backhand.")
            self.assertEqual(["z-general", "a-backhand"], [row["clip_id"] for row in plan["beats"]])

    def test_old_clip_reuse_is_penalized_beyond_recent_history(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._resolve_catalog(root, [
                {"clip_id": "a-used", "relative_path": "used.mp4"},
                {"clip_id": "z-fresh", "relative_path": "fresh.mp4"},
            ])
            candidates, _ = load_resolve_candidates(catalog, media_root, "all")
            history = [{"clip_id": "a-used"}] + [{"clip_id": f"other-{n}"} for n in range(4)]
            ranked = _rank_resolve_candidates("A neutral point.", candidates, history)
            self.assertEqual("z-fresh", ranked[0]["candidate"]["clip_id"])

    def test_legacy_scoring_penalizes_wrong_named_player(self):
        clips = []
        for path, player in (("/tmp/a.mp4", "jannik-sinner"), ("/tmp/z.mp4", "")):
            clip = {
                "file_path": path, "duration_sec": 4.0, "source_frames": 96,
                "description": "", "keywords": [], "players": [player] if player else [],
                "year": None, "grand_slam": None, "actions": [],
            }
            clip["features"] = clip_features(clip)
            clips.append(clip)
        self.assertEqual("/tmp/z.mp4", score_candidates("Alcaraz plays.", 2.0, clips, {})[0]["file_path"])

    def test_description_mention_does_not_override_structured_player_conflict(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._resolve_catalog(root, [
                {"clip_id": "wrong", "relative_path": "wrong.mp4",
                 "players": ["jannik-sinner"], "description": "Sinner discusses Alcaraz."},
            ])
            candidates, _ = load_resolve_candidates(catalog, media_root, "all")
            ranked = _rank_resolve_candidates("Alcaraz plays.", candidates, [])
            self.assertIn("player mismatch: -35", ranked[0]["penalties"])
            clip = {"file_path": "/tmp/wrong.mp4", "duration_sec": 4.0, "source_frames": 96,
                    "description": "Sinner discusses Alcaraz.", "keywords": [],
                    "players": ["jannik-sinner"], "year": None, "grand_slam": None, "actions": []}
            clip["features"] = clip_features(clip)
            self.assertLess(score_candidates("Alcaraz plays.", 2, [clip], {})[0]["score"], 0)

    def test_unknown_duration_is_penalized_relative_to_slightly_long_clip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "a-unknown", "relative_path": "unknown.mp4"},
                {"clip_id": "z-known", "relative_path": "known.mp4", "duration_sec": 2.1},
            ], "A point.")
            self.assertEqual("z-known", plan["beats"][0]["clip_id"])

    def test_fcpxml_and_resolve_use_same_scoring_for_same_clip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            record = {"clip_id": "clip", "relative_path": "clip.mp4",
                      "players": ["jannik-sinner"], "description": "Sinner hits a backhand.",
                      "actions": ["shot-backhand"], "duration_sec": 4.0}
            catalog, media_root = self._resolve_catalog(root, [record])
            candidates, _ = load_resolve_candidates(catalog, media_root, "all")
            text = "Sinner hits a backhand."
            resolve_score = _rank_resolve_candidates(text, candidates, [])[0]["score"]
            clip = {"file_path": candidates[0]["resolved_path"], "duration_sec": 4.0,
                    "source_frames": 96, "description": record["description"], "keywords": [],
                    "players": record["players"], "year": None, "grand_slam": None,
                    "actions": record["actions"]}
            clip["features"] = clip_features(clip)
            legacy = score_candidates(text, 1.6, [clip], {})
            self.assertEqual(round(resolve_score, 3), legacy[0]["score"])

    def test_bad_learned_aliases_warn_and_keep_builtin_matching(self):
        from clips_catalog import player_names
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "aliases.json"
            path.write_text("{bad json", encoding="utf-8")
            with patch.object(player_names, "ALIASES_PATH", path), patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertIn("carlos-alcaraz", beat_features("Alcaraz plays.")["entities"])
            self.assertIn("warning", stderr.getvalue().lower())

    def test_legacy_features_do_not_infer_serve_from_return_description(self):
        features = clip_features({
            "description": "A return of serve.", "keywords": [], "players": [],
            "actions": ["shot-return"], "year": None, "grand_slam": None,
        })
        self.assertIn("shot-return", features["actions"])
        self.assertNotIn("shot-serve", features["actions"])

    def test_approved_plan_preserves_trim_when_generating_lua(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            media = root / "clip.mp4"
            media.touch()
            row = self._plan_row(media, description=None, target_duration_sec=4.0, duration_sec=10.0)
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps({"beats": [row]}), encoding="utf-8")
            output = root / "timeline.lua"
            self.assertEqual(0, main([
                "--from-plan", str(plan_path), "--media-root", str(root), "--lua-out", str(output),
            ]))
            lua = output.read_text(encoding="utf-8")
            self.assertIn("targetDuration = 4.0", lua)
            self.assertIn("sourceDuration = 10.0", lua)
            self.assertIn('GetClipProperty("FPS")', lua)
            self.assertIn("startFrame = ", lua)
            self.assertIn("endFrame = ", lua)

    def test_plan_row_description_comes_from_selected_catalog_record(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [{
                "clip_id": "TEN-000014", "relative_path": "sinner.mp4",
                "players": ["jannik-sinner"], "keywords": ["shot-forehand"],
                "description": "  Jannik Sinner hits a forehand.  ",
            }])
            self.assertEqual("Jannik Sinner hits a forehand.", plan["beats"][0]["description"])

    def test_plan_row_description_is_null_when_missing_or_empty(self):
        for extra in ({}, {"description": ""}, {"description": "   "}):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as temp_dir:
                plan = self._plan_for(Path(temp_dir), [{
                    "clip_id": "TEN-000014", "relative_path": "sinner.mp4",
                    "players": ["jannik-sinner"], **extra,
                }])
                self.assertIn("description", plan["beats"][0])
                self.assertIsNone(plan["beats"][0]["description"])

    def test_unresolved_plan_row_has_null_description(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = self._plan_for(Path(temp_dir), [
                {"clip_id": "TEN-000014", "relative_path": "missing.mp4", "exists": False,
                 "description": "ignored"},
            ])
            self.assertIn("description", plan["beats"][0])
            self.assertIsNone(plan["beats"][0]["description"])

    def test_from_plan_accepts_legacy_null_and_string_description_but_not_other_types(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            media_root = root / "02_Cataloged"
            media_root.mkdir()
            clip = media_root / "clip.mp4"
            clip.touch()
            lua_path = root / "timeline.lua"

            def run(row):
                plan_path = root / "p.json"
                plan_path.write_text(json.dumps({"beats": [row]}), encoding="utf-8")
                lua_path.unlink(missing_ok=True)
                with patch("sys.stderr"):
                    code = main(["--from-plan", str(plan_path), "--media-root", str(media_root),
                                 "--lua-out", str(lua_path)])
                return code

            self.assertEqual(0, run(self._plan_row(clip)))
            self.assertEqual(0, run(self._plan_row(clip, description=None)))
            secret = "Unique description text"
            self.assertEqual(0, run(self._plan_row(clip, description=secret)))
            self.assertNotIn(secret, lua_path.read_text(encoding="utf-8"))
            for bad in (5, ["x"], {"a": 1}, True):
                self.assertEqual(2, run(self._plan_row(clip, description=bad)))
                self.assertFalse(lua_path.exists())
            self.assertEqual(2, run(self._plan_row(clip, extra_field=1)))

    def test_generated_lua_does_not_include_description(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            catalog, media_root = self._resolve_catalog(root, [{
                "clip_id": "TEN-000014", "relative_path": "sinner.mp4",
                "players": ["jannik-sinner"], "description": "Distinctive catalog sentence.",
            }])
            script = root / "script.md"
            script.write_text("Sinner hits a forehand.", encoding="utf-8")
            plan_path, lua_path = root / "plan.json", root / "t.lua"
            self.assertEqual(0, main(["--script", str(script), "--catalog", str(catalog),
                                      "--media-root", str(media_root), "--all",
                                      "--plan-out", str(plan_path), "--lua-out", str(lua_path)]))
            saved = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual("Distinctive catalog sentence.", saved["beats"][0]["description"])
            self.assertNotIn("Distinctive", lua_path.read_text(encoding="utf-8"))


def _cand(clip_id, tags=(), description=None, player=None):
    return {
        "clip_id": clip_id, "resolved_path": f"/media/{clip_id}.mp4", "player": player,
        "players": {player} if player else set(), "stroke": None, "strokes": set(),
        "tournament": None, "description": description, "surface": None, "duration_sec": 4.0,
        "tokens": set(), "angles": set(), "tags": set(tags),
    }


class IntentRankingTests(unittest.TestCase):
    def test_keyword_intent_beats_description_intent(self):
        keyword = _intent_adjustment("Show the trophy ceremony", _cand("a", tags={"trophy"}))[0]
        described = _intent_adjustment("Show the trophy ceremony", _cand("b", description="The trophy"))[0]
        self.assertEqual(clip_intent.POSITIVE_KEYWORD, keyword)
        self.assertEqual(clip_intent.POSITIVE_DESCRIPTION, described)
        ranked = _rank_resolve_candidates(
            "Show the trophy ceremony", [_cand("b", tags={"forehand"}), _cand("a", tags={"trophy"})], []
        )
        self.assertEqual("a", ranked[0]["candidate"]["clip_id"])
        self.assertGreaterEqual(ranked[0]["score"] - ranked[1]["score"], clip_intent.POSITIVE_KEYWORD)

    def test_negative_intent_penalizes_excluded_type(self):
        delta, notes = _intent_adjustment("A wide shot, not a close-up", _cand("a", tags={"close-up"}))
        self.assertEqual(-clip_intent.NEGATIVE_PENALTY, delta)
        self.assertIn("intent mismatch", notes[0])

    def test_statistic_beat_avoids_reaction_only_clip(self):
        delta, notes = _intent_adjustment("He won 14 titles", _cand("a", tags={"reaction", "close-up"}))
        self.assertEqual(-clip_intent.MISMATCH_PENALTY, delta)
        self.assertEqual([], _intent_adjustment("He won 14 titles", _cand("b", tags={"rally"}))[1])

    def test_same_player_streak_penalty_only_when_player_not_named(self):
        history = [_cand("x", player="p"), _cand("y", player="p")]
        ranked = _rank_resolve_candidates("An abstract idea", [_cand("z", player="p")], history)
        self.assertTrue(any("same-player streak" in note for note in ranked[0]["penalties"]))
        named = _rank_resolve_candidates(
            "Sinner ponders", [{**_cand("z", player="jannik-sinner"), "players": {"jannik-sinner"}}],
            [_cand("x", player="jannik-sinner"), _cand("y", player="jannik-sinner")],
        )
        self.assertFalse(any("same-player streak" in note for note in named[0]["penalties"]))

    def test_ranking_is_deterministic_stable_and_offline(self):
        candidates = [_cand("b"), _cand("a"), _cand("c")]
        with patch.dict(os.environ, {}, clear=True):
            first = _rank_resolve_candidates("Abstract thought", candidates, [])
            second = _rank_resolve_candidates("Abstract thought", candidates, [])
        self.assertEqual([i["candidate"]["clip_id"] for i in first], [i["candidate"]["clip_id"] for i in second])
        self.assertEqual(["a", "b", "c"], sorted(i["candidate"]["clip_id"] for i in first))

    def test_no_adjacent_repeat_across_plan_and_schema_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            plan, _ = World(Path(temp)).build()
        ids = [row["clip_id"] for row in plan["beats"]]
        self.assertTrue(all(a != b for a, b in zip(ids, ids[1:])))
        self.assertTrue(all(set(row) == set(RESOLVE_PLAN_FIELDS) for row in plan["beats"]))


class AiReviewFlowTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("GEMINI_API_KEY", None)
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.world = World(self.root)
        self.plan_path = self.root / "plan.json"
        self.lua_path = self.root / "t.lua"
        patcher = patch("clips_catalog.ai_section_review.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_main(self, *extra, hook=None, script=True):
        argv = ["--catalog", str(self.world.catalog), "--media-root", str(self.world.media_root),
                "--plan-out", str(self.plan_path), "--lua-out", str(self.lua_path)]
        if script:
            argv = ["--script", str(self.world.script_path), "--all", *argv]
        with patch("sys.stderr", new_callable=io.StringIO):
            return main([*argv, *extra], ai_hook=hook)

    def good_hook(self):
        plan, _ = self.world.build()
        mapping = self.world.valid_choices(plan)
        return lambda payload, model: proposal_for(payload, mapping)

    def test_normal_run_writes_ai_review_before_lua(self):
        def check(rows, output):
            self.assertTrue(self.plan_path.is_file())
            self.assertIn("ai_review", json.loads(self.plan_path.read_text(encoding="utf-8")))

        with patch("clips_catalog.match_timeline.write_resolve_lua", side_effect=check):
            self.assertEqual(0, self.run_main(hook=self.good_hook()))
        saved = json.loads(self.plan_path.read_text(encoding="utf-8"))
        self.assertEqual("applied", saved["ai_review"]["status"])
        self.assertEqual(1, saved["version"])

    def test_ai_failure_still_exits_zero_with_deterministic_rows(self):
        def failing(payload, model):
            raise RuntimeError("boom")

        with patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(0, self.run_main(hook=failing))
        self.assertIn("WARNING: AI review", stdout.getvalue())
        saved = json.loads(self.plan_path.read_text(encoding="utf-8"))
        baseline, _ = self.world.build()
        self.assertEqual(baseline["beats"], saved["beats"])
        self.assertEqual("failed", saved["ai_review"]["status"])

    def test_no_key_and_no_hook_falls_back_with_missing_credentials(self):
        self.assertEqual(0, self.run_main())
        saved = json.loads(self.plan_path.read_text(encoding="utf-8"))
        self.assertEqual("missing_credentials", saved["ai_review"]["sections"][0]["error_category"])

    def test_there_is_no_ai_opt_out_flag(self):
        with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
            parse_args(["--script", "a.md", "--no-ai"])

    def write_saved_plan(self, **overrides):
        plan, _ = self.world.build()
        mapping = self.world.valid_choices(plan)
        self.run_main(hook=lambda p, m: proposal_for(p, mapping))
        saved = json.loads(self.plan_path.read_text(encoding="utf-8"))
        saved.update(overrides)
        self.plan_path.write_text(json.dumps(saved), encoding="utf-8")
        self.lua_path.unlink()
        return saved

    def test_rerun_uses_fresh_deterministic_baseline_not_saved_ai_rows(self):
        saved = self.write_saved_plan()
        baseline, _ = self.world.build()
        self.assertNotEqual(baseline["beats"], saved["beats"])
        out = self.root / "new.json"

        def failing(payload, model):
            raise RuntimeError("down")

        with patch("sys.stderr", new_callable=io.StringIO):
            code = main(["--ai-review-plan", str(self.plan_path), "--catalog", str(self.world.catalog),
                         "--plan-out", str(out), "--lua-out", str(self.lua_path)], ai_hook=failing)
        self.assertEqual(0, code)
        rerun = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(baseline["beats"], rerun["beats"])
        self.assertEqual("failed", rerun["ai_review"]["status"])
        self.assertTrue(self.lua_path.is_file())
        self.assertEqual(saved["beats"], json.loads(self.plan_path.read_text(encoding="utf-8"))["beats"])

    def rerun(self, *extra, hook=None):
        with patch("sys.stderr", new_callable=io.StringIO):
            return main(["--ai-review-plan", str(self.plan_path), "--catalog", str(self.world.catalog),
                         "--plan-out", str(self.root / "out.json"), "--lua-out", str(self.lua_path), *extra],
                        ai_hook=hook)

    def test_rerun_success_overwrites_only_when_same_path(self):
        self.write_saved_plan()
        self.assertEqual(0, self.rerun(hook=self.good_hook()))
        self.assertEqual("applied", json.loads((self.root / "out.json").read_text())["ai_review"]["status"])
        before = self.plan_path.read_text()
        self.assertEqual(before, self.plan_path.read_text())
        self.lua_path.unlink()
        self.assertEqual(0, self.rerun("--plan-out", str(self.plan_path), hook=self.good_hook()))

    def test_rerun_refuses_changed_or_missing_script_and_writes_nothing(self):
        self.write_saved_plan()
        self.world.script_path.write_text(AI_SCRIPT + "Another beat.\n", encoding="utf-8")
        self.assertEqual(2, self.rerun(hook=self.good_hook()))
        self.assertFalse((self.root / "out.json").exists() or self.lua_path.exists())
        self.world.script_path.unlink()
        self.assertEqual(2, self.rerun(hook=self.good_hook()))
        self.assertFalse((self.root / "out.json").exists() or self.lua_path.exists())

    def test_rerun_accepts_plan_without_ai_review_and_honors_overrides(self):
        saved = self.write_saved_plan()
        del saved["ai_review"]
        self.plan_path.write_text(json.dumps(saved), encoding="utf-8")
        self.world.script_path.write_text(AI_SCRIPT, encoding="utf-8")
        self.assertEqual(0, self.rerun("--all", hook=self.good_hook()))
        out = json.loads((self.root / "out.json").read_text())
        self.assertEqual("all", out["selection_mode"])

    def test_rerun_defaults_to_recorded_catalog_and_override_wins(self):
        saved = self.write_saved_plan()
        self.assertEqual(str(self.world.catalog.resolve()), saved["catalog"])
        out = self.root / "out.json"
        with patch("sys.stderr", new_callable=io.StringIO):
            code = main(["--ai-review-plan", str(self.plan_path), "--plan-out", str(out),
                         "--lua-out", str(self.lua_path)], ai_hook=self.good_hook())
        self.assertEqual(0, code)
        self.assertEqual(saved["catalog"], json.loads(out.read_text())["catalog"])
        other = self.root / "other.json"
        other.write_bytes(self.world.catalog.read_bytes())
        with patch("sys.stderr", new_callable=io.StringIO):
            main(["--ai-review-plan", str(self.plan_path), "--catalog", str(other), "--plan-out", str(out),
                  "--lua-out", str(self.lua_path)], ai_hook=self.good_hook())
        self.assertEqual(str(other.resolve()), json.loads(out.read_text())["catalog"])

    def test_rerun_requires_catalog_when_plan_lacks_one(self):
        saved = self.write_saved_plan()
        del saved["catalog"]
        self.plan_path.write_text(json.dumps(saved), encoding="utf-8")
        out = self.root / "out.json"
        with patch("sys.stderr", new_callable=io.StringIO):
            code = main(["--ai-review-plan", str(self.plan_path), "--plan-out", str(out),
                         "--lua-out", str(self.lua_path)], ai_hook=self.good_hook())
        self.assertEqual(2, code)
        self.assertFalse(out.exists())

    def test_rerun_cannot_combine_with_from_plan(self):
        with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
            parse_args(["--ai-review-plan", "a.json", "--from-plan", "b.json"])

    def test_from_plan_and_lua_ignore_ai_review_block(self):
        saved = self.write_saved_plan()
        saved["ai_review"]["sections"][0]["ai_choices"][0]["rationale"] = "SENTINEL-RATIONALE"
        with_block = self.root / "with.json"
        without = self.root / "without.json"
        with_block.write_text(json.dumps(saved), encoding="utf-8")
        legacy = {key: value for key, value in saved.items() if key != "ai_review"}
        for row in legacy["beats"]:
            row.pop("description")
        without.write_text(json.dumps(legacy), encoding="utf-8")
        outputs = []
        for plan in (with_block, without):
            lua = self.root / f"{plan.stem}.lua"
            with patch("sys.stderr", new_callable=io.StringIO):
                self.assertEqual(0, main(["--from-plan", str(plan), "--media-root", str(self.world.media_root),
                                          "--lua-out", str(lua)]))
            outputs.append(lua.read_text(encoding="utf-8"))
        self.assertEqual(outputs[0], outputs[1])
        self.assertNotIn("SENTINEL", outputs[0])


class VisualIntentPlanTests(unittest.TestCase):
    def test_legacy_row_without_visual_intent_loads_and_bad_value_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            world = World(root)
            candidates, missing = load_resolve_candidates(world.catalog, world.media_root, "all")
            plan = build_resolve_plan(
                "# Hook\nSinner lifts the trophy in celebration. Look at this chart of title totals here.\n",
                candidates, missing, world.script_path, world.media_root, "all",
            )
            self.assertEqual("emotional", plan["beats"][0]["visual_intent"])
            self.assertEqual("graphic", plan["beats"][1]["visual_intent"])
            plan_path = root / "plan.json"
            # Current-main shape: placeholder/subject fields, no visual_intent.
            legacy = json.loads(json.dumps(plan))
            for row in legacy["beats"]:
                del row["visual_intent"]
            plan_path.write_text(json.dumps(legacy), encoding="utf-8")
            usable, warnings = load_approved_plan(plan_path, world.media_root)
            self.assertEqual([], warnings)
            self.assertIsNone(usable[0]["visual_intent"])
            # Null is valid; a non-vocabulary value is not.
            legacy["beats"][0]["visual_intent"] = None
            plan_path.write_text(json.dumps(legacy), encoding="utf-8")
            load_approved_plan(plan_path, world.media_root)
            legacy["beats"][0]["visual_intent"] = "banana"
            plan_path.write_text(json.dumps(legacy), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid visual_intent"):
                load_approved_plan(plan_path, world.media_root)

    def test_shot_list_shows_visual_intent(self):
        beat = {
            "beat_id": "b1", "start_sec": 0.0, "end_sec": 2.0, "duration_sec": 2.0,
            "script_text": "Sinner lifts the trophy.", "chosen": None,
            "placeholder": "manual", "placeholder_reason": "manual footage",
            "intended_subject": "jannik-sinner", "visual_intent": "emotional",
            "runner_ups": [], "review_flags": [], "review_notes": [],
            "in_sec": 0, "out_sec": 2.0,
        }
        shot_list = write_shot_list([beat], {"status": "not_requested", "notes": []}, 24)
        self.assertIn("**Visual intent:** emotional", shot_list)
        self.assertIn("**Intended subject:** jannik-sinner", shot_list)


class PlaceholderAndSubjectTests(unittest.TestCase):
    def test_placeholder_detection_kinds_and_conservative_none(self):
        players = {"jannik-sinner"}
        self.assertEqual("chart", detect_placeholder("Look at this chart.", players, set())[0])
        self.assertEqual("injury", detect_placeholder("He was sidelined with a wrist injury.", players, set())[0])
        self.assertEqual("blind_hook", detect_placeholder(
            "Player A has seven Grand Slams.", players, set(), is_first_beat=True)[0])
        self.assertIsNone(detect_placeholder("Player A has seven Grand Slams.", players, set()))
        self.assertEqual("historical", detect_placeholder(
            "Agassi did it in 1999.", players, set())[0])
        self.assertIsNone(detect_placeholder("Sinner did it in 1999.", players, set()))
        self.assertEqual("named_match", detect_placeholder(
            "That Wimbledon final turned on one point.", players, set())[0])
        self.assertIsNone(detect_placeholder(
            "That Wimbledon final turned on one point.", players, {"slam-wimbledon"}))
        # Aggregate stats without chart language stay matched (rule 4).
        self.assertIsNone(detect_placeholder("He is winning 90% of his service games.", players, set()))

    def test_plan_placeholder_rows_subjects_and_lua_gap(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            world = World(root)
            script = (
                "# Fritz\nTaylor Fritz is relentless. His serve is carrying him. "
                "Look at this chart of hold percentage. He was sidelined with an injury.\n"
            )
            candidates, missing = load_resolve_candidates(world.catalog, world.media_root, "all")
            plan = build_resolve_plan(script, candidates, missing, world.script_path, world.media_root, "all")
            rows = plan["beats"]
            self.assertEqual("taylor-fritz", rows[1]["intended_subject"])
            self.assertEqual("chart", rows[2]["placeholder"])
            self.assertEqual("graphic", rows[2]["visual_intent"])
            self.assertEqual([], plan["qa_corrections"])
            self.assertIsNone(rows[2]["clip_id"])
            self.assertEqual("injury", rows[3]["placeholder"])
            self.assertTrue(all(set(row) == set(RESOLVE_PLAN_FIELDS) for row in rows))
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            usable, warnings = load_approved_plan(plan_path, world.media_root)
            self.assertEqual([], warnings)
            self.assertEqual("chart", usable[2]["placeholder"])
            lua_path = root / "out.lua"
            write_resolve_lua(usable, lua_path)
            lua = lua_path.read_text(encoding="utf-8")
            self.assertIn('placeholder = "chart"', lua)
            self.assertIn("PLACEHOLDER", lua)
            self.assertIn("local cursor = timeline:GetStartFrame()", lua)
            self.assertIn("cursor = cursor + gapFrames", lua)
            # Don fills the placeholder by hand; it then loads as a normal row.
            filled = json.loads(plan_path.read_text(encoding="utf-8"))
            filled["beats"][2]["clip_id"] = "TEN-000001"
            filled["beats"][2]["resolved_path"] = str(world.media_root / "TEN-000001.mp4")
            filled["beats"][2]["exists_on_disk"] = True
            plan_path.write_text(json.dumps(filled), encoding="utf-8")
            usable, _ = load_approved_plan(plan_path, world.media_root)
            self.assertEqual("TEN-000001", usable[2]["clip_id"])

    def test_pronoun_beat_ranking_uses_inherited_subject(self):
        sinner = _cand("sinner", player="jannik-sinner")
        alcaraz = _cand("alcaraz", player="carlos-alcaraz")
        ranked = _rank_resolve_candidates(
            "His serve is carrying him.", [alcaraz, sinner], [], subject="jannik-sinner",
        )
        self.assertEqual("sinner", ranked[0]["candidate"]["clip_id"])
        wrong = next(item for item in ranked if item["candidate"]["clip_id"] == "alcaraz")
        self.assertTrue(any("player mismatch" in note for note in wrong["penalties"]))

    def test_comparison_alternation_and_benchmark_non_flip(self):
        tracker = SubjectTracker()
        beats = [
            "Alcaraz has seven titles.", "Sinner has seven titles.",
            "Alcaraz won the hard courts.", "Sinner won the clay.",
            "He is ahead on one measure.", "He is ahead on another.",
        ]
        tracker.start_section(beats)
        subjects = [tracker.intended_subject(text) for text in beats]
        self.assertEqual(
            ["carlos-alcaraz", "jannik-sinner", "carlos-alcaraz",
             "jannik-sinner", "carlos-alcaraz", "jannik-sinner"],
            subjects,
        )
        tracker = SubjectTracker()
        beats = [
            "Mensik is the chaos engine.", "His numbers are terrifying.",
            "Isner finished his career at 78.8%.", "His serve can swing a match.",
            "Mensik is still nineteen.",
        ]
        tracker.start_section(beats)
        subjects = [tracker.intended_subject(text) for text in beats]
        self.assertEqual(
            ["jakub-mensik", "jakub-mensik", "john-isner", "jakub-mensik", "jakub-mensik"],
            subjects,
        )

    def test_fragment_sentences_group_with_neighboring_beat(self):
        self.assertEqual(
            ["Quick question. What actually makes someone the best server this year?"],
            split_beats("Quick question. What actually makes someone the best server this year?"),
        )
        self.assertEqual(
            ["He has won six straight meetings against the field. Six."],
            split_beats("He has won six straight meetings against the field. Six."),
        )
        # Short but concrete/visual or named beats stay their own beats.
        self.assertEqual(
            ["Sinner lifts the trophy.", "The crowd erupts."],
            split_beats("Sinner lifts the trophy. The crowd erupts."),
        )

    def test_list_sentence_is_one_beat(self):
        beats = split_beats(
            "Semifinals at Indian Wells, Miami, Monte-Carlo, and Shanghai, "
            "plus finals in Madrid and Turin."
        )
        self.assertEqual(1, len(beats))

    def test_trophy_beats_alternate_moment_types(self):
        def candidate(clip_id, moment_types):
            return {
                "clip_id": clip_id, "resolved_path": f"/media/{clip_id}.mp4",
                "player": "taylor-fritz", "players": {"taylor-fritz"},
                "stroke": None, "strokes": set(), "tournament": None,
                "surface": None, "duration_sec": 6.0, "tokens": set(),
                "angles": set(), "tags": set(), "moment_types": set(moment_types),
                "shot_types": set(), "tones": set(), "style_actions": set(),
            }
        candidates = [
            candidate("a-win", {"winning-moment"}),
            candidate("b-win", {"winning-moment"}),
            candidate("c-lift", {"trophy-lift"}),
        ]
        first = _rank_resolve_candidates("Fritz finally has a title this season.", candidates, [])
        history = [first[0]["candidate"]]
        second = _rank_resolve_candidates(
            "Another trophy followed soon after for him.", candidates, history,
        )
        self.assertNotEqual(
            first[0]["candidate"]["moment_types"],
            second[0]["candidate"]["moment_types"],
        )

    def test_archetype_tone_prefers_matching_clip(self):
        def candidate(clip_id, tones):
            return {
                "clip_id": clip_id, "resolved_path": f"/media/{clip_id}.mp4",
                "player": "jakub-mensik", "players": {"jakub-mensik"},
                "stroke": None, "strokes": set(), "tournament": None,
                "surface": None, "duration_sec": 6.0, "tokens": set(),
                "angles": set(), "tags": set(), "moment_types": set(),
                "shot_types": set(), "tones": set(tones), "style_actions": set(),
            }
        ranked = _rank_resolve_candidates(
            "Mensik is volatile, a chaos engine nobody can solve yet.",
            [candidate("a-controlled", {"controlled"}),
             candidate("z-volatile", {"volatile"})],
            [],
        )
        self.assertEqual("z-volatile", ranked[0]["candidate"]["clip_id"])

    def test_fresh_clip_beats_perfect_repeat(self):
        def candidate(clip_id, strokes):
            return {
                "clip_id": clip_id, "resolved_path": f"/media/{clip_id}.mp4",
                "player": "jannik-sinner", "players": {"jannik-sinner"},
                "stroke": next(iter(strokes), None), "strokes": set(strokes),
                "tournament": None, "surface": None, "duration_sec": 6.0,
                "tokens": set(), "angles": set(), "tags": set(),
                "moment_types": set(), "shot_types": set(), "tones": set(),
                "style_actions": set(),
            }
        perfect = candidate("a-perfect", {"backhand"})
        fresh = candidate("z-fresh", set())
        history = [
            {"clip_id": "a-perfect"}, {"clip_id": "other"},
        ]
        ranked = _rank_resolve_candidates(
            "Sinner hits a backhand winner down the line.",
            [perfect, fresh], history,
        )
        self.assertEqual("z-fresh", ranked[0]["candidate"]["clip_id"])



if __name__ == "__main__":
    unittest.main()
