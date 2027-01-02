#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""지도 전송 묶음의 공고 최저가 자동 보정과 반영 전 검사. 법원 요청 없음."""
import copy
import datetime
import gzip
import hashlib
import io
import json
import os
import tarfile
from pathlib import Path, PurePosixPath

from map_guard import integer, norm_date

NAME = "incoming/auction_collected.jsonl"
KST = datetime.timezone(datetime.timedelta(hours=9))


class PriceGuardError(RuntimeError):
    pass


def digest(b):
    return hashlib.sha256(b).hexdigest()


def merge_maps(*maps):
    out = {}
    for m in maps:
        for k, vals in (m or {}).items():
            dst = out.setdefault(k, [])
            for v in vals or []:
                if v not in dst:
                    dst.append(v)
    return out


def round_prices(day, pairs, announced=None):
    """해당 매각기일에 법원이 공고한 최저가와 그 기일의 공고/목록 쌍."""
    if not day:
        return set(), []
    current = [p for p in (pairs or []) if len(p) > 2 and norm_date(p[2]) == day]
    values = {integer(p[0]) for p in current if integer(p[0])}
    for p in announced or []:
        if len(p) > 1 and norm_date(p[1]) == day and integer(p[0]):
            values.add(integer(p[0]))
    return values, current


def is_regression(old, new, pairs, announced=None):
    if old is None:
        return False
    a, b = integer(old.get("min_bid")), integer(new.get("min_bid"))
    if not a or a == b:
        return False
    od, nd = norm_date(old.get("auction_date")), norm_date(new.get("auction_date"))
    current, current_pairs = round_prices(nd, pairs, announced)
    # 유찰·재공고로 매각기일이 뒤로 바뀌고, 새 기일의 실제 공고 최저가가 하나로 확인됨.
    if od and nd and nd > od and b and current == {b}:
        return False
    old_announced, old_pairs = round_prices(od, pairs, announced)
    # 같은 기일에서 목록값이 아닌 새 공고값이 법원 재확인으로 확정된 경우.
    confirmed = integer(new.get("_confirmed_min_bid"))
    if od and od == nd and b and confirmed == b and b in current:
        return False
    if not b:
        return a in old_announced or any(integer(p[0]) == a for p in pairs or [])
    if od == nd and a in old_announced:
        if any(integer(p[1]) == b for p in current_pairs):
            return True
    if od and nd and nd > od:
        # 새 회차에서 새 회차의 목록 최저가가 들어온 경우.
        if current and any(integer(p[1]) == b for p in current_pairs):
            return True
    for p in pairs or []:
        if a == integer(p[0]) and b == integer(p[1]):
            pd = norm_date(p[2]) if len(p) > 2 else ""
            if nd and od and nd > od and pd and pd != nd:
                if any(integer(q[0]) == b and len(q) > 2 and norm_date(q[2]) == nd for q in pairs or []):
                    continue
            return True
    return False


def read_bundle(path):
    raw = Path(path).read_bytes()
    content, infos = {}, {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as t:
        for m in t.getmembers():
            p = PurePosixPath(m.name)
            if not m.isfile() or p.is_absolute() or ".." in p.parts or m.name in content:
                raise PriceGuardError(f"허용되지 않는 묶음 파일: {m.name}")
            content[m.name] = t.extractfile(m).read()
            infos[m.name] = copy.copy(m)
    if "bundle_manifest.json" not in content or NAME not in content:
        raise PriceGuardError("묶음에 필수 파일 없음")
    manifest = json.loads(content.pop("bundle_manifest.json"))
    infos.pop("bundle_manifest.json")
    if set(manifest) != set(content):
        raise PriceGuardError("묶음 파일 목록 불일치")
    for n, b in content.items():
        if digest(b) != manifest[n]:
            raise PriceGuardError(f"내부 SHA-256 불일치: {n}")
    rows = {}
    for line in content[NAME].splitlines():
        if line.strip():
            r = json.loads(line)
            k = r["case_key"]
            if k in rows:
                raise PriceGuardError(f"중복 물건: {k}")
            rows[k] = r
    return raw, content, infos, manifest, rows


def load_ledger(path):
    if not os.path.exists(path):
        raise PriceGuardError(f"공고 최저가 기준 기록 없음: {path}")
    with gzip.open(path, "rt", encoding="utf-8") as f:
        d = json.load(f)
    if d.get("format") != 1 or not isinstance(d.get("items"), dict) or not d["items"]:
        raise PriceGuardError("공고 최저가 기준 기록 형식 오류")
    return d


def save_ledger(path, d):
    path = str(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=3) as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def compact(rows):
    return {k: [r.get("min_bid"), r.get("auction_date")] for k, r in rows.items()}


def expand(items):
    return {k: {"min_bid": v[0], "auction_date": v[1]} for k, v in items.items()}


def now():
    return datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S KST")


def seed_ledger(bundle, path):
    raw, _, _, _, rows = read_bundle(bundle)
    d = {"format": 1, "updated_at": now(), "source": str(bundle), "source_sha256": digest(raw),
         "items": compact(rows), "price_pairs": {}, "announced_prices": {}}
    save_ledger(path, d)
    return d


def prepare(bundle, ledger_path, prices, announced, display, report_path):
    """임시 묶음을 보정하고, 다시 읽어 검사한다. 실패하면 예외를 낸다.
    반환한 새 기준 기록은 호출자가 전송 파일을 확정하기 전에 저장한다."""
    report = {"generated_at": now(), "ok": False}
    try:
        ledger = load_ledger(ledger_path)
        base = expand(ledger["items"])
        if not isinstance(prices, dict) or not prices:
            raise PriceGuardError("가격 검증 자료 없음")
        pairs = merge_maps(ledger.get("price_pairs"), prices)
        ann = merge_maps(ledger.get("announced_prices"), announced)
        raw, content, infos, manifest, rows = read_bundle(bundle)
        missing = sorted(set(base) - set(rows))
        if missing:
            raise PriceGuardError(f"새 묶음에서 기존 물건 소실: {len(missing)}건 {missing[:5]}")
        shown = (display or {}).get("items") or {}

        def checked(k, r):
            s = shown.get(k) or {}
            if s.get("confirmed_min_bid"):
                return dict(r, _confirmed_min_bid=s["confirmed_min_bid"])
            return r

        fixed, conflicts, new_rounds = {}, [], []
        regression_before = 0
        unchanged_list = 0
        for k, r in rows.items():
            old = base.get(k)
            q, an = pairs.get(k, []), ann.get(k, [])
            a = integer(old.get("min_bid")) if old else None
            b = integer(r.get("min_bid"))
            od = norm_date(old.get("auction_date")) if old else ""
            nd = norm_date(r.get("auction_date"))
            current, current_pairs = round_prices(nd, q, an)
            reg = is_regression(old, checked(k, r), q, an)
            if reg:
                regression_before += 1
            target = None
            later = bool(od and nd and nd > od)
            new_or_later = old is None or later
            is_current_list = bool(b and b not in current and any(integer(p[1]) == b for p in current_pairs))

            if later and len(current) == 1 and b in current:
                if a != b:
                    new_rounds.append({"case_key": k, "before_date": od, "auction_date": nd,
                                       "before": a, "announced_price": b})
                continue

            if reg:
                if (old is not None and (nd == od or later) and len(current) == 1):
                    candidate = next(iter(current))
                    if later:
                        target = candidate
                    elif candidate == a:
                        target = candidate
            elif new_or_later and is_current_list:
                if len(current) == 1:
                    target = next(iter(current))
                else:
                    conflicts.append({"case_key": k, "reason": "공고 최저가 충돌", "announced": sorted(current)})
                    continue
            elif is_current_list:
                unchanged_list += 1

            confirmed = integer((shown.get(k) or {}).get("confirmed_min_bid"))
            if target is not None:
                # 같은 기일의 법원 재확인 가격과 다르면 임의로 고르지 않는다.
                if confirmed and confirmed != target and not later:
                    conflicts.append({"case_key": k, "reason": "법원 재확인 최저가와 다름",
                                      "before": a, "input": b, "announced": target, "confirmed": confirmed})
                    continue
                fixed[k] = {"case_key": k, "before_date": od, "auction_date": nd, "before": a,
                            "list_price": b, "announced_price": target,
                            "reason": "new_round" if later else ("new_item" if old is None else "preserve")}
                if later and a != target:
                    new_rounds.append({"case_key": k, "before_date": od, "auction_date": nd,
                                       "before": a, "announced_price": target})
            elif reg:
                conflicts.append({"case_key": k, "reason": "자동 보정할 공고 근거 없음 또는 충돌",
                                  "before_date": od, "auction_date": nd, "before": a, "input": b,
                                  "announced": sorted(current)})

        report.update({"rows": len(rows), "regressions_before": regression_before,
                       "corrected": len(fixed), "new_announced": len(new_rounds),
                       "preexisting_list_prices_unchanged": unchanged_list,
                       "conflicts": conflicts, "items": list(fixed.values()), "new_announced_items": new_rounds,
                       "input_sha256": digest(raw)})
        if conflicts:
            raise PriceGuardError(f"공고 최저가 되돌림 또는 충돌 {len(conflicts)}건: "
                                  + ", ".join(c["case_key"] for c in conflicts[:10]))

        if fixed:
            lines = []
            for line in content[NAME].splitlines(keepends=True):
                if line.strip():
                    r = json.loads(line)
                    if r["case_key"] in fixed:
                        r["min_bid"] = fixed[r["case_key"]]["announced_price"]
                        line = (json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
                lines.append(line)
            content[NAME] = b"".join(lines)
            manifest = dict(manifest)
            manifest[NAME] = digest(content[NAME])
            tmp = str(bundle) + ".price"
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
            os.replace(tmp, bundle)

        # 실제로 전송할 파일을 다시 읽어 독립적으로 검사한다.
        out_raw, out_content, _, out_manifest, out_rows = read_bundle(bundle)
        if out_content != content or set(out_rows) != set(rows):
            raise PriceGuardError("보정 묶음 재확인 실패")
        remaining = []
        for k, r in out_rows.items():
            old = base.get(k)
            reg = is_regression(old, checked(k, r), pairs.get(k, []), ann.get(k, []))
            nd = norm_date(r.get("auction_date"))
            od = norm_date(old.get("auction_date")) if old else ""
            current, cp = round_prices(nd, pairs.get(k, []), ann.get(k, []))
            b = integer(r.get("min_bid"))
            if (old is None or (od and nd and nd > od)) and current and b not in current:
                if any(integer(p[1]) == b for p in cp):
                    reg = True
            if reg:
                remaining.append({"case_key": k, "before": old, "after": {
                    "min_bid": r.get("min_bid"), "auction_date": r.get("auction_date")}})
        report["remaining_price_regressions"] = len(remaining)
        if remaining:
            report["remaining"] = remaining
            raise PriceGuardError(f"반영 전 검사: 공고 최저가 되돌림 {len(remaining)}건")

        report.update(ok=True, output_sha256=digest(out_raw))
        new_ledger = {"format": 1, "updated_at": now(), "source": "publish_to_map.py",
                      "source_sha256": digest(out_raw), "items": compact(out_rows),
                      "price_pairs": pairs, "announced_prices": ann}
        return out_manifest, pairs, ann, new_ledger, report
    except Exception as exc:
        report["ok"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, PriceGuardError):
            raise
        raise PriceGuardError(str(exc)) from exc
    finally:
        os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
        tmp = str(report_path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
        os.replace(tmp, report_path)
