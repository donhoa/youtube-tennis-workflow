import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clips_catalog.assign_clips import (
    AliasStore,
    assign_from_filenames,
    match_players_in_filename,
    Reviewer,
    resolve_players,
    review_library,
    rewrite_description,
)
from clips_catalog.tag_clips import main, rebuild_keywords_from_record

CLIP = "TEN-000001_sample.mp4"


def payload(**overrides):
    data = {
        "is_quick_cuts": False,
        "pacing": "calm-pace",
        "format": "single-shot",
        "cinematic": False,
        "hero_shot": False,
        "grand_slam": None,
        "framing": ["wide-shot"],
        "players": [],
        "court_surface": ["court-hard"],
        "setting": ["grand-slam"],
        "actions": ["celebration"],
        "description": "A player celebrates after the point.",
        "confidence": "medium",
        "needs_review": True,
    }
    data.update(overrides)
    return data


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.library = Path(self.temp.name) / "lib"
        (self.library / "02_Cataloged/_unassigned").mkdir(parents=True)
        self.store = AliasStore(Path(self.temp.name) / "aliases.json")
        self.write_catalog([self.record()])
        (self.library / "02_Cataloged/_unassigned" / CLIP).write_bytes(b"video")

    def record(self, **extra):
        rec = {
            "clip_id": "TEN-000001",
            "clip_name": CLIP,
            "relative_path": f"02_Cataloged/_unassigned/{CLIP}",
            "description": "A player celebrates after the point.",
            "metadata": payload(),
            "keywords": [],
            "duration_sec": 5.0,
        }
        rec.update(extra)
        return rec

    def write_catalog(self, clips):
        (self.library / "catalog.json").write_text(json.dumps({"version": 1, "clips": clips}))

    def read_catalog(self):
        return json.loads((self.library / "catalog.json").read_text())["clips"]

    def reviewer(self, inputs=()):
        answers = iter(inputs)
        return Reviewer(self.library, self.store, lambda _: next(answers), lambda _: None, False)


class ResolveTests(Base):
    def test_alias_expansion_and_full_names(self):
        slugs, suggestions = resolve_players("sinner, Carlos Alcaraz", self.store)
        self.assertEqual(["jannik-sinner", "carlos-alcaraz"], slugs)
        self.assertEqual({}, suggestions)

    def test_unknown_full_name_is_accepted_and_suggests_alias(self):
        slugs, suggestions = resolve_players("brandon nakashima", self.store)
        self.assertEqual(["brandon-nakashima"], slugs)
        self.assertEqual({"nakashima": "brandon-nakashima"}, suggestions)

    def test_invalid_entries_rejected(self):
        for bad in ("nakashima", "sinner, g", "sinner,,alcaraz", "s"):
            with self.assertRaises(ValueError, msg=bad):
                resolve_players(bad, self.store)

    def test_remember_persists_and_applies(self):
        self.store.remember("nakashima", "brandon-nakashima")
        reloaded = AliasStore(self.store.path)
        self.assertEqual((["brandon-nakashima"], {}), resolve_players("nakashima", reloaded))

    def test_display_names(self):
        self.assertEqual("Carlos Alcaraz", self.store.display_name("carlos-alcaraz"))
        self.assertEqual("Alex de Minaur", self.store.display_name("alex-de-minaur"))


class DescriptionTests(unittest.TestCase):
    def test_replaces_generic_subjects(self):
        self.assertEqual(
            "Jannik Sinner hits a forehand.",
            rewrite_description("A player hits a forehand.", ["Jannik Sinner"]),
        )
        self.assertEqual(
            "Jannik Sinner and Carlos Alcaraz rally.",
            rewrite_description("Two players rally.", ["Jannik Sinner", "Carlos Alcaraz"]),
        )

    def test_prefixes_when_nothing_replaceable(self):
        self.assertEqual(
            "Jannik Sinner: Serve in slow motion.",
            rewrite_description("Serve in slow motion.", ["Jannik Sinner"]),
        )

    def test_names_every_player_even_if_only_one_slot(self):
        result = rewrite_description("A player serves.", ["Jannik Sinner", "Carlos Alcaraz"])
        self.assertIn("Jannik Sinner", result)
        self.assertIn("Carlos Alcaraz", result)


class ReviewTests(Base):
    def test_player_assignment_moves_file_and_updates_record(self):
        reviewer = self.reviewer()
        reviewer.apply_players(reviewer.candidates()[0], ["jannik-sinner"])
        rec = self.read_catalog()[0]
        self.assertEqual(f"02_Cataloged/jannik-sinner/{CLIP}", rec["relative_path"])
        self.assertTrue((self.library / rec["relative_path"]).is_file())
        self.assertFalse((self.library / f"02_Cataloged/_unassigned/{CLIP}").exists())
        self.assertEqual(["jannik-sinner"], rec["metadata"]["players"])
        self.assertEqual("Jannik Sinner celebrates after the point.", rec["metadata"]["description"])
        self.assertIn("player-jannik-sinner", rec["keywords"])
        self.assertTrue(rec["reviewed"])

    def test_shot_return_description_keeps_return_of_serve(self):
        rec = self.record()
        rec["metadata"] = payload(actions=["shot-return"], description="A player stretches wide.")
        self.write_catalog([rec])
        reviewer = self.reviewer()
        reviewer.apply_players(reviewer.candidates()[0], ["jannik-sinner"])
        description = self.read_catalog()[0]["metadata"]["description"]
        self.assertIn("return of serve", description.lower())
        self.assertIn("Jannik Sinner", description)

    def test_top_level_copies_kept_in_sync(self):
        self.write_catalog([self.record(players=[])])
        reviewer = self.reviewer()
        reviewer.apply_players(reviewer.candidates()[0], ["jannik-sinner"])
        rec = self.read_catalog()[0]
        self.assertEqual(["jannik-sinner"], rec["players"])

    def test_undo_restores_record_file_and_removes_created_dir(self):
        reviewer = self.reviewer()
        reviewer.last = reviewer.apply_players(reviewer.candidates()[0], ["jannik-sinner"])
        self.assertTrue(reviewer.undo())
        rec = self.read_catalog()[0]
        self.assertEqual(self.record(), rec)
        self.assertTrue((self.library / rec["relative_path"]).is_file())
        self.assertFalse((self.library / "02_Cataloged/jannik-sinner").exists())

    def test_generic_tagging_keeps_file_and_adds_keywords(self):
        reviewer = self.reviewer()
        reviewer.apply_generic(reviewer.candidates()[0], ["stadium", "crowd"])
        rec = self.read_catalog()[0]
        self.assertEqual(["stadium", "crowd"], rec["content_tags"])
        self.assertIn("stadium", rec["keywords"])
        self.assertIn("crowd", rec["keywords"])
        self.assertTrue(rec["reviewed"])
        self.assertEqual("A player celebrates after the point.", rec["metadata"]["description"])
        self.assertTrue((self.library / f"02_Cataloged/_unassigned/{CLIP}").is_file())

    def test_reviewed_and_missing_clips_are_skipped(self):
        reviewed = self.record(clip_id="TEN-000002", reviewed=True)
        missing = self.record(
            clip_id="TEN-000003",
            clip_name="TEN-000003_gone.mp4",
            relative_path="02_Cataloged/_unassigned/TEN-000003_gone.mp4",
        )
        self.write_catalog([self.record(), reviewed, missing])
        messages = []
        reviewer = Reviewer(self.library, self.store, input, messages.append, False)
        self.assertEqual(["TEN-000001"], [r["clip_id"] for r in reviewer.candidates()])
        self.assertTrue(any("TEN-000003" in m for m in messages))

    def test_move_failure_rolls_back_and_cleans_up(self):
        reviewer = self.reviewer()
        rec = reviewer.candidates()[0]
        with patch("clips_catalog.assign_clips.shutil.move", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                reviewer.apply_players(rec, ["jannik-sinner"])
        self.assertEqual(self.record(), rec)
        self.assertFalse((self.library / "02_Cataloged/jannik-sinner").exists())

    def test_existing_destination_is_never_overwritten(self):
        dest = self.library / "02_Cataloged/jannik-sinner"
        dest.mkdir()
        (dest / CLIP).write_bytes(b"other")
        reviewer = self.reviewer()
        with self.assertRaises(FileExistsError):
            reviewer.apply_players(reviewer.candidates()[0], ["jannik-sinner"])
        self.assertEqual(b"other", (dest / CLIP).read_bytes())
        self.assertEqual(self.record(), self.read_catalog()[0])

    def test_interactive_flow_with_invalid_input_undo_and_exports(self):
        inputs = ["nakashima", "sinner, g", "sinner", "u", "g", "bogus", "1,2", "q"]
        answers = iter(inputs)
        stats = review_library(
            self.library, self.store, lambda _: next(answers), lambda _: None, open_clips=False
        )
        self.assertEqual({"players": 0, "generic": 1, "trashed": 0, "skipped": 0}, stats)
        rec = self.read_catalog()[0]
        self.assertEqual(["stadium", "crowd"], rec["content_tags"])
        self.assertTrue(list(self.library.glob("catalog.json.bak-*")))
        with (self.library / "metadata.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        self.assertIn("stadium", rows[0]["Keywords"])

    def test_discard_moves_to_trash_flags_record_and_undo_restores(self):
        reviewer = self.reviewer()
        reviewer.last = reviewer.apply_discard(reviewer.candidates()[0])
        rec = self.read_catalog()[0]
        self.assertTrue(rec["discarded"])
        self.assertEqual(f"_trash/{CLIP}", rec["relative_path"])
        self.assertEqual(b"video", (self.library / "_trash" / CLIP).read_bytes())
        self.assertFalse((self.library / f"02_Cataloged/_unassigned/{CLIP}").exists())
        self.assertEqual([], Reviewer(self.library, self.store, input, print, False).candidates())
        self.assertTrue(reviewer.undo())
        self.assertEqual(self.record(), self.read_catalog()[0])
        self.assertTrue((self.library / f"02_Cataloged/_unassigned/{CLIP}").is_file())
        self.assertFalse((self.library / "_trash").exists())

    def test_discard_never_overwrites_trash_file(self):
        (self.library / "_trash").mkdir()
        (self.library / "_trash" / CLIP).write_bytes(b"older")
        reviewer = self.reviewer()
        with self.assertRaises(FileExistsError):
            reviewer.apply_discard(reviewer.candidates()[0])
        self.assertEqual(b"older", (self.library / "_trash" / CLIP).read_bytes())
        self.assertEqual(self.record(), self.read_catalog()[0])

    def test_trashed_clips_excluded_from_metadata_csv_and_sync_only(self):
        keep = self.record(clip_id="TEN-000002", clip_name="TEN-000002_k.mp4",
                           relative_path="02_Cataloged/_unassigned/TEN-000002_k.mp4")
        (self.library / keep["relative_path"]).write_bytes(b"k")
        self.write_catalog([self.record(), keep])
        answers = iter(["x", "q"])
        review_library(self.library, self.store, lambda _: next(answers), lambda _: None, False)
        with (self.library / "metadata.csv").open(encoding="utf-8", newline="") as f:
            names = [row["Clip Name"] for row in csv.DictReader(f)]
        self.assertEqual(["TEN-000002_k.mp4"], names)
        with patch("sys.argv", ["tag_clips.py", "--library-dir", str(self.library), "--sync-only"]):
            main()
        with (self.library / "metadata.csv").open(encoding="utf-8", newline="") as f:
            self.assertEqual(["TEN-000002_k.mp4"], [r["Clip Name"] for r in csv.DictReader(f)])
        self.assertTrue(self.read_catalog()[0]["discarded"])

    def test_sync_only_preserves_content_tags_keywords(self):
        self.write_catalog([self.record(content_tags=["stadium"], reviewed=True)])
        with patch("sys.argv", ["tag_clips.py", "--library-dir", str(self.library), "--sync-only"]):
            main()
        self.assertIn("stadium", self.read_catalog()[0]["keywords"])

    def test_content_tags_keywords_follow_actions(self):
        keywords = rebuild_keywords_from_record(self.record(content_tags=["crowd"]))
        self.assertEqual("crowd", keywords[-1])


if __name__ == "__main__":
    unittest.main()


class FilenameBatchTests(Base):
    def add_clip(self, n, name):
        clip_name = f"TEN-{n:06d}_{name}"
        rec = self.record(clip_id=f"TEN-{n:06d}", clip_name=clip_name,
                          relative_path=f"02_Cataloged/_unassigned/{clip_name}")
        (self.library / rec["relative_path"]).write_bytes(b"v")
        return rec

    def test_matching_is_token_bounded_and_case_insensitive(self):
        m = lambda n: match_players_in_filename(n, self.store)
        self.assertEqual(["jannik-sinner"], m("TEN-000001_08_SINNER_forehand.mp4"))
        self.assertEqual(["jannik-sinner"], m("jannik sinner serve.mp4"))
        self.assertEqual(["alex-de-minaur"], m("de_minaur_win.mov"))
        self.assertEqual([], m("sinnerman.mp4"))
        self.assertEqual([], m("rune-rr.mp4"[:0] + "prune.mp4"))
        self.assertEqual({"jannik-sinner", "carlos-alcaraz"}, set(m("sinner_vs_alcaraz.mp4")))

    def test_batch_assigns_single_match_and_leaves_others(self):
        recs = [self.add_clip(2, "sinner_serve.mp4"), self.add_clip(3, "sinner_alcaraz.mp4"),
                self.add_clip(4, "crowd.mp4")]
        self.write_catalog([self.record()] + recs)
        messages = []
        result = assign_from_filenames(self.library, self.store, messages.append)
        self.assertEqual([("TEN-000002_sinner_serve.mp4", "jannik-sinner")], result["assigned"])
        self.assertEqual(2, len(result["unmatched"]) + len(result["ambiguous"]) - 0 - 1 + 0 or 2)
        by_id = {r["clip_id"]: r for r in self.read_catalog()}
        moved = by_id["TEN-000002"]
        self.assertEqual("02_Cataloged/jannik-sinner/TEN-000002_sinner_serve.mp4", moved["relative_path"])
        self.assertTrue((self.library / moved["relative_path"]).is_file())
        self.assertEqual(["jannik-sinner"], moved["metadata"]["players"])
        self.assertIn("player-jannik-sinner", moved["keywords"])
        for cid in ("TEN-000003", "TEN-000004", "TEN-000001"):
            self.assertTrue(by_id[cid]["relative_path"].startswith("02_Cataloged/_unassigned/"))
            self.assertNotIn("reviewed", by_id[cid])
        self.assertEqual(1, len(result["ambiguous"]))
        self.assertEqual(2, len(result["unmatched"]))
        self.assertTrue(list(self.library.glob("catalog.json.bak-*")))
        self.assertTrue(any("Assigned 1" in m for m in messages))

    def test_failure_is_reported_and_does_not_stop_run(self):
        a, b = self.add_clip(2, "sinner_a.mp4"), self.add_clip(3, "alcaraz_b.mp4")
        self.write_catalog([a, b])
        existing = self.library / "02_Cataloged/jannik-sinner"
        existing.mkdir()
        (existing / "TEN-000002_sinner_a.mp4").write_bytes(b"keep")
        result = assign_from_filenames(self.library, self.store, lambda _: None)
        self.assertEqual(1, len(result["failed"]))
        self.assertEqual([("TEN-000003_alcaraz_b.mp4", "carlos-alcaraz")], result["assigned"])
        self.assertEqual(b"keep", (existing / "TEN-000002_sinner_a.mp4").read_bytes())
        self.assertTrue((self.library / a["relative_path"]).is_file())
