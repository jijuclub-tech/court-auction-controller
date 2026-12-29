#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pc_worker/merge_shards.py — IP별 5차 결과를 모아 docs_delta/docs_delta_<날짜>.json 과 state/s5_checked_<날짜>.json 에 합친다.

- 법원 접속 없음. 결과 폴더(여러 개 가능)에서 docs_delta_<날짜>_<법원>_<IP>.json 을 읽는다.
- 같은 사건이 두 IP 결과에 있으면 중복으로 기록하고 먼저 온 것만 쓴다.
- 배정 파일 기준으로 확인 못 한 사건을 IP별로 센다. 막힌 IP의 남은 사건은 다른 IP 결과로 채우지 않는다.
- 기존 docs_delta 파일은 history/docs_delta/ 로 옮긴 뒤 새로 쓴다(삭제 없음).
"""
import argparse
import datetime
import glob
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PIPE = os.path.dirname(HERE)
KST = datetime.timezone(datetime.timedelta(hours=9))


def rj(p, d=None):
    try:
        with open(p, encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--results-dir", action="append", required=True)
    ap.add_argument("--pipe-root", default=PIPE)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    plan = rj(a.plan)
    owner = {}
    for x in plan["assignments"]:
        for c in x["cases"]:
            owner[x["court_code"] + "|" + c["sa_no"]] = x["shard_id"]
    merged, dups, foreign, sources, shard_status = {}, [], [], [], {}
    checked = set()
    for rd in a.results_dir:
        for p in sorted(glob.glob(os.path.join(rd, "**", "docs_delta_%s_*.json" % a.date), recursive=True)):
            d = rj(p)
            if not isinstance(d, dict) or "deltas" not in d:
                continue
            shard = d.get("shard")
            sources.append(p)
            for rec in d.get("deltas") or []:
                k = rec.get("case_key")
                if not k:
                    continue
                if k not in owner:
                    foreign.append(k)
                    continue
                if owner[k] != shard:
                    foreign.append(k)  # 다른 IP 몫을 조회한 결과: 쓰지 않음
                    continue
                if k in merged:
                    dups.append(k)
                    continue
                merged[k] = rec
                checked.add(k)
        for p in sorted(glob.glob(os.path.join(rd, "**", "status_%s_*.json" % a.date), recursive=True)):
            s = rj(p) or {}
            if s.get("shard"):
                shard_status.setdefault(s["shard"], []).append({"court_code": s.get("court_code"), "status": s.get("status"),
                                                                 "stop_reason": s.get("stop_reason")})
    per_ip = {}
    for k, sh in owner.items():
        p = per_ip.setdefault(sh, {"assigned": 0, "checked": 0, "unchecked": 0})
        p["assigned"] += 1
        if k in checked:
            p["checked"] += 1
        else:
            p["unchecked"] += 1
    deltas = list(merged.values())
    out = {
        "run_date": a.date,
        "observed_at": datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST"),
        "source": "pc_worker 3 IP merge",
        "total_candidates": len(owner),
        "checked_cases": len(checked),
        "unchanged_cases": sum(1 for d in deltas if d.get("change_kind") == "UNCHANGED"),
        "initial_snapshot_cases": sum(1 for d in deltas if d.get("change_kind") == "INITIAL_SNAPSHOT"),
        "changed_cases": sum(1 for d in deltas if d.get("change_kind") == "CHANGED"),
        "unchecked_cases": len(owner) - len(checked),
        "per_ip": per_ip,
        "shard_status": shard_status,
        "duplicates_ignored": sorted(set(dups)),
        "foreign_ignored": sorted(set(foreign)),
        "sources": sources,
        "deltas": deltas,
        "errors": [],
    }
    if a.write:
        dd = os.path.join(a.pipe_root, "docs_delta")
        os.makedirs(dd, exist_ok=True)
        p = os.path.join(dd, "docs_delta_%s.json" % a.date)
        if os.path.exists(p):
            h = os.path.join(a.pipe_root, "history", "docs_delta")
            os.makedirs(h, exist_ok=True)
            shutil.copy2(p, os.path.join(h, "docs_delta_%s.%s.json" % (a.date, datetime.datetime.now(KST).strftime("%H%M%S"))))
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        st = os.path.join(a.pipe_root, "state")
        os.makedirs(st, exist_ok=True)
        sp = os.path.join(st, "s5_checked_%s.json" % a.date)
        prev = set((rj(sp, {}) or {}).get("checked_case_keys") or [])
        with open(sp, "w", encoding="utf-8") as f:
            json.dump({"run_date": a.date, "updated_at": out["observed_at"], "checked_case_keys": sorted(prev | checked)}, f, ensure_ascii=False, indent=1)
        up = os.path.join(st, "unchecked_%s.json" % a.date)
        u = rj(up, {}) or {}
        u.update({"run_date": a.date, "updated_at": out["observed_at"], "s5_unchecked_cases": out["unchecked_cases"],
                  "s5_unchecked_by_ip": {k: v["unchecked"] for k, v in per_ip.items()}})
        with open(up, "w", encoding="utf-8") as f:
            json.dump(u, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: out[k] for k in ("checked_cases", "unchecked_cases", "per_ip", "duplicates_ignored", "foreign_ignored", "changed_cases")}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
