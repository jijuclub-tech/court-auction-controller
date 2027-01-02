#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""지도 반영 전 근거 확인. 법원 요청 없음.
취하·취소는 법원 원자료의 전용 상태값 또는 법원 기일내역 결과가 정확히 일치할 때만 인정한다.
비고(remark)의 단어, 목록에서 사라진 물건(removed)은 근거로 쓰지 않는다.
"""
import csv
import fcntl
import glob
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
EXACT = {
    "취하": "취하", "경매취하": "취하", "경매 취하": "취하", "경매신청취하": "취하", "경매신청 취하": "취하",
    "취소": "취소", "경매취소": "취소", "경매 취소": "취소", "경매절차취소": "취소",
    "기각": "기각",
}
GUARDED = {"취하", "취소", "기각"}
RAW_DIRECT_FIELDS = ("official_status", "result_status_name", "mulStatNm", "mulStatcdNm", "jinstatNm", "jinstatCdNm", "dxdyRslt")


def norm_date(v):
    d = re.sub(r"\D", "", str(v or ""))[:8]
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else ""


def integer(v):
    if v in (None, ""):
        return None
    try:
        n = int(float(str(v).replace(",", "").strip()))
        return n if n > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def norm_item(v):
    try:
        return str(int(float(str(v or "1"))))
    except (ValueError, TypeError, OverflowError):
        return str(v or "1")


def key_of(it):
    return f"{it.get('court_code')}|{it.get('case_no') or it.get('case_number')}|{norm_item(it.get('item_no') or it.get('item_number'))}"


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def atomic_json(path, obj, compact=False):
    path = str(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, **({"separators": (",", ":")} if compact else {"indent": 1}))
    os.replace(tmp, path)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def direct_status(raw):
    """법원 원문 행에서 전용 상태 필드만 읽는다. 비고는 읽지 않는다."""
    if not isinstance(raw, dict):
        return None
    for f in RAW_DIRECT_FIELDS:
        v = str(raw.get(f) or "").strip()
        if v in EXACT:
            return {"status": EXACT[v], "field": f, "value": v}
    return None


def _add(evidence, key, status, sale_date, field, value, source):
    rec = {"status": status, "sale_date": norm_date(sale_date), "field": field,
           "value": value, "source": source}
    lst = evidence.setdefault(key, [])
    if rec not in lst:
        lst.append(rec)


def pipeline_evidence(pipe_root=PIPE_ROOT, run_date=None):
    """저장된 일정 스냅샷과 5차 법원 기일내역에서 직접 상태값을 찾는다."""
    evidence = {}
    paths = sorted(glob.glob(os.path.join(pipe_root, "snapshots", "schedule_*.json")))
    paths += sorted(glob.glob(os.path.join(pipe_root, "snapshots", "s1_progress", "s1_progress_*.json")))
    snapshots = {}
    for p in paths:
        doc = read_json(p, {}) or {}
        for ik, it in (doc.get("items") or {}).items():
            if not isinstance(it, dict):
                continue
            snapshots[ik] = it
            ds = it.get("court_direct_status")
            if isinstance(ds, dict) and ds.get("field") in RAW_DIRECT_FIELDS:
                v = str(ds.get("value") or "").strip()
                if v in EXACT:
                    _add(evidence, key_of(it), EXACT[v], it.get("sale_date_iso") or it.get("sale_date"),
                         ds["field"], v, "court_schedule")
    docs = read_json(os.path.join(pipe_root, "snapshots", "docs_state.json"), {}) or {}
    if isinstance(docs, dict):
        by_case = {}
        for ik, it in snapshots.items():
            parts = ik.split("|")
            if len(parts) == 3:
                by_case[(parts[0], parts[1], norm_item(parts[2]))] = it
        for ck, doc in docs.items():
            if not isinstance(doc, dict):
                continue
            parts = ck.split("|")
            if len(parts) != 2:
                continue
            for x in doc.get("dxdy") or []:
                if not isinstance(x, dict):
                    continue
                v = str(x.get("result") or "").strip()
                if v not in EXACT or x.get("item_no") in (None, ""):
                    continue
                it = by_case.get((parts[0], parts[1], norm_item(x.get("item_no"))))
                if not it:
                    continue
                heard = norm_date(x.get("when"))
                current = norm_date(it.get("sale_date_iso") or it.get("sale_date"))
                # 과거 회차의 기일 결과로 새 회차를 취하·취소로 바꾸지 않는다.
                if not heard or not current or heard < current:
                    continue
                _add(evidence, key_of(it), EXACT[v], current, "dxdyRslt", v, "court_hearing")
    import dropped_schedule
    return dropped_schedule.add_evidence(evidence, pipe_root)


def matches(evidence, key, status, sale_date=None):
    if isinstance(evidence.get(key), list):
        for e in evidence[key]:
            if e.get("status") != status:
                continue
            if e.get("source") not in ("court_schedule", "court_hearing", "court_raw"):
                continue
            if e.get("field") not in RAW_DIRECT_FIELDS or EXACT.get(str(e.get("value") or "").strip()) != status:
                continue
            ed, sd = norm_date(e.get("sale_date")), norm_date(sale_date)
            if ed and sd and ed != sd:
                continue
            return True
    return False


def scan_saved(map_root, pipe_root=PIPE_ROOT, run_date=None, announced_out=None):
    """이미 저장된 법원 원자료에서 공고/목록 최저가 쌍과 직접 상태값을 모은다."""
    if map_root not in sys.path:
        sys.path.insert(0, map_root)
    import auction_sources as src

    evidence = pipeline_evidence(pipe_root, run_date)
    prices = {}

    def add_price(k, a, m, sd):
        a, m = integer(a), integer(m)
        if announced_out is not None and a and norm_date(sd):
            info = [a, norm_date(sd)]
            known = announced_out.setdefault(k, [])
            if info not in known:
                known.append(info)
        if a and m and a != m:
            row = [a, m, norm_date(sd)]
            lst = prices.setdefault(k, [])
            if row not in lst:
                lst.append(row)

    def walk(o):
        if isinstance(o, dict):
            raw = "boCd" in o and "srnSaNo" in o
            if raw:
                ident = src.identify(o)
                if ident and ident[0]:
                    k = f"{ident[0]}|{ident[1]}|{norm_item(ident[2])}"
                    sd = o.get("maeGiil")
                    add_price(k, o.get("notifyMinmaePrice1"), o.get("minmaePrice"), sd)
                    ds = direct_status(o)
                    if ds:
                        _add(evidence, k, ds["status"], sd, ds["field"], ds["value"], "court_raw")
            else:
                for v in o.values():
                    if isinstance(v, (dict, list)):
                        walk(v)
        elif isinstance(o, list):
            for v in o:
                if isinstance(v, (dict, list)):
                    walk(v)

    data = Path(map_root) / "data"
    cfg = read_json(data / "daily_sources.json", {}) or {}
    roots = [Path(x).expanduser() for x in cfg.get("roots", [])] or [Path("/workspace/bidguard-shared")]
    # 재확인 원자료는 현재 물건 병합에는 쓰지 않지만, 기존 검증 근거로는 계속 읽는다.
    for p in src.discover(roots, include_price_recheck=True):
        if p.suffix.lower() not in (".json", ".jsonl"):
            continue
        if str(p).startswith(str(Path(pipe_root)) + os.sep):
            continue
        try:
            b = p.read_bytes()
            if b'"boCd"' not in b:
                continue
            if p.suffix.lower() == ".json":
                walk(json.loads(b.decode("utf-8-sig")))
            else:
                for line in b.splitlines():
                    if b'"boCd"' in line:
                        try:
                            walk(json.loads(line))
                        except (ValueError, UnicodeError):
                            continue
        except (OSError, ValueError, UnicodeError, RecursionError):
            continue

    # 정본/보조 CSV에만 있는 쌍도 포함한다.
    wrong = Path("/workspace/bidguard-shared/ops/court_bid_recommendation")
    for p in sorted(wrong.glob("price_mismatch_*.csv")):
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                k = f"{(r.get('court_code') or '').strip()}|{(r.get('사건번호') or '').strip()}|{norm_item(r.get('물건번호'))}"
                add_price(k, r.get("공고최저가_notifyMinmaePrice1"), r.get("목록최저가_minmaePrice"), r.get("매각기일"))

    paths = sorted(glob.glob(os.path.join(pipe_root, "snapshots", "schedule_*.json")))
    paths += sorted(glob.glob(os.path.join(pipe_root, "snapshots", "s1_progress", "s1_progress_*.json")))
    for p in paths:
        for it in ((read_json(p, {}) or {}).get("items") or {}).values():
            if isinstance(it, dict):
                add_price(key_of(it), it.get("announced_min_price"), it.get("min_price"),
                          it.get("sale_date_iso") or it.get("sale_date"))
    return prices, evidence


def price_regression(old, new, pairs):
    """공고 최저가 -> 다른 목록 최저가로 바뀌었으면 True."""
    a, b = integer(old.get("min_bid")), integer(new.get("min_bid"))
    if not a or not b or a == b:
        return False
    od, nd = norm_date(old.get("auction_date")), norm_date(new.get("auction_date"))
    for pair in pairs or []:
        announced, listed = integer(pair[0]), integer(pair[1])
        if a == announced and b == listed:
            pd = norm_date(pair[2]) if len(pair) > 2 else ""
            # 새 매각 회차에서 새 공고가와 같은 값으로 바뀐 경우는 되돌아감이 아니다.
            if nd and od and nd > od and pd and pd != nd:
                if any(integer(q[0]) == b and len(q) > 2 and norm_date(q[2]) == nd for q in pairs):
                    continue
            return True
    return False


def supported(row, key, evidence):
    for f in ("status", "sale_result"):
        st = row.get(f)
        if st in GUARDED and not matches(evidence, key, st, row.get("auction_date")):
            return False
    return True


def restore_fields(row, previous):
    out = dict(row)
    if previous is None:
        previous = {"status": "미확인"}
    for f in ("status", "sale_result"):
        if previous.get(f) in (None, ""):
            out.pop(f, None)
        else:
            out[f] = previous[f]
    return out


def sanitize_rows(rows, reference, evidence, ledger):
    """근거 없는 취하·취소·기각을 이전 상태로 되돌린다. ledger는 다음 동기화에도 유지된다."""
    out, corrected = [], []
    entries = ledger.setdefault("items", {})
    for row in rows:
        k = row["case_key"]
        bad = []
        for f in ("status", "sale_result"):
            st = row.get(f)
            if st not in GUARDED or matches(evidence, k, st, row.get("auction_date")):
                continue
            ent = entries.get(k)
            prev = reference.get(k)
            if ent and st in ent.get("rejected", []) and (
                    not ent.get("auction_date") or not row.get("auction_date")
                    or norm_date(ent.get("auction_date")) == norm_date(row.get("auction_date"))):
                bad.append(st)
            elif prev is None:
                bad.append(st)
            elif prev.get(f) != st:
                bad.append(st)
        if bad:
            ent = entries.get(k)
            if not ent:
                prev = reference.get(k)
                ent = {
                    "rejected": [],
                    "previous": None if prev is None else {f: prev.get(f) for f in ("status", "sale_result")},
                    "auction_date": row.get("auction_date"),
                }
                entries[k] = ent
            ent["rejected"] = sorted(set(ent.get("rejected") or []) | set(bad))
            corrected.append({"case_key": k, "rejected": sorted(set(bad)),
                              "restored_status": (ent.get("previous") or {}).get("status", "미확인")})
            row = restore_fields(row, ent.get("previous"))
        out.append(row)
    return out, corrected


def load_jsonl(path):
    rows = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rows.append(json.loads(line))
    return rows


def write_jsonl(path, rows):
    tmp = str(path) + ".guard-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    os.replace(tmp, path)
