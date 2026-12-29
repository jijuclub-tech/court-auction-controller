#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage 6 (6차): 08:00 전 BIDGUARD 서비스 반영 단계 (지도 묶음 생성 + 실시간 피드 준비).

한영님 지시(2026-12-29 11:44 KST):
- 새벽 일정 작업은 06:00에 시작하고, 그 결과는 08:00 전에 BIDGUARD 서비스(지도 묶음, 실시간 피드)에 반영한다.
- 출력:
  - publish/map_bundle_<date>.csv : naver_auction_map/data/incoming/ 호환 CSV
  - publish/bidguard_feed_<date>.json : 관제기 POST /api/v1/ingest/batches 표준 제출 형식 (S-1.0 필수 필드 완비)
  - publish/service_manifest_<date>.json : 반영 검수 매니페스트 (08:00 KST 기준 시각 준수 여부 포함)
- --push-incoming 지정 시 naver_auction_map/data/incoming/ 에 원자적 복사(tmp -> replace) 수행.
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from court_client import now_kst, now_kst_str, today_kst, trust_removed

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(PIPE_ROOT, "snapshots")
DIFF_DIR = os.path.join(PIPE_ROOT, "diffs")
CHANGES_DIR = os.path.join(PIPE_ROOT, "changes")
DELTA_DIR = os.path.join(PIPE_ROOT, "docs_delta")
PUB_DIR = os.path.join(PIPE_ROOT, "publish")
# 지도 daily_sync 는 snapshots/ 를 파생 자료로 건너뛴다. CSV 묶음의 min_price 는 목록 최저가라서
# 지도에 들어가면 공고 최저가를 덮어쓴다(12/29 리허설에서 5,584건 변경 확인). 그래서 여기 둔다.
MAP_BUNDLE_DIR = os.path.join(PIPE_ROOT, "snapshots", "map_bundle")
WINNING_BIDS_DIR = "/workspace/bidguard-shared/ops/auction_dual_15d/winning_bids"
MAP_INCOMING_DIR = "/workspace/bidguard-shared/ops/naver_auction_map/data/incoming"


def _load_unchecked(run_date: str) -> dict:
    p = os.path.join(PIPE_ROOT, "state", f"unchecked_{run_date}.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def run_stage6(run_date: str, push_incoming: bool = False, dry_run: bool = False) -> dict:
    t0 = time.time()
    os.makedirs(PUB_DIR, exist_ok=True)
    yesterday = (datetime.date.fromisoformat(run_date) - datetime.timedelta(days=1)).isoformat()
    # s2가 확인한 직전 매각일(월요일·휴일 대응). 기록이 없으면 court_queue, 그것도 없으면 어제.
    sale_date_source = "yesterday"
    cp = os.path.join(PIPE_ROOT, "state", f"s2_confirmed_{run_date}.json")
    if os.path.exists(cp):
        try:
            with open(cp, encoding="utf-8") as f:
                _sd = json.load(f).get("sale_date")
            if _sd and _sd < run_date:
                yesterday, sale_date_source = _sd, "s2_confirmed"
        except Exception:
            pass
    if sale_date_source == "yesterday":
        try:
            from queue_plan import previous_sale_date
            _sd = previous_sale_date(run_date)
            if _sd and _sd < run_date:
                yesterday, sale_date_source = _sd, "court_queue"
        except Exception:
            pass

    snap_path = os.path.join(SNAP_DIR, f"schedule_{run_date}.json")
    diff_path = os.path.join(DIFF_DIR, f"schedule_diff_{run_date}.json")
    changes_path = os.path.join(CHANGES_DIR, f"changes_{run_date}.json")
    delta_path = os.path.join(DELTA_DIR, f"docs_delta_{run_date}.json")
    wb_path = os.path.join(WINNING_BIDS_DIR, f"winning_bids_{yesterday}.json")

    items = {}
    if os.path.exists(snap_path):
        with open(snap_path, encoding="utf-8") as f:
            items = (json.load(f)).get("items") or {}

    diff_counts = {}
    coverage = {}
    if os.path.exists(diff_path):
        with open(diff_path, encoding="utf-8") as f:
            dj = json.load(f)
            diff_counts = dict(dj.get("counts") or {})
            coverage = dj.get("coverage") or {}
    # trust_removed=false: removed는 취소·변경으로 반영하지 않는다.
    removed_ok = trust_removed()
    if not removed_ok and "removed" in diff_counts:
        diff_counts["removed_ignored"] = diff_counts.get("removed")
        diff_counts["removed"] = 0
    diff_counts["removed_trusted"] = removed_ok

    changes_summary = {}
    if os.path.exists(changes_path):
        with open(changes_path, encoding="utf-8") as f:
            c = json.load(f)
            changes_summary = {"total_changes": c.get("total_changes", 0), "by_event_type": c.get("by_event_type", {})}

    delta_summary = {}
    if os.path.exists(delta_path):
        with open(delta_path, encoding="utf-8") as f:
            d = json.load(f)
            delta_summary = {
                "checked_cases": d.get("checked_cases", 0),
                "changed_cases": d.get("changed_cases", 0),
                "initial_snapshot_cases": d.get("initial_snapshot_cases", 0),
            }

    wb_summary = {}
    if os.path.exists(wb_path):
        with open(wb_path, encoding="utf-8") as f:
            wb_summary = (json.load(f)).get("summary") or {}

    # 1. Build map bundle CSV
    os.makedirs(MAP_BUNDLE_DIR, exist_ok=True)
    map_csv_path = os.path.join(MAP_BUNDLE_DIR, f"map_bundle_{run_date}.csv")
    map_rows = []
    for it in sorted(items.values(), key=lambda x: (x.get("sale_date_iso") or "", x.get("item_key") or "")):
        map_rows.append({
            "item_key": it.get("item_key"),
            "court_code": it.get("court_code"),
            "court_name": it.get("court"),
            "case_no": it.get("case_no"),
            "item_no": it.get("item_no"),
            "sale_date": it.get("sale_date_iso"),
            "sale_time": it.get("sale_time"),
            "address": it.get("address"),
            "building": it.get("building"),
            "usage": it.get("usage"),
            "appraisal_amt": it.get("appraisal"),
            "min_price": it.get("min_price"),
            "fail_count": it.get("fail_count"),
            "status_item": it.get("status_item"),
            "stop_flag": it.get("stop_flag"),
            "lon": it.get("lon"),
            "lat": it.get("lat"),
            "coord_status": it.get("coord_status"),
        })

    # 2. Build BIDGUARD S-1.0 real-time feed JSON
    feed_payload = {
        "run_date": run_date,
        "yesterday_sale_date": yesterday,
        "previous_sale_date": yesterday,
        "previous_sale_date_source": sale_date_source,
        "schedule_items_count": len(map_rows),
        "schedule_diff": diff_counts,
        "winning_bids_summary": wb_summary,
        "changes_summary": changes_summary,
        "docs_delta_summary": delta_summary,
        "s1_coverage": coverage,
        "unchecked": _load_unchecked(run_date),
        "map_bundle_csv": map_csv_path,
        "winning_bids_json": wb_path if os.path.exists(wb_path) else None,
    }
    feed_hash = hashlib.sha256(json.dumps(feed_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    evidence = [p for p in (snap_path, diff_path, changes_path, delta_path, wb_path) if os.path.exists(p)]

    feed_doc = {
        "bot_id": "수2호(대전사무실)지도 자료수집",
        "dataset": "auction_daily_morning_feed",
        "batch_id": f"morning_feed_{run_date}",
        "source_id": "daily_morning_pipeline",
        "source_url": "https://www.courtauction.go.kr",
        "source_published_at": None,
        "observed_at": now_kst_str(),
        "source_hash": feed_hash,
        "evidence_refs": evidence,
        "payload": feed_payload,
    }

    feed_path = os.path.join(PUB_DIR, f"bidguard_feed_{run_date}.json")
    manifest_path = os.path.join(PUB_DIR, f"service_manifest_{run_date}.json")

    pushed_files = []
    if not dry_run:
        if map_rows:
            with open(map_csv_path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(map_rows[0].keys()))
                w.writeheader()
                w.writerows(map_rows)
        with open(feed_path, "w", encoding="utf-8") as f:
            json.dump(feed_doc, f, ensure_ascii=False, indent=2)

        if push_incoming and os.path.isdir(MAP_INCOMING_DIR):
            for src in (map_csv_path, feed_path):
                if os.path.exists(src):
                    dst = os.path.join(MAP_INCOMING_DIR, os.path.basename(src))
                    tmp = dst + ".tmp"
                    shutil.copy2(src, tmp)
                    os.replace(tmp, dst)
                    pushed_files.append(dst)

        now_dt = now_kst()
        before_8am = now_dt.hour < 8
        manifest = {
            "run_date": run_date,
            "published_at": now_kst_str(),
            "before_0800_kst": before_8am,
            "push_incoming": push_incoming,
            "pushed_files": pushed_files,
            "map_bundle_csv": map_csv_path,
            "map_bundle_rows": len(map_rows),
            "feed_json": feed_path,
            "controller_ingest_endpoint": "POST /api/v1/ingest/batches (준비 완료, 승인/연동 대기)",
        }
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

    return {
        "stage": "s6_service_publish",
        "run_date": run_date,
        "dry_run": dry_run,
        "elapsed_sec": round(time.time() - t0, 2),
        "requests_made": 0,
        "map_bundle_rows": len(map_rows),
        "push_incoming": push_incoming,
        "pushed_files": pushed_files,
        "feed_path": feed_path if not dry_run else None,
        "manifest_path": manifest_path if not dry_run else None,
        "errors": [],
    }


def main():
    ap = argparse.ArgumentParser(description="Stage 6: Prepare/publish BIDGUARD map bundle & real-time feed before 08:00 KST")
    ap.add_argument("--date", default=today_kst(), help="Run date YYYY-MM-DD (KST)")
    ap.add_argument("--push-incoming", action="store_true", help="Copy bundle atomically into naver_auction_map/data/incoming/")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    print(json.dumps(run_stage6(args.date, push_incoming=args.push_incoming, dry_run=args.dry_run), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
