#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage 5 (5차): 당일 경매 물건(필요 시 D+14까지)의 문건처리내역·송달내역·기일내역 점검 (바뀐 것만 기록).

- court_bot_common.endpoints.DLVR / DXDY 및 court_bot_common.parse.dlvr() / dxdy() 재사용
- 이전 스냅샷(snapshots/docs_state.json)과 해시/항목 대조해 변경분(delta)만 기록
- 실패한 같은 물건은 반복 재시도하지 않고 다음 물건으로 이동
- --limit N 으로 시범 실행 또는 PC별 분할 실행 지원
"""
import argparse
import datetime
import hashlib
import json
import os
import sys
import time

sys.path.insert(0, "/workspace/bidguard-shared/court/court_bot_common")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from court_bot_common import endpoints as ep
from court_bot_common import parse as cparse
from court_client import CourtSiteClient, CourtStopError, now_kst_str, today_kst

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
SNAP_DIR = os.path.join(PIPE_ROOT, "snapshots")
DELTA_DIR = os.path.join(PIPE_ROOT, "docs_delta")
DOCS_STATE_PATH = os.path.join(SNAP_DIR, "docs_state.json")

ALERT_KEYWORDS = ("취하", "각하", "기각", "변경", "연기", "정지", "이의", "항고", "배당", "대위변제")


def _sig(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _load_docs_state() -> dict:
    if os.path.exists(DOCS_STATE_PATH):
        with open(DOCS_STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


def _save_docs_state(state: dict):
    os.makedirs(SNAP_DIR, exist_ok=True)
    tmp = DOCS_STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DOCS_STATE_PATH)


def _diff_list(prev_list: list, curr_list: list) -> list:
    prev_sigs = {_sig(x) for x in (prev_list or [])}
    return [x for x in (curr_list or []) if _sig(x) not in prev_sigs]


def _find_alert_hits(rows: list) -> list:
    hits = []
    for r in rows:
        txt = " ".join(str(v or "") for v in r.values())
        for kw in ALERT_KEYWORDS:
            if kw in txt and kw not in hits:
                hits.append(kw)
    return hits


def run_stage5(
    run_date: str,
    horizon_days: int = 0,
    limit: int = 20,
    court_code: str = None,
    include_dxdy: bool = True,
    dry_run: bool = False,
    per_court_limit: int = 0,
) -> dict:
    t0 = time.time()
    os.makedirs(DELTA_DIR, exist_ok=True)

    snap_path = os.path.join(SNAP_DIR, f"schedule_{run_date}.json")
    items = {}
    if os.path.exists(snap_path):
        with open(snap_path, encoding="utf-8") as f:
            items = (json.load(f)).get("items") or {}

    d_start = datetime.date.fromisoformat(run_date)
    d_end = d_start + datetime.timedelta(days=horizon_days)

    # Deduplicate by (court_code, sa_no) because DLVR/DXDY are case-level endpoints
    cases = {}
    for it in items.values():
        sd = it.get("sale_date_iso") or ""
        if not sd or not (d_start.isoformat() <= sd <= d_end.isoformat()):
            continue
        cc = it.get("court_code")
        sa = it.get("sa_no")
        if court_code and cc != court_code:
            continue
        if cc and sa:
            ck = f"{cc}|{sa}"
            if ck not in cases:
                cases[ck] = {
                    "case_key": ck,
                    "court_code": cc,
                    "court": it.get("court"),
                    "sa_no": sa,
                    "case_no": it.get("case_no"),
                    "sale_date": sd,
                    "address": it.get("address"),
                }

    # 법원별로 묶어서 법원 전환(2~3분 대기) 횟수를 줄인다.
    # 법원 순서는 그 법원의 가장 가까운 매각기일 → 사건 수 적은 순.
    court_first = {}
    court_count = {}
    for c in cases.values():
        cc = c["court_code"]
        court_first[cc] = min(court_first.get(cc, "9999"), c["sale_date"])
        court_count[cc] = court_count.get(cc, 0) + 1
    ordered = sorted(
        cases.values(),
        key=lambda x: (court_first[x["court_code"]], court_count[x["court_code"]], x["court_code"], x["sale_date"], x["case_key"]),
    )
    # court_queue 의 5차 법원 순서(before_08 → after_08)가 있으면 그 순서로 법원을 돈다.
    court_order_source = "default"
    try:
        from queue_plan import stage_court_order
        _qo = stage_court_order(run_date, "5")
        if _qo:
            _rank = {c: i for i, c in enumerate(_qo)}
            ordered = sorted(ordered, key=lambda x: (_rank.get(x["court_code"], len(_rank)),))
            court_order_source = "court_queue"
    except Exception:
        pass
    total_candidates = len(ordered)
    # 이어받기: 오늘 이미 점검한 사건은 건너뛴다.
    done_path = os.path.join(PIPE_ROOT, "state", f"s5_checked_{run_date}.json")
    done = set()
    if os.path.exists(done_path):
        try:
            with open(done_path, encoding="utf-8") as f:
                done = set(json.load(f).get("checked_case_keys") or [])
        except Exception:
            done = set()
    pending = [c for c in ordered if c["case_key"] not in done]
    target_cases = pending
    if per_court_limit and per_court_limit > 0:
        seen_c = {}
        picked = []
        for c in pending:
            n = seen_c.get(c["court_code"], 0)
            if n < per_court_limit:
                picked.append(c)
                seen_c[c["court_code"]] = n + 1
        target_cases = picked
    # 하루 합계: 5차 40페이지(사건당 2페이지 = 20건). 같은 날 이미 점검한 사건 수를 뺀다.
    done_today_path = os.path.join(PIPE_ROOT, "state", f"s5_checked_{run_date}.json")
    checked_today = 0
    if os.path.exists(done_today_path):
        try:
            with open(done_today_path, encoding="utf-8") as f:
                checked_today = len(set(json.load(f).get("checked_case_keys") or []))
        except Exception:
            checked_today = 0
    daily_case_cap = 20
    if limit and limit > 0:
        limit = min(limit, max(0, daily_case_cap - checked_today)) if limit <= daily_case_cap else limit
        target_cases = target_cases[:limit]

    prev_state = _load_docs_state()
    deltas = []
    checked = 0
    unchanged = 0
    first_seen = 0
    errors = []
    requests_made = 0

    if not dry_run and target_cases:
        with CourtSiteClient(range_tag=f"s5-docs-{run_date}", dry_run=False) as client:
            for c in target_cases:
                ck = c["case_key"]
                try:
                    dlvr_js = client.post_json(
                        ep.DLVR,
                        ep.dlvr_body(c["court_code"], c["sa_no"]),
                        referer=ep.BASE + "/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ15A00.xml",
                        stage=f"s5_dlvr_{ck}",
                        court_code=c["court_code"],
                    )
                    dlvr_parsed = cparse.dlvr(dlvr_js)
                    dxdy_parsed = []
                    if include_dxdy:
                        dxdy_js = client.post_json(
                            ep.DXDY,
                            ep.dxdy_body(c["court_code"], c["sa_no"]),
                            referer=ep.BASE + "/pgj/index.on?w2xPath=/pgj/ui/pgj100/PGJ15A00.xml",
                            stage=f"s5_dxdy_{ck}",
                            court_code=c["court_code"],
                        )
                        dxdy_parsed = cparse.dxdy(dxdy_js)
                except CourtStopError as e:
                    errors.append(str(e))
                    break
                except Exception as e:
                    # Do not retry failed item repeatedly; record and move to next case
                    errors.append(f"{ck}: {e}")
                    continue

                checked += 1
                done.add(ck)
                curr_rec = {
                    "documents": dlvr_parsed.get("documents") or [],
                    "services": dlvr_parsed.get("services") or [],
                    "dxdy": dxdy_parsed,
                }
                curr_hash = _sig(curr_rec)
                prev_rec = prev_state.get(ck)

                if prev_rec is None:
                    first_seen += 1
                    alerts = _find_alert_hits(curr_rec["documents"][-5:] + curr_rec["dxdy"][-3:])
                    deltas.append({
                        **c,
                        "change_kind": "INITIAL_SNAPSHOT",
                        "new_documents_count": len(curr_rec["documents"]),
                        "new_services_count": len(curr_rec["services"]),
                        "new_dxdy_count": len(curr_rec["dxdy"]),
                        "alert_keywords": alerts,
                        "latest_documents": curr_rec["documents"][-3:],
                        "latest_services": curr_rec["services"][-3:],
                        "latest_dxdy": curr_rec["dxdy"][-2:],
                    })
                elif prev_rec.get("hash") == curr_hash:
                    unchanged += 1
                else:
                    new_docs = _diff_list(prev_rec.get("documents"), curr_rec["documents"])
                    new_serv = _diff_list(prev_rec.get("services"), curr_rec["services"])
                    new_dxdy = _diff_list(prev_rec.get("dxdy"), curr_rec["dxdy"])
                    alerts = _find_alert_hits(new_docs + new_serv + new_dxdy)
                    deltas.append({
                        **c,
                        "change_kind": "CHANGED",
                        "new_documents_count": len(new_docs),
                        "new_services_count": len(new_serv),
                        "new_dxdy_count": len(new_dxdy),
                        "alert_keywords": alerts,
                        "new_documents": new_docs,
                        "new_services": new_serv,
                        "new_dxdy": new_dxdy,
                    })

                prev_state[ck] = {
                    "hash": curr_hash,
                    "updated_at": now_kst_str(),
                    "documents": curr_rec["documents"],
                    "services": curr_rec["services"],
                    "dxdy": curr_rec["dxdy"],
                }
            requests_made = client.requests_made

        _save_docs_state(prev_state)
        os.makedirs(os.path.dirname(done_path), exist_ok=True)
        with open(done_path, "w", encoding="utf-8") as f:
            json.dump({"run_date": run_date, "updated_at": now_kst_str(), "checked_case_keys": sorted(done)}, f, ensure_ascii=False, indent=1)
        unchecked = sorted({c["court_code"] for c in ordered if c["case_key"] not in done})
        up = os.path.join(PIPE_ROOT, "state", f"unchecked_{run_date}.json")
        prev_u = {}
        if os.path.exists(up):
            try:
                with open(up, encoding="utf-8") as f:
                    prev_u = json.load(f)
            except Exception:
                prev_u = {}
        prev_u.update({"run_date": run_date, "updated_at": now_kst_str(), "s5_unchecked_courts": unchecked,
                       "s5_unchecked_cases": sum(1 for c in ordered if c["case_key"] not in done)})
        with open(up, "w", encoding="utf-8") as f:
            json.dump(prev_u, f, ensure_ascii=False, indent=2)

    out_json = os.path.join(DELTA_DIR, f"docs_delta_{run_date}.json")
    out_md = os.path.join(DELTA_DIR, f"docs_delta_{run_date}.md")

    changed_only = [d for d in deltas if d["change_kind"] == "CHANGED"]
    if not dry_run:
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump({
                "run_date": run_date,
                "observed_at": now_kst_str(),
                "horizon_days": horizon_days,
                "total_candidates": total_candidates,
                "checked_cases": checked,
                "unchanged_cases": unchanged,
                "initial_snapshot_cases": first_seen,
                "changed_cases": len(changed_only),
                "requests_made": requests_made,
                "deltas": deltas,
                "errors": errors,
            }, f, ensure_ascii=False, indent=2)
        md = [
            f"# 5차 문건·송달·기일 변경 델타 ({run_date})",
            f"- 관측 시각: {now_kst_str()}",
            f"- 대상 사건 후보: {total_candidates}건 / 이번 점검: {checked}건 (HTTP {requests_made}회)",
            f"- 변경 감지: {len(changed_only)}건 / 최초 스냅샷 기록: {first_seen}건 / 변동 없음: {unchanged}건",
            "",
            "| 사건번호 | 법원 | 매각기일 | 구분 | 문건 | 송달 | 기일 | 주의키워드 |",
            "|---|---|---|---|---:|---:|---:|---|",
        ]
        for d in deltas:
            md.append(
                f"| {d['case_no']} | {d['court']} | {d['sale_date']} | {d['change_kind']} | "
                f"{d['new_documents_count']} | {d['new_services_count']} | {d['new_dxdy_count']} | "
                f"{', '.join(d.get('alert_keywords') or []) or '-'} |"
            )
        with open(out_md, "w", encoding="utf-8") as f:
            f.write("\n".join(md) + "\n")

    return {
        "stage": "s5_docs_delta",
        "run_date": run_date,
        "dry_run": dry_run,
        "elapsed_sec": round(time.time() - t0, 2),
        "requests_made": requests_made,
        "total_candidates": total_candidates,
        "checked_cases": checked,
        "unchanged_cases": unchanged,
        "initial_snapshot_cases": first_seen,
        "changed_cases": len(changed_only),
        "output_json": out_json if not dry_run else None,
        "errors": errors,
    }


def main():
    ap = argparse.ArgumentParser(description="Stage 5: Delta check for documents/deliveries/hearings")
    ap.add_argument("--date", default=today_kst(), help="Run date YYYY-MM-DD (KST)")
    ap.add_argument("--horizon", type=int, default=0, help="Days ahead from run_date (default 0 = today only)")
    ap.add_argument("--limit", type=int, default=20, help="Max cases to check in this invocation (0 = all)")
    ap.add_argument("--court-code", default=None, help="Filter to a single court code")
    ap.add_argument("--no-dxdy", action="store_true", help="Skip DXDY hearing check (DLVR only)")
    ap.add_argument("--per-court-limit", type=int, default=0, help="Max cases per court (0 = no limit)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    print(json.dumps(
        run_stage5(
            run_date=args.date,
            horizon_days=args.horizon,
            limit=args.limit,
            court_code=args.court_code,
            include_dxdy=not args.no_dxdy,
            dry_run=args.dry_run,
            per_court_limit=args.per_court_limit,
        ),
        ensure_ascii=False,
        indent=2,
    ))


if __name__ == "__main__":
    main()
