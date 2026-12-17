"""Durable 60-second collector mailbox. Separate from legacy instruction queues."""
import json
import re
import time
import uuid

from pathlib import Path
SUPERVISOR = {"SUPERVISOR_INSTALL","SUPERVISOR_UPGRADE","SUPERVISOR_RESTART","SUPERVISOR_ROLLBACK"}
RELEASES = Path(__file__).with_name("supervisor_releases")

def release(version):
    if not isinstance(version,str) or not re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}",version):
        raise ValueError("bad version")
    path=RELEASES/(version+".json")
    if not path.is_file() or path.stat().st_size>160000:
        raise ValueError("not in catalog")
    bundle=json.loads(path.read_text(encoding="utf8"))
    if bundle.get("version")!=version or set(bundle)!={"version","data","signature"}:
        raise ValueError("bad release")
    return bundle

ACTIONS = SUPERVISOR | {"NOTICE", "ERROR_GUIDANCE", "REPORT_NOW", "NAS_RESCAN",
           "PAUSE_AT_CASE_BOUNDARY", "RESUME"}
TERMINAL = {"DONE", "FAILED", "REJECTED", "UNCERTAIN"}
PHASES = {"RECEIVED", "RUNNING"} | TERMINAL
MAX_PENDING = 200

def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS supervisor_receipts(
      name TEXT, event TEXT, at INTEGER, PRIMARY KEY(name,event));
    CREATE TABLE IF NOT EXISTS mailbox_messages (
      id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL,
      target TEXT NOT NULL, action TEXT NOT NULL, payload TEXT NOT NULL,
      created_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS mailbox_deliveries (
      id TEXT NOT NULL, name TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING',
      at INTEGER NOT NULL, result TEXT NOT NULL DEFAULT '{}',
      PRIMARY KEY(id,name), FOREIGN KEY(id) REFERENCES mailbox_messages(id));
    CREATE INDEX IF NOT EXISTS mailbox_name_status ON mailbox_deliveries(name,status,at);
    CREATE TABLE IF NOT EXISTS mailbox_meta(id TEXT PRIMARY KEY,expires INTEGER,actor TEXT,priority INTEGER,version INTEGER);
    CREATE TABLE IF NOT EXISTS mailbox_history(id TEXT,name TEXT,status TEXT,at INTEGER,PRIMARY KEY(id,name,status));
    CREATE TABLE IF NOT EXISTS mailbox_presence (
      name TEXT PRIMARY KEY, at INTEGER NOT NULL, state TEXT NOT NULL);
    """)

def first_report(con,name,event):
    if not isinstance(event,str) or not re.fullmatch("[0-9a-f]{64}",event):
        raise ValueError("supervisor event id")
    return con.execute("INSERT OR IGNORE INTO supervisor_receipts VALUES(?,?,?)",
                       (name,event,int(time.time()))).rowcount==1

def compact(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",",":"))

def string(v, limit):
    if not isinstance(v,str) or not v.strip() or len(v)>limit or any(ord(c)<32 and c not in "\n\t" for c in v):
        raise ValueError("invalid text")
    return v

def payload_for(action, p):
    if not isinstance(p,dict):
        raise ValueError("payload must be object")
    if action in ("SUPERVISOR_INSTALL","SUPERVISOR_UPGRADE"):
        if set(p)!={"version"}: raise ValueError("version only")
        release(p["version"])
        return p
    if action == "NOTICE":
        if set(p)!={"message"}: raise ValueError("notice fields")
        return {"message":string(p["message"],2000)}
    if action == "ERROR_GUIDANCE":
        if set(p)!={"error_code","message"}: raise ValueError("guidance fields")
        code=string(p["error_code"],80)
        if not re.fullmatch(r"[A-Z0-9_.-]+",code): raise ValueError("invalid error code")
        return {"error_code":code,"message":string(p["message"],2000)}
    if action not in ACTIONS or p: raise ValueError("unsupported action or fields")
    return {}

def publish(con,b,now=None,actor="admin"):
    ttl=b.get("ttl",900)
    priority=b.get("priority",0)
    if type(ttl)!=int or not 1<=ttl<=86400 or type(priority)!=int or not 0<=priority<=100: raise ValueError("ttl or priority")
    stamp=int(time.time()) if now is None else now
    target=string(b.get("target"),60)
    action=string(b.get("action"),40)
    if action in SUPERVISOR and target!="collector-03":
        raise ValueError("3ho pilot only")
    request_id=string(b.get("request_id"),100)
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,100}",request_id): raise ValueError("bad request_id")
    payload=compact(payload_for(action,b.get("payload",{})))
    con.execute("BEGIN IMMEDIATE")
    try:
        old=con.execute("SELECT * FROM mailbox_messages WHERE request_id=?",(request_id,)).fetchone()
        if old:
            if (target,action,payload)!=(old["target"],old["action"],old["payload"]):
                raise ValueError("request_id conflict")
            mid=old["id"]
        else:
            if action in SUPERVISOR and con.execute("""SELECT 1 FROM mailbox_deliveries d
                JOIN mailbox_messages m ON m.id=d.id JOIN mailbox_meta x ON x.id=d.id
                WHERE d.name=? AND m.action GLOB 'SUPERVISOR_*'
                AND (d.status='RUNNING' OR (d.status IN ('PENDING','RECEIVED') AND x.expires>?))""",(target,stamp)).fetchone():
                raise ValueError("previous supervisor operation pending")
            names=[r[0] for r in con.execute("SELECT name FROM collectors WHERE status='approved' AND token_hash<>'' AND type='control' AND (?='ALL' OR name=? OR (?='EXTERNAL' AND name GLOB 'collector-0[3-7]')) ORDER BY name",(target,target,target))]
            if not names: raise ValueError("no approved control recipients")
            for name in names:
                count=con.execute("SELECT COUNT(*) FROM mailbox_deliveries WHERE name=? AND status IN ('PENDING','RECEIVED','RUNNING')",(name,)).fetchone()[0]
                if count>=MAX_PENDING: raise ValueError("recipient queue full")
            mid=uuid.uuid4().hex
            con.execute("INSERT INTO mailbox_messages VALUES(?,?,?,?,?,?)",(mid,request_id,target,action,payload,stamp))
            con.execute("INSERT INTO mailbox_meta VALUES(?,?,?,?,1)",(mid,stamp+ttl,actor,priority))
            con.executemany("INSERT INTO mailbox_deliveries(id,name,at) VALUES(?,?,?)",[(mid,n,stamp) for n in names])
        recipients=[dict(r) for r in con.execute("SELECT name,status,at FROM mailbox_deliveries WHERE id=? ORDER BY name",(mid,))]
        con.commit()
        return {"id":mid,"recipients":recipients}
    except Exception:
        con.rollback(); raise

def poll(con,name,state,now=None):
    stamp=int(time.time()) if now is None else now
    # Poll never consumes a message. RUNNING is retained for visibility; client reconciles on restart.
    if not isinstance(state,dict) or len(compact(state))>2000: raise ValueError("bad state")
    with con:
        con.execute("INSERT INTO mailbox_presence VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET at=excluded.at,state=excluded.state",(name,stamp,compact(state)))
        con.execute("""UPDATE mailbox_deliveries SET status='REJECTED',result='{"code":"EXPIRED"}',at=?
            WHERE name=? AND status IN ('PENDING','RECEIVED') AND id IN (SELECT id FROM mailbox_meta WHERE expires<=?)""",(stamp,name,stamp))
        rows=con.execute("""SELECT m.id,m.action,m.payload,d.status,m.created_at,x.expires,x.version,x.priority,x.actor
          FROM mailbox_messages m JOIN mailbox_deliveries d ON m.id=d.id
          LEFT JOIN mailbox_meta x ON x.id=m.id WHERE d.name=? AND d.status IN ('PENDING','RECEIVED','RUNNING')
          ORDER BY x.priority DESC,m.created_at,m.rowid LIMIT 200""",(name,)).fetchall()
    return [{"expires_at":r["expires"],"version":r["version"],"priority":r["priority"],"approver":r["actor"],"id":r["id"],"action":r["action"],"payload":json.loads(r["payload"]),"status":r["status"]} for r in rows]

def ack(con,name,b,now=None):
    stamp=int(time.time()) if now is None else now
    mid=string(b.get("id"),64)
    phase=string(b.get("status"),20)
    result=b.get("result",{})
    if phase not in PHASES or not isinstance(result,dict) or len(compact(result))>2000: raise ValueError("bad acknowledgment")
    result=compact(result)
    con.execute("BEGIN IMMEDIATE")
    try:
        row=con.execute("SELECT status,result FROM mailbox_deliveries WHERE id=? AND name=?",(mid,name)).fetchone()
        if not row: raise PermissionError("not a recipient")
        expiry=con.execute("SELECT expires FROM mailbox_meta WHERE id=?",(mid,)).fetchone()
        if expiry and expiry[0]<=stamp and phase in ("RUNNING","RECEIVED") and row["status"]!=phase:raise ValueError("expired")
        old=row["status"]
        if old==phase:
            if result!=row["result"]: raise ValueError("ack result conflict")
        elif old in TERMINAL:
            raise ValueError("terminal state")
        elif phase not in {"PENDING":{"RECEIVED"}, "RECEIVED":{"RUNNING","REJECTED","UNCERTAIN"}, "RUNNING":TERMINAL}[old]:
            raise ValueError("invalid transition")
        else:
            con.execute("UPDATE mailbox_deliveries SET status=?,at=?,result=? WHERE id=? AND name=?",(phase,stamp,result,mid,name))
        con.execute("INSERT OR IGNORE INTO mailbox_history VALUES(?,?,?,?)",(mid,name,phase,stamp))
        con.commit()
        return {"id":mid,"status":phase}
    except Exception:
        con.rollback(); raise

def route(handler,method,path,q):
    if path not in ("/api/collector/mailbox/release","/api/admin/mailbox","/api/collector/mailbox/poll","/api/collector/mailbox/ack"): return False
    try:
        with handler.db_module() as con:
            if path=="/api/admin/mailbox":
                if not handler._admin(): handler._json(403,{"ok":False}); return True
                if method=="POST":
                    out=publish(con,handler._body())
                elif method=="GET":
                    out={"deliveries":[dict(r) for r in con.execute("""SELECT m.id,m.action,m.target,d.name,d.status,d.at,d.result
                    FROM mailbox_messages m JOIN mailbox_deliveries d ON m.id=d.id ORDER BY m.created_at DESC LIMIT 500""")],
                         "presence":[dict(r) for r in con.execute("SELECT * FROM mailbox_presence ORDER BY name")]}
                else: raise ValueError("method")
            else:
                if method!="POST": raise ValueError("method")
                b=handler._body()
                name=b.get("name")
                row=handler._collector_ok(con,name) if isinstance(name,str) else None
                if not row or row["type"]!="control": handler._json(403,{"ok":False}); return True
                if path.endswith("/release"):
                    message=con.execute("""SELECT m.payload FROM mailbox_messages m
                     JOIN mailbox_deliveries d ON m.id=d.id JOIN mailbox_meta x ON x.id=d.id
                     WHERE m.id=? AND d.name=? AND m.target=d.name AND d.status='RUNNING'
                     AND m.action IN ('SUPERVISOR_INSTALL','SUPERVISOR_UPGRADE') AND x.expires>?""",
                     (string(b.get("id"),32),name,int(time.time()))).fetchone()
                    if name!="collector-03" or not message: raise PermissionError()
                    out={"bundle":release(json.loads(message[0])["version"])}
                else: out={"messages":poll(con,name,b.get("state",{}))} if path.endswith("/poll") else ack(con,name,b)
        handler._json(200,{"ok":True,**out})
    except PermissionError: handler._json(403,{"ok":False,"error":"recipient authorization"})
    except ValueError: handler._json(400,{"ok":False,"error":"invalid mailbox operation"})
    return True

