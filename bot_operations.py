"""Scheduled Grok bot operations polling and collector incident review."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone


try:
    STALE_SECONDS = max(60, min(86400, int(os.environ.get("CONTROLLER_COLLECTOR_STALE_SECONDS", "600"))))
except ValueError:
    STALE_SECONDS = 600
BOT_NAME = "grok-operations"


def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS bot_runtime (
      name TEXT PRIMARY KEY, version TEXT NOT NULL DEFAULT '', last_seen TEXT NOT NULL,
      state TEXT NOT NULL DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS bot_operation_results (
      operation_id TEXT PRIMARY KEY, operation_type TEXT NOT NULL, collector_name TEXT NOT NULL,
      status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '', bot_version TEXT NOT NULL DEFAULT '',
      updated_at TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS bot_operation_results_updated_idx
      ON bot_operation_results(updated_at DESC);
    """)


def _elapsed(iso, now_epoch):
    try:
        return max(0, int(now_epoch - datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()))
    except (ValueError, TypeError, AttributeError):
        return None


def _result_map(con):
    return {r["operation_id"]: r["status"] for r in con.execute(
        "SELECT operation_id,status FROM bot_operation_results")}


def _approved_program(con):
    r = con.execute(
        "SELECT version,file,sha256 FROM programs WHERE approved=1 ORDER BY created_at DESC,rowid DESC LIMIT 1"
    ).fetchone()
    return dict(r) if r else None


def _operations(con, now_fn):
    now_epoch = time.time()
    seen = _result_map(con)
    out = []
    rows = con.execute(
        "SELECT name,first_seen,last_seen,version,last_state FROM collectors WHERE status='approved' ORDER BY name"
    ).fetchall()
    for r in rows:
        if not r["first_seen"]:
            continue
        age = _elapsed(r["last_seen"], now_epoch)
        if age is not None and age >= STALE_SECONDS:
            op_id = "stale:" + hashlib.sha256((r["name"] + "|" + (r["last_seen"] or "never")).encode()).hexdigest()
            if op_id not in seen:
                out.append({"operation_id": op_id, "type": "collector_stale",
                            "collector": r["name"], "last_seen": r["last_seen"],
                            "seconds_since_contact": age, "threshold_seconds": STALE_SECONDS,
                            "reported_version": r["version"] or ""})
    errs = con.execute(
        "SELECT name,event_id,at,version,error_code,error_summary,state FROM collector_events "
        "WHERE kind='error' AND at >= datetime('now','-30 days') ORDER BY at DESC LIMIT 500"
    ).fetchall()
    for r in errs:
        op_id = "error:" + hashlib.sha256((r["name"] + "|" + r["event_id"]).encode()).hexdigest()
        if op_id not in seen:
            out.append({"operation_id": op_id, "type": "collector_error",
                        "collector": r["name"], "reported_at": r["at"],
                        "event_id": r["event_id"], "state": r["state"],
                        "error_code": r["error_code"], "summary": r["error_summary"],
                        "reported_version": r["version"]})
    out.sort(key=lambda x: (x.get("reported_at") or x.get("last_seen") or "", x["operation_id"]), reverse=True)
    return out[:200]


def route(handler, method, path, query, *, db, now):
    if path == "/api/bot/heartbeat" and method == "POST":
        if not handler._bot():
            return handler._json(403, {"ok": False})
        body = handler._body()
        version = str(body.get("version") or "")[:80]
        state = str(body.get("state") or "running")[:24]
        if state not in ("running", "idle", "error"):
            raise ValueError("state must be running, idle, or error")
        details = {"state": state, "last_run": str(body.get("last_run") or "")[:80],
                   "open_operations": body.get("open_operations", 0)}
        if type(details["open_operations"]) is not int or not 0 <= details["open_operations"] <= 100000:
            details["open_operations"] = 0
        with db() as con:
            con.execute("INSERT INTO bot_runtime(name,version,last_seen,state) VALUES(?,?,?,?) "
                        "ON CONFLICT(name) DO UPDATE SET version=excluded.version,last_seen=excluded.last_seen,"
                        "state=excluded.state", (BOT_NAME, version, now(), json.dumps(details, ensure_ascii=False)))
        return handler._json(200, {"ok": True, "last_seen": now()})

    if path == "/api/bot/operations" and method == "GET":
        if not handler._bot():
            return handler._json(403, {"ok": False})
        with db() as con:
            stamp = now()
            con.execute("INSERT INTO bot_runtime(name,version,last_seen,state) VALUES(?,?,?,?) "
                        "ON CONFLICT(name) DO UPDATE SET last_seen=excluded.last_seen",
                        (BOT_NAME, str(query.get("version") or "")[:80], stamp, '{"state":"running"}'))
            operations = _operations(con, now)
            return handler._json(200, {"ok": True, "checked_at": stamp,
                                       "next_poll_seconds": 300,
                                       "collector_stale_after_seconds": STALE_SECONDS,
                                       "operations": operations,
                                       "approved_program": _approved_program(con)})

    if path == "/api/bot/operations/result" and method == "POST":
        if not handler._bot():
            return handler._json(403, {"ok": False})
        body = handler._body()
        op_id = str(body.get("operation_id") or "")
        op_type = str(body.get("type") or "")
        collector = str(body.get("collector") or "")
        status = str(body.get("status") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,240}", op_id):
            raise ValueError("safe operation_id required")
        if op_type not in ("collector_error", "collector_stale") or not collector or len(collector) > 60:
            raise ValueError("valid operation type and collector required")
        if status not in ("reviewed", "resolved", "escalated"):
            raise ValueError("status must be reviewed, resolved, or escalated")
        result = " ".join(str(body.get("result") or "").split())[:2000]
        version = str(body.get("bot_version") or "")[:80]
        with db() as con:
            con.execute("INSERT INTO bot_operation_results(operation_id,operation_type,collector_name,status,result,"
                        "bot_version,updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(operation_id) DO UPDATE SET "
                        "status=excluded.status,result=excluded.result,bot_version=excluded.bot_version,"
                        "updated_at=excluded.updated_at",
                        (op_id, op_type, collector, status, result, version, now()))
        return handler._json(200, {"ok": True, "operation_id": op_id, "status": status})

    if path == "/api/admin/bot_status" and method == "GET":
        if not handler._admin():
            return handler._json(403, {"ok": False})
        with db() as con:
            r = con.execute("SELECT version,last_seen,state FROM bot_runtime WHERE name=?", (BOT_NAME,)).fetchone()
            age = _elapsed(r["last_seen"], time.time()) if r else None
            return handler._json(200, {"ok": True, "bot": (dict(r) if r else None),
                                       "is_online": age is not None and age <= 900,
                                       "seconds_since_seen": age,
                                       "poll_interval_seconds": 300,
                                       "bot_stale_after_seconds": 900,
                                       "collector_stale_after_seconds": STALE_SECONDS})
    return False
