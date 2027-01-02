#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BIDGUARD 네이버 경매지도 데이터 파이프라인 (Python 3 표준 라이브러리만 사용).

입력
  - data/db_ready_auction_items.csv          법원 경매 물건 14,089건 (좌표 변환본)
  - data/bidguard_auction_20261224.sqlite    schedule_2w / sale_results_week / case_details
  - data/registry_summaries.json            등기부등본 요약(개인정보 제거본, registry_extract.py 산출)
  - data/photos/                            대표사진 (파일명 규칙: [법원코드_]사건번호_물건번호__설명.jpg)
  - data/incoming/                          새 자료 투입 폴더 (CSV / 등기 요약 JSON / 사진)
출력
  - data/map_items.sqlite                   병합 결과 (map_items.sqlite.tmp 작성 후 os.replace 원자 교체)
  - data/geocode_pending.json               좌표 없는 부동산 물건 목록

원칙: 가격·날짜·사진·등기 권리를 만들어 내지 않는다. 원본에 없는 값은 null.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
BASE_DIR = Path(__file__).resolve().parent
PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
CASE_RE = re.compile(r"(\d{4}타경\d+)")
PHOTO_NAME_RE = re.compile(
    r"^(?:(?P<court>B\d{6})_)?(?P<case>\d{4}타경\d+)(?:_(?P<item>\d+))?(?:__.*)?\.(?:jpe?g|png|webp|gif)$",
    re.IGNORECASE,
)

SIDO_ALIASES = {
    "서울": "서울특별시", "서울시": "서울특별시", "서울특별시": "서울특별시",
    "부산": "부산광역시", "부산광역시": "부산광역시",
    "대구": "대구광역시", "대구광역시": "대구광역시",
    "인천": "인천광역시", "인천광역시": "인천광역시",
    "광주": "광주광역시", "광주광역시": "광주광역시",
    "대전": "대전광역시", "대전광역시": "대전광역시",
    "울산": "울산광역시", "울산광역시": "울산광역시",
    "세종": "세종특별자치시", "세종시": "세종특별자치시", "세종특별자치시": "세종특별자치시",
    "경기": "경기도", "경기도": "경기도",
    "강원": "강원특별자치도", "강원도": "강원특별자치도", "강원특별자치도": "강원특별자치도",
    "충북": "충청북도", "충청북도": "충청북도",
    "충남": "충청남도", "충청남도": "충청남도",
    "전북": "전북특별자치도", "전라북도": "전북특별자치도", "전북특별자치도": "전북특별자치도",
    "전남": "전라남도", "전라남도": "전라남도",
    "전남광주통합특별시": "전남광주통합특별시",
    "경북": "경상북도", "경상북도": "경상북도",
    "경남": "경상남도", "경상남도": "경상남도",
    "제주": "제주특별자치도", "제주도": "제주특별자치도", "제주특별자치도": "제주특별자치도",
}

# 개인정보 패턴 (출력 검사·정화용)
RRN_RE = re.compile(r"\d{6}\s*-\s*[\d*]{7}")
PHONE_RE = re.compile(r"(?<!\d)01[016789][-. ]\d{3,4}[-. ]\d{4}(?!\d)")


def now_kst() -> dt.datetime:
    return dt.datetime.now(KST)


def iso_now() -> str:
    return now_kst().isoformat(timespec="seconds")


def scrub_pii(text):
    """주민등록번호·전화번호 형태를 가린다. None 은 그대로."""
    if text is None:
        return None
    s = str(text)
    s = RRN_RE.sub("[주민번호 가림]", s)
    s = PHONE_RE.sub("[전화번호 가림]", s)
    return s


def to_int(v):
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s == "":
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def to_float(v):
    if v is None:
        return None
    s = str(v).strip()
    if s == "":
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    if f != f:  # NaN
        return None
    return f


def norm_item_no(v) -> str:
    s = str(v if v is not None else "").strip()
    if s == "":
        return "1"
    try:
        return str(int(float(s)))
    except ValueError:
        return s


def make_case_key(court_code, case_number, item_number) -> str:
    return f"{(court_code or '').strip()}|{(case_number or '').strip()}|{norm_item_no(item_number)}"


def parse_region(address: str):
    """주소 앞부분에서 시도·시군구를 읽는다. 시도가 없으면 (None, None)."""
    if not address:
        return None, None
    parts = address.replace("사용본거지 :", " ").replace("사용본거지:", " ").split()
    if not parts:
        return None, None
    sido = SIDO_ALIASES.get(parts[0])
    if not sido:
        return None, None
    if sido == "세종특별자치시":
        return sido, "세종특별자치시"
    sigungu = parts[1] if len(parts) > 1 else None
    if sigungu and not re.search(r"(시|군|구)$", sigungu):
        sigungu = None
    # '수원시 영통구' 처럼 시+구인 경우 구까지 묶는다
    if sigungu and sigungu.endswith("시") and len(parts) > 2 and parts[2].endswith("구"):
        sigungu = f"{sigungu} {parts[2]}"
    return sido, sigungu


def status_group(status: str) -> str:
    s = (status or "").strip()
    if s == "진행":
        return "active"
    if s == "낙찰":
        return "sold"
    # 「낙찰/취소 확인 중」도 회색(other)으로 표시한다.
    return "other"  # 유찰, 변경 등


def ratio_pct(appraisal, min_bid):
    if appraisal and min_bid is not None and appraisal > 0:
        return round(min_bid * 100.0 / appraisal, 1)
    return None


# ---------------------------------------------------------------- 입력 읽기

def _read_csv_items(path: Path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def load_base_items(data_dir: Path):
    """기본 CSV + incoming/*.csv(같은 열 구조)를 읽는다. 같은 사건키는 나중에 온 파일이 덮어쓴다."""
    files = []
    base = data_dir / "db_ready_auction_items.csv"
    if base.exists():
        files.append(base)
    inc = data_dir / "incoming"
    if inc.is_dir():
        files += sorted(
            (p for p in inc.iterdir() if p.suffix.lower() == ".csv" and p.is_file()),
            key=lambda p: (p.stat().st_mtime, p.name),
        )
    merged = {}
    order = []
    used = []
    for p in files:
        rows = _read_csv_items(p)
        if not rows or "case_number" not in rows[0]:
            continue
        used.append(p.name)
        for r in rows:
            key = make_case_key(r.get("court_code"), r.get("case_number"), r.get("item_number"))
            if key not in merged:
                order.append(key)
            merged[key] = r
    # 기존 수동 CSV 입력의 우선순위를 유지하기 위해, 수집 자료는 기본 CSV와 합친 뒤
    # 사용자가 직접 넣은 CSV를 다시 적용한다.
    extra_exists = inc.is_dir() and any(
        p.is_file() and p.suffix.lower() in (".jsonl", ".ndjson", ".sqlite", ".sqlite3", ".db", ".json")
        for p in inc.iterdir()
    )
    if extra_exists:
        base_keys = set()
        if base.exists():
            base_keys = {make_case_key(r.get("court_code"), r.get("case_number"), r.get("item_number"))
                         for r in _read_csv_items(base)}
        manual = {}
        for p in files:
            if p != base and p.name in used:
                for r in _read_csv_items(p):
                    manual[make_case_key(r.get("court_code"), r.get("case_number"), r.get("item_number"))] = r
        if manual and base.exists():
            for r in _read_csv_items(base):
                k = make_case_key(r.get("court_code"), r.get("case_number"), r.get("item_number"))
                if k in manual:
                    merged[k] = r
        _ORIGINAL_KEYS[id(merged)] = base_keys
        try:
            _load_extra_items(data_dir, merged, order, used)
        finally:
            _ORIGINAL_KEYS.pop(id(merged), None)
        # 같은 매각기일에 실제 낙찰가가 확인된 수집 물건은 목록의 이전 상태보다 낙찰 결과를 우선한다.
        for k, r in list(merged.items()):
            if (r.get("case_key") and to_int(r.get("winning_bid")) and r.get("winning_date")
                    and r.get("winning_date") == r.get("auction_date")
                    and r.get("status") in ("유찰", "진행", "미확인")):
                r = dict(r)
                r["status"] = "낙찰"
                merged[k] = r
        for k, r in manual.items():
            merged[k] = r
    return [merged[k] for k in order], used


def _load_extra_items(data_dir: Path, merged: dict, order: list, used: list):
    """정규화된 수집 자료와 incoming의 JSON/JSONL/SQLite 경매 자료를 추가한다."""
    inc = data_dir / "incoming"
    if not inc.is_dir():
        return
    candidates = []
    for p in inc.iterdir():
        if not p.is_file() or p.name.startswith("."):
            continue
        e = p.suffix.lower()
        if e in (".jsonl", ".ndjson", ".sqlite", ".sqlite3", ".db"):
            candidates.append(p)
        elif e == ".json" and "registry" not in p.name.lower():
            candidates.append(p)
    if not candidates:
        return
    import auction_sources as src

    priority = {"auction_collected.jsonl": 0, "auction_local.jsonl": 1}
    candidates.sort(key=lambda p: (priority.get(p.name, 2), p.stat().st_mtime_ns, p.name))
    by_case = {}
    for k, r in merged.items():
        by_case.setdefault(r.get("case_number", ""), []).append(k)

    for p in candidates:
        normalized = p.name in priority
        if normalized:
            with open(p, encoding="utf-8") as fh:
                rows = [json.loads(line) for line in fh if line.strip()]
        else:
            rows = [r for r in src.read_file(p)
                    if src.is_substantive(r) or r.get("sale_result") or
                    r.get("status") in ("취소", "취하", "정지", "기각")]
        if rows:
            used.append(p.name)
        for raw in rows:
            r = dict(raw)
            if normalized:
                key = r["case_key"]
            else:
                key = src.resolve_key(r, merged, by_case)
                if not key:
                    continue
                court, cs, item = key.split("|")
                r.update(court_code=court, court_name=src.COURTS.get(court, ""), case_number=cs, item_number=item)
            if "is_real_estate" in r and r["is_real_estate"] is not None:
                r["is_real_estate"] = "false" if str(r["is_real_estate"]).lower() in ("false", "0") else "true"
            for f in ("address_raw", "address_norm", "property_type", "status", "sale_result"):
                if isinstance(r.get(f), str):
                    r[f] = scrub_pii(r[f])
            if key in merged:
                old = dict(merged[key])
                old["lat"] = to_float(old.get("lat"))
                old["lng"] = to_float(old.get("lng"))
                if normalized and key in _ORIGINAL_KEYS.get(id(merged), set()) and p.name == "auction_collected.jsonl":
                    # 수집기가 기본 CSV를 바탕으로 시간순 병합한 결과다.
                    out = dict(old)
                    for f, v in r.items():
                        if v not in (None, ""):
                            out[f] = v
                    if (r.get("auction_date") or "") > (old.get("auction_date") or "") and old.get("auction_date"):
                        for f in ("winning_bid", "winning_date", "sale_result"):
                            out[f] = r.get(f)
                else:
                    out = src.merge_record(old, r)
                # 기존 법원 좌표는 새 원본 좌표가 없으면 유지한다.
                if out.get("lat") is None and old.get("lat") is not None:
                    out.update(lat=old["lat"], lng=old["lng"], coord_precision=old.get("coord_precision"))
                merged[key] = out
            else:
                if not src.is_substantive(r):
                    continue
                r.setdefault("is_real_estate", "true")
                if not r.get("status"):
                    r["status"] = "미확인"
                merged[key] = r
                order.append(key)
                by_case.setdefault(r.get("case_number", ""), []).append(key)


_ORIGINAL_KEYS = {}


def parcel_key(address):
    """시도부터 동/리 + 지번까지만 추출한다. 도로명 주소나 지번 없는 주소는 제외."""
    if not address:
        return None
    s = re.sub(r"\([^)]*\)", " ", str(address))
    s = re.sub(r"^\s*(사용본거지|소재지)\s*:\s*", "", s)
    parts = s.replace(",", " ").split()
    if len(parts) < 3 or parts[0] not in SIDO_ALIASES:
        return None
    parts[0] = SIDO_ALIASES[parts[0]]
    for i in range(1, len(parts) - 1):
        if re.search(r"(동|리|가)$", parts[i]):
            j = i + 1
            lot = parts[j]
            if lot == "산" and j + 1 < len(parts):
                lot = "산" + parts[j + 1]
            if re.fullmatch(r"산?\d+(?:-\d+)?", lot):
                return " ".join(parts[:i + 1] + [lot])
    return None


def fill_same_parcel(items):
    """법원 원본 좌표가 서로 일치하는 동일 지번만 사용한다."""
    parcels = {}
    for key, it in items.items():
        if it.get("coord_precision") != "exact":
            continue
        lat, lng = it.get("lat"), it.get("lng")
        if lat is None or lng is None or not (33 <= lat <= 39 and 124 <= lng <= 132):
            continue
        pk = parcel_key(it.get("address"))
        if pk:
            parcels.setdefault(pk, set()).add((lat, lng))
    count = 0
    for it in items.values():
        if it.get("lat") is not None and it.get("lng") is not None:
            continue
        if not it.get("is_real_estate"):
            continue
        pk = parcel_key(it.get("address"))
        coords = parcels.get(pk, set()) if pk else set()
        if len(coords) == 1:
            it["lat"], it["lng"] = next(iter(coords))
            it["coord_precision"] = "same_parcel"
            count += 1
    return count


def _open_ro(path: Path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def load_service_db(data_dir: Path):
    """서비스 SQLite 에서 매각일정·낙찰결과·사건상세(개인정보 없는 열만)를 읽는다."""
    out = {"schedule": {}, "results": {}, "details": {}}
    paths = []
    base = data_dir / "bidguard_auction_20261224.sqlite"
    if base.exists():
        paths.append(base)
    inc = data_dir / "incoming"
    if inc.is_dir():
        paths += sorted(
            (p for p in inc.iterdir() if p.suffix.lower() in (".sqlite", ".db") and p.is_file()),
            key=lambda p: (p.stat().st_mtime, p.name),
        )
    for p in paths:
        try:
            con = _open_ro(p)
        except sqlite3.Error:
            continue
        con.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
            if "schedule_2w" in tables:
                for r in con.execute(
                    "select court_code, case_no, item_no, sale_date, dept, bid_method, interest_count, view_count from schedule_2w"
                ):
                    out["schedule"][make_case_key(r["court_code"], r["case_no"], r["item_no"])] = dict(r)
            if "sale_results_week" in tables:
                for r in con.execute(
                    "select court_code, case_no, item_no, sale_date, sale_result, winning_price, winning_rate from sale_results_week"
                ):
                    out["results"][make_case_key(r["court_code"], r["case_no"], r["item_no"])] = dict(r)
            if "case_details" in tables:
                # raw_json 은 개인정보가 섞일 수 있어 읽지 않는다.
                for r in con.execute(
                    "select court_code, case_no, item_no, case_name, dept, claim_amount, receipt_date,"
                    " start_decision_date, dxdy_summary, sale_goods_note, non_extinguished_rights,"
                    " senior_mortgage_basis, photo_count, collected_at from case_details"
                ):
                    d = {k: scrub_pii(r[k]) if isinstance(r[k], str) else r[k] for k in r.keys()}
                    out["details"][make_case_key(r["court_code"], r["case_no"], r["item_no"])] = d
        finally:
            con.close()
    return out


REGISTRY_FIELDS = (
    "case_key", "court_code", "court_name", "case_no", "item_no", "registry_kind",
    "malso_basis", "assumed_rights", "senior_tenant", "lease_registration_count",
    "seizure_count", "mortgage_count", "injunction_count", "rights", "risk_level", "risk_reasons", "summary_line",
    "viewed_at", "source_files",
)


def load_geocode_cache(data_dir: Path):
    """data/geocode_cache.json 의 검증된 좌표만 읽는다 (lat 33..39, lng 124..132).

    형식: {"items": {"<case_key>": {"lat": .., "lng": .., "precision": "same_parcel"}}}
    원본 CSV 에 좌표가 없는 물건에만 쓴다.
    """
    p = Path(data_dir) / "geocode_cache.json"
    out = {}
    if not p.exists():
        return out
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    items = data.get("items", data) if isinstance(data, dict) else {}
    for key, v in (items or {}).items():
        try:
            lat = float(v["lat"])
            lng = float(v["lng"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (33.0 <= lat <= 39.0 and 124.0 <= lng <= 132.0):
            continue
        out[key] = (lat, lng, str(v.get("precision") or "geocoded"))
    return out


def load_registry(data_dir: Path):
    """등기 요약 JSON 을 읽는다. 허용된 필드만 남기고 문자열은 개인정보 패턴을 가린다."""
    files = []
    base = data_dir / "registry_summaries.json"
    if base.exists():
        files.append(base)
    inc = data_dir / "incoming"
    if inc.is_dir():
        files += sorted(
            (p for p in inc.iterdir() if p.is_file() and p.suffix.lower() == ".json" and "registry" in p.name.lower()),
            key=lambda p: (p.stat().st_mtime, p.name),
        )
    by_key = {}
    for p in files:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        entries = doc.get("items", doc) if isinstance(doc, dict) else doc
        if isinstance(entries, dict):
            entries = list(entries.values())
        if not isinstance(entries, list):
            continue
        for e in entries:
            if not isinstance(e, dict) or not e.get("case_no"):
                continue
            clean = {}
            for f in REGISTRY_FIELDS:
                v = e.get(f)
                if isinstance(v, str):
                    v = scrub_pii(v)
                elif isinstance(v, list):
                    v = [scrub_pii(x) if isinstance(x, str) else x for x in v]
                clean[f] = v
            key = make_case_key(clean.get("court_code"), clean.get("case_no"), clean.get("item_no"))
            by_key[key] = clean
    return by_key


def scan_photos(data_dir: Path):
    """data/photos 와 data/incoming 안의 사진 파일을 사건번호로 색인한다."""
    found = []
    for sub in ("photos", "incoming"):
        d = data_dir / sub
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in PHOTO_EXTS:
                continue
            m = PHOTO_NAME_RE.match(p.name)
            if not m:
                # 하위 폴더 이름이 사건번호인 경우 (예: photos/B000210_2024타경104667_1/1.jpg)
                parent = p.parent.name
                m = PHOTO_NAME_RE.match(parent + p.suffix.lower()) if p.parent != d else None
                if not m:
                    continue
            try:
                if p.stat().st_size < 100:
                    continue
            except OSError:
                continue
            found.append({
                "court": m.group("court"),
                "case": m.group("case"),
                "item": norm_item_no(m.group("item")) if m.group("item") else None,
                "rel": str(p.relative_to(data_dir)).replace(os.sep, "/"),
                "name": p.name,
            })
    return found


def match_photos(items_by_key, photos):
    """사진 -> 사건키. 법원코드가 있으면 정확히, 없으면 사건번호(+물건번호)가 유일할 때만 연결."""
    by_case = {}
    for key, it in items_by_key.items():
        by_case.setdefault(it["case_number"], []).append(key)
    result = {}
    unmatched = []
    for ph in photos:
        cands = by_case.get(ph["case"], [])
        if ph["court"]:
            cands = [k for k in cands if k.split("|")[0] == ph["court"]]
        if ph["item"]:
            cands = [k for k in cands if k.split("|")[2] == ph["item"]]
        if len(cands) == 1:
            result.setdefault(cands[0], []).append(ph)
        else:
            unmatched.append(ph["rel"])
    for k in result:
        result[k].sort(key=lambda x: x["rel"])
    return result, unmatched


# ---------------------------------------------------------------- 병합·저장

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE items (
  case_key TEXT PRIMARY KEY,
  court_code TEXT, court_name TEXT, case_number TEXT, item_number TEXT,
  status TEXT, status_group TEXT, is_real_estate INTEGER, property_type TEXT,
  address TEXT, sido TEXT, sigungu TEXT,
  lat REAL, lng REAL, coord_precision TEXT,
  appraisal_value INTEGER, min_bid INTEGER, min_bid_ratio REAL,
  winning_bid INTEGER, bidder_count INTEGER, winning_rate REAL, sale_result TEXT,
  auction_date TEXT, winning_date TEXT, fail_count INTEGER,
  dept TEXT, bid_method TEXT, interest_count INTEGER, view_count INTEGER,
  has_detail INTEGER DEFAULT 0, detail_json TEXT,
  registry_enriched INTEGER DEFAULT 0, risk_level TEXT DEFAULT 'unknown', registry_json TEXT,
  has_photo INTEGER DEFAULT 0, photo_file TEXT, photo_count INTEGER DEFAULT 0, photos_json TEXT,
  row_hash TEXT, updated_at TEXT
);
CREATE INDEX idx_items_latlng ON items(lat, lng);
CREATE INDEX idx_items_status ON items(status_group);
CREATE TABLE clusters (
  level TEXT, sido TEXT, sigungu TEXT, status_group TEXT, risk_level TEXT,
  cnt INTEGER, mapped INTEGER, lat REAL, lng REAL
);
CREATE INDEX idx_clusters_level ON clusters(level);
"""


def _detail_payload(d):
    if not d:
        return None
    return {
        "case_name": d.get("case_name"),
        "dept": d.get("dept"),
        "claim_amount": to_int(d.get("claim_amount")),
        "receipt_date": d.get("receipt_date"),
        "start_decision_date": d.get("start_decision_date"),
        "schedule_history": d.get("dxdy_summary"),
        "sale_goods_note": d.get("sale_goods_note"),
        "non_extinguished_rights": d.get("non_extinguished_rights"),
        "senior_mortgage_basis": d.get("senior_mortgage_basis"),
        "court_photo_count": to_int(d.get("photo_count")),
        "collected_at": d.get("collected_at"),
    }


def build(data_dir, db_path=None, reason="manual"):
    """입력 자료를 병합해 map_items.sqlite 를 원자적으로 새로 쓴다. 결과 요약 dict 반환."""
    data_dir = Path(data_dir)
    db_path = Path(db_path) if db_path else data_dir / "map_items.sqlite"
    started = iso_now()

    rows, csv_used = load_base_items(data_dir)
    svc = load_service_db(data_dir)
    registry = load_registry(data_dir)
    geocode_cache = load_geocode_cache(data_dir)

    items = {}
    order = []
    for r in rows:
        key = make_case_key(r.get("court_code"), r.get("case_number"), r.get("item_number"))
        lat = to_float(r.get("lat"))
        lng = to_float(r.get("lng"))
        if lat is not None and lng is not None and not (32.0 <= lat <= 39.5 and 124.0 <= lng <= 132.5):
            lat = lng = None  # 한반도 범위를 벗어난 좌표는 쓰지 않는다
        cached_precision = None
        if (lat is None or lng is None) and key in geocode_cache:
            lat, lng, cached_precision = geocode_cache[key]
        address = (r.get("address_norm") or r.get("address_raw") or "").strip()
        sido, sigungu = parse_region(address)
        appraisal = to_int(r.get("appraisal_value"))
        min_bid = to_int(r.get("min_bid"))
        it = {
            "case_key": key,
            "court_code": (r.get("court_code") or "").strip(),
            "court_name": (r.get("court_name") or "").strip(),
            "case_number": (r.get("case_number") or "").strip(),
            "item_number": norm_item_no(r.get("item_number")),
            "status": (r.get("status") or "").strip(),
            "is_real_estate": 1 if str(r.get("is_real_estate", "")).lower() == "true" else 0,
            "property_type": (r.get("property_type") or "").strip(),
            "address": address,
            "sido": sido,
            "sigungu": sigungu,
            "lat": lat,
            "lng": lng,
            "coord_precision": cached_precision or (r.get("coord_precision") or "").strip() or ("exact" if lat is not None else "pending"),
            "appraisal_value": appraisal,
            "min_bid": min_bid,
            "winning_bid": to_int(r.get("winning_bid")),
            "bidder_count": to_int(r.get("bidder_count")),
            "auction_date": (r.get("auction_date") or "").strip() or None,
            "winning_date": (r.get("winning_date") or "").strip() or None,
            "fail_count": to_int(r.get("fail_count")),
            "winning_rate": None,
            "sale_result": None,
        }
        sch = svc["schedule"].get(key)
        if sch:
            it["dept"] = sch.get("dept")
            it["bid_method"] = sch.get("bid_method")
            it["interest_count"] = to_int(sch.get("interest_count"))
            it["view_count"] = to_int(sch.get("view_count"))
        res = svc["results"].get(key)
        if res:
            # 이전 회차의 결과가 새 매각기일에 붙지 않도록 한다.
            old_result_date = str(res.get("sale_date") or "")
            if not (r.get("case_key") and old_result_date and it["auction_date"] and old_result_date < it["auction_date"]):
                it["sale_result"] = res.get("sale_result")
                wp = to_int(res.get("winning_price"))
                if it["winning_bid"] is None and wp:
                    it["winning_bid"] = wp
                it["winning_rate"] = to_float(res.get("winning_rate"))
        if r.get("case_key") and r.get("sale_result"):
            incoming_result = r.get("sale_result")
            import auction_sources as src
            if not it.get("sale_result"):
                it["sale_result"] = incoming_result
            elif (src.norm_status(it["sale_result"]) != src.norm_status(incoming_result)
                  and src.norm_status(incoming_result) == it["status"]):
                it["sale_result"] = incoming_result
        it["min_bid_ratio"] = ratio_pct(it["appraisal_value"], it["min_bid"])
        it["status_group"] = status_group(it["status"])
        items[key] = it
        order.append(key)

    if any(r.get("case_key") or r.get("observed_at") for r in rows):
        fill_same_parcel(items)

    # 최신 법원 자료는 기본 CSV나 다른 출처와의 병합 결과보다 우선한다 (2027-01-02).
    for r in rows:
        cp = r.get("court_priority")
        if not isinstance(cp, dict):
            continue
        key = r.get("case_key") or make_case_key(r.get("court_code"), r.get("case_number"), r.get("item_number"))
        it = items.get(key)
        if it is None:
            continue
        current_date = it.get("auction_date") or ""
        court_date = cp.get("auction_date") or ""
        if current_date and court_date and current_date > court_date:
            continue
        fields = cp.get("fields") or {}

        def court_value(name):
            e = fields.get(name)
            if isinstance(e, dict) and e.get("source") in ("court_schedule", "court_results"):
                return e
            return None

        e = court_value("auction_date")
        if e and e.get("value"):
            if current_date and e["value"] > current_date:
                it.update(winning_bid=None, winning_date=None, sale_result=None, winning_rate=None)
                if it.get("status") in ("낙찰", "유찰"):
                    it["status"] = "진행"
            it["auction_date"] = e["value"]
        for name in ("min_bid", "appraisal_value", "winning_bid"):
            e = court_value(name)
            if e and to_int(e.get("value")):
                changed_court_value = it.get(name) != to_int(e["value"])
                it[name] = to_int(e["value"])
                if name == "winning_bid":
                    it["winning_date"] = it.get("winning_date") or it.get("auction_date")
                    if it.get("status") not in ("낙찰", "취소", "취하", "기각"):
                        it["status"] = "낙찰"
                    if changed_court_value and it.get("appraisal_value"):
                        it["winning_rate"] = round(it["winning_bid"] / it["appraisal_value"] * 100, 2)
        e = court_value("address")
        if e and e.get("value"):
            it["address"] = scrub_pii(e["value"])
            it["sido"], it["sigungu"] = parse_region(it["address"])
        e = court_value("location")
        if e:
            c = e.get("value")
            if isinstance(c, list) and len(c) == 2:
                it["lat"], it["lng"] = to_float(c[0]), to_float(c[1])
                it["coord_precision"] = e.get("precision") or "exact"
            elif c is None:
                it["lat"], it["lng"] = None, None
                it["coord_precision"] = "pending"
        it["min_bid_ratio"] = ratio_pct(it["appraisal_value"], it["min_bid"])
        it["status_group"] = status_group(it["status"])

    photos = scan_photos(data_dir)
    photo_map, photo_unmatched = match_photos(items, photos)

    # 이전 DB 의 해시·버전 (변경 건수 계산, 버전 증가)
    prev_hash = {}
    prev_version = 0
    if db_path.exists():
        try:
            con = _open_ro(db_path)
            prev_hash = {k: h for k, h in con.execute("select case_key, row_hash from items")}
            row = con.execute("select value from meta where key='data_version'").fetchone()
            prev_version = int(row[0]) if row else 0
            con.close()
        except (sqlite3.Error, ValueError):
            prev_hash, prev_version = {}, 0

    built_at = iso_now()
    changed = 0
    stats = {
        "total_items": 0, "real_estate_items": 0, "mapped_items": 0, "mapped_real_estate": 0,
        "geocode_pending_real_estate": 0, "registry_enriched": 0, "detail_enriched": 0,
        "photo_matched": 0, "photo_files_indexed": len(photos), "photo_files_unmatched": len(photo_unmatched),
    }
    status_counts = {}
    risk_counts = {}
    pending = []
    cluster_acc = {}
    out_rows = []
    for key in order:
        it = items[key]
        det = _detail_payload(svc["details"].get(key))
        reg = registry.get(key)
        ph = photo_map.get(key, [])
        it["has_detail"] = 1 if det else 0
        it["detail_json"] = json.dumps(det, ensure_ascii=False) if det else None
        it["registry_enriched"] = 1 if reg else 0
        it["registry_json"] = json.dumps(reg, ensure_ascii=False) if reg else None
        risk = (reg or {}).get("risk_level") or "unknown"
        if not reg and det and det.get("non_extinguished_rights"):
            ner = det["non_extinguished_rights"].strip()
            # 매각물건명세서의 '인수되는 권리' 문구가 '해당사항없음'이면 안전으로 본다(법원 기재 그대로).
            if ner == "해당사항없음":
                risk = "safe"
            elif ner:
                risk = "caution"
        if risk not in ("safe", "caution", "danger", "unknown"):
            risk = "unknown"
        it["risk_level"] = risk
        it["has_photo"] = 1 if ph else 0
        it["photo_count"] = len(ph)
        it["photo_file"] = ph[0]["rel"] if ph else None
        it["photos_json"] = json.dumps([p["rel"] for p in ph], ensure_ascii=False) if ph else None
        h = hashlib.sha256(json.dumps(
            {k: v for k, v in it.items() if k not in ("updated_at",)}, ensure_ascii=False, sort_keys=True
        ).encode("utf-8")).hexdigest()
        it["row_hash"] = h
        if prev_hash.get(key) == h:
            it["_same"] = True
        else:
            changed += 1
        out_rows.append(it)

        stats["total_items"] += 1
        mapped = it["lat"] is not None and it["lng"] is not None
        if it["is_real_estate"]:
            stats["real_estate_items"] += 1
            if mapped:
                stats["mapped_real_estate"] += 1
            else:
                stats["geocode_pending_real_estate"] += 1
                pending.append({
                    "case_key": key, "court_name": it["court_name"], "case_number": it["case_number"],
                    "item_number": it["item_number"], "address": it["address"], "status": "pending",
                })
        if mapped:
            stats["mapped_items"] += 1
        if reg:
            stats["registry_enriched"] += 1
        if det:
            stats["detail_enriched"] += 1
        if ph:
            stats["photo_matched"] += 1
        status_counts[it["status"]] = status_counts.get(it["status"], 0) + 1
        risk_counts[risk] = risk_counts.get(risk, 0) + 1

        if mapped and it["sido"]:
            for level, sg in (("sido", ""), ("sigungu", it["sigungu"] or "")):
                for st in ("", it["status_group"]):
                    for rk in ("", risk):
                        acc = cluster_acc.setdefault((level, it["sido"], sg, st, rk), [0, 0.0, 0.0])
                        acc[0] += 1
                        acc[1] += it["lat"]
                        acc[2] += it["lng"]

    removed = len(set(prev_hash) - set(items))
    changed += removed
    version = prev_version + 1

    tmp = db_path.with_name(db_path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(str(tmp))
    try:
        con.executescript(SCHEMA)
        cols = [
            "case_key", "court_code", "court_name", "case_number", "item_number", "status", "status_group",
            "is_real_estate", "property_type", "address", "sido", "sigungu", "lat", "lng", "coord_precision",
            "appraisal_value", "min_bid", "min_bid_ratio", "winning_bid", "bidder_count", "winning_rate",
            "sale_result", "auction_date", "winning_date", "fail_count", "dept", "bid_method",
            "interest_count", "view_count", "has_detail", "detail_json", "registry_enriched", "risk_level",
            "registry_json", "has_photo", "photo_file", "photo_count", "photos_json", "row_hash", "updated_at",
        ]
        # 바뀌지 않은 행은 이전 updated_at 유지
        prev_updated = {}
        if db_path.exists():
            try:
                pc = _open_ro(db_path)
                prev_updated = {k: u for k, u in pc.execute("select case_key, updated_at from items")}
                pc.close()
            except sqlite3.Error:
                prev_updated = {}
        vals = []
        for it in out_rows:
            it["updated_at"] = prev_updated.get(it["case_key"], built_at) if it.get("_same") else built_at
            vals.append(tuple(it.get(c) for c in cols))
        con.executemany(
            f"insert into items ({','.join(cols)}) values ({','.join('?' * len(cols))})", vals
        )
        con.executemany(
            "insert into clusters values (?,?,?,?,?,?,?,?,?)",
            [
                (lvl, sido, sg, st, rk, acc[0], acc[0], round(acc[1] / acc[0], 6), round(acc[2] / acc[0], 6))
                for (lvl, sido, sg, st, rk), acc in cluster_acc.items()
            ],
        )
        meta = {
            "data_version": str(version),
            "updated_at": built_at,
            "build_started_at": started,
            "build_reason": reason,
            "changed_count": str(changed if prev_version else stats["total_items"]),
            "csv_sources": json.dumps(csv_used, ensure_ascii=False),
            "status_counts": json.dumps(status_counts, ensure_ascii=False),
            "risk_counts": json.dumps(risk_counts, ensure_ascii=False),
            **{k: str(v) for k, v in stats.items()},
        }
        con.executemany("insert into meta values (?,?)", list(meta.items()))
        con.commit()
    finally:
        con.close()
    os.replace(tmp, db_path)

    gp = data_dir / "geocode_pending.json"
    gp_tmp = data_dir / "geocode_pending.json.tmp"
    gp_tmp.write_text(json.dumps({
        "generated_at": built_at, "count": len(pending), "items": pending,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(gp_tmp, gp)

    return {
        "data_version": version,
        "updated_at": built_at,
        "changed_count": changed if prev_version else stats["total_items"],
        **stats,
        "status_counts": status_counts,
        "risk_counts": risk_counts,
    }


# ---------------------------------------------------------------- 변경 감시

def snapshot_inputs(data_dir):
    """감시 대상 파일의 (mtime_ns, size) 목록."""
    data_dir = Path(data_dir)
    snap = {}
    for name in ("db_ready_auction_items.csv", "bidguard_auction_20261224.sqlite", "registry_summaries.json", "geocode_cache.json"):
        p = data_dir / name
        try:
            st = p.stat()
            snap[name] = (st.st_mtime_ns, st.st_size)
        except OSError:
            snap[name] = None
    for sub in ("incoming", "photos"):
        d = data_dir / sub
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*")):
            if p.is_file() and not p.name.startswith("."):
                try:
                    st = p.stat()
                    snap[str(p.relative_to(data_dir))] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    pass
    return snap


class InputWatcher(threading.Thread):
    """입력 파일 변경을 주기적으로 확인해 바뀌면 rebuild 콜백을 부른다."""

    def __init__(self, data_dir, on_change, interval=5.0):
        super().__init__(daemon=True, name="input-watcher")
        self.data_dir = Path(data_dir)
        self.on_change = on_change
        self.interval = interval
        self.stop_event = threading.Event()
        self.last = snapshot_inputs(self.data_dir)
        self.pending = None

    def run(self):
        while not self.stop_event.wait(self.interval):
            try:
                cur = snapshot_inputs(self.data_dir)
            except OSError:
                continue
            if cur != self.last:
                # 복사 중인 파일을 읽지 않도록 한 번 더 확인해서 안정된 뒤에 반영
                if self.pending == cur:
                    changed = sorted(set(k for k in set(cur) | set(self.last) if cur.get(k) != self.last.get(k)))
                    self.last = cur
                    self.pending = None
                    try:
                        self.on_change(changed)
                    except Exception as exc:  # 감시 스레드는 죽지 않게
                        print(f"[watcher] rebuild error: {exc}", file=sys.stderr)
                else:
                    self.pending = cur
            else:
                self.pending = None

    def stop(self):
        self.stop_event.set()


def main(argv=None):
    ap = argparse.ArgumentParser(description="경매 지도 데이터 병합")
    ap.add_argument("--data-dir", default=os.environ.get("MAP_DATA_DIR", str(BASE_DIR / "data")))
    ap.add_argument("--db", default=None)
    args = ap.parse_args(argv)
    res = build(args.data_dir, args.db, reason="cli")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
