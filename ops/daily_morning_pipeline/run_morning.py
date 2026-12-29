#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""매일 새벽 경매 일정 파이프라인 통합 오케스트레이터 (S1 -> S2 -> S3 -> S4 -> S5 -> S6).

실행 결과를 runs/<YYYY-MM-DD>.json 과 runs/<YYYY-MM-DD>.md 로 남긴다.
"""
import argparse
import datetime
import subprocess
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from court_client import now_kst, now_kst_str, today_kst, morning_collection_paused
from s1_schedule_refresh import run_stage1
from s2_sale_results import run_stage2
from s3_assign import run_stage3
from s4_changes import run_stage4
from s5_docs_delta import run_stage5
from s6_service_publish import run_stage6

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
RUNS_DIR = os.path.join(PIPE_ROOT, "runs")


def main():
    ap = argparse.ArgumentParser(description="Run BIDGUARD daily morning auction pipeline (S1->S6)")
    ap.add_argument("--date", default=today_kst(), help="Run date YYYY-MM-DD (KST)")
    ap.add_argument("--steps", default="1,2,3,4,5,6", help="Comma-separated step numbers to run")
    ap.add_argument("--s1-mode", choices=["items", "calendar", "both"], default="items")
    ap.add_argument("--s1-refresh-days", type=int, default=None, help="Live-refresh D+0..D+N in S1 (default: full 14d)")
    ap.add_argument("--s1-max-pages", type=int, default=110)
    ap.add_argument("--phase", choices=["auto", "morning", "after08"], default="auto",
                    help="morning: 07:45에 법원 조회 중단. after08: 이어받아 추가 반영. auto: 08:00 전이면 morning")
    ap.add_argument("--skip-build-tasks", action="store_true")
    ap.add_argument("--s2-no-reuse", action="store_true")
    ap.add_argument("--s2-verify-one", action="store_true")
    ap.add_argument("--s5-horizon", type=int, default=0)
    ap.add_argument("--s5-limit", type=int, default=20, help="5차 사건 수 상한(사건당 2페이지, 20건=40페이지)")
    ap.add_argument("--s6-push-incoming", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    steps = {s.strip() for s in args.steps.split(",") if s.strip()}
    now = now_kst()
    phase = args.phase
    if phase == "auto":
        phase = "after08" if now.hour >= 8 else "morning"
    paused_window = morning_collection_paused(now)
    os.makedirs(RUNS_DIR, exist_ok=True)
    started_at = now_kst_str()
    t0 = time.time()
    results = []

    if paused_window and not args.dry_run:
        results.append({"stage": "morning_pause", "note": "07:45~08:00 반영 구간: 법원 조회 단계(1·2·5) 생략, 확보분만 반영", "requests_made": 0, "errors": []})

    if "1" in steps and not (paused_window and not args.dry_run):
        results.append(run_stage1(
            run_date=args.date,
            days=14,
            mode=args.s1_mode,
            refresh_days=args.s1_refresh_days,
            max_pages=args.s1_max_pages,
            dry_run=args.dry_run,
        ))
    if "2" in steps and not (paused_window and not args.dry_run):
        results.append(run_stage2(
            run_date=args.date,
            reuse_existing=not args.s2_no_reuse,
            verify_one_court=args.s2_verify_one,
            dry_run=args.dry_run,
        ))
    if "3" in steps:
        results.append(run_stage3(run_date=args.date, dry_run=args.dry_run))
    if "4" in steps:
        results.append(run_stage4(run_date=args.date, dry_run=args.dry_run))
    if "5" in steps and not (paused_window and not args.dry_run):
        results.append(run_stage5(
            run_date=args.date,
            horizon_days=args.s5_horizon,
            limit=args.s5_limit,
            dry_run=args.dry_run,
        ))
    # 4·5차 뒤 활성 법원봇 작업 목록 생성 (tools/build_morning_tasks.py --write). 법원 요청 없음.
    if ("4" in steps or "5" in steps) and not args.skip_build_tasks:
        cmd = [sys.executable, os.path.join(PIPE_ROOT, "tools", "build_morning_tasks.py"), "--date", args.date]
        if not args.dry_run:
            cmd.append("--write")
        tb = time.time()
        try:
            cp = subprocess.run(cmd, cwd=PIPE_ROOT, capture_output=True, text=True, timeout=600)
            err = [] if cp.returncode == 0 else [f"build_morning_tasks exit {cp.returncode}: {(cp.stderr or '')[-500:]}"]
        except Exception as e:
            err = [f"build_morning_tasks: {e}"]
        results.append({"stage": "build_morning_tasks", "write": not args.dry_run,
                        "elapsed_sec": round(time.time() - tb, 2), "requests_made": 0, "errors": err})
        try:
            from media_mentions import prepare_daily_plan, active_court_codes
            for cc in active_court_codes():
                m = prepare_daily_plan(args.date, cc, dry_run=args.dry_run)
                m["stage"] = "media_mentions"
                m["requests_made"] = 0
                m["errors"] = []
                results.append(m)
        except Exception as e:
            results.append({"stage": "media_mentions", "requests_made": 0, "errors": [str(e)]})

    if "6" in steps:
        results.append(run_stage6(
            run_date=args.date,
            push_incoming=args.s6_push_incoming,
            dry_run=args.dry_run,
        ))

    total_elapsed = round(time.time() - t0, 2)
    total_reqs = sum(int(r.get("requests_made") or 0) for r in results)
    total_errs = sum(len(r.get("errors") or []) for r in results)

    report = {
        "run_date": args.date,
        "dry_run": args.dry_run,
        "phase": phase,
        "started_at": started_at,
        "finished_at": now_kst_str(),
        "total_elapsed_sec": total_elapsed,
        "total_requests": total_reqs,
        "total_errors": total_errs,
        "stages": results,
    }

    suffix = "" if phase == "morning" else "_after08"
    run_json = os.path.join(RUNS_DIR, f"{args.date}{suffix}.json")
    run_md = os.path.join(RUNS_DIR, f"{args.date}{suffix}.md")
    if not args.dry_run and os.path.exists(run_json):
        hist = os.path.join(PIPE_ROOT, "history", "runs")
        os.makedirs(hist, exist_ok=True)
        os.replace(run_json, os.path.join(hist, f"{args.date}{suffix}.{now.strftime('%H%M%S')}.json"))
        if os.path.exists(run_md):
            os.replace(run_md, os.path.join(hist, f"{args.date}{suffix}.{now.strftime('%H%M%S')}.md"))
    if not args.dry_run:
        with open(run_json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        md = [
            f"# 매일 새벽 경매 일정 파이프라인 실행 기록 ({args.date})",
            f"- 시작: {started_at} / 종료: {report['finished_at']}",
            f"- 총 소요: {total_elapsed}초 / 총 HTTP 요청: {total_reqs}회 / 총 오류: {total_errs}건",
            "",
            "| 단계 | 소요(초) | 요청(회) | 오류(건) | 핵심 결과 |",
            "|---|---:|---:|---:|---|",
        ]
        for r in results:
            st = r.get("stage")
            el = r.get("elapsed_sec")
            rq = r.get("requests_made", 0)
            er = len(r.get("errors") or [])
            if st == "s1_schedule_refresh":
                dc = r.get("diff_counts") or {}
                note = f"전체 {r.get('total_items')}건 (신규 +{dc.get('added')}, 삭제 -{dc.get('removed')}, 기일변경 {dc.get('date_changed')})"
            elif st == "s2_sale_results":
                note = f"매각일 {r.get('sale_date')} 전체 {r.get('total_items')}건 (매각 {r.get('winning_count')}, 유찰 {r.get('failed_count')}, 재사용={r.get('reused_existing')})"
            elif st == "s3_assign":
                note = f"활성봇 {r.get('active_bot_count')}개, PC {r.get('pc_count')}대, IP위반 {len(r.get('ip_violations') or [])}건"
            elif st == "s4_changes":
                note = f"변경·취소·취하 {r.get('total_changes')}건"
            elif st == "s5_docs_delta":
                note = f"후보 {r.get('total_candidates')}건 중 {r.get('checked_cases')}건 점검 (변경 {r.get('changed_cases')}, 최초 {r.get('initial_snapshot_cases')})"
            elif st == "s6_service_publish":
                note = f"지도 묶음 {r.get('map_bundle_rows')}행, incoming 반영={r.get('push_incoming')}"
            else:
                note = "-"
            md.append(f"| {st} | {el} | {rq} | {er} | {note} |")
        with open(run_md, "w", encoding="utf-8") as f:
            f.write("\n".join(md) + "\n")

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
