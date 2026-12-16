import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from handoff_preflight import preflight, read_central, strict_json, FIELDS

COURTS = {"B000283": "test-only court"}
def job(**changes):
    row = dict(zip(FIELDS, ("court", "B000283", "2026타경123", "1", "appraisal", "v1")))
    row.update(changes)
    return row

class PreflightTests(unittest.TestCase):
    def run_jobs(self, rows, completed=None, db=None):
        return preflight(rows, completed or [], COURTS, db or [])

    def test_valid(self):
        r = self.run_jobs([job()])
        self.assertEqual(r["eligible_for_manual_review"], 1)
        self.assertEqual(r["enqueued"], 0)
        self.assertFalse(r["collection_started"])

    def test_unknown_fields_and_nulls(self):
        r = self.run_jobs([job(item_no=None), job(court_id="서울"), job(source_id="pc-02"),
                           job(item_no="01"), job(priority=True), job(extra="x")])
        self.assertEqual(r["held"], 6)

    def test_duplicate_targets_held(self):
        r = self.run_jobs([job(target_name="collector-01"), job(target_name="collector-02")])
        self.assertEqual(r["reasons"], {"duplicate_candidate": 2})

    def test_case_and_item_overlap(self):
        r = self.run_jobs([job(item_no="0"), job(item_no="2"), job(item_no="3")])
        self.assertEqual(r["reasons"], {"candidate_case_item_overlap": 3})

    def test_distinct_items(self):
        self.assertEqual(self.run_jobs([job(), job(item_no="2")])["held"], 0)

    def test_completed_case_scope(self):
        r = self.run_jobs([job()], completed=[job(item_no="0")])
        self.assertEqual(r["reasons"], {"completed_scope_overlap": 1})

    def test_central_different_version_and_scope(self):
        db = [tuple(job(item_no="0", doc_version="v2")[k] for k in FIELDS)]
        self.assertEqual(self.run_jobs([job()], db=db)["reasons"],
                         {"existing_central_scope_overlap": 1})

    def test_completed_manifest_bad(self):
        with self.assertRaises(ValueError):
            self.run_jobs([job()], completed=[job(item_no="")])

    def test_read_only_and_duplicate_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "controller.db"
            with sqlite3.connect(path) as con:
                con.execute("CREATE TABLE central_jobs (" + ",".join(FIELDS) + ")")
                con.execute("INSERT INTO central_jobs VALUES (?,?,?,?,?,?)",
                            tuple(job()[k] for k in FIELDS))
            before = path.read_bytes()
            self.assertEqual(len(read_central(path)), 1)
            self.assertEqual(before, path.read_bytes())
            manifest = Path(tmp) / "bad.json"
            manifest.write_text('{"x": 1, "x": 2}')
            with self.assertRaises(ValueError):
                strict_json(manifest)

if __name__ == "__main__":
    unittest.main()
