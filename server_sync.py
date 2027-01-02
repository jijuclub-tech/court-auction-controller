"""Durable event outbox/inbox for hourly main-server synchronization."""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
import uuid

SYNC_TOKEN=os.environ.get("CONTROLLER_SYNC_TOKEN","")
PEER_ID=os.environ.get("CONTROLLER_SYNC_PEER_ID","main-server")
ALLOWED_INBOUND={"auction_fact_event","server_manifest"}


def _now():
    return int(time.time())


def _sha(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
                                    separators=(",",":")).encode()).hexdigest()


def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS sync_outbox (
      seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,
      event_type TEXT NOT NULL, entity_key TEXT NOT NULL, payload_json TEXT NOT NULL,
      payload_sha256 TEXT NOT NULL, created_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS sync_inbox (
      peer_id TEXT NOT NULL, origin_id TEXT NOT NULL, event_id TEXT NOT NULL,
      event_type TEXT NOT NULL, entity_key TEXT NOT NULL, payload_json TEXT NOT NULL,
      payload_sha256 TEXT NOT NULL, received_at INTEGER NOT NULL,
      PRIMARY KEY(peer_id,origin_id,event_id));
    CREATE TABLE IF NOT EXISTS sync_conflicts (
      id INTEGER PRIMARY KEY AUTOINCREMENT, peer_id TEXT NOT NULL, origin_id TEXT NOT NULL,
      event_id TEXT NOT NULL, existing_sha256 TEXT NOT NULL, received_sha256 TEXT NOT NULL,
      detected_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS sync_peer_state (
      peer_id TEXT PRIMARY KEY, last_inbound_at INTEGER NOT NULL DEFAULT 0,
      last_inbound_cursor INTEGER NOT NULL DEFAULT 0, last_inbound_count INTEGER NOT NULL DEFAULT 0,
      last_outbound_at INTEGER NOT NULL DEFAULT 0, last_outbound_cursor INTEGER NOT NULL DEFAULT 0,
      last_outbound_count INTEGER NOT NULL DEFAULT 0, last_outbound_sha256 TEXT NOT NULL DEFAULT '',
      last_error TEXT NOT NULL DEFAULT '');
    """)


def enqueue(con,event_type,entity_key,payload):
    payload_json=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":"))
    digest=hashlib.sha256(payload_json.encode()).hexdigest()
    event_id=hashlib.sha256((event_type+"|"+entity_key+"|"+digest).encode()).hexdigest()
    con.execute("""INSERT OR IGNORE INTO sync_outbox
      (event_id,event_type,entity_key,payload_json,payload_sha256,created_at) VALUES(?,?,?,?,?,?)""",
      (event_id,event_type,entity_key,payload_json,digest,_now()))
    return event_id


def _auth(handler):
    if not SYNC_TOKEN:
        handler._json(503,{"ok":False,"error":"sync token is not configured"})
        return False
    if not hmac.compare_digest(handler.headers.get("X-Sync-Token",""),SYNC_TOKEN):
        handler._json(403,{"ok":False,"error":"sync authentication required"})
        return False
    return True


def _peer(con,peer=PEER_ID):
    con.execute("INSERT OR IGNORE INTO sync_peer_state(peer_id) VALUES(?)",(peer,))
    return con.execute("SELECT * FROM sync_peer_state WHERE peer_id=?",(peer,)).fetchone()


def _pull(handler,query):
    if not _auth(handler): return
    peer=query.get("peer_id",PEER_ID)
    after=query.get("after","0")
    limit=query.get("limit","100")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",peer):
        return handler._json(400,{"ok":False,"error":"invalid peer_id"})
    try:
        after=int(after); limit=int(limit)
    except ValueError:
        return handler._json(400,{"ok":False,"error":"after and limit must be integers"})
    if after<0 or not 1<=limit<=500:
        return handler._json(400,{"ok":False,"error":"after>=0 and limit=1..500 required"})
    with handler.db_module() as con:
        rows=con.execute("SELECT * FROM sync_outbox WHERE seq>? ORDER BY seq LIMIT ?",(after,limit)).fetchall()
        events=[{"seq":r["seq"],"event_id":r["event_id"],"event_type":r["event_type"],
                 "entity_key":r["entity_key"],"payload":json.loads(r["payload_json"]),
                 "payload_sha256":r["payload_sha256"]} for r in rows]
        cursor=events[-1]["seq"] if events else after
        batch_sha=_sha([[e["seq"],e["event_id"],e["payload_sha256"]] for e in events])
        more=con.execute("SELECT 1 FROM sync_outbox WHERE seq>? LIMIT 1",(cursor,)).fetchone() is not None
    return handler._json(200,{"ok":True,"peer_id":peer,"events":events,"cursor":cursor,
                              "batch_sha256":batch_sha,"has_more":more})


def _ack(handler,body):
    if not _auth(handler): return
    peer=str(body.get("peer_id") or PEER_ID)
    cursor=body.get("cursor")
    digest=str(body.get("batch_sha256") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",peer) or type(cursor) is not int or cursor<0:
        return handler._json(400,{"ok":False,"error":"peer_id and non-negative cursor required"})
    # Optional explicit range enables verified overlapping/historical replay.
    # Legacy clients retain the original ACK rules.
    start=body.get("from_cursor")
    explicit="from_cursor" in body
    if explicit and (type(start) is not int or start<0 or start>cursor):
        return handler._json(400,{"ok":False,"error":"invalid from_cursor"})
    with handler.db_module() as con:
        con.execute("BEGIN IMMEDIATE")
        state=_peer(con,peer)
        last=state["last_outbound_cursor"]
        if explicit:
            if start>last:
                return handler._json(409,{"ok":False,"error":"unacknowledged gap","cursor":last})
            if start and start<last and not con.execute(
                    "SELECT 1 FROM sync_outbox WHERE seq=?",(start,)).fetchone():
                return handler._json(409,{"ok":False,"error":"start cursor unavailable","cursor":last})
            rows=con.execute("SELECT seq,event_id,payload_sha256 FROM sync_outbox WHERE seq>? AND seq<=? ORDER BY seq LIMIT 501",
                             (start,cursor)).fetchall()
            if len(rows)>500 or (cursor>start and (not rows or rows[-1]["seq"]!=cursor)) or (cursor==start and cursor!=last):
                return handler._json(409,{"ok":False,"error":"invalid or unavailable ACK range","cursor":last})
            actual=_sha([[r["seq"],r["event_id"],r["payload_sha256"]] for r in rows])
            if not hmac.compare_digest(actual,digest):
                con.execute("UPDATE sync_peer_state SET last_error=? WHERE peer_id=?",
                            ("ACK_BATCH_HASH_MISMATCH",peer))
                return handler._json(409,{"ok":False,"error":"batch hash mismatch","expected":actual})
            if cursor<last:
                # Historical digest verified; do not rewind, overwrite the current
                # checkpoint or claim a fresh catch-up from an old snapshot.
                return handler._json(200,{"ok":True,"peer_id":peer,"acknowledged_cursor":cursor,
                    "acknowledged_events":0,"batch_sha256":actual,"replayed":True,"committed_cursor":last})
            count=sum(r["seq"]>last for r in rows)
            if cursor>last:
                con.execute("""UPDATE sync_peer_state SET last_outbound_at=?,last_outbound_cursor=?,
                    last_outbound_count=?,last_outbound_sha256=?,last_error='' WHERE peer_id=?""",
                    (_now(),cursor,count,actual,peer))
            else:
                con.execute("UPDATE sync_peer_state SET last_outbound_at=?,last_outbound_count=0,last_error='' WHERE peer_id=?",
                            (_now(),peer))
            con.commit()
            return handler._json(200,{"ok":True,"peer_id":peer,"acknowledged_cursor":cursor,
                "acknowledged_events":count,"batch_sha256":actual,"replayed":count==0,"committed_cursor":max(last,cursor)})
        if cursor<last:
            return handler._json(409,{"ok":False,"error":"sync cursor moved backwards","cursor":last})
        if cursor==last:
            empty_sha=_sha([])
            if not (hmac.compare_digest(digest,state["last_outbound_sha256"]) or
                    hmac.compare_digest(digest,empty_sha)):
                return handler._json(409,{"ok":False,"error":"replayed cursor has a different batch hash","cursor":last})
            con.execute("UPDATE sync_peer_state SET last_outbound_at=?,last_outbound_count=0,last_error='' WHERE peer_id=?",
                        (_now(),peer))
            return handler._json(200,{"ok":True,"peer_id":peer,"acknowledged_cursor":cursor,
                                      "acknowledged_events":0,"batch_sha256":digest,"replayed":True})
        rows=con.execute("SELECT seq,event_id,payload_sha256 FROM sync_outbox WHERE seq>? AND seq<=? ORDER BY seq",
                         (last,cursor)).fetchall()
        if not rows or rows[-1]["seq"] != cursor:
            con.execute("UPDATE sync_peer_state SET last_error=? WHERE peer_id=?",
                        ("ACK_CURSOR_NOT_IN_OUTBOX",peer))
            return handler._json(409,{"ok":False,"error":"cursor not in outbox","cursor":last})
        actual=_sha([[r["seq"],r["event_id"],r["payload_sha256"]] for r in rows])
        if not hmac.compare_digest(actual,digest):
            con.execute("UPDATE sync_peer_state SET last_error=? WHERE peer_id=?",
                        ("ACK_BATCH_HASH_MISMATCH",peer))
            return handler._json(409,{"ok":False,"error":"batch hash mismatch","expected":actual})
        con.execute("""UPDATE sync_peer_state SET last_outbound_at=?,last_outbound_cursor=?,
            last_outbound_count=?,last_outbound_sha256=?,last_error='' WHERE peer_id=?""",
            (_now(),cursor,len(rows),digest,peer))
    return handler._json(200,{"ok":True,"peer_id":peer,"acknowledged_cursor":cursor,
                              "acknowledged_events":len(rows),"batch_sha256":digest})


def _push(handler,body):
    if not _auth(handler): return
    peer=str(body.get("peer_id") or PEER_ID)
    origin=str(body.get("origin_id") or "")
    events=body.get("events")
    cursor=body.get("cursor",0)
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",peer) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}",origin):
        return handler._json(400,{"ok":False,"error":"peer_id and origin_id required"})
    if type(cursor) is not int or cursor<0 or not isinstance(events,list) or len(events)>500:
        return handler._json(400,{"ok":False,"error":"cursor>=0 and events<=500 required"})
    normalized=[]
    for event in events:
        if not isinstance(event,dict): return handler._json(400,{"ok":False,"error":"event must be object"})
        event_id=str(event.get("event_id") or "")
        event_type=str(event.get("event_type") or "")
        entity_key=str(event.get("entity_key") or "")
        payload=event.get("payload")
        claimed=str(event.get("payload_sha256") or "")
        if (not re.fullmatch(r"[A-Za-z0-9_.:-]{8,120}",event_id) or event_type not in ALLOWED_INBOUND or
            not entity_key or len(entity_key)>180 or not isinstance(payload,dict)):
            return handler._json(400,{"ok":False,"error":"invalid event fields"})
        actual=_sha(payload)
        if not hmac.compare_digest(actual,claimed):
            return handler._json(400,{"ok":False,"error":"payload hash mismatch"})
        normalized.append((event_id,event_type,entity_key,payload,actual))
    conflict=None
    with handler.db_module() as con:
        con.execute("BEGIN IMMEDIATE")
        state=_peer(con,peer)
        if cursor < state["last_inbound_cursor"]:
            return handler._json(409,{"ok":False,"error":"inbound cursor moved backwards",
                                     "cursor":state["last_inbound_cursor"]})
        seen={}
        for event_id,event_type,entity_key,payload,digest in normalized:
            identity=(event_type,entity_key,digest)
            prior=seen.get(event_id)
            if prior is not None and prior!=identity:
                conflict=(event_id,prior[2],digest)
                break
            seen[event_id]=identity
            old=con.execute("""SELECT event_type,entity_key,payload_sha256 FROM sync_inbox
              WHERE peer_id=? AND origin_id=? AND event_id=?""",(peer,origin,event_id)).fetchone()
            if old and (old["event_type"]!=event_type or old["entity_key"]!=entity_key or
                        not hmac.compare_digest(old["payload_sha256"],digest)):
                conflict=(event_id,old["payload_sha256"],digest)
                break
        if conflict:
            con.execute("""INSERT INTO sync_conflicts
              (peer_id,origin_id,event_id,existing_sha256,received_sha256,detected_at)
              VALUES(?,?,?,?,?,?)""",(peer,origin,*conflict[0:1],conflict[1],conflict[2],_now()))
            con.execute("UPDATE sync_peer_state SET last_error=? WHERE peer_id=?",
                        ("EVENT_ID_CONTENT_CONFLICT",peer))
            con.commit()
            return handler._json(409,{"ok":False,"error":"event id has different content","event_id":conflict[0]})
        at=_now()
        for event_id,event_type,entity_key,payload,digest in normalized:
            con.execute("""INSERT OR IGNORE INTO sync_inbox
              (peer_id,origin_id,event_id,event_type,entity_key,payload_json,payload_sha256,received_at)
              VALUES(?,?,?,?,?,?,?,?)""",
              (peer,origin,event_id,event_type,entity_key,
               json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":")),digest,at))
        _peer(con,peer)
        con.execute("""UPDATE sync_peer_state SET last_inbound_at=?,last_inbound_cursor=?,
          last_inbound_count=?,last_error='' WHERE peer_id=?""",(at,cursor,len(normalized),peer))
        con.commit()
    return handler._json(200,{"ok":True,"peer_id":peer,"received_events":len(normalized),
                              "cursor":cursor,"status":"RECEIVED"})


def _status(handler):
    if not handler._admin():
        return handler._json(403,{"ok":False,"error":"admin auth required"})
    with handler.db_module() as con:
        state=_peer(con)
        pending=con.execute("SELECT COUNT(*) AS n FROM sync_outbox WHERE seq>?",(state["last_outbound_cursor"],)).fetchone()["n"]
        inbox=con.execute("SELECT COUNT(*) AS n FROM sync_inbox WHERE peer_id=?",(PEER_ID,)).fetchone()["n"]
        conflicts=con.execute("SELECT COUNT(*) AS n FROM sync_conflicts WHERE peer_id=?",(PEER_ID,)).fetchone()["n"]
        manifest_row=con.execute("""SELECT payload_json,payload_sha256,received_at FROM sync_inbox
          WHERE peer_id=? AND event_type='server_manifest' ORDER BY received_at DESC,rowid DESC LIMIT 1""",
          (PEER_ID,)).fetchone()
        server_manifest=json.loads(manifest_row["payload_json"]) if manifest_row else None
        server_manifest_sha=manifest_row["payload_sha256"] if manifest_row else ""
        inbound_rows=con.execute("""SELECT event_id,event_type,entity_key,payload_json,
          payload_sha256,received_at FROM sync_inbox WHERE peer_id=? AND origin_id='main-server'
          ORDER BY received_at DESC,rowid DESC LIMIT 100""",(PEER_ID,)).fetchall()
        server_events=[{"event_id":r["event_id"],"event_type":r["event_type"],
          "entity_key":r["entity_key"],"payload":json.loads(r["payload_json"]),
          "payload_sha256":r["payload_sha256"],"received_at":r["received_at"]} for r in inbound_rows]
        now=_now()
        in_age=now-state["last_inbound_at"] if state["last_inbound_at"] else None
        out_age=now-state["last_outbound_at"] if state["last_outbound_at"] else None
        if not SYNC_TOKEN: status="NOT_CONFIGURED"
        elif conflicts: status="CONFLICT"
        elif in_age is None or out_age is None: status="WAITING"
        elif in_age>4500 or out_age>4500: status="STALE"
        elif pending: status="PENDING_OUTBOX"
        else: status="SYNCED"
        return handler._json(200,{"ok":True,"peer_id":PEER_ID,"status":status,
          "expected_interval_seconds":3600,"stale_after_seconds":4500,
          "last_inbound_at":state["last_inbound_at"] or None,"inbound_age_seconds":in_age,
          "last_inbound_cursor":state["last_inbound_cursor"],"last_inbound_count":state["last_inbound_count"],
          "last_outbound_at":state["last_outbound_at"] or None,"outbound_age_seconds":out_age,
          "last_outbound_cursor":state["last_outbound_cursor"],"last_outbound_count":state["last_outbound_count"],
          "last_outbound_sha256":state["last_outbound_sha256"],"pending_outbox":pending,
          "inbox_events":inbox,"conflicts":conflicts,"last_error":state["last_error"],
          "server_manifest":server_manifest,"server_manifest_sha256":server_manifest_sha,
          "server_events":server_events})


def route(handler,method,path,query):
    if path not in ("/api/sync/pull","/api/sync/ack","/api/sync/push","/api/admin/sync/status"):
        return False
    try:
        if path=="/api/admin/sync/status" and method=="GET":
            _status(handler); return True
        if path=="/api/sync/pull" and method=="GET":
            _pull(handler,query); return True
        if method!="POST":
            handler._json(405,{"ok":False,"error":"method not allowed"}); return True
        body=handler._body()
        if path=="/api/sync/ack": _ack(handler,body)
        elif path=="/api/sync/push": _push(handler,body)
        else: handler._json(404,{"ok":False,"error":"not found"})
        return True
    except (ValueError,TypeError,sqlite3.Error) as exc:
        handler._json(400,{"ok":False,"error":str(exc)[:160]})
        return True
    except Exception as exc:
        handler._json(500,{"ok":False,"error":type(exc).__name__})
        return True
