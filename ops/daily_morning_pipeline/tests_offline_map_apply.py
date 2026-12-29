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


    def load_sources(self):
        import importlib.util
        candidates=[HERE.parent/"naver_auction_map"/"auction_sources.py",
                    Path(pub.MAP_ROOT)/"auction_sources.py"]
        path=next(p for p in candidates if p.exists())
        spec=importlib.util.spec_from_file_location("auction_sources_test",path)
        mod=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def history_csv(self,path):
        path.parent.mkdir(parents=True,exist_ok=True)
        with open(path,"w",encoding="utf-8-sig",newline="") as f:
            w=csv.writer(f)
            w.writerow(["court_code","법원","사건번호","물건번호","기일","기일종류","최저가","감정가","결과","확인시각"])
            w.writerow(["B000210","서울중앙지방법원","2026타경1","1","2026.10.16(10:00)","매각기일",
                        "80000000","200000000","유찰","2026-12-29 13:50:00 KST"])

    def test_history_archives_do_not_overwrite_current_map(self):
        src=self.load_sources()
        sources=self.root/"sources";sources.mkdir()
        data=self.root/"data";(data/"incoming").mkdir(parents=True)
        current={"case_key":self.k,"court_code":"B000210","case_number":"2026타경1","item_number":"1",
                 "status":"진행","min_bid":164000000,"appraisal_value":200000000,
                 "auction_date":"2027-01-05","observed_at":"2026-12-29T12:00:00+09:00"}
        g.write_jsonl(data/"incoming"/"auction_collected.jsonl",[current])
        archive=sources/"price_recheck_20261229"
        history=archive/"price_and_schedule_history_20261229.csv"
        self.history_csv(history)
        copied=sources/"renamed_copy.csv"
        self.history_csv(copied)
        renamed=sources/"price_and_schedule_history_20261230.csv"
        self.history_csv(renamed)
        # 다른 형식으로 저장된 재확인 요약도 현재 물건 입력에서 제외한다.
        (archive/"summary.json").write_text(json.dumps({
            "court_code":"B000210","case_number":"2026타경1","item_number":"1",
            "min_bid":70000000,"status":"유찰","sale_result":"유찰"}),encoding="utf-8")
        cache=data/"cache.json.gz"
        # 이전 버전의 CSV 캐시가 있어도 이름만 바꾼 기일내역을 다시 읽는다.
        import gzip
        st=copied.stat()
        with gzip.open(cache,"wt",encoding="utf-8") as f:
            json.dump({str(copied):{"sig":[st.st_mtime_ns,st.st_size,3],
                       "rows":[{"court_code":"B000210","case_number":"2026타경1","item_number":"1",
                                "min_bid":80000000,"status":"유찰","sale_result":"유찰",
                                "observed_at":"2026-12-29T13:50:00+09:00"}]}},f)
        for today in ("2026-12-29","2026-12-30"):
            result=src.collect([sources],data,today=today,cache_path=cache)
            self.assertEqual(result["errors"],[])
            self.assertEqual(len(result["items"]),1)
            row=result["items"][0]
            self.assertEqual(row["min_bid"],164000000)
            self.assertEqual(row["status"],"진행")
            self.assertFalse(row.get("sale_result"))
            src.save_collection(result,data)
        self.assertEqual(list(src.discover([archive])),[])
        self.assertIn(archive/"summary.json",list(src.discover([sources],include_price_recheck=True)))

        # 정상적인 현재 물건 자료는 계속 반영한다.
        normal=sources/"current.csv"
        with open(normal,"w",encoding="utf-8",newline="") as f:
            w=csv.writer(f)
            w.writerow(["court_code","case_number","item_number","auction_date","min_bid","status","observed_at","address"])
            w.writerow(["B000210","2026타경1","1","2027-02-05",131200000,"진행","2026-12-30T06:00:00+09:00","서울특별시 중구 시험로 1"])
        row=src.collect([sources],data,today="2026-12-30",cache_path=cache)["items"][0]
        self.assertEqual((row["min_bid"],row["auction_date"]),(131200000,"2027-02-05"))

    def test_recheck_archive_remains_verification_evidence(self):
        src=self.load_sources()
        sources=self.root/"sources"
        archive=sources/"price_recheck_20261229";archive.mkdir(parents=True)
        g.atomic_json(archive/"raw.json",{"boCd":"B000210","userPrintCsNo":"2026타경1","srnSaNo":"20260130000001",
            "dspslGdsSeq":"1","maeGiil":"20270105","notifyMinmaePrice1":164000000,"minmaePrice":80000000})
        mp=self.root/"map";(mp/"data").mkdir(parents=True)
        g.atomic_json(mp/"data"/"daily_sources.json",{"roots":[str(sources)]})
        with mock.patch.dict(sys.modules,{"auction_sources":src}):
            prices,_=g.scan_saved(str(mp),str(self.root/"pipeline"),"2026-12-30")
        self.assertIn([164000000,80000000,"2027-01-05"],prices.get(self.k,[]))


    def test_reversion_failure_reports_case_and_values(self):
        a=load_apply()
        def snap(rows):
            return {"rows":rows,"wins":{k:r["winning_bid"] for k,r in rows.items() if r.get("winning_bid")},"version":1}
        old={"status":"진행","sale_result":None,"min_bid":164000000,"winning_bid":None,"auction_date":"2027-01-05"}
        pairs={self.k:[[164000000,80000000,"2027-01-05"],[84000000,80000000,"2026-10-16"]]}
        before=snap({self.k:dict(old)})
        after=snap({self.k:dict(old,min_bid=80000000)})
        counts,errors=a.compare(before,after,pairs,{})
        self.assertEqual(counts["min_bid_reverted"],1)
        self.assertTrue(any(e.startswith("공고 최저가가 목록 최저가로 되돌아감") for e in errors))
        for value in ("2026타경1","164000000","80000000"):
            self.assertIn(value," ".join(errors))
        d=counts["error_details"]["min_bid_reverted"][0]
        self.assertEqual(d["case_number"],"2026타경1")
        self.assertEqual(d["before"]["min_bid"],164000000)
        self.assertEqual(d["after"]["min_bid"],80000000)
        self.assertEqual((d["announced_price"],d["list_price"]),(164000000,80000000))

        counts,errors=a.compare(after,before,pairs,{})
        self.assertEqual(counts["min_bid_reverted"],0)
        self.assertNotIn("min_bid_reverted",counts["error_details"])
        counts,errors=a.compare(before,before,pairs,{})
        self.assertEqual(errors,[])
        self.assertEqual(counts["error_details"],{})

        # 다른 종류의 검사 실패도 사건번호와 전후 값을 남긴다.
        before=snap({self.k:dict(old,winning_bid=170000000)})
        after=snap({self.k:dict(old,min_bid=100000000,winning_bid=None,status="취하",sale_result="취하")})
        counts,errors=a.compare(before,after,{}, {})
        self.assertEqual(set(counts["error_details"]),
                         {"winning_bid_changes","min_bid_changes","unverified_status_changes"})
        for entries in counts["error_details"].values():
            self.assertEqual(entries[0]["case_key"],self.k)
        counts,errors=a.compare(before,snap({}),{}, {})
        self.assertEqual(counts["error_details"]["missing_items"][0]["before"]["winning_bid"],170000000)


if __name__=="__main__":
    unittest.main()
