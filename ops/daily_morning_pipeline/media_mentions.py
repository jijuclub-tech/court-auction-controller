#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""공용 매체 언급 1일 1회 조회 모듈 (법원봇용 틀 + 저장 형식).

한영님 지시(2026-12-29 11:41 KST):
- 각 활성 법원봇은 담당 법원의 진행 물건과 관련해 영상·기사·유튜버·트위터(X)·부동산 광고 언급 자료를 1일 1회 조회한다.
- 대법원 사이트에 접속하지 않는 비법원 백그라운드 작업이므로, 사무실 여유 PC(삼성TV 올인원) 또는 리치빌 1호에서 실행한다.
- BIDGUARD S-1.0 표준 제출 필드를 따른다.
"""
import argparse
import hashlib
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from court_client import now_kst_str, today_kst

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(PIPE_ROOT, "snapshots")
MEDIA_DIR = os.path.join(PIPE_ROOT, "media_mentions")
ACTIVE_BOTS_PATH = os.path.join(PIPE_ROOT, "active_court_bots.json")

CHANNELS = ("youtube_video", "news_article", "youtuber_channel", "x_twitter", "realestate_ad")


def build_queries_for_item(item: dict) -> list:
    """Build deterministic search queries for a single auction item across 5 media channels."""
    case_no = (item.get("case_no") or "").strip()
    court = (item.get("court") or "").strip()
    building = (item.get("building") or "").strip()
    addr = (item.get("address") or "").strip()
    addr_short = " ".join(addr.split()[:3]) if addr else ""

    base_q = f"{court} {case_no}".strip() if case_no else addr_short
    loc_q = f"{addr_short} {building}".strip() if building else addr_short
    return [
        {"channel": "youtube_video", "query": f"경매 {case_no} {addr_short}".strip()},
        {"channel": "news_article", "query": f"경매 {base_q}".strip()},
        {"channel": "youtuber_channel", "query": f"부동산경매 {case_no} 분석".strip()},
        {"channel": "x_twitter", "query": f"{case_no} OR \"{loc_q}\" 경매".strip()},
        {"channel": "realestate_ad", "query": f"{loc_q} 매물 시세 분양".strip()},
    ]


ASSIGN_DIR = os.path.join(PIPE_ROOT, "assignments")
MEDIA_MAX_ITEMS = 5


def active_court_codes() -> list:
    try:
        with open(ACTIVE_BOTS_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return []
    paused = set(cfg.get("paused_court_codes") or [])
    return [b.get("court_code") for b in cfg.get("active_bots") or [] if b.get("court_code") and b.get("court_code") not in paused]


def prepare_daily_plan(run_date: str, court_code: str, max_items: int = MEDIA_MAX_ITEMS, dry_run: bool = False) -> dict:
    """활성 법원의 assignments/<날짜>/<법원코드>.json 매체 목록(최대 5개)만 사용. 법원·날짜당 하루 1회."""
    t0 = time.time()
    max_items = max(0, min(int(max_items), MEDIA_MAX_ITEMS))
    base = {"module": "media_mentions", "run_date": run_date, "court_code": court_code, "dry_run": dry_run}
    if court_code not in active_court_codes():
        return {**base, "skipped": True, "reason": "inactive_court_bot", "planned_items": 0,
                "elapsed_sec": round(time.time() - t0, 2), "output_path": None}

    out_dir = os.path.join(MEDIA_DIR, run_date)
    out_path = os.path.join(out_dir, f"{court_code}.json")
    if os.path.exists(out_path) and not dry_run:
        try:
            with open(out_path, encoding="utf-8") as f:
                prev = json.load(f)
            n = len(((prev.get("payload") or {}).get("items")) or [])
        except Exception:
            n = None
        return {**base, "skipped": True, "reason": "already_planned_today", "planned_items": n,
                "elapsed_sec": round(time.time() - t0, 2), "output_path": out_path}

    assign_path = os.path.join(ASSIGN_DIR, run_date, f"{court_code}.json")
    media_items = []
    if os.path.exists(assign_path):
        with open(assign_path, encoding="utf-8") as f:
            media_items = ((json.load(f).get("media") or {}).get("items")) or []
    selected = media_items[:max_items]

    plan_items = []
    for it in selected:
        rk = str(it.get("record_key") or "")
        parts = rk.split("|")
        case_no = parts[1] if len(parts) > 1 else ""
        q_src = {"case_no": case_no, "court": "", "address": it.get("address"), "building": ""}
        plan_items.append({
            "item_key": rk,
            "case_no": case_no,
            "sale_date": it.get("sale_date"),
            "address": it.get("address"),
            "usage": it.get("usage"),
            "reasons": it.get("reasons"),
            "queries": build_queries_for_item(q_src)[: int(it.get("max_searches") or 3)],
            "mentions": [],
            "status": "pending_lookup",
        })

    payload = {
        "court_code": court_code,
        "run_date": run_date,
        "frequency": "1x_daily",
        "channels": list(CHANNELS),
        "source_assignment": assign_path if os.path.exists(assign_path) else None,
        "assignment_media_items": len(media_items),
        "max_items": max_items,
        "planned_items_count": len(plan_items),
        "items": plan_items,
    }
    src_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    doc = {
        "bot_id": f"court_bot_{court_code}",
        "dataset": "auction_media_mentions",
        "batch_id": f"media_mentions_{run_date}_{court_code}",
        "source_id": "multi_channel_public_search",
        "source_url": None,
        "source_published_at": None,
        "observed_at": now_kst_str(),
        "source_hash": src_hash,
        "evidence_refs": [assign_path] if os.path.exists(assign_path) else [],
        "payload": payload,
    }
    if not dry_run:
        os.makedirs(out_dir, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
    return {
        **base,
        "skipped": False,
        "assignment_found": os.path.exists(assign_path),
        "elapsed_sec": round(time.time() - t0, 2),
        "planned_items": len(plan_items),
        "output_path": out_path if not dry_run else None,
    }


def main():
    ap = argparse.ArgumentParser(description="1x/day media mentions plan & schema generator for active court bots")
    ap.add_argument("--date", default=today_kst(), help="Run date YYYY-MM-DD (KST)")
    ap.add_argument("--court-code", default="B000210", help="Target court code (default B000210 서울중앙)")
    ap.add_argument("--max-items", type=int, default=5)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    print(json.dumps(prepare_daily_plan(args.date, args.court_code, args.max_items, args.dry_run), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
