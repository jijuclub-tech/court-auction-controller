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
  - 2027-01-01부터 removed 물건은 확정 근거가 없으면 「낙찰/취소 확인 중」으로 표시한다(dropped_schedule.py).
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
from pathlib import Path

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
    """숫자 또는 쉼표가 있는 원화 금액만 읽는다. 문장 안의 여러 숫자를 이어 붙이지 않는다."""
    import re
    t = str(x if x is not None else "").strip()
    m = re.fullmatch(r"([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*원?", t)
    if not m:
        return None
    n = int(m.group(1).replace(",", ""))
    return n if n > 0 else None


def confirmed_price(status):
    """'법원 재확인: 164,000,000원; 공고값 일치; 확인 시각 ...'의 첫 금액만 확정값으로 읽는다."""
    import re
    t = str(status or "").strip()
    m = re.match(r"^법원\s*재확인\s*[:：]\s*([^;；]+)(?:[;；](.*))?$", t, re.S)
    if m:
        price = _won(m.group(1))
        rest = (m.group(2) or "").split(";", 1)[0].strip()
        # 재확인 결과에 불일치나 추가 확인이 적혀 있으면 표시를 유지한다.
        if any(w.replace(" ", "") in rest.replace(" ", "") for w in ("불일치", "불 일치", "확인 필요", "확인불가", "확인 불가")):
            return None
        return price
    return _won(t)


def _price_csv_files():
    base = Path(PRICE_MISMATCH_CSV)
    folder = base.parent
    files = [base] if base.exists() else []
    files += sorted(f for f in folder.glob("price_mismatch_*.csv") if f != base)
    files += sorted(folder.glob("min_price_recheck_*.csv"))
    return files


def _resolution_time(st):
    import re
    m = re.search(r"확인[ ]*시각[ ]*([0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}:[0-9]{2})", str(st or ""))
    return m.group(1) if m else ""


def price_mismatch_items(snapshot_items=None):
    """저장된 최저가 불일치 CSV와 법원 재확인 CSV를 읽기만 한다.
    명시적인 확정 금액을 읽은 경우에만 표시를 해제한다.
    """
    import csv
    records = {}
    excluded = {}
    for path in _price_csv_files():
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                cc = (r.get("court_code") or "").strip()
                case = (r.get("사건번호") or "").strip()
                item = (r.get("물건번호") or "").strip()
                if not cc or not case:
                    continue
                key = f"{cc}|{case}|{item}"
                a = _won(r.get("공고최저가_notifyMinmaePrice1") or r.get("공고최저가(notifyMinmaePrice1)"))
                b = _won(r.get("목록최저가_minmaePrice") or r.get("목록최저가(minmaePrice)"))
                rec = {"item_key": key, "court_code": cc, "court": r.get("법원"), "case_no": case, "item_no": item,
                       "sale_date": r.get("매각기일"), "notifyMinmaePrice1": a, "minmaePrice": b,
                       "csv_status": (r.get("상태") or "").strip(), "csv_file": str(path)}
                if cc in ROUNDING_COURTS and a and b and abs(a - b) < 10000:
                    rec["excluded_reason"] = "반올림 차이"
                    excluded[key] = rec
                    continue
                price = confirmed_price(rec["csv_status"])
                rec["flag"] = None if price else "최저가 확인 필요"
                if price:
                    rec["confirmed_min_bid"] = price
                old = records.get(key)
                if old is not None:
                    old_price = old.get("confirmed_min_bid")
                    if old_price and not price:
                        continue
                    if old_price and price:
                        ot, nt = _resolution_time(old["csv_status"]), _resolution_time(rec["csv_status"])
                        if ot > nt:
                            continue
                records[key] = rec
    out = [r for r in records.values() if not r.get("confirmed_min_bid")]
    resolved = [r for r in records.values() if r.get("confirmed_min_bid")]
    srt = lambda xs: sorted(xs, key=lambda x: (x["sale_date"] or "", x["item_key"]))
    return srt(out), srt(resolved), srt([r for k, r in excluded.items() if k not in records])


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


def prepare_dated_transfer(run_date, bundle, status_path, before_backup):
    """근거 없는 취하·취소는 지도에 보내지 않는다. 날짜별 전송 파일과 검증 자료를 만든다."""
    import fcntl
    import map_guard as guard

    guard_dir = os.path.join(PIPE_ROOT, "snapshots", "map_guard")
    os.makedirs(guard_dir, exist_ok=True)
    ledger_path = os.path.join(guard_dir, "status_ledger.json")
    reference_path = os.path.join(guard_dir, "reference.jsonl.gz")
    announced = {}
    prices, evidence = guard.scan_saved(MAP_ROOT, PIPE_ROOT, run_date, announced_out=announced)

    import gzip
    if MAP_ROOT not in sys.path:
        sys.path.insert(0, MAP_ROOT)
    lock_path = os.path.join(MAP_DATA, ".daily_sync.lock")
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("daily sync already running") from exc
        ledger = guard.read_json(ledger_path, {}) or {}
        if os.path.exists(reference_path):
            with gzip.open(reference_path, "rt", encoding="utf-8") as f:
                reference = {}
                for line in f:
                    if line.strip():
                        r = json.loads(line)
                        reference[r["case_key"]] = r
        else:
            bp = os.path.join(before_backup, "incoming", "auction_collected.jsonl")
            reference = {r["case_key"]: r for r in guard.load_jsonl(bp)}

        target = os.path.join(MAP_DATA, "incoming", "auction_collected.jsonl")
        rows = guard.load_jsonl(target)
        clean, corrected = guard.sanitize_rows(rows, reference, evidence, ledger)
        import dropped_schedule
        clean, dropped_changed = dropped_schedule.apply(run_date, clean, evidence)
        if corrected or dropped_changed:
            guard.write_jsonl(target, clean)
            try:
                import pipeline
                pipeline.build(__import__("pathlib").Path(MAP_DATA), reason="morning_status_guard")
            except Exception:
                # 다음 실행에서 다시 보정할 수 있도록 현재 백업 상태를 보존하고 중단한다.
                raise
            import daily_sync
            daily_sync.export_bundle(__import__("pathlib").Path(MAP_DATA), bundle)

        guard.atomic_json(ledger_path, ledger)
        # 다음에 비교할 안전한 상태. 상태 필드만 보관한다.
        ref_out = dict(reference)
        for r in clean:
            ref_out[r["case_key"]] = {k: r.get(k) for k in ("case_key", "status", "sale_result", "auction_date")}
        tmp = reference_path + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=3) as f:
            for k in sorted(ref_out):
                r = ref_out[k]
                f.write(json.dumps({x: r.get(x) for x in ("case_key", "status", "sale_result", "auction_date")},
                                   ensure_ascii=False, separators=(",", ":")) + "\n")
        os.replace(tmp, reference_path)

    dated = os.path.join(TRANSFER_DIR, run_date)
    os.makedirs(dated, exist_ok=True)
    tb = os.path.join(dated, "morning_bundle.tar.gz")
    status = guard.read_json(status_path)
    display_path = os.path.join(PUB_DIR, "price_check_display.json")
    display = guard.read_json(display_path)

    import auto_price_guard
    price_ledger = os.path.join(guard_dir, "price_ledger.json.gz")
    price_report = os.path.join(dated, "price_guard_report.json")
    blocked_path = os.path.join(dated, "price_guard_blocked.json")
    candidate = tb + ".tmp"
    fcntl_lock = open(os.path.join(guard_dir, ".price_guard.lock"), "a")
    try:
        fcntl.flock(fcntl_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        fcntl_lock.close()
        raise RuntimeError("공고 최저가 보정 작업이 이미 실행 중") from exc
    try:
        shutil.copy2(bundle, candidate)
        try:
            import court_priority
            (manifest_items, prices, announced, new_price_ledger, price_result,
             display, court_evidence, court_held) = court_priority.prepare(
                candidate, price_ledger, prices, announced, display, price_report, run_date,
                previous_bundle=os.path.join(TRANSFER_DIR, "morning_latest.tar.gz"))
            price_result["_court_evidence"] = court_evidence
            price_result["_court_suppressed"] = court_held
        except Exception as exc:
            # 이전 전송 묶음은 보존하되, 실패한 실행의 묶음을 보내지 않도록 기록을 남긴다.
            guard.atomic_json(blocked_path, {"run_date": run_date, "blocked_at": now_str(),
                                             "error": str(exc), "report": price_report})
            if os.path.exists(candidate):
                os.remove(candidate)  # 이번 실행에서 만든 임시 복사본만 지운다.
            raise
        return finish_dated_transfer(
            run_date, dated, tb, status, display, manifest_items, prices, announced,
            evidence, corrected, price_ledger, new_price_ledger, price_result, price_report, blocked_path)
    finally:
        fcntl_lock.close()


def finish_dated_transfer(run_date, dated, tb, status, display, manifest_items, prices, announced,
                          evidence, corrected, price_ledger, new_price_ledger, price_result,
                          price_report, blocked_path):
    import map_guard as guard
    import auto_price_guard
    verification = {
        "format": 1,
        "run_date": run_date,
        "generated_at": now_str(),
        "bundle_sha256": sha256(tb + ".tmp"),
        "bundle_files": manifest_items,
        "morning_status": status,
        "price_check_display": display,
        "price_pairs": prices,
        "announced_prices": announced,
        "price_guard": {"format": 1, "ok": True, "corrected": price_result["corrected"],
                        "new_announced": price_result["new_announced"],
                        "remaining_price_regressions": price_result["remaining_price_regressions"]},
        "confirmed_status": evidence,
        "blocked_status_count": len(corrected),
    }
    if price_result.get("_court_evidence") is not None:
        import court_priority
        verification["court_priority"] = {
            "format": 1,
            "summary": price_result["court_priority"],
            "suppressed": price_result.get("_court_suppressed") or [],
            "items": price_result["_court_evidence"],
        }
        court_priority.append_log(
            os.path.join(os.path.dirname(price_ledger), "court_priority_changes.jsonl"),
            price_result, run_date)
    tv = os.path.join(dated, "verification.json")
    # 먼저 기존 검증 파일을 무효화하지 않도록, 검증값이 맞지 않으면 DREAMSYS가 가져오기 전에 멈춘다.
    # 전송 전에 보정된 값을 다음 묶음의 비교 기준으로 저장한다.
    auto_price_guard.save_ledger(price_ledger, new_price_ledger)
    os.replace(tb + ".tmp", tb)
    guard.atomic_json(tv, verification, compact=True)
    if os.path.exists(blocked_path):
        # 차단 기록은 지우지 않고 해제된 기록으로 이름을 바꾼다.
        os.replace(blocked_path, os.path.join(dated, f"price_guard_blocked_resolved_{stamp()}.json"))
    return {
        "price_guard": {**verification["price_guard"], "report": price_report},
        "bundle": tb,
        "verification": tv,
        "sha256": verification["bundle_sha256"],
        "verification_sha256": sha256(tv),
        "blocked_status_count": len(corrected),
        "blocked_status": corrected,
        "confirmed_status_items": len(evidence),
        "price_pair_items": len(prices),
        **({"court_priority": price_result["court_priority"]} if "court_priority" in price_result else {}),
    }


def unexplained_winning_changes(before, db_path=None):
    """법원 매각결과가 확인한 낙찰가 수정은 허용하고 나머지는 반환한다."""
    db_path = db_path or os.path.join(MAP_DATA, "map_items.sqlite")
    current = db_stats(db_path)["winning"]
    changed = [k for k, v in before["winning"].items() if current.get(k) != v]
    if not changed:
        return []
    import court_priority
    court = court_priority.load_court(
        datetime.datetime.now(KST).date().isoformat(),
        previous=(court_priority.pg.load_ledger(
            os.path.join(PIPE_ROOT, "snapshots", "map_guard", "price_ledger.json.gz")).get("court_priority")))
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        remaining = []
        for k in changed:
            row = c.execute("select auction_date, winning_bid from items where case_key=?", (k,)).fetchone()
            rec = court.get(k) or {}
            e = (rec.get("fields") or {}).get("winning_bid") or {}
            if row and e.get("source") == "court_results" and row[1] == e.get("value") and str(row[0] or "").replace("-", "") == str(rec.get("auction_date") or "").replace("-", ""):
                continue
            remaining.append(k)
        return remaining
    finally:
        c.close()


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
    lost_wins = unexplained_winning_changes(before)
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
    lost_wins = unexplained_winning_changes(before)
    bkeys = bundle_collected_keys(bundle)
    if lost_wins or final["total_items"] < before["total_items"] or not before["keys"] <= (bkeys | final["keys"]):
        report["ok"] = False
        report["abort"] = "묶음 생성 뒤 건수 감소 또는 낙찰가 소실"
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 5
    try:
        transfer = prepare_dated_transfer(a.date, bundle, status_path, report["box_backup"])
    except Exception as exc:
        report["ok"] = False
        report["abort"] = f"상태 근거 확인 또는 전송 파일 생성 실패: {type(exc).__name__}: {exc}"
        # 이전 성공 기록이 남아 있어 다음 단계가 진행되지 않도록 실패를 기록한다.
        os.makedirs(os.path.join(PIPE_ROOT, "runs"), exist_ok=True)
        with open(os.path.join(PIPE_ROOT, "runs", f"map_publish_{a.date}.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 6
    report["transfer"] = transfer
    final = db_stats(os.path.join(MAP_DATA, "map_items.sqlite"))
    if final["total_items"] < before["total_items"] or unexplained_winning_changes(before):
        report["ok"] = False
        report["abort"] = "상태 보정 뒤 건수 감소 또는 낙찰가 변경"
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 7
    latest = os.path.join(TRANSFER_DIR, "morning_latest.tar.gz")
    # latest도 공고 최저가 보정을 마친 전송 묶음과 같게 한다.
    transfer_bundle = transfer["bundle"]
    shutil.copy2(transfer_bundle, latest + ".tmp")
    os.replace(latest + ".tmp", latest)
    report["bundle"] = {"path": transfer_bundle, "original_export": bundle, "latest": latest,
                        "sha256": sha256(transfer_bundle), "bytes": os.path.getsize(transfer_bundle)}
    report["box_final"] = {k: final[k] for k in ("total_items", "data_version", "winning_count")}
    report["dreamsys_next"] = [
        f"CopyFromBox: {transfer['bundle']} -> /home/jijuclub/morning_{a.date}.tar.gz",
        f"CopyFromBox: {transfer['verification']} -> /home/jijuclub/morning_{a.date}.verification.json",
        f"bash {DREAMSYS_MAP}/apply_morning_bundle.sh {a.date}",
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
