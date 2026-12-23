"""Single designated Grok worker, no shell commands or device credentials."""
import hmac
import os
import time
import uuid
from contextlib import closing

ADMIN = '/api/admin/grok'
BOT = '/api/bot/direct/'
ACTIONS = ('CHECK_UPGRADE', 'CHECK_STALL', 'CHECK_CONNECTION')
ACK_OVERDUE_SECONDS = 900  # diagnosis only; never retry uncertain accepted jobs


def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS grok_seen(id INTEGER PRIMARY KEY, seen INTEGER);
    CREATE TABLE IF NOT EXISTS grok_jobs(
      id TEXT PRIMARY KEY, target TEXT NOT NULL, action TEXT NOT NULL,
      status TEXT NOT NULL, created INTEGER NOT NULL, ack INTEGER,
      finished INTEGER, result TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS grok_active ON grok_jobs(target,action)
      WHERE status IN ('PENDING','ACK');
    CREATE TRIGGER IF NOT EXISTS grok_upgrade_failure
    AFTER UPDATE OF status ON mailbox_deliveries
    WHEN NEW.status IN ('FAILED','REJECTED','UNCERTAIN') AND OLD.status<>NEW.status
      AND EXISTS(SELECT 1 FROM mailbox_messages WHERE id=NEW.id AND
                 action IN ('SUPERVISOR_UPGRADE','SUPERVISOR_INSTALL'))
    BEGIN
      INSERT INTO grok_jobs(id,target,action,status,created)
      VALUES(lower(hex(randomblob(16))),NEW.name,'CHECK_UPGRADE','PENDING',NEW.at)
      ON CONFLICT DO NOTHING;
    END;
    """)


def process(con, path, data, stamp):
    con.execute("BEGIN IMMEDIATE")
    con.execute("""UPDATE grok_jobs SET status='EXPIRED',finished=?
                 WHERE status='PENDING' AND created<=?""", (stamp, stamp-3600))
    if path == ADMIN:
        if data is not None:
            action, target = data.get('action'), data.get('target')
            if action not in ACTIONS or not isinstance(target, str):
                raise ValueError('invalid action or target')
            if target not in ('controller','fleet') and not con.execute(
                "SELECT 1 FROM collectors WHERE status='approved' AND name=?", (target,)
            ).fetchone():
                raise ValueError('unknown target')
            con.execute("INSERT OR IGNORE INTO grok_jobs(id,target,action,status,created) VALUES(?,?,?,'PENDING',?)",
                        (uuid.uuid4().hex,target,action,stamp))
        seen = con.execute('SELECT seen FROM grok_seen WHERE id=1').fetchone()
        counts = con.execute("""SELECT
          count(CASE WHEN status='PENDING' THEN 1 END),
          count(CASE WHEN status='ACK' THEN 1 END),
          count(CASE WHEN status='ACK' AND ack<=? THEN 1 END)
          FROM grok_jobs""", (stamp-ACK_OVERDUE_SECONDS,)).fetchone()
        jobs = con.execute("""SELECT *, CASE WHEN status='ACK' AND ack<=?
                            THEN 1 ELSE 0 END AS ack_overdue FROM grok_jobs
                            ORDER BY status='PENDING' DESC, status='ACK' DESC,
                            created DESC,rowid DESC LIMIT 100""",
                           (stamp-ACK_OVERDUE_SECONDS,))
        return dict(online=bool(seen and stamp-150 <= seen[0] <= stamp),
                    last_seen=seen[0] if seen else None, jobs=[dict(j) for j in jobs],
                    pending_count=counts[0], ack_count=counts[1], overdue_ack_count=counts[2])
    if path == BOT+'poll':
        con.execute('INSERT OR REPLACE INTO grok_seen VALUES(1,?)',(stamp,))
        jobs = con.execute("""SELECT id,target,action,status,created,ack FROM grok_jobs
                            WHERE status IN ('PENDING','ACK') ORDER BY status='PENDING' DESC, created,rowid LIMIT 100""")
        return dict(jobs=[dict(j) for j in jobs], next_poll_seconds=60)
    job_id = data.get('id')
    if not isinstance(job_id,str):
        raise ValueError('missing job id')
    job = con.execute('SELECT * FROM grok_jobs WHERE id=?',(job_id,)).fetchone()
    if not job:
        raise ValueError('unknown job')
    if path == BOT+'ack':
        if job['status'] not in ('PENDING','ACK'):
            raise ValueError('closed job')
        con.execute("UPDATE grok_jobs SET status='ACK',ack=coalesce(ack,?) WHERE id=?", (stamp,job_id))
        return dict(id=job_id, status='ACK', first=job['status']=='PENDING')
    status, result = data.get('status'), data.get('result')
    if status not in ('DONE','BLOCKED','FAILED') or not isinstance(result,str) or not 1 <= len(result.strip()) <= len(result) <= 1000:
        raise ValueError('invalid result')
    if job['status']=='ACK':
        con.execute("UPDATE grok_jobs SET status=?,finished=?,result=? WHERE id=?",(status,stamp,result,job_id))
    elif (job['status'],job['result']) != (status,result):
        raise ValueError('ACK required or result conflict')
    return dict(id=job_id,status=status)


def route(h, method, path, db):
    if path == ADMIN and method in ('GET','POST'):
        allowed = h._admin()
    elif path in (BOT+'poll', BOT+'ack', BOT+'result') and method=='POST':
        secret = os.environ.get('GROK_DIRECT_TOKEN','')
        allowed = len(secret)>=32 and hmac.compare_digest(secret.encode(),h.headers.get('X-Grok-Token','').encode())
    else:
        return False
    if not allowed:
        h._json(403,dict(ok=False))
        return True
    data = h._body() if method=='POST' else None
    with closing(db()) as con, con:
        response = process(con,path,data,int(time.time()))
    h._json(200,dict(ok=True,**response))
    return True
