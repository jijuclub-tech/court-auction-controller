#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage 2 (2차): 어제 매각기일이 있던 법원만 대상으로 매각결과(낙찰가) 조회.

- 엔드포인트: https://www.courtauction.go.kr/pgj/pgjsearch/selectDspslSchdRsltSrch.on
- 상태코드: 03 = 유찰, 02/04 (낙찰가 > 0) = 매각
- 저장 경로(기존 형식 유지, court_bid_recommendation round2 자동 연동):
  /workspace/bidguard-shared/ops/auction_dual_15d/winning_bids/winning_bids_<YYYY-MM-DD>.json|csv|md
- 미게시 법원은 state/pending_results_<YYYY-MM-DD>.json 에 기록해 재확인 대상으로 유지.
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import re
import sys
import time

sys.path.insert(0, "/workspace/bidguard-shared/court/court_bot_common")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from court_bot_common.courts import COURTS
from court_bot_common import endpoints as ep
from court_client import CourtSiteClient, CourtStopError, now_kst_str, today_kst

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(PIPE_ROOT, "state")
SNAP_DIR = os.path.join(PIPE_ROOT, "snapshots")
WINNING_BIDS_DIR = "/workspace/bidguard-shared/ops/auction_dual_15d/winning_bids"

COURT_NAME_BY_CODE = {code: name for _, (code, name) in COURTS.items()}


def _to_int(v) -> int:
    try:
        return int(float(str(v or "0").replace(",", "").replace("원", "").strip()))
    except Exception:
        return 0


def _norm_ymd(v) -> str:
    return re.sub(r"\D", "", str(v or ""))[:8]


def find_target_courts(sale_date: str) -> list:
    """Find courts that had scheduled auctions on sale_date from snapshots or existing winning_bids."""
    courts = set()
    # 1. Check previous pipeline snapshots
    if os.path.isdir(SNAP_DIR):
        for fn in sorted(os.listdir(SNAP_DIR)):
            if not fn.startswith("schedule_") or not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(SNAP_DIR, fn), encoding="utf-8") as f:
                    snap = json.load(f)
                for it in (snap.get("items") or {}).values():
                    if it.get("sale_date_iso") == sale_date and it.get("court_code"):
                        courts.add(it["court_code"])
            except Exception:
                pass
    # 2. Check existing winning_bids file for sale_date
    wb_path = os.path.join(WINNING_BIDS_DIR, f"winning_bids_{sale_date}.json")
    if not courts and os.path.exists(wb_path):
        try:
            with open(wb_path, encoding="utf-8") as f:
                wb = json.load(f)
            for row in wb.get("by_court") or []:
                cc = row.get("court_code") or row.get("boCd")
                if cc and (row.get("total") or 0) > 0:
                    courts.add(cc)
            p_items = wb.get("payload") if isinstance(wb.get("payload"), list) else (wb.get("payload") or {}).get("items") or []
            for it in p_items:
                if it.get("court_code"):
                    courts.add(it["court_code"])
        except Exception:
            pass
    # 3. Check pending retry file
    pending_path = os.path.join(STATE_DIR, f"pending_results_{sale_date}.json")
    if os.path.exists(pending_path):
        try:
            with open(pending_path, encoding="utf-8") as f:
                pd = json.load(f)
            for cc in pd.get("pending_courts") or []:
                courts.add(cc)
        except Exception:
            pass
    return sorted(courts)


def _results_payload(court_code: str, page_no: int, page_size: int = 40) -> dict:
    body = ep.results_body(court_code, page_no=page_no)
    body["dma_pageInfo"]["pageSize"] = str(page_size)
    return body


def order_courts_by_size(courts: list, sale_date: str) -> list:
    """적은 페이지(물건 수) 법원부터. 물건 수는 저장된 일정 스냅샷 또는 낙찰가 파일에서 센다."""
    counts = {c: 0 for c in courts}
    if os.path.isdir(SNAP_DIR):
        for fn in sorted(os.listdir(SNAP_DIR)):
            if fn.startswith("schedule_") and fn.endswith(".json"):
                try:
                    with open(os.path.join(SNAP_DIR, fn), encoding="utf-8") as f:
                        snap = json.load(f)
                except Exception:
                    continue
                for it in (snap.get("items") or {}).values():
                    if it.get("sale_date_iso") == sale_date and it.get("court_code") in counts:
                        counts[it["court_code"]] += 1
    if not any(counts.values()):
        wb_path = os.path.join(WINNING_BIDS_DIR, f"winning_bids_{sale_date}.json")
        try:
            with open(wb_path, encoding="utf-8") as f:
                wb = json.load(f)
            for row in wb.get("by_court") or []:
                cc = row.get("court_code") or row.get("boCd")
                if cc in counts:
                    counts[cc] = int(row.get("total") or 0)
        except Exception:
            pass
    return sorted(courts, key=lambda c: (counts.get(c, 0), c))


def _write_s2_confirmed(run_date, sale_date, source, pending, total):
    """s2가 확인한 직전 매각일을 s6가 읽을 수 있게 기록한다."""
    os.makedirs(STATE_DIR, exist_ok=True)
    p = os.path.join(STATE_DIR, f"s2_confirmed_{run_date}.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"run_date": run_date, "sale_date": sale_date, "sale_date_source": source,
                   "pending_courts": pending, "total_items": total, "updated_at": now_kst_str(),
                   "result_file": os.path.join(WINNING_BIDS_DIR, f"winning_bids_{sale_date}.json")},
                  f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def run_stage2(
    run_date: str,
    sale_date: str = None,
    reuse_existing: bool = True,
    verify_one_court: bool = False,
    dry_run: bool = False,
) -> dict:
    t0 = time.time()
    os.makedirs(STATE_DIR, exist_ok=True)
    os.makedirs(WINNING_BIDS_DIR, exist_ok=True)

    d_run = datetime.date.fromisoformat(run_date)
    sale_date_source = "argument" if sale_date else None
    if not sale_date:
        # 직전 매각일: court_queue/<날짜>.json 의 previous_sale_date (월요일·휴일 다음 날 대응)
        try:
            from queue_plan import previous_sale_date
            sale_date = previous_sale_date(run_date)
        except Exception:
            sale_date = None
        sale_date_source = "court_queue" if sale_date else None
    if not sale_date:
        sale_date = (d_run - datetime.timedelta(days=1)).isoformat()
        sale_date_source = "yesterday"
    if sale_date >= run_date:
        sale_date = (d_run - datetime.timedelta(days=1)).isoformat()
        sale_date_source = "yesterday"
    sale_ymd = sale_date.replace("-", "")

    out_json = os.path.join(WINNING_BIDS_DIR, f"winning_bids_{sale_date}.json")
    out_csv = os.path.join(WINNING_BIDS_DIR, f"winning_bids_{sale_date}.csv")
    out_md = os.path.join(WINNING_BIDS_DIR, f"winning_bids_{sale_date}.md")
    pending_path = os.path.join(STATE_DIR, f"pending_results_{sale_date}.json")

    target_courts = find_target_courts(sale_date)
    target_courts = order_courts_by_size(target_courts, sale_date)
    court_order_source = "size"
    try:
        from queue_plan import stage_court_order, reorder_courts
        _qo = stage_court_order(run_date, "2")
        if _qo:
            target_courts = reorder_courts(target_courts, _qo)
            court_order_source = "court_queue"
    except Exception:
        pass
    requests_made = 0
    errors = []

    # If winning_bids_<sale_date>.json already exists and reuse_existing is True
    # 이전 실행이 일부 법원만 끝냈으면(pending 남음) 재사용하지 않고 남은 법원만 이어받는다.
    s2_prog_path = os.path.join(STATE_DIR, f"s2_progress_{sale_date}.json")
    s2_prog = {"done_courts": [], "items": []}
    if os.path.exists(s2_prog_path):
        try:
            with open(s2_prog_path, encoding="utf-8") as f:
                s2_prog = json.load(f)
        except Exception:
            pass
    pending_left = []
    if os.path.exists(pending_path):
        try:
            with open(pending_path, encoding="utf-8") as f:
                pending_left = json.load(f).get("pending_courts") or []
        except Exception:
            pending_left = []
    resume_partial = bool(s2_prog.get("done_courts")) and bool(pending_left)
    if resume_partial:
        reuse_existing = False

    if reuse_existing and os.path.exists(out_json):
        with open(out_json, encoding="utf-8") as f:
            existing = json.load(f)
        verified_court = None
        if verify_one_court and not dry_run and target_courts:
            probe_code = target_courts[0]
            try:
                with CourtSiteClient(range_tag=f"s2-verify-{sale_date}", dry_run=False) as client:
                    js = client.post_json(
                        ep.RESULTS,
                        _results_payload(probe_code, 1),
                        referer=ep.BASE + "/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ158M00.xml",
                        stage=f"s2_verify_{probe_code}",
                        court_code=probe_code,
                    )
                    requests_made = client.requests_made
                    rows = (js.get("data") or {}).get("dlt_srchResult") or []
                    matched = sum(1 for r in rows if _norm_ymd(r.get("maeGiil")) == sale_ymd)
                    verified_court = {"court_code": probe_code, "rows_page1": len(rows), "matched_sale_date": matched}
            except Exception as e:
                errors.append(f"verify {probe_code}: {e}")
        summary = existing.get("summary") or {}
        if not dry_run:
            _write_s2_confirmed(run_date, sale_date, sale_date_source, [], None)
        return {
            "stage": "s2_sale_results",
            "run_date": run_date,
            "sale_date": sale_date,
            "reused_existing": True,
            "dry_run": dry_run,
            "elapsed_sec": round(time.time() - t0, 2),
            "requests_made": requests_made,
            "target_courts": target_courts,
            "pending_courts": [],
            "verified_court": verified_court,
            "total_items": next((summary.get(k) for k in ("total", "total_items", "total_results") if summary.get(k) is not None), len(existing.get("payload")) if isinstance(existing.get("payload"), list) else 0),
            "winning_count": next((summary.get(k) for k in ("sold", "winning_bids", "sold_count", "won") if summary.get(k) is not None), None),
            "failed_count": next((summary.get(k) for k in ("failed", "failed_bids", "failed_count") if summary.get(k) is not None), None),
            "output_json": out_json,
            "errors": errors,
        }

    if dry_run:
        return {
            "stage": "s2_sale_results",
            "run_date": run_date,
            "sale_date": sale_date,
            "reused_existing": False,
            "dry_run": True,
            "elapsed_sec": round(time.time() - t0, 2),
            "requests_made": 0,
            "target_courts": target_courts,
            "pending_courts": [],
            "total_items": 0,
            "winning_count": 0,
            "failed_count": 0,
            "output_json": out_json,
            "errors": [],
        }

    raw_dir = os.path.join(WINNING_BIDS_DIR, f"raw_{sale_date}")
    os.makedirs(raw_dir, exist_ok=True)
    items = []
    seen = set()
    pending_courts = []
    evidence_refs = []

    with CourtSiteClient(range_tag=f"s2-results-{sale_date}", dry_run=False) as client:
        done_before = set(s2_prog.get("done_courts") or []) if resume_partial else set()
        if resume_partial:
            for x in s2_prog.get("items") or []:
                if x.get("item_key") not in seen:
                    seen.add(x.get("item_key"))
                    items.append(x)
        for code in target_courts:
            if code in done_before:
                continue
            court_found = 0
            stopped_here = False
            page = 1
            while True:
                try:
                    js = client.post_json(
                        ep.RESULTS,
                        _results_payload(code, page),
                        referer=ep.BASE + "/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ158M00.xml",
                        stage=f"s2_res_{code}_p{page}",
                        court_code=code,
                    )
                except CourtStopError as e:
                    errors.append(str(e))
                    pending_courts.append(code)
                    stopped_here = True
                    break
                except Exception as e:
                    errors.append(f"{code} p{page}: {e}")
                    pending_courts.append(code)
                    stopped_here = True
                    break

                raw_p = os.path.join(raw_dir, f"{code}_p{page:03d}.json")
                with open(raw_p, "w", encoding="utf-8") as f:
                    json.dump(js, f, ensure_ascii=False, indent=1)
                evidence_refs.append(raw_p)

                rows = (js.get("data") or {}).get("dlt_srchResult") or []
                if not rows:
                    break

                older_seen = False
                for r in rows:
                    ymd = _norm_ymd(r.get("maeGiil"))
                    if ymd < sale_ymd:
                        older_seen = True
                        continue
                    if ymd != sale_ymd:
                        continue
                    court_found += 1
                    sa_no = str(r.get("saNo") or "").strip()
                    item_no = str(r.get("maemulSer") or "1").strip()
                    key = f"{code}|{sa_no}|{item_no}"
                    if key in seen:
                        continue
                    seen.add(key)
                    st_cd = str(r.get("mulStatcd") or "").strip()
                    mae_amt = _to_int(r.get("maeAmt"))
                    appr = _to_int(r.get("gamevalAmt"))
                    minp = _to_int(r.get("minmaePrice"))
                    if st_cd in ("02", "04") and mae_amt > 0:
                        result_type = "매각"
                    elif st_cd == "03":
                        result_type = "유찰"
                    else:
                        result_type = "기타"
                    items.append({
                        "item_key": key,
                        "court_code": code,
                        "court_name": r.get("jiwonNm") or COURT_NAME_BY_CODE.get(code, code),
                        "sa_no": sa_no,
                        "case_no": str(r.get("srnSaNo") or "").strip(),
                        "item_no": item_no,
                        "sale_date": sale_date,
                        "status_code": st_cd,
                        "result_type": result_type,
                        "appraisal_amt": appr,
                        "min_price": minp,
                        "winning_bid_amt": mae_amt if result_type == "매각" else 0,
                        "sale_rate_pct": round(mae_amt / appr * 100, 2) if (result_type == "매각" and appr > 0) else None,
                        "address": str(r.get("printSt") or "").strip(),
                        "usage": str(r.get("dspslUsgNm") or "").strip(),
                    })
                if older_seen or len(rows) < 40:
                    break
                page += 1
            if court_found == 0 and code not in pending_courts:
                pending_courts.append(code)
            if not stopped_here:
                done_before.add(code)
            s2_prog = {"sale_date": sale_date, "updated_at": now_kst_str(), "done_courts": sorted(done_before), "items": items}
            with open(s2_prog_path, "w", encoding="utf-8") as f:
                json.dump(s2_prog, f, ensure_ascii=False, indent=1)
            if errors and any("cooldown" in e or "budget" in e for e in errors):
                break
        requests_made = client.requests_made

    _write_s2_confirmed(run_date, sale_date, sale_date_source, sorted(set(pending_courts)), len(items))

    # Write pending courts state for retry
    with open(pending_path, "w", encoding="utf-8") as f:
        json.dump({
            "sale_date": sale_date,
            "updated_at": now_kst_str(),
            "target_courts": target_courts,
            "pending_courts": sorted(set(pending_courts)),
        }, f, ensure_ascii=False, indent=2)

    sold = [x for x in items if x["result_type"] == "매각"]
    failed = [x for x in items if x["result_type"] == "유찰"]
    total_win = sum(x["winning_bid_amt"] for x in sold)

    by_court_map = {}
    for x in items:
        c = by_court_map.setdefault(x["court_code"], {
            "court_code": x["court_code"], "court_name": x["court_name"],
            "total": 0, "sold": 0, "failed": 0, "winning_bid_sum": 0,
        })
        c["total"] += 1
        if x["result_type"] == "매각":
            c["sold"] += 1
            c["winning_bid_sum"] += x["winning_bid_amt"]
        elif x["result_type"] == "유찰":
            c["failed"] += 1

    payload_obj = items
    src_hash = hashlib.sha256(json.dumps(payload_obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    doc = {
        "bot_id": "수2호(대전사무실)지도 자료수집",
        "dataset": "auction_past_results",
        "batch_id": f"winning_bids_{sale_date}",
        "source_id": "courtauction.go.kr:selectDspslSchdRsltSrch",
        "source_url": ep.BASE + ep.RESULTS,
        "source_published_at": None,
        "observed_at": now_kst_str(),
        "source_hash": src_hash,
        "evidence_refs": evidence_refs,
        "summary": {
            "sale_date": sale_date,
            "total_items": len(items),
            "winning_bids": len(sold),
            "failed_bids": len(failed),
            "other_count": len(items) - len(sold) - len(failed),
            "total_winning_bid_amt": total_win,
            "pending_courts": sorted(set(pending_courts)),
        },
        "by_court": sorted(by_court_map.values(), key=lambda x: -x["total"]),
        "payload": payload_obj,
        "errors": errors,
    }
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)

    if items:
        with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(items[0].keys()))
            w.writeheader()
            w.writerows(items)

    md = [
        f"# {sale_date} 법원경매 매각결과 요약",
        f"- 관측 시각: {doc['observed_at']}",
        f"- 대상 법원: {len(target_courts)}개 / 미게시(재확인 대기): {len(set(pending_courts))}개",
        f"- 전체 {len(items)}건 (매각 {len(sold)}건, 유찰 {len(failed)}건, 낙찰합계 {total_win:,}원)",
    ]
    with open(out_md, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    return {
        "stage": "s2_sale_results",
        "run_date": run_date,
        "sale_date": sale_date,
        "reused_existing": False,
        "dry_run": False,
        "elapsed_sec": round(time.time() - t0, 2),
        "requests_made": requests_made,
        "target_courts": target_courts,
        "pending_courts": sorted(set(pending_courts)),
        "total_items": len(items),
        "winning_count": len(sold),
        "failed_count": len(failed),
        "output_json": out_json,
        "errors": errors,
    }


def main():
    ap = argparse.ArgumentParser(description="Stage 2: Yesterday's sale results collector")
    ap.add_argument("--date", default=today_kst(), help="Run date YYYY-MM-DD (KST)")
    ap.add_argument("--sale-date", default=None, help="Target sale date YYYY-MM-DD (default: date - 1 day)")
    ap.add_argument("--no-reuse", action="store_true", help="Force live re-fetch even if winning_bids_<sale_date>.json exists")
    ap.add_argument("--verify-one", action="store_true", help="When reusing existing file, probe 1 court live to verify endpoint")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    res = run_stage2(
        run_date=args.date,
        sale_date=args.sale_date,
        reuse_existing=not args.no_reuse,
        verify_one_court=args.verify_one,
        dry_run=args.dry_run,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
