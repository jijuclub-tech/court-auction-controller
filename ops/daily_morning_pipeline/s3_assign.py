#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage 3 (3차): 갱신된 일정 기반 법원봇별 작업 목록 및 수집기 PC별 큐 배당 (출력 전용, PC 미배포).

반영 원칙:
- 법원봇 배당은 active_court_bots.json 에 등록된 활성 봇에만 배당 (1단계: 01 서울중앙).
- 수집기 PC 배당은 PC 상태(RAM, Pico2 유무, 여유 자원) + 공인 IP 기준.
- 동일 공인 IP 내 법원 프로세스 1개 엄수 (사무실 121.152.189.253, 리치빌 116.41.118.161).
- 사무실 여유 PC(lg15, 삼성TV 올인원)와 리치빌 1호에는 법원에 접속하지 않는 백그라운드 작업을 우선 배정,
  법원 조회가 필요할 경우 같은 IP PC와 시간대를 분리해 배정.
"""
import argparse
import datetime
import json
import os
import sys
import time

sys.path.insert(0, "/workspace/bidguard-shared/court/court_bot_common")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from court_bot_common.courts import COURTS
from court_client import now_kst_str, today_kst

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(PIPE_ROOT, "snapshots")
ASSIGN_DIR = os.path.join(PIPE_ROOT, "assignments")
ACTIVE_BOTS_PATH = os.path.join(PIPE_ROOT, "active_court_bots.json")
WINNING_BIDS_DIR = "/workspace/bidguard-shared/ops/auction_dual_15d/winning_bids"
BID_REC_DIR = "/workspace/bidguard-shared/ops/court_bid_recommendation"

# PC 인벤토리 (2026-12-29 09:00 KST 정기 점검 및 공용 기록 기준; 미확인 공인 IP는 "확인 못 함")
PC_INVENTORY = [
    {
        "pc_id": "box",
        "name": "Grok Bot Linux Box",
        "public_ip": "104.28.197.5",
        "ip_group": "box_isolated",
        "has_pico2": False,
        "ram_gb": None,
        "avail_ram_mb": None,
        "court_slot_owner": True,
        "role": "새벽 단일 직렬 HTTP 파이프라인(S1 매각기일·S2 매각결과·S3 배당·S4 변경·S5 당일 문건델타·S6 08:00 전 서비스 반영)",
        "window_06_08": "06:00~07:45 직렬 HTTP 수집 + 07:45~07:55 S6 지도/피드 반영",
    },
    {
        "pc_id": "pc1_office",
        "name": "1호 대전 사무실 조립PC (DESKTOP-C09LIQ2)",
        "public_ip": "121.152.189.253",
        "ip_group": "office_shared",
        "has_pico2": True,
        "ram_gb": 12,
        "avail_ram_mb": 5959,
        "court_slot_owner": True,
        "role": "사무실 IP 법원 슬롯 전담 — 향후 15일 매각예정 물건 감정평가서(Pico2)",
        "window_06_08": "06:00~08:00 대법원 감정평가서 수집(Pico2, 2시간 가동/10분 휴식 주기)",
    },
    {
        "pc_id": "pc2_lg15",
        "name": "2호 대전 사무실 LG 15UD560-GX3FK (jiju-notebook-lg15)",
        "public_ip": "121.152.189.253",
        "ip_group": "office_shared",
        "has_pico2": True,
        "ram_gb": 8,
        "avail_ram_mb": 2371,
        "court_slot_owner": False,
        "role": "외부 경매업체 등기부등본·감정평가서 보완(옥션원 서울·지지옥션 대전·두인/모두의경매 전국) — 1호와 동일 IP로 법원 동시 접속 금지",
        "window_06_08": "06:00~08:00 외부 업체 등기·실패 물건 보완 (비법원)",
    },
    {
        "pc_id": "office_tvpc",
        "name": "삼성TV 올인원 PC (tvpc-samsung, 사무실 여유 PC)",
        "public_ip": "121.152.189.253",
        "ip_group": "office_shared",
        "has_pico2": False,
        "ram_gb": None,
        "avail_ram_mb": None,
        "court_slot_owner": False,
        "role": "사무실 비법원 백그라운드 전담 — 활성 법원봇 1차 권장가·2차 낙찰가 비교 분석, 1일 1회 매체 언급 조회(영상·기사·X·광고), 지도 검증. 법원 조회 필요 시 1호 10분 휴식·야간 정지 시간대에만 IP 잠금 후 순차 실행",
        "window_06_08": "06:15~07:45 활성 법원봇 백그라운드 연산(비법원) + 1일 1회 매체 언급 조회",
    },
    {
        "pc_id": "richville_1ho",
        "name": "3호 리치빌 1호 삼성 NT300E5Q-LD34 (DESKTOP-5R67H71)",
        "public_ip": "116.41.118.161",
        "ip_group": "richville_shared",
        "has_pico2": False,
        "ram_gb": 12,
        "avail_ram_mb": 2029,
        "court_slot_owner": False,
        "role": "리치빌 비법원 백그라운드 전담 — 지역 부동산 분양광고·매체 언급 조회·법원봇 백그라운드 분석(리치빌 2호와 동일 IP로 법원 동시 접속 금지)",
        "window_06_08": "06:15~07:45 비법원 백그라운드(매체 언급·부동산 광고·권장가 보조)",
    },
    {
        "pc_id": "richville_2ho",
        "name": "리치빌 2호 삼성 270E5J/2570EJ (DESKTOP-C1QT20P)",
        "public_ip": "116.41.118.161",
        "ip_group": "richville_shared",
        "has_pico2": True,
        "ram_gb": 4,
        "avail_ram_mb": 620,
        "court_slot_owner": True,
        "role": "리치빌 IP 법원 슬롯 전담 — 감정평가서 수집(Pico2, 4GB 저메모리 주의)",
        "window_06_08": "06:00~08:00 대법원 감정평가서 수집(Pico2)",
    },
    {
        "pc_id": "pc6_yeongdong",
        "name": "6호 영동 도시바 PORTEGE Z30-C (Toshiba-jijuclub)",
        "public_ip": "218.159.61.149",
        "ip_group": "independent_6ho",
        "has_pico2": True,
        "ram_gb": 16,
        "avail_ram_mb": 11834,
        "court_slot_owner": True,
        "role": "독립 IP·고메모리(16GB) — 06~08시 S5 당일/임박 문건·송달 델타 백그라운드 조회 1순위 분담 + 이후 감정평가서(Pico2)",
        "window_06_08": "06:30~07:30 S5 문건·송달 델타 분담(단일 프로세스) → 07:30~ 감정평가서(Pico2)",
    },
    {
        "pc_id": "pc5_lg_aio",
        "name": "5호 LG 올인원 (DESKTOP-FQJ2F84)",
        "public_ip": "확인 못 함 (독립 IP)",
        "ip_group": "independent_5ho",
        "has_pico2": True,
        "ram_gb": 8,
        "avail_ram_mb": 1243,
        "court_slot_owner": True,
        "role": "독립 IP(8GB) — 06~08시 S2 지연 법원 재확인·S5 문건델타 2순위 분담 + 감정평가서(Pico2)",
        "window_06_08": "06:30~07:30 S2 지연법원/S5 문건델타 분담 → 07:30~ 감정평가서(Pico2)",
    },
    {
        "pc_id": "pc10_asus",
        "name": "10호 정진태 ASUS X555YA (DESKTOP-6S0BUE0)",
        "public_ip": "확인 못 함 (독립 IP)",
        "ip_group": "independent_10ho",
        "has_pico2": True,
        "ram_gb": 7,
        "avail_ram_mb": 1098,
        "court_slot_owner": True,
        "role": "독립 IP(7GB) — S5 D+1~D+3 임박 물건 문건·송달 델타 분담 + 감정평가서(Pico2)",
        "window_06_08": "06:30~07:30 S5 임박 물건 문건델타 분담 → 07:30~ 감정평가서(Pico2)",
    },
    {
        "pc_id": "pc4_samsung",
        "name": "4호 이유정 삼성 R580/R590 (DESKTOP-698F5NB)",
        "public_ip": "확인 못 함 (독립 IP)",
        "ip_group": "independent_4ho",
        "has_pico2": True,
        "ram_gb": 4,
        "avail_ram_mb": 649,
        "court_slot_owner": True,
        "role": "독립 IP·저메모리(4GB) — 추가 백그라운드 배정 최소화, 감정평가서(Pico2) 본업 집중",
        "window_06_08": "06:00~08:00 감정평가서 수집(Pico2) 집중",
    },
    {
        "pc_id": "pc8_cheonan",
        "name": "8호 천안 박기영 LG 15U340-LT10K (DESKTOP-FJD3EHC)",
        "public_ip": "확인 못 함 (독립 IP)",
        "ip_group": "independent_8ho",
        "has_pico2": True,
        "ram_gb": 4,
        "avail_ram_mb": 1005,
        "court_slot_owner": True,
        "role": "독립 IP·저메모리(4GB) — 추가 백그라운드 배정 최소화, 감정평가서(Pico2) 본업 집중",
        "window_06_08": "06:00~08:00 감정평가서 수집(Pico2) 집중",
    },
]


def load_active_bots() -> dict:
    if os.path.exists(ACTIVE_BOTS_PATH):
        with open(ACTIVE_BOTS_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {
        "phase": 1,
        "active_bots": [{"bot_no": "01", "court_code": "B000210", "court_name": "서울중앙지방법원", "bot_name": "법원봇 01 서울중앙"}],
    }


def run_stage3(run_date: str, dry_run: bool = False) -> dict:
    t0 = time.time()
    os.makedirs(ASSIGN_DIR, exist_ok=True)
    snap_path = os.path.join(SNAP_DIR, f"schedule_{run_date}.json")
    items = {}
    if os.path.exists(snap_path):
        with open(snap_path, encoding="utf-8") as f:
            items = (json.load(f)).get("items") or {}

    yesterday = (datetime.date.fromisoformat(run_date) - datetime.timedelta(days=1)).isoformat()
    wb_path = os.path.join(WINNING_BIDS_DIR, f"winning_bids_{yesterday}.json")
    wb_by_court = {}
    if os.path.exists(wb_path):
        with open(wb_path, encoding="utf-8") as f:
            wb = json.load(f)
        for c in wb.get("by_court") or []:
            cc = c.get("court_code") or c.get("boCd")
            if cc:
                wb_by_court[cc] = c

    active_cfg = load_active_bots()
    active_list = active_cfg.get("active_bots") or []
    active_codes = {b["court_code"] for b in active_list}

    # Group items by court_code
    items_by_court = {}
    today_items = []
    for it in items.values():
        cc = it.get("court_code") or "UNKNOWN"
        items_by_court.setdefault(cc, []).append(it)
        if it.get("sale_date_iso") == run_date:
            today_items.append(it)

    # 1. Court bot assignments (ONLY active bots in active_court_bots.json)
    active_assignments = []
    for b in active_list:
        cc = b["court_code"]
        c_items = items_by_court.get(cc, [])
        c_today = [x for x in c_items if x.get("sale_date_iso") == run_date]
        c_wb = wb_by_court.get(cc)
        rec_task_path = os.path.join(BID_REC_DIR, "tasks", "by_court", f"{cc}.json")
        active_assignments.append({
            "bot_no": b.get("bot_no"),
            "bot_name": b.get("bot_name"),
            "court_code": cc,
            "court_name": b.get("court_name"),
            "execution_host_recommended": "office_tvpc (비법원 백그라운드) / richville_1ho (보조)",
            "upcoming_14d_count": len(c_items),
            "today_sale_count": len(c_today),
            "yesterday_results": c_wb or {"total": 0, "sold": 0},
            "existing_bid_rec_task_file": rec_task_path if os.path.exists(rec_task_path) else None,
            "tasks": {
                "round1_bid_recommendation": len(c_items) > 0,
                "round2_result_comparison": bool(c_wb and (c_wb.get("sold") or c_wb.get("winning_bids") or 0) > 0),
                "docs_dlvr_delta_watch": len(c_items) > 0,
                "media_mentions_1x_daily": len(c_items) > 0,
            },
            "today_item_keys": [x["item_key"] for x in c_today[:100]],
        })

    inactive_summary = [
        {"court_code": cc, "count_14d": len(lst)}
        for cc, lst in sorted(items_by_court.items(), key=lambda kv: -len(kv[1]))
        if cc not in active_codes
    ]

    # 2. Collector PC queues (strictly 1 court process per public IP)
    # Partition today's items for S5 docs_delta across independent high-RAM PCs + box
    s5_workers = ["box", "pc6_yeongdong", "pc5_lg_aio", "pc10_asus"]
    s5_buckets = {w: [] for w in s5_workers}
    for idx, it in enumerate(sorted(today_items, key=lambda x: x.get("item_key", ""))):
        s5_buckets[s5_workers[idx % len(s5_workers)]].append(it["item_key"])

    # Partition D+0..D+14 appraisal collection across Pico2 court-slot-owner PCs
    pico2_workers = ["pc1_office", "richville_2ho", "pc6_yeongdong", "pc5_lg_aio", "pc10_asus", "pc4_samsung", "pc8_cheonan"]
    appr_buckets = {w: 0 for w in pico2_workers}
    for idx, _ in enumerate(items.values()):
        appr_buckets[pico2_workers[idx % len(pico2_workers)]] += 1

    # Verify IP constraint: at most 1 court_slot_owner per ip_group
    ip_groups = {}
    for pc in PC_INVENTORY:
        g = pc["ip_group"]
        ip_groups.setdefault(g, []).append(pc)
    ip_violations = []
    for g, pcs in ip_groups.items():
        owners = [p["pc_id"] for p in pcs if p["court_slot_owner"]]
        if len(owners) > 1:
            ip_violations.append({"ip_group": g, "owners": owners})

    pc_queues = []
    for pc in PC_INVENTORY:
        pid = pc["pc_id"]
        q = {
            **pc,
            "assigned_s5_today_docs_count": len(s5_buckets.get(pid, [])),
            "assigned_appraisal_queue_count": appr_buckets.get(pid, 0),
            "assigned_non_court_tasks": [],
        }
        if not pc["court_slot_owner"]:
            if pid == "office_tvpc":
                q["assigned_non_court_tasks"] = [
                    "active_court_bots round1/round2 권장가 분석",
                    "media_mentions 1일 1회 조회 (활성 법원봇)",
                    "S6 지도 묶음·피드 무결성 검증",
                ]
            elif pid == "richville_1ho":
                q["assigned_non_court_tasks"] = [
                    "지역 부동산 분양광고·매체 언급 백그라운드 조회",
                    "법원봇 백그라운드 보조 연산",
                ]
            elif pid == "pc2_lg15":
                q["assigned_non_court_tasks"] = [
                    "외부 업체 등기부등본·감정평가서 보완 (옥션원 서울·지지옥션 대전·두인/모두의경매 전국)",
                ]
        pc_queues.append(q)

    bot_out = os.path.join(ASSIGN_DIR, f"court_bots_{run_date}.json")
    pc_out = os.path.join(ASSIGN_DIR, f"collector_pcs_{run_date}.json")

    if not dry_run:
        with open(bot_out, "w", encoding="utf-8") as f:
            json.dump({
                "run_date": run_date,
                "observed_at": now_kst_str(),
                "active_bots_file": ACTIVE_BOTS_PATH,
                "phase": active_cfg.get("phase"),
                "active_bot_count": len(active_assignments),
                "active_assignments": active_assignments,
                "inactive_courts_with_items": len(inactive_summary),
                "inactive_top10": inactive_summary[:10],
            }, f, ensure_ascii=False, indent=2)
        with open(pc_out, "w", encoding="utf-8") as f:
            json.dump({
                "run_date": run_date,
                "observed_at": now_kst_str(),
                "ip_rule": "1 court process per public IP; shared-IP spare PCs run non-court background jobs first",
                "ip_violations": ip_violations,
                "deployed": False,
                "pc_queues": pc_queues,
            }, f, ensure_ascii=False, indent=2)

    return {
        "stage": "s3_assign",
        "run_date": run_date,
        "dry_run": dry_run,
        "elapsed_sec": round(time.time() - t0, 2),
        "requests_made": 0,
        "active_bot_count": len(active_assignments),
        "today_sale_items": len(today_items),
        "total_14d_items": len(items),
        "pc_count": len(pc_queues),
        "ip_violations": ip_violations,
        "court_bots_output": bot_out if not dry_run else None,
        "collector_pcs_output": pc_out if not dry_run else None,
        "errors": [],
    }


def main():
    ap = argparse.ArgumentParser(description="Stage 3: Assign tasks to active court bots & collector PCs")
    ap.add_argument("--date", default=today_kst(), help="Run date YYYY-MM-DD (KST)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    print(json.dumps(run_stage3(args.date, dry_run=args.dry_run), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
