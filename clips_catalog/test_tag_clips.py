import io
import json
import csv
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from clips_catalog.tag_clips import (
    ClipMetadata,
    GeminiClipAnalysis,
    GrandSlam,
    TAGGING_PROMPT,
    build_keywords,
    get_clip_duration_sec,
    gemini_response_schema,
    main,
    normalize_player_slug,
    parse_analysis,
    parse_args,
    populate_clip_durations,
    process_library,
    rebuild_keywords_from_record,
)


class ModelDefaultTests(unittest.TestCase):
    def test_cli_defaults_to_gemini_3_5_flash_lite_and_allows_override(self):
        with patch("sys.argv", ["tag_clips.py", "--library-dir", "/tmp/library"]):
            self.assertEqual("gemini-3.5-flash-lite", parse_args().model)

        with patch(
            "sys.argv",
            ["tag_clips.py", "--library-dir", "/tmp/library", "--model", "custom-model"],
        ):
            self.assertEqual("custom-model", parse_args().model)

    def test_force_durations_is_available_without_population_opt_in(self):
        with patch(
            "sys.argv",
            ["tag_clips.py", "--library-dir", "/tmp/library", "--force-durations"],
        ):
            self.assertTrue(parse_args().force_durations)

        with patch(
            "sys.argv",
            ["tag_clips.py", "--library-dir", "/tmp/library", "--populate-durations"],
        ):
            with self.assertRaises(SystemExit):
                parse_args()


class BatchSizeTests(unittest.TestCase):
    def run_batch(self, clip_count, batch_size, analyze_side_effect=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        library = Path(temp.name)
        source_dir = library / "01_Unprocessed"
        source_dir.mkdir()
        for i in range(clip_count):
            (source_dir / f"clip_{i}.mp4").write_bytes(f"clip {i}".encode())
        metadata = GeminiClipAnalysis.model_validate_json(
            json.dumps({
                "is_quick_cuts": False, "pacing": "medium-pace", "format": "single-shot",
                "cinematic": False, "hero_shot": False, "framing": [], "players": [],
                "court_surface": [], "setting": [], "actions": [], "year": None,
                "description": "A rally.", "confidence": "high", "needs_review": False,
            })
        )
        out = io.StringIO()
        with patch("clips_catalog.tag_clips.create_client"), patch(
            "clips_catalog.tag_clips.analyze_clip",
            side_effect=analyze_side_effect or [metadata] * clip_count,
        ), patch("clips_catalog.tag_clips.get_clip_duration_sec", return_value=1.0), patch(
            "sys.stdout", out
        ):
            try:
                process_library(library, "m", pause=0, max_retries=0, batch_size=batch_size)
            finally:
                self.output = out.getvalue()
        remaining = len(list(source_dir.iterdir()))
        catalog = json.loads((library / "catalog.json").read_text(encoding="utf-8"))
        return len(catalog["clips"]), remaining

    def test_validation_failure_skips_clip_without_aborting_batch(self):
        bad = ValidationError.from_exception_data("GeminiClipAnalysis", [])
        good = GeminiClipAnalysis.model_validate_json(json.dumps({
            "is_quick_cuts": False, "pacing": "medium-pace", "format": "single-shot",
            "cinematic": False, "hero_shot": False, "framing": [], "players": [],
            "court_surface": [], "setting": [], "actions": [], "year": None,
            "description": "A rally.", "confidence": "high", "needs_review": False,
        }))
        tagged, remaining = self.run_batch(3, 0, analyze_side_effect=[good, bad, good])
        self.assertEqual((2, 1), (tagged, remaining))
        self.assertIn("Processed this run: 2. Remaining in 01_Unprocessed: 1.", self.output)
        self.assertIn("clip_1.mp4", self.output)

    def test_cli_default_is_50_and_negative_rejected(self):
        with patch("sys.argv", ["tag_clips.py", "--library-dir", "/tmp/library"]):
            self.assertEqual(50, parse_args().batch_size)
        with patch("sys.argv", ["tag_clips.py", "--library-dir", "/tmp/l", "--batch-size", "0"]):
            self.assertEqual(0, parse_args().batch_size)
        with patch("sys.argv", ["tag_clips.py", "--library-dir", "/tmp/l", "--batch-size", "-1"]):
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                parse_args()

    def test_batch_limits_clips_and_reports_remaining(self):
        tagged, remaining = self.run_batch(5, 2)
        self.assertEqual((2, 3), (tagged, remaining))
        self.assertIn("Processed this run: 2. Remaining in 01_Unprocessed: 3.", self.output)
        self.assertIn("Rerun", self.output)

    def test_zero_batch_processes_everything(self):
        tagged, remaining = self.run_batch(3, 0)
        self.assertEqual((3, 0), (tagged, remaining))
        self.assertIn("All clips are tagged.", self.output)

    def test_failed_clip_aborts_loudly_and_stays_in_inbox(self):
        with self.assertRaises(RuntimeError):
            self.run_batch(3, 2, analyze_side_effect=RuntimeError("boom"))


class DurationPostPassTests(unittest.TestCase):
    def valid_metadata(self):
        return {
            "is_quick_cuts": False,
            "pacing": "medium-pace",
            "format": "single-shot",
            "cinematic": False,
            "hero_shot": False,
            "framing": [],
            "players": [],
            "court_surface": [],
            "setting": [],
            "actions": [],
            "description": "A tennis player prepares to serve.",
            "confidence": "high",
            "needs_review": False,
        }

    def test_get_clip_duration_rounds_ffprobe_output(self):
        result = subprocess.CompletedProcess(args=[], returncode=0, stdout="12.345\n", stderr="")
        with patch("clips_catalog.tag_clips.subprocess.run", return_value=result) as run:
            self.assertEqual(12.35, get_clip_duration_sec(Path("clip.mp4")))
        run.assert_called_once_with(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                "clip.mp4",
            ],
            capture_output=True,
            text=True,
            check=True,
        )

    def test_get_clip_duration_returns_none_for_unavailable_or_corrupt_media(self):
        failures = [
            FileNotFoundError("ffprobe not found"),
            subprocess.CalledProcessError(1, ["ffprobe"]),
            subprocess.CompletedProcess(args=[], returncode=0, stdout="not-a-duration", stderr=""),
        ]
        for failure in failures:
            with self.subTest(failure=failure):
                patch_options = (
                    {"return_value": failure}
                    if isinstance(failure, subprocess.CompletedProcess)
                    else {"side_effect": failure}
                )
                with patch("clips_catalog.tag_clips.subprocess.run", **patch_options):
                    self.assertIsNone(get_clip_duration_sec(Path("clip.mp4")))

    def test_post_pass_skips_existing_duration_unless_forced(self):
        library = Path("/library")
        catalog = {
            "clips": [
                {"relative_path": "clip.mp4", "duration_sec": 4.25},
                {"relative_path": "missing.mp4"},
            ]
        }
        with patch(
            "clips_catalog.tag_clips.get_clip_duration_sec",
            return_value=8.5,
        ) as get_duration:
            self.assertTrue(populate_clip_durations(catalog, library))
        get_duration.assert_called_once_with(library / "missing.mp4")
        self.assertEqual(4.25, catalog["clips"][0]["duration_sec"])
        self.assertEqual(8.5, catalog["clips"][1]["duration_sec"])

        with patch(
            "clips_catalog.tag_clips.get_clip_duration_sec",
            return_value=9.75,
        ) as get_duration:
            self.assertTrue(populate_clip_durations(catalog, library, force=True))
        self.assertEqual(2, get_duration.call_count)
        self.assertEqual(9.75, catalog["clips"][0]["duration_sec"])

    def test_cli_populates_catalog_and_exports_duration_column_with_blank_failures(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            library = Path(temp_dir)
            catalog = {
                "version": 1,
                "clips": [
                    {
                        "clip_id": "TEN-000001",
                        "clip_name": "one.mp4",
                        "relative_path": "02_Cataloged/_unassigned/one.mp4",
                        "metadata": self.valid_metadata(),
                    },
                    {
                        "clip_id": "TEN-000002",
                        "clip_name": "two.mp4",
                        "relative_path": "02_Cataloged/_unassigned/two.mp4",
                        "metadata": self.valid_metadata(),
                    },
                ],
            }
            (library / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
            ffprobe_results = [
                subprocess.CompletedProcess(args=[], returncode=0, stdout="10.126\n", stderr=""),
                subprocess.CalledProcessError(1, ["ffprobe"]),
            ]

            with patch(
                "sys.argv",
                ["tag_clips.py", "--library-dir", str(library)],
            ), patch(
                "clips_catalog.tag_clips.subprocess.run",
                side_effect=ffprobe_results,
            ) as run:
                main()

            self.assertEqual(
                (library / "02_Cataloged/_unassigned/one.mp4").resolve(),
                Path(run.call_args_list[0].args[0][-1]),
            )
            updated = json.loads((library / "catalog.json").read_text(encoding="utf-8"))
            self.assertEqual(10.13, updated["clips"][0]["duration_sec"])
            self.assertIsNone(updated["clips"][1]["duration_sec"])
            with (library / "metadata.csv").open(encoding="utf-8", newline="") as csv_file:
                reader = csv.DictReader(csv_file)
                self.assertEqual(
                    ["Clip Name", "Keywords", "Description", "Duration (s)", "Year"],
                    reader.fieldnames,
                )
                rows = list(reader)
            self.assertEqual("10.13", rows[0]["Duration (s)"])
            self.assertEqual("", rows[1]["Duration (s)"])

    def test_post_pass_does_not_rewrite_catalog_when_nothing_changes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            library = Path(temp_dir)
            catalog = {
                "version": 1,
                "clips": [{
                    "clip_id": "TEN-000001",
                    "clip_name": "one.mp4",
                    "relative_path": "one.mp4",
                    "duration_sec": 4.0,
                    "metadata": self.valid_metadata(),
                }],
            }
            (library / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")
            with patch(
                "sys.argv",
                ["tag_clips.py", "--library-dir", str(library)],
            ), patch("clips_catalog.tag_clips.get_clip_duration_sec") as get_duration, patch(
                "clips_catalog.tag_clips.atomic_write_json"
            ) as write_catalog:
                main()
            get_duration.assert_not_called()
            write_catalog.assert_not_called()


class GeminiResponseSchemaTests(unittest.TestCase):
    def test_schema_omits_gemini_unsupported_additional_properties(self):
        schema = gemini_response_schema()

        def schema_has_additional_properties(value):
            if isinstance(value, dict):
                return "additionalProperties" in value or any(
                    schema_has_additional_properties(child) for child in value.values()
                )
            if isinstance(value, list):
                return any(schema_has_additional_properties(child) for child in value)
            return False

        self.assertFalse(schema_has_additional_properties(schema))
        self.assertEqual(
            ["fast-pace", "medium-pace", "calm-pace"],
            schema["$defs"]["Pacing"]["enum"],
        )

    def test_pydantic_still_rejects_extra_fields_and_invalid_enum_values(self):
        payload = {
            "is_quick_cuts": False,
            "pacing": "medium-pace",
            "format": "single-shot",
            "cinematic": False,
            "hero_shot": False,
            "framing": ["wide-shot"],
            "players": ["alcaraz"],
            "court_surface": ["court-clay"],
            "setting": ["grand-slam"],
            "actions": ["shot-forehand"],
            "description": "Alcaraz hits a forehand.",
            "confidence": "high",
            "needs_review": False,
        }

        ClipMetadata.model_validate_json(json.dumps(payload))

        with self.assertRaises(ValidationError):
            ClipMetadata.model_validate_json(json.dumps({**payload, "unexpected": True}))

        invalid_enum = {**payload, "pacing": "unrecognized-pace"}
        with self.assertRaises(ValidationError):
            ClipMetadata.model_validate_json(json.dumps(invalid_enum))

    def test_year_prompt_requires_clear_four_digit_visual_evidence(self):
        self.assertIn("four-digit year is explicitly visible or unmistakable", TAGGING_PROMPT)
        self.assertIn("Return year null when it is uncertain or not shown", TAGGING_PROMPT)

    def test_description_prompt_and_schema_require_names_for_identified_players(self):
        instruction = "explicitly name every player identified in players"
        self.assertIn(instruction, TAGGING_PROMPT)
        self.assertIn("full lowercase player names", TAGGING_PROMPT)
        self.assertIn("jannik sinner", TAGGING_PROMPT)
        self.assertIn("generic phrasing only when players is empty", TAGGING_PROMPT)

        schema_description = (
            GeminiClipAnalysis.model_json_schema()["properties"]["description"]["description"]
        )
        self.assertIn(instruction, schema_description.lower())
        self.assertIn("generic phrasing only when players is empty", schema_description.lower())

        payload = {
            "is_quick_cuts": False,
            "pacing": "medium-pace",
            "format": "single-shot",
            "cinematic": False,
            "hero_shot": False,
            "framing": ["wide-shot"],
            "players": ["jannik sinner", "carlos alcaraz"],
            "court_surface": ["court-clay"],
            "setting": ["on-court"],
            "actions": ["shot-forehand"],
            "description": "Jannik Sinner hits a forehand as Carlos Alcaraz moves across the clay court.",
            "confidence": "high",
            "needs_review": False,
        }
        analysis = GeminiClipAnalysis.model_validate_json(json.dumps(payload))
        self.assertIn("Jannik Sinner", analysis.description)
        self.assertIn("Carlos Alcaraz", analysis.description)


class PlayerSlugTests(unittest.TestCase):
    def test_normalizes_full_names_and_alias_variants(self):
        cases = {
            "Jannik Sinner": "jannik-sinner",
            " Carlos   Alcaraz ": "carlos-alcaraz",
            "novak djokovic": "novak-djokovic",
            "De Minaur": "alex-de-minaur",
            "deminaur": "alex-de-minaur",
            "unknown player": "unknown-player",
        }
        for name, slug in cases.items():
            with self.subTest(name=name):
                self.assertEqual(slug, normalize_player_slug(name))

    def test_live_analysis_accepts_full_lowercase_names_and_builds_canonical_keywords(self):
        metadata = GeminiClipAnalysis.model_validate_json(
            json.dumps({
                "is_quick_cuts": False,
                "pacing": "medium-pace",
                "format": "single-shot",
                "cinematic": False,
                "hero_shot": False,
                "framing": [],
                "players": ["jannik sinner", "carlos alcaraz"],
                "court_surface": [],
                "setting": [],
                "actions": [],
                "description": "Jannik Sinner hits a forehand as Carlos Alcaraz watches.",
                "confidence": "high",
                "needs_review": False,
            })
        )
        self.assertIn("player-jannik-sinner", build_keywords(metadata))
        self.assertIn("player-carlos-alcaraz", build_keywords(metadata))

    def test_live_processing_routes_by_normalized_player_slug(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            library = Path(temp_dir)
            source_dir = library / "01_Unprocessed"
            source_dir.mkdir()
            (source_dir / "sample.mp4").write_bytes(b"test clip")
            metadata = GeminiClipAnalysis.model_validate_json(
                json.dumps({
                    "is_quick_cuts": False,
                    "pacing": "medium-pace",
                    "format": "single-shot",
                    "cinematic": False,
                    "hero_shot": False,
                    "framing": [],
                    "players": ["sinner"],
                    "court_surface": [],
                    "setting": [],
                    "actions": [],
                    "year": 2019,
                    "description": "Jannik Sinner prepares to serve.",
                    "confidence": "high",
                    "needs_review": False,
                })
            )
            with patch("clips_catalog.tag_clips.create_client"), patch(
                "clips_catalog.tag_clips.analyze_clip", return_value=metadata
            ), patch(
                "clips_catalog.tag_clips.get_clip_duration_sec",
                return_value=18.75,
            ) as get_duration:
                process_library(library, "test-model", pause=0, max_retries=0)

            catalog = json.loads((library / "catalog.json").read_text(encoding="utf-8"))
            record = catalog["clips"][0]
            self.assertEqual(18.75, record["duration_sec"])
            get_duration.assert_called_once_with(
                library / "02_Cataloged/jannik-sinner/TEN-000001_sample.mp4"
            )
            self.assertEqual(2019, record["year"])
            self.assertEqual(2019, record["metadata"]["year"])
            self.assertEqual(["jannik-sinner"], record["metadata"]["players"])
            self.assertEqual("02_Cataloged/jannik-sinner/TEN-000001_sample.mp4", record["relative_path"])
            self.assertIn("player-jannik-sinner", record["keywords"])
            self.assertIn("year-2019", record["keywords"])


class GrandSlamAndKeywordTests(unittest.TestCase):
    def valid_payload(self, **overrides):
        payload = {
            "is_quick_cuts": True,
            "pacing": "fast-pace",
            "format": "single-shot",
            "cinematic": True,
            "hero_shot": True,
            "grand_slam": "slam-wimbledon",
            "framing": ["wide-shot", "wide-shot"],
            "players": ["alcaraz", "alcaraz"],
            "court_surface": ["court-grass"],
            "setting": ["grand-slam"],
            "actions": ["shot-forehand", "celebration"],
            "description": "Alcaraz hits a forehand and celebrates.",
            "confidence": "high",
            "needs_review": False,
        }
        payload.update(overrides)
        return payload

    def test_year_is_optional_nullable_and_bounded(self):
        year_schema = GeminiClipAnalysis.model_json_schema()["properties"]["year"]
        integer_schema, null_schema = year_schema["anyOf"]
        self.assertEqual({"type": "integer", "minimum": 1950, "maximum": 2100}, integer_schema)
        self.assertEqual({"type": "null"}, null_schema)
        self.assertNotIn("year", GeminiClipAnalysis.model_json_schema()["required"])

        earliest = GeminiClipAnalysis.model_validate_json(
            json.dumps(self.valid_payload(year=1950))
        )
        latest = GeminiClipAnalysis.model_validate_json(
            json.dumps(self.valid_payload(year=2100))
        )
        self.assertEqual(1950, earliest.year)
        self.assertEqual(2100, latest.year)
        self.assertIsNone(
            GeminiClipAnalysis.model_validate_json(
                json.dumps(self.valid_payload(year=None))
            ).year
        )
        missing_year = self.valid_payload()
        missing_year.pop("year", None)
        self.assertIsNone(
            GeminiClipAnalysis.model_validate_json(json.dumps(missing_year)).year
        )

        for year in (1949, 2101, True, 2019.0):
            with self.subTest(year=year), self.assertRaises(ValidationError):
                GeminiClipAnalysis.model_validate_json(
                    json.dumps(self.valid_payload(year=year))
                )

    def test_grand_slam_enum_and_nullable_compatibility(self):
        analysis = GeminiClipAnalysis.model_validate_json(
            json.dumps(self.valid_payload())
        )
        self.assertEqual(GrandSlam.WIMBLEDON, analysis.grand_slam)

        legacy = GeminiClipAnalysis.model_validate_json(
            json.dumps(self.valid_payload(grand_slam=None))
        )
        self.assertIsNone(legacy.grand_slam)

        no_grand_slam_key = self.valid_payload()
        del no_grand_slam_key["grand_slam"]
        self.assertIsNone(
            GeminiClipAnalysis.model_validate_json(
                json.dumps(no_grand_slam_key)
            ).grand_slam
        )

    def test_build_keywords_includes_grand_slam_and_deduplicates(self):
        analysis = GeminiClipAnalysis.model_validate_json(
            json.dumps(self.valid_payload(year=2019))
        )
        keywords = build_keywords(analysis)
        self.assertIn("slam-wimbledon", keywords)
        self.assertIn("year-2019", keywords)
        self.assertIn("cinematic", keywords)
        self.assertIn("quick-cuts", keywords)
        self.assertEqual(len(keywords), len(set(keywords)))

    def test_rebuild_record_supports_missing_grand_slam(self):
        record = {"metadata": self.valid_payload(grand_slam=None)}
        keywords = rebuild_keywords_from_record(record)
        self.assertNotIn("slam-wimbledon", keywords)
        self.assertFalse(any(keyword.startswith("slam-") for keyword in keywords))

    def test_sync_only_rebuilds_catalog_and_populates_duration_automatically(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            library = Path(temp_dir)
            metadata = self.valid_payload(players=["alcaraz", "sinner"])
            catalog = {
                "version": 1,
                "clips": [{
                    "clip_id": "TEN-000001",
                    "clip_name": "TEN-000001_sample.mp4",
                    "relative_path": "02_Cataloged/_unassigned/TEN-000001_sample.mp4",
                    "description": "Preserve me",
                    "grand_slam": "slam-wimbledon",
                    "players": ["alcaraz", "sinner"],
                    "year": 2018,
                    "metadata": metadata,
                }],
            }
            (library / "catalog.json").write_text(
                json.dumps(catalog),
                encoding="utf-8",
            )

            with patch(
                "sys.argv",
                ["tag_clips.py", "--library-dir", str(library), "--sync-only"],
            ), patch(
                "clips_catalog.tag_clips.get_clip_duration_sec",
                return_value=13.42,
            ) as get_duration:
                main()

            updated = json.loads((library / "catalog.json").read_text(encoding="utf-8"))
            record = updated["clips"][0]
            self.assertEqual(13.42, record["duration_sec"])
            get_duration.assert_called_once_with(
                (library / "02_Cataloged/_unassigned/TEN-000001_sample.mp4").resolve()
            )
            self.assertEqual("Preserve me", record["description"])
            self.assertEqual(["carlos-alcaraz", "jannik-sinner"], record["players"])
            self.assertEqual(["carlos-alcaraz", "jannik-sinner"], record["metadata"]["players"])
            self.assertEqual(2018, record["year"])
            self.assertIn("slam-wimbledon", record["keywords"])
            self.assertIn("year-2018", record["keywords"])
            self.assertIn("player-carlos-alcaraz", record["keywords"])
            self.assertIn("player-jannik-sinner", record["keywords"])
            self.assertNotIn("player-alcaraz", record["keywords"])
            self.assertIn("cinematic", record["keywords"])

            with (library / "metadata.csv").open(
                "r",
                encoding="utf-8",
                newline="",
            ) as csv_file:
                rows = list(csv.DictReader(csv_file))
            self.assertEqual(1, len(rows))
            self.assertIn("slam-wimbledon", rows[0]["Keywords"])
            self.assertEqual("2018", rows[0]["Year"])

    def test_sync_only_supports_missing_and_null_years_and_migrates_metadata_year(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            library = Path(temp_dir)
            legacy_metadata = self.valid_payload(grand_slam=None)
            legacy_metadata.pop("year", None)
            null_metadata = self.valid_payload(grand_slam=None, year=None)
            catalog = {
                "version": 1,
                "clips": [
                    {
                        "clip_id": "TEN-000001",
                        "clip_name": "legacy.mp4",
                        "metadata": legacy_metadata,
                    },
                    {
                        "clip_id": "TEN-000002",
                        "clip_name": "null.mp4",
                        "year": None,
                        "metadata": null_metadata,
                    },
                    {
                        "clip_id": "TEN-000003",
                        "clip_name": "metadata-year.mp4",
                        "metadata": self.valid_payload(grand_slam=None, year=2020),
                    },
                ],
            }
            (library / "catalog.json").write_text(json.dumps(catalog), encoding="utf-8")

            with patch(
                "sys.argv",
                ["tag_clips.py", "--library-dir", str(library), "--sync-only"],
            ):
                main()

            updated = json.loads((library / "catalog.json").read_text(encoding="utf-8"))
            self.assertIsNone(updated["clips"][0]["year"])
            self.assertIsNone(updated["clips"][1]["year"])
            self.assertEqual(2020, updated["clips"][2]["year"])
            self.assertNotIn("year-", " ".join(updated["clips"][0]["keywords"]))
            self.assertNotIn("year-", " ".join(updated["clips"][1]["keywords"]))
            self.assertIn("year-2020", updated["clips"][2]["keywords"])
            with (library / "metadata.csv").open(
                "r",
                encoding="utf-8",
                newline="",
            ) as csv_file:
                rows = list(csv.DictReader(csv_file))
            self.assertEqual(["", "", "2020"], [row["Year"] for row in rows])


if __name__ == "__main__":
    unittest.main()


class ParseAnalysisTests(unittest.TestCase):
    def data(self, **overrides):
        base = {
            "is_quick_cuts": False, "pacing": "medium-pace", "format": "single-shot",
            "cinematic": False, "hero_shot": False, "framing": [], "players": [],
            "court_surface": [], "setting": [], "actions": ["shot-return"], "year": None,
            "description": "A player stretches wide.", "confidence": "high", "needs_review": False,
        }
        base.update(overrides)
        return base

    def test_missing_return_of_serve_is_repaired(self):
        result = parse_analysis(self.data())
        self.assertEqual("Return of serve: A player stretches wide.", result.description)

    def test_existing_phrase_is_untouched(self):
        text = "A player hits a return of serve."
        self.assertEqual(text, parse_analysis(self.data(description=text)).description)

    def test_other_validation_errors_still_raise(self):
        with self.assertRaises(ValidationError):
            parse_analysis(self.data(description="One. Two. Three. return of serve."))
