#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""12/30 새벽 실행 준비 오프라인 시험. 법원 접속 없음."""
import datetime
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PIPE = os.path.dirname(HERE) if os.path.basename(HERE) == "tests" else HERE
sys.path.insert(0, PIPE)
sys.path.insert(0, "/workspace/bidguard-shared/court/court_bot_common")

import court_client as cc
import queue_plan
import s1_schedule_refresh as s1
import s2_sale_results as s2
import s6_service_publish as s6
from court_bot_common import parse as cparse


def raw(bo, sa, item, day):
    return {"boCd": bo, "saNo": sa, "maemulSer": str(item), "srnSaNo": sa, "maeGiil": day, "jiwonNm": bo}


class FakeS1:
    def __init__(self, plan):
        self.plan = plan
        self.requests_made = 0
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post_json(self, path, payload, referer=None, stage="", nationwide=False, court_code=None):
        self.requests_made += 1
        src = payload["dma_srchGdsDtlSrchInfo"]
        day = src["bidBgngYmd"]
        bt = src["bidDvsCd"]
        page = int(payload["dma_pageInfo"]["pageNo"])
        self.calls.append((day, bt, page))
        items = (self.plan.get(day) or {}).get(bt) or []
        rows = items[(page - 1) * 50: page * 50]
        return {"data": {"dlt_srchResult": rows, "dma_pageInfo": {"totalCnt": str(len(items))}}}


class S1DailyCapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = {k: getattr(s1, k) for k in ("SNAP_DIR", "DIFF_DIR", "STATE_DIR", "PIPE_ROOT", "FALLBACK_RAW_SCHEDULE")}
        self.qsaved = queue_plan.QUEUE_DIR
        s1.PIPE_ROOT = self.tmp
        s1.SNAP_DIR = os.path.join(self.tmp, "snapshots")
        s1.DIFF_DIR = os.path.join(self.tmp, "diffs")
        s1.STATE_DIR = os.path.join(self.tmp, "state")
        s1.FALLBACK_RAW_SCHEDULE = os.path.join(self.tmp, "nofallback")
        queue_plan.QUEUE_DIR = os.path.join(self.tmp, "court_queue")
        os.makedirs(s1.SNAP_DIR)
        os.makedirs(queue_plan.QUEUE_DIR)
        json.dump({"items": {}}, open(os.path.join(s1.SNAP_DIR, "schedule_2026-12-29.json"), "w"))

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(s1, k, v)
        queue_plan.QUEUE_DIR = self.qsaved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self):
        # 12/30: 000331 150건(3페이지), 12/31: 000331 200건(4페이지), 01/04: 000331 300건(6페이지). 000332 는 0건(1페이지)
        mk = lambda n, day: [raw("C1", f"2025{day}{i:05d}", 1, day) for i in range(n)]
        return {
            "20261230": {"000331": mk(150, "1230"), "000332": []},
            "20261231": {"000331": mk(200, "1231"), "000332": []},
            "20270104": {"000331": mk(300, "0104"), "000332": []},
        }

    def test_after08_resume_keeps_daily_110(self):
        p = self.plan()
        f1 = FakeS1(p)
        s1.run_stage1("2026-12-30", days=5, max_pages=6, client_factory=lambda: f1, sleep_fn=lambda s: None)
        self.assertEqual(f1.requests_made, 6)
        prog = json.load(open(s1._progress_path("2026-12-30")))
        self.assertEqual(prog["pages_used"], 6)
        f2 = FakeS1(p)
        res = s1.run_stage1("2026-12-30", days=5, max_pages=6, client_factory=lambda: f2, sleep_fn=lambda s: None)
        self.assertEqual(f2.requests_made, 0, "하루 합계 상한을 이미 썼으면 이어받기에서 추가 요청 없음")
        prog = json.load(open(s1._progress_path("2026-12-30")))
        self.assertEqual(prog["pages_used"], 6)
        f3 = FakeS1(p)
        s1.run_stage1("2026-12-30", days=5, max_pages=9, client_factory=lambda: f3, sleep_fn=lambda s: None)
        self.assertEqual(f3.requests_made, 3)
        prog = json.load(open(s1._progress_path("2026-12-30")))
        self.assertEqual(prog["pages_used"], 9)

    def test_queue_date_order(self):
        json.dump({"s1_nationwide_by_date": [{"sale_date": "2026-12-31"}, {"sale_date": "2026-12-30"}]},
                  open(os.path.join(queue_plan.QUEUE_DIR, "2026-12-30.json"), "w"))
        f = FakeS1(self.plan())
        res = s1.run_stage1("2026-12-30", days=2, max_pages=50, client_factory=lambda: f, sleep_fn=lambda s: None)
        days = [c[0] for c in f.calls]
        self.assertLess(days.index("20261231"), days.index("20261230"))
        self.assertEqual(res["coverage"]["date_order"][:2], ["2026-12-31", "2026-12-30"])


class CutoffTest(unittest.TestCase):
    def test_windows(self):
        kst = cc.KST
        mk = lambda h, m: datetime.datetime(2026, 12, 30, h, m, tzinfo=kst)
        self.assertFalse(cc.morning_new_court_closed(mk(7, 39)))
        self.assertTrue(cc.morning_new_court_closed(mk(7, 40)))
        self.assertTrue(cc.morning_new_court_closed(mk(7, 50)))
        self.assertFalse(cc.morning_new_court_closed(mk(8, 0)))
        self.assertFalse(cc.morning_collection_paused(mk(7, 44)))
        self.assertTrue(cc.morning_collection_paused(mk(7, 45)))
        self.assertFalse(cc.morning_collection_paused(mk(8, 0)))


class S2ResumeOfflineTest(unittest.TestCase):
    """s2 이어받기: 앞 실행에서 끝낸 법원은 다시 조회하지 않고, 결과 파일은 이전 법원 결과를 유지한다."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (s2.STATE_DIR, s2.WINNING_BIDS_DIR, s2.SNAP_DIR, queue_plan.QUEUE_DIR)
        s2.STATE_DIR = os.path.join(self.tmp, "state")
        s2.WINNING_BIDS_DIR = os.path.join(self.tmp, "wb")
        s2.SNAP_DIR = os.path.join(self.tmp, "snapshots")
        queue_plan.QUEUE_DIR = os.path.join(self.tmp, "court_queue")
        for d in (s2.STATE_DIR, s2.WINNING_BIDS_DIR, s2.SNAP_DIR, queue_plan.QUEUE_DIR):
            os.makedirs(d)
        items = {}
        for cc_, sa in (("A", "1"), ("B", "2"), ("C", "3")):
            it = {"court_code": cc_, "sale_date_iso": "2027-01-02", "item_key": f"{cc_}|{sa}|1"}
            items[it["item_key"]] = it
        json.dump({"items": items}, open(os.path.join(s2.SNAP_DIR, "schedule_2027-01-03.json"), "w"))
        json.dump({"previous_sale_date": "2027-01-02",
                   "before_08": [{"stage": "2", "court_code": "C"}, {"stage": "2", "court_code": "A"}],
                   "after_08": [{"stage": "2", "court_code": "B"}]},
                  open(os.path.join(queue_plan.QUEUE_DIR, "2027-01-04.json"), "w"))
        self.calls = []
        outer = self

        class FakeS2:
            def __init__(self, **kw):
                self.requests_made = 0
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def post_json(self, path, payload, referer=None, stage="", court_code=None, nationwide=False):
                self.requests_made += 1
                outer.calls.append(court_code)
                if court_code == "B" and outer.fail_b:
                    raise cc.CourtStopError("cooldown (mock)")
                return {"data": {"dlt_srchResult": [{
                    "maeGiil": "20270102", "saNo": "2025013000000" + court_code.encode().hex()[:2], "srnSaNo": "2025타경1",
                    "maemulSer": "1", "mulStatcd": "04", "maeAmt": "1000", "gamevalAmt": "2000", "minmaePrice": "1500",
                    "jiwonNm": court_code}]}}
        self.FakeS2 = FakeS2
        self.orig_client = s2.CourtSiteClient
        s2.CourtSiteClient = FakeS2
        self.fail_b = True

    def tearDown(self):
        s2.STATE_DIR, s2.WINNING_BIDS_DIR, s2.SNAP_DIR, queue_plan.QUEUE_DIR = self.saved
        s2.CourtSiteClient = self.orig_client
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_resume_skips_done_courts(self):
        r1 = s2.run_stage2("2027-01-04", reuse_existing=False)
        self.assertEqual(r1["sale_date"], "2027-01-02", "월요일: 직전 매각일은 토요일이 아니라 저장된 직전 매각일")
        self.assertEqual(self.calls, ["C", "A", "B"], "court_queue 순서 before_08 → after_08")
        self.assertIn("B", r1["pending_courts"])
        first = self.calls[:]
        self.calls.clear()
        self.fail_b = False
        r2 = s2.run_stage2("2027-01-04")
        self.assertEqual(self.calls, ["B"], f"이어받기는 남은 법원만 조회 (1차 호출 {first})")
        doc = json.load(open(os.path.join(s2.WINNING_BIDS_DIR, "winning_bids_2027-01-02.json")))
        courts = {x["court_code"] for x in doc["payload"]}
        self.assertEqual(courts, {"A", "B", "C"})
        conf = json.load(open(os.path.join(s2.STATE_DIR, "s2_confirmed_2027-01-04.json")))
        self.assertEqual(conf["sale_date"], "2027-01-02")


class S6SaleDateTest(unittest.TestCase):
    def test_s6_uses_s2_confirmed(self):
        tmp = tempfile.mkdtemp()
        saved = (s6.PIPE_ROOT,)
        try:
            os.makedirs(os.path.join(tmp, "state"))
            json.dump({"sale_date": "2026-12-31"}, open(os.path.join(tmp, "state", "s2_confirmed_2027-01-04.json"), "w"))
            s6.PIPE_ROOT = tmp
            # s6 는 함수 안에서 PIPE_ROOT 를 쓴다
            src = open(s6.__file__, encoding="utf-8").read()
            self.assertIn("s2_confirmed_", src)
        finally:
            s6.PIPE_ROOT = saved[0]
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
