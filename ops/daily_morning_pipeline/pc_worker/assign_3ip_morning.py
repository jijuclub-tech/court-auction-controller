#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pc_worker/assign_3ip_morning.py — 새벽 파이프라인 공인 IP 3곳 배정 파일 생성. 법원에 접속하지 않는다.

IP
- BOX            : 박스 (s1 전국 매각기일, s2 직전 매각일 결과, s4 저장자료 비교). 5차는 박스 몫이 있을 때만.
- HO1            : 1호 DESKTOP-C09LIQ2, 공인 IP 121.152.189.253 (같은 IP의 14호·lg15·삼성TV는 법원 접속 안 함)
- RICH1          : 리치빌 1호 DESKTOP-5R67H71, 공인 IP 116.41.118.161 (같은 IP의 리치빌 2호 수집기는 그동안 쉼)

원칙
- 5차(당일 문건·송달·기일) 사건은 한 곳에만 배정한다(중복 0, 누락 0).
- 한 IP가 막히면 그 IP는 30분 쉬고, 남은 사건은 다른 IP로 옮기지 않고 08시 뒤 같은 IP가 이어받는다.
- 출력 split 파일은 docs_delta_worker.py 가 --shard <IP> --court-code <법원> 으로 읽는 형식이다.
"""
import argparse
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PIPE = os.path.dirname(HERE)
KST = datetime.timezone(datetime.timedelta(hours=9))

IPS = {
    "BOX": {"public_ip": "box", "pc": "box", "machineId": None},
    "HO1": {"public_ip": "121.152.189.253", "pc": "1호 DESKTOP-C09LIQ2", "machineId": "8443f6a5-4ef5-4aea-818e-8466785d2788",
            "same_ip_must_not_access_court": ["14호 DESKTOP-U0J0E1B", "lg15", "삼성TV tvpc-samsung"]},
    "RICH1": {"public_ip": "116.41.118.161", "pc": "리치빌 1호 DESKTOP-5R67H71", "machineId": "420e34bf-44c5-4e0d-8115-05f1d2b0d8b6",
              "same_ip_must_not_access_court": ["리치빌 2호 DESKTOP-C1QT20P (수집기 사건 경계 정지)"]},
}
EXCLUDED = ["4호", "5호", "6호", "8호", "10호"]


def load_day(snapshot, day):
    with open(snapshot, encoding="utf-8") as f:
        snap = json.load(f)
    courts = {}
    for it in (snap.get("items") or {}).values():
        if (it.get("sale_date_iso") or "") != day:
            continue
        cc, sa = it.get("court_code"), it.get("sa_no")
        if not cc or not sa:
            continue
        c = courts.setdefault(cc, {"court_code": cc, "court": it.get("court"), "cases": {}})
        c["cases"].setdefault(sa, {"court_code": cc, "court": it.get("court"), "sa_no": sa,
                                   "case_no": it.get("case_no"), "sale_date": day})
    out = []
    for c in courts.values():
        out.append({"court_code": c["court_code"], "court": c["court"],
                    "cases": sorted(c["cases"].values(), key=lambda r: r["sa_no"])})
    out.sort(key=lambda c: (-len(c["cases"]), c["court_code"]))
    return out, snap.get("observed_at")


def build(day, snapshot, box_share_cases=0):
    courts, observed = load_day(snapshot, day)
    if len(courts) != 3:
        note = "법원 수가 3이 아님: 기본 배정(큰 법원→HO1, 다음→RICH1, 나머지→BOX)을 그대로 적용"
    else:
        note = None
    # 기본: 가장 큰 법원 HO1, 두 번째 RICH1, 세 번째 BOX. 박스 몫(box_share_cases)은 세 번째 법원에서 BOX 가 앞에서부터 가진다.
    order = ["HO1", "RICH1", "BOX"]
    assignments = []
    court_lookups = []
    for idx, c in enumerate(courts):
        owner = order[idx] if idx < 3 else "BOX"
        cases = c["cases"]
        if owner == "BOX":
            n_box = min(len(cases), max(0, box_share_cases)) if box_share_cases else 0
            # 박스 몫이 0이면 세 번째 법원을 HO1·RICH1 이 절반씩 나눠 본다.
            box_part = cases[:n_box]
            rest = cases[n_box:]
            half = (len(rest) + 1) // 2
            parts = [("BOX", box_part), ("HO1", rest[:half]), ("RICH1", rest[half:])]
        else:
            parts = [(owner, cases)]
        for shard, pc_cases in parts:
            if not pc_cases:
                continue
            assignments.append({
                "shard_id": shard, "ip_label": shard, "public_ip": IPS[shard]["public_ip"],
                "court_code": c["court_code"], "court": c["court"], "court_cases": len(cases),
                "part": "%d/%d" % ([p[0] for p in parts if p[1]].index(shard) + 1, len([p for p in parts if p[1]])),
                "assigned_cases": len(pc_cases), "cases": pc_cases,
            })
    # 법원 조회(1·2·4차)는 박스만 한다. 2차 법원 목록은 court_queue 에서 읽는다.
    q = os.path.join(PIPE, "court_queue", "%s.json" % day)
    s2 = []
    if os.path.exists(q):
        with open(q, encoding="utf-8") as f:
            qd = json.load(f)
        s2 = [{"court_code": x.get("court_code"), "court": x.get("court"), "sale_date": x.get("sale_date")}
              for x in qd.get("before_08", []) if str(x.get("stage")) == "2"]
        s1 = qd.get("s1_nationwide_by_date", [])
    else:
        s1 = []
    court_lookups = [
        {"stage": "1", "what": "전국 매각기일(날짜별 전국 조회)", "shard_id": "BOX", "dates": [x.get("sale_date") for x in s1]},
        {"stage": "2", "what": "직전 매각일 매각결과(법원별)", "shard_id": "BOX", "courts": s2},
        {"stage": "4", "what": "변경·기각·취소(저장 자료 비교, 법원 요청 없음)", "shard_id": "BOX"},
    ]
    per_ip = {}
    for a in assignments:
        p = per_ip.setdefault(a["shard_id"], {"cases": 0, "courts": []})
        p["cases"] += a["assigned_cases"]
        p["courts"].append({"court_code": a["court_code"], "court": a["court"], "cases": a["assigned_cases"]})
    for k in IPS:
        per_ip.setdefault(k, {"cases": 0, "courts": []})
    return {
        "schema": "assign_3ip_morning/1",
        "generated_at": datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
        "date": day,
        "stage": "s5_docs_delta",
        "snapshot": snapshot,
        "snapshot_observed_at": observed,
        "ip_count": 3,
        "ips": IPS,
        "excluded_pcs": EXCLUDED,
        "rules": {
            "one_court_process_per_public_ip": True,
            "court_gap_seconds": [120, 180],
            "same_court_gap_seconds": [8, 12],
            "blocked_ip_rest_minutes": 30,
            "reassign_blocked_ip_cases_to_other_ip": False,
            "unfinished_after": "08:00 이후 같은 IP가 이어받음",
            "worker_deadline": "07:45",
            "central_s5_on_box": "끔(start_morning.sh/resume_after08.sh 가 이 파일이 있으면 --steps 에서 5 제외)",
        },
        "total_cases": sum(len(c["cases"]) for c in courts),
        "courts_total": len(courts),
        "per_ip": per_ip,
        "court_lookups": court_lookups,
        "assignments": assignments,
        "note": note,
    }


def verify(plan):
    seen = {}
    dup = []
    for a in plan["assignments"]:
        for c in a["cases"]:
            k = c["court_code"] + "|" + c["sa_no"]
            if k in seen:
                dup.append(k)
            seen[k] = a["shard_id"]
    courts, _ = load_day(plan["snapshot"], plan["date"])
    allk = {c["court_code"] + "|" + x["sa_no"] for c in courts for x in c["cases"]}
    missing = sorted(allk - set(seen))
    extra = sorted(set(seen) - allk)
    # 한 shard 안에서 법원별 묶음이 나뉘어 있어도 되지만, 같은 법원+shard 가 두 번 나오면 안 된다.
    pairs = [(a["shard_id"], a["court_code"]) for a in plan["assignments"]]
    return {"assigned": len(seen), "expected": len(allk), "duplicates": len(dup), "missing": len(missing),
            "extra": len(extra), "duplicate_shard_court": len(pairs) - len(set(pairs)),
            "ok": not dup and not missing and not extra and len(pairs) == len(set(pairs))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default="2026-12-30")
    ap.add_argument("--snapshot", default=None)
    ap.add_argument("--box-share-cases", type=int, default=0)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    snap = a.snapshot
    if not snap:
        cands = sorted(p for p in os.listdir(os.path.join(PIPE, "snapshots")) if p.startswith("schedule_"))
        snap = os.path.join(PIPE, "snapshots", cands[-1])
    plan = build(a.date, snap, a.box_share_cases)
    v = verify(plan)
    plan["verification"] = v
    if a.write:
        d = os.path.join(HERE, "plans", a.date)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "assign_3ip_morning.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        v["path"] = p
    print(json.dumps({"verification": v, "per_ip": plan["per_ip"], "total_cases": plan["total_cases"]}, ensure_ascii=False, indent=1))
    return 0 if v["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
