"""Opt-in administrator Web Push; generic payload, no AI calls."""
import base64, json, os, sqlite3, threading, time, logging
from urllib.parse import urlsplit

SCHEMA = """CREATE TABLE IF NOT EXISTS push_subscriptions(endpoint TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS push_events(id TEXT PRIMARY KEY, created INTEGER NOT NULL, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS push_deliveries(event_id TEXT NOT NULL, endpoint TEXT NOT NULL, state TEXT NOT NULL, PRIMARY KEY(event_id,endpoint));"""
ALLOWED = {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com", "wns.windows.com"}
def allowed(endpoint):
    try:
        u=urlsplit(endpoint)
        return u.scheme=="https" and u.hostname in ALLOWED and not u.username and not u.password and u.port in (None,443) and bool(u.path) and not u.fragment
    except ValueError:
        return False
def config():
    return os.getenv("CONTROLLER_VAPID_PUBLIC",""), os.getenv("CONTROLLER_VAPID_PRIVATE",""), os.getenv("CONTROLLER_VAPID_SUBJECT","")
def ready():
    try:
        import pywebpush
        return all(config())
    except ImportError:
        return False
def ensure(con):
    for sql in SCHEMA.split(";"):
        if sql.strip(): con.execute(sql)
def valid_key(value, size):
    try:
        return isinstance(value,str) and len(base64.urlsafe_b64decode(value+"="*(-len(value)%4)))==size
    except (ValueError, TypeError): return False
def route(handler, method, path, db):
    if path not in ("/api/admin/push/config","/api/admin/push/subscribe","/api/admin/push/unsubscribe","/api/admin/push/test","/api/admin/push/status"): return False
    if not handler._admin():
        handler._json(403,{"ok":False}); return True
    if method=="GET" and path.endswith("/config"):
        handler._json(200,{"ok":True,"enabled":ready(),"public_key":config()[0] if ready() else ""}); return True
    if method=="GET" and path.endswith("/status"):
        with db() as con:
            ensure(con)
            counts=dict(con.execute("SELECT state,COUNT(*) FROM push_deliveries GROUP BY state").fetchall())
            handler._json(200,{"ok":True,"enabled":ready(),"subscriptions":con.execute("SELECT COUNT(*) FROM push_subscriptions").fetchone()[0],"deliveries":counts})
        return True
    if method!="POST":
        handler._json(405,{"ok":False}); return True
    b=handler._body()
    if path.endswith("/test"):
        if not ready(): handler._json(503,{"ok":False,"error":"push not configured"}); return True
        with db() as con:
            ensure(con)
            if not con.execute("SELECT 1 FROM push_subscriptions LIMIT 1").fetchone():
                handler._json(409,{"ok":False,"error":"no registered device"}); return True
        event="test-"+str(time.time_ns())
        enqueue(db,event)
        handler._json(202,{"ok":True,"event":event,"status":"queued"}); return True
    ep=b.get("endpoint","")
    if not isinstance(ep,str) or len(ep)>2048 or not allowed(ep):
        handler._json(400,{"ok":False,"error":"unsupported push endpoint"}); return True
    with db() as con:
        ensure(con)
        if path.endswith("/unsubscribe"):
            con.execute("DELETE FROM push_subscriptions WHERE endpoint=?",(ep,))
            con.execute("UPDATE push_deliveries SET state='cancelled' WHERE endpoint=? AND state='queued'",(ep,))
        else:
            keys=b.get("keys") or {}
            if not ready() or not isinstance(keys,dict) or not valid_key(keys.get("p256dh"),65) or not valid_key(keys.get("auth"),16):
                handler._json(400,{"ok":False,"error":"invalid subscription or disabled"}); return True
            con.execute("INSERT OR REPLACE INTO push_subscriptions VALUES(?,?)",(ep,json.dumps({"endpoint":ep,"keys":{"p256dh":keys["p256dh"],"auth":keys["auth"]}})))
    handler._json(200,{"ok":True}); return True
def enqueue(db,event):
    with db() as con:
        ensure(con)
        cur=con.execute("INSERT OR IGNORE INTO push_events VALUES(?,?,'queued')",(event,int(time.time())))
        if cur.rowcount:
            con.execute("INSERT INTO push_deliveries SELECT ?,endpoint,'queued' FROM push_subscriptions",(event,))
def deliver_once(db):
    if not ready(): return
    from pywebpush import webpush, WebPushException
    _,private,subject=config()
    with db() as con:
        ensure(con)
        rows=con.execute("SELECT d.event_id,d.endpoint,s.body FROM push_deliveries d JOIN push_subscriptions s ON s.endpoint=d.endpoint WHERE d.state='queued' LIMIT 20").fetchall()
    for event,ep,body in rows:
        with db() as con:
            if not con.execute("UPDATE push_deliveries SET state='sending' WHERE event_id=? AND endpoint=? AND state='queued'",(event,ep)).rowcount: continue
        state="failed"
        try:
            if allowed(ep):
                webpush(subscription_info=json.loads(body),data=json.dumps({"title":"BIDGUARD 관제기","body":"관리자 확인이 필요한 알림이 있습니다."},ensure_ascii=False),vapid_private_key=private,vapid_claims={"sub":subject},ttl=300,timeout=10)
                state="accepted"
        except WebPushException as e:
            if getattr(e.response,"status_code",None) in (404,410):
                with db() as con: con.execute("DELETE FROM push_subscriptions WHERE endpoint=?",(ep,))
        except Exception as exc:
            logging.warning("push delivery failed: %s",type(exc).__name__)
        with db() as con:
            con.execute("UPDATE push_deliveries SET state=? WHERE event_id=? AND endpoint=?",(state,event,ep))
    with db() as con:
        con.execute("UPDATE push_events SET state='processed' WHERE state='queued' AND NOT EXISTS(SELECT 1 FROM push_deliveries d WHERE d.event_id=push_events.id AND d.state IN ('queued','sending'))")
def loop(db):
    while True:
        try: deliver_once(db)
        except Exception as exc: logging.warning("push worker error: %s",type(exc).__name__)
        time.sleep(10)
