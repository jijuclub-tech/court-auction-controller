"""BIDGUARD two-collector central lease queue. Additive, stdlib only."""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

KINDS = {'appraisal', 'sale_spec', 'registry', 'case_status', 'other'}
SHA = re.compile(r'^[a-f0-9]{64}$')
LEASE_SECONDS = 900
STALE_HEARTBEAT_SECONDS = 600

def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS central_jobs (
      job_id TEXT PRIMARY KEY,
      work_key TEXT NOT NULL UNIQUE,
      source_id TEXT NOT NULL,
      court_id TEXT NOT NULL,
      case_no TEXT NOT NULL,
      item_no TEXT NOT NULL,
      doc_type TEXT NOT NULL,
      doc_version TEXT NOT NULL,
      work_class TEXT NOT NULL DEFAULT 'COURT_AUCTION',
      target_name TEXT,
      route_network_group TEXT,
      priority INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'PENDING',
      assignee TEXT,
      lease_epoch INTEGER NOT NULL DEFAULT 0,
      lease_until INTEGER NOT NULL DEFAULT 0,
      created_at INTEGER NOT NULL,
      updated_at INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS central_jobs_claim_idx
      ON central_jobs(status,target_name,priority,created_at);
    CREATE TABLE IF NOT EXISTS central_job_events (
      event_id TEXT PRIMARY KEY,
      job_id TEXT NOT NULL,
      collector TEXT NOT NULL,
      lease_epoch INTEGER NOT NULL,
      kind TEXT NOT NULL,
      payload_sha256 TEXT NOT NULL,
      created_at INTEGER NOT NULL,
      FOREIGN KEY(job_id) REFERENCES central_jobs(job_id));
    CREATE TABLE IF NOT EXISTS central_job_reports (
      job_id TEXT PRIMARY KEY,
      event_id TEXT NOT NULL UNIQUE,
      outcome TEXT NOT NULL,
      sha256 TEXT,
      size_bytes INTEGER,
      nas_path TEXT,
      verified_at INTEGER,
      reported_at INTEGER NOT NULL,
      FOREIGN KEY(job_id) REFERENCES central_jobs(job_id));
    CREATE TABLE IF NOT EXISTS collector_networks (
      name TEXT PRIMARY KEY, network_group TEXT NOT NULL, updated_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS collector_pauses (
      name TEXT PRIMARY KEY, paused_at INTEGER NOT NULL, error_code TEXT NOT NULL,
      detail TEXT NOT NULL DEFAULT '', good_health_count INTEGER NOT NULL DEFAULT 0,
      last_health_at INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS collector_health_events (
      event_id TEXT PRIMARY KEY, name TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
      received_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS source_holds (
      source_id TEXT PRIMARY KEY, held_at INTEGER NOT NULL, held_by TEXT NOT NULL,
      error_code TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
    CREATE TABLE IF NOT EXISTS collector_network_limits (
      network_group TEXT PRIMARY KEY, consecutive_429 INTEGER NOT NULL DEFAULT 0,
      cooldown_until INTEGER NOT NULL DEFAULT 0, last_429_at INTEGER NOT NULL DEFAULT 0,
      last_event_id TEXT NOT NULL DEFAULT '');
    """)
    # Additive migration for databases created before same-IP retry pinning.
    columns={r['name'] for r in con.execute('PRAGMA table_info(central_jobs)').fetchall()}
    if 'route_network_group' not in columns:
        con.execute('ALTER TABLE central_jobs ADD COLUMN route_network_group TEXT')
    if 'work_class' not in columns:
        con.execute("ALTER TABLE central_jobs ADD COLUMN work_class TEXT NOT NULL DEFAULT 'COURT_AUCTION'")

def _job(row):
    return {k: row[k] for k in ('job_id','source_id','court_id','case_no','item_no','doc_type',
                                'doc_version','work_class','target_name','priority','status','assignee',
                                'lease_epoch','lease_until')} if row else None

WORKER_LOCAL_ERRORS = {'PROCESS_CRASH','BROWSER_CRASH','LOCAL_STORAGE_ERROR',
                       'LOCAL_NETWORK_ERROR','UI_STALLED','OUT_OF_MEMORY',
                       'PICO_DISCONNECTED','LOCAL_PC_FAILURE'}

def worker_error(con, name, b):
    """Pause auction work on a broken PC and reassign its unique job to a healthy peer."""
    event_id=str(b.get('event_id') or '')
    error_code=str(b.get('error_code') or '').upper()
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{8,120}',event_id):
        raise ValueError('stable event_id required')
    if error_code not in WORKER_LOCAL_ERRORS:
        raise ValueError('error_code must identify a local PC/collector failure; source blocks use rate-limit path')
    if type(b.get('request_started')) is not bool:
        raise ValueError('request_started boolean required for failover audit')
    if b.get('source_access_blocked') is not False:
        raise ValueError('source access blocks must be held at the source, not failed over')
    payload=json.dumps({'job_id':b.get('job_id'),'lease_epoch':b.get('lease_epoch'),
                        'error_code':error_code,'request_started':b['request_started'],
                        'source_access_blocked':False,'detail':str(b.get('detail') or '')[:160]},sort_keys=True,separators=(',',':'))
    digest=hashlib.sha256(payload.encode()).hexdigest()
    con.execute('BEGIN IMMEDIATE')
    try:
        old=con.execute('SELECT payload_sha256 FROM central_job_events WHERE event_id=?',(event_id,)).fetchone()
        if old:
            if not hmac.compare_digest(old['payload_sha256'],digest):
                raise FileExistsError('same event_id with different content')
            con.commit()
            return {'status':'DUPLICATE_DELIVERY','event_id':event_id,'worker_paused':True}
        job=_owned(con,name,b,('LEASED','ACKED'))
        now=_clock()
        con.execute('INSERT INTO central_job_events VALUES (?,?,?,?,?,?,?)',
                    (event_id,job['job_id'],name,job['lease_epoch'],'worker_error',digest,now))
        con.execute('INSERT INTO collector_pauses(name,paused_at,error_code,detail) VALUES(?,?,?,?) '
                    'ON CONFLICT(name) DO UPDATE SET paused_at=excluded.paused_at,error_code=excluded.error_code,detail=excluded.detail,good_health_count=0,last_health_at=0',
                    (name,now,error_code,str(b.get('detail') or '')[:160]))
        # Return every unfinished lease from this failed PC to the shared
        # queue; stable job IDs and a new lease epoch prevent double ownership.
        con.execute("UPDATE central_jobs SET target_name=NULL,route_network_group=NULL,updated_at=? "
                    "WHERE status='PENDING' AND target_name=?",(now,name))
        active=con.execute("UPDATE central_jobs SET status='PENDING',assignee=NULL,lease_until=0,"
                    "lease_epoch=lease_epoch+1,target_name=NULL,route_network_group=NULL,updated_at=? "
                    "WHERE assignee=? AND status IN ('LEASED','ACKED')",(now,name))
        con.commit()
        return {'status':'PENDING','job_id':job['job_id'],'worker_paused':True,
                'stop_current_task':True,'preferred_work_class':'OTHER_INFO',
                'reassigned':True,'reassigned_jobs':active.rowcount,
                'request_started':b['request_started'],'reason':'LOCAL_FAILURE_FAILOVER'}
    except Exception:
        con.rollback()
        raise

SOURCE_BLOCK_ERRORS={'HTTP_403','IP_BLOCK','CAPTCHA','AUTH_REQUIRED','MAINTENANCE','SOURCE_ACCESS_DENIED'}

def hold_source(con, name, b):
    event_id=str(b.get('event_id') or '')
    source_id=str(b.get('source_id') or '').strip()
    error_code=str(b.get('error_code') or '').upper()
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{8,120}',event_id):
        raise ValueError('stable event_id required')
    if not source_id or len(source_id)>120 or error_code not in SOURCE_BLOCK_ERRORS:
        raise ValueError('source_id and recognized source block error required')
    payload=json.dumps({'job_id':b.get('job_id'),'lease_epoch':b.get('lease_epoch'),
                        'source_id':source_id,'error_code':error_code,
                        'detail':str(b.get('detail') or '')[:160]},sort_keys=True,separators=(',',':'))
    digest=hashlib.sha256(payload.encode()).hexdigest()
    con.execute('BEGIN IMMEDIATE')
    try:
        old=con.execute('SELECT payload_sha256 FROM central_job_events WHERE event_id=?',(event_id,)).fetchone()
        if old:
            if not hmac.compare_digest(old['payload_sha256'],digest):
                raise FileExistsError('same event_id with different content')
            con.commit()
            return {'status':'DUPLICATE_DELIVERY','source_held':True}
        job=_owned(con,name,b,('LEASED','ACKED'))
        if job['source_id']!=source_id:
            raise ValueError('source_id does not match leased job')
        now=_clock()
        con.execute('INSERT INTO central_job_events VALUES (?,?,?,?,?,?,?)',
                    (event_id,job['job_id'],name,job['lease_epoch'],'source_access_block',digest,now))
        con.execute('INSERT INTO source_holds VALUES (?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET '
                    'held_at=excluded.held_at,held_by=excluded.held_by,error_code=excluded.error_code,detail=excluded.detail',
                    (source_id,now,name,error_code,str(b.get('detail') or '')[:160]))
        con.execute('INSERT INTO collector_pauses(name,paused_at,error_code,detail,good_health_count,last_health_at) '
                    'VALUES(?,?,?,?,0,0) ON CONFLICT(name) DO UPDATE SET paused_at=excluded.paused_at,'
                    'error_code=excluded.error_code,detail=excluded.detail,good_health_count=0,last_health_at=0',
                    (name,now,error_code,str(b.get('detail') or '')[:160]))
        # Stop this lease at the reporter's case boundary. Other active cases
        # keep their lease and may finish; source_holds blocks their next claim.
        con.execute("UPDATE central_jobs SET status='PENDING',assignee=NULL,lease_until=0,"
                    "lease_epoch=lease_epoch+1,route_network_group=NULL,updated_at=? WHERE job_id=?",
                    (now,job['job_id']))
        con.commit()
        return {'status':'SOURCE_HELD','source_id':source_id,'held_by':name,
                'stop_current_task':True,'preferred_work_class':'OTHER_INFO'}
    except Exception:
        con.rollback()
        raise

def release_source(con, source_id):
    cur=con.execute('DELETE FROM source_holds WHERE source_id=?',(source_id,))
    if not cur.rowcount:
        raise ValueError('source is not held')
    con.execute("UPDATE central_jobs SET route_network_group=NULL,updated_at=? WHERE source_id=? AND status='PENDING'",
                (_clock(),source_id))
    return {'source_id':source_id,'released':True}

def report_health(con, name, b):
    event_id=str(b.get('event_id') or '')
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{8,120}',event_id):
        raise ValueError('stable health event_id required')
    payload=json.dumps({'state':b.get('state'),'checks_ok':b.get('checks_ok')},sort_keys=True,separators=(',',':'))
    digest=hashlib.sha256(payload.encode()).hexdigest()
    old=con.execute('SELECT payload_sha256 FROM collector_health_events WHERE event_id=?',(event_id,)).fetchone()
    if old:
        if not hmac.compare_digest(old['payload_sha256'],digest):
            raise FileExistsError('same health event_id with different content')
        return {'status':'DUPLICATE_DELIVERY','auto_resumed':False}
    now=_clock()
    con.execute('INSERT INTO collector_health_events VALUES (?,?,?,?)',(event_id,name,digest,now))
    if b.get('state')!='READY' or b.get('checks_ok') is not True:
        con.execute('UPDATE collector_pauses SET good_health_count=0,last_health_at=? WHERE name=?',(now,name))
        return {'status':'STILL_PAUSED','required_healthy_reports':3}
    row=con.execute('SELECT good_health_count,last_health_at,error_code FROM collector_pauses WHERE name=?',(name,)).fetchone()
    if not row:
        return {'status':'ACTIVE','auto_resumed':False}
    if row['error_code'] in ('MANUAL_PAUSE','MANUAL_STOP'):
        return {'status':'MANUAL_HOLD','auto_resumed':False}
    last=int(row['last_health_at'] or 0)
    if last and now-last<30:
        return {'status':'HEALTH_SAMPLE_TOO_SOON','auto_resumed':False,'retry_after_seconds':30-(now-last)}
    count=int(row['good_health_count'])+1 if not last or now-last<=300 else 1
    if count>=3:
        con.execute('DELETE FROM collector_pauses WHERE name=?',(name,))
        return {'status':'AUTO_RESUMED','auto_resumed':True,'healthy_reports':count}
    con.execute('UPDATE collector_pauses SET good_health_count=?,last_health_at=? WHERE name=?',(count,now,name))
    return {'status':'RECOVERY_CHECK','auto_resumed':False,'healthy_reports':count,'required_healthy_reports':3}

def resume_collector(con, name):
    cur=con.execute('DELETE FROM collector_pauses WHERE name=?',(name,))
    if not cur.rowcount:
        raise ValueError('collector is not paused')
    return {'name':name,'resumed':True}

def _clock():
    return int(time.time())

def _work_key(b):
    values = [str(b.get(k, '')).strip() for k in
              ('source_id','court_id','case_no','item_no','doc_type','doc_version')]
    if any(not v or len(v) > 120 for v in values):
        raise ValueError('source_id/court_id/case_no/item_no/doc_type/doc_version required (1..120)')
    if values[4] not in KINDS:
        raise ValueError('unknown doc_type')
    return json.dumps(values, ensure_ascii=False, separators=(',', ':'))

def enqueue(con, b):
    key = _work_key(b)
    work_class=str(b.get('work_class') or 'COURT_AUCTION').upper()
    if work_class not in ('COURT_AUCTION','OTHER_INFO'):
        raise ValueError('work_class must be COURT_AUCTION or OTHER_INFO')
    target = b.get('target_name') or None
    if target and (not isinstance(target, str) or len(target) > 60):
        raise ValueError('bad target_name')
    priority = int(b.get('priority', 0))
    if not -100 <= priority <= 100:
        raise ValueError('bad priority')
    now = _clock()
    con.execute('BEGIN IMMEDIATE')
    try:
        con.execute("""INSERT OR IGNORE INTO central_jobs
        (job_id,work_key,source_id,court_id,case_no,item_no,doc_type,doc_version,
         work_class,target_name,priority,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (uuid.uuid4().hex,key,*json.loads(key),work_class,target,priority,now,now))
        row = con.execute('SELECT * FROM central_jobs WHERE work_key=?',(key,)).fetchone()
        con.commit()
        return _job(row)
    except Exception:
        con.rollback()
        raise

def _collector_is_stale(con, name, now):
    row=con.execute('SELECT status,last_seen FROM collectors WHERE name=?',(name,)).fetchone()
    if not row or row['status']!='approved' or not row['last_seen']:
        return True
    try:
        seen=datetime.fromisoformat(str(row['last_seen']).replace('Z','+00:00'))
        if seen.tzinfo is None:
            seen=seen.replace(tzinfo=timezone.utc)
        return now-int(seen.timestamp()) >= STALE_HEARTBEAT_SECONDS
    except (TypeError,ValueError,OverflowError):
        return True


def _network_group(con, name):
    row=con.execute('SELECT network_group FROM collector_networks WHERE name=?',(name,)).fetchone()
    return row['network_group'] if row else 'UNASSIGNED:'+name

def _cooldown(con, group):
    row=con.execute('SELECT consecutive_429,cooldown_until,last_429_at,last_event_id FROM collector_network_limits WHERE network_group=?',(group,)).fetchone()
    return dict(row) if row else {'consecutive_429':0,'cooldown_until':0,'last_429_at':0,'last_event_id':''}

def set_network_group(con, b):
    name=str(b.get('name') or '').strip()
    group=str(b.get('network_group') or '').strip()
    if not name or len(name)>60 or not re.fullmatch(r'[A-Za-z0-9_.:-]{2,80}',group):
        raise ValueError('collector name and explicit network_group required')
    if not con.execute('SELECT 1 FROM collectors WHERE name=?',(name,)).fetchone():
        raise ValueError('collector must be registered before network assignment')
    con.execute('INSERT INTO collector_networks(name,network_group,updated_at) VALUES(?,?,?) '
                'ON CONFLICT(name) DO UPDATE SET network_group=excluded.network_group,updated_at=excluded.updated_at',
                (name,group,_clock()))
    return {'name':name,'network_group':group}

def _release_group_jobs(con, group, now):
    # Return unfinished leases to the same egress group after a 429. Never let
    # another public IP take over the same provider work as a rate-limit bypass.
    con.execute("""UPDATE central_jobs SET status='PENDING',assignee=NULL,lease_until=0,
      route_network_group=?,updated_at=?
      WHERE status IN ('LEASED','ACKED') AND assignee IN
        (SELECT name FROM collector_networks WHERE network_group=?)""",(group,now,group))

def rate_limit_429(con, name, b):
    event_id=str(b.get('event_id') or '')
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{8,120}',event_id):
        raise ValueError('stable event_id required')
    if b.get('status_code')!=429:
        raise ValueError('status_code must be 429')
    payload=json.dumps({'job_id':b.get('job_id'),'lease_epoch':b.get('lease_epoch'),
                        'status_code':429,'reason':str(b.get('reason') or '')[:120]},
                       sort_keys=True,separators=(',',':'))
    digest=hashlib.sha256(payload.encode()).hexdigest()
    con.execute('BEGIN IMMEDIATE')
    try:
        old=con.execute('SELECT payload_sha256 FROM central_job_events WHERE event_id=?',(event_id,)).fetchone()
        if old:
            if not hmac.compare_digest(old['payload_sha256'],digest):
                raise FileExistsError('same event_id with different content')
            con.commit()
            return {'status':'DUPLICATE_DELIVERY','event_id':event_id}
        job=_owned(con,name,b,('LEASED','ACKED'))
        now=_clock()
        group=_network_group(con,name)
        state=_cooldown(con,group)
        count=int(state['consecutive_429'])+1
        handoff=count>=2
        until=now+1800 if handoff else 0
        con.execute("""INSERT INTO collector_network_limits
          (network_group,consecutive_429,cooldown_until,last_429_at,last_event_id)
          VALUES(?,?,?,?,?) ON CONFLICT(network_group) DO UPDATE SET
          consecutive_429=excluded.consecutive_429,cooldown_until=excluded.cooldown_until,
          last_429_at=excluded.last_429_at,last_event_id=excluded.last_event_id""",
          (group,count,until,now,event_id))
        con.execute('INSERT INTO central_job_events VALUES (?,?,?,?,?,?,?)',
                    (event_id,job['job_id'],name,job['lease_epoch'],'rate_limit_429',digest,now))
        con.execute("""UPDATE central_jobs SET status='PENDING',assignee=NULL,lease_until=0,
          route_network_group=?,updated_at=? WHERE job_id=? AND status IN ('LEASED','ACKED')""",
          (group,now,job['job_id']))
        if handoff:
            _release_group_jobs(con,group,now)
        # Pin all queued work for this provider/source on the first 429 too;
        # another IP must not pick up the same source while it is rate-limited.
        con.execute("""UPDATE central_jobs SET route_network_group=?,updated_at=?
          WHERE source_id=? AND status='PENDING'""",(group,now,job['source_id']))
        con.commit()
        return {'status':'RATE_LIMIT_WAIT','network_group':group,'consecutive_429':count,
                'cross_network_handoff':False,'same_group_resume':True,
                'stop_current_task':handoff,'preferred_work_class':'OTHER_INFO' if handoff else 'COURT_AUCTION',
                'cooldown_until':until or None,'wait_seconds':1800 if handoff else 0,'job_status':'PENDING'}
    except Exception:
        con.rollback()
        raise

def claim(con, name, work_class='COURT_AUCTION', case_only=False):
    if work_class not in ('COURT_AUCTION','OTHER_INFO'):
        raise ValueError('unknown work_class')
    now = _clock()
    con.execute('BEGIN IMMEDIATE')
    try:
        group=_network_group(con,name)
        # Mark silent approved PCs unavailable even when they had no active lease.
        # Their next court assignment waits for three spaced READY health reports.
        for node in con.execute("SELECT name,last_seen FROM collectors WHERE status='approved' AND last_seen IS NOT NULL").fetchall():
            if _collector_is_stale(con,node['name'],now):
                con.execute("INSERT OR IGNORE INTO collector_pauses(name,paused_at,error_code,detail,good_health_count,last_health_at) "
                            "VALUES(?,?,?,?,0,0)",
                            (node['name'],now,'NO_HEARTBEAT','수집기 heartbeat가 10분 이상 보고되지 않음'))
        limit=_cooldown(con,group)
        if work_class=='COURT_AUCTION' and int(limit['cooldown_until'])>now:
            con.commit()
            return None
        # Keep a live collector's expired lease for review. If its heartbeat is stale,
        # fence the old lease, return the work to the shared queue, and hold that PC
        # out of court work until it sends three spaced READY reports.
        expired=con.execute("SELECT job_id,assignee,lease_epoch,target_name FROM central_jobs "
                            "WHERE status IN ('LEASED','ACKED') AND lease_until<=?",(now,)).fetchall()
        for old_job in expired:
            owner=str(old_job['assignee'] or '')
            if owner and _collector_is_stale(con,owner,now):
                con.execute("INSERT OR IGNORE INTO collector_pauses(name,paused_at,error_code,detail,good_health_count,last_health_at) "
                            "VALUES(?,?,?,?,0,0)",
                            (owner,now,'NO_HEARTBEAT','수집기 heartbeat가 10분 이상 끊긴 상태에서 작업 lease가 만료됨'))
                event_id='lease-requeued-'+str(old_job['job_id'])+'-'+str(old_job['lease_epoch'])
                payload=json.dumps({'job_id':old_job['job_id'],'previous_owner':owner,
                                    'lease_epoch':old_job['lease_epoch'],'reason':'STALE_HEARTBEAT'},
                                   sort_keys=True,separators=(',',':'))
                digest=hashlib.sha256(payload.encode()).hexdigest()
                con.execute("INSERT OR IGNORE INTO central_job_events "
                            "(event_id,job_id,collector,lease_epoch,kind,payload_sha256,created_at) "
                            "VALUES(?,?,?,?,?,?,?)",
                            (event_id,old_job['job_id'],owner,old_job['lease_epoch'],
                             'offline_lease_reassigned',digest,now))
                con.execute("UPDATE central_jobs SET status='PENDING',assignee=NULL,lease_until=0,"
                            "lease_epoch=lease_epoch+1,target_name=NULL,updated_at=? WHERE job_id=?",
                            (now,old_job['job_id']))
            else:
                con.execute("UPDATE central_jobs SET status='REVIEW',updated_at=? WHERE job_id=?",
                            (now,old_job['job_id']))
        own = con.execute("""SELECT * FROM central_jobs WHERE assignee=? AND work_class=?
          AND status IN ('LEASED','ACKED') AND lease_until>? ORDER BY created_at LIMIT 1""",(name,work_class,now)).fetchone()
        if own:
            result = _job(own)
        else:
            busy=con.execute("""SELECT 1 FROM central_jobs j
              LEFT JOIN collector_networks n ON n.name=j.assignee
              WHERE j.status IN ('LEASED','ACKED') AND j.lease_until>? AND j.assignee<>?
              AND COALESCE(n.network_group,'UNASSIGNED:'||j.assignee)=? LIMIT 1""",
              (now,name,group)).fetchone()
            if busy:
                con.commit()
                return None
            job = con.execute("""SELECT * FROM central_jobs WHERE status='PENDING'
                AND (?=0 OR (doc_type='case_status' AND doc_version='v1'
                     AND lower(source_id) IN ('court','courtauction','courtauction.go.kr','www.courtauction.go.kr','court_auction')
                     AND case_no NOT GLOB '*[^0-9]*' AND length(case_no) BETWEEN 10 AND 18
                     AND item_no NOT GLOB '*[^0-9]*' AND item_no GLOB '[1-9]*' AND length(item_no)<=6
                     AND court_id NOT GLOB '*[^A-Za-z0-9]*' AND length(court_id) BETWEEN 3 AND 15))
                AND work_class=? AND NOT EXISTS (SELECT 1 FROM source_holds sh WHERE sh.source_id=central_jobs.source_id)
                AND (target_name IS NULL OR target_name=?)
                AND (route_network_group IS NULL OR route_network_group=?)
                ORDER BY CASE WHEN target_name=? THEN 0 ELSE 1 END,
                priority DESC,created_at ASC,job_id ASC LIMIT 1""",(int(case_only),work_class,name,group,name)).fetchone()
            if job:
                con.execute("UPDATE central_jobs SET status='LEASED',assignee=?,lease_epoch=lease_epoch+1,lease_until=?,updated_at=? WHERE job_id=? AND status='PENDING'",
                            (name,now+LEASE_SECONDS,now,job['job_id']))
                job = con.execute('SELECT * FROM central_jobs WHERE job_id=?',(job['job_id'],)).fetchone()
            result = _job(job)
        con.commit()
        return result
    except Exception:
        con.rollback()
        raise

def _owned(con, name, b, allowed):
    job = con.execute('SELECT * FROM central_jobs WHERE job_id=?',(str(b.get('job_id','')),)).fetchone()
    if not job or job['assignee'] != name or job['status'] not in allowed or job['lease_epoch'] != int(b.get('lease_epoch',-1)):
        raise PermissionError('job lease does not belong to collector')
    if job['lease_until'] <= _clock():
        raise PermissionError('job lease expired; reconcile with controller')
    return job

def ack(con, name, b):
    con.execute('BEGIN IMMEDIATE')
    try:
        job = _owned(con,name,b,('LEASED','ACKED'))
        now = _clock()
        con.execute("UPDATE central_jobs SET status='ACKED',lease_until=?,updated_at=? WHERE job_id=?",
                    (now+LEASE_SECONDS,now,job['job_id']))
        con.commit()
        return {'job_id':job['job_id'],'status':'ACKED','lease_until':now+LEASE_SECONDS}
    except Exception:
        con.rollback()
        raise

def report(con, name, b):
    event_id = str(b.get('event_id') or '')
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{8,120}', event_id):
        raise ValueError('event_id required')
    outcome = b.get('outcome')
    if outcome not in ('success','failure','duplicate'):
        raise ValueError('bad outcome')
    sha = str(b.get('sha256') or '').lower()
    size = b.get('size_bytes')
    if outcome == 'success' and (not SHA.fullmatch(sha) or type(size) is not int or size <= 0):
        raise ValueError('success requires sha256 and positive size_bytes')
    payload = json.dumps({k:b.get(k) for k in ('job_id','lease_epoch','outcome','sha256','size_bytes')},
                         sort_keys=True,separators=(',',':'))
    digest = hashlib.sha256(payload.encode()).hexdigest()
    con.execute('BEGIN IMMEDIATE')
    try:
        existing = con.execute('SELECT payload_sha256,job_id FROM central_job_events WHERE event_id=?',(event_id,)).fetchone()
        if existing:
            if not hmac.compare_digest(existing['payload_sha256'],digest):
                raise FileExistsError('same event_id with different content')
            con.commit()
            return {'status':'DUPLICATE_DELIVERY','event_id':event_id}
        job = _owned(con,name,b,('ACKED',))
        now = _clock()
        con.execute('INSERT INTO central_job_events VALUES (?,?,?,?,?,?,?)',
                    (event_id,job['job_id'],name,job['lease_epoch'],'report',digest,now))
        con.execute('INSERT INTO central_job_reports (job_id,event_id,outcome,sha256,size_bytes,reported_at) VALUES (?,?,?,?,?,?)',
                    (job['job_id'],event_id,outcome,sha or None,size,now))
        state = 'REPORTED' if outcome == 'success' else ('SKIPPED' if outcome == 'duplicate' else 'FAILED')
        con.execute('UPDATE central_jobs SET status=?,updated_at=? WHERE job_id=?',(state,now,job['job_id']))
        if outcome in ('success','duplicate') and job['work_class']=='COURT_AUCTION':
            group=_network_group(con,name)
            con.execute("""UPDATE collector_network_limits SET consecutive_429=0,cooldown_until=0
              WHERE network_group=?""",(group,))
        con.commit()
        return {'job_id':job['job_id'],'status':state,'verified':False}
    except Exception:
        con.rollback()
        raise

def reconcile(con, b):
    job_id = str(b.get('job_id') or '')
    con.execute('BEGIN IMMEDIATE')
    try:
        row = con.execute('SELECT * FROM central_jobs WHERE job_id=?',(job_id,)).fetchone()
        if not row or row['status'] not in ('REVIEW','FAILED'):
            raise ValueError('only REVIEW/FAILED jobs may be manually requeued')
        con.execute("""UPDATE central_jobs SET status='PENDING',assignee=NULL,lease_until=0,
          route_network_group=NULL,updated_at=? WHERE job_id=?""",(_clock(),job_id))
        con.commit()
        return {'job_id':job_id,'status':'PENDING'}
    except Exception:
        con.rollback()
        raise

def verify(con,b):
    """Confirm actual NAS bytes, not the collector's asserted checksum."""
    root = os.environ.get('BIDGUARD_NAS_ROOT','')
    if not root or not os.path.ismount(root):
        raise ValueError('NAS not mounted')
    rel = str(b.get('nas_relative_path') or '')
    if not rel or Path(rel).is_absolute() or '..' in Path(rel).parts:
        raise ValueError('invalid relative NAS path')
    base = Path(root).resolve(strict=True)
    candidate = (base/rel).resolve(strict=True)
    if base not in candidate.parents or not candidate.is_file():
        raise ValueError('path outside NAS or not a file')
    with con:
        row = con.execute("""SELECT j.status,r.sha256,r.size_bytes FROM central_jobs j JOIN central_job_reports r
                             ON j.job_id=r.job_id WHERE j.job_id=?""",(str(b.get('job_id') or ''),)).fetchone()
        if not row or row['status'] != 'REPORTED':
            raise ValueError('not awaiting file verification')
        h = hashlib.sha256()
        total = 0
        with candidate.open('rb') as file:
            for buf in iter(lambda: file.read(1024*1024), b''):
                h.update(buf)
                total += len(buf)
        if total != row['size_bytes'] or not hmac.compare_digest(h.hexdigest(),row['sha256']):
            raise ValueError('NAS SHA/size mismatch')
        con.execute('UPDATE central_job_reports SET verified_at=?,nas_path=? WHERE job_id=?',
                    (_clock(),rel,str(b['job_id'])))
        con.execute("UPDATE central_jobs SET status='VERIFIED',updated_at=? WHERE job_id=?",(_clock(),str(b['job_id'])))
    return {'job_id':str(b['job_id']),'status':'VERIFIED','sha256':h.hexdigest()}

def route(handler, method, path, query):
    if path not in ('/api/admin/jobs','/api/admin/jobs/reconcile','/api/admin/jobs/verify','/api/admin/source-holds/release',
                    '/api/admin/collectors/network','/api/admin/collectors/resume',
                    '/api/collector/jobs/claim','/api/collector/jobs/ack','/api/collector/jobs/court-failure',
                    '/api/collector/jobs/report','/api/collector/jobs/rate-limit',
                    '/api/collector/jobs/worker-error','/api/collector/jobs/health','/api/collector/jobs/source-block'):
        return False
    if path.startswith('/api/admin/'):
        if not handler._admin():
            handler._json(403,{'ok':False,'error':'admin auth required'})
            return True
    else:
        body = handler._body() if method == 'POST' else {}
        name = str(body.get('name') or '')
        with handler.db_module() as con:
            row = handler._collector_ok(con,name)
            if (not row or not row['token_hash'] or
                not handler.headers.get('X-Collector-Token')):
                handler._json(403,{'ok':False,'error':'per-device collector token required'})
                return True
    try:
        if path == '/api/admin/jobs' and method == 'GET':
            with handler.db_module() as con:
                rows = con.execute('SELECT * FROM central_jobs ORDER BY created_at DESC,job_id DESC LIMIT 150').fetchall()
                networks = con.execute("""SELECT n.name,n.network_group,n.updated_at,
                  COALESCE(l.consecutive_429,0) consecutive_429,COALESCE(l.cooldown_until,0) cooldown_until,
                  COALESCE(l.last_429_at,0) last_429_at
                  FROM collector_networks n LEFT JOIN collector_network_limits l
                  ON l.network_group=n.network_group ORDER BY n.name""").fetchall()
                paused = con.execute('SELECT p.name,p.paused_at,p.error_code,p.detail,p.good_health_count,c.last_seen '
                                     'FROM collector_pauses p LEFT JOIN collectors c ON c.name=p.name '
                                     'ORDER BY p.paused_at DESC').fetchall()
                holds = con.execute('SELECT source_id,held_at,held_by,error_code,detail FROM source_holds ORDER BY held_at DESC').fetchall()
            out = {'ok':True,'jobs':[_job(r) for r in rows],
                   'collector_networks':[dict(r) for r in networks],
                   'paused_collectors':[dict(r) for r in paused],
                   'source_holds':[dict(r) for r in holds]}
        elif path == '/api/admin/jobs' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,'job':enqueue(con,handler._body())}
        elif path == '/api/admin/jobs/reconcile' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**reconcile(con,handler._body())}
        elif path == '/api/admin/jobs/verify' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**verify(con,handler._body())}
        elif path == '/api/admin/collectors/network' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**set_network_group(con,handler._body())}
        elif path == '/api/admin/collectors/resume' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**resume_collector(con,str(handler._body().get('name') or '').strip())}
        elif path == '/api/admin/source-holds/release' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**release_source(con,str(handler._body().get('source_id') or '').strip())}
        elif path == '/api/collector/jobs/court-failure' and method=='POST':
            import dispatch_policy as policy
            with handler.db_module() as con:
                if row['type']!='control' or not re.fullmatch(r'[a-zA-Z0-9._:-]{8,120}',str(body.get('event_id') or '')):raise ValueError('event')
                policy.failure(con,name,body)
                out={'ok':True}
        elif path == '/api/collector/jobs/claim' and method == 'POST':
            with handler.db_module() as con:
                import dispatch_policy as policy
                permit=policy.policy(con,name)
                con.commit()
                if row['type']!='control' or not permit['enabled'] or name==policy.LG:
                    handler._json(200,{'ok':True,'job':None,'reason':'NO_COURT_PERMIT'})
                    return True
                paused=con.execute('SELECT error_code,paused_at FROM collector_pauses WHERE name=?',(name,)).fetchone()
                work_class=str(body.get('work_class') or 'COURT_AUCTION').upper()
                job=None
                if paused and work_class=='COURT_AUCTION':
                    out={'ok':True,'job':None,'reason':'AUCTION_WORK_PAUSED',
                         'preferred_work_class':'OTHER_INFO','error_code':paused['error_code'],
                         'paused_at':paused['paused_at']}
                else:
                    case_only=body.get('case_status_v1_only') is True
                    if case_only and row['type'] != 'control':
                        raise PermissionError('control only')
                    job=claim(con,name,work_class,case_only)
                    out={'ok':True,'job':job,'work_class':work_class}
                if job is None and not (paused and work_class=='COURT_AUCTION'):
                    group=_network_group(con,name)
                    state=_cooldown(con,group)
                    if work_class=='COURT_AUCTION' and state['cooldown_until']>_clock():
                        out.update({'reason':'NETWORK_429_COOLDOWN','network_group':group,
                                    'retry_after_seconds':state['cooldown_until']-_clock()})
                    else:
                        busy=con.execute("""SELECT 1 FROM central_jobs j
                          LEFT JOIN collector_networks n ON n.name=j.assignee
                          WHERE j.status IN ('LEASED','ACKED') AND j.lease_until>? AND j.assignee<>?
                          AND COALESCE(n.network_group,'UNASSIGNED:'||j.assignee)=? LIMIT 1""",
                          (_clock(),name,group)).fetchone()
                        if busy:
                            out.update({'reason':'PUBLIC_IP_GROUP_BUSY','network_group':group,
                                        'retry_after_seconds':30})
        elif path == '/api/collector/jobs/ack' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**ack(con,name,body)}
        elif path == '/api/collector/jobs/report' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**report(con,name,body)}
        elif path == '/api/collector/jobs/rate-limit' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**rate_limit_429(con,name,body)}
        elif path == '/api/collector/jobs/worker-error' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**worker_error(con,name,body)}
        elif path == '/api/collector/jobs/health' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**report_health(con,name,body)}
        elif path == '/api/collector/jobs/source-block' and method == 'POST':
            with handler.db_module() as con:
                out = {'ok':True,**hold_source(con,name,body)}
        else:
            handler._json(405,{'ok':False,'error':'method not allowed'})
            return True
        handler._json(200,out)
    except (PermissionError,FileExistsError) as exc:
        handler._json(409,{'ok':False,'error':str(exc)})
    except (ValueError,KeyError,TypeError,OSError,sqlite3.IntegrityError) as exc:
        handler._json(400,{'ok':False,'error':str(exc)[:160]})
    return True

