import copy
import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from clips_catalog import ai_section_review as ai
from clips_catalog.match_timeline import (
    RESOLVE_PLAN_FIELDS,
    _rank_resolve_candidates,
    build_resolve_plan,
    build_section_map,
    load_resolve_candidates,
)

SCRIPT = (
    "# Hook\nSinner lifts the trophy. The crowd erupts.\n"
    "# Body\nZverev hits a backhand. A forehand winner.\n"
)
CLIPS = [
    ("TEN-000001", "jannik-sinner", ["trophy", "cinematic"], "Sinner lifting the trophy"),
    ("TEN-000002", "alexander-zverev", ["shot-backhand"], "Zverev backhand"),
    ("TEN-000003", "carlos-alcaraz", ["crowd"], "Crowd in the stands"),
    ("TEN-000004", "novak-djokovic", ["shot-forehand"], "Djokovic forehand"),
    ("TEN-000005", "rafael-nadal", ["rally"], "Nadal rally"),
]


class World:
    def __init__(self, root: Path):
        self.root = root
        self.media_root = root / "02_Cataloged"
        self.media_root.mkdir()
        records = []
        for clip_id, player, keywords, description in CLIPS:
            (self.media_root / f"{clip_id}.mp4").touch()
            records.append({
                "clip_id": clip_id, "relative_path": f"{clip_id}.mp4", "players": [player],
                "keywords": keywords, "description": description, "duration_sec": 4.0,
            })
        self.catalog = root / "catalog.json"
        self.catalog.write_text(json.dumps({"clips": records}), encoding="utf-8")
        self.script_path = root / "script.md"
        self.script_path.write_text(SCRIPT, encoding="utf-8")
        self.rules_root = root / "rules"
        self.rules_root.mkdir()

    def build(self):
        candidates, missing = load_resolve_candidates(self.catalog, self.media_root, "all")
        plan = build_resolve_plan(SCRIPT, candidates, missing, self.script_path, self.media_root, "all")
        return plan, candidates

    def review(self, hook, plan=None, candidates=None, **kwargs):
        if plan is None:
            plan, candidates = self.build()
        sleeps = []
        ai.review_plan(plan, SCRIPT, candidates, self.media_root, hook, self.rules_root,
                       sleep=sleeps.append, **kwargs)
        return plan, sleeps

    def valid_choices(self, plan):
        baseline = [row["clip_id"] for row in plan["beats"]]
        ids = [clip[0] for clip in CLIPS]
        first = [c for c in ids if c != baseline[2]][:2]
        second = [c for c in ids if c != first[-1]][:2]
        return {"section-001": first, "section-002": second}


def proposal_for(payload, mapping):
    section = payload["target_section"]
    ids = mapping[section["section_id"]]
    return {
        "section_id": section["section_id"],
        "beats": [
            {"beat_index": beat["beat_index"], "clip_id": clip_id, "rationale": "because"}
            for beat, clip_id in zip(section["beats"], ids)
        ],
        "rules_report": [{"rule": "r", "applied": True, "reason": "ok"}],
    }


class RulesAndPayloadTests(unittest.TestCase):
    def test_load_rules_states(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertEqual((None, "not_found"), ai.load_rules(root))
            (root / ai.RULES_FILENAME).write_text("- Prefer cinematic hook", encoding="utf-8")
            self.assertEqual(("- Prefer cinematic hook", "loaded"), ai.load_rules(root))
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / ai.RULES_FILENAME).mkdir()
            text, status = ai.load_rules(Path(temp))
            self.assertIsNone(text)
            self.assertTrue(status.startswith("read_error"))

    def test_payload_has_full_script_context_and_text_only_catalog(self):
        with tempfile.TemporaryDirectory() as temp:
            world = World(Path(temp))
            plan, candidates = world.build()
            sections = build_section_map(SCRIPT)
            payload = ai.build_section_payload(
                SCRIPT, sections[1], sections, plan["beats"], candidates, "RULES", {1: "x", 2: "y"}
            )
            json.dumps(payload)
            self.assertEqual(SCRIPT, payload["script"])
            self.assertEqual("section-002", payload["target_section"]["section_id"])
            self.assertEqual(2, len(payload["sections"]))
            self.assertEqual({"1": "x", "2": "y"}, payload["prior_final_choices"])
            self.assertEqual("RULES", payload["rules"])
            self.assertEqual(
                {"clip_id", "description", "keywords", "player", "stroke", "tournament", "surface", "duration_sec"},
                set(payload["catalog"][0]),
            )
            self.assertNotIn("resolved_path", payload["catalog"][0])

    def test_payload_cap_raises_catalog_too_large(self):
        with tempfile.TemporaryDirectory() as temp:
            world = World(Path(temp))
            plan, candidates = world.build()
            sections = build_section_map(SCRIPT)
            for name, value in (("MAX_CATALOG_CLIPS", 2), ("MAX_PAYLOAD_BYTES", 100)):
                with self.subTest(name), patch.object(ai, name, value):
                    with self.assertRaises(ai.AiReviewError) as caught:
                        ai.build_section_payload(SCRIPT, sections[0], sections, plan["beats"], candidates, None, {})
                    self.assertEqual("catalog_too_large", caught.exception.category)

    def test_rules_never_change_deterministic_ranking(self):
        with tempfile.TemporaryDirectory() as temp:
            world = World(Path(temp))
            before, candidates = world.build()
            (world.rules_root / ai.RULES_FILENAME).write_text("- Prefer crowd clips", encoding="utf-8")
            after, _ = world.build()
            self.assertEqual(before["beats"], after["beats"])


class RetryAndHookTests(unittest.TestCase):
    def test_retry_semantics(self):
        sleeps = []
        calls = []

        def flaky(payload, model):
            calls.append(model)
            if len(calls) < 3:
                raise ai.AiReviewError("x", "transport", retryable=True)
            return {"ok": True}

        self.assertEqual(({"ok": True}, 3), ai.call_with_retries(flaky, {}, "m", sleep=sleeps.append))
        self.assertEqual([2, 4], sleeps)

        calls.clear()
        with self.assertRaises(ai.AiReviewError) as caught:
            ai.call_with_retries(lambda p, m: calls.append(1) or (_ for _ in ()).throw(
                ai.AiReviewError("x", "server", retryable=True)), {}, "m", sleep=lambda s: None)
        self.assertEqual((3, "server", 3), (caught.exception.attempts, caught.exception.category, len(calls)))

        calls.clear()
        with self.assertRaises(ai.AiReviewError) as caught:
            ai.call_with_retries(lambda p, m: calls.append(1) or (_ for _ in ()).throw(
                ai.AiReviewError("x", "missing_credentials")), {}, "m", sleep=lambda s: None)
        self.assertEqual((1, 1), (caught.exception.attempts, len(calls)))

    def test_non_dict_response_is_retried_as_bad_response(self):
        with self.assertRaises(ai.AiReviewError) as caught:
            ai.call_with_retries(lambda p, m: "nope", {}, "m", sleep=lambda s: None)
        self.assertEqual(("bad_response", 3), (caught.exception.category, caught.exception.attempts))

    def test_gemini_hook_without_key_does_not_import_sdk(self):
        with patch.dict(os.environ, {}, clear=True), patch.dict(sys.modules, {"google": None}):
            with self.assertRaises(ai.AiReviewError) as caught:
                ai.gemini_hook({"a": 1})
        self.assertEqual("missing_credentials", caught.exception.category)

    def test_gemini_hook_sends_text_only_with_configured_model_and_timeout(self):
        seen = {}

        class Models:
            def generate_content(self, **kwargs):
                seen["call"] = kwargs
                return types.SimpleNamespace(text='{"section_id": "s"}')

        class Client:
            def __init__(self, **kwargs):
                seen["client"] = kwargs
                self.models = Models()

        google = types.ModuleType("google")
        genai = types.ModuleType("google.genai")
        genai.Client = Client
        genai.types = types.SimpleNamespace(
            HttpOptions=lambda **kw: kw, GenerateContentConfig=lambda **kw: kw
        )
        google.genai = genai
        env = {"GEMINI_API_KEY": "k", "TIMELINE_AI_MODEL": "model-x"}
        with patch.dict(os.environ, env, clear=True), patch.dict(
            sys.modules, {"google": google, "google.genai": genai}
        ):
            self.assertEqual({"section_id": "s"}, ai.gemini_hook({"a": 1}))
        self.assertEqual("model-x", seen["call"]["model"])
        self.assertIsInstance(seen["call"]["contents"], str)
        self.assertEqual(60000, seen["client"]["http_options"]["timeout"])


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.world = World(Path(self._temp.name))
        self.plan, self.candidates = self.world.build()
        self.sections = build_section_map(SCRIPT)
        self.section = self.sections[0]
        self.rows = self.plan["beats"][:2]

    def check(self, proposal, prev=None, nxt=None):
        return ai.validate_proposal(
            proposal, self.section, self.rows, self.candidates, self.world.media_root, prev, nxt
        )

    def good(self, ids=("TEN-000001", "TEN-000002")):
        return {"section_id": "section-001", "beats": [
            {"beat_index": 1, "clip_id": ids[0]}, {"beat_index": 2, "clip_id": ids[1]}]}

    def test_rejection_classes(self):
        self.assertTrue(self.check(self.good())["ok"])
        base = self.good()
        cases = {
            "missing_beat": {**base, "beats": base["beats"][:1]},
            "duplicate_beat": {**base, "beats": [base["beats"][0], base["beats"][0]]},
            "extra_beat": {**base, "beats": [*base["beats"], {"beat_index": 9, "clip_id": "TEN-000003"}]},
            "unknown_clip": self.good(("TEN-000001", "NOPE")),
            "wrong_section": {**base, "section_id": "section-002"},
            "adjacent_repeat": self.good(("TEN-000001", "TEN-000001")),
            "malformed": {"section_id": "section-001", "beats": "x"},
            "beat_text_changed": {**base, "beats": [{**base["beats"][0], "beat_text": "other"}, base["beats"][1]]},
        }
        for reason, proposal in cases.items():
            with self.subTest(reason):
                verdict = self.check(proposal)
                self.assertFalse(verdict["ok"])
                self.assertEqual(reason, verdict["reason"])
        self.assertEqual("boundary_repeat", self.check(self.good(), prev="TEN-000001")["reason"])
        self.assertEqual("boundary_repeat", self.check(self.good(), nxt="TEN-000002")["reason"])

    def test_missing_and_unsafe_media_are_rejected_without_mutation(self):
        before = copy.deepcopy((self.rows, self.candidates))
        (self.world.media_root / "TEN-000002.mp4").unlink()
        self.assertEqual("missing_media", self.check(self.good())["reason"])
        for candidate in self.candidates:
            if candidate["clip_id"] == "TEN-000002":
                candidate["resolved_path"] = "/etc/passwd"
        self.assertEqual("unsafe_path", self.check(self.good())["reason"])
        self.assertEqual(before[0], self.rows)


class ReviewPlanTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.world = World(Path(self._temp.name))

    def test_large_catalog_is_shortlisted_per_beat_and_lower_choice_is_accepted(self):
        plan, candidates = self.world.build()
        template = candidates[4]
        candidates.extend(
            {**template, "clip_id": f"extra-{i:04d}"} for i in range(450)
        )
        seen = []

        def hook(payload, model):
            seen.append(payload)
            beats = payload["target_section"]["beats"]
            chosen, previous = [], None
            for beat in beats:
                # Lowest-ranked shortlisted clip that is not an adjacent repeat;
                # subject inheritance can give consecutive beats the same tail.
                clip_id = next(
                    candidate for candidate in reversed(beat["candidate_clip_ids"])
                    if candidate != previous
                )
                chosen.append({"beat_index": beat["beat_index"], "clip_id": clip_id})
                previous = clip_id
            return {"section_id": payload["target_section"]["section_id"], "beats": chosen}

        plan, _ = self.world.review(hook, plan, candidates)
        self.assertEqual(2, len(seen))
        self.assertLessEqual(len(seen[0]["catalog"]), 400)
        self.assertGreater(len(seen[0]["target_section"]["beats"][0]["candidate_clip_ids"]), 1)
        self.assertEqual("ai_applied", plan["ai_review"]["sections"][0]["status"])
        self.assertLess(plan["ai_review"]["sections"][0]["score_delta"]["1"], 0)

    def test_proposal_outside_beat_shortlist_is_rejected(self):
        plan, candidates = self.world.build()
        with patch.object(ai, "TOP_CANDIDATES_PER_BEAT", 1, create=True):
            def hook(payload, model):
                beats = payload["target_section"]["beats"]
                other = next(c["clip_id"] for c in payload["catalog"]
                             if c["clip_id"] not in beats[0]["candidate_clip_ids"])
                return {"section_id": payload["target_section"]["section_id"], "beats": [
                    {"beat_index": beats[0]["beat_index"], "clip_id": other},
                    {"beat_index": beats[1]["beat_index"], "clip_id": beats[1]["candidate_clip_ids"][0]},
                ]}
            plan, _ = self.world.review(hook, plan, candidates)
        self.assertEqual("not_shortlisted", plan["ai_review"]["sections"][0]["fallback_reason"])

    def test_valid_proposals_apply_whole_sections_in_order_with_full_script(self):
        plan, candidates = self.world.build()
        mapping = self.world.valid_choices(plan)
        payloads = []

        def hook(payload, model):
            payloads.append(copy.deepcopy(payload))
            return proposal_for(payload, mapping)

        (self.world.rules_root / ai.RULES_FILENAME).write_text("- Prefer cinematic hook", encoding="utf-8")
        beat_texts = [row["beat_text"] for row in plan["beats"]]
        plan, sleeps = self.world.review(hook, plan, candidates)
        self.assertEqual([], sleeps)
        self.assertEqual(["section-001", "section-002"], [p["target_section"]["section_id"] for p in payloads])
        self.assertTrue(all(p["script"] == SCRIPT for p in payloads))
        self.assertEqual("- Prefer cinematic hook", payloads[0]["rules"])
        self.assertEqual({"1": mapping["section-001"][0], "2": mapping["section-001"][1]},
                         payloads[1]["prior_final_choices"])
        self.assertEqual(mapping["section-001"] + mapping["section-002"], [r["clip_id"] for r in plan["beats"]])
        self.assertEqual(beat_texts, [row["beat_text"] for row in plan["beats"]])
        self.assertTrue(all(tuple(row) == RESOLVE_PLAN_FIELDS and row["exists_on_disk"] for row in plan["beats"]))
        audit = plan["ai_review"]
        self.assertEqual("applied", audit["status"])
        self.assertEqual("loaded", audit["rules_file"])
        self.assertEqual(hashlib.sha256(SCRIPT.encode()).hexdigest(), audit["source_script_sha256"])
        for section in audit["sections"]:
            self.assertEqual("ai_applied", section["status"])
            self.assertEqual(
                {"section_id", "section_name", "first_beat_index", "last_beat_index", "status", "attempts",
                 "error_category", "fallback_reason", "deterministic_choices", "ai_choices", "score_delta",
                 "visual_intent_corrections", "rules_report"},
                set(section),
            )
            self.assertEqual("because", section["ai_choices"][0]["rationale"])

    def test_lower_scoring_choice_is_accepted_and_delta_recorded(self):
        plan, candidates = self.world.build()
        baseline = copy.deepcopy(plan["beats"])
        self.assertEqual("TEN-000001", baseline[0]["clip_id"])
        mapping = {"section-001": ["TEN-000005", "TEN-000003"], "section-002": ["TEN-000002", "TEN-000004"]}
        plan, _ = self.world.review(lambda p, m: proposal_for(p, mapping), plan, candidates)
        section = plan["ai_review"]["sections"][0]
        self.assertEqual("ai_applied", section["status"])
        self.assertLess(section["score_delta"]["1"], 0)
        for old, new in zip(baseline[:2], plan["beats"][:2]):
            self.assertEqual(round(new["match_score"] - old["match_score"], 3), section["score_delta"][str(old["beat_index"])])
        self.assertTrue(any(delta < 0 for delta in section["score_delta"].values()))
        self.assertEqual([r["clip_id"] for r in baseline[:2]], [c["clip_id"] for c in section["deterministic_choices"]])

    def test_invalid_proposal_keeps_deterministic_section_without_retry(self):
        plan, candidates = self.world.build()
        baseline = copy.deepcopy(plan["beats"])
        calls = []

        def hook(payload, model):
            calls.append(1)
            return {"section_id": payload["target_section"]["section_id"], "beats": []}

        plan, sleeps = self.world.review(hook, plan, candidates)
        self.assertEqual(baseline, plan["beats"])
        self.assertEqual(2, len(calls))
        self.assertEqual([], sleeps)
        self.assertEqual(["ai_rejected"] * 2, [s["status"] for s in plan["ai_review"]["sections"]])
        self.assertEqual("missing_beat", plan["ai_review"]["sections"][0]["fallback_reason"])
        self.assertEqual("failed", plan["ai_review"]["status"])

    def test_later_boundary_conflict_rejects_only_later_section(self):
        plan, candidates = self.world.build()
        mapping = self.world.valid_choices(plan)
        mapping["section-002"] = [mapping["section-001"][-1], "TEN-000005"]
        baseline = copy.deepcopy(plan["beats"])
        plan, _ = self.world.review(lambda p, m: proposal_for(p, mapping), plan, candidates)
        statuses = [s["status"] for s in plan["ai_review"]["sections"]]
        self.assertEqual(["ai_applied", "ai_rejected"], statuses)
        self.assertEqual(baseline[2:], plan["beats"][2:])
        self.assertEqual("partial", plan["ai_review"]["status"])

    def test_api_failure_retries_then_falls_back(self):
        plan, candidates = self.world.build()
        baseline = copy.deepcopy(plan["beats"])
        calls = []

        def hook(payload, model):
            calls.append(1)
            raise ai.AiReviewError("down", "transport", retryable=True)

        plan, sleeps = self.world.review(hook, plan, candidates)
        self.assertEqual(6, len(calls))
        self.assertEqual([2, 4, 2, 4], sleeps)
        self.assertEqual(baseline, plan["beats"])
        section = plan["ai_review"]["sections"][0]
        self.assertEqual(("failed", 3, "transport"), (section["status"], section["attempts"], section["error_category"]))
        self.assertEqual("failed", plan["ai_review"]["status"])

    def test_missing_credentials_is_single_attempt(self):
        plan, candidates = self.world.build()
        with patch.dict(os.environ, {}, clear=True):
            plan, sleeps = self.world.review(ai.gemini_hook, plan, candidates)
        self.assertEqual([], sleeps)
        self.assertEqual(
            [(1, "missing_credentials")] * 2,
            [(s["attempts"], s["error_category"]) for s in plan["ai_review"]["sections"]],
        )

    def test_catalog_too_large_skips_without_calling_hook(self):
        plan, candidates = self.world.build()
        calls = []
        with patch.object(ai, "MAX_CATALOG_CLIPS", 1):
            plan, _ = self.world.review(lambda p, m: calls.append(1), plan, candidates)
        self.assertEqual([], calls)
        self.assertEqual("skipped", plan["ai_review"]["status"])
        self.assertEqual("catalog_too_large", plan["ai_review"]["sections"][0]["error_category"])

    def test_catalog_and_beat_text_are_never_modified(self):
        digest = hashlib.sha256(self.world.catalog.read_bytes()).hexdigest()
        plan, candidates = self.world.build()
        texts = [row["beat_text"] for row in plan["beats"]]
        mapping = self.world.valid_choices(plan)
        plan, _ = self.world.review(lambda p, m: proposal_for(p, mapping), plan, candidates)
        self.assertEqual(texts, [row["beat_text"] for row in plan["beats"]])
        self.assertEqual(digest, hashlib.sha256(self.world.catalog.read_bytes()).hexdigest())

    def test_rules_read_error_skips_ai_and_keeps_plan(self):
        (self.world.rules_root / ai.RULES_FILENAME).mkdir()
        plan, candidates = self.world.build()
        baseline = copy.deepcopy(plan["beats"])
        calls = []
        plan, _ = self.world.review(lambda p, m: calls.append(1), plan, candidates)
        self.assertEqual([], calls)
        self.assertEqual(baseline, plan["beats"])
        self.assertTrue(plan["ai_review"]["rules_file"].startswith("read_error"))
        self.assertEqual("skipped", plan["ai_review"]["status"])

    def test_missing_rules_file_is_recorded_and_review_still_runs(self):
        plan, candidates = self.world.build()
        mapping = self.world.valid_choices(plan)
        plan, _ = self.world.review(lambda p, m: proposal_for(p, mapping), plan, candidates)
        self.assertEqual("not_found", plan["ai_review"]["rules_file"])
        self.assertEqual("applied", plan["ai_review"]["status"])


class VisualIntentReviewTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.world = World(Path(self._temp.name))

    def _hook_with_intents(self, intents, mapping):
        def hook(payload, model):
            beats = payload["target_section"]["beats"]
            # Payload carries the deterministic label for debugging.
            assert all("visual_intent" in beat for beat in beats)
            proposal = proposal_for(payload, mapping)
            for entry in proposal["beats"]:
                if entry["beat_index"] in intents:
                    entry["visual_intent"] = intents[entry["beat_index"]]
            return proposal
        return hook

    def test_ai_visual_intent_correction_recorded(self):
        plan, candidates = self.world.build()
        mapping = self.world.valid_choices(plan)
        plan, _ = self.world.review(
            self._hook_with_intents({1: "technical", 2: "evidence"}, mapping),
            plan, candidates,
        )
        section = plan["ai_review"]["sections"][0]
        self.assertEqual("ai_applied", section["status"])
        self.assertEqual("technical", plan["beats"][0]["visual_intent"])
        self.assertEqual("evidence", plan["beats"][1]["visual_intent"])
        corrections = {(c["beat_index"], c["to"]) for c in section["visual_intent_corrections"]}
        self.assertIn((1, "technical"), corrections)
        self.assertEqual("technical", section["ai_choices"][0]["visual_intent"])

    def test_bad_visual_intent_ignored_without_rejecting_choices(self):
        plan, candidates = self.world.build()
        baseline_intents = [row["visual_intent"] for row in plan["beats"]]
        mapping = self.world.valid_choices(plan)
        plan, _ = self.world.review(
            self._hook_with_intents({1: "banana", 2: 42}, mapping), plan, candidates,
        )
        section = plan["ai_review"]["sections"][0]
        self.assertEqual("ai_applied", section["status"])
        self.assertEqual(baseline_intents[:2],
                         [row["visual_intent"] for row in plan["beats"][:2]])
        ignored = [c for c in section["visual_intent_corrections"] if c.get("ignored")]
        self.assertEqual(2, len(ignored))


class PlaceholderReviewTests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.world = World(Path(self._temp.name))

    def test_ai_placeholder_response_is_accepted(self):
        def hook(payload, model):
            beats = payload["target_section"]["beats"]
            return {"section_id": payload["target_section"]["section_id"], "beats": [
                {"beat_index": beats[0]["beat_index"],
                 "clip_id": beats[0]["candidate_clip_ids"][0], "rationale": "ok"},
                {"beat_index": beats[1]["beat_index"], "placeholder": "chart",
                 "rationale": "graphic is the visual"},
            ], "rules_report": []}

        plan, _ = self.world.review(hook)
        self.assertEqual("ai_applied", plan["ai_review"]["sections"][0]["status"])
        row = plan["beats"][1]
        self.assertEqual("chart", row["placeholder"])
        self.assertEqual("graphic is the visual", row["placeholder_reason"])
        self.assertIsNone(row["clip_id"])
        self.assertEqual(set(row), set(RESOLVE_PLAN_FIELDS))

    def test_bad_placeholder_kind_is_rejected(self):
        def hook(payload, model):
            beats = payload["target_section"]["beats"]
            return {"section_id": payload["target_section"]["section_id"], "beats": [
                {"beat_index": beats[0]["beat_index"], "placeholder": "banana"},
                {"beat_index": beats[1]["beat_index"],
                 "clip_id": beats[1]["candidate_clip_ids"][0]},
            ]}

        plan, _ = self.world.review(hook)
        self.assertEqual("bad_placeholder", plan["ai_review"]["sections"][0]["fallback_reason"])

    def test_ai_failure_preserves_deterministic_placeholder(self):
        plan, candidates = self.world.build()
        plan["beats"][1].update(
            clip_id=None, resolved_path=None, exists_on_disk=False,
            placeholder="chart", placeholder_reason="chart beat",
        )

        def failing(payload, model):
            raise ai.AiReviewError("no key", "missing_credentials")

        plan, _ = self.world.review(failing, plan, candidates)
        self.assertEqual("chart", plan["beats"][1]["placeholder"])
        self.assertIsNone(plan["beats"][1]["clip_id"])


if __name__ == "__main__":
    unittest.main()
