#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""법원 일정 목록에서 빠진 물건: 확정 근거가 없으면 「낙찰/취소 확인 중」으로 표시한다 (2027-01-01).
법원 요청 없음. 목록에서 빠진 사실만으로 취소·취하로 판정하지 않는다. 가격과 물건 수는 바꾸지 않는다."""
import contextlib
import fcntl
import glob
import hashlib
import json
import os
import re

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
START = "2027-01-01"
PENDING = "낙찰/취소 확인 중"
INITIAL_RAW = "/workspace/bidguard-shared/ops/top100_pipeline_20270101/court_dropped/raw"
S2_DIR = "/workspace/bidguard-shared/ops/auction_dual_15d/winning_bids"
KNOWN = {"낙찰", "유찰", "취소", "취하", "변경", "정지", "기각"}


def day(v):
    d = re.sub(r"\D", "", str(v or ""))[:8]
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else ""


def item(v):
    try:
        return str(int(str(v).strip()))
    except (TypeError, ValueError):
        return str(v or "1")


def key(court, case, no):
    return f"{court}|{case}|{item(no)}"


def read(p, default=None):
    try:
        with open(p, encoding="utf-8-sig") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, p)


def ledger_path(pipe=PIPE_ROOT):
    return os.path.join(pipe, "snapshots", "map_guard", "dropped_schedule_status.json")


@contextlib.contextmanager
def locked(pipe=PIPE_ROOT):
    p = ledger_path(pipe)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p + ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        ledger = read(p, None) or {"format": 1, "items": {}, "processed": []}
        before = json.dumps(ledger, ensure_ascii=False, sort_keys=True)
        yield ledger
        if json.dumps(ledger, ensure_ascii=False, sort_keys=True) != before:
            write(p, ledger)


def classify(value):
    v = re.sub(r"<[^>]+>", " ", str(value or "")).strip()
    v = re.sub(r"\s+", " ", v)
    if not v:
        return None
    if re.fullmatch(r"(매각|낙찰)(\s*\(?[\d,]+\s*원?\)?)?", v):
        return "낙찰"
    if v in ("변경", "기일변경", "변경결정", "연기", "기일연기", "매각기일변경"):
        return "변경"
    if v == "유찰":
        return "유찰"
    return {"취하": "취하", "경매취하": "취하", "경매 취하": "취하", "경매신청취하": "취하",
            "경매신청 취하": "취하", "취소": "취소", "경매취소": "취소", "경매 취소": "취소",
            "경매절차취소": "취소", "기각": "기각", "정지": "정지", "중지": "정지",
            "집행정지": "정지", "경매중지": "정지"}.get(v)


def _record(ledger, diff):
    run_date = str((diff or {}).get("run_date") or "")
    if run_date < START or diff.get("dry_run"):
        return
    removed = diff.get("removed") or []
    observed = str(diff.get("observed_at") or run_date)
    sig = hashlib.sha256(json.dumps([run_date, observed, removed], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if sig in ledger["processed"]:
        return
    ledger["processed"].append(sig)
    complete = (diff.get("coverage") or {}).get("complete_dates")
    for r in removed:
        if not r.get("court_code") or not r.get("case_no") or r.get("item_no") in (None, ""):
            continue
        sd = day(r.get("prev_sale_date"))
        if not sd or sd < run_date:
            continue
        if complete is not None and sd not in complete:
            continue
        parts = str(r.get("item_key") or "").split("|")
        k = key(r["court_code"], r["case_no"], r["item_no"])
        old = ledger["items"].get(k)
        if old and old.get("dropped_at", "") > observed:
            continue
        ledger["items"][k] = {
            "court_code": r["court_code"], "case_no": r["case_no"], "item_no": item(r["item_no"]),
            "sa_no": parts[1] if len(parts) == 3 else "",
            "sale_date": sd, "drop_date": run_date, "dropped_at": observed,
            "active": True, "status": PENDING, "confirmed": False,
        }


def record_diff(diff, pipe=PIPE_ROOT):
    if str((diff or {}).get("run_date") or "") < START or not diff.get("removed"):
        return
    with locked(pipe) as ledger:
        _record(ledger, diff)


def hearing_result(entry, hearings):
    """같은 물건번호·같은 매각기일의 법원 기일 결과만 사용한다."""
    found = []
    details = []
    for h in hearings or []:
        no = h.get("item_no", h.get("dspslGdsSeq"))
        if no in (None, "") or item(no) != entry["item_no"]:
            continue
        when = day(h.get("when", h.get("dxdyTime")))
        kind = h.get("kind", h.get("auctnDxdyKndNm"))
        if kind == "매각기일" and when == entry["sale_date"]:
            raw = str(h.get("result", h.get("dxdyRslt")) or "").strip()
            st = classify(raw)
            details.append(f"{when} {kind} {raw or '(결과 없음)'}")
            if st:
                found.append((st, raw))
        elif kind == "매각기일" and when and when > entry["sale_date"]:
            details.append(f"이후 매각기일 {when}")
    statuses = {s for s, _ in found}
    if len(statuses) == 1:
        return found[0][0], found[0][1], "; ".join(details)
    return None, None, "; ".join(details)


def _confirm(entry, status, value, source, observed, path, field="dxdyRslt"):
    v = str(value or "").strip()
    if status in ("취하", "취소", "기각"):
        v = re.sub(r"<[^>]+>", " ", v).strip()
    entry.update(status=status, confirmed=True, evidence={
        "status": status, "sale_date": entry["sale_date"], "field": field,
        "value": v, "source": source, "observed_at": observed, "path": path})


def refresh(run_date, pipe=PIPE_ROOT):
    """저장된 차이와 저장된 법원 자료만으로 대장 갱신."""
    with locked(pipe) as ledger:
        for p in sorted(glob.glob(os.path.join(pipe, "diffs", "schedule_diff_*.json"))):
            d = os.path.basename(p)[len("schedule_diff_"):-5]
            if START <= d <= run_date:
                _record(ledger, read(p, {}) or {})

        snaps = sorted(p for p in glob.glob(os.path.join(pipe, "snapshots", "schedule_*.json"))
                       if os.path.basename(p)[9:-5] <= run_date)
        if snaps:
            snap = read(snaps[-1], {}) or {}
            if not snap.get("dry_run"):
                its = snap.get("items") or {}
                vals = its.values() if isinstance(its, dict) else its
                present = {key(x.get("court_code"), x.get("case_no"), x.get("item_no")): x
                           for x in vals if isinstance(x, dict)}
                obs = str(snap.get("observed_at") or "")
                complete = set((snap.get("coverage") or {}).get("complete_dates") or [])
                for k, e in ledger["items"].items():
                    if e.get("active") and k in present and obs > e.get("dropped_at", ""):
                        x = present[k]
                        sd = day(x.get("sale_date_iso") or x.get("sale_date"))
                        if sd in complete:
                            e.update(active=False, returned_at=obs, previous_status=e.get("status"))

        pending = {k: e for k, e in ledger["items"].items() if e.get("active") and not e.get("confirmed")}
        if not pending:
            return ledger

        observations = []
        docs_path = os.path.join(pipe, "snapshots", "docs_state.json")
        docs = read(docs_path, {}) or {}
        for k, e in pending.items():
            doc = docs.get(f"{e['court_code']}|{e['sa_no']}") if isinstance(docs, dict) else None
            if isinstance(doc, dict):
                observations.append((str(doc.get("updated_at") or ""), k, doc.get("dxdy") or [], docs_path))

        folders = [os.path.join(pipe, "snapshots", "map_guard", "dropped_hearings")]
        if os.path.abspath(pipe) == os.path.abspath(PIPE_ROOT):
            folders.append(INITIAL_RAW)
        for folder in folders:
            for p in sorted(glob.glob(os.path.join(folder, "*_dxdy.json"))):
                doc = read(p, {}) or {}
                name = os.path.basename(p)[:-10]
                if "_" not in name:
                    continue
                court, case = name.split("_", 1)
                data = (doc.get("response") or {}).get("data") or {}
                hs = data.get("dlt_dxdyDtsLst") or []
                for k, e in pending.items():
                    if e["court_code"] == court and e["case_no"] == case:
                        observations.append((str(doc.get("observed_at") or ""), k, hs, p))

        # 같은 사건이라도 다른 물건번호의 결과가 섞이지 않도록 위에서 물건별로 판정한다.
        index = collections_index(observations)
        for k, e in pending.items():
            for obs, hs, p in sorted(index.get(k, []), key=lambda x: x[0]):
                if day(obs) < e["drop_date"]:
                    continue
                st, raw, note = hearing_result(e, hs)
                e["last_note"] = note or ("법원 기일내역 없음" if not hs else "해당 물건·매각기일의 기일내역 없음")
                e["last_path"] = p
                if st:
                    _confirm(e, st, raw, "court_hearing", obs, p)
                    break

        if os.path.abspath(pipe) == os.path.abspath(PIPE_ROOT):
            for d in sorted({e["sale_date"] for e in pending.values() if not e.get("confirmed")}):
                p = os.path.join(S2_DIR, f"winning_bids_{d}.json")
                doc = read(p, {}) or {}
                obs = str(doc.get("observed_at") or "")
                for r in doc.get("payload") or []:
                    k = key(r.get("court_code"), r.get("case_no"), r.get("item_no"))
                    e = pending.get(k)
                    if not e or e.get("confirmed") or day(r.get("sale_date")) != e["sale_date"]:
                        continue
                    if day(obs) < e["drop_date"]:
                        continue
                    st = classify(r.get("result_type"))
                    if st in ("낙찰", "유찰", "변경", "정지"):
                        _confirm(e, st, r.get("result_type"), "court_raw", obs, p, "result_status_name")
        return ledger


def collections_index(observations):
    out = {}
    for obs, k, hs, p in observations:
        out.setdefault(k, []).append((obs, hs, p))
    return out


def add_evidence(evidence, pipe=PIPE_ROOT):
    ledger = read(ledger_path(pipe), {}) or {}
    for k, e in (ledger.get("items") or {}).items():
        ev = e.get("evidence")
        if e.get("active") and e.get("confirmed") and isinstance(ev, dict):
            lst = evidence.setdefault(k, [])
            if ev not in lst:
                lst.append(ev)
    return evidence


def overlay(rows, ledger, extra_evidence=None):
    """상태만 변경한다. 기존 확정 결과와 새 회차는 덮어쓰지 않는다."""
    out, changed = [], 0
    entries = (ledger or {}).get("items") or {}
    for row in rows:
        e = entries.get(row.get("case_key"))
        if not e:
            out.append(row)
            continue
        new = row
        cur = row.get("status") or ""
        marker = row.get("schedule_dropped_status")
        if not e.get("active"):
            if marker:
                new = dict(row)
                new.pop("schedule_dropped_status", None)
                if cur == marker:
                    new["status"] = "진행"
        else:
            rd = day(row.get("auction_date"))
            if rd and rd > e["sale_date"]:
                if marker:
                    new = dict(row)
                    new.pop("schedule_dropped_status", None)
                    if new.get("status") == PENDING:
                        new["status"] = "진행"
            else:
                target = e.get("status") or PENDING
                if not e.get("confirmed") and extra_evidence:
                    for ev in extra_evidence.get(row["case_key"], []) or []:
                        if (ev.get("source") in ("court_schedule", "court_hearing", "court_raw")
                                and day(ev.get("sale_date")) == e["sale_date"]
                                and ev.get("status") in KNOWN):
                            # 이전 자료에 남은 같은 기일의 근거일 수 있으므로 스냅샷의 현재 직접값은 별도 검증된 것만 사용
                            if ev.get("source") == "court_schedule":
                                target = ev["status"]
                                break
                owned = bool(marker and cur == marker)
                replaceable = cur in ("", "진행", "예정", "미확인", PENDING) or owned
                sr = row.get("sale_result") or ""
                if replaceable and not (sr in KNOWN and target == PENDING):
                    new = dict(row)
                    new["status"] = target
                    new["schedule_dropped_status"] = target
        if new != row or (("schedule_dropped_status" in new) != ("schedule_dropped_status" in row)):
            changed += 1
        out.append(new)
    return out, changed


def apply(run_date, rows, evidence=None, pipe=PIPE_ROOT):
    ledger = refresh(run_date, pipe)
    # 현재 지도에 이미 확정된 결과가 있으면 그 결과를 유지한다.
    if evidence is not None:
        add_evidence(evidence, pipe)
    return overlay(rows, ledger)
