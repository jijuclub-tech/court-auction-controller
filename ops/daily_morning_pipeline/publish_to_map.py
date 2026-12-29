#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S6 결과(새 일정·매각결과·변경)를 DREAMSYS 지도 반영 경로에 연결한다. 법원 사이트 요청 없음.

경로(오늘 11:46 반영과 같은 방식):
  1) 박스: ops/naver_auction_map/deploy/daily_map_sync.sh --no-server --export-bundle <전송 묶음>
  2) 묶음을 DREAMSYS /home/jijuclub/ 로 복사 (CopyFromBox)
  3) DREAMSYS: bidguard-naver-map/deploy/daily_map_sync.sh --import-bundle <묶음>
  4) 확인: HTTP 200, data_version, 건수. 실패하면 백업으로 복원.

안전장치:
  - 반영 전 박스 지도 자료와 DREAMSYS 지도 자료를 백업한다.
  - 기존 07:59 전송 파일(/workspace/map_daily_transfer/latest.tar.gz)은 덮어쓰지 않는다.
    이 프로그램의 묶음은 /workspace/map_daily_transfer/morning_pipeline/ 에 따로 둔다.
  - 물건 수가 줄거나 기존 낙찰가가 사라지면 묶음을 내보내지 않고 중단한다.
  - '미확인' 날짜·법원과 확인 시각, 최저가 '확인 필요' 물건은
    publish/map_morning_status_<날짜>.json 으로 만들어 DREAMSYS 지도 폴더 data/morning_status/ 에 둔다.
    (지도 DB 열에는 넣지 않는다. 화면 표시는 지도 프로그램 수정이 필요해 하지 않았다.)
  - removed 는 취소·변경으로 쓰지 않는다.
"""
import argparse
import datetime
import glob
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PIPE_ROOT)
MAP_ROOT = "/workspace/bidguard-shared/ops/naver_auction_map"
MAP_DATA = os.path.join(MAP_ROOT, "data")
TRANSFER_DIR = "/workspace/map_daily_transfer/morning_pipeline"
BACKUP_ROOT = os.path.join(PIPE_ROOT, "backups", "map_publish")
PUB_DIR = os.path.join(PIPE_ROOT, "publish")
RAW_SCHEDULE = "/workspace/bidguard-shared/ops/top100_daily_refresh_20261228/raw_schedule"
DREAMSYS_MAP = "/home/jijuclub/bidguard-naver-map"
KST = datetime.timezone(datetime.timedelta(hours=9))


def now_str():
    return datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")


def stamp():
    return datetime.datetime.now(KST).strftime("%Y%m%d_%H%M%S")


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def db_stats(db):
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        meta = dict(c.execute("select key, value from meta"))
        total = c.execute("select count(*) from items").fetchone()[0]
        wins = {k: v for k, v in c.execute(
            "select case_key, winning_bid from items where winning_bid is not null and winning_bid > 0")}
        keys = {r[0] for r in c.execute("select case_key from items")}
    finally:
        c.close()
    return {"total_items": total, "data_version": int(meta.get("data_version", 0)),
            "winning_count": len(wins), "winning": wins, "keys": keys}


def load_json(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def previous_sale_date(run_date):
    c = load_json(os.path.join(PIPE_ROOT, "state", f"s2_confirmed_{run_date}.json"), {}) or {}
    if c.get("sale_date") and c["sale_date"] < run_date:
        return c["sale_date"], "s2_confirmed"
    q = load_json(os.path.join(PIPE_ROOT, "court_queue", f"{run_date}.json"), {}) or {}
    if q.get("previous_sale_date") and q["previous_sale_date"] < run_date:
        return q["previous_sale_date"], "court_queue"
    d = datetime.date.fromisoformat(run_date) - datetime.timedelta(days=1)
    return d.isoformat(), "yesterday"


PRICE_MISMATCH_CSV = "/workspace/bidguard-shared/ops/court_bid_recommendation/price_mismatch_20261229.csv"
ROUNDING_COURTS = {"B000320"}  # 대구서부지원: 반올림 차이(수백~1,500원) 11건은 표시하지 않는다.


def _won(x):
    digits = "".join(ch for ch in str(x or "") if ch.isdigit())
    return int(digits) if digits else None


def price_mismatch_items(snapshot_items=None):
    """price_mismatch CSV 를 읽는다. 대구서부 반올림 차이는 뺀다.
    상태 열이 '확인 필요'가 아닌 확인된 값이면 표시를 풀고 그 값을 confirmed_min_bid 로 쓴다.
    """
    import csv
    out, resolved, excluded = [], [], []
    if not os.path.exists(PRICE_MISMATCH_CSV):
        return out, resolved, excluded
    with open(PRICE_MISMATCH_CSV, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            cc = (r.get("court_code") or "").strip()
            case = (r.get("사건번호") or "").strip()
            item = (r.get("물건번호") or "").strip()
            key = f"{cc}|{case}|{item}"
            a = _won(r.get("공고최저가_notifyMinmaePrice1"))
            b = _won(r.get("목록최저가_minmaePrice"))
            rec = {"item_key": key, "court_code": cc, "court": r.get("법원"), "case_no": case, "item_no": item,
                   "sale_date": r.get("매각기일"), "notifyMinmaePrice1": a, "minmaePrice": b,
                   "csv_status": (r.get("상태") or "").strip()}
            if cc in ROUNDING_COURTS and a and b and abs(a - b) < 10000:
                rec["excluded_reason"] = "반올림 차이"
                excluded.append(rec)
                continue
            st = rec["csv_status"]
            if st and st != "확인 필요":
                confirmed = _won(st)
                rec["flag"] = None
                rec["confirmed_min_bid"] = confirmed
                rec["confirmed_text"] = st
                resolved.append(rec)
                continue
            rec["flag"] = "최저가 확인 필요"
            out.append(rec)
    srt = lambda xs: sorted(xs, key=lambda x: (x["sale_date"] or "", x["item_key"]))
    return srt(out), srt(resolved), srt(excluded)


def build_status(run_date):
    snap = load_json(os.path.join(PIPE_ROOT, "snapshots", f"schedule_{run_date}.json"), {}) or {}
    items = snap.get("items") or {}
    cov = snap.get("coverage") or {}
    price_items = items
    price_basis = f"snapshots/schedule_{run_date}.json"
    if not items:
        prevs = sorted(p for p in glob.glob(os.path.join(PIPE_ROOT, "snapshots", "schedule_*.json"))
                       if os.path.basename(p) < f"schedule_{run_date}.json")
        if prevs:
            price_items = (load_json(prevs[-1], {}) or {}).get("items") or {}
            price_basis = os.path.relpath(prevs[-1], PIPE_ROOT)
    unchecked = load_json(os.path.join(PIPE_ROOT, "state", f"unchecked_{run_date}.json"), {}) or {}
    q = load_json(os.path.join(PIPE_ROOT, "court_queue", f"{run_date}.json"), {}) or {}
    sale_date, sale_src = previous_sale_date(run_date)
    diff = load_json(os.path.join(PIPE_ROOT, "diffs", f"schedule_diff_{run_date}.json"), {}) or {}
    dc = dict(diff.get("counts") or {})
    try:
        from court_client import trust_removed
        removed_ok = trust_removed()
    except Exception:
        removed_ok = False
    planned_unchecked_dates = [r.get("sale_date") for r in q.get("s1_nationwide_by_date") or [] if r.get("status") == "미확인"]
    s1_incomplete = cov.get("incomplete_dates_unconfirmed")
    if s1_incomplete is None:
        s1_incomplete = unchecked.get("s1_incomplete_dates")
    if not snap:
        s1_incomplete = planned_unchecked_dates or None
    status = {
        "run_date": run_date,
        "generated_at": now_str(),
        "source": "daily_morning_pipeline S6",
        "schedule_snapshot_observed_at": snap.get("observed_at"),
        "schedule_items": len(items),
        "s1_complete_dates": cov.get("complete_dates") or [],
        "unchecked_dates": s1_incomplete if s1_incomplete is not None else "확인 못 함",
        "unchecked_courts_s1": cov.get("unchecked_courts") or unchecked.get("s1_unchecked_courts") or [],
        "unchecked_courts_s5": unchecked.get("s5_unchecked_courts") or [],
        "unchecked_cases_s5": unchecked.get("s5_unchecked_cases"),
        "unchecked_checked_at": unchecked.get("updated_at"),
        "queue_after_08": [{"stage": r.get("stage"), "court_code": r.get("court_code"), "court": r.get("court"),
                            "sale_date": r.get("sale_date"), "status": "미확인"} for r in q.get("after_08") or []],
        "previous_sale_date": sale_date,
        "previous_sale_date_source": sale_src,
        "schedule_diff_counts": {k: v for k, v in dc.items() if k != "removed" or removed_ok},
        "removed_used_as_change": bool(removed_ok),
        "price_check_basis": PRICE_MISMATCH_CSV,
        "note": "미확인 = 법원 사이트에서 아직 확인하지 않음. 저장본 값은 확인된 값으로 보지 않는다.",
    }
    _pc, _pr, _px = price_mismatch_items()
    status["price_check_needed"] = _pc
    status["price_check_resolved"] = _pr
    status["price_check_excluded_rounding"] = _px
    status["price_check_needed_count"] = len(_pc)
    status["price_check_excluded_rounding_count"] = len(_px)
    os.makedirs(PUB_DIR, exist_ok=True)
    p = os.path.join(PUB_DIR, f"map_morning_status_{run_date}.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    # 지도 화면용: 사건키 → 표시/확인값
    disp = {"generated_at": status["generated_at"], "run_date": run_date, "items": {}}
    for r in _pc:
        disp["items"][r["item_key"]] = {"flag": "최저가 확인 필요", "notifyMinmaePrice1": r["notifyMinmaePrice1"],
                                      "minmaePrice": r["minmaePrice"]}
    for r in _pr:
        if r.get("confirmed_min_bid"):
            disp["items"][r["item_key"]] = {"flag": None, "confirmed_min_bid": r["confirmed_min_bid"]}
    dp = os.path.join(PUB_DIR, "price_check_display.json")
    with open(dp + ".tmp", "w", encoding="utf-8") as f:
        json.dump(disp, f, ensure_ascii=False, indent=1)
    os.replace(dp + ".tmp", dp)
    status["price_check_display_file"] = dp
    return p, status


def backup_box(tag):
    dst = os.path.join(BACKUP_ROOT, f"{tag}_box")
    os.makedirs(dst, exist_ok=True)
    for n in ("map_items.sqlite", "collection_manifest.json", "daily_sync_latest.json", "daily_sync_history.jsonl",
              "geocode_pending.json", "registry_sync_state.json"):
        s = os.path.join(MAP_DATA, n)
        if os.path.exists(s):
            shutil.copy2(s, os.path.join(dst, n))
    inc = os.path.join(dst, "incoming")
    os.makedirs(inc, exist_ok=True)
    for s in glob.glob(os.path.join(MAP_DATA, "incoming", "*")):
        if os.path.isfile(s):
            shutil.copy2(s, os.path.join(inc, os.path.basename(s)))
    return dst


def bundle_collected_keys(bundle):
    with tarfile.open(bundle, "r:gz") as tf:
        f = tf.extractfile("incoming/auction_collected.jsonl")
        return {json.loads(l)["case_key"] for l in f.read().decode("utf-8").splitlines() if l.strip()}


def main():
    ap = argparse.ArgumentParser(description="Prepare morning pipeline map bundle (box side). No court requests.")
    ap.add_argument("--date", required=True)
    ap.add_argument("--dry-run", action="store_true", help="상태 파일만 만들고 지도 동기화·묶음 생성은 하지 않음")
    ap.add_argument("--skip-sync", action="store_true", help="daily_sync 를 다시 돌리지 않고 현재 지도 자료로 묶음만 만듦")
    a = ap.parse_args()
    tag = f"{a.date}_{stamp()}"
    report = {"run_date": a.date, "started_at": now_str(), "dry_run": a.dry_run, "steps": []}

    status_path, status = build_status(a.date)
    report["status_file"] = status_path
    report["status_summary"] = {k: status[k] for k in ("unchecked_dates", "previous_sale_date", "previous_sale_date_source",
                                                        "price_check_needed_count", "removed_used_as_change")}
    if a.dry_run:
        report["ok"] = True
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0

    before = db_stats(os.path.join(MAP_DATA, "map_items.sqlite"))
    report["box_before"] = {k: before[k] for k in ("total_items", "data_version", "winning_count")}
    report["box_backup"] = backup_box(tag)

    if not a.skip_sync:
        cp = subprocess.run(["bash", os.path.join(MAP_ROOT, "deploy", "daily_map_sync.sh"), "--no-server"],
                            cwd=MAP_ROOT, capture_output=True, text=True, timeout=1800)
        report["steps"].append({"daily_sync": cp.returncode, "out": (cp.stdout or "")[-600:], "err": (cp.stderr or "")[-600:]})
        if cp.returncode != 0:
            report["ok"] = False
            report["abort"] = "daily_sync 실패"
            print(json.dumps(report, ensure_ascii=False, indent=1))
            return 2

    after = db_stats(os.path.join(MAP_DATA, "map_items.sqlite"))
    report["box_after"] = {k: after[k] for k in ("total_items", "data_version", "winning_count")}
    lost_keys = before["keys"] - after["keys"]
    lost_wins = [k for k, v in before["winning"].items() if after["winning"].get(k) != v]
    if lost_keys or lost_wins or after["total_items"] < before["total_items"]:
        report["ok"] = False
        report["abort"] = f"건수 감소 또는 낙찰가 소실: 사라진 물건 {len(lost_keys)}, 낙찰가 변경·소실 {len(lost_wins)}"
        # 박스 지도 DB를 백업으로 되돌린다.
        b = os.path.join(report["box_backup"], "map_items.sqlite")
        shutil.copy2(b, os.path.join(MAP_DATA, "map_items.sqlite"))
        report["box_restored"] = True
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 3

    os.makedirs(TRANSFER_DIR, exist_ok=True)
    bundle = os.path.join(TRANSFER_DIR, f"morning_{a.date.replace('-', '')}_{stamp()}.tar.gz")
    cp = subprocess.run(["bash", os.path.join(MAP_ROOT, "deploy", "daily_map_sync.sh"), "--no-server",
                         "--export-bundle", bundle], cwd=MAP_ROOT, capture_output=True, text=True, timeout=1800)
    report["steps"].append({"export": cp.returncode, "err": (cp.stderr or "")[-400:]})
    if cp.returncode != 0 or not os.path.exists(bundle):
        report["ok"] = False
        report["abort"] = "묶음 생성 실패"
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 4
    # 내보내기 과정의 재동기화로 줄었는지 다시 확인
    final = db_stats(os.path.join(MAP_DATA, "map_items.sqlite"))
    lost_wins = [k for k, v in before["winning"].items() if final["winning"].get(k) != v]
    bkeys = bundle_collected_keys(bundle)
    if lost_wins or final["total_items"] < before["total_items"] or not before["keys"] <= (bkeys | final["keys"]):
        report["ok"] = False
        report["abort"] = "묶음 생성 뒤 건수 감소 또는 낙찰가 소실"
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 5
    latest = os.path.join(TRANSFER_DIR, "morning_latest.tar.gz")
    shutil.copy2(bundle, latest + ".tmp")
    os.replace(latest + ".tmp", latest)
    report["bundle"] = {"path": bundle, "latest": latest, "sha256": sha256(bundle), "bytes": os.path.getsize(bundle)}
    report["box_final"] = {k: final[k] for k in ("total_items", "data_version", "winning_count")}
    report["dreamsys_next"] = [
        f"DREAMSYS 백업: {DREAMSYS_MAP}/backup_morning_<시각>/ 에 data 와 코드 복사",
        f"묶음과 상태 파일을 DREAMSYS /home/jijuclub/ 로 복사",
        f"cd {DREAMSYS_MAP} && deploy/daily_map_sync.sh --import-bundle /home/jijuclub/morning_pipeline_latest.tar.gz",
        "확인: curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8796/ ; curl -s http://127.0.0.1:8796/api/v1/meta",
    ]
    report["ok"] = True
    report["finished_at"] = now_str()
    os.makedirs(os.path.join(PIPE_ROOT, "runs"), exist_ok=True)
    with open(os.path.join(PIPE_ROOT, "runs", f"map_publish_{a.date}.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
