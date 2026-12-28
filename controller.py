#!/usr/bin/env python3
"""법원경매 관제기 (court-auction-controller) S-0.1.0-CONTROL

Python 3 standard library only (no packages to install). Runs on the Ubuntu
controller server:

    CONTROLLER_ADMIN_TOKEN=... python3 controller.py --host 0.0.0.0 --port 8770

What it does
  - Collectors (수집기) connect, get instructions, report results
    (same addresses the existing standalone collector already calls).
  - Between collection steps collectors send a heartbeat and ask for updates:
    site menu (자주가는 사이트 / 기타 사이트), fixed routes, AI ladder settings,
    approved program packages.
  - AI ladder rung 3 (관제기): POST /api/ladder/ask. The controller answers with
    its own AI when one is configured, otherwise the request waits for Grok's
    bot or the manager page; no answer -> the collector goes to rung 4.
  - Rung 4 (관리인, final): POST /api/escalations. Remote call (phone option)
    through NOTIFY_URL (BIDGUARD call channel); the manager answers on /admin:
    click on the screenshot, type ID/password/captcha text, skip, stop, retry.

Secrets: typed text from the manager is kept in memory only until the collector
fetches it; it is never written to the DB or logs. Tokens come from environment
variables. The manager page needs CONTROLLER_ADMIN_TOKEN.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import ssl
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

import learning
import performance
import site_map_ingest
import collector_dispatch
import pico_registry
import collector_mailbox
import dispatch_policy
import collector_control
import nas_transfer
import auction_coverage
import server_sync
import bot_operations
import grok_direct
import collector_key_wallet_T_v0_2 as device_keys

VERSION = "CONTROL-0.7.3-rc.2+GROK.PICO2.2"
DATA = Path(os.environ.get("CONTROLLER_DATA", "controller_data"))
DB_PATH = DATA / "controller.db"
SHOTS = DATA / "shots"
UPDATES = DATA / "updates"
ADMIN_TOKEN = os.environ.get("CONTROLLER_ADMIN_TOKEN", "")
BOT_TOKEN = os.environ.get("CONTROLLER_BOT_TOKEN", "")        # Grok bot: may answer rung-3 asks only
NOTIFY_URL = os.environ.get("NOTIFY_URL", "")                  # BIDGUARD call channel (phone)
PUBLIC_URL = os.environ.get("CONTROLLER_PUBLIC_URL", "")       # link put into phone notices
CONTROLLER_AI = os.environ.get("CONTROLLER_AI", "")            # e.g. gemini:gemini-2.5-pro
MAX_BODY = 6 * 1024 * 1024
MAX_PACKAGE = 300 * 1024 * 1024                                  # program package upload
CAP = 100                                                      # rows kept per topic (t451u)
SAFE_FILE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
SECURITY = ("captcha", "recaptcha", "puzzle", "조각그림", "로봇", "robot", "보안문자", "자동입력방지")
DECISIONS = {"action", "type", "skip", "stop", "retry", "human", "escalate"}

_secret_text: dict = {}       # escalation/ask id -> typed text (memory only)
_lock = threading.Lock()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS collectors (
  name TEXT PRIMARY KEY, type TEXT, status TEXT NOT NULL, token_hash TEXT NOT NULL DEFAULT '',
  first_seen TEXT, last_seen TEXT, last_state TEXT NOT NULL DEFAULT '{}', version TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS heartbeats (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, at TEXT NOT NULL, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS instructions (
  instruction_id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL,
  body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, at TEXT NOT NULL, instruction_id TEXT,
  case_no TEXT, task_type TEXT, success INTEGER, needs_human INTEGER, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS calls (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('ask','escalation')), name TEXT NOT NULL,
  level INTEGER NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL,
  goal TEXT NOT NULL, previous TEXT NOT NULL, input_mode TEXT NOT NULL, map_w INTEGER, map_h INTEGER,
  shot TEXT NOT NULL DEFAULT '', phone INTEGER NOT NULL DEFAULT 0,
  decision TEXT NOT NULL DEFAULT '', action TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  answered_by TEXT NOT NULL DEFAULT '', answered_at TEXT, fetched_at TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS programs (
  version TEXT PRIMARY KEY, file TEXT NOT NULL, sha256 TEXT NOT NULL, approved INTEGER NOT NULL,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, who TEXT NOT NULL, what TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS collector_events (
  name TEXT NOT NULL, event_id TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '', result TEXT NOT NULL DEFAULT '',
  file_name TEXT NOT NULL DEFAULT '', sha256 TEXT NOT NULL DEFAULT '', size_bytes INTEGER,
  court_id TEXT NOT NULL DEFAULT '', case_no TEXT NOT NULL DEFAULT '',
  error_code TEXT NOT NULL DEFAULT '', error_summary TEXT NOT NULL DEFAULT '',
  payload_sha256 TEXT NOT NULL, needs_grok INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(name,event_id));
CREATE INDEX IF NOT EXISTS collector_events_at_idx ON collector_events(at DESC);
"""

DEFAULT_POLICY = {"goal": "법원경매 자료를 천천히·꾸준히 수집", "collector_nodes": []}


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def init():
    DATA.mkdir(parents=True, exist_ok=True)
    SHOTS.mkdir(exist_ok=True)
    UPDATES.mkdir(exist_ok=True)
    with db() as con:
        con.executescript(SCHEMA)
        if con.execute("SELECT 1 FROM kv WHERE k='policy'").fetchone() is None:
            con.execute("INSERT INTO kv VALUES('policy',?)", (json.dumps(DEFAULT_POLICY, ensure_ascii=False),))
        if con.execute("SELECT 1 FROM kv WHERE k='rev'").fetchone() is None:
            con.execute("INSERT INTO kv VALUES('rev','0')")
    learning.bind(db, kv_get, kv_set, audit, now, DATA)
    with db() as con:
        learning.init(con)
        performance.init(con)
        site_map_ingest.init(con, DATA)
        collector_dispatch.init(con)
        collector_mailbox.init(con)
        dispatch_policy.init(con)
        collector_control.init(con)
        nas_transfer.init(con)
        server_sync.init(con)
        auction_coverage.init(con)
        device_keys.init_schema(con)
        pico_registry.init(con)
        bot_operations.init(con)
        grok_direct.init(con)


def kv_get(con, k, default=None):
    r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def kv_set(con, k, v):
    con.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v, ensure_ascii=False)))


def audit(con, who, what):
    con.execute("INSERT INTO audit(at,who,what) VALUES(?,?,?)", (now(), who, what[:400]))
    con.execute("DELETE FROM audit WHERE id NOT IN (SELECT id FROM audit ORDER BY id DESC LIMIT 1000)")


def cap(con):
    con.execute("DELETE FROM heartbeats WHERE id NOT IN (SELECT id FROM heartbeats ORDER BY id DESC LIMIT ?)", (CAP * 10,))
    con.execute("DELETE FROM reports WHERE id NOT IN (SELECT id FROM reports ORDER BY id DESC LIMIT ?)", (CAP * 50,))
    old = con.execute("SELECT id, shot FROM calls WHERE id NOT IN (SELECT id FROM calls ORDER BY created_at DESC LIMIT ?)",
                      (CAP,)).fetchall()
    for r in old:
        _drop_shot(r["shot"])
        con.execute("DELETE FROM calls WHERE id=?", (r["id"],))


def _drop_shot(name):
    if name and SAFE_FILE.match(name):
        try:
            (SHOTS / name).unlink()
        except OSError:
            pass


def th(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest() if token else ""


def is_security(text):
    t = (text or "").lower()
    return any(m in t for m in SECURITY)


def notify(payload):
    """BIDGUARD call channel (same channel as member verification, per manager)."""
    if not NOTIFY_URL:
        return
    def send():
        try:
            req = Request(NOTIFY_URL, data=json.dumps(payload, ensure_ascii=False).encode(),
                          headers={"Content-Type": "application/json"}, method="POST")
            urlopen(req, timeout=10).read()
        except Exception:
            pass
    threading.Thread(target=send, daemon=True).start()


def controller_ai(call_body):
    """Optional own AI for rung 3 (CONTROLLER_AI=gemini:<model> and GEMINI_API_KEY)."""
    if not CONTROLLER_AI.startswith("gemini:") or not os.environ.get("GEMINI_API_KEY"):
        return None
    model = CONTROLLER_AI.split(":", 1)[1]
    mw, mh = (call_body.get("map_size") or [0, 0])[:2]
    prompt = ("You are the control center (rung 3) of a collector helper ladder. Lower AI rungs could not "
              "solve this step. Return ONE JSON object {action: MOVE|CLICK|TYPE|SHORTCUT|WAIT|ASK_USER|FINISH, "
              "x, y, text, shortcut, seconds, reason}. Map grid 10:1, x 0..%s, y 0..%s. If unsure, or captcha, "
              "login, payment or anything irreversible: ASK_USER. Never solve captchas. INPUT MODE %s. "
              "STEP: %s PREVIOUS: %s PROBLEM: %s" % (mw - 1, mh - 1, call_body.get("input_mode"),
                                                    call_body.get("goal", "")[:800], call_body.get("previous", "")[:400],
                                                    call_body.get("reason", "")[:300]))
    parts = [{"text": prompt}]
    if call_body.get("image_jpeg_b64"):
        parts.insert(0, {"inlineData": {"mimeType": "image/jpeg", "data": call_body["image_jpeg_b64"]}})
    req = Request("https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent" % model,
                  data=json.dumps({"contents": [{"parts": parts}],
                                   "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}).encode(),
                  headers={"Content-Type": "application/json", "x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                  method="POST")
    try:
        d = json.loads(urlopen(req, timeout=40).read())
        text = "".join(p.get("text", "") for p in ((d.get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
        act = json.loads(text)
        if not isinstance(act, dict) or str(act.get("action", "")).upper() in ("", "ASK_USER"):
            return {"decision": "escalate", "note": "관제기 AI: " + str((act or {}).get("reason", ""))[:200]}
        return {"decision": "action", "action": act, "note": "관제기 AI " + model}
    except Exception as exc:
        return {"decision": "escalate", "note": "관제기 AI 오류 " + type(exc).__name__}


# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    def _site_map_db(self):
        return db()

    server_version = "court-auction-controller/" + VERSION
    db_module = staticmethod(db)
    notify_module = staticmethod(notify)

    def log_message(self, fmt, *args):  # no request bodies in logs
        print("%s %s" % (now(), fmt % args))

    # ---- helpers ----
    def _json(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)
        return True

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ValueError("body too large")
        raw = self.rfile.read(n) if n else b"{}"
        obj = json.loads(raw or b"{}")
        if not isinstance(obj, dict):
            raise ValueError("JSON object required")
        return obj

    def _admin(self):
        tok = self.headers.get("X-Admin-Token", "")
        return bool(ADMIN_TOKEN) and hmac.compare_digest(tok, ADMIN_TOKEN)

    def _bot(self):
        tok = self.headers.get("X-Bot-Token", "")
        return bool(BOT_TOKEN) and hmac.compare_digest(tok, BOT_TOKEN)

    def _collector_ok(self, con, name, need_approved=True):
        r = con.execute("SELECT * FROM collectors WHERE name=?", (name,)).fetchone()
        if r is None:
            return None
        token = self.headers.get("X-Collector-Token", "")
        if not r["token_hash"] or not token or not hmac.compare_digest(r["token_hash"], th(token)):
            return None
        if need_approved and r["status"] != "approved":
            return None
        return r

    # ---- routing ----
    def do_GET(self):
        try:
            self._route("GET")
        except Exception as exc:
            self._json(500, {"ok": False, "error": type(exc).__name__})

    def do_POST(self):
        try:
            self._route("POST")
        except ValueError as exc:
            self._json(400, {"ok": False, "error": str(exc)[:200]})
        except Exception as exc:
            self._json(500, {"ok": False, "error": type(exc).__name__})

    def _route(self, method):
        u = urlparse(self.path)
        p, q = u.path.rstrip("/") or "/", {k: v[0] for k, v in parse_qs(u.query).items()}
        if grok_direct.route(self, method, p, db):
            return
        if bot_operations.route(self, method, p, q, db=db, now=now):
            return
        if site_map_ingest.route(self, method, p, q):
            return
        if server_sync.route(self, method, p, q):
            return
        if auction_coverage.route(self, method, p, q):
            return
        if method == "GET" and p == "/api/health":
            return self._json(200, {"ok": True, "version": VERSION, "time": now()})
        if method == "GET" and p in ("/admin", "/"):
            return self._page()
        if performance.route(self, method, p, q):    # 성과 통계 / 사건 이력 (admin 공통라우트 이전)
            return
        if collector_mailbox.route(self,method,p,q):
            return
        if collector_control.route(self, method, p):
            return
        if nas_transfer.route(self, method, p, q):
            return
        if collector_dispatch.route(self, method, p, q):  # 중앙 업무·ACK·분배/중복방지
            return
        if p.startswith("/api/admin/"):
            if not self._admin():
                return self._json(403, {"ok": False, "error": "admin token"})
            return self._admin_route(method, p, q)
        if p == "/api/bot/asks" and method == "GET":
            if not self._bot():
                return self._json(403, {"ok": False})
            with db() as con:
                rows = [self._call_row(r, with_shot=True) for r in
                        con.execute("SELECT * FROM calls WHERE kind='ask' AND status='pending' ORDER BY created_at")]
            return self._json(200, {"ok": True, "asks": rows})
        if p.startswith("/api/bot/answer/") and method == "POST":
            if not self._bot():
                return self._json(403, {"ok": False})
            return self._answer(p.rsplit("/", 1)[1], self._body(), who="grok_bot", only_kind="ask")
        if method == "POST" and p in ("/api/collector/pico/slots", "/api/collector/pico/bind"):
            if not self._pairing_transport():
                return self._json(403, {"ok": False, "error": "HTTPS required for Pico registration"})
            body = self._body()
            with db() as con:
                if p.endswith("/slots"):
                    uid = pico_registry.serial(body.get("uid"))
                    con.execute("BEGIN")
                    code, reply = 200, pico_registry.slots(con, uid)
                else:
                    code, reply = pico_registry.bind(con, body, self._collector_ok, audit)
            return self._json(code, reply)
        if p == "/api/collector/key/claim" and method == "POST":
            return self._claim_collector_key(self._body())
        if p == "/api/collector/connect" and method == "POST":
            return self._connect(self._body())
        if p == "/api/policy" and method == "GET":
            with db() as con:
                if self._collector_ok(con, q.get("name", "")) is None:
                    return self._json(403, {"ok": False, "error": "collector identity and key required"})
                return self._json(200, kv_get(con, "policy", DEFAULT_POLICY))
        if p.startswith("/api/collector/instruction/") and method == "GET":
            return self._instruction(p.rsplit("/", 1)[1])
        if p == "/api/collector/report" and method == "POST":
            return self._report(self._body())
        if p == "/api/collector/heartbeat" and method == "POST":
            return self._heartbeat(self._body())
        if p == "/api/collector/event" and method == "POST":
            return self._collector_event(self._body())
        if p == "/api/collector/updates" and method == "GET":
            return self._updates(q)
        if p.startswith("/api/collector/update_file/") and method == "GET":
            return self._update_file(p.rsplit("/", 1)[1], q)
        if learning.route(self, method, p, q):      # 학습서: experience / visit / Grok bot
            return
        if p in ("/api/ladder/ask", "/api/escalations") and method == "POST":
            return self._new_call("ask" if p == "/api/ladder/ask" else "escalation", self._body())
        m = re.fullmatch(r"/api/(ladder/ask|escalations)/([A-Za-z0-9]+)", p)
        if m and method == "GET":
            return self._poll_call(m.group(2), q)
        return self._json(404, {"ok": False, "error": "not found"})

    # ---- existing collector API ----
    def _pairing_transport(self):
        # Remote pairing must cross HTTPS; local loopback is allowed for tests.
        try:
            loopback = __import__("ipaddress").ip_address(self.client_address[0]).is_loopback
        except ValueError:
            loopback = False
        # A locally bound nginx may use the host LAN address, not 127.0.0.1.
        same_host = self.client_address[0] == self.connection.getsockname()[0]
        trusted_proxy = (os.environ.get("CONTROLLER_TRUSTED_HTTPS_PROXY") == "1"
                         and (loopback or same_host) and self.headers.get("X-Forwarded-Proto", "").lower() == "https")
        direct_local = (loopback and not self.headers.get("X-Forwarded-For")
                        and not self.headers.get("Forwarded"))
        return isinstance(self.connection, ssl.SSLSocket) or trusted_proxy or direct_local

    def _pairing_name(self, b):
        alias = str(b.get("name") or "").strip()
        label = pico_registry.LABEL.fullmatch(alias)
        if not label and ("number" not in b or alias):
            return alias
        if not self._pairing_transport():
            return ""
        n = int(label[1]) if label else pico_registry.number(b["number"])
        if "number" in b and pico_registry.number(b["number"]) != n:
            return ""
        with db() as con:
            return pico_registry.resolve(con, n) or ""

    def _claim_collector_key(self, b):
        if not self._pairing_transport():
            return self._json(403, {"ok": False, "error": "HTTPS required for device pairing"})
        if not isinstance(b.get("name", ""), str):
            return self._json(403, {"ok": False, "error": "device pairing rejected"})
        name = self._pairing_name(b)
        with db() as con:
            token, result = device_keys.redeem(con, name, b.get("claim_code", ""))
            if not token:
                audit(con, "pairing", "denied claim for registered node")
                return self._json(403, {"ok": False, "error": "device pairing rejected"})
            audit(con, name, "device pairing completed")
        # Returned once only over HTTPS / local-only test channel; never logged.
        return self._json(200, {"ok": True, "name": b.get("name") or name, "collector_token": token})

    def _connect(self, b):
        name = self._pairing_name(b)
        if not device_keys.NAME.fullmatch(name):
            return self._json(403, {"ok": False, "error": "registered collector name required"})
        with db() as con:
            r = self._collector_ok(con, name)
            if r is None:
                return self._json(403, {"ok": False, "error": "registered collector name and key required"})
            con.execute("UPDATE collectors SET last_seen=?, type=? WHERE name=?",
                        (now(), str(b.get("type") or r["type"])[:20], name))
            n = con.execute("SELECT COUNT(*) FROM instructions WHERE name=? AND status='pending'",
                            (name,)).fetchone()[0]
            return self._json(200, {"ok": True, "result": {"registered": True,
                "status": "approved", "pending_instructions": n}})

    def _instruction(self, name):
        with db() as con:
            if self._collector_ok(con, name) is None:
                return self._json(403, {"ok": False, "instruction": None})
            r = con.execute("SELECT * FROM instructions WHERE name=? AND status='pending' ORDER BY created_at LIMIT 1",
                            (name,)).fetchone()
            if r is None:
                return self._json(200, {"ok": True, "instruction": None})
            con.execute("UPDATE instructions SET status='sent' WHERE instruction_id=?", (r["instruction_id"],))
            inst = json.loads(r["body"])
            inst["instruction_id"] = r["instruction_id"]
            return self._json(200, {"ok": True, "instruction": inst})

    def _report(self, b):
        name = str(b.get("name") or "")
        if not name or "case_no" not in b:
            raise ValueError("name and case_no required")
        with db() as con:
            if self._collector_ok(con, name) is None:
                return self._json(403, {"ok": False})
            if b.get("task_type")=="supervisor" and not collector_mailbox.first_report(con,name,b.get("event_id")):
                return self._json(200, {"ok":True,"duplicate":True})
            con.execute("INSERT INTO reports(name,at,instruction_id,case_no,task_type,success,needs_human,body) "
                        "VALUES(?,?,?,?,?,?,?,?)", (name, now(), str(b.get("instruction_id") or ""), str(b["case_no"])[:90],
                                                    str(b.get("task_type") or "")[:40], 1 if b.get("success") else 0,
                                                    1 if b.get("needs_human") else 0, json.dumps(b, ensure_ascii=False)[:20000]))
            status = "done" if b.get("success") else ("needs_human" if b.get("needs_human") else "failed")
            if b.get("needs_human"):
                notify({"type": "collector_needs_human", "collector": name, "case_no": str(b["case_no"])[:90],
                        "error": str(b.get("error") or "")[:200]})
            cap(con)
        return self._json(200, {"ok": True, "result": {"task_status": status}})

    # ---- new: heartbeat / updates ----
    def _heartbeat(self, b):
        name = str(b.get("name") or "").strip()
        if not name or len(name)>60:
            return self._json(400, {"ok":False,"error":"collector name required"})
        def clean(value, limit):
            value=" ".join(str(value or "").split())
            value=re.sub(r"(?i)(password|passwd|token|authorization|cookie|api[_-]?key)(\s*[:=]\s*)[^\s,;]+",
                         r"\1\2[REDACTED]",value)
            return value[:limit]
        state=clean(b.get("state"),32).lower()
        safe={"state":state,"version":clean(b.get("version"),40),
              "route":clean(b.get("route"),100),"step":clean(b.get("step"),80),
              "steps":clean(b.get("steps"),40),"current_case":clean(b.get("current_case") or b.get("case_no"),90),
              "success_count":b.get("success_count",b.get("successes")),
              "failure_count":b.get("failure_count",b.get("failures")),
              "queue_count":b.get("queue_count",b.get("queue_remaining")),
              "ladder_level":clean(b.get("ladder_level"),20),
              "controller_rev":clean(b.get("controller_rev"),40),
              "wait_reason":clean(b.get("wait_reason"),80)}
        for key in ("success_count","failure_count","queue_count"):
            value=safe[key]
            safe[key]=value if type(value) is int and 0<=value<=100000000 else None
        raw_logs=b.get("recent_logs",b.get("logs",[]))
        if isinstance(raw_logs,str):
            raw_logs=raw_logs.splitlines()
        if not isinstance(raw_logs,list):
            raw_logs=[]
        safe["recent_logs"]=[clean(x,200) for x in raw_logs[-5:]]
        st=json.dumps(safe,ensure_ascii=False,separators=(",",":"))
        with db() as con:
            if self._collector_ok(con, name) is None:
                return self._json(403, {"ok": False})
            con.execute("UPDATE collectors SET last_seen=?, last_state=?, version=? WHERE name=?",
                        (now(),st,safe["version"],name))
            con.execute("INSERT INTO heartbeats(name,at,state) VALUES(?,?,?)",(name,now(),st))
            cap(con)
        return self._json(200, {"ok": True,"accepted_fields":list(safe.keys())})

    def _collector_event(self, b):
        """Accept small, idempotent collector telemetry; never persist raw bodies or paths."""
        name = str(b.get("name") or "").strip()
        event_id = str(b.get("event_id") or "").strip()
        kind = str(b.get("kind") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{8,120}", event_id):
            raise ValueError("event_id required (8..120 safe characters)")
        if kind not in ("status", "file_transfer", "error", "version"):
            raise ValueError("unsupported event kind")
        state = str(b.get("state") or "").strip().lower()
        if state and state not in ("running", "idle", "waiting", "stopped"):
            raise ValueError("unsupported collector state")
        version = str(b.get("version") or "")[:80]
        result = str(b.get("result") or "")[:24]
        file_name = str(b.get("file_name") or "")
        if file_name:
            if len(file_name) > 160 or file_name in (".", "..") or "/" in file_name or chr(92) in file_name:
                raise ValueError("file_name must be a basename")
            if any(ord(ch) < 32 for ch in file_name):
                raise ValueError("invalid file_name")
        sha256 = str(b.get("sha256") or "").lower()
        size_bytes = b.get("size_bytes")
        if sha256 and not re.fullmatch(r"[a-f0-9]{64}", sha256):
            raise ValueError("sha256 must be 64 hex characters")
        if size_bytes is not None and (type(size_bytes) is not int or size_bytes < 0):
            raise ValueError("size_bytes must be a non-negative integer")
        if kind == "file_transfer" and result == "success" and (not sha256 or not size_bytes):
            raise ValueError("successful file_transfer requires sha256 and positive size_bytes")
        court_id = str(b.get("court_id") or "")[:80]
        case_no = str(b.get("case_no") or "")[:90]
        error_code = str(b.get("error_code") or "")[:80]
        error_summary = " ".join(str(b.get("error_summary") or "").split())[:240]
        # Escalation is a queue signal only. Grok polls the existing rung-3 bot API;
        # normal status, file, recoverable error, and 429 events never call an AI.
        needs_grok = (kind == "error" and state == "stopped" and b.get("needs_grok") is True)
        normalized = {"name": name, "event_id": event_id, "kind": kind, "state": state,
                      "version": version, "result": result, "file_name": file_name,
                      "sha256": sha256, "size_bytes": size_bytes, "court_id": court_id,
                      "case_no": case_no, "error_code": error_code,
                      "error_summary": error_summary, "needs_grok": needs_grok}
        digest = hashlib.sha256(json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                                             separators=(",", ":")).encode()).hexdigest()
        grok_call = None
        with db() as con:
            if self._collector_ok(con, name) is None:
                return self._json(403, {"ok": False, "error": "approved collector token required"})
            con.execute("BEGIN IMMEDIATE")
            old = con.execute("SELECT payload_sha256 FROM collector_events WHERE name=? AND event_id=?",
                              (name, event_id)).fetchone()
            if old:
                if not hmac.compare_digest(old["payload_sha256"], digest):
                    con.rollback()
                    return self._json(409, {"ok": False, "error": "event_id reused with different content"})
                con.commit()
                return self._json(200, {"ok": True, "status": "DUPLICATE_DELIVERY", "event_id": event_id})
            con.execute("""INSERT INTO collector_events
                (name,event_id,at,kind,state,version,result,file_name,sha256,size_bytes,court_id,case_no,
                 error_code,error_summary,payload_sha256,needs_grok)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (name,event_id,now(),kind,state,version,result,file_name,sha256,size_bytes,court_id,
                 case_no,error_code,error_summary,digest,1 if needs_grok else 0))
            if needs_grok:
                grok_call = uuid.uuid4().hex[:16]
                reason = ("수집기 정지 후 자동 복구 실패: " + (error_code or "UNKNOWN") +
                          (": " + error_summary if error_summary else ""))[:500]
                con.execute("""INSERT INTO calls
                    (id,kind,name,level,created_at,status,reason,goal,previous,input_mode,phone)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (grok_call,"ask",name,3,now(),"pending",reason,
                     "수집 중단 원인과 안전한 복구 선택지를 검토","자동 복구 실패",
                     "text",1))
                audit(con,name,"collector stopped; queued rung-3 Grok review")
            con.commit()
        if needs_grok:
            link = (PUBLIC_URL.rstrip("/") + "/admin#calls") if PUBLIC_URL else ""
            notify({"type":"collector_stopped","collector":name,"call_id":grok_call,
                    "error_code":error_code,"reason":error_summary[:200],"link":link})
        return self._json(200, {"ok": True, "status": "accepted", "event_id": event_id,
                                "grok_queued": bool(needs_grok)})

    def _updates(self, q):
        name = q.get("name", "")
        with db() as con:
            r = self._collector_ok(con, name)
            if r is None:
                return self._json(403, {"ok": False})
            rev = str(kv_get(con, "rev", "0"))
            out = {"ok": True, "rev": rev, "storage_policy": nas_transfer.policy_for(con, name)}
            if q.get("rev", "") == rev:
                out["unchanged"] = True
            else:
                for k in ("sites", "routes", "ladder"):
                    v = kv_get(con, k)
                    if v is not None:
                        out[k] = v
                if r["type"] == "supply" and isinstance(out.get("ladder"), dict):
                    # 보급형에는 관제기 단계를 보내지 않음
                    lv = out["ladder"].get("levels", {})
                    lv["3"] = [x for x in lv.get("3", []) if x.get("kind") != "controller"]
            out["control_policy"] = dispatch_policy.policy(con,name)
            out["commands"] = collector_control.pull(con,name)
            out["case_status_v1_only"] = r["type"] == "control"
            # 승인 프로그램은 설정 rev와 독립적으로 매 요청에 포함한다.
            # 그래야 수집기가 설정 변경이 없어도 버전 동기화를 확인할 수 있다.
            pr = con.execute("SELECT * FROM programs WHERE approved=1 ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
            if pr:
                out["program"] = {"version": pr["version"], "file": pr["file"], "sha256": pr["sha256"], "approved": True}
        return self._json(200, out)

    def _update_file(self, fname, q):
        with db() as con:
            if self._collector_ok(con, q.get("name", "")) is None:
                return self._json(403, {"ok": False})
            ok = con.execute("SELECT 1 FROM programs WHERE file=? AND approved=1", (fname,)).fetchone()
        if not ok or not SAFE_FILE.match(fname) or not (UPDATES / fname).is_file():
            return self._json(404, {"ok": False})
        data = (UPDATES / fname).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ---- ladder rung 3 / rung 4 calls ----
    def _new_call(self, kind, b):
        name = str(b.get("name") or "")
        with db() as con:
            if self._collector_ok(con, name) is None:
                return self._json(403, {"ok": False})
        cid = uuid.uuid4().hex[:16]
        shot = ""
        img = b.get("image_jpeg_b64") or ""
        if img:
            raw = base64.b64decode(img, validate=True)
            if raw[:3] != b"\xff\xd8\xff":
                raise ValueError("screenshot must be JPEG")
            shot = cid + ".jpg"
            (SHOTS / shot).write_bytes(raw)
        ms = b.get("map_size") or [0, 0]
        row = (cid, kind, name, 3 if kind == "ask" else 4, now(), "pending", str(b.get("reason") or "")[:500],
               str(b.get("goal") or "")[:600], str(b.get("previous") or "")[:500], str(b.get("input_mode") or "")[:20],
               int(ms[0] or 0), int(ms[1] or 0), shot, 1 if b.get("phone") else 0)
        with db() as con:
            con.execute("INSERT INTO calls(id,kind,name,level,created_at,status,reason,goal,previous,input_mode,"
                        "map_w,map_h,shot,phone) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
            audit(con, name, "%s %s: %s" % (kind, cid, row[6][:120]))
            cap(con)
        if kind == "ask":
            # security screens are the manager's: no controller AI
            if is_security(b.get("reason", "")):
                ans = {"decision": "escalate", "note": "보안 화면 — 관리인"}
            else:
                ans = controller_ai(b)
            if ans:
                self._store_answer(cid, ans, "controller_ai")
                return self._json(200, {"ok": True, "id": cid, "status": "answered", **ans})
            return self._json(200, {"ok": True, "id": cid, "status": "pending"})
        link = (PUBLIC_URL.rstrip("/") + "/admin#" + cid) if PUBLIC_URL else ""
        notify({"type": "collector_manager_call", "collector": name, "id": cid, "phone": bool(b.get("phone")),
                "reason": row[6][:200], "goal": row[7][:200], "link": link})
        return self._json(200, {"ok": True, "id": cid, "status": "pending"})

    def _poll_call(self, cid, q):
        with db() as con:
            r = con.execute("SELECT * FROM calls WHERE id=?", (cid,)).fetchone()
            if r is None or r["name"] != q.get("name", "") or self._collector_ok(con, r["name"]) is None:
                return self._json(404, {"ok": False})
            if r["status"] != "answered":
                return self._json(200, {"ok": True, "status": r["status"]})
            out = {"ok": True, "status": "answered", "decision": r["decision"], "note": r["note"]}
            if r["action"]:
                out["action"] = json.loads(r["action"])
            if r["decision"] == "type":
                with _lock:
                    text = _secret_text.pop(cid, None)
                if text is None:
                    out = {"ok": True, "status": "answered", "decision": "human",
                           "note": "입력값이 이미 전달됐거나 관제기가 재시작됨 — 현장 처리"}
                else:
                    out["text"] = text
            con.execute("UPDATE calls SET fetched_at=? WHERE id=?", (now(), cid))
            _drop_shot(r["shot"])
        return self._json(200, out)

    def _store_answer(self, cid, ans, who):
        d = str(ans.get("decision") or "")
        if d not in DECISIONS:
            raise ValueError("unknown decision")
        action = ans.get("action")
        if d == "action" and not isinstance(action, dict):
            raise ValueError("action object required")
        if d == "type":
            text = ans.get("text")
            if not isinstance(text, str) or not 1 <= len(text) <= 64:
                raise ValueError("text 1..64 required")
            with _lock:
                _secret_text[cid] = text          # memory only
        with db() as con:
            r = con.execute("SELECT status, kind FROM calls WHERE id=?", (cid,)).fetchone()
            if r is None:
                raise ValueError("unknown call")
            if r["status"] == "answered":
                raise ValueError("already answered")
            con.execute("UPDATE calls SET status='answered', decision=?, action=?, note=?, answered_by=?, answered_at=? "
                        "WHERE id=?", (d, json.dumps(action, ensure_ascii=False) if d == "action" else "",
                                       str(ans.get("note") or "")[:300], who, now(), cid))
            audit(con, who, "answer %s: %s" % (cid, d))   # never the typed text

    def _answer(self, cid, b, who, only_kind=None):
        with db() as con:
            r = con.execute("SELECT kind FROM calls WHERE id=?", (cid,)).fetchone()
        if r is None:
            return self._json(404, {"ok": False})
        if only_kind and r["kind"] != only_kind:
            return self._json(403, {"ok": False, "error": "rung 4 is the manager's"})
        self._store_answer(cid, b, who)
        return self._json(200, {"ok": True})

    @staticmethod
    def _call_row(r, with_shot=False):
        d = {k: r[k] for k in ("id", "kind", "name", "level", "created_at", "status", "reason", "goal", "previous",
                                "input_mode", "map_w", "map_h", "phone", "decision", "note", "answered_by")}
        if with_shot and r["shot"] and (SHOTS / r["shot"]).is_file():
            d["image_jpeg_b64"] = base64.b64encode((SHOTS / r["shot"]).read_bytes()).decode()
        return d

    # ---- manager (admin) API ----
    def _admin_route(self, method, p, q):
        if method == "GET" and p == "/api/admin/state":
            with db() as con:
                return self._json(200, {
                    "ok": True, "version": VERSION, "rev": kv_get(con, "rev", "0"),
                    "pico_slots": pico_registry.slots(con, admin=True)["slots"],
                    "collectors": [dict(r) for r in con.execute("SELECT name,type,status,first_seen,last_seen,version,last_state,"
                                     "CASE WHEN token_hash<>'' THEN 1 ELSE 0 END has_access_key FROM collectors ORDER BY name")],
                    "calls": [self._call_row(r, with_shot=r["status"] == "pending") for r in
                              con.execute("SELECT * FROM calls ORDER BY created_at DESC LIMIT 40")],
                    "instructions": [dict(r) for r in con.execute("SELECT * FROM instructions ORDER BY created_at DESC LIMIT 30")],
                    "collector_commands": collector_control.recent(con),
                    "reports": [dict(r) for r in con.execute("SELECT id,name,at,case_no,task_type,success,needs_human FROM reports ORDER BY id DESC LIMIT 30")],
                    "collector_events": [dict(r) for r in con.execute(
                        "SELECT name,event_id,at,kind,state,version,result,file_name,sha256,size_bytes,court_id,case_no,error_code,error_summary,needs_grok "
                        "FROM collector_events ORDER BY at DESC LIMIT 120")],
                    "sites": kv_get(con, "sites"), "routes": kv_get(con, "routes"), "ladder": kv_get(con, "ladder"),
                    "policy": kv_get(con, "policy"),
                    "defaults": COLLECTOR_DEFAULTS,
                    "audit": [dict(r) for r in con.execute("SELECT at,who,what FROM audit ORDER BY id DESC LIMIT 40")],
                    "programs": [dict(r) for r in con.execute("SELECT * FROM programs ORDER BY created_at DESC, rowid DESC")],
                    "learning": learning.admin_state(con)})
        if method != "POST":
            return self._json(404, {"ok": False})
        if p == "/api/admin/program_upload":
            return self._program_upload(q)
        b = self._body()
        if learning.admin_route(self, method, p, q, b):
            return
        if p == "/api/admin/pico/reserve":
            n = pico_registry.number(b.get("number"))
            name = "collector-%02d" % n
            with db() as con:
                con.execute("BEGIN IMMEDIATE")
                if n in pico_registry.accounts(con) or con.execute(
                        "SELECT 1 FROM pico_links WHERE number=?", (n,)).fetchone():
                    return self._json(409, {"ok": False, "error": "number already reserved"})
                con.execute("INSERT INTO collectors(name,type,status,first_seen) VALUES(?,?,?,?)",
                            (name, "control", "pending", now()))
                audit(con, "manager", "Pico 2 number reserved #%d" % n)
            return self._json(200, {"ok": True, "name": name})
        if p == "/api/admin/collector":
            if "token" in b:
                raise ValueError("issue collector keys with the encrypted local wallet CLI")
            name = str(b.get("name") or "")[:60]
            status = b.get("status", "approved")
            if status not in ("approved", "pending", "blocked") or not name:
                raise ValueError("name and status")
            with db() as con:
                con.execute("INSERT INTO collectors(name,type,status,first_seen) VALUES(?,?,?,?) "
                            "ON CONFLICT(name) DO UPDATE SET status=excluded.status",
                            (name, str(b.get("type") or "control")[:20], status, now()))
                audit(con, "manager", "collector %s -> %s" % (name, status))
            return self._json(200, {"ok": True})
        if p.startswith("/api/admin/answer/"):
            return self._answer(p.rsplit("/", 1)[1], b, who="manager")
        if p == "/api/admin/bundle":
            with db() as con:
                for k in ("sites", "routes", "ladder"):
                    if k in b:
                        if k in ("sites", "routes") and not isinstance(b[k], list):
                            raise ValueError(k + " must be a list")
                        if k == "ladder" and not isinstance(b[k], dict):
                            raise ValueError("ladder must be an object")
                        kv_set(con, k, b[k])
                rev = int(kv_get(con, "rev", "0")) + 1
                kv_set(con, "rev", str(rev))
                audit(con, "manager", "bundle rev %s" % rev)
            return self._json(200, {"ok": True, "rev": str(rev)})
        if p == "/api/admin/policy":
            with db() as con:
                kv_set(con, "policy", b)
            return self._json(200, {"ok": True})
        if p == "/api/admin/instruction":
            name = str(b.get("name") or "")
            if not name:
                raise ValueError("name required")
            iid = uuid.uuid4().hex
            body = {k: b[k] for k in ("task_type", "cases", "save_path", "must_wait_seconds", "menu_steps") if k in b}
            with db() as con:
                con.execute("INSERT INTO instructions VALUES(?,?,?,?,?)", (iid, name, now(), "pending",
                                                                         json.dumps(body, ensure_ascii=False)))
                audit(con, "manager", "instruction %s for %s" % (iid[:8], name))
            return self._json(200, {"ok": True, "instruction_id": iid})
        if p == "/api/admin/program":
            fname, ver = str(b.get("file") or ""), str(b.get("version") or "")
            if not SAFE_FILE.match(fname) or not ver or not (UPDATES / fname).is_file():
                raise ValueError("put the package in controller_data/updates first; file and version required")
            digest = hashlib.sha256((UPDATES / fname).read_bytes()).hexdigest()
            with db() as con:
                con.execute("INSERT INTO programs VALUES(?,?,?,?,?) ON CONFLICT(version) DO UPDATE SET "
                            "file=excluded.file, sha256=excluded.sha256, approved=excluded.approved",
                            (ver, fname, digest, 1 if b.get("approved") else 0, now()))
                audit(con, "manager", "program %s approved=%s" % (ver, bool(b.get("approved"))))
            return self._json(200, {"ok": True, "sha256": digest})
        return self._json(404, {"ok": False})

    def _program_upload(self, q):
        """Raw package body (application/octet-stream). Stored, hashed, approved only if asked."""
        fname, ver = q.get("file", ""), q.get("version", "")
        if not SAFE_FILE.match(fname) or not ver:
            raise ValueError("file (letters, digits, . _ -) and version required")
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= MAX_PACKAGE:
            raise ValueError("package size 1 byte .. 300 MB")
        tmp = UPDATES / (fname + ".part")
        h = hashlib.sha256()
        with open(tmp, "wb") as f:
            left = n
            while left:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    raise ValueError("upload cut off")
                f.write(chunk)
                h.update(chunk)
                left -= len(chunk)
        tmp.replace(UPDATES / fname)
        digest = h.hexdigest()
        approved = 1 if q.get("approved") in ("1", "true") else 0
        with db() as con:
            con.execute("INSERT INTO programs VALUES(?,?,?,?,?) ON CONFLICT(version) DO UPDATE SET "
                        "file=excluded.file, sha256=excluded.sha256, approved=excluded.approved",
                        (ver[:60], fname, digest, approved, now()))
            audit(con, "manager", "program upload %s %s approved=%s" % (ver, fname, bool(approved)))
        return self._json(200, {"ok": True, "sha256": digest, "bytes": n})

    def _page(self):
        data = ADMIN_PAGE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


HERE = Path(__file__).resolve().parent


def _load(name, default):
    try:
        return (HERE / name).read_text(encoding="utf-8")
    except OSError:
        return default


ADMIN_PAGE = _load("admin.html", "<!doctype html><meta charset=utf-8><p>admin.html 이 없습니다. 설치 폴더를 확인하십시오.</p>")
try:
    COLLECTOR_DEFAULTS = json.loads(_load("collector_defaults.json", "{}"))
except ValueError:
    COLLECTOR_DEFAULTS = {}


def _performance_close_loop():
    """Local in-process closing, no GitHub Actions or external scheduler."""
    while True:
        try:
            with db() as con:
                performance.auto_close(con)
        except sqlite3.Error:
            pass  # DB is checked again on the next tick
        time.sleep(600)


def main():
    ap = argparse.ArgumentParser(description="법원경매 관제기")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8770)
    a = ap.parse_args()
    init()
    threading.Thread(target=_performance_close_loop, daemon=True, name="performance-close").start()
    if not ADMIN_TOKEN:
        print("경고: CONTROLLER_ADMIN_TOKEN 이 없어 관리인 화면(/admin)을 쓸 수 없습니다.")
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print("관제기 %s  http://%s:%s/admin" % (VERSION, a.host, a.port))
    srv.serve_forever()


if __name__ == "__main__":
    main()


