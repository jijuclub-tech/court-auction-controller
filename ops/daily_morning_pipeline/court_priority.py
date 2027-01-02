#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2027-01-02 한영님 지시: 최신 법원 자료를 우선하고 수정 내역을 기록한다."""
import copy
import datetime
import glob
import io
import json
import os
from pathlib import Path
import re
import sys
import tarfile

import auto_price_guard as pg
from map_guard import integer, norm_date, key_of

KST = datetime.timezone(datetime.timedelta(hours=9))
PIPE = os.path.dirname(os.path.abspath(__file__))
MAP = "/workspace/bidguard-shared/ops/naver_auction_map"
WINS = "/workspace/bidguard-shared/ops/auction_dual_15d/winning_bids"
TRUSTED = {"court_schedule", "court_results"}
PRICES = ("min_bid", "appraisal_value", "winning_bid")


def now():
    return datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")


def timestamp(v):
    s = str(v or "").strip().replace(" KST", "")
    if not s:
        return ""
    try:
        d = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if d.tzinfo is None:
        d = d.replace(tzinfo=KST)
    return d.astimezone(KST).isoformat(timespec="seconds")


def read(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def helpers():
    if MAP not in sys.path:
        sys.path.insert(0, MAP)
    import auction_sources
    import pipeline
    return auction_sources, pipeline


def text(v):
    return re.sub(r"\s+", " ", str(v or "")).strip()


def valid_address(v):
    s = text(v)
    s = re.sub(r"^(소재지|사용본거지)\s*:\s*", "", s)
    return s if re.search(r"\d", s) and len(s.split()) >= 2 else ""


def same_address(a, b):
    _, pl = helpers()
    a, b = text(a), text(b)
    if not a or not b:
        return False
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    x, y = pl.parcel_key(a), pl.parcel_key(b)
    return bool(x and y and x == y)


def exact_text(a, b):
    def n(v):
        s = re.sub(r"^(소재지|사용본거지)\s*:\s*", "", text(v))
        return s.replace(" ", "")
    return n(a) == n(b)


def coords(lat, lng):
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return None
    if 33 <= lat <= 39 and 124 <= lng <= 132:
        return [lat, lng]
    return None


def load_court(run_date, pipe=PIPE, wins=WINS, previous=None):
    """ 실제로 법원에서 받은 날짜별 진행 기록만 읽는다. 이월된 스냅샷은 쓰지 않는다."""
    src, _ = helpers()
    events = []
    for path in sorted(glob.glob(os.path.join(pipe, "snapshots", "s1_progress", "s1_progress_*.json"))):
        m = re.search(r"s1_progress_(\d{4}-\d{2}-\d{2})\.json$", path)
        if not m or m.group(1) > run_date:
            continue
        day = m.group(1)
        doc = read(path)
        dates = doc.get("dates") or {}
        for it in (doc.get("items") or {}).values():
            if not isinstance(it, dict) or not it.get("court_code"):
                continue
            sd = norm_date(it.get("sale_date_iso") or it.get("sale_date"))
            if not sd:
                continue
            t = timestamp(it.get("court_observed_at")) or timestamp((dates.get(sd) or {}).get("completed_at")) or timestamp(doc.get("updated_at")) or timestamp(day + "T00:00:00")
            fields = {}
            announced = integer(it.get("announced_min_price"))
            if announced:
                fields["min_bid"] = announced
            appraisal = integer(it.get("appraisal"))
            if appraisal:
                fields["appraisal_value"] = appraisal
            ad = valid_address(it.get("address"))
            if ad:
                fields["address"] = ad
            c = coords(it.get("lat"), it.get("lon", it.get("lng")))
            if not c and it.get("court_x") and it.get("court_y"):
                converted = src.court_tm_to_wgs84(it["court_x"], it["court_y"])
                c = list(converted) if converted else None
            if c:
                fields["location"] = c
            events.append((t, 0, key_of(it), sd, "court_schedule", path, fields,
                           str(it.get("court_object_no") or ""), it.get("court_addresses") or []))
    if wins:
        for path in sorted(glob.glob(os.path.join(wins, "winning_bids_*.json"))):
            doc = read(path)
            if not isinstance(doc, dict) or doc.get("source_id") != "courtauction.go.kr:selectDspslSchdRsltSrch":
                continue
            t = timestamp(doc.get("observed_at"))
            if not t or t[:10] > run_date:
                continue
            for it in doc.get("payload") or []:
                if not isinstance(it, dict) or not it.get("court_code"):
                    continue
                sd = norm_date(it.get("sale_date"))
                w = integer(it.get("winning_bid_amt"))
                if not sd or not w or it.get("result_type") != "매각":
                    continue
                fields = {"winning_bid": w}
                appraisal = integer(it.get("appraisal_amt"))
                if appraisal:
                    fields["appraisal_value"] = appraisal
                # 매각결과 목록의 min_price는 목록 최저가이므로 공고 최저가로 쓰지 않는다.
                events.append((t, 1, key_of(it), sd, "court_results", path, fields, "", []))
    events.sort(key=lambda e: (e[0], e[1]))

    out = copy.deepcopy(previous or {})
    for t, _, k, sd, source, path, fields, obj, addresses in events:
        old = out.get(k)
        if old and sd < old["auction_date"]:
            continue
        if not old or sd > old["auction_date"]:
            carried = {}
            if old:
                for f in ("address", "location"):
                    if f in old["fields"]:
                        carried[f] = old["fields"][f]
            rec = {"auction_date": sd, "fields": carried,
                   "address_history": list(old.get("address_history", [])) if old else [],
                   "court_address_changed": bool(old and old.get("court_address_changed")),
                   "address_managed": bool(old and old.get("address_managed")),
                   "auction_date_evidence": {"source": source, "observed_at": t, "file": path}}
            out[k] = rec
        rec = out[k]
        if "address" in fields:
            ad = fields["address"]
            prev_ad = (rec["fields"].get("address") or {}).get("value")
            if prev_ad and not exact_text(prev_ad, ad):
                rec["court_address_changed"] = True
                if not same_address(prev_ad, ad):
                    rec["fields"].pop("location", None)
            if ad not in rec["address_history"]:
                rec["address_history"].append(ad)
            if obj == "1":
                rec["representative"] = True
            elif obj:
                rec["representative"] = False
        for f, v in fields.items():
            prev = rec["fields"].get(f)
            if prev and prev["observed_at"] > t:
                continue
            rec["fields"][f] = {"value": v, "source": source, "observed_at": t, "file": path}
        dt = rec.get("auction_date_evidence") or {}
        if not dt or dt.get("observed_at", "") <= t:
            rec["auction_date_evidence"] = {"source": source, "observed_at": t, "file": path}
    return out


def write_bundle(path, content, infos):
    content = dict(content)
    manifest = {n: pg.digest(b) for n, b in content.items()}
    tmp = str(path) + ".court"
    with tarfile.open(tmp, "w:gz") as t:
        for n, data in content.items():
            info = copy.copy(infos[n])
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        data = json.dumps(manifest, ensure_ascii=False).encode()
        info = tarfile.TarInfo("bundle_manifest.json")
        info.size = len(data)
        info.mode = 0o644
        t.addfile(info, io.BytesIO(data))
    os.replace(tmp, path)


def set_rows(path, content, infos, rows):
    content = dict(content)
    lines = []
    for line in content[pg.NAME].splitlines(keepends=True):
        if line.strip():
            old = json.loads(line)
            new = rows[old["case_key"]]
            if old != new:
                line = (json.dumps(new, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
        lines.append(line)
    content[pg.NAME] = b"".join(lines)
    write_bundle(path, content, infos)


def put(r, f, v):
    if v is None:
        r.pop(f, None)
    else:
        r[f] = v


def apply_rows(rows, court, previous=None, previous_prices=None):
    """rows를 직접 수정한다. 법원 근거가 있는 값은 최신 법원 값으로 맞춘다."""
    src, pl = helpers()
    previous = previous or {}
    previous_prices = previous_prices or {}
    t = now()
    changes, held = [], []
    court = copy.deepcopy(court)

    parcels = {}
    for k, r in rows.items():
        c = coords(r.get("lat"), r.get("lng"))
        if c and r.get("coord_precision") == "exact":
            pk = pl.parcel_key(r.get("address_norm") or r.get("address_raw"))
            if pk:
                parcels.setdefault(pk, set()).add(tuple(c))
    for k, rec in court.items():
        f = rec["fields"]
        if "address" in f and f.get("location", {}).get("source") == "court_schedule":
            lc, ad = f["location"], f["address"]
            if lc["observed_at"] >= ad["observed_at"] or same_address(ad["value"], (rows.get(k) or {}).get("address_raw")):
                pk = pl.parcel_key(ad["value"])
                if pk and lc["observed_at"] == ad["observed_at"]:
                    parcels.setdefault(pk, set()).add(tuple(lc["value"]))

    evidence = {}
    for k, r in rows.items():
        rec = court.get(k)
        prev = previous.get(k)
        rd = norm_date(r.get("auction_date"))

        def change(f, v, e, action="updated"):
            old = r.get(f)
            if f in PRICES:
                if integer(old) == integer(v):
                    return
            elif old == v:
                return
            put(r, f, v)
            entry = {"case_key": k, "field": f, "old": old, "new": v,
                     "source": e.get("source"), "source_file": e.get("file"),
                     "source_observed_at": e.get("observed_at"), "time": t, "action": action}
            (changes if action == "updated" else held).append(entry)

        if rec and rd and rd > rec["auction_date"]:
            # 전송 자료의 매각기일이 저장된 법원 근거보다 뒤라면, 그 날짜의 이전 회차 값을 붙이지 않는다.
            rec_use = None
        else:
            rec_use = rec

        used = {}
        if rec_use:
            sd = rec_use["auction_date"]
            f = rec_use["fields"]
            if rd != sd:
                change("auction_date", sd, rec_use["auction_date_evidence"])
                for x in ("winning_bid", "winning_date", "sale_result"):
                    if r.get(x) not in (None, ""):
                        change(x, None, rec_use["auction_date_evidence"])
                if r.get("status") in ("낙찰", "유찰"):
                    change("status", "진행", rec_use["auction_date_evidence"])
            used["auction_date"] = {"value": sd, **rec_use["auction_date_evidence"]}
            for name in PRICES:
                e = f.get(name)
                if e and e.get("source") in TRUSTED:
                    change(name, e["value"], e)
                    used[name] = dict(e)
            if "winning_bid" in used:
                e = f["winning_bid"]
                if not r.get("winning_date"):
                    change("winning_date", sd, e)
                if r.get("status") != "낙찰" and r.get("status") not in ("취소", "취하", "기각"):
                    change("status", "낙찰", e)
                    if r.get("sale_result") not in (None, "", "낙찰", "매각"):
                        change("sale_result", "낙찰", e)

            e = f.get("address")
            if e and e.get("source") in TRUSTED:
                ad = pl.scrub_pii(e["value"])
                current = r.get("address_norm") or r.get("address_raw") or ""
                baseline = (prev.get("address_norm") or prev.get("address_raw") or "") if prev else ""
                history = rec_use.get("address_history") or []
                appraisal = f.get("appraisal_value", {}).get("value")
                prior_appraisal = integer((prev or r).get("appraisal_value"))
                appraisal_changed = any(c["case_key"] == k and c["field"] == "appraisal_value" for c in changes[-12:])
                changed_by_other = bool(prev and baseline and not same_address(baseline, current))
                managed = bool(rec_use.get("address_managed"))
                should = (
                    not current
                    or managed
                    or rec_use.get("court_address_changed")
                    or rec_use.get("representative")
                    or changed_by_other
                    or (appraisal_changed and not same_address(current, ad))
                    or (prev and appraisal and integer(prev.get("appraisal_value"))
                        and appraisal != integer(prev.get("appraisal_value")))
                )
                if str(r.get("is_real_estate")).lower() == "false" and current:
                    # 차량 등의 보관장소 표기는 법원 대표 주소가 실제로 바뀐 경우에만 바꾼다.
                    should = bool(managed or rec_use.get("court_address_changed") or changed_by_other)

                if same_address(current, ad):
                    # 같은 지번은 표기만 다른 경우가 많다. 법원 주소 자체가 바뀌었거나 관리 중인 주소만 맞춘다.
                    if managed or rec_use.get("court_address_changed"):
                        norm = src.normalize_address(ad)
                        if not same_address(current, ad) or not exact_text(r.get("address_raw") or current, ad):
                            if managed:
                                change("address_raw", ad, e)
                                change("address_norm", norm, e)
                        used["address"] = {"value": r.get("address_norm") or ad, **{x: e[x] for x in ("source", "observed_at", "file")}}
                elif should or (history and changed_by_other):
                    rec_use["address_managed"] = True
                    change("address_raw", ad, e)
                    change("address_norm", src.normalize_address(ad), e)
                    used["address"] = {"value": r.get("address_norm") or ad, **{x: e[x] for x in ("source", "observed_at", "file")}}
                    loc = f.get("location")
                    c = loc["value"] if loc and loc.get("observed_at", "") >= e.get("observed_at", "") else None
                    precision = "exact"
                    if not c:
                        found = parcels.get(pl.parcel_key(ad) or "", set())
                        if len(found) == 1:
                            c = list(next(iter(found)))
                            precision = "same_parcel"
                    location_e = loc if loc and c == loc.get("value") else {
                        "source": "court_schedule", "file": e.get("file"), "observed_at": e.get("observed_at")}
                    change("lat", c[0] if c else None, location_e)
                    change("lng", c[1] if c else None, location_e)
                    change("coord_precision", precision if c else "pending", location_e)

                if rec_use.get("address_managed"):
                    norm = src.normalize_address(ad)
                    change("address_raw", ad, e)
                    change("address_norm", norm, e)
                    used["address"] = {"value": norm, **{x: e[x] for x in ("source", "observed_at", "file")}}
                    loc = f.get("location")
                    if loc and loc.get("observed_at", "") >= e.get("observed_at", ""):
                        c, precision, le = loc["value"], "exact", loc
                    else:
                        found = parcels.get(pl.parcel_key(ad) or "", set())
                        c = list(next(iter(found))) if len(found) == 1 else None
                        precision = "same_parcel" if c else "pending"
                        le = e
                    change("lat", c[0] if c else None, le)
                    change("lng", c[1] if c else None, le)
                    change("coord_precision", precision, le)
                    used["location"] = {"value": c, "precision": precision, "source": le["source"],
                                        "observed_at": le.get("observed_at"), "file": le.get("file")}
                elif f.get("location") and same_address(r.get("address_norm") or r.get("address_raw"), ad):
                    loc = f["location"]
                    if loc.get("observed_at", "") >= e.get("observed_at", ""):
                        c = loc["value"]
                        change("lat", c[0], loc)
                        change("lng", c[1], loc)
                        change("coord_precision", "exact", loc)
                        used["location"] = {"value": c, "precision": "exact", "source": loc["source"],
                                            "observed_at": loc["observed_at"], "file": loc.get("file")}

        # 법원 근거가 없는 기존 값은 다른 출처가 바꾸지 못하게 한다.
        if prev:
            pd = norm_date(prev.get("auction_date"))
            nd = norm_date(r.get("auction_date"))
            he = {"source": "previous_map", "file": None, "observed_at": None}
            if not rec_use and pd and nd and pd != nd:
                change("auction_date", prev.get("auction_date"), he, "held")
                for name in ("min_bid", "appraisal_value", "winning_bid", "winning_date", "sale_result", "status"):
                    change(name, prev.get(name), he, "held")
            nd = norm_date(r.get("auction_date"))
            for name in PRICES:
                if name in used:
                    continue
                oldv = integer(prev.get(name))
                newv = integer(r.get(name))
                if oldv and oldv != newv:
                    # 법원이 확인한 새 회차에서 낙찰가를 비우는 것은 정상이다.
                    if rec_use and nd > pd and name == "winning_bid":
                        continue
                    # 새 공고 회차의 최저가는 기존 공고 최저가 검사가 확인한다.
                    if name == "min_bid":
                        continue
                    change(name, prev.get(name), he, "held")
            if "address" not in used:
                before = prev.get("address_norm") or prev.get("address_raw")
                after = r.get("address_norm") or r.get("address_raw")
                if before and after and not same_address(before, after):
                    for name in ("address_raw", "address_norm", "lat", "lng", "coord_precision"):
                        change(name, prev.get(name), he, "held")
            if "location" not in used and same_address(
                    r.get("address_norm") or r.get("address_raw"),
                    prev.get("address_norm") or prev.get("address_raw")):
                pc, nc = coords(prev.get("lat"), prev.get("lng")), coords(r.get("lat"), r.get("lng"))
                if pc and nc and pc != nc:
                    for name in ("lat", "lng", "coord_precision"):
                        change(name, prev.get(name), he, "held")
        elif not rec_use and k in previous_prices:
            pass

        if used:
            evidence[k] = {"auction_date": rec_use["auction_date"], "fields": used}
            r["court_priority"] = compact_evidence(evidence[k])
        else:
            r.pop("court_priority", None)
    return changes, held, evidence, court


def compact_evidence(e):
    return {"auction_date": e["auction_date"],
            "fields": {f: {"value": v["value"], "source": v["source"],
                           **({"precision": v["precision"]} if "precision" in v else {})}
                       for f, v in e["fields"].items()}}


def adjusted_ledger(ledger, prices, announced, rows, evidence):
    """검사용 기준에서 법원으로 확인된 최신 공고가만 활성화한다. 전체 이력은 호출자가 보존한다."""
    ledger = copy.deepcopy(ledger)
    prices = copy.deepcopy(prices)
    announced = copy.deepcopy(announced)
    lp = ledger.setdefault("price_pairs", {})
    la = ledger.setdefault("announced_prices", {})
    for k, e in evidence.items():
        f = e["fields"]
        if "min_bid" not in f:
            continue
        sd = norm_date(e["auction_date"])
        value = integer(f["min_bid"]["value"])
        for mapping in (lp, prices):
            kept = []
            for p in mapping.get(k, []) or []:
                pd = norm_date(p[2]) if len(p) > 2 else ""
                if pd and pd != sd:
                    kept.append(p)
                    continue
                # 같은 회차의 과거 공고가가 현재 공고가 자체를 되돌림으로 판정하지 않게 한다.
                if integer(p[1]) != value:
                    kept.append([value, p[1], p[2] if len(p) > 2 else sd])
            unique = []
            for p in kept:
                if p not in unique:
                    unique.append(p)
            if k in mapping:
                mapping[k] = unique
        for mapping in (la, announced):
            kept = [p for p in mapping.get(k, []) or [] if len(p) > 1 and norm_date(p[1]) != sd]
            kept.append([value, sd])
            mapping[k] = kept
        base = ledger["items"].get(k)
        if base is not None:
            ledger["items"][k] = [value, sd]
    return ledger, prices, announced


def hold_conflict(r, base, prev):
    """법원 근거가 없는 최저가 충돌은 해당 물건만 이전 값으로 보류한다."""
    entries = []
    t = now()
    old = r.get("min_bid")
    if prev is not None:
        target = prev
    elif base is not None:
        target = {"min_bid": base[0], "auction_date": base[1]}
    else:
        return None
    for f in ("min_bid", "auction_date"):
        if f in ("auction_date",) and norm_date(r.get(f)) == norm_date(target.get(f)):
            continue
        if r.get(f) != target.get(f):
            entries.append({"case_key": r["case_key"], "field": f, "old": r.get(f), "new": target.get(f),
                            "source": "previous_map", "source_file": None, "source_observed_at": None,
                            "time": t, "action": "held"})
            put(r, f, target.get(f))
    return entries


def prepare(bundle, ledger_path, prices, announced, display, report_path, run_date,
            previous_bundle=None, pipe=PIPE, wins=WINS):
    ledger = pg.load_ledger(ledger_path)
    _, content, infos, _, rows = pg.read_bundle(bundle)
    previous = {}
    if previous_bundle and os.path.exists(previous_bundle):
        previous = pg.read_bundle(previous_bundle)[4]
    court = load_court(run_date, pipe=pipe, wins=wins, previous=ledger.get("court_priority"))
    changes, held, evidence, court = apply_rows(rows, court, previous=previous, previous_prices=ledger["items"])
    set_rows(bundle, content, infos, rows)

    display = copy.deepcopy(display)
    shown = (display or {}).get("items") if isinstance(display, dict) else None
    if isinstance(shown, dict):
        for k, item in shown.items():
            e = (evidence.get(k) or {}).get("fields", {}).get("min_bid")
            if e and isinstance(item, dict) and "confirmed_min_bid" in item:
                item["confirmed_min_bid"] = e["value"]


    import tempfile
    original = pg.load_ledger(ledger_path)
    suppressed = set()
    with tempfile.TemporaryDirectory(prefix="court_priority_") as tempdir:
        temp_ledger = Path(tempdir) / "ledger.json.gz"
        for attempt in range(3):
            _, content, infos, _, rows = pg.read_bundle(bundle)
            test_ledger, test_prices, test_announced = adjusted_ledger(original, prices, announced, rows, evidence)
            for k in suppressed:
                for mapping in (test_ledger.setdefault("price_pairs", {}), test_ledger.setdefault("announced_prices", {}),
                                test_prices, test_announced):
                    mapping.pop(k, None)
            pg.save_ledger(temp_ledger, test_ledger)
            try:
                manifest, used_pairs, used_ann, new_ledger, result = pg.prepare(
                    bundle, temp_ledger, test_prices, test_announced, display, report_path)
                break
            except pg.PriceGuardError:
                report = read(report_path) if os.path.exists(report_path) else {}
                bad = list(report.get("conflicts") or []) + list(report.get("remaining") or [])
                keys = sorted({x["case_key"] for x in bad})
                if not keys or attempt == 2:
                    raise
                if any("min_bid" in (evidence.get(k) or {}).get("fields", {}) for k in keys):
                    raise
                for k in keys:
                    entries = hold_conflict(rows[k], original["items"].get(k), previous.get(k))
                    if entries is None:
                        held.append({"case_key": k, "field": "min_bid", "old": rows[k].get("min_bid"),
                                     "new": rows[k].get("min_bid"), "source": "unverified", "source_file": None,
                                     "source_observed_at": None, "time": now(), "action": "held"})
                    else:
                        held.extend(entries)
                    suppressed.add(k)
                set_rows(bundle, content, infos, rows)

    # 과거 공고가 이력은 지우지 않는다.
    full_pairs = pg.merge_maps(original.get("price_pairs"), prices)
    full_ann = pg.merge_maps(original.get("announced_prices"), announced)
    new_ledger["price_pairs"] = full_pairs
    new_ledger["announced_prices"] = full_ann
    new_ledger["court_priority"] = court

    _, _, _, _, final_rows = pg.read_bundle(bundle)
    for k, e in evidence.items():
        r = final_rows[k]
        for f, v in e["fields"].items():
            if f in PRICES:
                ok = integer(r.get(f)) == integer(v["value"])
            elif f == "auction_date":
                ok = norm_date(r.get(f)) == norm_date(v["value"])
            elif f == "address":
                ok = exact_text(r.get("address_norm") or r.get("address_raw"), v["value"])
            elif f == "location":
                ok = coords(r.get("lat"), r.get("lng")) == v["value"]
            else:
                ok = True
            if not ok:
                raise pg.PriceGuardError(f"최신 법원 자료 재확인 실패: {k} {f}")

    t = now()
    baseline_changes = []
    for k, prev in previous.items():
        r = final_rows.get(k)
        if r is None:
            continue
        fields = (evidence.get(k) or {}).get("fields") or {}
        for f in ("min_bid", "appraisal_value", "winning_bid", "auction_date", "address", "location"):
            if f == "address":
                a = prev.get("address_norm") or prev.get("address_raw")
                b = r.get("address_norm") or r.get("address_raw")
                equal = exact_text(a, b)
            elif f == "location":
                a, b = coords(prev.get("lat"), prev.get("lng")), coords(r.get("lat"), r.get("lng"))
                equal = a == b
            elif f == "auction_date":
                a, b = prev.get(f), r.get(f)
                equal = norm_date(a) == norm_date(b)
            else:
                a, b = integer(prev.get(f)), integer(r.get(f))
                equal = a == b
            if not equal:
                ev = fields.get(f) or {}
                baseline_changes.append({"case_key": k, "field": f, "old": a, "new": b,
                                         "source": ev.get("source", "other_or_previous"),
                                         "source_file": ev.get("file"), "source_observed_at": ev.get("observed_at"),
                                         "time": t, "action": "changed_since_previous_bundle"})

    def summary(entries):
        counts = {}
        for x in entries:
            counts[x["field"]] = counts.get(x["field"], 0) + 1
        return {"items": len({x["case_key"] for x in entries}), "fields": counts}

    price_changes = [x for x in baseline_changes if x["field"] in PRICES]
    result["court_priority"] = {
        "format": 1,
        "rule": "latest_court_first",
        "updated_items": len({x["case_key"] for x in baseline_changes}),
        "price_updated_items": len({x["case_key"] for x in price_changes}),
        "price_updated_from_court": len({x["case_key"] for x in price_changes if x["source"] in TRUSTED}),
        "held_items": len({x["case_key"] for x in held}),
        "since_previous_bundle": summary(baseline_changes),
        "corrections_to_input": summary(changes),
        "held_fields": summary(held)["fields"],
        "sources": {s: len({x["case_key"] for x in baseline_changes if x["source"] == s})
                    for s in sorted({x["source"] for x in baseline_changes})},
        "log": os.path.join(pipe, "snapshots", "map_guard", "court_priority_changes.jsonl"),
    }
    result["court_changes"] = changes
    result["court_changes_since_previous"] = baseline_changes
    result["held"] = held
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    return manifest, full_pairs, full_ann, new_ledger, result, display, evidence, sorted(suppressed)


def append_log(path, result, run_date):
    lines = []
    for group in ("court_changes", "court_changes_since_previous", "held"):
        for x in result.get(group) or []:
            lines.append(json.dumps({"run_date": run_date, "log_type": group, **x},
                                    ensure_ascii=False, separators=(",", ":")) + chr(10))
    if lines:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.writelines(lines)
