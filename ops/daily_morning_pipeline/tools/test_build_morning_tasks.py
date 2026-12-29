#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
sys.dont_write_bytecode = True
import os, json, shutil, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_morning_tasks as m

class MorningTasksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.ops = root / "ops"
        self.pipe = self.ops / "daily_morning_pipeline"
        self.cbr = self.ops / "court_bid_recommendation"
        self.pipe.mkdir(parents=True)
        self.cbr.mkdir()
        shutil.copy(m.PIPE / "pipeline_config.json", self.pipe / "pipeline_config.json")
        self.courts = m.c.roster()
        (self.ops / "court_access_guide").mkdir()
        m.c.write_json(self.ops / "court_access_guide/court_bot_roster.json", {"bots": list(self.courts.values())})
        self.active = self.pipe / "active_court_bots.json"
        self.set_active(1)
        for p in (mock.patch.object(m.c, "OPS", self.ops),):
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"BIDGUARD_ACTIVE_COURTS": str(self.active)})
        env.start()
        self.addCleanup(env.stop)
        self.date = "2027-01-04"
        self.current = m.c.parse_time("2027-01-04T06:15:00+09:00")
        self.schedule = root / "schedule.json"
        self.items = [
            self.item("B000210", 1, "2027-01-08"),
            self.item("B000211", 2, "2027-01-04"),
            self.item("B000212", 3, "2027-01-14"),
        ]
        m.c.write_json(self.schedule, self.items)

    def set_active(self, n, paused=None):
        ordered = sorted(self.courts.values(), key=lambda b: b["num"])
        m.c.write_json(self.active, {
            "active_bots": [{"court_code": b["court_code"], "enabled_tasks": [
                "round1_bid_rec", "round2_bid_compare", "docs_dlvr_delta", "media_mentions_daily"
            ]} for b in ordered[:n]],
            "paused_court_codes": paused or [],
            "expansion": {"required_consecutive_work_days": 2},
        })

    def item(self, court, n, sale):
        return {
            "court_code": court, "case_no": f"2026타경{n}", "item_no": "1",
            "sale_date": sale, "sale_time": "10:00", "usage": "아파트",
            "address": f"서울특별시 시험로 {n}", "appraisal_amt": 100000000,
            "min_price": 70000000, "fail_count": 0, "stop_code": "00",
        }

    def change(self, court="B000210", n=1, cid="c1", date=None, field="매각기일", typ="기일변경", before="2027-01-08", after="2027-01-15"):
        date = date or self.date
        return {
            "schema_version": "1.0", "record_type": "change", "date": date, "court_code": court,
            "change_id": cid, "stage": "1",
            "record_key": m.c.key(court, f"2026타경{n}", "1", "2027-01-08"),
            "case_no": f"2026타경{n}", "item_no": "1", "sale_date": "2027-01-08",
            "change_type": typ, "field": field, "before": before, "after": after,
            "detected_at": m.at(date, "05:50"), "collector": "중앙 실행기",
            "source_url": None, "source_hash": None, "evidence_refs": ["saved.json"],
        }

    def run_build(self, write=True, date=None):
        date = date or self.date
        current = self.current if date == self.date else m.c.parse_time(m.at(date, "06:15"))
        return m.build(self.pipe, self.ops, self.cbr, date, current, write, self.schedule)

    def result(self, kind, court="B000210", date=None, **kw):
        date = date or self.date
        return dict({
            "schema_version": "1.0", "record_type": kind, "date": date,
            "court_code": court, "bot_name": self.courts[court]["bot_name"],
            "created_at": m.at(date, "07:30"),
        }, **kw)

    def test_initial_only_seoul_central_and_dry_run(self):
        manifest, tasks = self.run_build(write=False)
        self.assertEqual([t["court_code"] for t in tasks], ["B000210"])
        self.assertFalse((self.pipe / "assignments").exists())
        self.run_build()
        self.assertEqual(sorted(p.name for p in (self.pipe / "assignments" / self.date).glob("B*.json")), ["B000210.json"])

    def test_priority_and_no_work(self):
        self.set_active(3)
        _, tasks = self.run_build()
        self.assertEqual([t["court_code"] for t in tasks], ["B000211", "B000210"])
        self.assertEqual(tasks[0]["priority"], 1)
        manifest = m.c.read_json(self.pipe / "assignments" / self.date / "_manifest.json")
        self.assertEqual(manifest["idle_active_courts"], ["B000212"])

    def test_changes_only_carryover_and_reviewed(self):
        rows = [
            self.change(),
            self.change(cid="view", field="조회수", typ="기타", before=1, after=2),
            self.change(cid="same", before="a", after="a"),
        ]
        m.c.write_rows(self.pipe / "diffs" / self.date / "B000210.jsonl", rows)
        _, tasks = self.run_build()
        self.assertEqual([x["change_id"] for x in tasks[0]["changes"]], ["c1"])
        d2 = "2027-01-05"
        _, tasks = self.run_build(date=d2)
        self.assertTrue(tasks[0]["changes"][0]["carried_over"])
        review = self.result("changes_review", date=d2, change_id="c1",
                             record_key=rows[0]["record_key"], status="확인",
                             opinion="기일 변경을 확인하고 권장가를 다시 검토한다.",
                             evidence_refs=["saved.json"], bid_recheck_required=True)
        m.c.write_rows(self.pipe / "court_bots" / d2 / "B000210/changes_review.jsonl", [review])
        self.assertEqual(m.validate_results(self.pipe, d2)[1], [])
        _, tasks = self.run_build(date=d2)
        self.assertTrue(tasks[0]["changes"][0]["reviewed"])
        _, tasks = self.run_build(date="2027-01-06")
        self.assertEqual(tasks[0]["changes"], [])

    def test_media_limits_and_once_daily(self):
        items = [self.item("B000210", n, "2027-01-05") for n in range(1, 9)]
        items.append(self.item("B000210", 20, "2027-01-14"))
        m.c.write_json(self.schedule, items)
        folder = self.ops / "top100_daily_refresh_20270103"
        folder.mkdir()
        (folder / "rank_top100.csv").write_text(
            "법원코드,사건번호,물건번호,매각기일\nB000210,2026타경20,1,2027-01-14\n", encoding="utf-8")
        _, tasks = self.run_build()
        media = tasks[0]["media"]
        self.assertEqual(len(media["items"]), 5)
        self.assertEqual(media["items"][0]["record_key"], m.c.key("B000210", "2026타경20", "1", "2027-01-14"))
        st = self.result("status", status="완료", completed_at=m.at(self.date, "09:00"),
                         media_status="결과없음", media_runs=1, media_searches=10,
                         media_link_checks=0, court_site_access=False)
        m.c.write_json(self.pipe / "court_bots" / self.date / "B000210/status.json", st)
        _, tasks = self.run_build()
        self.assertEqual(tasks[0]["media"]["runs_allowed"], 0)
        self.assertEqual(m.validate_results(self.pipe, self.date)[1], [])

    def test_media_validation(self):
        _, tasks = self.run_build()
        k = tasks[0]["media"]["items"][0]["record_key"]
        good = self.result("media_mentions", mention_id="m1", record_key=k,
                           category="간접적", media_type="기사", title="확인한 기사",
                           url="https://example.com/news/1", publisher=None, published_at=None,
                           verified=True, verified_at=m.at(self.date, "07:30"),
                           summary="인근 교통 변화에 관한 자체 요약.", fact_status="미검증",
                           fact_evidence_refs=[])
        p = self.pipe / "court_bots" / self.date / "B000210/media_mentions.jsonl"
        m.c.write_rows(p, [good])
        self.assertEqual(m.validate_results(self.pipe, self.date)[1], [])
        bad = dict(good, verified=False, category="기타", url="https://www.courtauction.go.kr/")
        m.c.write_rows(p, [bad])
        self.assertGreaterEqual(len(m.validate_results(self.pipe, self.date)[1]), 1)
        m.c.write_rows(p, [dict(good, original_text="복사 원문")])
        self.assertTrue(m.validate_results(self.pipe, self.date)[1])

    def test_links_existing_bid_tasks(self):
        item = m.c.load_schedule(self.schedule)[0]
        m.bid.build(self.cbr, [item], [item["매각기일"]], self.current)
        _, tasks = self.run_build()
        self.assertEqual(tasks[0]["bid_tasks"][0]["task"], "round1")

    def test_fail_closed_and_pause(self):
        self.run_build()
        self.set_active(1, paused=["B000210"])
        _, tasks = self.run_build()
        self.assertEqual(tasks, [])
        self.assertFalse((self.pipe / "assignments" / self.date / "B000210.json").exists())
        self.assertTrue(list((self.pipe / "history").rglob("B000210*.json")))
        m.c.write_json(self.active, {"active_bots": [{"court_code": "B000211"}]})
        with self.assertRaises(ValueError):
            self.run_build()
        self.active.unlink()
        with self.assertRaises(FileNotFoundError):
            self.run_build()

    def test_budget(self):
        cfg = m.config(self.pipe)
        self.assertEqual(sum(cfg["budget"].values()), 360)
        blocked = self.current.timestamp() + 3600
        m.c.write_json(self.ops / "court_schedule_operating_state.json",
                       {"daily": {self.date: 30}, "blocked_until": blocked})
        b = m.budget_plan(cfg, self.ops, self.date, self.current)
        self.assertEqual(b["daily_limit"], 180)
        self.assertEqual(b["remaining_today"], 150)
        self.assertTrue(b["blocked_now"])
        cfg["budget"]["1"] += 1
        m.c.write_json(self.pipe / "pipeline_config.json", cfg)
        with self.assertRaises(ValueError):
            m.config(self.pipe)

    def test_expansion_requires_two_reviewed_days(self):
        for d in ("2027-01-04", "2027-01-05"):
            self.run_build(date=d)
            m.c.write_json(self.pipe / "court_bots" / d / "B000210/status.json",
                           self.result("status", date=d, status="완료", completed_at=m.at(d, "09:00"),
                                       media_status="완료", media_runs=1, media_searches=1,
                                       media_link_checks=1, court_site_access=False))
            m.c.write_json(self.pipe / "reviews" / d / "B000210.json", {
                "schema_version": "1.0", "record_type": "review", "date": d,
                "court_code": "B000210", "status": "통과", "rejection_count": 0,
                "reviewer": "ChatGPT", "reviewed_at": m.at(d, "10:00"), "comment": None})
        self.assertFalse(m.expansion_check(self.pipe, self.cbr, "2027-01-05")["eligible"])
        e = m.expansion_check(self.pipe, self.cbr, "2027-01-06")
        self.assertTrue(e["eligible"], e)
        self.assertEqual(e["next_court_code"], "B000211")
        rp = self.pipe / "reviews/2027-01-05/B000210.json"
        rv = m.c.read_json(rp)
        rv["rejection_count"] = 1
        m.c.write_json(rp, rv)
        self.assertFalse(m.expansion_check(self.pipe, self.cbr, "2027-01-06")["eligible"])
        self.assertEqual(m.c.active_codes(), ["B000210"])

    def test_reads_central_module_outputs(self):
        snap = {"run_date": self.date, "items": {}}
        for n, court in ((1, "B000210"), (2, "B000211")):
            snap["items"][str(n)] = {
                "court_code": court, "case_no": f"2026타경{n}", "item_no": "1",
                "sale_date_iso": "2027-01-08", "sale_time": "1000",
                "address": f"서울특별시 시험로 {n}", "usage": "아파트",
                "appraisal": 100000000, "min_price": 70000000, "stop_flag": "00",
            }
        m.c.write_json(self.pipe / "snapshots" / f"schedule_{self.date}.json", snap)
        base1 = {"court_code": "B000210", "case_no": "2026타경1", "item_no": "1"}
        m.c.write_json(self.pipe / "diffs" / f"schedule_diff_{self.date}.json", {
            "observed_at": "2027-01-04 05:40:00 KST",
            "added": [dict(base1, sale_date="2027-01-08")],
            "removed": [], "date_changed": [], "status_changed": [],
        })
        m.c.write_json(self.pipe / "docs_delta" / f"docs_delta_{self.date}.json", {
            "deltas": [
                {"court_code": "B000210", "case_no": "2026타경1", "sale_date": "2027-01-08",
                 "change_kind": "INITIAL_SNAPSHOT"},
                {"court_code": "B000210", "case_no": "2026타경1", "sale_date": "2027-01-08",
                 "change_kind": "CHANGED", "new_documents_count": 1, "new_services_count": 0,
                 "new_dxdy_count": 0, "alert_keywords": [], "new_documents": [{"text": "원문"}]},
            ]
        })
        m.c.write_json(self.pipe / "changes" / f"changes_{self.date}.json", {
            "records": [dict(base1, source="live_item_flag", event_type="CANCELLED",
                             prev_sale_date="2027-01-08", new_sale_date="2027-01-08")]
        })
        manifest, tasks = m.build(self.pipe, self.ops, self.cbr, self.date, self.current, True)
        self.assertTrue(manifest["schedule_source"].endswith(f"schedule_{self.date}.json"))
        self.assertEqual([t["court_code"] for t in tasks], ["B000210"])
        self.assertEqual(sorted(x["change_type"] for x in tasks[0]["changes"]), sorted(["문건", "변경", "신규"]))
        self.assertNotIn("원문", json.dumps(tasks, ensure_ascii=False))

if __name__ == "__main__":
    unittest.main()
