import json
import tempfile
import unittest
from pathlib import Path

from clips_catalog.audit_catalog import audit_records, format_report, main

RECORDS = [
    {"clip_id": "a", "players": ["jannik-sinner"], "duration_sec": 5.0,
     "tournament": "Wimbledon", "description": "Sinner lifts the trophy, calm close-up"},
    {"clip_id": "b", "players": [], "description": "A rally"},
    {"clip_id": "c", "players": ["carlos-alcaraz"], "duration_sec": 4.0,
     "description": "Alcaraz explosive forehand", "discarded": True},
    {"clip_id": "d", "metadata": {"players": ["taylor-fritz"], "duration_sec": 3.0,
                                  "grand_slam": "slam-us-open", "tone": ["relentless"]},
     "description": "Fritz ace"},
]


class AuditCatalogTests(unittest.TestCase):
    def test_coverage_counts_exclude_discarded(self):
        audit = audit_records(RECORDS)
        self.assertEqual(3, audit["total_clips"])
        self.assertEqual(1, audit["fields"]["players"]["missing"])
        self.assertEqual(1, audit["fields"]["duration_sec"]["missing"])
        self.assertEqual(1, audit["fields"]["tournament"]["missing"])
        self.assertEqual(2, audit["fields"]["moment_type"]["missing"])
        self.assertIn("Catalog audit: 3 clip(s)", format_report(audit))

    def test_cli_json_and_bad_catalog(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "catalog.json"
            path.write_text(json.dumps({"clips": RECORDS}), encoding="utf-8")
            self.assertEqual(0, main(["--catalog", str(path), "--json"]))
            path.write_text("{}", encoding="utf-8")
            self.assertEqual(2, main(["--catalog", str(path)]))


if __name__ == "__main__":
    unittest.main()
