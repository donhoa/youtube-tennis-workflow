import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from clips_catalog.match_timeline import (
    Section,
    allocate_frames,
    apply_review_response,
    beat_features,
    clip_features,
    load_clips,
    main,
    match_beats,
    pair_sections_and_audio,
    parse_script,
    probe_duration_sec,
    score_candidates,
    split_beats,
)


class TimelineMatcherTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
