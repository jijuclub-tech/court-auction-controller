#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import auto_price_guard as pg
import court_priority as cp


class CourtPriorityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.k = "B000310|2026타경1|1"
        self.v = "B000310|2026타경2|1"
        (self.root / "snapshots" / "s1_progress").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def court(self, day, price, appraisal=300, address="대전광역시 서구 둔산동 100"):
        it = {"court_code": "B000310", "case_no": "2026타경1", "item_no": "1",
              "sale_date": "20270120", "announced_min_price": price, "appraisal": appraisal,
              "min_price": 300, "address": address}
        p = self.root / "snapshots" / "s1_progress" / f"s1_progress_{day}.json"
        p.write_text(json.dumps({"updated_at": day + " 07:00:00 KST", "items": {"x": it}}, ensure_ascii=False))

    def bundle(self, name, rows):
        path = self.root / name
        content = {pg.NAME: "".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows).encode()}
        pg_info = tarfile.TarInfo(pg.NAME)
        cp.write_bundle(path, content, {pg.NAME: pg_info})
        return str(path)

    def row(self, k, price, **kw):
        r = {"case_key": k, "auction_date": "2027-01-20", "min_bid": price, "appraisal_value": 300,
             "address_raw": "대전광역시 서구 둔산동 100", "address_norm": "대전광역시 서구 둔산동 100",
             "lat": 36.35, "lng": 127.38, "coord_precision": "exact", "is_real_estate": "true",
             "source": "vendor"}
        r.update(kw)
        return r

    def run_case(self, current, previous, wins=None):
        ledger = self.root / "ledger.json.gz"
        pairs = {self.k: [[210, 300, "2027-01-20"]], self.v: [[210, 300, "2027-01-20"]]}
        ann = {self.k: [[210, "2027-01-20"]], self.v: [[210, "2027-01-20"]]}
        pg.seed_ledger(self.bundle("prev.tar.gz", previous), str(ledger))
        d = pg.load_ledger(ledger)
        d.update(price_pairs=pairs, announced_prices=ann)
        pg.save_ledger(ledger, d)
        b = self.bundle("current.tar.gz", current)
        result = cp.prepare(b, str(ledger), pairs, ann, {"items": {}}, str(self.root / "report.json"),
                            "2027-01-02", previous_bundle=str(self.root / "prev.tar.gz"),
                            pipe=str(self.root), wins=wins)
        return result, pg.read_bundle(b)[4]

    def test_latest_court_replaces_prices_address_and_logs(self):
        self.court("2027-01-01", 210)
        self.court("2027-01-02", 300, appraisal=280, address="대전광역시 서구 둔산동 101")
        wins = self.root / "wins"
        wins.mkdir()
        (wins / "winning_bids_2027-01-01.json").write_text(json.dumps({
            "source_id": "courtauction.go.kr:selectDspslSchdRsltSrch",
            "observed_at": "2027-01-02 08:00:00 KST",
            "payload": [{"court_code": "B000310", "case_no": "2026타경1", "item_no": "1",
                         "sale_date": "2027-01-20", "result_type": "매각", "winning_bid_amt": 350}]
        }, ensure_ascii=False))
        previous = [self.row(self.k, 210, winning_bid=340), self.row(self.v, 210)]
        current = [self.row(self.k, 300, winning_bid=999), self.row(self.v, 300, appraisal_value=999)]
        result, rows = self.run_case(current, previous, str(wins))
        self.assertTrue(result[4]["ok"])
        self.assertEqual(rows[self.k]["min_bid"], 300)
        self.assertEqual(rows[self.k]["appraisal_value"], 280)
        self.assertEqual(rows[self.k]["winning_bid"], 350)
        self.assertEqual(rows[self.k]["address_raw"], "대전광역시 서구 둔산동 101")
        self.assertIsNone(rows[self.k].get("lat"))
        # 법원 자료가 아닌 값은 해당 물건만 이전 값으로 보류하고 전체를 멈추지 않는다.
        self.assertEqual(rows[self.v]["min_bid"], 210)
        self.assertEqual(rows[self.v]["appraisal_value"], 300)
        self.assertGreaterEqual(result[4]["court_priority"]["held_items"], 1)
        # 이전 공고가 이력 보존
        self.assertIn([210, "2027-01-20"], result[3]["announced_prices"][self.k])
        log = self.root / "changes.jsonl"
        cp.append_log(str(log), result[4], "2027-01-02")
        entries = [json.loads(x) for x in log.read_text().splitlines()]
        e = next(x for x in entries if x["case_key"] == self.k and x["field"] == "appraisal_value"
                 and x["action"] == "updated")
        self.assertEqual((e["old"], e["new"], e["source"]), (300, 280, "court_schedule"))
        self.assertTrue(e["time"])

    def test_vendor_results_are_not_court_data(self):
        wins = self.root / "wins"
        wins.mkdir()
        (wins / "winning_bids_2027-01-01.json").write_text(json.dumps({
            "source_id": "vendor", "observed_at": "2027-01-02 08:00:00 KST",
            "payload": [{"court_code": "B000310", "case_no": "2026타경1", "item_no": "1",
                         "sale_date": "2027-01-20", "result_type": "매각", "winning_bid_amt": 999}]}))
        self.assertEqual(cp.load_court("2027-01-02", pipe=str(self.root), wins=str(wins)), {})

    def test_merge_keeps_court_values(self):
        src, _ = cp.helpers()
        self.court("2027-01-02", 300)
        court = cp.load_court("2027-01-02", pipe=str(self.root), wins=None)
        rows = {self.k: self.row(self.k, 210)}
        cp.apply_rows(rows, court)
        merged = src.merge_record(rows[self.k], self.row(self.k, 111, appraisal_value=112))
        self.assertEqual(merged["min_bid"], 300)
        self.assertEqual(merged["appraisal_value"], 300)


if __name__ == "__main__":
    unittest.main()
