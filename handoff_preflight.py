#!/usr/bin/env python3
"""Offline/read-only legacy queue handoff preflight for controller issue #78.

Inputs are JSON arrays of normalized job objects; completed must be independently
reconciled against evidence before invoking this tool. Court map is the operator's
verified official code-to-name JSON object. Does not normalize or invent values.
No job is enqueued, leased, requeued, or started. Output contains only row indices
and counts, not case data. A clean result is not permission to start collection.
"""
import argparse
import collections
import json
import re
import sqlite3
from pathlib import Path

FIELDS = ("source_id", "court_id", "case_no", "item_no", "doc_type", "doc_version")
KINDS = {"appraisal", "sale_spec", "registry", "case_status", "other"}
SOURCES = {"court", "registry", "ggi", "auction1", "dooin", "goodauction",
           "modu", "yoittang"}
TARGET = re.compile(r"collector-0[1-9]\Z")
COURT = re.compile(r"B[0-9]{6}\Z")
CASE = re.compile(r"[0-9]{4}타경[1-9][0-9]*\Z")
ITEM = re.compile(r"(?:0|[1-9][0-9]*)\Z")
ALLOWED = set(FIELDS) | {"target_name", "priority"}


def strict_json(path):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(encoding="utf-8-sig"),
                      object_pairs_hook=pairs)


def check(row, courts):
    if not isinstance(row, dict) or set(row) - ALLOWED:
        return "invalid_fields"
    if any(type(row.get(k)) is not str or not 1 <= len(row[k]) <= 120
           or row[k] != row[k].strip() for k in FIELDS):
        return "missing_or_invalid_identity"
    if row["source_id"] not in SOURCES:
        return "unknown_source"
    if not COURT.fullmatch(row["court_id"]) or row["court_id"] not in courts:
        return "unverified_court_code"
    if not CASE.fullmatch(row["case_no"]):
        return "noncanonical_case"
    if not ITEM.fullmatch(row["item_no"]):
        return "unresolved_item"
    if row["doc_type"] not in KINDS:
        return "unknown_doc_type"
    if row["doc_version"] != "v1":
        return "nonbaseline_version_requires_review"
    target = row.get("target_name")
    if target is not None and (type(target) is not str or not TARGET.fullmatch(target)):
        return "invalid_target"
    p = row.get("priority", 0)
    if type(p) is not int or not -100 <= p <= 100:
        return "invalid_priority"
    return None


def key(row):
    return tuple(row[k] for k in FIELDS)


def scope(k):
    return (k[0], k[1], k[2], k[4])


def overlaps(a, b):
    return scope(a) == scope(b) and (a[3] == b[3] or "0" in (a[3], b[3]))


def preflight(candidates, completed, courts, db_rows):
    if not isinstance(courts, dict) or not courts or any(
        not COURT.fullmatch(k) or type(v) is not str or not v.strip()
        for k, v in courts.items()
    ):
        raise ValueError("verified court code map required")
    if not isinstance(candidates, list) or not isinstance(completed, list):
        raise ValueError("candidate/completed inputs must be JSON arrays")
    if any(check(row, courts) for row in completed):
        raise ValueError("completed evidence manifest contains unresolved rows")
    completed_keys = {key(row) for row in completed}
    if len(completed_keys) != len(completed):
        raise ValueError("completed evidence manifest contains duplicate keys")
    db_groups = collections.defaultdict(list)
    done_groups = collections.defaultdict(list)
    for k in db_rows:
        db_groups[scope(k)].append(k)
    for k in completed_keys:
        done_groups[scope(k)].append(k)
    groups = collections.defaultdict(list)
    reasons = {}
    for i, row in enumerate(candidates, 1):
        issue = check(row, courts)
        if issue:
            reasons[i] = issue
        else:
            k = key(row)
            groups[scope(k)].append((i, k, row))
    for group, rows in groups.items():
        # Hold ALL duplicates rather than silently choosing an assigned PC.
        frequencies = collections.Counter(k for _, k, _ in rows)
        items = {k[3] for _, k, _ in rows}
        case_item_conflict = "0" in items and len(items) > 1
        for i, k, row in rows:
            if frequencies[k] > 1:
                reasons[i] = "duplicate_candidate"
            elif case_item_conflict:
                reasons[i] = "candidate_case_item_overlap"
            elif any(overlaps(k, other) for other in done_groups[group]):
                reasons[i] = "completed_scope_overlap"
            elif any(overlaps(k, other) for other in db_groups[group]):
                reasons[i] = "existing_central_scope_overlap"
    counts = dict(sorted(collections.Counter(reasons.values()).items()))
    return {"mode": "DRY_RUN_READ_ONLY", "candidate_count": len(candidates),
            "completed_evidence_count": len(completed_keys), "central_count": len(db_rows),
            "eligible_for_manual_review": len(candidates) - len(reasons),
            "held": len(reasons), "reasons": counts,
            "held_rows": [{"row": i, "reason": reasons[i]} for i in sorted(reasons)],
            "enqueued": 0, "collection_started": False}


def read_central(path):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as con:
        con.execute("PRAGMA query_only=ON")
        return con.execute("SELECT " + ",".join(FIELDS) + " FROM central_jobs").fetchall()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--jobs", required=True)
    p.add_argument("--completed", required=True)
    p.add_argument("--courts", required=True)
    p.add_argument("--db", required=True, help="existing controller SQLite database")
    a = p.parse_args()
    try:
        result = preflight(strict_json(a.jobs), strict_json(a.completed),
                           strict_json(a.courts), read_central(a.db))
    except (OSError, ValueError, sqlite3.Error) as exc:
        p.exit(2, f"Preflight refused: {type(exc).__name__}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["held"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
