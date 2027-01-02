#!/usr/bin/env bash
# DREAMSYS: bash /home/jijuclub/bidguard-naver-map/apply_morning_bundle.sh YYYY-MM-DD
set -euo pipefail
export TZ=Asia/Seoul
ROOT="$(cd "$(dirname "$0")" && pwd)"
export MORNING_SCRIPT_ROOT="$ROOT"
exec python3 - "$@" <<'MORNING_PYTHON'
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DREAMSYS 지도 반영. 사용: apply_morning_bundle.sh YYYY-MM-DD"""
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

KST = datetime.timezone(datetime.timedelta(hours=9))
LIVE = Path("/home/jijuclub/bidguard-naver-map")
GUARDED = {"취하", "취소", "기각"}
# 일정 목록에서 빠졌지만 법원 결과가 확인되지 않은 물건. 취소·취하로 간주하지 않으며 가격 검사는 그대로 적용한다.
PENDING_STATUS = "낙찰/취소 확인 중"
PENDING_STATUSES = {PENDING_STATUS, "확인필요"}
DIRECT = {"취하": "취하", "경매취하": "취하", "경매 취하": "취하",
          "경매신청취하": "취하", "경매신청 취하": "취하",
          "취소": "취소", "경매취소": "취소", "경매 취소": "취소",
          "경매절차취소": "취소", "기각": "기각"}
DIRECT_FIELDS = {"official_status", "result_status_name", "mulStatNm", "mulStatcdNm",
                 "jinstatNm", "jinstatCdNm", "dxdyRslt"}


def now():
    return datetime.datetime.now(KST).isoformat(timespec="seconds")


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


def atom_copy(src, dst):
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name("." + dst.name + ".apply-tmp")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def atom_json(dst, obj):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name("." + dst.name + ".apply-tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.chmod(tmp, 0o644)
    os.replace(tmp, dst)


def rj(p):
    with open(p, encoding="utf-8-sig") as f:
        return json.load(f)


def integer(v):
    try:
        n = int(float(str(v).replace(",", "")))
        return n if n > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def day(v):
    return re.sub("[^0-9]", "", str(v or ""))[:8]


def snapshot(data):
    p = data / "map_items.sqlite"
    c = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
    try:
        rows = {k: {"status": st, "sale_result": sr, "min_bid": mb, "winning_bid": wb, "auction_date": ad}
                for k, st, sr, mb, wb, ad in c.execute(
                    "select case_key,status,sale_result,min_bid,winning_bid,auction_date from items")}
        meta = dict(c.execute("select key,value from meta"))
    finally:
        c.close()
    wins = {k: r["winning_bid"] for k, r in rows.items() if integer(r["winning_bid"])}
    return {"rows": rows, "wins": wins, "version": int(meta.get("data_version", 0))}


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get(port, path):
    try:
        with OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""


def health(port):
    codes = {}
    meta = {}
    for name, path in (("home", "/"), ("healthz", "/healthz"), ("meta", "/api/v1/meta")):
        code, body = get(port, path)
        codes[name] = code
        if name == "meta" and code == 200:
            try:
                meta = json.loads(body)
            except ValueError:
                meta = {}
    http = 200 if all(v == 200 for v in codes.values()) else next(v for v in codes.values() if v != 200)
    return http, codes, meta


def evidence_ok(evidence, key, status, sale_date):
    for e in evidence.get(key, []) or []:
        if e.get("source") not in ("court_schedule", "court_hearing", "court_raw"):
            continue
        if e.get("field") not in DIRECT_FIELDS or DIRECT.get(str(e.get("value") or "").strip()) != status:
            continue
        if e.get("status") != status:
            continue
        ed, sd = day(e.get("sale_date")), day(sale_date)
        if ed and sd and ed != sd:
            continue
        return True
    return False


class PricePairs(list):
    def __init__(self, values=(), announced=()):
        super().__init__(values)
        self.announced = list(announced or [])


def attach_announced(prices, announced):
    out = {}
    for k in set(prices) | set(announced or {}):
        out[k] = PricePairs(prices.get(k) or [], (announced or {}).get(k) or [])
    return out


def round_announced(d, pairs):
    d = day(d)
    if not d:
        return set()
    vals = {integer(p[0]) for p in (pairs or []) if len(p) > 2 and day(p[2]) == d and integer(p[0])}
    for p in getattr(pairs, "announced", []) or []:
        if len(p) > 1 and day(p[1]) == d and integer(p[0]):
            vals.add(integer(p[0]))
    return vals


def reverted(old, new, pairs):
    a, b = integer(old.get("min_bid")), integer(new.get("min_bid"))
    if not a or a == b:
        return False
    od, nd = day(old.get("auction_date")), day(new.get("auction_date"))
    pairs = pairs or []
    current = round_announced(nd, pairs)
    if od and nd and nd > od and b and current == {b}:
        return False
    confirmed = integer(new.get("_confirmed_min_bid"))
    if od and od == nd and b and confirmed == b and b in current:
        return False
    if not b:
        return a in round_announced(od, pairs) or any(integer(p[0]) == a for p in pairs)
    current_pairs = [p for p in pairs if nd and len(p) > 2 and day(p[2]) == nd]
    if od == nd and a in round_announced(od, pairs):
        if any(integer(p[1]) == b for p in current_pairs):
            return True
    if od and nd and nd > od and current:
        if any(integer(p[1]) == b for p in current_pairs):
            return True
    for pair in pairs:
        if a == integer(pair[0]) and b == integer(pair[1]):
            pd = day(pair[2]) if len(pair) > 2 else ""
            if nd and od and nd > od and pd and pd != nd:
                if any(integer(q[0]) == b and len(q) > 2 and day(q[2]) == nd for q in pairs):
                    continue
            return True
    return False


def merge_price_maps(*maps):
    out = {}
    for source in maps:
        for k, vals in (source or {}).items():
            lst = out.setdefault(k, [])
            for pair in vals or []:
                if pair not in lst:
                    lst.append(pair)
    return out


def load_apply_prices(data, v):
    historical = data / "morning_status" / "price_pairs.json"
    historical_ann = data / "morning_status" / "announced_prices.json"
    ann = v.get("announced_prices", {})
    if not isinstance(ann, dict):
        raise RuntimeError("공고 최저가 검증 자료 형식 오류")
    plain = merge_price_maps(rj(historical) if historical.exists() else {}, v["price_pairs"])
    combined_ann = merge_price_maps(rj(historical_ann) if historical_ann.exists() else {}, ann)
    return plain, combined_ann, attach_announced(plain, combined_ann)


def precheck_prices(before, bundle, v, prices):
    guard = v.get("price_guard")
    if guard is not None:
        if not isinstance(guard, dict) or guard.get("ok") is not True or guard.get("remaining_price_regressions") != 0:
            raise RuntimeError("박스의 공고 최저가 검사를 통과하지 못한 묶음")
    shown = (v.get("price_check_display") or {}).get("items") or {}
    bad = []
    seen = set()
    with tarfile.open(bundle, "r:gz") as tf:
        f = tf.extractfile("incoming/auction_collected.jsonl")
        if f is None:
            raise RuntimeError("묶음에 경매 자료 없음")
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            k = r["case_key"]
            if k in seen:
                raise RuntimeError(f"중복 물건: {k}")
            seen.add(k)
            old = before["rows"].get(k)
            new = dict(r)
            confirmed = (shown.get(k) or {}).get("confirmed_min_bid")
            if confirmed:
                new["_confirmed_min_bid"] = confirmed
            pairs = prices.get(k) or []
            bad_price = old is not None and reverted(old, new, pairs)
            court_ok = court_price_matches(v, k, r)
            if court_ok:
                bad_price = False
            od = day(old.get("auction_date")) if old is not None else ""
            nd = day(new.get("auction_date"))
            if old is None or (od and nd and nd > od):
                current = round_announced(nd, pairs)
                b = integer(new.get("min_bid"))
                if current and b not in current and any(
                        len(p) > 2 and day(p[2]) == nd and integer(p[1]) == b for p in pairs):
                    bad_price = True
            if court_ok:
                bad_price = False
            if bad_price and k in ((v.get("court_priority") or {}).get("suppressed") or []):
                if old is None:
                    bad_price = False
                elif integer(old.get("min_bid")) == integer(r.get("min_bid")) and day(old.get("auction_date")) == day(r.get("auction_date")):
                    bad_price = False
            if bad_price:
                bad.append({"case_key": k, "before": old, "after": {
                    "min_bid": r.get("min_bid"), "auction_date": r.get("auction_date")}})
    return bad


def court_fields(v, key, auction_date=None):
    cp = v.get("court_priority") if isinstance(v, dict) else None
    if not cp:
        return {}
    e = (cp.get("items") or {}).get(key) or {}
    if auction_date and day(auction_date) and day(auction_date) != day(e.get("auction_date")):
        return {}
    return {f: x for f, x in (e.get("fields") or {}).items()
            if isinstance(x, dict) and x.get("source") in ("court_schedule", "court_results")}


def court_price_matches(v, key, row, field="min_bid"):
    e = court_fields(v, key, row.get("auction_date")).get(field)
    return bool(e and integer(e.get("value")) and integer(e.get("value")) == integer(row.get(field)))


def check_court_row(k, r, e, db=True):
    for f, x in e["fields"].items():
        value = x.get("value")
        if f in ("min_bid", "appraisal_value", "winning_bid"):
            ok = integer(r.get(f)) == integer(value)
        elif f == "auction_date":
            ok = day(r.get(f)) == day(value)
        elif f == "address":
            actual = r.get("address") if db else (r.get("address_norm") or r.get("address_raw"))
            ok = "".join(str(actual or "").split()) == "".join(str(value or "").split())
        elif f == "location":
            actual = None if r.get("lat") is None or r.get("lng") is None else [float(r["lat"]), float(r["lng"])]
            ok = actual == value
        else:
            ok = True
        if not ok:
            raise RuntimeError(f"최신 법원 자료와 지도 자료 불일치: {k} {f}")


def validate_court_priority(v, bundle):
    cp = v.get("court_priority")
    if cp is None:
        return
    if not isinstance(cp, dict) or cp.get("format") != 1 or not isinstance(cp.get("items"), dict):
        raise RuntimeError("법원 우선 검증 자료 형식 오류")
    for k, e in cp["items"].items():
        if not isinstance(e, dict) or not day(e.get("auction_date")) or not isinstance(e.get("fields"), dict):
            raise RuntimeError(f"법원 우선 검증 자료 형식 오류: {k}")
        for f, x in e["fields"].items():
            if not isinstance(x, dict) or x.get("source") not in ("court_schedule", "court_results"):
                raise RuntimeError(f"법원 자료가 아닌 우선 근거: {k} {f}")
            if f in ("min_bid", "appraisal_value", "winning_bid"):
                n = x.get("value")
                if not isinstance(n, int) or isinstance(n, bool) or n <= 0:
                    raise RuntimeError(f"법원 가격 형식 오류: {k} {f}")
    with tarfile.open(bundle, "r:gz") as tf:
        with tf.extractfile("incoming/auction_collected.jsonl") as f:
            seen = set()
            for line in f:
                if not line.strip():
                    continue
                r = json.loads(line)
                k = r["case_key"]
                e = cp["items"].get(k)
                if e:
                    seen.add(k)
                    check_court_row(k, r, e, db=False)
    missing = set(cp["items"]) - seen
    if missing:
        raise RuntimeError(f"법원 우선 대상 물건 없음: {sorted(missing)[:5]}")


def court_db_rows(path):
    c = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
    c.row_factory = sqlite3.Row
    try:
        return {r["case_key"]: dict(r) for r in c.execute(
            "select case_key,auction_date,min_bid,appraisal_value,winning_bid,address,lat,lng from items")}
    finally:
        c.close()


def court_db_changes(before, after, v):
    changes = []
    t = now()
    for k, old in before.items():
        new = after.get(k)
        if new is None:
            continue
        fields = court_fields(v, k, new.get("auction_date"))
        for f in ("min_bid", "appraisal_value", "winning_bid", "auction_date", "address", "location"):
            if f == "location":
                a = None if old.get("lat") is None or old.get("lng") is None else [old["lat"], old["lng"]]
                b = None if new.get("lat") is None or new.get("lng") is None else [new["lat"], new["lng"]]
            else:
                a, b = old.get(f), new.get(f)
            if a != b:
                e = fields.get(f) or {}
                changes.append({"case_key": k, "field": f, "old": a, "new": b,
                                "source": e.get("source", "other_or_previous"),
                                "source_file": e.get("file"), "source_observed_at": e.get("observed_at"),
                                "time": t})
    return changes


CURRENT_COURT_VERIFICATION = {}


def compare(before, after, prices, evidence, display=None):
    b, a = before["rows"], after["rows"]
    missing = set(b) - set(a)
    wins_changed = [k for k, v in before["wins"].items() if after["wins"].get(k) != v]
    status_changed, price_changed, price_reverted, unverified = [], [], [], []
    for k, new in a.items():
        old = b.get(k)
        if old is not None:
            if old["status"] != new["status"]:
                status_changed.append(k)
            if integer(old["min_bid"]) != integer(new["min_bid"]):
                price_changed.append(k)
                confirmed = (((display or {}).get("items") or {}).get(k) or {}).get("confirmed_min_bid")
                check = dict(new, _confirmed_min_bid=confirmed) if confirmed else new
                if reverted(old, check, prices.get(k)):
                    price_reverted.append(k)
        for f in ("status", "sale_result"):
            st = new.get(f)
            if st in GUARDED and (old is None or old.get(f) != st or
                    day(old.get("auction_date")) != day(new.get("auction_date"))):
                if not evidence_ok(evidence, k, st, new.get("auction_date")):
                    unverified.append(k)
                    break
    def confirmed_change(k):
        new = a[k]
        st = new.get("status")
        for e in evidence.get(k, []) or []:
            if e.get("source") not in ("court_schedule", "court_hearing", "court_raw"):
                continue
            if e.get("field") not in DIRECT_FIELDS or not str(e.get("value") or "").strip():
                continue
            ed, sd = day(e.get("sale_date")), day(new.get("auction_date"))
            if ed and sd and ed != sd:
                continue
            if e.get("status") == st:
                return st not in GUARDED or evidence_ok(evidence, k, st, new.get("auction_date"))
        return False

    def details(keys):
        out = []
        for k in sorted(set(keys)):
            old, new = b.get(k), a.get(k)
            parts = str(k).split("|")
            out.append({
                "case_key": k,
                "court_code": parts[0] if len(parts) == 3 else None,
                "case_number": parts[1] if len(parts) == 3 else None,
                "item_number": parts[2] if len(parts) == 3 else None,
                "before": dict(old) if old is not None else None,
                "after": dict(new) if new is not None else None,
            })
        return out

    errors = []
    error_details = {}
    cv = CURRENT_COURT_VERIFICATION
    court_accepted = [k for k in price_changed if court_price_matches(cv, k, a[k])]
    price_reverted = [k for k in price_reverted if not court_price_matches(cv, k, a[k])]
    court_wins = []
    for k in list(wins_changed):
        if k in a and court_price_matches(cv, k, a[k], "winning_bid"):
            court_wins.append(k)
        elif k in a and k in b and not integer(a[k].get("winning_bid")):
            e = court_fields(cv, k, a[k].get("auction_date")).get("auction_date")
            if e and day(e.get("value")) > day(b[k].get("auction_date")):
                court_wins.append(k)
    removed_wins = sum(1 for k in court_wins if not integer(a[k].get("winning_bid")))
    wins_changed = [k for k in wins_changed if k not in court_wins]
    if len(a) < len(b) or missing:
        error_details["missing_items"] = details(missing)
        errors.append(f"전체 건수 감소 또는 기존 물건 소실: before={len(b)}, after={len(a)}, missing={len(missing)}")
    if len(after["wins"]) + removed_wins < len(before["wins"]) or wins_changed:
        error_details["winning_bid_changes"] = details(wins_changed)
        errors.append(f"기존 낙찰가 변경 또는 소실: {len(wins_changed)}건")
    if len(price_changed) - len(court_accepted) > len(b) * 0.10:
        error_details["min_bid_changes"] = details(price_changed)
        errors.append(f"최저가 변경 {len(price_changed)}건: 전체 {len(b)}건의 10% 초과")
    if price_reverted:
        rev = details(price_reverted)
        for d in rev:
            for pair in prices.get(d["case_key"]) or []:
                if reverted({"min_bid": d["before"].get("min_bid"), "auction_date": d["before"].get("auction_date")},
                            d["after"], [pair]):
                    # reverted()의 새 회차 예외는 전체 가격쌍으로 이미 판정했다.
                    if integer(pair[0]) == integer(d["before"].get("min_bid")) and integer(pair[1]) == integer(d["after"].get("min_bid")):
                        d["announced_price"] = integer(pair[0])
                        d["list_price"] = integer(pair[1])
                        break
        for d in rev:
            if "announced_price" not in d:
                d["announced_price"] = integer(d["before"].get("min_bid"))
                d["list_price"] = integer(d["after"].get("min_bid"))
        error_details["min_bid_reverted"] = rev
        desc = ", ".join(
            f"{d['case_key']} (반영 전 {d['before'].get('min_bid')} → 반영 후 {d['after'].get('min_bid')}, "
            f"공고값 {d['announced_price']}, 목록값 {d['list_price']})" for d in rev)
        errors.append(f"공고 최저가가 목록 최저가로 되돌아감: {len(price_reverted)}건: {desc}")
    if unverified:
        error_details["unverified_status_changes"] = details(unverified)
        errors.append(f"법원 직접 상태값 근거 없는 취하·취소·기각: {len(unverified)}건")
    return {
        "error_details": error_details,
        "total_before": len(b), "total_after": len(a),
        "winning_before": len(before["wins"]), "winning_after": len(after["wins"]),
        "winning_changed": len(wins_changed),
        "added_items": len(set(a) - set(b)), "missing_items": len(missing),
        "status_changed": len(status_changed),
        "min_bid_changed": len(price_changed),
        "min_bid_reverted": len(price_reverted),
        "court_min_bid_updated": len(court_accepted),
        "unverified_status_changes": len(unverified),
        "confirmed_status_changes": sum(1 for k in status_changed if confirmed_change(k)),
        "pending_status_changes": sum(1 for k in status_changed if a[k].get("status") in PENDING_STATUSES),
        "pending_status_total": sum(1 for r in a.values() if r.get("status") in PENDING_STATUSES),
        "data_version_before": before["version"], "data_version": after["version"],
    }, errors


def files(root):
    out = {}
    for d, dirs, fs in os.walk(root):
        for name in fs:
            p = Path(d) / name
            rel = p.relative_to(root)
            if name.endswith(".lock"):
                continue
            if p.is_symlink():
                raise RuntimeError(f"자료 폴더에 심볼릭 링크가 있음: {rel}")
            out[str(rel)] = p
    return out


def backup_data(data, backup):
    dst = backup / "data"
    dst.mkdir()
    for d, dirs, fs in os.walk(data):
        (dst / Path(d).relative_to(data)).mkdir(parents=True, exist_ok=True)
    for rel, p in files(data).items():
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix.lower() in (".sqlite", ".sqlite3", ".db"):
            src = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
            out = sqlite3.connect(str(target))
            try:
                src.backup(out)
                if out.execute("pragma quick_check").fetchone()[0] != "ok":
                    raise RuntimeError(f"백업 DB 검사 실패: {rel}")
            finally:
                out.close()
                src.close()
            shutil.copystat(p, target)
        else:
            shutil.copy2(p, target)


def restore(data, backup):
    src = backup / "data"
    original, current = files(src), files(data)
    for rel in sorted(set(current) - set(original)):
        moved = backup / "failed_new_files" / rel
        moved.parent.mkdir(parents=True, exist_ok=True)
        if moved.exists():
            moved = moved.with_name(moved.name + "." + str(time.time_ns()))
        os.replace(current[rel], moved)
    # 입력 자료를 먼저 되돌리고 지도 DB를 마지막에 되돌린다.
    for rel in sorted(original, key=lambda x: (x == "map_items.sqlite", x)):
        p, target = original[rel], data / rel
        if not target.exists() or sha(p) != sha(target):
            atom_copy(p, target)


def check_status_only(before, bundle, v):
    expected = set(v.get("dropped_schedule_keys") or [])
    seen = set()
    with tarfile.open(bundle, "r:gz") as tf:
        with tf.extractfile("incoming/auction_collected.jsonl") as f:
            for line in f:
                if not line.strip():
                    continue
                r = json.loads(line)
                k = r.get("case_key")
                seen.add(k)
                old = before["rows"].get(k)
                st = r.get("status")
                if old is None:
                    continue
                # 기존 입력과 DB의 차이는 병합 후 실제 DB에서 검사한다.
                if old.get("status") != st and k in expected:
                    allowed = PENDING_STATUSES | {"낙찰", "유찰", "취소", "취하", "변경", "정지", "기각"}
                    if st not in allowed:
                        raise RuntimeError(f"허용되지 않은 상태: {k} {st}")
                    if st not in PENDING_STATUSES:
                        good = any(e.get("status") == st and e.get("source") in ("court_schedule", "court_hearing", "court_raw")
                                   and e.get("field") in DIRECT_FIELDS and str(e.get("value") or "").strip()
                                   and day(e.get("sale_date")) == day(r.get("auction_date"))
                                   for e in v["confirmed_status"].get(k, []) or [])
                        if not good or (st in GUARDED and not evidence_ok(v["confirmed_status"], k, st, r.get("auction_date"))):
                            raise RuntimeError(f"법원 근거 없는 상태 변경: {k}")
    if set(before["rows"]) and not set(v.get("dropped_schedule_keys") or []) <= seen:
        raise RuntimeError("묶음에 대상 물건이 없음")


def full_rows(path):
    c = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
    try:
        return {r[0]: r for r in c.execute("select * from items")}
    finally:
        c.close()


def server_refresh(port):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/v1/refresh", data=b"", method="POST")
    with OPENER.open(req, timeout=180) as r:
        r.read()
        if r.status != 200:
            raise RuntimeError(f"복원 중 서버 새로고침 실패: {r.status}")


def precheck(date, bundle, verification):
    v = rj(verification)
    if v.get("format") != 1:
        raise RuntimeError("검증 파일 형식 오류")
    if v.get("run_date") != date:
        raise RuntimeError(f"묶음 날짜 불일치: 요청 {date}, 묶음 {v.get('run_date')}")
    if not v.get("bundle_sha256") or sha(bundle) != v["bundle_sha256"]:
        raise RuntimeError("묶음 SHA-256 불일치")
    for f in ("price_pairs", "confirmed_status", "morning_status", "price_check_display"):
        if not isinstance(v.get(f), dict):
            raise RuntimeError(f"검증 파일에 {f} 없음")
    if not v["price_pairs"]:
        raise RuntimeError("최저가 검증 자료가 비어 있음")
    for f in ("morning_status", "price_check_display"):
        if v[f].get("run_date") != date:
            raise RuntimeError(f"{f} 날짜 불일치")
    display_items = v["price_check_display"].get("items")
    if not isinstance(display_items, dict):
        raise RuntimeError("최저가 확인 표시 형식 오류")
    for key, item in display_items.items():
        if not isinstance(item, dict):
            raise RuntimeError(f"최저가 확인 표시 형식 오류: {key}")
        if "confirmed_min_bid" in item:
            price = item["confirmed_min_bid"]
            if not isinstance(price, int) or isinstance(price, bool) or price <= 0 or price > 10**15:
                raise RuntimeError(f"확정 최저가가 올바른 숫자가 아님: {key}")
        if not item.get("flag") and "confirmed_min_bid" not in item:
            raise RuntimeError(f"최저가 확인 표시 값 없음: {key}")
    with tarfile.open(bundle, "r:gz") as tf:
        members = tf.getmembers()
        names = [m.name for m in members]
        if len(names) != len(set(names)):
            raise RuntimeError("묶음에 중복 파일 있음")
        for m in members:
            p = Path(m.name)
            if not m.isfile() or p.is_absolute() or ".." in p.parts:
                raise RuntimeError("묶음에 허용되지 않는 파일 있음")
        manifest = json.load(tf.extractfile("bundle_manifest.json"))
        if set(manifest) != set(names) - {"bundle_manifest.json"} or manifest != v.get("bundle_files"):
            raise RuntimeError("내부 파일 목록 불일치")
        for name, expected in manifest.items():
            h = hashlib.sha256()
            with tf.extractfile(name) as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    h.update(chunk)
            if h.hexdigest() != expected:
                raise RuntimeError(f"내부 파일 SHA-256 불일치: {name}")
    return v


# 백업부터 검증·복원까지 지도 동기화 잠금을 유지한다.
LAUNCHER = """
import fcntl, os, runpy, sys
held = int(os.environ["MORNING_SYNC_LOCK_FD"])
original = fcntl.flock
target = os.fstat(held)
def flock(file, operation):
    fd = file if isinstance(file, int) else file.fileno()
    st = os.fstat(fd)
    if (st.st_dev, st.st_ino) == (target.st_dev, target.st_ino):
        return None
    return original(file, operation)
fcntl.flock = flock
script = sys.argv[1]
sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
sys.argv = sys.argv[1:]
runpy.run_path(script, run_name="__main__")
"""


def main():
    result = {
        "ok": False, "date": None, "started_at": now(), "finished_at": None,
        "total_before": None, "total_after": None,
        "winning_before": None, "winning_after": None, "winning_changed": None,
        "status_changed": None, "min_bid_changed": None, "min_bid_reverted": None,
        "restored": False, "http": None, "data_version": None, "sha256_ok": False,
        "backup": None, "errors": [],
    }
    stack = contextlib.ExitStack()
    before = data = backup = port = None
    mutated = False

    def interrupted(signum, frame):
        raise RuntimeError(f"신호로 중단됨: {signum}")

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, interrupted)

    exit_code = 1
    try:
        args = sys.argv[1:]
        dry = "--dry-run" in args
        args = [x for x in args if x != "--dry-run"]
        if len(args) != 1:
            raise RuntimeError("사용법: apply_morning_bundle.sh YYYY-MM-DD [--dry-run]")
        raw = args[0]
        if re.fullmatch("[0-9]{8}", raw):
            raw = f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
        if not re.fullmatch("[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
            raise RuntimeError("날짜는 YYYY-MM-DD 형식이어야 함")
        date = datetime.date.fromisoformat(raw).isoformat()
        result["date"] = date
        root = Path(os.environ.get("MORNING_MAP_ROOT") or os.environ.get("MORNING_SCRIPT_ROOT") or LIVE).resolve()
        port = int(os.environ.get("MORNING_MAP_PORT") or (8796 if root == LIVE.resolve() else 0))
        if not port:
            raise RuntimeError("시험 폴더에는 MORNING_MAP_PORT가 필요함")
        if root != LIVE.resolve() and port == 8796:
            raise RuntimeError("별도 폴더에서 서비스 포트 8796을 사용할 수 없음")
        data = root / "data"
        base = Path(os.environ.get("MORNING_INCOMING_DIR") or "/home/jijuclub")
        bundle = base / f"morning_{date}.tar.gz"
        verification = base / f"morning_{date}.verification.json"

        lock = stack.enter_context(open(root / ".apply_morning.lock", "a"))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("apply_morning_bundle이 이미 실행 중임")

        v = precheck(date, bundle, verification)
        validate_court_priority(v, bundle)
        CURRENT_COURT_VERIFICATION.clear()
        CURRENT_COURT_VERIFICATION.update(v)
        result["sha256_ok"] = True
        result["sha256"] = v["bundle_sha256"]

        sync = stack.enter_context(open(data / ".daily_sync.lock", "a"))
        try:
            fcntl.flock(sync, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("다른 지도 동기화가 실행 중임")

        before = snapshot(data)
        result.update(total_before=len(before["rows"]), winning_before=len(before["wins"]),
                      data_version_before=before["version"])
        # 가져오기 전에 실제 지도 DB와 비교한다. 되돌림이 1건이라도 있으면 반영하지 않는다.
        plain_prices, announced_prices, prices = load_apply_prices(data, v)
        pre_bad = precheck_prices(before, bundle, v, prices)
        result["precheck_min_bid_reverted"] = len(pre_bad)
        if pre_bad:
            result["precheck_error_details"] = {"min_bid_reverted": pre_bad}
            raise RuntimeError(f"반영 전 검사: 공고 최저가가 목록 최저가로 되돌아감 {len(pre_bad)}건: "
                               + ", ".join(d["case_key"] for d in pre_bad[:10]))
        if v.get("dropped_schedule_only") and not dry:
            check_status_only(before, bundle, v)
        if dry:
            # 상태 변경 예정 건수를 미리 보고한다. 실제 가격 검사와 검증은 기존 경로를 그대로 사용한다.
            planned, pending_planned, guarded_bad = 0, 0, []
            _dry_keys = set(v.get("dropped_schedule_keys") or [])
            with tarfile.open(bundle, "r:gz") as tf:
                with tf.extractfile("incoming/auction_collected.jsonl") as f:
                    for line in f:
                        if not line.strip():
                            continue
                        r = json.loads(line)
                        k = r.get("case_key")
                        old = before["rows"].get(k)
                        st = r.get("status")
                        if (not v.get("dropped_schedule_only") or k in _dry_keys) and old is not None and st and old.get("status") != st:
                            planned += 1
                            if st in PENDING_STATUSES:
                                pending_planned += 1
                            if st in GUARDED and not evidence_ok(v["confirmed_status"], k, st, r.get("auction_date")):
                                guarded_bad.append(k)
            result.update(planned_status_changes=planned, planned_pending_status_changes=pending_planned,
                          planned_unverified_status_changes=len(guarded_bad))
            if v.get("dropped_schedule_only"):
                # 이 일회성 상태 변경 묶음은 물건·가격·매각일을 바꿀 수 없다.
                check_status_only(before, bundle, v)
            result.update(ok=True, dry_run=True, http=health(port)[0], data_version=before["version"])
            if guarded_bad and v.get("dropped_schedule_only"):
                raise RuntimeError(f"미검증 상태 변경: {len(guarded_bad)}건")
            exit_code = 0
        else:
            initial = health(port)
            if initial[0] != 200:
                result["http"] = initial[0]
                raise RuntimeError("반영 전 지도 서버가 HTTP 200이 아님")
            size = sum(p.stat().st_size for p in files(data).values())
            if shutil.disk_usage(root).free < size * 2 + 100 * 1024 * 1024:
                raise RuntimeError("백업에 필요한 디스크 공간 부족")
            stamp = datetime.datetime.now(KST).strftime("%Y%m%d_%H%M%S_%f")
            backup = root / f"backup_apply_morning_{date}_{stamp}"
            backup.mkdir()
            result["backup"] = str(backup)
            log = stack.enter_context(open(backup / "apply.log", "w", encoding="utf-8"))
            backup_data(data, backup)
            frozen = backup / "input_bundle.tar.gz"
            shutil.copy2(bundle, frozen)
            if sha(frozen) != v["bundle_sha256"]:
                raise RuntimeError("백업 중 묶음이 변경됨")
            atom_json(backup / "verification.json", v)
            before = snapshot(backup / "data")

            historical = data / "morning_status" / "price_pairs.json"
            if sha(frozen) != v["bundle_sha256"]:
                raise RuntimeError("반영 직전 묶음 SHA-256 불일치")
            pre_bad = precheck_prices(before, frozen, v, prices)
            if pre_bad:
                result["precheck_min_bid_reverted"] = len(pre_bad)
                result["precheck_error_details"] = {"min_bid_reverted": pre_bad}
                raise RuntimeError(f"반영 전 검사: 공고 최저가 되돌림 {len(pre_bad)}건")

            mutated = True
            env = dict(os.environ)
            env.update(TZ="Asia/Seoul", MAP_PORT=str(port), MAP_DATA_DIR=str(data),
                       MORNING_SYNC_LOCK_FD=str(sync.fileno()), PYTHONDONTWRITEBYTECODE="1")
            cmd = [sys.executable, "-c", LAUNCHER, str(root / "daily_sync.py"),
                   "--data-dir", str(data), "--import-bundle", str(frozen), "--date", date]
            proc = subprocess.Popen(cmd, cwd=str(root), env=env, stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, pass_fds=(sync.fileno(),), start_new_session=True)
            try:
                rc = proc.wait(timeout=600)
            except BaseException:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                raise

            status_dir = data / "morning_status"
            if rc == 0:
                atom_json(status_dir / f"map_morning_status_{date}.json", v["morning_status"])
                atom_json(status_dir / "latest.json", v["morning_status"])
                atom_json(status_dir / "price_check_display.json", v["price_check_display"])
                atom_json(historical, plain_prices)
                if announced_prices:
                    atom_json(data / "morning_status" / "announced_prices.json", announced_prices)

            def verify():
                after = snapshot(data)
                counts, errs = compare(before, after, prices, v["confirmed_status"], v.get("price_check_display"))
                if v.get("court_priority"):
                    db_before = court_db_rows(backup / "data" / "map_items.sqlite")
                    db_after = court_db_rows(data / "map_items.sqlite")
                    mismatches = []
                    for k, e in v["court_priority"]["items"].items():
                        try:
                            if k not in db_after:
                                raise RuntimeError(f"법원 우선 대상 물건 없음: {k}")
                            check_court_row(k, db_after[k], e, db=True)
                        except RuntimeError as exc:
                            mismatches.append(str(exc))
                    if mismatches:
                        errs.append(f"법원 자료 반영 불일치 {len(mismatches)}건: " + "; ".join(mismatches[:5]))
                    changes = court_db_changes(db_before, db_after, v)
                    field_counts = {}
                    for x in changes:
                        field_counts[x["field"]] = field_counts.get(x["field"], 0) + 1
                    price_changes = [x for x in changes if x["field"] in ("min_bid", "appraisal_value", "winning_bid")]
                    counts["court_priority"] = {
                        "updated_items": len({x["case_key"] for x in changes}),
                        "price_updated_items": len({x["case_key"] for x in price_changes}),
                        "price_updated_from_court": len({x["case_key"] for x in price_changes
                                                        if x["source"] in ("court_schedule", "court_results")}),
                        "fields": field_counts,
                        "held_items": (v["court_priority"].get("summary") or {}).get("held_items", 0),
                        "changes_file": str(backup / "court_changes.jsonl"),
                    }
                    with open(backup / "court_changes.jsonl", "w", encoding="utf-8") as out:
                        for x in changes:
                            out.write(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + chr(10))
                if v.get("dropped_schedule_only"):
                    expected = set(v.get("dropped_schedule_keys") or [])
                    br, ar = before["rows"], after["rows"]
                    outside = [k for k in br if k in ar and br[k].get("status") != ar[k].get("status") and k not in expected]
                    changed_data = [k for k in br if k in ar and any(br[k].get(f) != ar[k].get(f)
                                    for f in ("min_bid", "winning_bid", "auction_date"))]
                    if outside or changed_data or set(br) != set(ar):
                        errs.append(f"상태 전용 반영 검사 실패: 대상 외 상태 {len(outside)}, 가격·매각일 {len(changed_data)}, 물건 목록 차이 {len(set(br)^set(ar))}")
                shown_items = v.get("price_check_display", {}).get("items") or {}
                for entries in counts["error_details"].values():
                    for d in entries:
                        shown = shown_items.get(d["case_key"]) or {}
                        if "confirmed_min_bid" in shown:
                            d["confirmed_min_bid"] = shown["confirmed_min_bid"]
                        if shown.get("notifyMinmaePrice1"):
                            d["stored_announced_price"] = shown["notifyMinmaePrice1"]
                # 앞선 검증에서 나온 상세도 보존한다.
                accumulated = result.setdefault("error_details", {})
                for kind, entries in counts["error_details"].items():
                    existing = accumulated.setdefault(kind, [])
                    for d in entries:
                        if d not in existing:
                            existing.append(d)
                counts = dict(counts)
                counts["error_details"] = accumulated
                result.update(counts)
                http, codes, meta = health(port)
                result.update(http=http, http_details=codes)
                if http != 200:
                    errs.append(f"HTTP 오류: {codes}")
                elif meta.get("data_version") != after["version"] or meta.get("total_items") != len(after["rows"]):
                    errs.append("서버 응답과 지도 DB의 버전 또는 건수 불일치")
                if rc == 0:
                    if sha(data / "incoming" / "auction_collected.jsonl") != v["bundle_files"].get("incoming/auction_collected.jsonl"):
                        errs.append("반영된 수집 자료가 묶음과 다름")
                    if rj(status_dir / "price_check_display.json") != v["price_check_display"]:
                        errs.append("최저가 확인 표시 파일 불일치")
                return errs

            errors = [f"가져오기 실패: 종료 코드 {rc}"] if rc != 0 else []
            first = verify()
            settle = float(os.environ.get("MORNING_SETTLE_SECONDS", "11"))
            if not errors and not first and settle > 0:
                # 서버 감시기가 다시 병합할 수 있으므로 잠시 뒤 한 번 더 검증한다.
                time.sleep(settle)
                errors.extend(verify())
            else:
                errors.extend(first)
                if not errors:
                    errors.extend(verify())
            if errors:
                result["errors"] = list(dict.fromkeys(errors))
                raise RuntimeError("반영 후 검증 실패")
            if v.get("court_priority") and (backup / "court_changes.jsonl").exists():
                with open(root / "court_priority_changes.jsonl", "a", encoding="utf-8") as out:
                    with open(backup / "court_changes.jsonl", encoding="utf-8") as src:
                        for line in src:
                            x = json.loads(line)
                            out.write(json.dumps({"run_date": date, **x}, ensure_ascii=False, separators=(",", ":")) + chr(10))
            result["ok"] = True
            exit_code = 0
    except BaseException as exc:
        if not result["errors"]:
            result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["ok"] = False
        exit_code = 1
        if mutated and backup is not None:
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, signal.SIG_IGN)
            try:
                restore(data, backup)
                expected_db = backup / "data" / "map_items.sqlite"
                expected_rows = full_rows(expected_db)
                # 서버 잠금을 사용하는 새로고침으로, 진행 중이던 감시기 병합이 끝날 때까지 기다린다.
                server_refresh(port)
                atom_copy(expected_db, data / "map_items.sqlite")
                settle = float(os.environ.get("MORNING_RESTORE_SETTLE_SECONDS", "11"))
                deadline = time.monotonic() + settle
                while True:
                    if full_rows(data / "map_items.sqlite") != expected_rows:
                        restore(data, backup)
                        server_refresh(port)
                        atom_copy(expected_db, data / "map_items.sqlite")
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(1)
                restored = snapshot(data)
                if full_rows(data / "map_items.sqlite") != expected_rows:
                    restore(data, backup)
                restored = snapshot(data)
                if full_rows(data / "map_items.sqlite") != expected_rows:
                    raise RuntimeError("복원 후 DB가 백업과 다름")
                original_inputs = files(backup / "data" / "incoming")
                current_inputs = files(data / "incoming")
                if set(original_inputs) != set(current_inputs) or any(
                        sha(original_inputs[k]) != sha(current_inputs[k]) for k in original_inputs):
                    raise RuntimeError("복원 후 입력 자료가 백업과 다름")
                http, codes, meta = health(port)
                result["restored"] = True
                result["restored_state"] = {
                    "total": len(restored["rows"]), "winning": len(restored["wins"]),
                    "data_version": restored["version"], "http": http,
                }
                result["data_version"] = restored["version"]
                result["http"] = http
            except BaseException as rexc:
                result["restored"] = False
                result["errors"].append(f"자동 복원 실패: {type(rexc).__name__}: {rexc}")
                exit_code = 2
    finally:
        result["finished_at"] = now()
        if backup is not None and backup.exists():
            with contextlib.suppress(Exception):
                atom_json(backup / "result.json", result)
        stack.close()
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
MORNING_PYTHON
