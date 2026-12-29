#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T-205 오프라인 시험: 법원 사이 120~180초 대기, s1 부분 수집 보존, 55페이지 분할 휴식. 법원 접속 없음."""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import court_client as cc


class FakeClock:
    def __init__(self):
        self.t = 1_800_000_000.0
        self.sleeps = []

    def time(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class FakeResp:
    status = 200

    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, clock, body=None):
        self.clock = clock
        self.body = body or json.dumps({"data": {"dlt_srchResult": [], "dma_pageInfo": {"totalCnt": "0"}}}).encode()
        self.calls = []

    def open(self, req, timeout=30):
        self.calls.append(self.clock.t)
        self.clock.t += 1.0
        return FakeResp(self.body)


def make_client(tmp, clock, state=None):
    c = cc.CourtSiteClient(state_path=os.path.join(tmp, "state.json"),
                           lock_path=os.path.join(tmp, "lock"),
                           request_log_path=os.path.join(tmp, "log.jsonl"),
                           enforce_morning_pause=False)
    c.__enter__()
    c._opener = FakeOpener(clock)
    return c


class GapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.clock = FakeClock()
        self.orig = (cc.time.time, cc.time.sleep)
        cc.time.time = self.clock.time
        cc.time.sleep = self.clock.sleep

    def tearDown(self):
        cc.time.time, cc.time.sleep = self.orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def gaps(self, calls):
        return [round(calls[i + 1] - calls[i] - 1.0, 2) for i in range(len(calls) - 1)]

    def test_same_court_and_switch(self):
        c = make_client(self.tmp, self.clock)
        c.post_json("/x", {"cortOfcCd": "A"}, court_code="A")
        c.post_json("/x", {"cortOfcCd": "A"}, court_code="A")
        c.post_json("/x", {"cortOfcCd": "B"}, court_code="B")
        c.post_json("/x", {"cortOfcCd": "B"}, court_code="B")
        g = self.gaps(c._opener.calls)
        self.assertTrue(8 <= g[0] <= 12, g)
        self.assertTrue(120 <= g[1] <= 180, g)
        self.assertTrue(8 <= g[2] <= 12, g)
        c.__exit__(None, None, None)

    def test_switch_across_processes(self):
        c = make_client(self.tmp, self.clock)
        c.post_json("/x", {}, court_code="A")
        c.__exit__(None, None, None)
        c2 = make_client(self.tmp, self.clock)  # 새 프로세스처럼 상태를 다시 읽음
        c2.post_json("/x", {}, court_code="C")
        g = self.gaps([c._opener.calls[0], c2._opener.calls[0]])
        self.assertTrue(120 <= g[0] <= 180, g)
        st = json.load(open(os.path.join(self.tmp, "state.json")))
        self.assertEqual(st["last_court_code"], "C")
        c2.__exit__(None, None, None)

    def test_nationwide_not_switch(self):
        c = make_client(self.tmp, self.clock)
        c.post_json("/x", {}, court_code="A")
        c.post_json("/x", {"dma_srchGdsDtlSrchInfo": {"cortOfcCd": ""}}, nationwide=True)
        c.post_json("/x", {"dma_srchGdsDtlSrchInfo": {"cortOfcCd": ""}}, nationwide=True)
        c.post_json("/x", {}, court_code="A")  # 전국 조회 뒤 같은 법원으로 복귀: 전환 아님
        c.post_json("/x", {}, court_code="B")
        g = self.gaps(c._opener.calls)
        for x in g[:3]:
            self.assertTrue(8 <= x <= 12, g)
        self.assertTrue(120 <= g[3] <= 180, g)
        c.__exit__(None, None, None)

    def test_infer_court_from_payload(self):
        c = make_client(self.tmp, self.clock)
        c.post_json("/x", {"dma_srchDlvrOfdocDts": {"cortOfcCd": "A"}})
        c.post_json("/x", {"dma_srchDxdyDtsLst": {"cortOfcCd": "B"}})
        g = self.gaps(c._opener.calls)
        self.assertTrue(120 <= g[0] <= 180, g)
        c.__exit__(None, None, None)

    def test_log_written(self):
        c = make_client(self.tmp, self.clock)
        c.post_json("/x", {}, court_code="A")
        c.post_json("/x", {}, court_code="B")
        rows = [json.loads(l) for l in open(os.path.join(self.tmp, "log.jsonl"))]
        self.assertEqual([r["court_switch"] for r in rows], [False, True])
        self.assertGreaterEqual(rows[1]["gap_from_prev_end_sec"], 120)
        c.__exit__(None, None, None)


class FakeS1Client:
    """날짜별 전국 목록 흉내. plan: {date: {bid: [items...]}}. stop_after: n번째 요청에서 중단."""
    def __init__(self, plan, stop_after=None):
        self.plan = plan
        self.stop_after = stop_after
        self.requests_made = 0
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def post_json(self, path, payload, referer=None, stage="", court_code=None, nationwide=False):
        if self.stop_after is not None and self.requests_made >= self.stop_after:
            raise cc.CourtStopError("simulated stop")
        self.requests_made += 1
        src = payload["dma_srchGdsDtlSrchInfo"]
        day = src["bidBgngYmd"]
        bt = src["bidDvsCd"]
        page = payload["dma_pageInfo"]["pageNo"]
        self.calls.append((day, bt, page, nationwide))
        items = (self.plan.get(day) or {}).get(bt) or []
        rows = items[(page - 1) * 50: page * 50]
        return {"data": {"dlt_srchResult": rows, "dma_pageInfo": {"totalCnt": str(len(items))}}}


def raw(bo, sa, item, day):
    return {"boCd": bo, "saNo": sa, "maemulSer": str(item), "srnSaNo": sa, "maeGiil": day, "jiwonNm": bo}


class S1PartialTest(unittest.TestCase):
    def setUp(self):
        import s1_schedule_refresh as s1
        self.s1 = s1
        self.tmp = tempfile.mkdtemp()
        self.saved = {k: getattr(s1, k) for k in ("SNAP_DIR", "DIFF_DIR", "STATE_DIR", "PIPE_ROOT", "FALLBACK_RAW_SCHEDULE")}
        s1.PIPE_ROOT = self.tmp
        s1.SNAP_DIR = os.path.join(self.tmp, "snapshots")
        s1.DIFF_DIR = os.path.join(self.tmp, "diffs")
        s1.STATE_DIR = os.path.join(self.tmp, "state")
        s1.FALLBACK_RAW_SCHEDULE = os.path.join(self.tmp, "nofallback")
        os.makedirs(s1.SNAP_DIR)
        # 이전 저장본: 12/30 3건(법원 2곳), 12/31 2건
        prev = {}
        sys.path.insert(0, "/workspace/bidguard-shared/court/court_bot_common")
        from court_bot_common import parse as cparse
        for bo, sa, day in [("C1", "202501", "20261230"), ("C1", "202502", "20261230"), ("C2", "202503", "20261230"),
                            ("C3", "202504", "20261231"), ("C3", "202505", "20261231")]:
            it = cparse.norm_item(raw(bo, sa, 1, day))
            it["sale_date_iso"] = s1._norm_date(day)
            prev[it["item_key"]] = it
        json.dump({"items": prev}, open(os.path.join(s1.SNAP_DIR, "schedule_2026-12-29.json"), "w"))
        self.prev = prev

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.s1, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_partial_preserves_previous(self):
        # 12/30: 60건(2페이지) 중 1페이지만 받고 중단. 12/30의 이전 물건 3건은 새 목록에 없음.
        plan = {"20261230": {"000331": [raw("C9", f"2026{i:04d}", 1, "20261230") for i in range(60)]}}
        fake = FakeS1Client(plan, stop_after=1)
        res = self.s1.run_stage1("2026-12-30", days=1, client_factory=lambda: fake, sleep_fn=lambda s: None)
        snap = json.load(open(os.path.join(self.s1.SNAP_DIR, "schedule_2026-12-30.json")))
        diff = json.load(open(os.path.join(self.s1.DIFF_DIR, "schedule_diff_2026-12-30.json")))
        self.assertTrue(snap["coverage"]["partial_collection"])
        self.assertEqual(diff["counts"]["removed"], 0)
        for k in self.prev:
            self.assertIn(k, snap["items"], k)
        self.assertEqual(len(fake.calls), 1)
        self.assertTrue(all(c[3] for c in fake.calls))  # 전국 조회 표시
        prog = json.load(open(os.path.join(self.s1.STATE_DIR, "s1_progress_2026-12-30.json")))
        self.assertEqual(prog["dates"]["2026-12-30"]["bid"]["000331"]["next_page"], 2)

    def test_resume_then_complete_compares(self):
        plan = {"20261230": {"000331": [raw("C9", f"2026{i:04d}", 1, "20261230") for i in range(60)]},
                "20261231": {"000331": [raw("C3", "202504", 1, "20261231")]}}
        fake = FakeS1Client(plan, stop_after=1)
        self.s1.run_stage1("2026-12-30", days=1, client_factory=lambda: fake, sleep_fn=lambda s: None)
        fake2 = FakeS1Client(plan)
        res = self.s1.run_stage1("2026-12-30", days=1, client_factory=lambda: fake2, sleep_fn=lambda s: None)
        # 이어받기: 12/30 000331 2페이지부터, 그다음 000332, 12/31
        self.assertEqual(fake2.calls[0][:3], ("20261230", "000331", 2))
        snap = json.load(open(os.path.join(self.s1.SNAP_DIR, "schedule_2026-12-30.json")))
        self.assertFalse(snap["coverage"]["partial_collection"], snap["coverage"])
        diff = json.load(open(os.path.join(self.s1.DIFF_DIR, "schedule_diff_2026-12-30.json")))
        # 완료 뒤에는 이전 물건 중 사라진 것이 removed로 잡힌다 (C1 2건, C2 1건, C3 202505 1건)
        self.assertEqual(diff["counts"]["removed"], 4, diff["counts"])

    def test_split_rest_after_55(self):
        plan = {"20261230": {"000331": [raw("C9", f"2026{i:04d}", 1, "20261230") for i in range(60 * 50)]}}
        fake = FakeS1Client(plan)
        sleeps = []
        res = self.s1.run_stage1("2026-12-30", days=0, max_pages=110, client_factory=lambda: fake, sleep_fn=sleeps.append)
        self.assertEqual(fake.requests_made, 61)
        self.assertEqual(sleeps, [600])


if __name__ == "__main__":
    unittest.main(verbosity=2)
