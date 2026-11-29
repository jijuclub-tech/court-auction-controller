"""Authenticated handoff between the controller and its co-located Web Push console."""
import base64
import binascii
import json
import os
import re
import struct
import uuid
from contextlib import closing
from pathlib import Path

WAIT_SECONDS = 900
COURT_COOLDOWN_SECONDS = 900
TITLES = {"POPUP": "팝업 확인", "NOTICE": "안내 확인", "COMMON_UI": "화면 확인"}
ROUTE = re.compile(r"/api/collector/human-calls(?:/([0-9a-f-]{36})(?:/(claim|receipt))?)?")
SCHEMA = """CREATE TABLE IF NOT EXISTS controller_human_calls (
    call_id TEXT PRIMARY KEY REFERENCES sync_tickets(call_id),
    collector TEXT NOT NULL, screen_id TEXT NOT NULL,
    court_auction INTEGER NOT NULL, retry_after INTEGER
)"""


def _expire(db):
    db.execute("""UPDATE controller_human_calls SET retry_after=(
        SELECT CAST(expires_at AS INTEGER)+? FROM sync_tickets WHERE call_id=controller_human_calls.call_id)
        WHERE court_auction=1 AND retry_after IS NULL AND call_id IN (
            SELECT call_id FROM sync_tickets WHERE status='PENDING' AND expires_at<=unixepoch())""",
        (COURT_COOLDOWN_SECONDS,))
    db.execute("""UPDATE sync_tickets SET status='FAILED', failure_reason='TIMEOUT',
        screenshot_base64=NULL, resolved_actions=NULL, candidate_owner=NULL, candidate_actions=NULL
        WHERE call_id IN (SELECT call_id FROM controller_human_calls)
        AND (status='PENDING' OR (status='SOLVED' AND claimed=0)) AND expires_at<=unixepoch()""")


def _id(value):
    if not isinstance(value, str) or str(uuid.UUID(value)) != value:
        raise ValueError("canonical UUID required")
    return value


def _create(db, identity, uid, data, api):
    cid, screen = _id(data.get("call_id")), _id(data.get("screen_id"))
    existing = _get(db, cid)
    if existing:
        if existing["collector"] != identity or existing["screen_id"] != screen:
            return 409, {"error": "call ID conflict"}
        return 200, _status(existing)
    reason = data.get("reason")
    if not isinstance(reason, str) or reason not in TITLES:
        return 422, {"error": "local operator handling required"}
    width, height = api.validate_resolution(data.get("screen_resolution"))
    encoded = data.get("screenshot_base64")
    if not isinstance(encoded, str) or len(encoded) > 2_800_000:
        raise ValueError("PNG screenshot required (2 MiB maximum)")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except binascii.Error as exc:
        raise ValueError("invalid screenshot encoding") from exc
    if (len(raw) < 33 or len(raw) > 2 * 1024 * 1024
            or raw[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"):
        raise ValueError("PNG screenshot required (2 MiB maximum)")
    if struct.unpack(">II", raw[16:24]) != (width, height) or width * height > 20_000_000:
        raise ValueError("screenshot dimensions differ or exceed the pixel limit")
    target = data.get("source_app")
    if target not in ("court_auction", "collector"):
        raise ValueError("unknown source_app")
    title = TITLES[reason]
    db.execute("""INSERT INTO sync_tickets(call_id,user_id,signature,source_app,reason,prompt_text,
        screen_resolution,screenshot_base64,expires_at) VALUES(?,?,?,?,?,?,?,?,unixepoch()+?)""",
        (cid, uid, api.signature_for(target, title), target, reason, title,
         json.dumps([width, height]), encoded, WAIT_SECONDS))
    db.execute("INSERT INTO controller_human_calls VALUES(?,?,?,?,NULL)",
               (cid, identity, screen, int(target == "court_auction")))
    return 201, _status(_get(db, cid))


def _get(db, cid):
    return db.execute("""SELECT t.*, c.collector,c.screen_id,c.retry_after,c.court_auction
        FROM sync_tickets t JOIN controller_human_calls c USING(call_id)
        WHERE t.call_id=?""", (cid,)).fetchone()


def _status(row):
    return {key: row[key] for key in ("call_id", "status", "expires_at", "claimed",
                                      "failure_reason", "retry_after")}


def _finish(db, cid, status, reason=None):
    db.execute("""UPDATE sync_tickets SET status=?,failure_reason=?,screenshot_base64=NULL,
        resolved_actions=NULL,candidate_owner=NULL,candidate_actions=NULL WHERE call_id=?""",
        (status, reason, cid))
    return 200, _status(_get(db, cid))


def _process(db, cid, identity, operation, data, store, api):
    row = _get(db, cid)
    if not row or row["collector"] != identity:
        return 404, {"error": "call not found"}
    if operation is None:
        return 200, _status(row)
    if data.get("screen_id") != row["screen_id"]:
        return 409, {"error": "screen mismatch"}
    if operation == "receipt":
        result = data.get("result")
        if result not in ("APPLIED", "FAILED", "SCREEN_CHANGED"):
            raise ValueError("unknown execution receipt")
        status = "APPLIED" if result == "APPLIED" else "FAILED"
        failure = None if status == "APPLIED" else result
        if row["status"] == status and row["failure_reason"] == failure:
            return 200, _status(row)
        if row["status"] != "SOLVED" or not row["claimed"]:
            return 409, {"error": "call has no outstanding execution claim"}
        return _finish(db, cid, status, failure)
    if row["status"] != "SOLVED" or row["claimed"]:
        return 409, {"error": "call is not available to claim", **_status(row)}
    try:
        actions = api.validate_actions(store._decrypt(row["resolved_actions"]),
                                       json.loads(row["screen_resolution"]))
    except (TypeError, ValueError, api.InvalidToken):
        return _finish(db, cid, "FAILED", "INVALID_ACTIONS")
    if any(action["type"] != "CLICK" for action in actions):
        return _finish(db, cid, "FAILED", "LOCAL_OPERATOR_REQUIRED")
    db.execute("""UPDATE sync_tickets SET claimed=1,candidate_owner=NULL,
        candidate_actions=NULL WHERE call_id=?""", (cid,))
    return 200, {**_status(_get(db, cid)), "actions": actions}


def route(handler, method, path, query, controller_db):
    match = ROUTE.fullmatch(path)
    if not match:
        return False
    cid, operation = match.groups()
    if method != ("POST" if cid is None or operation else "GET"):
        handler._json(405, {"ok": False})
        return True
    data = handler._body() if method == "POST" else {}
    identity = data.get("name") if method == "POST" else query.get("name")
    if not isinstance(identity, str) or not identity:
        handler._json(403, {"ok": False})
        return True
    with closing(controller_db()) as con:
        if handler._collector_ok(con, identity) is None:
            handler._json(403, {"ok": False})
            return True
    db_path = os.environ.get("CENTRAL_DB_PATH", "")
    admin = os.environ.get("HUMAN_CALL_ADMIN_ID", "")
    if not db_path or not Path(db_path).is_absolute() or not Path(db_path).is_file() or not admin:
        handler._json(503, {"error": "human call service is not configured"})
        return True
    import shared_hitl as api

    uid = api.owner(admin)
    store = api.SharedHITL(db_path)
    with api.database(db_path) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(SCHEMA)
        _expire(db)
        if cid is None:
            code, result = _create(db, identity, uid, data, api)
        else:
            code, result = _process(db, _id(cid), identity, operation, data, store, api)
    if cid is None and code == 201:
        # 새 화면 확인 티켓 → 사람호출 PWA 에도 FCM 알림(기존 콘솔 VAPID 알림은 그대로)
        import human_call_fcm
        human_call_fcm.notify_event(controller_db, {"type": "human_call_ticket", "id": result["call_id"], "collector": identity})
    handler._json(code, {"ok": code < 400, **result})
    return True
