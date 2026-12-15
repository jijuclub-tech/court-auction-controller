"""Controller-owned live BIDGUARD sale-results store and schedule status API."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

CASE = re.compile(r"^\\d{4}타경\\d+$")
MAX_ROWS = 10000
KST = ZoneInfo("Asia/Seoul")
TERMINAL = re.compile(r"유찰|변경|연기|취하|취소|정지|최고가매각|낙찰|매각")


def init(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS sale_results (
      row_key TEXT PRIMARY KEY,
      court TEXT NOT NULL,
      case_no TEXT NOT NULL,
      item_no INTEGER NOT NULL,
      sale_date TEXT NOT NULL,
      result TEXT NOT NULL,
      sale_price_won INTEGER,
      payload TEXT NOT NULL,
      payload_sha256 TEXT NOT NULL,
      collector TEXT NOT NULL,
      received_at TEXT NOT NULL,
      UNIQUE(court,case_no,item_no,sale_date)
    );
    CREATE INDEX IF NOT EXISTS sale_results_date_idx ON sale_results(sale_date DESC,received_at DESC);
    """)


def _date(value):
    value = str(value or "").strip()
    try:
        return date.fromisoformat(value).isoformat() if re.fullmatch(r"\\d{4}-\\d{2}-\\d{2}", value) else ""
    except ValueError:
        return ""


def _short(value, limit):
    return re.sub(r"[\\x00-\\x1f]+", " ", str(value or "")).strip()[:limit]


def _integer(value, maximum=10**15):
    if value is None or str(value).strip() == "":
        return None
    try:
        number = int(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return number if 0 <= number <= maximum else None


def _https_url(value):
    from urllib.parse import urlparse
    value = str(value or "").strip()
    parsed = urlparse(value)
    return value[:500] if parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password else ""


def _normalize(raw):
    if not isinstance(raw, dict):
        return None
    court = _short(raw.get("court"), 90)
    case_no = re.sub(r"\\s+", "", _short(raw.get("case_no") or raw.get("caseNumber"), 40))
    sale_date = _date(raw.get("sale_date") or raw.get("saleDate"))
    item_no = _integer(raw.get("item_no") if raw.get("item_no") is not None else raw.get("itemNumber"), 100000)
    result = _short(raw.get("result"), 60)
    if not court or not CASE.fullmatch(case_no) or not sale_date or not item_no or item_no < 1 or not result:
        return None
    safe = {
        "court": court, "case_no": case_no, "item_no": item_no, "sale_date": sale_date,
        "result": result,
        "dept": _short(raw.get("dept"), 80),
        "usage": _short(raw.get("usage"), 90),
        "address": _short(raw.get("address"), 250),
        "appraisal_won": _integer(raw.get("appraisal_won")),
        "min_price_won": _integer(raw.get("min_price_won")),
        "sale_price_won": _integer(raw.get("sale_price_won")),
        "fail_count": _integer(raw.get("fail_count"), 10000),
        "bidders": _integer(raw.get("bidders"), 100000),
        "source_url": _https_url(raw.get("source_url") or raw.get("sourceUrl")),
        "last_saved": _short(raw.get("last_saved"), 40),
    }
    safe["expected_result_date"] = (date.fromisoformat(sale_date) + timedelta(days=1)).isoformat()
    key = "|".join((court, case_no, str(item_no), sale_date))
    return key, safe


def _bearer(handler):
    offered = handler.headers.get("Authorization", "")
    token = os.environ.get("CONTROLLER_SALE_RESULTS_READ_TOKEN", "")
    return len(token) >= 24 and offered.startswith("Bearer ") and hmac.compare_digest(offered[7:], token)


def _https_or_local(handler):
    try:
        import ipaddress
        loopback = ipaddress.ip_address(handler.client_address[0]).is_loopback
    except (ValueError, IndexError):
        loopback = False
    direct_local = loopback and not handler.headers.get("X-Forwarded-For") and not handler.headers.get("Forwarded")
    trusted_proxy = (os.environ.get("CONTROLLER_TRUSTED_HTTPS_PROXY") == "1" and loopback
                     and handler.headers.get("X-Forwarded-Proto", "").lower() == "https")
    return isinstance(handler.connection, __import__("ssl").SSLSocket) or direct_local or trusted_proxy


def _save(handler, body):
    name = str(body.get("name") or "").strip()
    rows = body.get("rows")
    if body.get("schema") != "bidguard.sale-results.v1" or not isinstance(rows, list) or len(rows) > MAX_ROWS:
        return handler._json(400, {"ok": False, "error": "invalid sale-results snapshot"})
    normalized = [item for item in (_normalize(row) for row in rows) if item]
    if rows and not normalized:
        return handler._json(422, {"ok": False, "error": "no valid sale-result rows"})
    received = datetime.now(KST).isoformat(timespec="seconds")
    with handler.db_module() as con:
        collector = handler._collector_ok(con, name)
        if collector is None:
            return handler._json(403, {"ok": False, "error": "approved collector name and token required"})
        for key, row in normalized:
            payload = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            con.execute("""INSERT INTO sale_results
                (row_key,court,case_no,item_no,sale_date,result,sale_price_won,payload,payload_sha256,collector,received_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(row_key) DO UPDATE SET
                  result=excluded.result,sale_price_won=excluded.sale_price_won,payload=excluded.payload,
                  payload_sha256=excluded.payload_sha256,collector=excluded.collector,received_at=excluded.received_at
                WHERE sale_results.payload_sha256<>excluded.payload_sha256""",
                (key,row["court"],row["case_no"],row["item_no"],row["sale_date"],row["result"],
                 row["sale_price_won"],payload,digest,name,received))
        handler.headers.get("X-Collector-Name", name)
        return handler._json(200, {"ok": True, "accepted": len(normalized), "received_at": received})


def _feed(handler):
    if not _https_or_local(handler):
        return handler._json(403, {"ok": False, "error": "HTTPS required"})
    if not _bearer(handler):
        return handler._json(403, {"ok": False, "error": "read token required"})
    with handler.db_module() as con:
        rows = con.execute("SELECT payload FROM sale_results ORDER BY sale_date DESC,court,case_no,item_no").fetchall()
        published = con.execute("SELECT MAX(received_at) AS at FROM sale_results").fetchone()["at"] or ""
    return handler._json(200, {"schema":"bidguard.sale-results.v1","publishedAt":published,
                               "rows":[json.loads(row["payload"]) for row in rows]})


def _admin(handler):
    today = datetime.now(KST).date().isoformat()
    with handler.db_module() as con:
        rows = con.execute("SELECT court,case_no,item_no,sale_date,result,sale_price_won,received_at FROM sale_results ORDER BY sale_date DESC LIMIT 10000").fetchall()
    waiting, due_today, overdue = [], [], []
    for row in rows:
        due = (date.fromisoformat(row["sale_date"]) + timedelta(days=1)).isoformat()
        has_terminal = bool(TERMINAL.search(row["result"] or ""))
        has_price = row["sale_price_won"] is not None and row["sale_price_won"] > 0
        completed = has_terminal and (has_price if re.search(r"매각|낙찰|최고가매각", row["result"] or "") else True)
        if completed:
            continue
        item = {"court":row["court"],"case_no":row["case_no"],"item_no":row["item_no"],
                "sale_date":row["sale_date"],"expected_result_date":due,"result":row["result"],
                "received_at":row["received_at"]}
        if due < today: overdue.append(item)
        elif due == today: due_today.append(item)
        else: waiting.append(item)
    return handler._json(200, {"ok":True,"today_kst":today,"total":len(rows),
        "waiting":len(waiting),"due_today":len(due_today),"overdue":len(overdue),
        "last_received_at":max((r["received_at"] for r in rows),default=""),
        "overdue_items":overdue[:100],"due_today_items":due_today[:100],"upcoming_items":waiting[:100]})


def route(handler, method, path, query):
    if path == "/api/collector/sale-results":
        if method != "POST":
            return handler._json(405, {"ok":False,"error":"POST required"})
        return _save(handler, handler._body())
    if path == "/api/v1/public/sale-results":
        if method != "GET":
            return handler._json(405, {"ok":False,"error":"GET required"})
        return _feed(handler)
    if path == "/api/admin/sale-results":
        if method != "GET":
            return handler._json(405, {"ok":False,"error":"GET required"})
        if not handler._admin():
            return handler._json(403, {"ok":False,"error":"admin token required"})
        return _admin(handler)
    return False
