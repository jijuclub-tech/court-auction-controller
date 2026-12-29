#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""court_queue/<날짜>.json (tools/plan_court_queue.py 산출물) 읽기 도우미.

- 파일이 없으면 None 을 돌려주고, 각 단계는 기존 방식을 그대로 쓴다.
- 법원 사이트에는 접속하지 않는다.
"""
import json
import os

PIPE_ROOT = os.path.dirname(os.path.abspath(__file__))
QUEUE_DIR = os.path.join(PIPE_ROOT, "court_queue")


def load_queue(run_date: str):
    p = os.path.join(QUEUE_DIR, f"{run_date}.json")
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            q = json.load(f)
        return q if isinstance(q, dict) else None
    except Exception:
        return None


def s1_date_order(run_date: str, live_dates: list) -> list:
    """s1_nationwide_by_date 순서를 따르고, 목록에 없는 조회 대상 날짜는 뒤에 날짜순으로 붙인다."""
    q = load_queue(run_date)
    if not q or not isinstance(q.get("s1_nationwide_by_date"), list):
        return list(live_dates)
    want = []
    for row in q["s1_nationwide_by_date"]:
        d = (row or {}).get("sale_date")
        if d in live_dates and d not in want:
            want.append(d)
    return want + [d for d in live_dates if d not in want]


def stage_court_order(run_date: str, stage: str) -> list:
    """해당 단계의 법원 순서: before_08 순서 뒤 after_08 순서. 계획이 없으면 []."""
    q = load_queue(run_date)
    if not q:
        return []
    out = []
    for part in ("before_08", "after_08"):
        for row in q.get(part) or []:
            if str(row.get("stage")) == str(stage) and row.get("court_code") and row["court_code"] not in out:
                out.append(row["court_code"])
    return out


def reorder_courts(courts: list, order: list) -> list:
    """order 에 있는 법원을 그 순서로 앞에, 나머지는 기존 순서 그대로 뒤에 둔다."""
    if not order:
        return list(courts)
    cs = set(courts)
    head = [c for c in order if c in cs]
    return head + [c for c in courts if c not in head]


def previous_sale_date(run_date: str):
    q = load_queue(run_date)
    if q and q.get("previous_sale_date"):
        return q["previous_sale_date"]
    return None
