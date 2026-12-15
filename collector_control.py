"""Controller-to-collector case-boundary control queue."""
import hashlib
import hmac
import json
import re
import time
import uuid

COMMANDS = {
    "PAUSE_AT_CASE_BOUNDARY",
    "RESUME",
    "STOP_AT_CASE_BOUNDARY",
    "REPORT_NOW",
    "NAS_RESCAN",
}

def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS collector_commands (
      command_id TEXT PRIMARY KEY,
      collector TEXT NOT NULL,
      command TEXT NOT NULL,
      reason TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'PENDING',
      requested_at INTEGER NOT NULL,
      requested_by TEXT NOT NULL,
      last_sent_at INTEGER NOT NULL DEFAULT 0,
      attempts INTEGER NOT NULL DEFAULT 0,
      acknowledged_at INTEGER,
      result TEXT NOT NULL DEFAULT '',
      ack_sha256 TEXT NOT NULL DEFAULT '');
    CREATE INDEX IF NOT EXISTS collector_commands_pending_idx
      ON collector_commands(collector,status,requested_at);
    """)

def _ts():
    return int(time.time())

def issue(con, name, command, reason="", requested_by="manager"):
    name=str(name or "").strip()
    command=str(command or "").upper()
    reason=" ".join(str(reason or "").split())[:240]
    if not name or len(name)>60:
        raise ValueError("collector name required")
    if command not in COMMANDS:
        raise ValueError("unsupported collector command")
    collector=con.execute("SELECT status FROM collectors WHERE name=?",(name,)).fetchone()
    if not collector or collector["status"]!="approved":
        raise ValueError("collector must be approved")
    now=_ts()
    command_id=uuid.uuid4().hex
    con.execute("INSERT INTO collector_commands(command_id,collector,command,reason,status,requested_at,requested_by) "
                "VALUES(?,?,?,?,?,?,?)",(command_id,name,command,reason,"PENDING",now,requested_by[:60]))
    # Keep central auction assignment in step with a manual pause/stop.
    if command in ("PAUSE_AT_CASE_BOUNDARY","STOP_AT_CASE_BOUNDARY"):
        con.execute("INSERT INTO collector_pauses(name,paused_at,error_code,detail,good_health_count,last_health_at) "
                    "VALUES(?,?,?,?,0,0) ON CONFLICT(name) DO UPDATE SET paused_at=excluded.paused_at,"
                    "error_code=excluded.error_code,detail=excluded.detail,good_health_count=0,last_health_at=0",
                    (name,now,"MANUAL_PAUSE" if command.startswith("PAUSE") else "MANUAL_STOP",reason))
    return {"command_id":command_id,"collector":name,"command":command,"status":"PENDING"}

def pull(con, name):
    rows=con.execute("SELECT command_id,command,reason,requested_at FROM collector_commands "
                     "WHERE collector=? AND status IN ('PENDING','SENT','RECEIVED','DEFERRED') "
                     "ORDER BY requested_at,command_id LIMIT 8",(name,)).fetchall()
    if not rows:
        return []
    now=_ts()
    ids=[r["command_id"] for r in rows]
    con.executemany("UPDATE collector_commands SET status='SENT',last_sent_at=?,attempts=attempts+1 "
                    "WHERE command_id=? AND status IN ('PENDING','SENT')",[(now,i) for i in ids])
    return [{"command_id":r["command_id"],"command":r["command"],"reason":r["reason"],
             "requested_at":r["requested_at"]} for r in rows]

def acknowledge(con, name, body):
    command_id=str(body.get("command_id") or "").strip()
    result=str(body.get("result") or "").strip().upper()
    detail=" ".join(str(body.get("detail") or "").split())[:240]
    if not re.fullmatch(r"[a-f0-9]{32}",command_id):
        raise ValueError("command_id required")
    if result not in ("RECEIVED","APPLIED","REJECTED","DEFERRED"):
        raise ValueError("result must be RECEIVED, APPLIED, REJECTED, or DEFERRED")
    payload=json.dumps({"command_id":command_id,"collector":name,"result":result,"detail":detail},
                       ensure_ascii=False,sort_keys=True,separators=(",",":"))
    digest=hashlib.sha256(payload.encode()).hexdigest()
    con.execute("BEGIN IMMEDIATE")
    try:
        row=con.execute("SELECT * FROM collector_commands WHERE command_id=? AND collector=?",
                        (command_id,name)).fetchone()
        if not row:
            raise ValueError("command not found for collector")
        if row["ack_sha256"] and hmac.compare_digest(row["ack_sha256"],digest):
            con.commit()
            return {"status":"DUPLICATE_DELIVERY","command_id":command_id}
        if row["status"] in ("APPLIED","REJECTED"):
            raise FileExistsError("terminal command acknowledgement conflict")
        con.execute("UPDATE collector_commands SET status=?,acknowledged_at=?,result=?,ack_sha256=? "
                    "WHERE command_id=?",
                    (result,_ts(),detail,digest,command_id))
        if row["command"]=="RESUME" and result=="APPLIED":
            con.execute("DELETE FROM collector_pauses WHERE name=? AND error_code IN ('MANUAL_PAUSE','MANUAL_STOP')",(name,))
        con.commit()
        return {"status":result,"command_id":command_id}
    except Exception:
        con.rollback()
        raise

def recent(con, limit=100):
    return [dict(r) for r in con.execute(
        "SELECT command_id,collector,command,reason,status,requested_at,requested_by,last_sent_at,"
        "attempts,acknowledged_at,result FROM collector_commands "
        "ORDER BY requested_at DESC,command_id DESC LIMIT ?",(limit,)).fetchall()]

def route(handler, method, path):
    if path not in ("/api/admin/collector/control","/api/collector/commands/ack"):
        return False
    if path.startswith("/api/admin/"):
        if method!="POST":
            handler._json(405,{"ok":False,"error":"method not allowed"})
            return True
        if not handler._admin():
            handler._json(403,{"ok":False,"error":"admin auth required"})
            return True
        body=handler._body()
        try:
            with handler.db_module() as con:
                out=issue(con,body.get("name"),body.get("command"),body.get("reason",""))
            handler._json(200,{"ok":True,**out})
        except (ValueError,TypeError) as exc:
            handler._json(400,{"ok":False,"error":str(exc)[:160]})
        return True
    if method!="POST":
        handler._json(405,{"ok":False,"error":"method not allowed"})
        return True
    body=handler._body()
    name=str(body.get("name") or "").strip()
    try:
        with handler.db_module() as con:
            collector=handler._collector_ok(con,name)
            if collector is None:
                handler._json(403,{"ok":False,"error":"approved collector token required"})
                return True
            out=acknowledge(con,name,body)
        handler._json(200,{"ok":True,**out})
    except PermissionError as exc:
        handler._json(409,{"ok":False,"error":str(exc)[:160]})
    except (ValueError,TypeError,FileExistsError) as exc:
        handler._json(409 if isinstance(exc,FileExistsError) else 400,
                      {"ok":False,"error":str(exc)[:160]})
    return True
