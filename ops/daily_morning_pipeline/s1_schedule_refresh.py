#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage 1 (1차): 전 법원 매각기일 확인·갱신 (오늘 ~ D+14) 및 전날 스냅샷 대비 diff 생성.

- 재사용 자산:
  - court_bot_common.courts.COURTS (전국 60개 법원·지원)
  - court_bot_common.parse.norm_item / notices
  - 기존 기준 스냅샷: snapshots/schedule_<prev>.json 또는 /workspace/bidguard-shared/ops/top100_daily_refresh_20261228/raw_schedule/
- 실행 모드:
  - --mode items (기본): searchControllerMain.on 전국 목록(50건/페이지)으로 D+0..D+14 갱신 (요청 수 상한 --max-pages 지정 가능)
  - --mode calendar: selectRletDspslPbanc.on 으로 60개 법원 월별 매각공고(매각기일 캘린더) 조회
  - --mode both: calendar + items 병행
"""
import argparse
import datetime
import glob
import json
import os
import sys
import time

sys.path.insert(0, "/workspace/bidguard-shared/court/court_bot_common")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from court_bot_common.courts import COURTS
from court_bot_common import endpoints as ep
from court_bot_common import parse as cparse
from court_client import CourtSiteClient, CourtStopError, now_kst_str, today_kst

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(PIPE_ROOT, "snapshots")
DIFF_DIR = os.path.join(PIPE_ROOT, "diffs")
FALLBACK_RAW_SCHEDULE = "/workspace/bidguard-shared/ops/top100_daily_refresh_20261228/raw_schedule"


def _fmt_ymd(d: datetime.date) -> str:
    return d.strftime("%Y%m%d")


def _norm_date(s: str) -> str:
    digits = "".join(ch for ch in str(s or "") if ch.isdigit())
    if len(digits) >= 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    return ""


def _build_nationwide_list_payload(d1_ymd: str, d2_ymd: str, bid_type: str, page_no: int, page_size: int = 50) -> dict:
    src = {
        "rletDspslSpcCondCd": "", "bidDvsCd": bid_type, "mvprpRletDvsCd": "00031R",
        "cortAuctnSrchCondCd": "0004601",
        "rprsAdongSdCd": "", "rprsAdongSggCd": "", "rprsAdongEmdCd": "",
        "rdnmSdCd": "", "rdnmSggCd": "", "rdnmNo": "",
        "mvprpDspslPlcAdongSdCd": "", "mvprpDspslPlcAdongSggCd": "", "mvprpDspslPlcAdongEmdCd": "",
        "rdDspslPlcAdongSdCd": "", "rdDspslPlcAdongSggCd": "", "rdDspslPlcAdongEmdCd": "",
        "cortOfcCd": "", "jdbnCd": "", "execrOfcDvsCd": "",
        "lclDspslGdsLstUsgCd": "", "mclDspslGdsLstUsgCd": "", "sclDspslGdsLstUsgCd": "",
        "cortAuctnMbrsId": "", "aeeEvlAmtMin": "", "aeeEvlAmtMax": "",
        "lwsDspslPrcRateMin": "", "lwsDspslPrcRateMax": "",
        "flbdNcntMin": "", "flbdNcntMax": "", "objctArDtsMin": "", "objctArDtsMax": "",
        "mvprpArtclKndCd": "", "mvprpArtclNm": "", "mvprpAtchmPlcTypCd": "",
        "notifyLoc": "on", "lafjOrderBy": "", "pgmId": "PGJ151F01", "csNo": "",
        "cortStDvs": "2", "statNum": 1, "bidBgngYmd": d1_ymd, "bidEndYmd": d2_ymd,
        "dspslDxdyYmd": "", "fstDspslHm": "", "scndDspslHm": "", "thrdDspslHm": "", "fothDspslHm": "",
        "dspslPlcNm": "", "lwsDspslPrcMin": "", "lwsDspslPrcMax": "",
        "grbxTypCd": "", "gdsVendNm": "", "fuelKndCd": "",
        "carMdyrMax": "", "carMdyrMin": "", "carMdlNm": "", "sideDvsCd": "",
    }
    return {
        "dma_pageInfo": {
            "pageNo": page_no, "pageSize": str(page_size),
            "bfPageNo": "", "startRowNo": "", "totalCnt": "", "totalYn": "Y", "groupTotalCount": "",
        },
        "dma_srchGdsDtlSrchInfo": src,
    }


def load_previous_snapshot(run_date: str) -> tuple:
    """Load previous day's schedule snapshot, or fall back to top100_daily_refresh_20261228/raw_schedule."""
    os.makedirs(SNAP_DIR, exist_ok=True)
    candidates = sorted(
        p for p in glob.glob(os.path.join(SNAP_DIR, "schedule_*.json"))
        if os.path.basename(p) < f"schedule_{run_date}.json"
    )
    if candidates:
        prev_path = candidates[-1]
        with open(prev_path, encoding="utf-8") as f:
            data = json.load(f)
        return prev_path, data.get("items") or {}

    items = {}
    if os.path.isdir(FALLBACK_RAW_SCHEDULE):
        for p in sorted(glob.glob(os.path.join(FALLBACK_RAW_SCHEDULE, "*", "*.json"))):
            if os.path.basename(p).startswith("_"):
                continue
            try:
                with open(p, encoding="utf-8") as f:
                    js = json.load(f)
            except Exception:
                continue
            rows = js.get("rows") if isinstance(js, dict) and isinstance(js.get("rows"), list) else cparse.list_rows(js)[0]
            for r in rows:
                it = cparse.norm_item(r)
                it["sale_date_iso"] = _norm_date(it.get("sale_date"))
                if it.get("item_key"):
                    items[it["item_key"]] = it
        return FALLBACK_RAW_SCHEDULE, items
    return None, {}


def compute_diff(prev_items: dict, curr_items: dict, run_date: str, refreshed_dates: set = None) -> dict:
    """Compare previous snapshot against current snapshot.
    If refreshed_dates is provided (partial refresh), removals are only flagged for dates in refreshed_dates.
    """
    added = []
    removed = []
    date_changed = []
    status_changed = []

    for k, cur in curr_items.items():
        if k not in prev_items:
            added.append({
                "item_key": k, "court_code": cur.get("court_code"), "court": cur.get("court"),
                "case_no": cur.get("case_no"), "item_no": cur.get("item_no"),
                "sale_date": cur.get("sale_date_iso"), "address": cur.get("address"),
                "appraisal": cur.get("appraisal"), "min_price": cur.get("min_price"),
            })
        else:
            prv = prev_items[k]
            pd = prv.get("sale_date_iso") or _norm_date(prv.get("sale_date"))
            cd = cur.get("sale_date_iso") or _norm_date(cur.get("sale_date"))
            if pd and cd and pd != cd:
                date_changed.append({
                    "item_key": k, "court_code": cur.get("court_code"), "court": cur.get("court"),
                    "case_no": cur.get("case_no"), "item_no": cur.get("item_no"),
                    "prev_sale_date": pd, "new_sale_date": cd,
                    "address": cur.get("address"), "remark": cur.get("remark"),
                })
            if (prv.get("stop_flag") != cur.get("stop_flag")) or (prv.get("status_item") != cur.get("status_item")):
                status_changed.append({
                    "item_key": k, "court_code": cur.get("court_code"), "court": cur.get("court"),
                    "case_no": cur.get("case_no"), "item_no": cur.get("item_no"),
                    "sale_date": cd,
                    "prev_stop": prv.get("stop_flag"), "new_stop": cur.get("stop_flag"),
                    "prev_status": prv.get("status_item"), "new_status": cur.get("status_item"),
                    "remark": cur.get("remark"),
                })

    for k, prv in prev_items.items():
        pd = prv.get("sale_date_iso") or _norm_date(prv.get("sale_date"))
        if not pd or pd < run_date:
            continue  # past sale dates naturally leave upcoming list
        if refreshed_dates is not None and pd not in refreshed_dates:
            continue  # not in refreshed window
        if k not in curr_items:
            removed.append({
                "item_key": k, "court_code": prv.get("court_code"), "court": prv.get("court"),
                "case_no": prv.get("case_no"), "item_no": prv.get("item_no"),
                "prev_sale_date": pd, "address": prv.get("address"),
                "appraisal": prv.get("appraisal"), "min_price": prv.get("min_price"),
                "remark": prv.get("remark"),
            })

    return {
        "added": added,
        "removed": removed,
        "date_changed": date_changed,
        "status_changed": status_changed,
        "counts": {
            "prev_total": len(prev_items),
            "curr_total": len(curr_items),
            "added": len(added),
            "removed": len(removed),
            "date_changed": len(date_changed),
            "status_changed": len(status_changed),
        },
    }


STATE_DIR = os.path.join(PIPE_ROOT, "state")
S1_DEFAULT_MAX_PAGES = 110
S1_SPLIT_PAGES = 55
S1_SPLIT_REST_SEC = 10 * 60
BID_TYPES = ("000331", "000332")


def _progress_path(run_date: str) -> str:
    # snapshots/ 는 지도 daily_sync 가 건너뛴다. 진행 파일의 목록 최저가가 지도 공고 최저가를 덮지 않게 여기 둔다.
    os.makedirs(os.path.join(PIPE_ROOT, "snapshots", "s1_progress"), exist_ok=True)
    return os.path.join(PIPE_ROOT, "snapshots", "s1_progress", f"s1_progress_{run_date}.json")


def _load_progress(run_date: str) -> dict:
    p = _progress_path(run_date)
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"run_date": run_date, "dates": {}, "items": {}}


def _save_progress(run_date: str, prog: dict):
    os.makedirs(STATE_DIR, exist_ok=True)
    prog["updated_at"] = now_kst_str()
    p = _progress_path(run_date)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prog, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def _date_list(d1: datetime.date, d2: datetime.date) -> list:
    out = []
    d = d1
    while d <= d2:
        out.append(d.isoformat())
        d += datetime.timedelta(days=1)
    return out


class _StopFetch(Exception):
    pass


def run_stage1(
    run_date: str,
    days: int = 14,
    mode: str = "items",
    refresh_days: int = None,
    max_pages: int = S1_DEFAULT_MAX_PAGES,
    dry_run: bool = False,
    resume: bool = True,
    split_pages: int = S1_SPLIT_PAGES,
    split_rest_sec: int = S1_SPLIT_REST_SEC,
    client_factory=None,
    sleep_fn=time.sleep,
) -> dict:
    """1차: 매각기일 하루 단위 전국 조회(가까운 날짜부터), 상한 max_pages, split_pages마다 휴식.

    - 하루(두 입찰구분 모두 마지막 페이지까지)를 끝까지 받은 날짜만 '완료'로 보고 이전 저장본과 비교한다.
    - 중단·상한·부분 수집이면 완료하지 못한 날짜의 이전 저장본 물건을 그대로 보존하고 removed로 기록하지 않는다.
    - 진행 상태는 state/s1_progress_<date>.json 에 페이지마다 저장되어 재실행 시 이어받는다.
    """
    t0 = time.time()
    os.makedirs(SNAP_DIR, exist_ok=True)
    os.makedirs(DIFF_DIR, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)

    d_start = datetime.date.fromisoformat(run_date)
    d_end = d_start + datetime.timedelta(days=days)
    d_live_end = d_start + datetime.timedelta(days=(refresh_days if refresh_days is not None else days))
    live_dates = _date_list(d_start, d_live_end)
    # court_queue/<날짜>.json 의 s1_nationwide_by_date 순서가 있으면 그 순서로 조회한다.
    try:
        from queue_plan import s1_date_order
        live_dates = s1_date_order(run_date, live_dates)
    except Exception:
        pass

    prev_src, prev_items = load_previous_snapshot(run_date)
    # 2027-01-02에만: 2027-01-01에 받지 못한 날짜를 먼저 조회한다. 완전히 없는 1/15를 가장 먼저.
    # 이전 스냅샷에 있는 날짜는 이번에 못 받아도 이전 자료가 보존된다.
    if run_date == "2027-01-02":
        prev_complete = set()
        try:
            if prev_src and os.path.basename(prev_src).startswith("schedule_"):
                with open(prev_src, encoding="utf-8") as f:
                    prev_complete = set((json.load(f).get("coverage") or {}).get("complete_dates") or [])
        except (OSError, ValueError):
            prev_complete = set()
        missing = [d for d in live_dates if d not in prev_complete]
        head = [d for d in ("2027-01-15", "2027-01-16") if d in missing]
        tail_missing = sorted((d for d in missing if d not in head), reverse=True)
        first = head + tail_missing
        live_dates = first + [d for d in live_dates if d not in first]
    errors = []
    requests_made = 0
    calendar_notices = []
    split_rests = 0
    stopped_reason = None

    prog = _load_progress(run_date) if (resume and not dry_run) else {"run_date": run_date, "dates": {}, "items": {}}
    prog.setdefault("dates", {})
    prog.setdefault("items", {})
    # 하루 합계 110페이지: 같은 날 앞선 실행(아침)에서 쓴 페이지를 빼고 남은 만큼만 쓴다(08시 이후 이어받기 포함).
    pages_used_before = int(prog.get("pages_used") or 0) if not dry_run else 0
    pages_allowed = max(0, int(max_pages) - pages_used_before)

    if not dry_run:
        factory = client_factory or (lambda: CourtSiteClient(range_tag=f"s1-schedule-{run_date}", dry_run=False))
        client = None
        try:
            with factory() as client:
                if mode in ("calendar", "both"):
                    months = sorted({d_start.strftime("%Y%m"), d_end.strftime("%Y%m")})
                    for ym in months:
                        for bot_no, (code, name) in sorted(COURTS.items()):
                            if client.requests_made >= pages_allowed:
                                break
                            try:
                                js = client.post_json(
                                    ep.NOTICE,
                                    ep.notice_body(code, ym),
                                    referer=ep.BASE + "/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ143M00.xml",
                                    stage=f"s1_notice_{code}_{ym}",
                                    court_code=code,
                                )
                                for n in cparse.notices(js):
                                    sd = _norm_date(n.get("sale_date"))
                                    if sd and d_start.isoformat() <= sd <= d_end.isoformat():
                                        n["sale_date_iso"] = sd
                                        calendar_notices.append(n)
                            except CourtStopError as e:
                                errors.append(str(e))
                                stopped_reason = str(e)
                                break
                            except Exception as e:
                                errors.append(f"notice {code} {ym}: {e}")
                        if stopped_reason:
                            break

                if mode in ("items", "both") and not stopped_reason:
                    pages_since_rest = 0
                    page_size = 50
                    for day in live_dates:  # 가까운 매각기일부터
                        dst = prog["dates"].setdefault(day, {"status": "pending", "bid": {}})
                        if dst.get("status") == "complete":
                            continue
                        ymd = day.replace("-", "")
                        day_failed = False
                        for bid_type in BID_TYPES:
                            bst = dst["bid"].setdefault(bid_type, {"next_page": 1, "total_cnt": None, "done": False})
                            if bst.get("done"):
                                continue
                            while True:
                                if client.requests_made >= pages_allowed:
                                    stopped_reason = (f"reached daily s1 max_pages={max_pages} "
                                                      f"(used before={pages_used_before}) at {day} {bid_type} p{bst['next_page']}")
                                    errors.append(stopped_reason)
                                    raise _StopFetch()
                                if pages_since_rest >= split_pages:
                                    _save_progress(run_date, prog)
                                    split_rests += 1
                                    sleep_fn(split_rest_sec)
                                    pages_since_rest = 0
                                page = int(bst.get("next_page") or 1)
                                try:
                                    js = client.post_json(
                                        ep.LIST,
                                        _build_nationwide_list_payload(ymd, ymd, bid_type, page, page_size),
                                        referer=ep.BASE + "/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ151F00.xml",
                                        stage=f"s1_list_{ymd}_{bid_type}_p{page}",
                                        nationwide=True,
                                    )
                                except CourtStopError as e:
                                    errors.append(str(e))
                                    stopped_reason = str(e)
                                    raise _StopFetch()
                                except Exception as e:
                                    errors.append(f"list {day} {bid_type} p{page}: {e}")
                                    day_failed = True
                                    break
                                pages_since_rest += 1
                                rows, pi = cparse.list_rows(js)
                                if bst.get("total_cnt") is None:
                                    try:
                                        bst["total_cnt"] = int(str(pi.get("totalCnt") or "0").replace(",", ""))
                                    except ValueError:
                                        bst["total_cnt"] = 0
                                for r in rows:
                                    it = cparse.norm_item(r)
                                    it["sale_date_iso"] = _norm_date(it.get("sale_date"))
                                    # 지도 검증용. 법원 원문의 공고 최저가와 전용 상태값을 보존한다.
                                    if r.get("notifyMinmaePrice1") not in (None, "", 0, "0"):
                                        it["announced_min_price"] = r.get("notifyMinmaePrice1")
                                    from map_guard import direct_status
                                    ds = direct_status(r)
                                    if ds:
                                        it["court_direct_status"] = ds
                                    it["bid_type"] = bid_type
                                    it["court_observed_at"] = now_kst_str()
                                    if r.get("xCordi") and r.get("yCordi"):
                                        it["court_x"] = r.get("xCordi")
                                        it["court_y"] = r.get("yCordi")
                                    if r.get("mokmulSer") not in (None, ""):
                                        it["court_object_no"] = str(r.get("mokmulSer"))
                                    if it.get("item_key"):
                                        prog["items"][it["item_key"]] = it
                                if not rows or page * page_size >= int(bst.get("total_cnt") or 0):
                                    bst["done"] = True
                                else:
                                    bst["next_page"] = page + 1
                                dst["status"] = "partial"
                                _save_progress(run_date, prog)
                                if bst["done"]:
                                    break
                            if day_failed:
                                break
                        if not day_failed and all(dst["bid"].get(b, {}).get("done") for b in BID_TYPES):
                            dst["status"] = "complete"
                            dst["completed_at"] = now_kst_str()
                        _save_progress(run_date, prog)
                        if day_failed:
                            stopped_reason = f"request error on {day}"
                            break
                requests_made = client.requests_made
        except _StopFetch:
            if client is not None:
                requests_made = client.requests_made
        except CourtStopError as e:
            errors.append(str(e))
            stopped_reason = str(e)
        prog["pages_used"] = pages_used_before + int(requests_made or 0)
        _save_progress(run_date, prog)

    if dry_run:
        complete_dates = list(live_dates)
    else:
        complete_dates = sorted(d for d in live_dates if (prog["dates"].get(d) or {}).get("status") == "complete")
    incomplete_dates = [d for d in live_dates if d not in complete_dates]
    partial = bool(incomplete_dates) and not dry_run

    preserved = 0
    if dry_run:
        curr_items = dict(prev_items)
    else:
        curr_items = {}
        fetched = prog.get("items") or {}
        complete_set = set(complete_dates)
        for k, it in fetched.items():
            sd = it.get("sale_date_iso") or _norm_date(it.get("sale_date"))
            if sd in complete_set:
                curr_items[k] = it
        for k, prv in prev_items.items():
            pd = prv.get("sale_date_iso") or _norm_date(prv.get("sale_date"))
            if pd in complete_set:
                continue
            if k not in curr_items:
                curr_items[k] = prv
                if pd in incomplete_dates:
                    preserved += 1
        for k, it in fetched.items():
            sd = it.get("sale_date_iso") or _norm_date(it.get("sale_date"))
            if sd not in complete_set and sd and sd >= run_date:
                curr_items[k] = it

    carried_over = 0
    if d_live_end < d_end:
        for k, prv in prev_items.items():
            pd = prv.get("sale_date_iso") or _norm_date(prv.get("sale_date"))
            if pd and d_live_end.isoformat() < pd <= d_end.isoformat() and k not in curr_items:
                curr_items[k] = prv
                carried_over += 1

    by_date = {}
    by_court = {}
    courts_by_date = {}
    for it in curr_items.values():
        sd = it.get("sale_date_iso") or _norm_date(it.get("sale_date"))
        cc = it.get("court_code") or "UNKNOWN"
        if sd:
            by_date[sd] = by_date.get(sd, 0) + 1
            if it.get("court_code"):
                courts_by_date.setdefault(sd, set()).add(it["court_code"])
        by_court[cc] = by_court.get(cc, 0) + 1

    if dry_run:
        diff = compute_diff(prev_items, curr_items, run_date, refreshed_dates=None)
    else:
        diff = compute_diff(prev_items, curr_items, run_date, refreshed_dates=set(complete_dates))

    unchecked_dates = incomplete_dates if not dry_run else []
    unchecked_courts = sorted({c for d in unchecked_dates for c in courts_by_date.get(d, set())})

    snap_path = os.path.join(SNAP_DIR, f"schedule_{run_date}.json")
    diff_json_path = os.path.join(DIFF_DIR, f"schedule_diff_{run_date}.json")
    diff_md_path = os.path.join(DIFF_DIR, f"schedule_diff_{run_date}.md")

    coverage = {
        "partial_collection": partial,
        "complete_dates": complete_dates if not dry_run else [],
        "incomplete_dates_unconfirmed": unchecked_dates,
        "unchecked_courts": unchecked_courts,
        "preserved_prev_items_incomplete_dates": preserved,
        "stopped_reason": stopped_reason,
        "split_rests": split_rests,
        "max_pages": max_pages,
        "query_unit": "nationwide_by_sale_date",
        "date_order": list(live_dates),
        "pages_used_before": pages_used_before,
        "pages_allowed_this_run": pages_allowed,
        "pages_used_today": (pages_used_before + int(requests_made or 0)) if not dry_run else 0,
    }

    snap_obj = {
        "run_date": run_date,
        "observed_at": now_kst_str(),
        "window": {"start": d_start.isoformat(), "end": d_end.isoformat(), "live_refreshed_end": d_live_end.isoformat()},
        "mode": mode,
        "dry_run": dry_run,
        "prev_snapshot_source": prev_src,
        "requests_made": requests_made,
        "carried_over_items": carried_over,
        "total_items": len(curr_items),
        "courts_with_items": len(by_court),
        "by_date": dict(sorted(by_date.items())),
        "by_court": dict(sorted(by_court.items())),
        "calendar_notices_count": len(calendar_notices),
        "calendar_notices": calendar_notices,
        "coverage": coverage,
        "items": curr_items,
    }
    diff_obj = {
        "run_date": run_date,
        "observed_at": now_kst_str(),
        "prev_snapshot_source": prev_src,
        "live_refreshed_dates": coverage["complete_dates"],
        "coverage": coverage,
        "counts": diff["counts"],
        "added": diff["added"],
        "removed": diff["removed"],
        "date_changed": diff["date_changed"],
        "status_changed": diff["status_changed"],
    }

    if not dry_run:
        # 같은 날 재실행으로 차이 파일이 바뀌어도 빠진 물건 기록을 보존한다.
        import dropped_schedule
        dropped_schedule.record_diff(diff_obj, PIPE_ROOT)
        if os.path.exists(snap_path):
            hist = os.path.join(PIPE_ROOT, "history", "snapshots")
            os.makedirs(hist, exist_ok=True)
            stamp = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
            with open(snap_path, "rb") as fi, open(os.path.join(hist, f"schedule_{run_date}.{stamp}.json"), "wb") as fo:
                fo.write(fi.read())
        with open(snap_path, "w", encoding="utf-8") as f:
            json.dump(snap_obj, f, ensure_ascii=False, indent=1)
        with open(diff_json_path, "w", encoding="utf-8") as f:
            json.dump(diff_obj, f, ensure_ascii=False, indent=1)
        md_lines = [
            f"# 1차 매각기일 갱신 Diff ({run_date})",
            f"- 관측 시각: {snap_obj['observed_at']}",
            f"- 비교 기준: `{prev_src}`",
            f"- 부분 수집: {partial} / 완료 날짜: {', '.join(complete_dates) or '-'} / 미확인 날짜: {', '.join(unchecked_dates) or '-'}",
            f"- HTTP 요청 수: {requests_made}",
            f"- 이전 {diff['counts']['prev_total']}건 → 현재 {diff['counts']['curr_total']}건 (신규 +{diff['counts']['added']}, 삭제 -{diff['counts']['removed']}, 기일변경 {diff['counts']['date_changed']}, 상태변경 {diff['counts']['status_changed']})",
        ]
        with open(diff_md_path, "w", encoding="utf-8") as f:
            f.write("\n".join(md_lines) + "\n")
        unchecked_path = os.path.join(STATE_DIR, f"unchecked_{run_date}.json")
        prev_unchecked = {}
        if os.path.exists(unchecked_path):
            try:
                with open(unchecked_path, encoding="utf-8") as f:
                    prev_unchecked = json.load(f)
            except Exception:
                prev_unchecked = {}
        prev_unchecked.update({
            "run_date": run_date,
            "updated_at": now_kst_str(),
            "s1_partial_collection": partial,
            "s1_incomplete_dates": unchecked_dates,
            "s1_unchecked_courts": unchecked_courts,
        })
        with open(unchecked_path, "w", encoding="utf-8") as f:
            json.dump(prev_unchecked, f, ensure_ascii=False, indent=2)

    elapsed = round(time.time() - t0, 2)
    return {
        "stage": "s1_schedule_refresh",
        "run_date": run_date,
        "dry_run": dry_run,
        "elapsed_sec": elapsed,
        "requests_made": requests_made,
        "total_items": len(curr_items),
        "live_window": f"{d_start.isoformat()}..{d_live_end.isoformat()}",
        "carried_over_items": carried_over,
        "courts_with_items": len(by_court),
        "diff_counts": diff["counts"],
        "coverage": coverage,
        "snapshot_path": snap_path if not dry_run else None,
        "diff_path": diff_json_path if not dry_run else None,
        "errors": errors,
    }


def main():
    ap = argparse.ArgumentParser(description="Stage 1: Daily schedule refresh & diff")
    ap.add_argument("--date", default=today_kst(), help="Run date YYYY-MM-DD (KST)")
    ap.add_argument("--days", type=int, default=14, help="Horizon days (default 14)")
    ap.add_argument("--refresh-days", type=int, default=None, help="Live-refresh only D+0..D+N and carry over future baseline")
    ap.add_argument("--mode", choices=["items", "calendar", "both"], default="items")
    ap.add_argument("--max-pages", type=int, default=110)
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    res = run_stage1(
        run_date=args.date,
        days=args.days,
        mode=args.mode,
        refresh_days=args.refresh_days,
        max_pages=args.max_pages,
        dry_run=args.dry_run,
        resume=not args.no_resume,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
