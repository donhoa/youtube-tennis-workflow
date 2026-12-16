import json
import unittest

from pydantic import ValidationError

from clips_catalog.tag_clips import ClipMetadata, gemini_response_schema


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


if __name__ == "__main__":
    unittest.main()
