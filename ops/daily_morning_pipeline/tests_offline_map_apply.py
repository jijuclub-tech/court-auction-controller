#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""지도 반영 근거·최저가 해제 오프라인 시험. 법원 요청 없음."""
import csv
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import map_guard as g
import publish_to_map as pub
import s4_changes as s4


def load_apply():
    text=(HERE/"apply_morning_bundle.sh").read_text(encoding="utf-8")
    body=text.split("<<'MORNING_PYTHON'"+chr(10),1)[1].rsplit("MORNING_PYTHON",1)[0]
    mod=types.ModuleType("apply_morning_test")
    exec(compile(body,"apply_morning_bundle.sh","exec"),mod.__dict__)
    return mod


class MapApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.k="B000210|2026타경1|1"
        self.ik="B000210|20260130000001|1"
        (self.root/"snapshots").mkdir()
        self.item={"item_key":self.ik,"court_code":"B000210","case_no":"2026타경1","item_no":"1",
                   "status_item":"01","stop_flag":"00","remark":"유치권 신고 취하서가 제출됨",
                   "sale_date":"20270105","sale_date_iso":"2027-01-05"}

    def tearDown(self):
        self.tmp.cleanup()

    def save(self):
        g.atomic_json(self.root/"snapshots/schedule_2026-12-30.json",{"items":{self.ik:self.item}})

    def run_s4(self):
        self.save()
        patches=[
            mock.patch.object(s4,"PIPE_ROOT",str(self.root)),
            mock.patch.object(s4,"SNAP_DIR",str(self.root/"snapshots")),
            mock.patch.object(s4,"DIFF_DIR",str(self.root/"diffs")),
            mock.patch.object(s4,"CHANGES_DIR",str(self.root/"changes")),
            mock.patch.object(g.pipeline_evidence,"__defaults__",(str(self.root),None)),
            mock.patch.object(s4,"trust_removed",return_value=False),
        ]
        for p in patches:p.start()
        try:
            s4.run_stage4("2026-12-30")
            return json.loads((self.root/"changes/changes_2026-12-30.json").read_text())["records"]
        finally:
            for p in reversed(patches):p.stop()

    def test_remarks_and_removed_are_not_confirmed(self):
        g.atomic_json(self.root/"diffs/schedule_diff_2026-12-30.json",{"removed":[{"item_key":"x"}]})
        records=self.run_s4()
        self.assertEqual([r["event_type"] for r in records],["WITHDRAWN_SUSPECTED"])
        self.assertFalse(records[0]["confirmed"])
        old={"case_key":self.k,"status":"진행","auction_date":"2027-01-05"}
        new=dict(old,status="취하",sale_result="취하")
        ledger={}
        rows,corrected=g.sanitize_rows([new],{self.k:old},g.pipeline_evidence(str(self.root)),ledger)
        self.assertEqual(rows,[old])
        self.assertEqual(len(corrected),1)
        # 다음 동기화가 같은 잘못된 상태를 다시 읽어도 유지하지 않는다.
        rows,corrected=g.sanitize_rows([new],{self.k:rows[0]},{},ledger)
        self.assertEqual(rows,[old])

    def test_direct_court_hearing_status_is_confirmed(self):
        g.atomic_json(self.root/"snapshots/docs_state.json",{
            "B000210|20260130000001":{"dxdy":[{"item_no":"1","when":"2027.01.05(10:00)","result":"취하"}]}
        })
        records=self.run_s4()
        confirmed=[r for r in records if r.get("confirmed")]
        self.assertEqual(len(confirmed),1)
        self.assertEqual(confirmed[0]["event_type"],"WITHDRAWN")
        e=g.pipeline_evidence(str(self.root))
        new={"case_key":self.k,"status":"취하","sale_result":"취하","auction_date":"2027-01-05"}
        rows,corrected=g.sanitize_rows([new],{},e,{})
        self.assertEqual(rows,[new])
        self.assertEqual(corrected,[])

    def test_old_hearing_does_not_cancel_new_round(self):
        self.save()
        g.atomic_json(self.root/"snapshots/docs_state.json",{
            "B000210|20260130000001":{"dxdy":[{"item_no":"1","when":"2026.12.01(10:00)","result":"취소"}]}
        })
        self.assertEqual(g.pipeline_evidence(str(self.root)),{})

    def test_recheck_text_extracts_only_first_price(self):
        p=self.root/"price_mismatch_20261229.csv"
        q=self.root/"min_price_recheck_20261229.csv"
        with open(p,"w",encoding="utf-8-sig",newline="") as f:
            w=csv.writer(f)
            w.writerow(["court_code","사건번호","물건번호","매각기일","공고최저가_notifyMinmaePrice1","목록최저가_minmaePrice","상태"])
            w.writerow(["B000210","2026타경1","1","2027-01-05","164000000","83968000","확인 필요"])
            w.writerow(["B000210","2026타경2","1","2027-01-05","200000000","100000000","법원 재확인: 확인하지 못함; 2026-12-29"])
        before=p.read_bytes()
        with open(q,"w",encoding="utf-8-sig",newline="") as f:
            w=csv.writer(f)
            w.writerow(["court_code","사건번호","물건번호","매각기일","공고최저가(notifyMinmaePrice1)","목록최저가(minmaePrice)","상태"])
            w.writerow(["B000210","2026타경1","1","2027-01-05","164000000","83968000",
                        "법원 재확인: 164,000,000원; 공고값 일치; 확인 시각 2026-12-29 12:49:40 KST; 내역: 67,174,000원"])
        with mock.patch.object(pub,"PRICE_MISMATCH_CSV",str(p)):
            needed,resolved,_=pub.price_mismatch_items()
        self.assertEqual(len(resolved),1)
        self.assertEqual(resolved[0]["confirmed_min_bid"],164000000)
        self.assertIsNone(resolved[0]["flag"])
        self.assertEqual([r["flag"] for r in needed],["최저가 확인 필요"])
        self.assertEqual(p.read_bytes(),before)
        self.assertEqual(pub._resolution_time("확인 시각 2026-12-29 12:49:40 KST"),"2026-12-29 12:49:40")

    def test_apply_verification(self):
        a=load_apply()
        def snap(rows):
            return {"rows":rows,"wins":{k:r["winning_bid"] for k,r in rows.items() if r.get("winning_bid")},"version":1}
        old={"status":"진행","sale_result":None,"min_bid":1000,"winning_bid":None,"auction_date":"2027-01-05"}
        before=snap({str(i):dict(old) for i in range(20)})
        after=snap({k:dict(v) for k,v in before["rows"].items()})
        after["rows"]["0"]["min_bid"]=800
        counts,errors=a.compare(before,after,{"0":[[1000,800,"2027-01-05"]]},{})
        self.assertEqual(counts["min_bid_reverted"],1)
        self.assertTrue(errors)
        for i in range(3):after["rows"][str(i)]["min_bid"]=1200
        counts,errors=a.compare(before,after,{},{})
        self.assertEqual(counts["min_bid_changed"],3)
        self.assertTrue(any("10%" in e for e in errors))
        before["rows"]["5"]["winning_bid"]=5000
        before=snap(before["rows"])
        _,errors=a.compare(before,snap({k:dict(v,winning_bid=None) for k,v in before["rows"].items()}),{},{})
        self.assertTrue(any("낙찰가" in e for e in errors))

    def test_checksum_failure(self):
        a=load_apply()
        bundle=self.root/"b.tar.gz";bundle.write_bytes(b"bad")
        v=self.root/"v.json";v.write_text(json.dumps({"format":1,"run_date":"2026-12-30","bundle_sha256":"0"*64}))
        with self.assertRaisesRegex(RuntimeError,"SHA-256"):
            a.precheck("2026-12-30",bundle,v)


if __name__=="__main__":
    unittest.main()
