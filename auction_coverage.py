"""Date-based auction schedule coverage and provider-receipt ledger.

This module stores metadata and evidence only. Original files stay in approved
storage; an incomplete scan is never treated as an empty auction day.
"""
import hashlib
import json
import re
import sqlite3
import server_sync
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo

OFFICIAL_SOURCE = "court_official"
PROVIDERS = {"jiji_auction", "auctionone", "doin", "myauction", "yoittang"}
DOC_TYPES = {"appraisal", "registry", "sale_spec", "case_basic", "photo"}


def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS auction_schedule_runs (
      collector TEXT NOT NULL, run_id TEXT NOT NULL, source_id TEXT NOT NULL,
      court_code TEXT NOT NULL, sale_date TEXT NOT NULL, started_at TEXT NOT NULL,
      finished_at TEXT NOT NULL, page_count INTEGER NOT NULL, completed_pages INTEGER NOT NULL,
      expected_count INTEGER NOT NULL, unique_count INTEGER NOT NULL, duplicate_count INTEGER NOT NULL, conflict_count INTEGER NOT NULL,
      status TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
      PRIMARY KEY(collector,run_id));
    CREATE INDEX IF NOT EXISTS auction_runs_date_idx
      ON auction_schedule_runs(sale_date,court_code,finished_at DESC);
    CREATE TABLE IF NOT EXISTS auction_schedule_items (
      auction_key TEXT PRIMARY KEY, court_code TEXT NOT NULL, case_no TEXT NOT NULL,
      item_no TEXT NOT NULL, sale_date TEXT NOT NULL, round_no TEXT NOT NULL DEFAULT '',
      title TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
      appraisal_price TEXT NOT NULL DEFAULT '', min_price TEXT NOT NULL DEFAULT '',
      court_status TEXT NOT NULL DEFAULT '', presence TEXT NOT NULL DEFAULT 'SCHEDULED',
      first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
      last_seen_run_id TEXT NOT NULL, last_complete_run_id TEXT NOT NULL DEFAULT '');
    CREATE INDEX IF NOT EXISTS auction_items_date_idx
      ON auction_schedule_items(sale_date,court_code,presence);
    CREATE TABLE IF NOT EXISTS auction_schedule_observations (
      collector TEXT NOT NULL, run_id TEXT NOT NULL, auction_key TEXT NOT NULL,
      row_sha256 TEXT NOT NULL, PRIMARY KEY(collector,run_id,auction_key));
    CREATE TABLE IF NOT EXISTS auction_schedule_conflicts (
      collector TEXT NOT NULL, run_id TEXT NOT NULL, auction_key TEXT NOT NULL,
      conflicting_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL, recorded_at TEXT NOT NULL,
      PRIMARY KEY(collector,run_id,auction_key,conflicting_sha256));
    CREATE TABLE IF NOT EXISTS auction_document_receipts (
      collector TEXT NOT NULL, event_id TEXT NOT NULL, source_id TEXT NOT NULL,
      auction_key TEXT NOT NULL, court_code TEXT NOT NULL, case_no TEXT NOT NULL,
      item_no TEXT NOT NULL, sale_date TEXT NOT NULL, doc_type TEXT NOT NULL,
      result TEXT NOT NULL, sha256 TEXT NOT NULL DEFAULT '', size_bytes INTEGER,
      duplicate_of TEXT NOT NULL DEFAULT '', observed_at TEXT NOT NULL,
      PRIMARY KEY(collector,event_id));
    CREATE INDEX IF NOT EXISTS auction_receipts_key_idx
      ON auction_document_receipts(auction_key,doc_type,result);
    """)
    receipt_columns={r["name"] for r in con.execute("PRAGMA table_info(auction_document_receipts)")}
    if "conflict_with" not in receipt_columns:
        con.execute("ALTER TABLE auction_document_receipts ADD COLUMN conflict_with TEXT NOT NULL DEFAULT ''")


def _text(value, limit=160):
    return " ".join(str(value or "").split())[:limit]


def _sale_date(value):
    value = str(value or "")
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError("sale_date must use YYYY-MM-DD")
    return value

def _key_text(value, field, limit):
    value=" ".join(str(value or "").split())
    if not value or len(value)>limit:
        raise ValueError(field+" required and must be at most "+str(limit)+" characters")
    return value


def _auction_key(court, case_no, item_no, sale_date, round_no):
    normalized = [court, case_no, item_no, sale_date, round_no]
    return hashlib.sha256(json.dumps(normalized, ensure_ascii=False,
                                      separators=(",", ":")).encode()).hexdigest()


def _item(row, court, sale_date):
    if not isinstance(row, dict):
        raise ValueError("schedule item must be an object")
    court_code = _key_text(row.get("court_code") or court,"court_code",80)
    case_no = _key_text(row.get("case_no"),"case_no",90)
    item_no = _key_text(row.get("item_no"),"item_no",30)
    round_no = " ".join(str(row.get("round_no") or "").split())
    if len(round_no)>20:
        raise ValueError("round_no too long")
    return {
        "court_code": court_code, "case_no": case_no, "item_no": item_no,
        "sale_date": sale_date, "round_no": round_no,
        "title": _text(row.get("title"), 240), "address": _text(row.get("address"), 300),
        "appraisal_price": _text(row.get("appraisal_price"), 40),
        "min_price": _text(row.get("min_price"), 40),
        "court_status": _text(row.get("court_status"), 60),
    }


def ingest_schedule(handler, body):
    name = _text(body.get("name"), 60)
    run_id = str(body.get("run_id") or "").strip()
    court = _text(body.get("court_code"), 80)
    sale_date = _sale_date(body.get("sale_date"))
    if body.get("source_id") != OFFICIAL_SOURCE:
        raise ValueError("schedule baseline must come from court_official")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,120}", run_id):
        raise ValueError("stable run_id required")
    page_count = body.get("page_count")
    completed_pages = body.get("completed_pages")
    expected = body.get("expected_count")
    rows = body.get("items")
    if (type(page_count) is not int or page_count < 1 or
        type(completed_pages) is not int or not 0 <= completed_pages <= page_count or
        type(expected) is not int or expected < 0 or not isinstance(rows, list) or len(rows) > 5000):
        raise ValueError("invalid page/count/items fields")
    parsed = [_item(row, court, sale_date) for row in rows]
    by_key = {}
    duplicate_rows = 0
    conflict_rows = 0
    conflicts = []
    row_hashes = {}
    for row in parsed:
        key = _auction_key(row["court_code"], row["case_no"], row["item_no"], sale_date, row["round_no"])
        canon = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        rh = hashlib.sha256(canon.encode()).hexdigest()
        if key in by_key:
            if row_hashes[key] == rh:
                duplicate_rows += 1
            else:
                conflict_rows += 1
                conflicts.append({"auction_key":key,"sha256":rh,"row":row})
            continue
        by_key[key] = row
        row_hashes[key] = rh
    digest_payload = {"court_code":court,"sale_date":sale_date,"page_count":page_count,
                      "completed_pages":completed_pages,"expected_count":expected,
                      "items":[[k,row_hashes[k]] for k in sorted(row_hashes)],
                      "conflicts":[[x["auction_key"],x["sha256"]] for x in conflicts]}
    payload_hash = hashlib.sha256(json.dumps(digest_payload, sort_keys=True,
                                               separators=(",", ":")).encode()).hexdigest()
    complete = completed_pages == page_count and len(by_key) == expected and conflict_rows == 0
    status = "CONFLICT" if conflict_rows else ("COMPLETE" if complete else "PARTIAL")
    with handler.db_module() as con:
        if handler._collector_ok(con, name) is None:
            return handler._json(403, {"ok":False,"error":"approved collector token required"})
        con.execute("BEGIN IMMEDIATE")
        old = con.execute("SELECT payload_sha256 FROM auction_schedule_runs WHERE collector=? AND run_id=?",
                          (name,run_id)).fetchone()
        if old:
            if old["payload_sha256"] != payload_hash:
                con.rollback()
                return handler._json(409, {"ok":False,"error":"run_id reused with different content"})
            con.commit()
            return handler._json(200, {"ok":True,"status":"DUPLICATE_DELIVERY","run_id":run_id})
        at = datetime.utcnow().replace(microsecond=0).isoformat()+"Z"
        con.execute("""INSERT INTO auction_schedule_runs
          (collector,run_id,source_id,court_code,sale_date,started_at,finished_at,page_count,completed_pages,
           expected_count,unique_count,duplicate_count,conflict_count,status,payload_sha256)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (name,run_id,OFFICIAL_SOURCE,court,sale_date,_text(body.get("started_at"),40) or at,at,
           page_count,completed_pages,expected,len(by_key),duplicate_rows,conflict_rows,status,payload_hash))
        if complete:
            con.execute("""UPDATE auction_schedule_items SET presence='NOT_SEEN_IN_LATEST_COMPLETE_SCAN'
              WHERE court_code=? AND sale_date=?""",(court,sale_date))
        for key,row in by_key.items():
            con.execute("""INSERT INTO auction_schedule_items
              (auction_key,court_code,case_no,item_no,sale_date,round_no,title,address,appraisal_price,min_price,
               court_status,presence,first_seen_at,last_seen_at,last_seen_run_id,last_complete_run_id)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,'SCHEDULED',?,?,?,?)
              ON CONFLICT(auction_key) DO UPDATE SET title=excluded.title,address=excluded.address,
               appraisal_price=excluded.appraisal_price,min_price=excluded.min_price,
               court_status=excluded.court_status,presence='SCHEDULED',last_seen_at=excluded.last_seen_at,
               last_seen_run_id=excluded.last_seen_run_id,
               last_complete_run_id=CASE WHEN ? THEN excluded.last_complete_run_id
                                         ELSE auction_schedule_items.last_complete_run_id END""",
              (key,row["court_code"],row["case_no"],row["item_no"],sale_date,row["round_no"],row["title"],
               row["address"],row["appraisal_price"],row["min_price"],row["court_status"],at,at,run_id,
               run_id if complete else "",1 if complete else 0))
            con.execute("INSERT INTO auction_schedule_observations VALUES(?,?,?,?)",
                        (name,run_id,key,row_hashes[key]))
            server_sync.enqueue(con,"auction_schedule_item",key,{
                "source_id":OFFICIAL_SOURCE,"court_code":row["court_code"],
                "case_number":row["case_no"],"item_number":row["item_no"],
                "item_number_explicit":True,"sale_date":sale_date,
                "appraisal_price":row["appraisal_price"],"min_price":row["min_price"],
                "status_display":row["court_status"],"status_confirmed":bool(row["court_status"]),
                "observed_at":at,"run_id":run_id,"scan_status":status,
                "expected_count":expected,"page_count":page_count,"completed_pages":completed_pages
            })
        for conflict in conflicts:
            con.execute("INSERT INTO auction_schedule_conflicts VALUES(?,?,?,?,?,?)",
                        (name,run_id,conflict["auction_key"],conflict["sha256"],
                         json.dumps(conflict["row"],ensure_ascii=False,sort_keys=True),at))
        con.commit()
    return handler._json(200, {"ok":True,"run_id":run_id,"status":status,
                               "expected_count":expected,"received_unique":len(by_key),
                               "missing_count":max(0,expected-len(by_key)),
                               "duplicate_rows":duplicate_rows,"conflict_rows":conflict_rows})


def ingest_receipt(handler, body):
    name = _text(body.get("name"), 60)
    event_id = str(body.get("event_id") or "").strip()
    source = str(body.get("source_id") or "").strip()
    doc_type = str(body.get("doc_type") or "").strip()
    court = _key_text(body.get("court_code"),"court_code",80) if body.get("court_code") else ""
    case_no = _key_text(body.get("case_no"),"case_no",90)
    item_no = _key_text(body.get("item_no"),"item_no",30)
    sale_date = _sale_date(body.get("sale_date"))
    result = str(body.get("result") or "").strip().lower()
    sha = str(body.get("sha256") or "").lower()
    size = body.get("size_bytes")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,120}",event_id):
        raise ValueError("stable event_id required")
    if source not in PROVIDERS and source != OFFICIAL_SOURCE:
        raise ValueError("unknown source_id")
    if doc_type not in DOC_TYPES:
        raise ValueError("unsupported doc_type")
    if not court or not case_no or not item_no:
        raise ValueError("court_code, case_no and explicit item_no are required")
    if result not in ("success","missing","failed","duplicate"):
        raise ValueError("unsupported result")
    if result == "success" and (not re.fullmatch(r"[a-f0-9]{64}",sha) or type(size) is not int or size <= 0):
        raise ValueError("successful receipt requires sha256 and positive size_bytes")
    key = _auction_key(court,case_no,item_no,sale_date,_text(body.get("round_no"),20))
    with handler.db_module() as con:
        if handler._collector_ok(con,name) is None:
            return handler._json(403,{"ok":False,"error":"approved collector token required"})
        con.execute("BEGIN IMMEDIATE")
        old=con.execute("SELECT source_id,auction_key,doc_type,sha256,result FROM auction_document_receipts WHERE collector=? AND event_id=?",
                        (name,event_id)).fetchone()
        if old:
            same=(old["source_id"],old["auction_key"],old["doc_type"],old["sha256"],old["result"])==(source,key,doc_type,sha,result)
            if not same:
                con.rollback()
                return handler._json(409,{"ok":False,"error":"event_id reused with different content"})
            con.commit()
            return handler._json(200,{"ok":True,"status":"DUPLICATE_DELIVERY","event_id":event_id})
        duplicate_of=""
        conflict_with=""
        if result=="success":
            duplicate=con.execute("""SELECT source_id,event_id FROM auction_document_receipts
              WHERE auction_key=? AND doc_type=? AND sha256=? AND result='success' LIMIT 1""",
              (key,doc_type,sha)).fetchone()
            prior=con.execute("""SELECT source_id,event_id,sha256 FROM auction_document_receipts
              WHERE auction_key=? AND doc_type=? AND result='success' ORDER BY observed_at LIMIT 1""",
              (key,doc_type)).fetchone()
            if duplicate:
                result="duplicate"
                duplicate_of=duplicate["source_id"]+":"+duplicate["event_id"]
            elif prior:
                result="conflict"
                conflict_with=prior["source_id"]+":"+prior["event_id"]
        at=datetime.utcnow().replace(microsecond=0).isoformat()+"Z"
        con.execute("""INSERT INTO auction_document_receipts
          (collector,event_id,source_id,auction_key,court_code,case_no,item_no,sale_date,doc_type,result,
           sha256,size_bytes,duplicate_of,conflict_with,observed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (name,event_id,source,key,court,case_no,item_no,sale_date,doc_type,result,sha or "",size,
           duplicate_of,conflict_with,at))
        server_sync.enqueue(con,"auction_document_receipt",key,{
            "source_id":source,"event_id":event_id,"court_code":court,
            "case_number":case_no,"item_number":item_no,"sale_date":sale_date,
            "doc_type":doc_type,"result":result,"sha256":sha or "",
            "size_bytes":size,"duplicate_of":duplicate_of,
            "conflict_with":conflict_with,"observed_at":at
        })
        con.commit()
    return handler._json(200,{"ok":True,"status":result.upper(),"auction_key":key,
                              "duplicate_of":duplicate_of or None,"conflict_with":conflict_with or None})


def need_document(handler, query):
    name=_text(query.get("name"),60)
    court=_key_text(query.get("court_code"),"court_code",80)
    case_no=_key_text(query.get("case_no"),"case_no",90)
    item_no=_key_text(query.get("item_no"),"item_no",30)
    sale_date=_sale_date(query.get("sale_date"))
    round_no=" ".join(str(query.get("round_no") or "").split())
    key=_auction_key(court,case_no,item_no,sale_date,round_no)
    with handler.db_module() as con:
        if handler._collector_ok(con,name) is None:
            return handler._json(403,{"ok":False,"error":"approved collector token required"})
        docs=[dict(r) for r in con.execute("""SELECT source_id,doc_type,result,sha256,duplicate_of,conflict_with
            FROM auction_document_receipts WHERE auction_key=? ORDER BY observed_at DESC""",(key,)).fetchall()]
        schedule=con.execute("SELECT presence,court_status FROM auction_schedule_items WHERE auction_key=?",(key,)).fetchone()
    received={d["doc_type"] for d in docs if d["result"]=="success"}
    next_doc="appraisal" if "appraisal" not in received else ("registry" if "registry" not in received else "")
    return handler._json(200,{"ok":True,"auction_key":key,
        "schedule_status":schedule["presence"] if schedule else "NOT_IN_OFFICIAL_SCHEDULE",
        "court_status":schedule["court_status"] if schedule else "",
        "received_documents":sorted(received),"next_document":next_doc,
        "already_received":not bool(next_doc),"receipts":docs[:30]})


def coverage(handler, query):
    today=datetime.now(ZoneInfo("Asia/Seoul")).date()
    start=query.get("start") or today.isoformat()
    end=query.get("end") or (today+timedelta(days=14)).isoformat()
    start=_sale_date(start); end=_sale_date(end)
    if end < start or (date.fromisoformat(end)-date.fromisoformat(start)).days > 90:
        raise ValueError("date range must be 0..90 days")
    with handler.db_module() as con:
        runs=con.execute("""SELECT * FROM auction_schedule_runs WHERE sale_date BETWEEN ? AND ?
          ORDER BY sale_date,court_code,finished_at DESC,run_id DESC""",(start,end)).fetchall()
        latest={}
        for run in runs:
            latest.setdefault((run["sale_date"],run["court_code"]),run)
        items=con.execute("""SELECT * FROM auction_schedule_items WHERE sale_date BETWEEN ? AND ?
          ORDER BY sale_date,court_code,case_no,item_no""",(start,end)).fetchall()
        docs=con.execute("""SELECT * FROM auction_document_receipts WHERE sale_date BETWEEN ? AND ?
          ORDER BY observed_at DESC""",(start,end)).fetchall()
    doc_map={}
    for d in docs:
        doc_map.setdefault(d["auction_key"],[]).append(dict(d))
    summary=[]
    for (sale,court),run in latest.items():
        court_items=[x for x in items if x["sale_date"]==sale and x["court_code"]==court]
        scheduled=[x for x in court_items if x["presence"]=="SCHEDULED"]
        missing_appraisal=sum(not any(d["doc_type"]=="appraisal" and d["result"]=="success" for d in doc_map.get(x["auction_key"],[])) for x in scheduled)
        missing_registry=sum(not any(d["doc_type"]=="registry" and d["result"]=="success" for d in doc_map.get(x["auction_key"],[])) for x in scheduled)
        providers={}
        duplicate_count=0
        conflict_count=0
        for x in scheduled:
            for d in doc_map.get(x["auction_key"],[]):
                providers[d["source_id"]]=providers.get(d["source_id"],0)+1
                duplicate_count+=1 if d["result"]=="duplicate" else 0
                conflict_count+=1 if d["result"]=="conflict" else 0
        observed=run["unique_count"]
        summary.append({"sale_date":sale,"court_code":court,"collector":run["collector"],
          "latest_run_id":run["run_id"],"schedule_status":run["status"],"expected_count":run["expected_count"],
          "received_count":observed,"missing_from_scan":max(0,run["expected_count"]-observed),
          "not_seen_after_complete_scan":sum(x["presence"]!="SCHEDULED" for x in court_items),
          "missing_appraisal":missing_appraisal,"missing_registry":missing_registry,
          "duplicate_receipts":duplicate_count,"conflict_receipts":conflict_count,
          "provider_counts":providers,"last_scan_at":run["finished_at"]})
    scheduled_keys={x["auction_key"] for x in items}
    item_rows=[]
    for x in items[:5000]:
        if x["presence"]!="SCHEDULED":
            continue
        received=doc_map.get(x["auction_key"],[])
        has_appraisal=any(d["doc_type"]=="appraisal" and d["result"]=="success" for d in received)
        has_registry=any(d["doc_type"]=="registry" and d["result"]=="success" for d in received)
        next_doc="appraisal" if not has_appraisal else ("registry" if not has_registry else "")
        item_rows.append({"auction_key":x["auction_key"],"court_code":x["court_code"],
          "case_no":x["case_no"],"item_no":x["item_no"],"sale_date":x["sale_date"],
          "title":x["title"],"address":x["address"],"court_status":x["court_status"],
          "presence":x["presence"],"appraisal_received":has_appraisal,"registry_received":has_registry,
          "next_document":next_doc,"receipts":[{"source_id":d["source_id"],"doc_type":d["doc_type"],
          "result":d["result"],"sha256":d["sha256"],"duplicate_of":d["duplicate_of"],
          "conflict_with":d["conflict_with"]} for d in received[:12]]})
    return handler._json(200,{"ok":True,"range":{"start":start,"end":end},
                             "summary":summary,"items":item_rows,
                             "unmatched_receipts":[{"court_code":d["court_code"],"case_no":d["case_no"],
                             "item_no":d["item_no"],"sale_date":d["sale_date"],"source_id":d["source_id"],
                             "doc_type":d["doc_type"],"result":d["result"]} for d in docs
                             if d["auction_key"] not in scheduled_keys][:300]})


def route(handler, method, path, query):
    if path not in ("/api/collector/auction/schedule","/api/collector/auction/receipt",
                    "/api/collector/auction/need","/api/admin/auction/coverage"):
        return False
    try:
        if path == "/api/collector/auction/need":
            if method!="GET":
                handler._json(405,{"ok":False,"error":"method not allowed"})
            else:
                try:
                    need_document(handler,query)
                except (ValueError,TypeError,sqlite3.Error) as exc:
                    handler._json(400,{"ok":False,"error":str(exc)[:160]})
            return True
        if path.startswith("/api/admin/"):
            if method!="GET":
                handler._json(405,{"ok":False,"error":"method not allowed"})
            elif not handler._admin():
                handler._json(403,{"ok":False,"error":"admin auth required"})
            else:
                try:
                    coverage(handler,query)
                except (ValueError,TypeError,sqlite3.Error) as exc:
                    handler._json(400,{"ok":False,"error":str(exc)[:160]})
            return True
        if method!="POST":
            handler._json(405,{"ok":False,"error":"method not allowed"})
            return True
        body=handler._body()
        try:
            if path.endswith("/schedule"):
                ingest_schedule(handler,body)
            else:
                ingest_receipt(handler,body)
        except (ValueError,TypeError,sqlite3.Error) as exc:
            handler._json(400,{"ok":False,"error":str(exc)[:160]})
        return True
    except Exception as exc:
        handler._json(500,{"ok":False,"error":type(exc).__name__})
        return True
