#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""법원경매 정보 수집 운영백서 — 경매 일정표 생성기.

  python3 build_schedule.py --date YYYY-MM-DD [--days 14] [--out DIR]
  python3 build_schedule.py --date YYYY-MM-DD --check TASK_ID [봇이름] [법원코드]

- 법원 사이트에 접속하지 않는다. 이미 저장된 원자료만 읽는다.
- 입력(날짜마다 수집 시각이 가장 늦은 원자료를 고른다. 시각이 같으면 아래 순서):
  1) 새벽 파이프라인 매각기일 갱신 스냅샷(읽기만 함)
     ops/daily_morning_pipeline/snapshots/ , ops/daily_morning_pipeline/central/<날짜>/schedule.json
  2) ops/top100_daily_refresh_*/raw_schedule/*/
  3) ops/first_round_top100/raw_schedule_ext/*/
  4) ops/schedule_2w_*/raw_schedule/*/ , ops/schedule_2w_*/raw_60courts_*.csv
- 물건 수 = (법원코드, 사건번호, 물건번호, 매각기일) 고유 건수. 목적물 행이 여러 개여도 1건.
- 출력: schedule_<날짜>.json, schedule_<날짜>.md, 기준일이 오늘이면 schedule_today.json
"""
import argparse, collections, csv, datetime as dt, hashlib, json, os, re, sys
from pathlib import Path

OPS = Path(os.environ.get("BIDGUARD_OPS", "/workspace/bidguard-shared/ops"))
HERE = Path(__file__).resolve().parent
KST = dt.timezone(dt.timedelta(hours=9))
WEEKDAY = "월화수목금토일"


def norm_date(s):
    s = str(s or "").strip()
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    return None


def parse_ts(s):
    if not s or not isinstance(s, str):
        return None
    s = s.strip().replace(" KST", "").replace("T", " ")[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def mtime(p):
    return dt.datetime.fromtimestamp(Path(p).stat().st_mtime)


def read_json(p):
    with open(p, encoding="utf-8-sig") as f:
        return json.load(f)


def rows_of(obj):
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        for k in ("rows", "items", "records", "schedule", "data"):
            if isinstance(obj.get(k), list):
                return obj[k]
    return []


def row_fields(r):
    if not isinstance(r, dict):
        return None
    court = r.get("boCd") or r.get("court_code") or r.get("법원코드")
    case = r.get("srnSaNo") or r.get("case_no") or r.get("사건번호") or r.get("saNo")
    item = r.get("maemulSer", r.get("item_no", r.get("물건번호")))
    sale = norm_date(r.get("maeGiil") or r.get("sale_date") or r.get("매각기일"))
    if not court or not case or item in (None, "") or not sale:
        return None
    return str(court), str(case).strip(), str(item).strip(), sale


class Source:
    def __init__(self, path, kind, priority):
        self.path = str(path)
        self.kind = kind
        self.priority = priority
        self.items = collections.defaultdict(set)
        self.covered = set()
        self.observed = None

    def add_range(self, rng, explicit_list=False):
        if not isinstance(rng, list) or not rng:
            return
        if explicit_list:
            self.covered.update(x for x in (norm_date(v) for v in rng) if x)
            return
        a, b = norm_date(rng[0]), norm_date(rng[-1])
        if a and b:
            d = dt.date.fromisoformat(a)
            while d <= dt.date.fromisoformat(b):
                self.covered.add(d.isoformat())
                d += dt.timedelta(days=1)

    def add_obj(self, obj):
        if isinstance(obj, dict):
            if isinstance(obj.get("covered_dates"), list):
                self.add_range(obj["covered_dates"], True)
            elif isinstance(obj.get("range") or obj.get("date_range"), list):
                self.add_range(obj.get("range") or obj.get("date_range"))
        for r in rows_of(obj):
            rf = row_fields(r)
            if rf:
                self.items[rf[3]].add(rf[:3])
                self.covered.add(rf[3])


def load_files(files, path, kind, priority):
    src = Source(path, kind, priority)
    times = []
    for f in sorted(files):
        f = Path(f)
        if f.suffix.lower() == ".csv":
            import csv as _csv
            with open(f, encoding="utf-8-sig", newline="") as fh:
                for r in _csv.DictReader(fh):
                    rf = row_fields(r)
                    if rf:
                        src.items[rf[3]].add(rf[:3])
                        src.covered.add(rf[3])
            times.append(mtime(f))
            continue
        try:
            obj = read_json(f)
        except Exception:
            continue
        t = None
        if isinstance(obj, dict):
            t = parse_ts(obj.get("collected_at") or obj.get("generated_at") or obj.get("snapshot_at"))
        times.append(t or mtime(f))
        src.add_obj(obj)
    src.observed = max(times) if times else None
    return src


def discover(ops):
    out = []
    pipe = ops / "daily_morning_pipeline"
    snap = pipe / "snapshots"
    if snap.is_dir():
        top = [p for p in snap.iterdir() if p.is_file() and p.suffix.lower() in (".json", ".csv")]
        if top:
            out.append(load_files(top, snap, "pipeline_snapshot", 0))
        for sub in sorted(p for p in snap.iterdir() if p.is_dir()):
            out.append(load_files([p for p in sub.rglob("*") if p.suffix.lower() in (".json", ".csv")], sub, "pipeline_snapshot", 0))
    central = pipe / "central"
    if central.is_dir():
        for f in sorted(central.glob("*/schedule.json")):
            out.append(load_files([f], f, "pipeline_snapshot", 0))
    for pat, kind, pr in (("top100_daily_refresh_*/raw_schedule/*", "raw_schedule", 1),
                          ("first_round_top100/raw_schedule_ext/*", "raw_schedule", 2),
                          ("schedule_2w_*/raw_schedule/*", "raw_schedule", 3)):
        for d in sorted(ops.glob(pat)):
            if d.is_dir():
                out.append(load_files(list(d.glob("*.json")), d, kind, pr))
    for f in sorted(ops.glob("schedule_2w_*/raw_60courts_*.csv")):
        if "results" not in f.name:
            out.append(load_files([f], f, "csv", 4))
    return [s for s in out if s.covered]


def load_roster(ops):
    p = ops / "court_access_guide" / "court_bot_roster.json"
    roster = {}
    if p.exists():
        for b in read_json(p).get("bots", []):
            roster[b["court_code"]] = {"num": int(b["num"]), "court_name": b["court_name"], "bot_name": b["bot_name"]}
    return roster


def load_active(ops):
    p = ops / "daily_morning_pipeline" / "active_court_bots.json"
    if not p.exists():
        return None, set()
    d = read_json(p)
    return d, {b["court_code"] for b in d.get("active_bots", [])}


def add_days(d, n):
    return (dt.date.fromisoformat(d) + dt.timedelta(days=n)).isoformat()


# 하루 시각표(계획). 단계별 시각 배분은 실측 전 계획값이다.
TIMETABLE = [
    ("06:00", "06:40", "1차", "전 법원 매각기일 확인·갱신(오늘~D+14). 직전 스냅샷과 비교해 바뀐 것만 기록", "새벽 파이프라인 단일 직렬 실행기(지휘자 봇 관리)", "법원 접속 IP 1곳. 같은 공인 IP 법원 프로세스 1개", "ops/daily_morning_pipeline/snapshots/ , central/<날짜>/stages.json", True),
    ("06:40", "07:10", "2차", "전 영업일 매각결과(낙찰가) 확인. 전 영업일에 매각기일이 있던 법원만, 피코2 없이 조회", "단일 직렬 실행기 → 해당 법원봇이 저장 결과 검수", "법원 접속 IP 1곳(1차와 같은 잠금)", "ops/auction_dual_15d/winning_bids/winning_bids_<매각일>.json", True),
    ("07:10", "07:20", "3차", "각 봇·수집기 업무 배당(schedule_today.json 생성·확인)", "수2호(일정표) · 지휘자 봇(배당)", "법원 접속 없음", "ops/operating_principles/schedule/schedule_today.json , ops/daily_morning_pipeline/central/<날짜>/controller_assignments.json", False),
    ("07:20", "07:35", "4차", "변경·기각·취소 물건 조회(갱신 결과와 직전 스냅샷 차이, 바뀐 것만)", "단일 직렬 실행기 + 담당 법원봇 확인", "법원 접속 IP 1곳", "ops/daily_morning_pipeline/diffs/ , central/<날짜>/diff/<법원코드>.jsonl", True),
    ("07:35", "07:50", "5차", "당일 경매 물건의 문건·송달 내역, 기일 변경, 추가 서류 접수 점검(바뀐 것만)", "단일 직렬 실행기 + 담당 법원봇 확인", "법원 접속 IP 1곳", "ops/daily_morning_pipeline/docs_delta/", True),
    ("07:50", "08:00", "반영", "매각기일·매각결과·변경 사항을 BIDGUARD 서비스(지도·관제기)에 반영. 08:00 전 완료", "수2호(지도) · 지휘자 봇(관제기)", "법원 접속 없음", "ops/daily_morning_pipeline/publish/ , ops/naver_auction_map/data/incoming/", False),
    ("08:00", "09:00", "낮", "법원봇 2차 비교: 전 영업일 낙찰 결과와 1차 권장가 비교, 오차가 낙찰가의 10% 이상이면 강화 분석", "활성 법원봇(서울중앙부터)", "법원 접속 없음. 사무실 여유 PC 백그라운드", "ops/court_bid_recommendation/round2/<매각일>/<법원코드>.jsonl", False),
    ("09:00", "12:00", "낮", "D-7 1차 권장 입찰가 작성, D-1 1차 권장가 갱신 / 수집기: D-14까지 기본 정보(목록·문서접수내역·송달내역·현황조사서), 피코2: 감정평가서·등기부", "활성 법원봇 / 수집기 PC · 피코2 수집기", "수집기는 PC 운영 기준대로 배정. 법원봇은 법원 접속 없음", "ops/court_bid_recommendation/round1/<매각일>/ , ops/auction_dual_15d/", None),
    ("12:00", "13:00", "낮", "감독기 상태 확인(메모리·디스크·전원). 일정표에 없는 새 작업은 시작하지 않음", "수집기 감독기·하드웨어 감독기", "-", "hardware_supervisor 기록", False),
    ("13:00", "18:00", "낮", "진행 물건 문건·송달·접수 변경 수시 확인(저장 자료 비교) / 매체 언급 하루 1회 조회(영상·기사·유튜버·X·부동산 광고) / 늦게 올라온 매각결과 확인(미게시 법원만)", "활성 법원봇 / 단일 직렬 실행기(지연 결과)", "법원봇 작업은 사무실 여유 PC 백그라운드, 법원 비접속", "ops/daily_morning_pipeline/court_bots/<날짜>/<법원코드>/", None),
    ("18:00", "22:00", "저녁", "ChatGPT 검수, Claude 특이 낙찰 동향 기사 후보 / 22:00 보고 자료 정리", "지휘자 봇(ChatGPT·Claude 연계) / 수2호", "법원 접속 없음", "ops/court_bid_recommendation/review_queue/ , article_candidates/", False),
    ("22:00", "22:30", "저녁", "22:00 수행률 보고: 1.원칙 준수 여부 2.성취율 3.반성 4.개선과 프로그램 업데이트", "수2호", "법원 접속 없음", "ops/operating_principles/daily_report/<날짜>.md", False),
    ("22:30", "06:00", "밤", "일정표에 적힌 야간 작업만. 프로그램 버전업은 PC별 지정 정시 하루 1회, 긴급 여부는 6시간마다 확인", "수집기 PC 감독기", "PC 운영 기준대로", "ops/operating_principles/schedule/schedule_<날짜>.json", None),
]


def lookup(d, sources, active):
    cands = [s for s in sources if d in s.covered]
    if not cands:
        return None
    cands.sort(key=lambda s: (s.observed or dt.datetime.min, -s.priority), reverse=True)
    s = cands[0]
    by_court = collections.Counter(k[0] for k in s.items.get(d, set()))
    return {"status": "confirmed", "item_count": sum(by_court.values()),
            "courts": [{"court_code": c, "court_bot_active": c in active, "item_count": n} for c, n in by_court.items()]}

def build(date, days, ops):
    base = dt.date.fromisoformat(date)
    window = [(base + dt.timedelta(days=i)).isoformat() for i in range(days + 1)]
    sources = discover(ops)
    roster = load_roster(ops)
    active_doc, active = load_active(ops)

    day_info = {}
    for d in window:
        cands = [s for s in sources if d in s.covered]
        if not cands:
            day_info[d] = {"status": "확인 못 함", "court_count": None, "item_count": None, "courts": [], "source": None,
                           "note": "저장된 원자료 가운데 이 날짜를 조회한 것이 없음"}
            continue
        cands.sort(key=lambda s: (s.observed or dt.datetime.min, -s.priority), reverse=True)
        s = cands[0]
        by_court = collections.Counter(k[0] for k in s.items.get(d, set()))
        courts = []
        for code, n in by_court.items():
            r = roster.get(code, {})
            courts.append({"court_code": code, "court_name": r.get("court_name", "명단 외 법원"),
                           "roster_num": r.get("num"), "bot_name": r.get("bot_name"), "item_count": n,
                           "court_bot_active": code in active})
        courts.sort(key=lambda c: (c["roster_num"] or 999, c["court_code"]))
        older = []
        for o in cands[1:]:
            n = len(o.items.get(d, set()))
            if n != sum(by_court.values()):
                older.append({"path": o.path, "observed_at": o.observed.strftime("%Y-%m-%d %H:%M:%S") if o.observed else None, "item_count": n})
        day_info[d] = {"status": "confirmed", "court_count": len(courts), "item_count": sum(by_court.values()),
                       "courts": courts,
                       "source": {"path": s.path, "kind": s.kind,
                                  "observed_at": s.observed.strftime("%Y-%m-%d %H:%M:%S") + " KST" if s.observed else None},
                       "other_sources_with_different_count": older}

    tasks = []

    def add(day, stage, work, courts, owner, output, access, time=None, basis=None):
        n = len([t for t in tasks if t["date"] == day]) + 1
        tasks.append({"task_id": f"{day}-{stage}-{n:02d}", "date": day, "time": time, "stage": stage, "work": work,
                      "courts": courts, "owner": owner, "court_site_access": access, "output_path": output, "basis": basis})

    for d in window:
        info = day_info[d]
        for (t0, t1, stage, work, owner, pc, outp, access) in TIMETABLE[:6]:
            if stage == "2차":
                prev = add_days(d, -1)
                pi = day_info.get(prev) or lookup(prev, sources, active)
                if pi and pi["status"] == "confirmed":
                    cs = [c["court_code"] for c in pi["courts"]]
                    w = work + (f" (대상 매각일 {prev}, 법원 {len(cs)}곳)" if cs else f" (대상 매각일 {prev}: 매각기일 법원 0곳 → 조회 없음)")
                else:
                    cs = []
                    w = work + f" (대상 매각일 {prev}: 일정 확인 못 함)"
                add(d, stage, w, cs, owner, outp.replace("<날짜>", d).replace("<매각일>", prev), access, f"{t0}-{t1}", prev)
                continue
            cs = []
            if stage == "5차" and info["status"] == "confirmed":
                cs = [c["court_code"] for c in info["courts"]]
            w = work
            if stage == "5차" and info["status"] == "confirmed" and info["item_count"] == 0:
                w = work + " (당일 매각기일 법원 0곳 → 대상 없음)"
            add(d, stage, w, cs, owner, outp.replace("<날짜>", d), access, f"{t0}-{t1}")
        for target, label in ((add_days(d, 7), "D-7 1차 권장 입찰가 작성"), (add_days(d, 1), "D-1 1차 권장 입찰가 갱신")):
            ti = day_info.get(target) or (lookup(target, sources, active) if target > window[-1] else None)
            if ti is not None and ti.get("status") != "confirmed":
                ti = None
            if ti is None:
                if target <= window[-1]:
                    add(d, "권장가", f"{label}: 대상 매각일 {target} 일정 확인 못 함 → 일정 확인 뒤 결정", [], "중앙(지휘자 봇) 초안 · 활성 법원봇 보강",
                        f"ops/court_bid_recommendation/round1/{target}/", False, "09:00-12:00", target)
                continue
            if ti["item_count"] > 0:
                cs = [c["court_code"] for c in ti["courts"]]
                act = [c["court_code"] for c in ti["courts"] if c["court_bot_active"]]
                add(d, "권장가", f"{label} (대상 매각일 {target}, {ti['item_count']}건). 법원봇 보강은 활성 법원봇만: {', '.join(act) if act else '해당 없음'}",
                    cs, "중앙(지휘자 봇) 초안 · 활성 법원봇 보강", f"ops/court_bid_recommendation/round1/{target}/", False, "09:00-12:00", target)
        prev = add_days(d, -1)
        pi = day_info.get(prev) or lookup(prev, sources, active)
        if pi and pi["status"] == "confirmed" and pi["item_count"] > 0:
            cs = [c["court_code"] for c in pi["courts"]]
            act = [c["court_code"] for c in pi["courts"] if c["court_bot_active"]]
            add(d, "2차비교", f"전 영업일 {prev} 낙찰 결과와 1차 권장가 비교, 오차가 낙찰가의 10% 이상이면 강화 분석. 법원봇 수행은 활성 법원봇만: {', '.join(act) if act else '해당 없음'}",
                cs, "활성 법원봇 → ChatGPT 검수 → Claude 기사 후보", f"ops/court_bid_recommendation/round2/{prev}/", False, "08:00-09:00", prev)
        add(d, "문건수시", "진행 중인 모든 물건의 문건·송달·접수 변경 수시 확인(저장된 수집 자료 비교, 바뀐 것만)", sorted(active),
            "활성 법원봇", f"ops/daily_morning_pipeline/court_bots/{d}/<법원코드>/changes_review.jsonl", False, "수시")
        add(d, "매체", "담당 법원 진행 물건 관련 영상·기사·유튜버·X(트위터)·부동산 광고 언급 하루 1회 조회", sorted(active),
            "활성 법원봇", f"ops/daily_morning_pipeline/court_bots/{d}/<법원코드>/media_mentions.jsonl", False, "13:00-18:00")
        add(d, "수집", "D-14까지 진행 물건 기본 정보(목록 정보·문서접수내역·송달내역·현황조사서) 수집. 15일 이중 수집: 백그라운드 수집기=기본 정보, 피코2=감정평가서·등기부. 법원 실패 물건은 반복하지 않고 외부 업체로 넘김",
            [], "수집기 PC · 피코2 수집기 · 외부 업체 수집기(2호 lg15 등)", "ops/auction_dual_15d/", None, "09:00-18:00")
        add(d, "보고", "22:00 수행률 보고(1.원칙 준수 여부 2.성취율 3.반성 4.개선과 프로그램 업데이트)", [], "수2호",
            f"ops/operating_principles/daily_report/{d}.md", False, "22:00")

    now = dt.datetime.now(KST)
    doc = {
        "schema_version": "1.0",
        "document": "BIDGUARD 경매 일정표 (schedule_today 형식)",
        "date": date,
        "timezone": "Asia/Seoul",
        "generated_at": now.isoformat(timespec="seconds"),
        "generator": "ops/operating_principles/schedule/build_schedule.py",
        "rule": "일정표에 없는 일은 봇들이 하지 않는다 (한영님 2026-12-29 11:43 KST)",
        "window": {"from": window[0], "to": window[-1], "days_ahead": days},
        "court_requests_made": 0,
        "active_court_bots": {
            "source": "ops/daily_morning_pipeline/active_court_bots.json",
            "present": active_doc is not None,
            "phase": active_doc.get("phase") if active_doc else None,
            "active_court_codes": sorted(active),
            "note": "법원봇 새 업무(권장가 1·2차, 문건·송달 변경, 매체 언급)는 활성 법원봇만 한다. 서울중앙부터 명단 순서대로 하나씩 늘린다.",
        },
        "days": [dict({"date": d, "weekday": WEEKDAY[dt.date.fromisoformat(d).weekday()], "offset": i}, **day_info[d],
                      tasks=[t["task_id"] for t in tasks if t["date"] == d]) for i, d in enumerate(window)],
        "tasks": tasks,
        "timetable": [{"start": a, "end": b, "stage": s, "work": w, "owner": o, "pc": p, "output_path": outp, "court_site_access": acc}
                      for (a, b, s, w, o, p, outp, acc) in TIMETABLE],
        "sources_considered": [{"path": s.path, "kind": s.kind,
                                "observed_at": s.observed.strftime("%Y-%m-%d %H:%M:%S") if s.observed else None,
                                "covered_dates_in_window": sorted(x for x in s.covered if x in set(window) or x == add_days(window[0], -1))}
                               for s in sources],
        "bot_check_procedure": [
            "1. 일을 시작하기 전에 ops/operating_principles/schedule/schedule_today.json 을 읽는다. date 가 오늘(KST)이 아니면 시작하지 않고 지휘자 봇을 통해 수2호에게 알린다.",
            "2. tasks 에서 owner 에 자기 이름(봇 이름·호기)이 들어간 작업만 고른다.",
            "3. 법원봇은 active_court_bots.active_court_codes 에 자기 법원코드가 있을 때만 법원봇 새 업무를 한다.",
            "4. 작업의 courts 가 비어 있지 않으면 그 법원만 처리한다.",
            "5. 목록에 없는 일은 하지 않는다. 필요해 보이면 지휘자 봇을 통해 일정 추가를 요청하고, 일정표에 들어간 뒤에 한다.",
            "6. court_site_access 가 false 인 작업에서는 법원 사이트에 접속하지 않는다.",
            "7. 끝낸 작업은 output_path 에 결과를 남기고 task_id 를 적는다. 22:00 수행률 보고는 이 기록으로 성취율을 센다.",
            "확인 명령: python3 build_schedule.py --date <오늘> --check <task_id> [봇이름] [법원코드]  (허용이면 종료코드 0, 아니면 3)",
        ],
    }
    doc["content_sha256"] = hashlib.sha256(json.dumps({k: v for k, v in doc.items() if k != "generated_at"}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return doc

def rel(p):
    try:
        return str(Path(p).relative_to(OPS))
    except ValueError:
        return str(p)


def short(name):
    return name.replace("지방법원", "").replace("본원", "").strip()


def to_md(doc):
    L = [f"# 경매 일정표 {doc['date']} (오늘부터 D+{doc['window']['days_ahead']})", "",
         f"- 생성: {doc['generated_at']} · `{doc['generator']}` · 법원 요청 {doc['court_requests_made']}회",
         f"- 규칙: **{doc['rule']}**"]
    ab = doc["active_court_bots"]
    L.append(f"- 활성 법원봇: {', '.join(ab['active_court_codes']) or '없음'} (단계 {ab['phase']}, `{ab['source']}`)")
    L.append("- 물건 수 = 법원·사건·물건·매각기일 고유 건수. 원자료에 없는 날짜는 「확인 못 함」.")
    L.append("")
    courts = {}
    for day in doc["days"]:
        for c in day["courts"]:
            courts[c["court_code"]] = c
    cols = sorted(courts.values(), key=lambda c: (c["roster_num"] or 999))
    L += ["## 날짜 × 법원 (물건 수)", "",
          "| 날짜 | 요일 | 상태 | 법원 수 | 물건 수 | " + " | ".join(f"{c['roster_num']:02d} {short(c['court_name'])}" for c in cols) + " | 원자료 |",
          "|---|---|---|---:|---:|" + "---:|" * len(cols) + "---|"]
    for day in doc["days"]:
        m = {c["court_code"]: c["item_count"] for c in day["courts"]}
        if day["status"] != "confirmed":
            row = [day["date"], day["weekday"], "확인 못 함", "-", "-"] + ["-"] * len(cols) + ["-"]
        else:
            src = day["source"]
            row = [day["date"], day["weekday"], "일정 있음" if day["item_count"] else "0건", str(day["court_count"]), f"{day['item_count']:,}"]
            row += [str(m[c["court_code"]]) if c["court_code"] in m else "" for c in cols]
            row += [f"{rel(src['path'])} ({src['observed_at']})"]
        L.append("| " + " | ".join(row) + " |")
    L.append("")
    diffs = [(day["date"], day.get("other_sources_with_different_count")) for day in doc["days"] if day.get("other_sources_with_different_count")]
    if diffs:
        L += ["이전 원자료와 물건 수가 다른 날짜(최신 원자료를 씀):", ""]
        for d, lst in diffs:
            L.append(f"- {d}: " + "; ".join(f"`{rel(x['path'])}` {x['observed_at']} → {x['item_count']:,}건" for x in lst))
        L.append("")
    L += ["## 날짜별 할 일", ""]
    for day in doc["days"]:
        L.append(f"### {day['date']} ({day['weekday']}) D+{day['offset']}")
        for t in doc["tasks"]:
            if t["date"] == day["date"]:
                tm = f" {t['time']}" if t["time"] else ""
                L.append(f"- `{t['task_id']}` [{t['stage']}{tm}] {t['work']} — 담당: {t['owner']} — 결과: `{t['output_path']}`")
        L.append("")
    L += ["## 하루 시각표 (계획)", "", "| 시각(KST) | 단계 | 할 일 | 담당 | PC | 결과물 | 법원 접속 |", "|---|---|---|---|---|---|---|"]
    for r in doc["timetable"]:
        acc = {True: "있음(IP당 1개)", False: "없음", None: "작업별"}[r["court_site_access"]]
        L.append(f"| {r['start']}–{r['end']} | {r['stage']} | {r['work']} | {r['owner']} | {r['pc']} | `{r['output_path']}` | {acc} |")
    L += ["", "## 봇 확인 절차", ""] + [f"- {s}" for s in doc["bot_check_procedure"]]
    L += ["", "## 참고한 원자료", ""]
    for s in doc["sources_considered"]:
        L.append(f"- `{rel(s['path'])}` ({s['kind']}, 수집 {s['observed_at']}) — 날짜: {', '.join(s['covered_dates_in_window']) or '-'}")
    L.append("")
    return "\n".join(L)


def check(schedule_path, bot, court_code, task_id, today):
    doc = read_json(schedule_path)
    if doc.get("date") != today:
        return False, [f"일정표 날짜 {doc.get('date')} 가 오늘 {today} 와 다름"]
    t = next((x for x in doc["tasks"] if x["task_id"] == task_id), None)
    if t is None:
        return False, [f"task_id {task_id} 가 일정표에 없음 → 하지 않는다"]
    reasons = []
    if bot and bot not in t["owner"]:
        reasons.append(f"담당({t['owner']})에 '{bot}' 없음")
    if court_code:
        if t["courts"] and court_code not in t["courts"]:
            reasons.append(f"작업 대상 법원에 {court_code} 없음")
        if t["stage"] in ("권장가", "2차비교", "매체", "문건수시") and court_code not in doc["active_court_bots"]["active_court_codes"]:
            reasons.append(f"{court_code} 는 활성 법원봇이 아님(확대 전)")
    return (not reasons), reasons or ["허용"]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", required=True)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--out", default=str(HERE))
    ap.add_argument("--ops", default=str(OPS))
    ap.add_argument("--check", nargs="+", metavar="ARG")
    ap.add_argument("--schedule")
    a = ap.parse_args()
    dt.date.fromisoformat(a.date)
    out = Path(a.out)
    if a.check:
        sp = Path(a.schedule) if a.schedule else out / f"schedule_{a.date}.json"
        ok, why = check(sp, a.check[1] if len(a.check) > 1 else None, a.check[2] if len(a.check) > 2 else None, a.check[0], a.date)
        print(json.dumps({"allowed": ok, "reasons": why}, ensure_ascii=False))
        sys.exit(0 if ok else 3)
    doc = build(a.date, a.days, Path(a.ops))
    out.mkdir(parents=True, exist_ok=True)
    jp = out / f"schedule_{a.date}.json"
    mp = out / f"schedule_{a.date}.md"
    jp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    mp.write_text(to_md(doc), encoding="utf-8")
    if a.date == dt.datetime.now(KST).date().isoformat():
        (out / "schedule_today.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {jp}\nwrote {mp}")
    for day in doc["days"]:
        print(day["date"], day["weekday"], day["status"], day["court_count"], day["item_count"],
              (day.get("source") or {}).get("path", ""))


if __name__ == "__main__":
    main()
