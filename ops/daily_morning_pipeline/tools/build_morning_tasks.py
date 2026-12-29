#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""저장된 자료로 활성 법원봇의 일일 작업 목록을 만든다. 네트워크·메시지·루틴 없음."""
import sys
sys.dont_write_bytecode = True
import argparse, collections, datetime as dt, json, re, os, hashlib
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
PIPE = HERE.parent
OPS0 = Path(os.environ.get("BIDGUARD_OPS", str(PIPE.parent)))
os.environ.setdefault("BIDGUARD_OPS", str(OPS0))
sys.path.insert(0, str(OPS0 / "court_bid_recommendation/tools"))
import common as c
import build_tasks as bid
from review import schema_errors

IGNORED_FIELDS = {"관심등록수", "관심등록", "조회수", "inqCnt", "gwansMulRegCnt", "interest_count", "view_count"}
URGENT = {"기일변경", "변경", "기각", "취소", "취하", "정지", "목록이탈"}
TERMINAL = {"기각", "취소", "취하"}
INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\U000e0000-\U000e007f]")

def at(date, hhmm):
    return f"{date}T{hhmm}:00+09:00"

def save_json(path, data, root):
    path = Path(path)
    if path.exists():
        old = c.read_json(path)
        clean = lambda d: {k: v for k, v in d.items() if k not in ("generated_at",)} if isinstance(d, dict) else d
        if clean(old) == clean(data):
            return
        c.archive(path, root)
    c.write_json(path, data)

def config(pipe):
    cfg = c.read_json(Path(pipe) / "pipeline_config.json")
    b = cfg["budget"]
    if any(not isinstance(v, int) or isinstance(v, bool) or v < 0 for v in b.values()):
        raise ValueError("요청량 배분은 0 이상의 정수여야 합니다.")
    if sum(b.values()) > min(360, cfg["daily_limit"]):
        raise ValueError("요청량 배분 합계가 하루 360페이지 또는 설정 한도를 넘습니다.")
    if b.get("3") != 0:
        raise ValueError("3차 업무 배당은 법원 요청 0페이지입니다.")
    return cfg

def choose_schedule(pipe, date, explicit=None):
    if explicit:
        return Path(explicit)
    candidates = [
        Path(pipe) / "snapshots" / f"schedule_{date}.json",
        Path(pipe) / "snapshots" / date / "schedule.json",
    ]
    for merged in candidates:
        if merged.exists():
            return merged
    return c.latest_schedule()

_CACHE = {}

def cached_json(path):
    path = Path(path)
    st = path.stat()
    k = (str(path), st.st_mtime_ns, st.st_size)
    if k not in _CACHE:
        if len(_CACHE) > 64:
            _CACHE.clear()
        _CACHE[k] = c.read_json(path)
    return _CACHE[k]

def load_schedule_input(path):
    """수2호 1차 스냅샷 또는 기존 권장가 도구가 읽는 일정 형식."""
    path = Path(path)
    if not (path.is_file() and path.name.startswith("schedule_") and path.suffix == ".json"):
        return c.load_schedule(path)
    data = cached_json(path)
    raw = data.get("items") or {}
    raw = list(raw.values()) if isinstance(raw, dict) else raw
    courts = c.roster()
    out = {}
    for r in raw:
        cc = str(r.get("court_code") or "")
        case = str(r.get("case_no") or "").strip()
        item = r.get("item_no")
        sale = r.get("sale_date_iso") or r.get("sale_date")
        if cc not in courts or not case or item is None or str(item).strip() == "" or not sale:
            continue
        sale = c.date_str(sale)
        t = str(r.get("sale_time") or "").strip()
        if t.isdigit():
            t = t.zfill(4)
            t = f"{t[:2]}:{t[2:]}" if len(t) == 4 else None
        elif not re.fullmatch(r"\d{2}:\d{2}", t):
            t = None
        addr = r.get("address") or ""
        k = c.key(cc, case, str(item), sale)
        out[k] = {
            "record_key": k, "court_code": cc, "법원": courts[cc]["court_name"],
            "사건번호": case, "물건번호": str(item).strip(), "매각기일": sale,
            "sale_time": t, "usage": r.get("usage") or "", "region": c.region_of(addr),
            "address": addr, "감정가": c.positive(r.get("appraisal")),
            "최저가": c.positive(r.get("min_price")), "min_price_field": "normalized",
            "fail_count": c.num(r.get("fail_count")), "risk_flags": c.risk_flags(r.get("remark")),
            "stop_code": str(r.get("stop_flag") or ""), "assigned_bot": courts[cc]["bot_name"],
            "source_refs": [str(path)],
        }
    return list(out.values())

def central_changes(pipe, d):
    """수2호 중앙 모듈의 날짜별 출력에서 법원별 변경분을 만든다."""
    pipe = Path(pipe)
    result = []

    def observed(data):
        try:
            return c.stamp(c.parse_time(data.get("observed_at"))) if data.get("observed_at") else at(d, "00:00")
        except ValueError:
            return at(d, "00:00")

    def add(path, data, r, stage, typ, field, before, after, sale, stable=False):
        cc = str(r.get("court_code") or "")
        case = str(r.get("case_no") or "").strip()
        item = r.get("item_no")
        if not cc or not case or item is None or str(item).strip() == "" or not sale:
            return
        sale = c.date_str(sale)
        item = str(item).strip()
        k = c.key(cc, case, item, sale)
        basis = [k, stage, typ, field, before, after]
        if not stable:
            basis.insert(0, d)
        h = hashlib.sha256(json.dumps(basis, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:24]
        rec = {
            "schema_version": "1.0", "record_type": "change", "date": d, "court_code": cc,
            "change_id": "auto-" + h, "stage": stage, "record_key": k,
            "case_no": case, "item_no": item, "sale_date": sale,
            "change_type": typ, "field": field, "before": before, "after": after,
            "detected_at": observed(data), "collector": "중앙 실행기",
            "source_url": None, "source_hash": None, "evidence_refs": [str(path)],
        }
        result.append((rec, str(path)))

    p = pipe / "diffs" / f"schedule_diff_{d}.json"
    if p.exists():
        data = cached_json(p)
        for r in data.get("added") or []:
            add(p, data, r, "1", "신규", "매각기일", None, r.get("sale_date"), r.get("sale_date"))
        # s1 부분 수집 보완 전에는 removed를 신뢰하지 않는다.
        for r in (data.get("removed") or []) if c.read_json(Path(pipe) / "pipeline_config.json").get("trust_removed") else []:
            add(p, data, r, "1", "목록이탈", "일정 목록", "목록에 있음", "목록에서 확인되지 않음", r.get("prev_sale_date"))
        for r in data.get("date_changed") or []:
            add(p, data, r, "1", "기일변경", "매각기일", r.get("prev_sale_date"), r.get("new_sale_date"), r.get("new_sale_date"))
        for r in data.get("status_changed") or []:
            add(p, data, r, "1", "변경", "진행 상태",
                {"stop_flag": r.get("prev_stop"), "status_item": r.get("prev_status")},
                {"stop_flag": r.get("new_stop"), "status_item": r.get("new_status")},
                r.get("sale_date"))

    p = pipe / "changes" / f"changes_{d}.json"
    if p.exists():
        data = cached_json(p)
        for r in data.get("records") or []:
            # 목록이탈·기일변경은 1차 변경분에서 이미 읽는다.
            if r.get("source") not in ("live_item_flag", "court_schedule", "court_hearing"):
                continue
            add(p, data, r, "4", "변경", "특수 상태 의심", None,
                {"event_type": r.get("event_type"), "confirmed": False},
                r.get("new_sale_date") or r.get("prev_sale_date"), stable=True)

    p = pipe / "docs_delta" / f"docs_delta_{d}.json"
    if p.exists():
        data = cached_json(p)
        snap = pipe / "snapshots" / f"schedule_{d}.json"
        representatives = {}
        if snap.exists():
            raw = cached_json(snap).get("items") or {}
            raw = raw.values() if isinstance(raw, dict) else raw
            for it in raw:
                ck = (str(it.get("court_code") or ""), str(it.get("case_no") or ""),
                      str(it.get("sale_date_iso") or ""))
                representatives.setdefault(ck, []).append(str(it.get("item_no") or ""))
        for r in data.get("deltas") or []:
            if r.get("change_kind") != "CHANGED":
                continue
            sale = c.date_str(r["sale_date"]) if r.get("sale_date") else ""
            ck = (str(r.get("court_code") or ""), str(r.get("case_no") or ""), sale)
            nums = sorted(n for n in representatives.get(ck, []) if n)
            if not nums:
                continue
            rr = dict(r, item_no=nums[0])
            after = {
                "new_documents_count": r.get("new_documents_count", 0),
                "new_services_count": r.get("new_services_count", 0),
                "new_dxdy_count": r.get("new_dxdy_count", 0),
                "alert_keywords": r.get("alert_keywords") or [],
                "related_item_numbers": nums,
                "content_hash": hashlib.sha256(json.dumps(
                    [r.get("new_documents"), r.get("new_services"), r.get("new_dxdy")],
                    ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest(),
            }
            typ = "문건" if after["new_documents_count"] else "송달" if after["new_services_count"] else "변경"
            add(p, data, rr, "5", typ, "문건·송달·기일내역", None, after, sale)
    return result

def top100_keys(ops):
    folders = sorted((p for p in Path(ops).glob("top100_daily_refresh_*") if p.is_dir()), reverse=True)
    for folder in folders:
        files = sorted(folder.glob("*top100*.csv"))
        if not files:
            continue
        out = set()
        for f in files:
            for r in c.read_rows(f):
                cc = r.get("법원코드") or r.get("court_code")
                case = r.get("사건번호") or r.get("case_no")
                item = r.get("물건번호", r.get("item_no"))
                sale = r.get("매각기일") or r.get("sale_date")
                if cc and case and item is not None and str(item).strip() and sale:
                    out.add(c.key(cc, case, str(item), sale))
        return out, [str(f) for f in files]
    return set(), []

def jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig") as f:
        return [json.loads(line) for line in f if line.strip()]

def check_record(r, kind, schema, path):
    errors = schema_errors(r, schema["$defs"][kind], schema, str(path))
    return errors

def budget_plan(cfg, ops, date, current):
    state_path = Path(ops) / "court_schedule_operating_state.json"
    state = c.read_json(state_path) if state_path.exists() else {}
    allocation = dict(cfg["budget"])
    limit = min(360, cfg["daily_limit"])
    blocked_until = float(state.get("blocked_until") or 0)
    blocked_now = blocked_until > current.timestamp()
    block_day = dt.datetime.fromtimestamp(blocked_until, c.KST).date().isoformat() if blocked_until else None
    # blocked_until은 차단 시작 3시간 뒤이므로 시작 날짜도 함께 본다.
    block_start_day = dt.datetime.fromtimestamp(blocked_until - 180 * 60, c.KST).date().isoformat() if blocked_until else None
    halved = date in (block_day, block_start_day)
    if halved:
        limit //= 2
        allocation = {k: v // 2 for k, v in allocation.items()}
    used = int((state.get("daily") or {}).get(date, 0))
    remaining = max(0, limit - used)
    return {
        "scope": "법원봇 박스의 공인 IP. 다른 공인 IP는 관제기가 IP별로 별도 배정",
        "daily_limit": limit, "used_today": used, "remaining_today": remaining,
        "allocation": allocation, "unallocated": max(0, limit - sum(allocation.values())),
        "blocked_now": blocked_now,
        "blocked_until": c.stamp(dt.datetime.fromtimestamp(blocked_until, c.KST)) if blocked_until else None,
        "state_file": str(state_path),
        "state_found": state_path.exists(),
        "note": "중앙 실행기는 실제 요청 직전에 공용 잠금과 단계별 사용량을 다시 확인한다. 당일 누적 사용량이 있으면 남은 총량 안에서만 실행한다.",
    }

def reviewed_changes(pipe, court, date):
    reviewed = {}
    for p in sorted((Path(pipe) / "court_bots").glob(f"????-??-??/{court}/changes_review.jsonl")):
        d = p.parent.parent.name
        if d > date:
            continue
        for r in jsonl(p):
            reviewed.setdefault(r["change_id"], d)
    return reviewed

def load_changes(pipe, court, date, schema):
    reviewed = reviewed_changes(pipe, court, date)
    changes = {}
    first = c.add_days(date, -7)
    for offset in range(8):
        d = c.add_days(first, offset)
        p = Path(pipe) / "diffs" / d / f"{court}.jsonl"
        entries = [(r, str(p)) for r in jsonl(p)]
        entries += [(r, src) for r, src in central_changes(pipe, d) if r["court_code"] == court]
        for r, src in entries:
            errs = check_record(r, "change", schema, p)
            if errs:
                raise ValueError("\n".join(errs))
            if r["court_code"] != court or r["date"] != d:
                raise ValueError(f"변경분 경로와 내용 불일치: {p}")
            expected = c.key(court, r["case_no"], r["item_no"], r["sale_date"])
            if r["record_key"] != expected:
                raise ValueError(f"변경분 record_key 불일치: {p}: {r['change_id']}")
            if r["field"] in IGNORED_FIELDS:
                continue
            if r["change_type"] != "신규" and r["before"] == r["after"]:
                continue
            cid = r["change_id"]
            if cid in changes:
                prev = {k: v for k, v in changes[cid][0].items()}
                if prev != r:
                    # 같은 변경을 다음 날 다시 배포한 경우는 날짜와 수집 메타만 다를 수 있다.
                    same = ("record_key", "change_type", "field", "before", "after")
                    if any(prev[k] != r[k] for k in same):
                        raise ValueError(f"같은 change_id의 내용이 충돌합니다: {cid}")
                continue
            changes[cid] = (r, src, d)
    out = []
    for cid, (r, p, d) in changes.items():
        seen = reviewed.get(cid)
        if seen is not None and seen < date:
            continue
        out.append({
            "change_id": cid, "record_key": r["record_key"], "sale_date": r["sale_date"],
            "change_type": r["change_type"], "field": r["field"],
            "before": r["before"], "after": r["after"], "source_file": p,
            "carried_over": d != date, "reviewed": seen is not None,
        })
    out.sort(key=lambda x: (0 if x["change_type"] in URGENT else 1, x["sale_date"], x["change_id"]))
    return out

def select_media(items, changes, top, date, m):
    terminal = set()
    for ch in changes:
        if ch["change_type"] in TERMINAL:
            terminal.add(ch["record_key"])
    candidates = []
    for i in items:
        delta = (c.day(i["매각기일"]) - c.day(date)).days
        if delta < 0 or i["record_key"] in terminal:
            continue
        is_top = i["record_key"] in top
        near = delta <= m["sale_within_days"]
        if not (is_top or near):
            continue
        reasons = []
        if is_top:
            reasons.append("상위 100위")
        if near:
            reasons.append(f"매각 D-{delta}")
        rank = 0 if is_top and near else 1 if is_top else 2
        candidates.append((rank, delta, i["record_key"], i, reasons))
    candidates.sort(key=lambda x: x[:3])
    groups = {}
    for _, _, _, i, reasons in candidates:
        addr = " ".join((i.get("address") or "").split())
        g = addr or i["record_key"]
        if g in groups:
            groups[g]["related_record_keys"].append(i["record_key"])
            continue
        if len(groups) >= m["max_items_per_court"]:
            continue
        groups[g] = {
            "record_key": i["record_key"], "related_record_keys": [],
            "address": addr or None, "usage": i.get("usage") or None,
            "sale_date": i["매각기일"], "reasons": reasons,
            "max_searches": m["max_searches_per_item"], "max_links": m["max_links_per_item"],
        }
    return list(groups.values())

def build(pipe, ops, cbr, date, current, write=False, schedule=None):
    pipe, ops, cbr = Path(pipe), Path(ops), Path(cbr)
    date = c.date_str(date)
    if pipe.resolve() != OPS0.joinpath("daily_morning_pipeline").resolve() and not os.environ.get("BIDGUARD_ACTIVE_COURTS"):
        # 다른 출력 폴더를 시험할 때 운영 활성 목록과 섞이지 않게 한다.
        raise ValueError("다른 파이프라인 폴더를 사용할 때는 BIDGUARD_ACTIVE_COURTS를 지정해야 합니다.")
    cfg = config(pipe)
    schema = c.read_json(PIPE / "schema.json")
    enabled = c.active_codes()
    courts = c.roster()
    sp = choose_schedule(pipe, date, schedule)
    items = load_schedule_input(sp)
    by_court = c.group_courts(items)
    top, top_files = top100_keys(ops)
    tasks = []
    idle = []
    end = c.add_days(date, cfg["schedule_window_days"])

    for code in enabled:
        b = courts[code]
        its = [i for i in by_court.get(code, []) if date <= i["매각기일"] <= end]
        sale_dates = sorted({i["매각기일"] for i in its})
        changes = load_changes(pipe, code, date, schema) if c.task_enabled(code, "docs_dlvr_delta") else []
        bid_path = cbr / "tasks" / "by_court" / f"{code}.json"
        bid_tasks = []
        if bid_path.exists():
            bd = c.read_json(bid_path)
            if bd.get("enabled") is not False:
                for t in bd.get("tasks", []):
                    if not t.get("needs_action"):
                        continue
                    feature = "round1_bid_rec" if t["task"] == "round1" else "round2_bid_compare"
                    if not c.task_enabled(code, feature):
                        continue
                    tf = Path(t["task_file"])
                    # 임시 출력·복사본에서도 현재 권장가 폴더 기준 파일을 참조한다.
                    candidate = cbr / "tasks" / t["sale_date"] / f"{code}.jsonl"
                    if candidate.exists():
                        tf = candidate
                    if not tf.exists():
                        continue
                    if t["task"] == "round1":
                        rows = [r for r in c.read_rows(tf) if r.get("task") == "round1" and c.sale_start(r) > current]
                        if not rows:
                            continue
                    bid_tasks.append(dict(t, task_file=str(tf)))

        tf = pipe / "assignments" / date / f"{code}.json"
        previous = c.read_json(tf) if tf.exists() else None
        outdir = pipe / "court_bots" / date / code
        status_path = outdir / "status.json"
        st = c.read_json(status_path) if status_path.exists() else {}
        m = cfg["media"]

        if not c.task_enabled(code, "media_mentions_daily"):
            media_items = []
        elif previous and (previous["media"]["items"] or previous["media"]["status"] == "완료"):
            media_items = previous["media"]["items"]
        else:
            media_items = select_media(its, changes, top, date, m)
        media_done = st.get("media_status") in ("완료", "결과없음") or int(st.get("media_runs", 0)) >= m["runs_per_court_per_day"]
        pending_media = bool(media_items) and not media_done

        if not changes and not bid_tasks and not pending_media and not previous:
            idle.append(code)
            continue

        delta = (c.day(sale_dates[0]) - c.day(date)).days if sale_dates else None
        urgent = any(ch["change_type"] in URGENT and not ch["reviewed"] for ch in changes)
        if delta == 0:
            priority, reason = 1, "당일 매각기일"
        elif delta == 1:
            priority, reason = 2, "다음 날 매각기일"
        elif urgent:
            priority, reason = 2, "변경·기각·취소 등 긴급 변경"
        elif delta is not None and delta <= 7:
            priority, reason = 3, "매각 D-7 이내"
        else:
            priority, reason = 4, "그 밖의 변경·권장가·매체 작업"

        pending = any(not ch["reviewed"] for ch in changes) or bool(bid_tasks) or pending_media
        task = {
            "schema_version": "1.0", "record_type": "task", "date": date, "court_code": code,
            "bot_name": b["bot_name"], "court_name": b["court_name"], "num": b["num"],
            "generated_at": c.stamp(current), "priority": priority, "priority_reason": reason,
            "status": "대기" if pending else "완료",
            "deadlines": {"urgent": at(date, "07:45"), "daily": at(date, "18:00")},
            "sale_dates": sale_dates, "changes": changes, "bid_tasks": bid_tasks,
            "media": {
                "runs_allowed": 1 if pending_media else 0,
                "status": "완료" if media_done else "대기" if media_items else "대상없음",
                "max_searches": m["max_searches_per_court"],
                "max_link_checks": m["max_link_checks_per_court"],
                "max_links": m["max_links_per_court"],
                "items": media_items,
            },
            "inputs": {
                "diff_file": str(pipe / "diffs" / date / f"{code}.jsonl"),
                "bid_task_file": str(bid_path) if bid_path.exists() else None,
            },
            "outputs": {
                "changes_review": str(outdir / "changes_review.jsonl"),
                "media_mentions": str(outdir / "media_mentions.jsonl"),
                "alerts": str(outdir / "alerts.jsonl"),
                "status": str(status_path),
            },
            "court_site_access": False,
        }
        errs = check_record(task, "task", schema, tf)
        if errs:
            raise ValueError("\n".join(errs))
        tasks.append(task)

    tasks.sort(key=lambda t: (t["priority"], t["num"]))
    stages_path = pipe / "runs" / date / "stages.json"
    stages = c.read_json(stages_path) if stages_path.exists() else None
    if stages:
        errs = check_record(stages, "stages", schema, stages_path)
        if errs:
            raise ValueError("\n".join(errs))
    rate = ops / "collection_rate_14d/latest.json"
    rate_ref = {"path": str(rate), "date": None, "found": rate.exists()}
    if rate.exists():
        rd = c.read_json(rate)
        rate_ref["date"] = rd.get("date")
        rate_ref["dates_without_schedule_source"] = rd.get("target", {}).get("dates_without_schedule_source", [])

    manifest = {
        "schema_version": "1.0", "date": date, "generated_at": c.stamp(current),
        "active_config": str(c.active_config_path()),
        "active_court_codes": enabled,
        "inactive_court_count": len(courts) - len(enabled),
        "schedule_source": str(sp),
        "schedule_dates_available": sorted({i["매각기일"] for i in items}),
        "top100_sources": top_files,
        "collection_rate_14d": rate_ref,
        "central_stages_found": stages is not None,
        "central_stages": stages["stages"] if stages else None,
        "budget": budget_plan(cfg, ops, date, current),
        "order": [{
            "order": n, "court_code": t["court_code"], "bot_name": t["bot_name"],
            "priority": t["priority"], "status": t["status"],
            "task_file": str(pipe / "assignments" / date / f'{t["court_code"]}.json'),
            "changes": len(t["changes"]), "bid_tasks": len(t["bid_tasks"]),
            "media_items": len(t["media"]["items"]),
        } for n, t in enumerate(tasks, 1)],
        "idle_active_courts": idle,
    }
    if write:
        daydir = pipe / "assignments" / date
        keep = {t["court_code"] for t in tasks}
        for old in sorted(daydir.glob("B*.json")):
            if old.stem not in keep:
                c.archive(old, pipe)
                old.unlink()
        for t in tasks:
            save_json(pipe / "assignments" / date / f'{t["court_code"]}.json', t, pipe)
        save_json(pipe / "assignments" / date / "_manifest.json", manifest, pipe)
    return manifest, tasks

def validate_results(pipe, date, cbr=None):
    pipe = Path(pipe)
    date = c.date_str(date)
    schema = c.read_json(PIPE / "schema.json")
    cfg = config(pipe)
    courts = c.roster()
    enabled = set(c.active_codes())
    errors = []
    checked = 0
    base = pipe / "court_bots" / date
    for d in sorted(base.glob("*")):
        if not d.is_dir():
            continue
        code = d.name
        tf = pipe / "assignments" / date / f"{code}.json"
        if code not in enabled:
            errors.append(f"{d}: 비활성 법원봇의 결과")
            continue
        if not tf.exists():
            errors.append(f"{d}: 작업 목록 없음")
            continue
        task = c.read_json(tf)
        change_map = {x["change_id"]: x for x in task["changes"]}
        media_map = {}
        for item in task["media"]["items"]:
            media_map[item["record_key"]] = item["record_key"]
            for k in item["related_record_keys"]:
                media_map[k] = item["record_key"]
        seen = collections.defaultdict(set)
        url_seen = set()
        per_item = collections.Counter()
        counts = collections.Counter()
        for name, kind, uniq in (
            ("changes_review.jsonl", "changes_review", "change_id"),
            ("media_mentions.jsonl", "media_mentions", "mention_id"),
            ("alerts.jsonl", "alerts", "alert_id"),
            ("status.json", "status", None),
        ):
            p = d / name
            if not p.exists():
                continue
            try:
                rows = [c.read_json(p)] if p.suffix == ".json" else jsonl(p)
            except Exception as e:
                errors.append(f"{p}: {e}")
                continue
            for n, r in enumerate(rows, 1):
                checked += 1
                where = f"{p}:{n}"
                es = check_record(r, kind, schema, where)
                errors.extend(es)
                if es:
                    continue
                if r["date"] != date or r["court_code"] != code:
                    errors.append(f"{where}: 경로와 날짜·법원 불일치")
                if r["bot_name"] != courts[code]["bot_name"]:
                    errors.append(f"{where}: 담당 법원봇 불일치")
                text = json.dumps(r, ensure_ascii=False)
                if INVISIBLE.search(text):
                    errors.append(f"{where}: 비가시 문자 포함")
                if uniq:
                    if r[uniq] in seen[kind]:
                        errors.append(f"{where}: 중복 {uniq}")
                    seen[kind].add(r[uniq])
                counts[kind] += 1
                if kind == "changes_review":
                    ch = change_map.get(r["change_id"])
                    if not ch or ch["record_key"] != r["record_key"]:
                        errors.append(f"{where}: 배당되지 않은 변경분")
                if kind == "media_mentions":
                    group = media_map.get(r["record_key"])
                    if group is None:
                        errors.append(f"{where}: 배당되지 않은 매체 조회 물건")
                    u = urlsplit(r["url"])
                    host = (u.hostname or "").lower()
                    if not host or host == "courtauction.go.kr" or host.endswith(".courtauction.go.kr"):
                        errors.append(f"{where}: 웹 매체 링크가 아니거나 법원 사이트 링크")
                    if r["url"] in url_seen:
                        errors.append(f"{where}: 중복 URL")
                    url_seen.add(r["url"])
                    if len(r["summary"]) > 300:
                        errors.append(f"{where}: 요약은 자체 문장 300자 이내")
                    if r["fact_status"] == "공적출처확인" and not r["fact_evidence_refs"]:
                        errors.append(f"{where}: 공적 출처 근거 없음")
                    per_item[group] += 1
                if kind == "alerts" and r["change_id"] is not None and r["change_id"] not in change_map:
                    errors.append(f"{where}: 배당되지 않은 변경분에 대한 알림")
                if kind == "status":
                    m = cfg["media"]
                    if r["media_runs"] > m["runs_per_court_per_day"]:
                        errors.append(f"{where}: 매체 조회 하루 1회 초과")
                    if r["media_searches"] > m["max_searches_per_court"]:
                        errors.append(f"{where}: 매체 검색 상한 초과")
                    if r["media_link_checks"] > m["max_link_checks_per_court"]:
                        errors.append(f"{where}: 링크 확인 상한 초과")
        m = cfg["media"]
        if counts["media_mentions"] > m["max_links_per_court"]:
            errors.append(f"{d}: 매체 링크 상한 초과")
        for k, n in per_item.items():
            if k is not None and n > m["max_links_per_item"]:
                errors.append(f"{d}: 물건별 매체 링크 상한 초과 {k}")
        sp = d / "status.json"
        if sp.exists():
            st = c.read_json(sp)
            if st.get("status") in ("완료", "변경없음"):
                missing = set(change_map) - seen["changes_review"]
                if missing:
                    errors.append(f"{sp}: 검토하지 않은 변경분 {len(missing)}건")
                if not st.get("completed_at"):
                    errors.append(f"{sp}: 완료 시각 없음")
                if task["media"]["items"] and st.get("media_status") not in ("완료", "결과없음"):
                    errors.append(f"{sp}: 매체 조회 미완료")
    return checked, errors

def expansion_check(pipe, cbr, date):
    """현재 날짜 이전의 기록을 읽어 다음 봇 추가 가능 여부만 반환한다."""
    pipe, cbr = Path(pipe), Path(cbr)
    date = c.date_str(date)
    conf = c.read_json(c.active_config_path())
    conf = dict(conf)
    conf['active_court_codes'] = c.active_list(conf)
    courts = c.roster()
    ordered = [b["court_code"] for b in sorted(courts.values(), key=lambda b: b["num"])]
    enabled = c.active_codes()
    active = conf["active_court_codes"]
    nxt = ordered[len(active)] if len(active) < len(ordered) else None
    need = conf["expansion"]["required_consecutive_work_days"]
    details = {}
    all_ok = bool(enabled) and not conf.get("paused_court_codes")

    for code in active:
        days = []
        for offset in range(1, 32):
            d = c.add_days(date, -offset)
            tf = pipe / "assignments" / d / f"{code}.json"
            manifest = pipe / "assignments" / d / "_manifest.json"
            if not tf.exists():
                if manifest.exists():
                    md = c.read_json(manifest)
                    if code in md.get("active_court_codes", []) and code in md.get("idle_active_courts", []):
                        continue
                break
            sp = pipe / "court_bots" / d / code / "status.json"
            rp = pipe / "reviews" / d / f"{code}.json"
            st = c.read_json(sp) if sp.exists() else {}
            rv = c.read_json(rp) if rp.exists() else {}
            task = c.read_json(tf)
            reasons = []
            if st.get("status") not in ("완료", "변경없음"):
                reasons.append("미완료")
            if not st.get("completed_at") or c.parse_time(st["completed_at"]) > c.parse_time(task["deadlines"]["daily"]):
                reasons.append("기한 내 완료 기록 없음")
            if st.get("court_site_access") is not False:
                reasons.append("법원 사이트 미접속 확인 없음")
            if rv.get("status") != "통과" or rv.get("rejection_count") != 0:
                reasons.append("검수 통과 없음 또는 반려")
            # 권장가 검수에서 같은 날 반려된 기록도 반영한다.
            rq = cbr / "review_queue"
            for q in list(rq.glob(f"*/????-??-??/{code}.json")) + list((cbr / "history/review_queue").glob(f"**/{code}.*.json")):
                try:
                    qv = c.read_json(q)
                except Exception:
                    continue
                reviewed_at = qv.get("reviewed_at")
                if qv.get("status") == "반려" and reviewed_at and c.parse_time(reviewed_at).date().isoformat() == d:
                    reasons.append("권장가 검수 반려")
                    break
            days.append({"date": d, "ok": not reasons, "reasons": reasons})
            if len(days) >= need:
                break
        ok = len(days) == need and all(x["ok"] for x in days)
        if ok:
            for x in days:
                _, errs = validate_results(pipe, x["date"], cbr)
                own = [e for e in errs if f"/{code}" in e]
                if own:
                    ok = False
                    x["reasons"].extend(own)
        details[code] = {"ok": ok, "days": days}
        all_ok = all_ok and ok

    return {
        "date": date, "eligible": bool(all_ok and nxt),
        "next_court_code": nxt,
        "next_bot_name": courts[nxt]["bot_name"] if nxt else None,
        "details": details,
        "note": "평가만 수행한다. 한영님 확인 후 active_court_bots.json에 다음 법원 1개를 직접 추가한다.",
    }

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--date", help="작업일 YYYY-MM-DD (한국시간)")
    ap.add_argument("--as-of", help="기준 시각. 생략하면 현재 시각")
    ap.add_argument("--schedule", help="저장된 일정 폴더 또는 정규화 파일")
    ap.add_argument("--cbr-root", default=str(c.ROOT))
    ap.add_argument("--write", action="store_true", help="작업 목록 저장. 생략하면 저장하지 않고 출력")
    ap.add_argument("--build-bids", action="store_true", help="저장 전에 기존 build_tasks로 활성 법원의 D-7·D-1 권장가 작업 목록도 생성")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--validate", action="store_true", help="법원봇 결과 검증")
    mode.add_argument("--check-expansion", action="store_true", help="다음 법원봇 추가 조건 확인")
    args = ap.parse_args()
    current = c.parse_time(args.as_of) if args.as_of else c.now()
    date = c.date_str(args.date) if args.date else current.date().isoformat()
    if args.date and not args.as_of and date != current.date().isoformat():
        current = c.parse_time(at(date, "06:52"))
    pipe = PIPE
    cbr = Path(args.cbr_root)
    if args.validate:
        checked, errors = validate_results(pipe, date, cbr)
        print(json.dumps({"checked": checked, "errors": errors}, ensure_ascii=False, indent=2))
        return 1 if errors else 0
    if args.check_expansion:
        print(json.dumps(expansion_check(pipe, cbr, date), ensure_ascii=False, indent=2))
        return 0
    if args.build_bids and not args.write:
        ap.error("--build-bids는 --write와 함께 사용합니다.")
    if args.write:
        with c.locked(pipe):
            if args.build_bids:
                with c.locked(cbr):
                    enabled = set(c.active_codes())
                    items = [i for i in load_schedule_input(choose_schedule(pipe, date, args.schedule)) if i["court_code"] in enabled]
                    bid.build(cbr, items, [c.add_days(date, 7), c.add_days(date, 1)], current)
            manifest, _ = build(pipe, c.OPS, cbr, date, current, True, args.schedule)
    else:
        manifest, _ = build(pipe, c.OPS, cbr, date, current, False, args.schedule)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0

if __name__ == "__main__":
    sys.exit(main())
