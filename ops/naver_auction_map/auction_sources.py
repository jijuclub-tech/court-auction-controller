#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""내려받은 경매 자료(CSV/JSON/JSONL/SQLite)를 개인정보 없는 지도 입력으로 정규화한다.
Python 표준 라이브러리만 사용. 원본 파일은 읽기만 한다."""
from __future__ import annotations
import argparse, collections, csv, datetime as dt, gzip, hashlib, json, math, os, re, sqlite3, sys, zipfile
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
csv.field_size_limit(50_000_000)
COURT_LIST = [["B000210","서울중앙지방법원","서울중앙"],["B000211","서울동부지방법원","서울동부"],["B000212","서울남부지방법원","서울남부"],["B000213","서울북부지방법원","서울북부"],["B000215","서울서부지방법원","서울서부"],["B000240","인천지방법원 본원","인천"],["B000410","부산지방법원 본원","부산"],["B000310","대구지방법원 본원","대구"],["B000280","대전지방법원","대전"],["B000510","광주지방법원 본원","광주"],["B000411","울산지방법원","울산"],["B000250","수원지방법원 본원","수원"],["B000214","의정부지방법원 본원","의정부"],["B000260","춘천지방법원","춘천"],["B000270","청주지방법원 본원","청주"],["B000520","전주지방법원 본원","전주"],["B000420","창원지방법원 본원","창원"],["B000530","제주지방법원","제주"],["B000412","부산지방법원 동부지원","부산동부"],["B000414","부산지방법원 서부지원","부산서부"],["B000320","대구지방법원 서부지원","대구서부"],["B000241","인천지방법원 부천지원","부천"],["B000251","수원지방법원 성남지원","성남"],["B000252","수원지방법원 여주지원","여주"],["B000253","수원지방법원 평택지원","평택"],["B250826","수원지방법원 안산지원","안산"],["B000254","수원지방법원 안양지원","안양"],["B214807","의정부지방법원 고양지원","고양"],["B214804","의정부지방법원 남양주지원","남양주"],["B000261","춘천지방법원 강릉지원","강릉"],["B000262","춘천지방법원 원주지원","원주"],["B000263","춘천지방법원 속초지원","속초"],["B000264","춘천지방법원 영월지원","영월"],["B000281","대전지방법원 홍성지원","홍성"],["B000282","대전지방법원 논산지원","논산"],["B000283","대전지방법원 천안지원","천안"],["B000284","대전지방법원 공주지원","공주"],["B000285","대전지방법원 서산지원","서산"],["B000271","청주지방법원 충주지원","충주"],["B000272","청주지방법원 제천지원","제천"],["B000273","청주지방법원 영동지원","영동"],["B000311","대구지방법원 안동지원","안동"],["B000312","대구지방법원 경주지원","경주"],["B000317","대구지방법원 포항지원","포항"],["B000313","대구지방법원 김천지원","김천"],["B000314","대구지방법원 상주지원","상주"],["B000315","대구지방법원 의성지원","의성"],["B000316","대구지방법원 영덕지원","영덕"],["B000431","창원지방법원 마산지원","마산"],["B000421","창원지방법원 진주지원","진주"],["B000422","창원지방법원 통영지원","통영"],["B000423","창원지방법원 밀양지원","밀양"],["B000424","창원지방법원 거창지원","거창"],["B000511","광주지방법원 목포지원","목포"],["B000512","광주지방법원 장흥지원","장흥"],["B000513","광주지방법원 순천지원","순천"],["B000514","광주지방법원 해남지원","해남"],["B000521","전주지방법원 군산지원","군산"],["B000522","전주지방법원 정읍지원","정읍"],["B000523","전주지방법원 남원지원","남원"]]
COURTS = {c: n for c, n, s in COURT_LIST}
ALIASES = {}
_amb = set()

def _alias(name, code):
    k = re.sub(r"[\s_\-]+", "", name)
    if not k:
        return
    if k in ALIASES and ALIASES[k] != code:
        _amb.add(k)
    ALIASES[k] = code

for _c, _n, _s in COURT_LIST:
    _alias(_c, _c)
    _alias(_n, _c)
    _alias(_n.replace(" 본원", ""), _c)
    _alias(_s, _c)
    if " " in _n and not _n.endswith("본원"):
        _alias(_n.split(" ")[-1], _c)
for _k in _amb:
    ALIASES.pop(_k, None)

def court_code(v):
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    s = str(v).strip()
    if s in COURTS:
        return s
    m = re.search(r"(?<![A-Z0-9])(B\d{6})(?!\d)", s)
    if m and m.group(1) in COURTS:
        return m.group(1)
    return ALIASES.get(re.sub(r"[\s_\-]+", "", s))

import math

def _num(v):
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    try:
        s = str(v).strip().replace(",", "")
        if not s:
            return None
        f = float(s)
        return f if math.isfinite(f) else None
    except (ValueError, TypeError):
        return None

def valid_ll(lat, lng):
    return lat is not None and lng is not None and 33.0 <= lat <= 39.0 and 124.0 <= lng <= 132.0

def court_tm_to_wgs84(x, y):
    """법원 xCordi/yCordi (Bessel 1841 TM, 128E/38N) -> WGS84 (lat, lng)."""
    x, y = _num(x), _num(y)
    if not x or not y:
        return None
    a = 6377397.155
    f = 1 / 299.1528128
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)

    def meridian(phi):
        return a * (
            (1 - e2/4 - 3*e2**2/64 - 5*e2**3/256) * phi
            - (3*e2/8 + 3*e2**2/32 + 45*e2**3/1024) * math.sin(2*phi)
            + (15*e2**2/256 + 45*e2**3/1024) * math.sin(4*phi)
            - (35*e2**3/3072) * math.sin(6*phi)
        )

    m = meridian(math.radians(38)) + (y - 600000)
    mu = m / (a * (1 - e2/4 - 3*e2**2/64 - 5*e2**3/256))
    e1 = (1 - math.sqrt(1-e2)) / (1 + math.sqrt(1-e2))
    p1 = (mu + (3*e1/2 - 27*e1**3/32)*math.sin(2*mu)
          + (21*e1**2/16 - 55*e1**4/32)*math.sin(4*mu)
          + (151*e1**3/96)*math.sin(6*mu)
          + (1097*e1**4/512)*math.sin(8*mu))
    s, c = math.sin(p1), math.cos(p1)
    c1 = ep2 * c*c
    t1 = math.tan(p1)**2
    n1 = a / math.sqrt(1-e2*s*s)
    r1 = a*(1-e2)/(1-e2*s*s)**1.5
    d = (x-400000)/n1
    lat = p1 - (n1*math.tan(p1)/r1) * (
        d*d/2 - (5+3*t1+10*c1-4*c1*c1-9*ep2)*d**4/24
        + (61+90*t1+298*c1+45*t1*t1-252*ep2-3*c1*c1)*d**6/720)
    lon = math.radians(128) + (
        d - (1+2*t1+c1)*d**3/6
        + (5-2*c1+28*t1-3*c1*c1+8*ep2+24*t1*t1)*d**5/120) / c

    n = a / math.sqrt(1-e2*math.sin(lat)**2)
    X = n*math.cos(lat)*math.cos(lon)
    Y = n*math.cos(lat)*math.sin(lon)
    Z = n*(1-e2)*math.sin(lat)
    arc = math.pi/(180*3600)
    dx, dy, dz = -115.80, 474.99, 674.11
    rx, ry, rz = 1.16*arc, -2.31*arc, -1.63*arc
    sc = 1 + 6.43e-6
    X2 = dx + sc*(X - rz*Y + ry*Z)
    Y2 = dy + sc*(rz*X + Y - rx*Z)
    Z2 = dz + sc*(-ry*X + rx*Y + Z)
    A = 6378137.0
    F = 1/298.257223563
    E2 = F*(2-F)
    hlon = math.atan2(Y2, X2)
    pp = math.hypot(X2, Y2)
    hlat = math.atan2(Z2, pp*(1-E2))
    for _ in range(6):
        nn = A/math.sqrt(1-E2*math.sin(hlat)**2)
        hh = pp/math.cos(hlat)-nn
        hlat = math.atan2(Z2, pp*(1-E2*nn/(nn+hh)))
    la, lo = round(math.degrees(hlat), 7), round(math.degrees(hlon), 7)
    return (la, lo) if valid_ll(la, lo) else None


CASE = re.compile(r"(20\d{2})\s*타경\s*(\d+)")
RRN = re.compile(r"\d{6}\s*-\s*[\d*]{7}")
PHONE = re.compile(r"(?<!\d)01[016789][-. ]\d{3,4}[-. ]\d{4}(?!\d)")

def pick(d, names):
    for n in names:
        v = d.get(n)
        if v is None or v == "" or isinstance(v, (dict, list, bytes)):
            continue
        if isinstance(v, str):
            v = v.strip()
            if not v or v.lower() in ("null", "none", "nan"):
                continue
        return v
    return None

def clean(v, limit=300):
    if v is None:
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    s = RRN.sub("[주민번호 가림]", s)
    s = PHONE.sub("[전화번호 가림]", s)
    return s[:limit]

def integer(v):
    if v is None:
        return None
    s = str(v).strip().replace("원", "").replace(",", "")
    f = _num(s)
    return int(f) if f is not None else None

def date(v):
    if v is None:
        return None
    s = str(v).strip()
    m = re.match(r"^(20\d{2})[-./]?(\d{2})[-./]?(\d{2})", s)
    if not m:
        return None
    try:
        return dt.date(int(m[1]), int(m[2]), int(m[3])).isoformat()
    except ValueError:
        return None

def timestamp(v):
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    s = str(v).strip()
    if not re.match(r"^20\d{2}-\d{2}-\d{2}", s):
        return None
    s2 = s.replace(" KST", "+09:00").replace("Z", "+00:00")
    try:
        t = dt.datetime.fromisoformat(s2)
    except ValueError:
        try:
            t = dt.datetime.fromisoformat(s[:10])
        except ValueError:
            return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)
    return t.astimezone(KST).isoformat(timespec="seconds")

def norm_status(v):
    if v is None:
        return None
    s = str(v).strip()
    if s in ("진행", "예정", "낙찰", "유찰", "취소", "취하", "변경", "정지", "기각"):
        return s
    if s.startswith("매각"):
        return "낙찰"
    if re.match(r"^유찰(\s|\d|$)", s):
        return "유찰"
    if s == "신건" or s.startswith("재진행"):
        return "진행"
    return None

CASE_FIELDS = ["case_number","case_no","caseNo","srnSaNo","userPrintCsNo","userCsNo","사건번호","csNo","saNo","case","사건"]
COURT_FIELDS = ["court_code","courtCode","법원코드","boCd","cortOfcCd","court_cd","courtCd","cortCd",
                "court_name","courtName","법원","법원명","jiwonNm","cortNm","court","court_full_name",
                "court_short_name","court_short","court_label","법원약칭","court_short_name","code"]
ITEM_FIELDS = ["item_number","item_no","itemNo","maemulSer","dspslSeq","dspslGdsSeq","물건번호","ser","item"]
ADDR_FIELDS = ["address_norm","address_raw","printSt","소재지","address","주소","address_lot","addr","addrRaw","address_road","road_address"]

def identify(d, ctx=None):
    ctx = ctx or {}
    court = None
    cs = None
    item = None
    for kf in ("case_key","item_key"):
        ck = d.get(kf)
        if isinstance(ck, str) and ck.count("|") == 2:
            a,b,c = ck.split("|")
            m = CASE.search(b)
            if m:
                court = court_code(a)
                cs = f"{m[1]}타경{int(m[2])}"
                item = c
                break
    if not cs:
        for f in CASE_FIELDS:
            v = d.get(f)
            if isinstance(v, str):
                m = CASE.search(v)
                if m:
                    cs = f"{m[1]}타경{int(m[2])}"
                    break
    if not cs:
        return None
    if not court:
        for f in COURT_FIELDS:
            court = court_code(d.get(f))
            if court:
                break
    if not court:
        court = ctx.get("court")
    if item is None:
        item = pick(d, ITEM_FIELDS)
    explicit = item is not None
    if item is None:
        item = "1"
    try:
        item = str(int(float(str(item).strip())))
    except (ValueError, OverflowError):
        return None
    if int(item) < 0 or int(item) > 9999:
        return None
    return court, cs, item, explicit

def address_of(d):
    for f in ADDR_FIELDS:
        v = d.get(f)
        if isinstance(v, str) and v.strip():
            s = clean(v)
            if s and s not in ("-", "미상", "없음"):
                return s
    if d.get("hjguSido") and d.get("daepyoLotno"):
        return clean(" ".join(str(d.get(k) or "").strip() for k in ("hjguSido","hjguSigu","hjguDong","daepyoLotno") if d.get(k)))
    return None

def coordinates(d):
    prec = str(d.get("coord_precision") or d.get("coord_status") or "").strip().lower()
    bad = prec in ("dong","sigungu","sido","pending","failed","approx","approximate","city","region","centroid")
    x = pick(d, ["xCordi","X좌표","x_coord"])
    y = pick(d, ["yCordi","Y좌표","y_coord"])
    lvl = str(d.get("cordiLvl") if d.get("cordiLvl") is not None else "").strip()
    if x and y:
        c = court_tm_to_wgs84(x,y)
        if c:
            wx, wy = _num(d.get("wgs84Xcordi")), _num(d.get("wgs84Ycordi"))
            if wx and wy and (abs(c[1]-wx) > 1.1 or abs(c[0]-wy) > 1.1):
                return None
            return c[0], c[1], "exact"
    if bad:
        return None
    lat = _num(pick(d,["lat","latitude","위도"]))
    lng = _num(pick(d,["lng","lon","longitude","경도"]))
    for k in ("coordinates","coordinates_wgs84"):
        v=d.get(k)
        if isinstance(v,dict) and (lat is None or lng is None):
            lat=_num(v.get("lat",v.get("latitude")))
            lng=_num(v.get("lng",v.get("lon",v.get("longitude"))))
    if valid_ll(lat,lng):
        return lat,lng,"same_parcel" if prec=="same_parcel" else "exact"
    return None

def non_real(usage, addr, d):
    v=d.get("is_real_estate")
    if isinstance(v,bool):
        return not v
    if str(v).lower() in ("true","1"):
        return False
    if str(v).lower() in ("false","0"):
        return True
    u=usage or ""
    a=addr or ""
    return (any(k in u for k in ("자동차","중기","선박","항공기","건설기계","차량"))
            or str(d.get("lclsUtilCd") or "")=="30000"
            or a.startswith(("사용본거지","선적항")))

def normalize(d, ctx):
    ident=identify(d,ctx)
    if not ident:
        return None
    court,cs,item,explicit=ident
    raw=d.get("raw") if isinstance(d.get("raw"),dict) else None
    if raw:
        merged=dict(raw)
        merged.update({k:v for k,v in d.items() if k!="raw" and v not in (None,"")})
        d=merged
    addr=address_of(d)
    usage=clean(pick(d,["property_type","dspslUsgNm","용도","usage","물건종류","use_type","usgNm","typ","item_type"]),80)
    status=None
    result=None
    for f in ("매각결과","sale_result","결과","result_status_name","official_status","status","진행상태","상태","result"):
        st=norm_status(d.get(f))
        if st:
            status=st
            if f in ("매각결과","sale_result","결과","result_status_name"):
                result=clean(d.get(f),40)
            break
    is_raw="boCd" in d and "srnSaNo" in d
    if is_raw and not status:
        if ctx.get("result"):
            ms=str(d.get("mulStatcd") or "")
            status={"03":"유찰","04":"낙찰"}.get(ms)
            # 법원 매각결과 화면 기록: 03은 유찰, 그 밖은 매각으로 표시된다.
            # 02도 실제 매각가가 있을 때만 매각으로 집계한다.
            if ms=="02":
                amount=integer(d.get("maeAmt"))
                if amount is not None and amount>0:
                    status="낙찰"
            if status:
                result=status
        elif str(d.get("mulStatcd") or "")=="01":
            status="진행"
    if not is_raw and not status and ctx.get("result") and str(d.get("result_status_code") or "")=="02":
        amount=integer(pick(d,["winning_bid","낙찰가","winning_price","winning_bid_amt","winning_price_krw","winning_bid_krw","maeAmt"]))
        if amount is not None and amount>0:
            status="낙찰"
            result=status
    cat=d.get("result_category")
    if not status and cat:
        status={"FAILED_BID":"유찰","WINNING_BID":"낙찰","SOLD":"낙찰"}.get(cat)
        if status:
            result=status
    # 12/27 결과 변환본은 법원 상태코드 01(진행)도 유찰로 분류했다.
    # 원문 상태명이 없는 이 분류는 확정 결과로 사용하지 않는다.
    if d.get("dataset")=="auction_past_results" and cat=="FAILED_BID" and str(d.get("result_status_code") or "")=="01" and not d.get("result_status_name"):
        status=None
        result=None

    # 의심 단계의 취하/취소는 확정 상태로 바꾸지 않는다.
    event=str(d.get("event_type") or "")
    if event in ("WITHDRAWN","WITHDRAWAL"):
        status="취하"; result="취하"
    elif event in ("CANCELLED","CANCELED","CANCELLATION"):
        status="취소"; result="취소"

    appraisal=integer(pick(d,["appraisal_value","gamevalAmt","감정가","appraisal_amt","appraisal_price","appraisal_price_krw","appraisal_krw","aeeEvlAmt","appraisal","appr"]))
    if is_raw:
        min_bid=integer(d.get("notifyMinmaePrice1")) or integer(d.get("minmaePrice"))
    else:
        min_bid=integer(pick(d,["min_bid","최저가","min_price","min_bid_price_krw","min_bid_price","min_bid_krw","minimum_price","lwsDspslPrc","minp"]))
    winning=integer(pick(d,["winning_bid","낙찰가","winning_price","winning_bid_amt","winning_price_krw","winning_bid_krw"]))
    if is_raw and status=="낙찰" and not winning:
        winning=integer(d.get("maeAmt")) or None
    auction_date=date(pick(d,["auction_date","maeGiil","매각기일","sale_date","saleDate","sale"]))
    fail=integer(pick(d,["fail_count","yuchalCnt","유찰횟수","fail_cnt","failed_bids","fails"]))
    coord=coordinates(d)
    observed=None
    for f in ("collected_at","observed_at","수집시각","확인시각","관측시각","collected_on","수집일","court_observed_at"):
        observed=timestamp(d.get(f))
        if observed:
            break
    observed=observed or ctx.get("time")
    rec={
        "court_code":court or "",
        "court_name":COURTS.get(court,""),
        "case_number":cs,
        "item_number":item,
        "item_explicit":explicit,
        "source":clean(pick(d,["source"]) if d.get("source") in ("court","auction1","dooin","modu","yoi","ggi") else "downloaded",30),
        "status":status,
        "sale_result":result,
        "is_real_estate":(not non_real(usage,addr,d)) if (usage or d.get("is_real_estate") not in (None,"") or d.get("lclsUtilCd") or (addr or "").startswith(("사용본거지","선적항"))) else None,
        "property_type":usage,
        "address_raw":addr,
        "address_norm":addr,
        "lat":coord[0] if coord else None,
        "lng":coord[1] if coord else None,
        "coord_precision":coord[2] if coord else "pending",
        "appraisal_value":appraisal,
        "min_bid":min_bid,
        "winning_bid":winning if winning else None,
        "bidder_count":integer(pick(d,["bidder_count","응찰자수","bidders"])),
        "auction_date":auction_date,
        "winning_date":date(d.get("winning_date")) or (auction_date if status=="낙찰" else None),
        "fail_count":fail,
        "observed_at":observed,
    }
    # 관측일보다 미래인 매각기일의 낙찰/유찰은 현재 회차의 확정 결과로 쓰지 않는다.
    if rec["status"] in ("낙찰","유찰") and rec.get("auction_date") and rec.get("observed_at"):
        if rec["auction_date"] > rec["observed_at"][:10]:
            rec.update(status=None,sale_result=None,winning_bid=None,winning_date=None)

    if rec.get("address_norm"):
        rec["address_norm"]=normalize_address(rec["address_norm"])
    return rec

def normalize_address(address):
    text=re.sub(r"^\s*(사용본거지|소재지|선적항|어장의위치|광구소재지)\s*:\s*","",str(address).strip())
    text=re.sub(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}"," ",text)
    text=re.sub(r"\s*(?:\d+\s*동|\d+\s*호|\d+\s*층|제\s*\d+\s*호)\b"," ",text)
    text=text.replace(","," ")
    return re.sub(r"\s+"," ",text).strip()

def is_substantive(r):
    """실제 물건 자료만 새 물건으로 만든다. 주소가 비어 있어도 법원·용도·가격이 있으면 보존한다."""
    if not r:
        return False
    if r.get("address_norm") or r.get("address_raw"):
        return bool(r.get("appraisal_value") is not None or r.get("min_bid") is not None
                    or r.get("property_type") or r.get("auction_date") or r.get("lat") is not None)
    if (r.get("court_code") and r.get("item_explicit",True) and r.get("auction_date")
            and r.get("sale_result")
            and (r.get("appraisal_value") is not None or r.get("min_bid") is not None)):
        # 주소가 없는 법원 매각결과도 물건으로 보존한다. 좌표는 만들지 않는다.
        return True
    return bool(r.get("court_code") and r.get("property_type") and r.get("auction_date")
                and (r.get("appraisal_value") is not None or r.get("min_bid") is not None))

def walk(o, ctx, depth=0):
    if depth>15:
        return
    if isinstance(o,dict):
        c=ctx
        local=None
        for f in ("court_code","법원코드","boCd","cortOfcCd","court_name","court","법원","jiwonNm"):
            if f in o:
                local=court_code(o.get(f))
                if local:
                    break
        if not local and "code" in o and ("rows" in o or "items" in o):
            local=court_code(o.get("code"))
        tm=None
        for f in ("collected_at","observed_at","collected_at_kst","수집시각"):
            if f in o:
                tm=timestamp(o.get(f))
                if tm:
                    break
        if local or tm:
            c=dict(ctx)
            if local:c["court"]=local
            if tm:c["time"]=tm
        ident=identify(o,c)
        if ident:
            r=normalize(o,c)
            if r:
                yield r
            # 중첩된 원본은 같은 물건이므로 중복 처리하지 않되, 별도 하위 목록은 확인한다.
        for k,v in o.items():
            if k in ("raw","raw_json") and ident:
                continue
            if k in ("registry","registry_json","tenants","owners","debtors","creditors","parties"):
                continue
            if isinstance(v,(dict,list)):
                yield from walk(v,c,depth+1)
    elif isinstance(o,list):
        for v in o:
            if isinstance(v,(dict,list)):
                yield from walk(v,ctx,depth+1)

DATA_EXT={".csv",".tsv",".json",".jsonl",".ndjson",".sqlite",".sqlite3",".db"}

def file_time(p):
    return dt.datetime.fromtimestamp(Path(p).stat().st_mtime,KST).isoformat(timespec="seconds")

def parse_bytes(name,b,ctx):
    e=Path(name).suffix.lower()
    text=None
    for enc in ("utf-8-sig","cp949"):
        try:
            text=b.decode(enc);break
        except UnicodeError:
            pass
    if text is None:
        raise ValueError("encoding")
    if e in (".csv",".tsv"):
        for row in csv.DictReader(text.splitlines(keepends=True),delimiter="\t" if e==".tsv" else ","):
            # 기일별 내역은 한 물건의 여러 과거 회차를 담는다. 복사·이름 변경되어도 현재 값에 쓰지 않는다.
            if {"기일","기일종류","결과","최저가"}.issubset(row.keys()):
                continue
            r=normalize(row,ctx)
            if r:yield r
    elif e==".json":
        yield from walk(json.loads(text),ctx)
    elif e in (".jsonl",".ndjson"):
        for line in text.splitlines():
            if not line.strip():continue
            try:o=json.loads(line)
            except ValueError:continue
            yield from walk(o,ctx)

def is_result_file(p):
    p=Path(p)
    if re.search(r"raw_results|results?_\d|sale_results",str(p),re.I):
        return True
    day=r"(?:20\d{6}|20\d{2}-\d{2}-\d{2})"
    if re.fullmatch(r"winning_bids_"+day+r"\.json",p.name,re.I):
        return True
    parts=[x.lower() for x in p.parts]
    for i in range(len(parts)-2):
        if parts[i]=="winning_bids" and re.fullmatch(r"raw_"+day,parts[i+1]):
            return True
    return False

def read_file(p):
    p=Path(p)
    e=p.suffix.lower()
    ctx={"time":file_time(p),"result":is_result_file(p)}
    if e in (".sqlite",".sqlite3",".db"):
        con=sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)
        con.row_factory=sqlite3.Row
        try:
            tables=[r[0] for r in con.execute("select name from sqlite_master where type='table'")]
            for t in tables:
                if t.startswith("sqlite_") or t in ("meta","clusters"):
                    continue
                qt='"'+t.replace('"','""')+'"'
                cols=[r[1] for r in con.execute("pragma table_info("+qt+")")]
                if not any(c in cols for c in CASE_FIELDS+["case_key","item_key"]):
                    continue
                # 허용 필드만 읽는다. 등기 원문·당사자 정보는 읽지 않는다.
                allowed=set(CASE_FIELDS+COURT_FIELDS+ITEM_FIELDS+ADDR_FIELDS+[
                    "case_key","item_key","property_type","용도","usage","물건종류","use_type",
                    "is_real_estate","매각결과","sale_result","결과","status","진행상태","상태",
                    "appraisal_value","감정가","appraisal_amt","appraisal_price","appraisal_price_krw",
                    "min_bid","최저가","min_price","min_bid_price_krw","winning_bid","낙찰가","winning_price",
                    "auction_date","매각기일","sale_date","fail_count","유찰횟수","fail_cnt",
                    "lat","lng","latitude","longitude","위도","경도","xCordi","yCordi","X좌표","Y좌표",
                    "x_coord","y_coord","coord_precision","collected_at","observed_at","winning_date",
                    "bidder_count","응찰자수","event_type","result_category"])
                safe=[c for c in cols if c in allowed]
                q="select "+",".join('"'+c.replace('"','""')+'"' for c in safe)+" from "+qt
                for row in con.execute(q):
                    r=normalize(dict(row),ctx)
                    if r:yield r
        finally:
            con.close()
        return
    b=p.read_bytes()
    if not contains_case(b):
        return
    yield from parse_bytes(p.name,b,ctx)

def contains_case(b):
    return ("타경".encode("utf-8") in b or "타경".encode("cp949") in b
            or b"\\ud0c0" in b.lower())

SKIP_DIRS={".git","node_modules","__pycache__",".venv","venv",".cache",".tools",".venvs",
           ".venv-ytchat","tests","test","fixtures","_dryrun","dryrun","bidguard-wallet",
           "site_kb","news","karaoke","video","youtube","ads","theme","realtor-exam",
           "court_access_guide","overpass_cluster_cache_4km","naver_auction_map","bidguard-naver-map",
           "map_audit_20261229"}

def price_recheck_archive(path):
    # 최저가 재확인 근거와 과거 기일내역은 현재 물건 자료로 병합하지 않는다.
    # 법원 확인 금액은 publish_to_map.py가 재확인 CSV에서 별도로 읽는다.
    p=Path(path)
    return (any(x.lower().startswith("price_recheck_") for x in p.parts)
            or p.name.lower().startswith("price_and_schedule_history_"))

def excluded(path,include_price_recheck=False):
    if not include_price_recheck and price_recheck_archive(path):
        return True
    p=Path(path)
    parts=[x.lower() for x in p.parts]
    # 일정 제외 물건의 확인 자료는 dropped_schedule.py가 상태만 반영한다. 가격 입력으로 읽지 않는다.
    if ("top100_pipeline_20270101" in parts or "dropped_hearings" in parts
            or p.name.lower().startswith("dropped_schedule_status")):
        return True
    for x in parts:
        if x in SKIP_DIRS or x.startswith(".") and x not in (".",):
            return True
        if x.startswith(("patrol_","chromeprof","backup_","_backup")) or x in ("backups","backup"):
            return True
    n=p.name.lower()
    if any(k in n for k in ("fixture","dryrun","synthetic","secret","credential","password","token","registry","등기")):
        return True
    if n.startswith(("demo_","demo-")):
        return True
    return False

def discover(roots,include_price_recheck=False):
    seen=set()
    for root in roots:
        root=Path(root)
        if not root.exists():
            continue
        if not include_price_recheck and price_recheck_archive(root):
            continue
        if root.is_file():
            if root not in seen:
                seen.add(root);yield root
            continue
        for d,dirs,files in os.walk(root):
            dirs[:]=sorted(x for x in dirs if not excluded(Path(d)/x,include_price_recheck))
            for f in sorted(files):
                p=Path(d)/f
                if p.suffix.lower() not in DATA_EXT or excluded(p,include_price_recheck):
                    continue
                if p.is_symlink():
                    continue
                rp=p.resolve()
                if rp not in seen:
                    seen.add(rp)
                    yield p



def is_derived(p):
    s=str(p).replace("\\\\","/")
    parts=Path(p).parts
    name=Path(p).name.lower()
    if any(x in parts for x in ("external_queue","report_collector_daemon","bid_price_predictor","top100_v2_20261226","snapshots")):
        return True
    if any(x in name for x in ("queue","predicted","diff_summary","dossier","registry_needed","top100","top20","rank1","rank2","candidates","tracka","trackb")):
        return True
    return False

def group_name(p):
    p=Path(p)
    s=str(p)
    if s.startswith("/workspace/bidguard-shared/"):
        parts=p.relative_to("/workspace/bidguard-shared").parts
        return "bidguard-shared/"+"/".join(parts[:2] if len(parts)>2 else parts[:1])
    if s.startswith("/workspace/"):
        return p.relative_to("/workspace").parts[0]
    return str(p.parent)

def court_from_filename(p):
    name=Path(p).stem
    found=set(re.findall(r"(?<![A-Z0-9])B\d{6}(?!\d)",name)) & set(COURTS)
    if len(found)==1:
        return next(iter(found))
    compact_name=re.sub(r"[\s_\-]+","",name)
    found=set()
    for code,n in COURTS.items():
        full=re.sub(r"\s+","",n.replace(" 본원",""))
        if full in compact_name:
            found.add(code)
    # 본원 이름이 지원 이름에 포함되는 경우 더 긴 이름을 우선
    if len(found)>1:
        branches={c for c in found if "지원" in COURTS[c]}
        if len(branches)==1:
            return next(iter(branches))
    return next(iter(found)) if len(found)==1 else None

def resolve_key(r, known, by_case):
    court=r.get("court_code") or ""
    cs=r["case_number"]
    item=str(r.get("item_number") or "1")
    if not r.get("item_explicit",True):
        cands=[k for k in by_case.get(cs,[]) if not court or k.split("|")[0]==court]
        if len(cands)==1:
            return cands[0]
        if len(cands)>1:
            return None
    if not court:
        # 법원 없는 자료는 같은 사건번호만으로 연결하지 않는다.
        # 주소까지 일치하는 후보가 하나일 때만 연결한다.
        addr=normalize_address(r.get("address_norm") or r.get("address_raw") or "")
        if not addr:
            return None
        cands=[]
        for k in by_case.get(cs,[]):
            if k.split("|")[2]!=item:
                continue
            other=known.get(k)
            if other is None:
                continue
            oa=normalize_address(other.get("address_norm") or other.get("address_raw") or "")
            if oa and oa==addr:
                cands.append(k)
        if len(cands)==1:
            return cands[0]
        return None
    return f"{court}|{cs}|{item}"

def compact(r):
    return {k:v for k,v in r.items() if v is not None and v!=""}

def merge_record(old,new):
    """시간순으로 병합. 빈 값은 기존 값을 지우지 않는다."""
    if old is None:
        return dict(new)
    out=dict(old)
    old_date=old.get("auction_date") or ""
    new_date=new.get("auction_date") or ""
    # 뒤늦게 복사된 과거 자료가 더 늦은 매각기일의 현재 정보를 덮지 않게 한다.
    if old_date and new_date and new_date<old_date:
        for f,v in new.items():
            if f in ("status","sale_result","winning_bid","winning_date","bidder_count",
                     "appraisal_value","min_bid","fail_count","auction_date"):
                continue
            if v not in (None,"") and out.get(f) in (None,""):
                out[f]=v
        if old.get("lat") is None and new.get("lat") is not None:
            out.update(lat=new["lat"],lng=new["lng"],coord_precision=new.get("coord_precision"))
        return out

    changed_round=bool(old_date and new_date and new_date>old_date)
    if changed_round:
        out["winning_bid"]=None
        out["winning_date"]=None
        out["sale_result"]=None
        if not new.get("status"):
            out["status"]=None

    for f,v in new.items():
        if v in (None,""):
            continue
        if f in ("lat","lng","coord_precision","source"):
            continue
        # 한 물건에 여러 목적물 행이 있을 수 있다. 이미 있는 대표 주소는 유지한다.
        if f in ("address_norm","address_raw") and old.get("address_norm"):
            continue
        out[f]=v
    if new.get("lat") is not None and new.get("lng") is not None:
        if old.get("lat") is None or old.get("lng") is None:
            out.update(lat=new["lat"],lng=new["lng"],coord_precision=new.get("coord_precision") or "exact")
        elif old.get("coord_precision")!="exact" and new.get("coord_precision")=="exact":
            out.update(lat=new["lat"],lng=new["lng"],coord_precision="exact")
    if new.get("status")=="진행" and not changed_round and old.get("status") in ("낙찰","유찰","취소","취하","변경","정지") and old_date==new_date:
        # 같은 매각기일의 확정 결과를 단순 일정 목록이 되돌리지 않는다.
        out["status"]=old["status"]
    return out


_merge_record_before_court_priority = merge_record

def merge_record(old,new):
    """병합 뒤에도 확인된 최신 법원 값을 유지한다. 다른 출처는 법원 값을 덮지 않는다."""
    out=_merge_record_before_court_priority(old,new)
    if old is None:
        return out
    incoming=new.get("court_priority") if isinstance(new.get("court_priority"),dict) else None
    existing=old.get("court_priority") if isinstance(old.get("court_priority"),dict) else None
    cp=existing
    if incoming:
        if not cp or (incoming.get("auction_date") or "") >= (cp.get("auction_date") or ""):
            cp=incoming
    if not cp:
        return out
    court_date=cp.get("auction_date") or ""
    out["court_priority"]=cp
    fields=cp.get("fields") or {}
    trusted={}
    for name,e in fields.items():
        if isinstance(e,dict) and e.get("source") in ("court_schedule","court_results"):
            trusted[name]=e
    if "auction_date" in trusted:
        out["auction_date"]=court_date
        if (old.get("auction_date") or "") and court_date>(old.get("auction_date") or ""):
            for name in ("winning_bid","winning_date","sale_result"):
                out[name]=new.get(name) if (new.get("auction_date") or "")==court_date else None
    for name in ("min_bid","appraisal_value","winning_bid"):
        if name in trusted:
            out[name]=trusted[name]["value"]
    if "address" in trusted and trusted["address"].get("value"):
        ad=trusted["address"]["value"]
        out["address_norm"]=ad
        if "address_raw" in new and new.get("court_priority")==cp:
            out["address_raw"]=new["address_raw"]
        elif old.get("address_norm")==ad:
            out["address_raw"]=old.get("address_raw") or ad
        else:
            out["address_raw"]=ad
    if "location" in trusted:
        e=trusted["location"]
        c=e.get("value")
        if isinstance(c,list) and len(c)==2:
            out.update(lat=c[0],lng=c[1],coord_precision=e.get("precision") or "exact")
        elif c is None:
            out.update(lat=None,lng=None,coord_precision="pending")
    return out

def load_known(data_dir):
    data_dir=Path(data_dir)
    known={}
    p=data_dir/"db_ready_auction_items.csv"
    if p.exists():
        with open(p,encoding="utf-8-sig",newline="") as f:
            for r in csv.DictReader(f):
                item=str(r.get("item_number") or "1")
                try:item=str(int(float(item)))
                except ValueError:pass
                k=f"{r.get('court_code','').strip()}|{r.get('case_number','').strip()}|{item}"
                known[k]=r
    return known

def atomic_json(path,obj):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name("."+path.name+".tmp")
    tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=1),encoding="utf-8")
    os.replace(tmp,path)

# 기존 기본 CSV(2026-12-25 03:19 KST) 생성 시각
BASE_TIME="2026-12-25T03:19:59+09:00"

def collect(roots,data_dir,today=None,cache_path=None,output_name="auction_collected.jsonl"):
    today=today or dt.datetime.now(KST).date().isoformat()
    data_dir=Path(data_dir)
    known=load_known(data_dir)
    by_case=collections.defaultdict(list)
    for k in known:
        by_case[known[k]["case_number"]].append(k)

    cache={}
    if cache_path and Path(cache_path).exists():
        try:
            with gzip.open(cache_path,"rt",encoding="utf-8") as f:
                cache=json.load(f)
        except (OSError,ValueError,EOFError):
            cache={}
    new_cache={}
    files=[]
    errors=[]
    hashes={}
    for p in discover(roots):
        try:
            st=p.stat()
            if st.st_size<10 or st.st_size>150_000_000:
                continue
            sig=[st.st_mtime_ns,st.st_size,3]
            if p.suffix.lower() in (".csv",".tsv"):
                sig=[st.st_mtime_ns,st.st_size,4]  # 기일내역 행 제외 규칙 적용
            # SQLite WAL 변경도 감지
            wal=Path(str(p)+"-wal")
            if wal.exists():
                ws=wal.stat();sig += [ws.st_mtime_ns,ws.st_size]
            ent=cache.get(str(p))
            if ent and ent.get("sig")==sig:
                rows=ent["rows"]
            else:
                rows=[]
                for r in read_file(p):
                    # 주소도 좌표도 결과도 없는 수집 대기열/로그는 물건 자료로 취급하지 않는다.
                    if is_substantive(r) or r.get("lat") is not None or r.get("sale_result") or r.get("status") in ("취소","취하","정지","기각"):
                        rows.append(compact(r))
            new_cache[str(p)]={"sig":sig,"rows":rows}
            if rows:
                files.append((p,rows))
        except Exception as ex:
            errors.append({"path":str(p),"error":type(ex).__name__})

    if cache_path:
        cp=Path(cache_path);cp.parent.mkdir(parents=True,exist_ok=True)
        tmp=cp.with_name("."+cp.name+".tmp")
        with gzip.open(tmp,"wt",encoding="utf-8",compresslevel=1) as f:
            json.dump(new_cache,f,ensure_ascii=False,separators=(",",":"))
        os.replace(tmp,cp)

    # 법원코드가 없는 새 자료도 다른 자료에서 유일하게 확인되면 연결한다.
    indexed={cs:set(v) for cs,v in by_case.items()}
    for p,rows in files:
        for r in rows:
            if r.get("court_code") and is_substantive(r):
                cs=r["case_number"]
                k=f"{r['court_code']}|{cs}|{r['item_number']}"
                seen=indexed.setdefault(cs,set())
                if k not in seen:
                    seen.add(k)
                    by_case[cs].append(k)

    file_courts={str(p):court_from_filename(p) for p,_ in files}
    events=[]
    derived_events=[]
    unresolved=set()
    source_keys=collections.defaultdict(set)
    source_files=collections.defaultdict(set)
    source_latest={}
    today_keys=set()
    today_sources=collections.defaultdict(set)
    derived_today=set()
    for p,rows in files:
        g=group_name(p)
        derived=is_derived(p)
        for r in rows:
            if not r.get("court_code"):
                fc=file_courts.get(str(p))
                if fc:
                    r=dict(r)
                    r["court_code"]=fc
                    r["court_name"]=COURTS[fc]
            k=resolve_key(r,known,by_case)
            if not k:
                if is_substantive(r):
                    unresolved.add((r.get("court_code",""),r["case_number"],r["item_number"]))
                continue
            t=r.get("observed_at") or ""
            (derived_events if derived else events).append((t,str(p),k,r))
            source_keys[g].add(k)
            source_files[g].add(str(p))
            if t>source_latest.get(g,""):
                source_latest[g]=t
            if t[:10]==today:
                if derived:
                    derived_today.add(k)
                else:
                    today_keys.add(k)
                    today_sources[g].add(k)

    events.sort(key=lambda e:(e[0],e[1]))
    derived_events.sort(key=lambda e:(e[0],e[1]))

    merged={}
    # 이전 실행에서 반영한 물건은 원본이 일시적으로 없어도 유지한다.
    previous=data_dir/"incoming"/output_name
    if previous.exists():
        with open(previous,encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r=json.loads(line)
                    merged[r["case_key"]]=r

    def base_record(k):
        b=dict(known[k])
        b["lat"]=_num(b.get("lat"))
        b["lng"]=_num(b.get("lng"))
        b["is_real_estate"]=str(b.get("is_real_estate","")).lower()=="true"
        b["observed_at"]=BASE_TIME
        return b

    def fill(old,new):
        out=dict(old)
        different_round=(old.get("auction_date") and new.get("auction_date")
                         and old.get("auction_date")!=new.get("auction_date"))
        for f,v in new.items():
            if f in ("lat","lng","coord_precision","observed_at","source"):
                continue
            if different_round and f in ("status","sale_result","winning_bid","winning_date","bidder_count",
                                         "appraisal_value","min_bid","fail_count","auction_date"):
                continue
            if out.get(f) in (None,"") and v not in (None,""):
                out[f]=v
        if (out.get("lat") is None or out.get("lng") is None) and new.get("lat") is not None and new.get("lng") is not None:
            out.update(lat=new["lat"],lng=new["lng"],coord_precision=new.get("coord_precision") or "exact")
        return out

    for derived,seq in ((False,events),(True,derived_events)):
        for t,p,k,r in seq:
            court,cs,item=k.split("|")
            rr=dict(r)
            rr.update(court_code=court,court_name=COURTS.get(court,""),case_number=cs,item_number=item)
            if k not in merged:
                if k in known:
                    merged[k]=base_record(k)
                elif is_substantive(rr):
                    merged[k]=rr
                    continue
                else:
                    continue
            old=merged[k]
            if derived:
                merged[k]=fill(old,rr)
            elif k in known and t<=BASE_TIME:
                merged[k]=fill(old,rr)
            elif old.get("observed_at") and t<old["observed_at"]:
                merged[k]=fill(old,rr)
            else:
                merged[k]=merge_record(old,rr)

    output=[]
    for k in sorted(merged):
        r=dict(merged[k])
        r["case_key"]=k
        re_value=r.get("is_real_estate")
        r["is_real_estate"]="false" if str(re_value).lower()=="false" else "true"
        output.append(compact(r))

    accepted=set(merged)
    sources=[]
    for g in sorted(source_keys):
        ks=source_keys[g]
        sources.append({
            "source":g,"files":len(source_files[g]),"latest_observed_at":source_latest.get(g),
            "items":len(ks),"accepted":len(ks&accepted),
            "today":len(today_sources.get(g,set())),
        })
    return {
        "items":output,
        "today":today,
        "today_keys":sorted(today_keys),
        "today_derived_only":len(derived_today-today_keys),
        "sources":sources,
        "source_keys":{g:sorted(v) for g,v in source_keys.items()},
        "unresolved":[list(x) for x in sorted(unresolved)],
        "errors":errors,
        "files_scanned":len(new_cache),
        "files_with_items":len(files),
    }

def save_collection(result,data_dir,output_name="auction_collected.jsonl"):
    data_dir=Path(data_dir)
    inc=data_dir/"incoming"
    inc.mkdir(parents=True,exist_ok=True)
    target=inc/output_name
    if output_name=="auction_collected.jsonl" and data_dir.resolve()==Path("/workspace/bidguard-shared/ops/naver_auction_map/data"):
        import sys, datetime
        pipe="/workspace/bidguard-shared/ops/daily_morning_pipeline"
        if pipe not in sys.path:
            sys.path.insert(0,pipe)
        import dropped_schedule
        kept, _ = dropped_schedule.apply(datetime.datetime.now(KST).date().isoformat(), result["items"])
        result=dict(result, items=kept)
    content="".join(json.dumps(r,ensure_ascii=False,sort_keys=True,separators=(",",":"))+"\n" for r in result["items"])
    changed=not target.exists() or target.read_text(encoding="utf-8")!=content
    if changed:
        tmp=inc/("."+output_name+".tmp")
        tmp.write_text(content,encoding="utf-8")
        os.replace(tmp,target)
    manifest={k:v for k,v in result.items() if k not in ("items","source_keys")}
    manifest["generated_at"]=dt.datetime.now(KST).isoformat(timespec="seconds")
    manifest_name="collection_manifest.json" if output_name=="auction_collected.jsonl" else output_name.replace(".jsonl","_manifest.json")
    atomic_json(data_dir/manifest_name,manifest)
    return changed

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--data-dir",default=str(Path(__file__).resolve().parent/"data"))
    ap.add_argument("--root",action="append",default=[])
    ap.add_argument("--today")
    ap.add_argument("--cache")
    ap.add_argument("--audit-output")
    a=ap.parse_args()
    res=collect(a.root,a.data_dir,a.today,a.cache)
    if a.audit_output:
        atomic_json(a.audit_output,res)
        print(json.dumps({"items":len(res["items"]),"today":len(res["today_keys"]),"files":res["files_with_items"],"unresolved":len(res["unresolved"]),"errors":len(res["errors"])},ensure_ascii=False))
    else:
        changed=save_collection(res,a.data_dir)
        print(json.dumps({"changed":changed,"items":len(res["items"]),"today":len(res["today_keys"])},ensure_ascii=False))

if __name__=="__main__":
    main()
