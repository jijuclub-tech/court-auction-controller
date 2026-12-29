#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage 4 (4차): 변경·기각·취소·취하·정지 물건 목록 생성.

입력:
- Stage 1 스냅샷 (snapshots/schedule_<date>.json)
- Stage 1 Diff (diffs/schedule_diff_<date>.json)
출력:
- changes/changes_<date>.json, .csv, .md
"""
import argparse
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from court_client import now_kst_str, today_kst, trust_removed

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(PIPE_ROOT, "snapshots")
DIFF_DIR = os.path.join(PIPE_ROOT, "diffs")
CHANGES_DIR = os.path.join(PIPE_ROOT, "changes")

KEYWORDS = [
    ("취하", "WITHDRAWN"),
    ("각하", "DISMISSED"),
    ("기각", "REJECTED"),
    ("취소", "CANCELLED"),
    ("기일변경", "DATE_CHANGED"),
    ("연기", "POSTPONED"),
    ("집행정지", "EXECUTION_STOPPED"),
    ("매각정지", "SALE_STOPPED"),
    ("정지", "STOPPED"),
]


def run_stage4(run_date: str, dry_run: bool = False) -> dict:
    t0 = time.time()
    os.makedirs(CHANGES_DIR, exist_ok=True)

    snap_path = os.path.join(SNAP_DIR, f"schedule_{run_date}.json")
    diff_path = os.path.join(DIFF_DIR, f"schedule_diff_{run_date}.json")

    items = {}
    notices = []
    if os.path.exists(snap_path):
        with open(snap_path, encoding="utf-8") as f:
            snap = json.load(f)
        items = snap.get("items") or {}
        notices = snap.get("calendar_notices") or []

    diff = {}
    if os.path.exists(diff_path):
        with open(diff_path, encoding="utf-8") as f:
            diff = json.load(f)

    records = []
    seen = set()

    # 1. Removed items before sale date -> WITHDRAWN_OR_CANCELLED_SUSPECTED
    # trust_removed=false 이면 removed(목록에서 사라진 물건)를 취소·변경으로 보지 않는다.
    removed_rows = (diff.get("removed") or []) if trust_removed() else []
    removed_ignored = 0 if trust_removed() else len(diff.get("removed") or [])
    for r in removed_rows:
        k = (r.get("item_key"), "REMOVED_BEFORE_SALE")
        if k in seen:
            continue
        seen.add(k)
        records.append({
            "event_type": "WITHDRAWN_OR_CANCELLED_SUSPECTED",
            "source": "schedule_diff_removed",
            "item_key": r.get("item_key"),
            "court_code": r.get("court_code"),
            "court": r.get("court"),
            "case_no": r.get("case_no"),
            "item_no": r.get("item_no"),
            "prev_sale_date": r.get("prev_sale_date"),
            "new_sale_date": None,
            "address": r.get("address"),
            "reason": r.get("remark") or "이전 스냅샷에 있었으나 매각기일 전 목록에서 제외됨",
        })

    # 2. Date-changed items
    for r in diff.get("date_changed") or []:
        k = (r.get("item_key"), "DATE_CHANGED")
        if k in seen:
            continue
        seen.add(k)
        records.append({
            "event_type": "DATE_CHANGED",
            "source": "schedule_diff_date_changed",
            "item_key": r.get("item_key"),
            "court_code": r.get("court_code"),
            "court": r.get("court"),
            "case_no": r.get("case_no"),
            "item_no": r.get("item_no"),
            "prev_sale_date": r.get("prev_sale_date"),
            "new_sale_date": r.get("new_sale_date"),
            "address": r.get("address"),
            "reason": r.get("remark") or f"매각기일 변경 {r.get('prev_sale_date')} -> {r.get('new_sale_date')}",
        })

    # 3. Live item flags (stop_flag != 00 or remark keywords)
    for key, it in items.items():
        stop_flag = str(it.get("stop_flag") or "").strip()
        remark = str(it.get("remark") or "").strip()
        ev = None
        if stop_flag and stop_flag not in ("0", "00", "N", "None"):
            ev = f"STOP_FLAG_{stop_flag}"
        else:
            for kw, et in KEYWORDS:
                if kw in remark:
                    ev = et
                    break
        if ev:
            sk = (key, ev)
            if sk in seen:
                continue
            seen.add(sk)
            records.append({
                "event_type": ev,
                "source": "live_item_flag",
                "item_key": key,
                "court_code": it.get("court_code"),
                "court": it.get("court"),
                "case_no": it.get("case_no"),
                "item_no": it.get("item_no"),
                "prev_sale_date": it.get("sale_date_iso"),
                "new_sale_date": it.get("sale_date_iso"),
                "address": it.get("address"),
                "reason": remark[:200] or f"stop_flag={stop_flag}",
            })

    # 비고에 포함된 단어는 경매 자체의 취하·취소 근거가 아니다 (예: 유치권 신고 취하, 건축허가 취소).
    # 검토용 의심 기록으로만 남기고, 지도에는 법원이 직접 준 상태값만 확정 변경으로 보낸다.
    suspected = {"WITHDRAWN", "CANCELLED", "DISMISSED", "REJECTED"}
    for rec in records:
        if rec.get("source") == "live_item_flag" and rec.get("event_type") in suspected:
            rec["suspected_event_type"] = rec["event_type"]
            rec["event_type"] = rec["event_type"] + "_SUSPECTED"
            rec["confirmed"] = False

    from map_guard import pipeline_evidence, key_of, matches
    evidence = pipeline_evidence(PIPE_ROOT, run_date)
    reversed_types = {"취하": "WITHDRAWN", "취소": "CANCELLED", "기각": "REJECTED"}
    current_items = dict(items)
    if not current_items:
        progress = os.path.join(SNAP_DIR, "s1_progress", f"s1_progress_{run_date}.json")
        if os.path.exists(progress):
            with open(progress, encoding="utf-8") as f:
                current_items = json.load(f).get("items") or {}
    else:
        progress = os.path.join(SNAP_DIR, "s1_progress", f"s1_progress_{run_date}.json")
        if os.path.exists(progress):
            with open(progress, encoding="utf-8") as f:
                for ik, it in (json.load(f).get("items") or {}).items():
                    current_items[ik] = it
    for key, it in current_items.items():
        for st, et in reversed_types.items():
            sd = it.get("sale_date_iso") or it.get("sale_date")
            k = key_of(it)
            if matches(evidence, k, st, sd):
                proof = next(e for e in evidence[k] if e["status"] == st and matches({k: [e]}, k, st, sd))
                records.append({
                    "event_type": et, "source": proof["source"], "confirmed": True,
                    "item_key": key, "court_code": it.get("court_code"), "court": it.get("court"),
                    "case_no": it.get("case_no"), "item_no": it.get("item_no"),
                    "prev_sale_date": it.get("sale_date_iso"), "new_sale_date": it.get("sale_date_iso"),
                    "address": it.get("address"), "reason": f"{proof['field']}={proof['value']}",
                    "evidence": proof,
                })

    # 4. Court notice cancellations (if calendar mode ran)
    notice_cancels = [n for n in notices if (n.get("cancel_count") or 0) > 0]

    by_type = {}
    for rec in records:
        by_type[rec["event_type"]] = by_type.get(rec["event_type"], 0) + 1

    out_json = os.path.join(CHANGES_DIR, f"changes_{run_date}.json")
    out_csv = os.path.join(CHANGES_DIR, f"changes_{run_date}.csv")
    out_md = os.path.join(CHANGES_DIR, f"changes_{run_date}.md")

    if not dry_run:
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump({
                "run_date": run_date,
                "observed_at": now_kst_str(),
                "total_changes": len(records),
                "by_event_type": by_type,
                "removed_trusted": trust_removed(),
                "removed_ignored_count": removed_ignored,
                "notice_cancellations_count": len(notice_cancels),
                "notice_cancellations": notice_cancels,
                "records": records,
            }, f, ensure_ascii=False, indent=2)
        fieldnames = ["event_type", "source", "item_key", "court_code", "court", "case_no", "item_no", "prev_sale_date", "new_sale_date", "address", "reason"]
        with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            w.writeheader()
            w.writerows(records)
        md = [
            f"# 4차 변경·기각·취소·취하·정지 물건 ({run_date})",
            f"- 관측 시각: {now_kst_str()}",
            f"- 총 감지 건수: {len(records)}건 (공고 취소 표시: {len(notice_cancels)}건)",
            "",
            "| 유형 | 건수 |",
            "|---|---:|",
        ]
        for et, cnt in sorted(by_type.items(), key=lambda x: -x[1]):
            md.append(f"| {et} | {cnt} |")
        with open(out_md, "w", encoding="utf-8") as f:
            f.write("\n".join(md) + "\n")

    return {
        "stage": "s4_changes",
        "run_date": run_date,
        "dry_run": dry_run,
        "elapsed_sec": round(time.time() - t0, 2),
        "requests_made": 0,
        "total_changes": len(records),
        "by_event_type": by_type,
        "removed_trusted": trust_removed(),
        "removed_ignored_count": removed_ignored,
        "notice_cancellations_count": len(notice_cancels),
        "output_json": out_json if not dry_run else None,
        "errors": [],
    }


def main():
    ap = argparse.ArgumentParser(description="Stage 4: Build changed/dismissed/cancelled/withdrawn list")
    ap.add_argument("--date", default=today_kst(), help="Run date YYYY-MM-DD (KST)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    print(json.dumps(run_stage4(args.date, dry_run=args.dry_run), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
