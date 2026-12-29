#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pc_worker/plan_split.py — 5차(당일 문건·송달·기일) PC 분산 계획과 처리량 계산. 법원에 접속하지 않는다.

원칙
- 공인 IP 1개 = 작업 단위 1개. 한 작업 단위는 법원 1곳만 맡는다(법원 이동 없음 → 법원 사이 2~3분 대기 없음).
- 사건이 많은 법원은 사건을 나눠 여러 IP에 맡긴다(한 법원을 여러 IP가 나눠 봄).
- IP 수가 법원 수보다 적으면 사건이 많은 법원부터 맡기고 나머지는 '미확인'(08시 이후).
- IP 수가 법원 수보다 많으면 남는 IP를, IP 하나를 더 주면 가장 늦게 끝나는 법원부터 나눠 준다.

처리량 모형 (06:00~07:45 KST, 105분)
- 사건 1건 = 요청 2회(문건·송달 1회 + 기일내역 1회) + 준비 요청 1회
- 요청 간격 = 같은 법원 안 대기(평균 10초, 8~12초) + 응답 시간(--resp-sec, 기본 1.0초)
- 연속 120요청 또는 16분 뒤 10분 휴식, IP당 하루 360요청
"""
import argparse
import datetime
import json
import math
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PIPE = os.path.dirname(HERE)
KST = datetime.timezone(datetime.timedelta(hours=9))


def capacity(resp_sec=1.0, gap_sec=10.0, window_min=105, session_min=16, rest_min=10, daily=360, per_case=2):
    """한 IP가 06:00~07:45 에 보낼 수 있는 요청 수와 사건 수."""
    per_req = gap_sec + resp_sec
    t, req = 0.0, 0
    sess_start, sess_req = None, 0
    end = window_min * 60
    while True:
        if sess_start is not None and (sess_req >= 120 or t - sess_start >= session_min * 60 - 10):
            t += rest_min * 60
            sess_start, sess_req = None, 0
        if t + resp_sec > end or req >= daily:
            break
        if sess_start is None:
            sess_start = t
        t += resp_sec
        req += 1
        sess_req += 1
        t += gap_sec
    cases = max(0, (req - 1) // per_case)  # 준비 요청 1회 제외
    return {"requests": req, "cases": cases, "sec_per_request": per_req}


def load_day_cases(snapshot, day):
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
        if sa not in c["cases"]:
            c["cases"][sa] = {"court_code": cc, "court": it.get("court"), "sa_no": sa,
                              "case_no": it.get("case_no"), "sale_date": day}
    out = []
    for c in courts.values():
        rows = sorted(c["cases"].values(), key=lambda r: r["sa_no"])
        out.append({"court_code": c["court_code"], "court": c["court"], "cases": rows})
    out.sort(key=lambda c: (-len(c["cases"]), c["court_code"]))
    return out, snap.get("observed_at")


def _gain(n_cases, k, cap):
    """법원에 IP를 k개 두었을 때 08시 전(07:45)까지 볼 수 있는 사건 수."""
    return min(n_cases, k * cap)


def allocate(courts, n_ip, cap):
    """IP를 한 개씩, 추가했을 때 07:45 전 처리 사건이 가장 많이 느는 법원에 준다.
    한 IP는 법원 1곳만 본다. 사건이 많은 법원은 여러 IP가 나눠 본다."""
    alloc = {c["court_code"]: 0 for c in courts}
    size = {c["court_code"]: len(c["cases"]) for c in courts}
    for _ in range(max(0, n_ip)):
        best, best_gain = None, -1
        for c in courts:  # 사건 많은 순으로 정렬되어 있어 동률이면 큰 법원
            cc = c["court_code"]
            g = _gain(size[cc], alloc[cc] + 1, cap) - _gain(size[cc], alloc[cc], cap)
            if g > best_gain:
                best, best_gain = cc, g
        if best is None or best_gain <= 0:
            break
        alloc[best] += 1
    return {k: v for k, v in alloc.items() if v}


def plan(courts, n_ip, cap, ip_labels=None):
    alloc = allocate(courts, n_ip, cap)
    assignments, ip_no = [], 0
    for c in courts:
        k = alloc.get(c["court_code"], 0)
        if k == 0:
            continue
        rows = c["cases"]
        size = math.ceil(len(rows) / k)
        for j in range(k):
            part = rows[j * size:(j + 1) * size]
            if not part:
                continue
            ip_no += 1
            label = ip_labels[ip_no - 1] if ip_labels and ip_no - 1 < len(ip_labels) else "IP%d" % ip_no
            assignments.append({
                "shard_id": "IP%d" % ip_no, "ip_label": label,
                "court_code": c["court_code"], "court": c["court"],
                "court_cases": len(rows), "part": "%d/%d" % (j + 1, k),
                "assigned_cases": len(part),
                "planned_cases_before_0745": min(len(part), cap),
                "cases": part,
            })
    done = sum(a["planned_cases_before_0745"] for a in assignments)
    total = sum(len(c["cases"]) for c in courts)
    covered = set(alloc)
    return {
        "ip_count": n_ip,
        "capacity_cases_per_ip": cap,
        "total_cases": total,
        "planned_cases_before_0745": done,
        "unchecked_cases_after_0745": total - done,
        "courts_total": len(courts),
        "courts_assigned": len(covered),
        "courts_unassigned": [{"court_code": c["court_code"], "court": c["court"], "cases": len(c["cases"])}
                              for c in courts if c["court_code"] not in covered],
        "assignments": assignments,
    }


def main():
    ap = argparse.ArgumentParser(description="5차 PC 분산 계획 (법원 접속 없음)")
    ap.add_argument("--date", action="append", required=True, help="매각기일 YYYY-MM-DD (여러 번 가능)")
    ap.add_argument("--snapshot", default=os.path.join(PIPE, "snapshots", "schedule_2026-12-29.json"))
    ap.add_argument("--max-ips", type=int, default=6)
    ap.add_argument("--resp-sec", type=float, default=1.0)
    ap.add_argument("--gap-sec", type=float, default=10.0)
    ap.add_argument("--ips-file", help="IP 목록 JSON [{label, public_ip, pc}] (선택)")
    ap.add_argument("--write", action="store_true", help="pc_worker/plans/<날짜>/ 에 저장")
    a = ap.parse_args()

    capinfo = capacity(resp_sec=a.resp_sec, gap_sec=a.gap_sec)
    cap = capinfo["cases"]
    labels = None
    if a.ips_file:
        labels = [x.get("label") for x in json.load(open(a.ips_file, encoding="utf-8"))]
    report = {"generated_at": datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
              "snapshot": a.snapshot, "capacity_model": dict(capinfo, resp_sec=a.resp_sec, gap_sec=a.gap_sec,
                                                           window="06:00-07:45 KST"),
              "days": {}}
    for day in a.date:
        courts, observed = load_day_cases(a.snapshot, day)
        d = {"snapshot_observed_at": observed,
             "courts": [{"court_code": c["court_code"], "court": c["court"], "cases": len(c["cases"])} for c in courts],
             "total_cases": sum(len(c["cases"]) for c in courts), "by_ip_count": {}}
        for n in range(1, a.max_ips + 1):
            p = plan(courts, n, cap, labels)
            d["by_ip_count"][str(n)] = {k: v for k, v in p.items() if k != "assignments"}
            d["by_ip_count"][str(n)]["assignments"] = [
                {k: v for k, v in x.items() if k != "cases"} for x in p["assignments"]]
            if a.write:
                od = os.path.join(HERE, "plans", day)
                os.makedirs(od, exist_ok=True)
                p.update({"date": day, "stage": "s5_docs_delta", "snapshot": a.snapshot,
                          "snapshot_observed_at": observed, "capacity_model": report["capacity_model"]})
                with open(os.path.join(od, "split_%dip.json" % n), "w", encoding="utf-8") as f:
                    json.dump(p, f, ensure_ascii=False, indent=1)
        report["days"][day] = d
    if a.write:
        with open(os.path.join(HERE, "plans", "throughput_summary.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
    # 요약 표
    print("capacity per IP:", json.dumps(capinfo))
    for day, d in report["days"].items():
        print("\n%s  courts=%d cases=%d" % (day, len(d["courts"]), d["total_cases"]))
        for n, r in d["by_ip_count"].items():
            print("  IP %s: before_0745=%d / %d  courts_assigned=%d/%d  unchecked=%d" % (
                n, r["planned_cases_before_0745"], r["total_cases"], r["courts_assigned"], r["courts_total"],
                r["unchecked_cases_after_0745"]))


if __name__ == "__main__":
    main()
