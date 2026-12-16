import json
import csv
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
    gemini_response_schema,
    main,
    parse_args,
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

    def test_description_prompt_and_schema_require_names_for_identified_players(self):
        instruction = "explicitly name every player identified in players"
        self.assertIn(instruction, TAGGING_PROMPT)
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
            "players": ["sinner", "alcaraz"],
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
            json.dumps(self.valid_payload())
        )
        keywords = build_keywords(analysis)
        self.assertIn("slam-wimbledon", keywords)
        self.assertIn("cinematic", keywords)
        self.assertIn("quick-cuts", keywords)
        self.assertEqual(len(keywords), len(set(keywords)))

    def test_rebuild_record_supports_missing_grand_slam(self):
        record = {"metadata": self.valid_payload(grand_slam=None)}
        keywords = rebuild_keywords_from_record(record)
        self.assertNotIn("slam-wimbledon", keywords)
        self.assertFalse(any(keyword.startswith("slam-") for keyword in keywords))

    def test_sync_only_rebuilds_catalog_and_metadata_csv(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            library = Path(temp_dir)
            metadata = self.valid_payload()
            catalog = {
                "version": 1,
                "clips": [{
                    "clip_id": "TEN-000001",
                    "clip_name": "TEN-000001_sample.mp4",
                    "description": "Preserve me",
                    "grand_slam": "slam-wimbledon",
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
            ):
                main()

            updated = json.loads((library / "catalog.json").read_text(encoding="utf-8"))
            record = updated["clips"][0]
            self.assertEqual("Preserve me", record["description"])
            self.assertIn("slam-wimbledon", record["keywords"])
            self.assertIn("cinematic", record["keywords"])

            with (library / "metadata.csv").open(
                "r",
                encoding="utf-8",
                newline="",
            ) as csv_file:
                rows = list(csv.DictReader(csv_file))
            self.assertEqual(1, len(rows))
            self.assertIn("slam-wimbledon", rows[0]["Keywords"])


if __name__ == "__main__":
    unittest.main()
