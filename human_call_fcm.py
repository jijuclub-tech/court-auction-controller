"""BIDGUARD 사람호출 — Google FCM 웹 푸시 + 별도 사람호출 PWA 기기 등록 (T v0.1.0, 2026-11-30)

이슈 Jiju-01 #507. 기존 경로는 그대로 둔다:
  수집기 → 관제기 calls / sync_tickets → (기존 NOTIFY_URL·텔레그램 웹훅) → 관리인 응답 → 수집기 폴링·재개
여기서는 '추가로' 같은 호출을 FCM 으로 등록된 사람호출 PWA 기기에 알리고, PWA 에서 기존 응답 경로로 답하게 한다.

원칙
- 푸시에는 민감정보를 싣지 않는다: 고정 제목 + 수집기 이름 + 호출 종류 + 호출 ID. 사유·사건 내용·화면은 PWA 인증 뒤에만.
- FCM 토큰·기기 비밀값·서비스 계정 키는 로그·감사기록·응답에 남기지 않는다(감사에는 기기 ID 앞자리만).
- 같은 호출(ref)은 한 번만 보낸다. 실패(429/5xx/연결)는 최대 3회 다시 보내고, 토큰 무효(404/UNREGISTERED)는 그 기기 알림을 끈다.
- 외부 패키지 없음: 표준 라이브러리 + 관제기에 이미 있는 cryptography(서비스 계정 RS256 서명).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from pathlib import Path

VERSION = "T-0.1.0"
HERE = Path(__file__).resolve().parent
PWA_DIR = HERE / "hc_pwa"
TITLE = "BIDGUARD 관제기 — 수집기 사용자 확인 요청"
TEST_TITLE = TITLE + " (시험)"
KIND_LABEL = {"collector_manager_call": "관리인 호출", "collector_needs_human": "사람 확인 필요",
              "human_call_ticket": "화면 확인 요청", "test": "시험 알림"}
ANSWER_WINDOW_SECONDS = 15 * 60          # 기존 15분 규칙과 같게: 15분 지난 화면에는 클릭을 보내지 않는다
DEVICE_DAYS = int(os.environ.get("HC_DEVICE_DAYS", "30"))
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
SCHEMA = """
CREATE TABLE IF NOT EXISTS hc_devices(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, label TEXT NOT NULL, secret_hash TEXT NOT NULL,
  fcm_token TEXT, token_hash TEXT, created_at INTEGER NOT NULL, last_seen INTEGER, expires_at INTEGER NOT NULL,
  active INTEGER NOT NULL DEFAULT 1, push_state TEXT);
CREATE TABLE IF NOT EXISTS hc_push_sent(ref TEXT PRIMARY KEY, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS hc_push_log(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
  device_id TEXT NOT NULL, ref TEXT NOT NULL, ok INTEGER NOT NULL, code TEXT NOT NULL);
"""
_login_fail = {}
_lock = threading.Lock()


def ensure(con):
    con.executescript(SCHEMA)


def _h(v):
    return hashlib.sha256(v.encode()).hexdigest()


def admin_user():
    return os.environ.get("HUMAN_CALL_ADMIN_ID") or "manager"


# ---------------------------------------------------------------------------
# FCM HTTP v1 클라이언트 (서비스 계정 → OAuth 토큰 → messages:send)
def _http(url, data, headers, timeout=15):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class FCM:
    def __init__(self, account_file=None, opener=None, clock=time.time, sleep=time.sleep):
        self.file = account_file if account_file is not None else os.environ.get("FCM_SERVICE_ACCOUNT_FILE", "")
        self.open = opener or _http
        self.clock, self.sleep = clock, sleep
        self._token, self._exp = None, 0
        self.account = None
        try:
            if self.file and Path(self.file).is_absolute() and Path(self.file).is_file():
                a = json.loads(Path(self.file).read_text(encoding="utf-8"))
                if all(isinstance(a.get(k), str) and a[k] for k in ("project_id", "client_email", "private_key")):
                    self.account = a
        except (OSError, ValueError):
            self.account = None

    @property
    def configured(self):
        return self.account is not None

    def _jwt(self):
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")
        now = int(self.clock())
        uri = self.account.get("token_uri") or "https://oauth2.googleapis.com/token"
        head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        body = b64(json.dumps({"iss": self.account["client_email"], "scope": FCM_SCOPE, "aud": uri,
                               "iat": now, "exp": now + 3600}).encode())
        key = serialization.load_pem_private_key(self.account["private_key"].encode(), password=None)
        sig = key.sign(head + b"." + body, padding.PKCS1v15(), hashes.SHA256())
        return uri, (head + b"." + body + b"." + b64(sig)).decode()

    def access_token(self):
        if self._token and self.clock() < self._exp - 60:
            return self._token
        uri, assertion = self._jwt()
        status, raw = self.open(uri, urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion}).encode(),
            {"Content-Type": "application/x-www-form-urlencoded"})
        if status != 200:
            raise RuntimeError("FCM_AUTH_%s" % status)
        d = json.loads(raw)
        self._token, self._exp = d["access_token"], self.clock() + int(d.get("expires_in", 3600))
        return self._token

    def send(self, token, title, body, link, ref):
        """반환: 'OK' | 'INVALID_TOKEN' | 'FAILED_<code>' (재시도 3회 포함)."""
        if not self.configured:
            return "NOT_CONFIGURED"
        msg = {"message": {
            "token": token,
            "data": {"ref": ref, "link": link},
            "webpush": {
                "headers": {"Urgency": "high", "TTL": str(ANSWER_WINDOW_SECONDS)},
                "notification": {"title": title, "body": body, "tag": ref, "requireInteraction": True,
                                 "icon": "/hc/icon.svg"},
                "fcm_options": {"link": link}}}}
        url = "https://fcm.googleapis.com/v1/projects/%s/messages:send" % self.account["project_id"]
        last = "FAILED"
        for attempt in range(3):
            try:
                status, raw = self.open(url, json.dumps(msg, ensure_ascii=False).encode(),
                                        {"Content-Type": "application/json; charset=utf-8",
                                         "Authorization": "Bearer " + self.access_token()})
            except Exception as exc:  # 연결 실패도 재시도
                status, raw, last = 0, b"", "FAILED_CONNECT_" + type(exc).__name__
            if status == 200:
                return "OK"
            text = raw.decode("utf-8", "replace") if raw else ""
            if status == 404 or "UNREGISTERED" in text or (status == 400 and "registration token" in text.lower()):
                return "INVALID_TOKEN"
            if status == 401:
                self._token = None
            last = last if status == 0 else "FAILED_%s" % status
            if status not in (0, 401, 429) and status < 500:
                return last
            self.sleep(1 + attempt * 3)
        return last


_fcm = None


def fcm():
    global _fcm
    if _fcm is None:
        _fcm = FCM()
    return _fcm


def web_config():
    """브라우저에 주는 Firebase 웹 설정(공개값). 파일이 없으면 None."""
    f = os.environ.get("FCM_WEB_CONFIG_FILE", "")
    try:
        if f and Path(f).is_absolute() and Path(f).is_file():
            c = json.loads(Path(f).read_text(encoding="utf-8"))
            keys = ("apiKey", "projectId", "messagingSenderId", "appId", "vapidKey")
            if all(isinstance(c.get(k), str) and c[k] for k in keys):
                return {k: c[k] for k in keys + ("authDomain",) if c.get(k)}
    except (OSError, ValueError):
        pass
    return None


# ---------------------------------------------------------------------------
# 알림 보내기
def _link(ref):
    base = os.environ.get("CONTROLLER_PUBLIC_URL", "").rstrip("/")
    return (base or "") + "/hc/#call=" + urllib.parse.quote(ref)


def push(db, ref, kind, collector, only_device=None, client=None, test=False):
    """ref(호출 ID)를 그 호출에 접근 권한이 있는 사용자(HUMAN_CALL_ADMIN_ID)의 활성 기기에 알린다."""
    client = client or fcm()
    ref = str(ref)[:80]
    title = TEST_TITLE if test else TITLE
    body = "수집기 %s · %s · 눌러서 확인" % (re.sub(r"[^\w.-]", "", str(collector or "-"))[:30] or "-", KIND_LABEL.get(kind, "확인 요청"))
    with closing(db()) as con, con:
        ensure(con)
        if not test:
            if con.execute("SELECT 1 FROM hc_push_sent WHERE ref=?", (ref,)).fetchone():
                return {"sent": 0, "duplicate": True}
            con.execute("INSERT INTO hc_push_sent(ref,at) VALUES(?,?)", (ref, int(time.time())))
        q = "SELECT id,fcm_token FROM hc_devices WHERE active=1 AND fcm_token IS NOT NULL AND user_id=? AND expires_at>?"
        args = [admin_user(), int(time.time())]
        if only_device:
            q += " AND id=?"
            args.append(only_device)
        devices = [dict(r) for r in con.execute(q, args)]
    results = []
    for d in devices:
        code = client.send(d["fcm_token"], title, body, _link(ref), ref)
        with closing(db()) as con, con:
            con.execute("INSERT INTO hc_push_log(at,device_id,ref,ok,code) VALUES(?,?,?,?,?)",
                        (int(time.time()), d["id"], ref, int(code == "OK"), code))
            con.execute("DELETE FROM hc_push_log WHERE id NOT IN (SELECT id FROM hc_push_log ORDER BY id DESC LIMIT 2000)")
            con.execute("UPDATE hc_devices SET push_state=? WHERE id=?", (code, d["id"]))
            if code == "INVALID_TOKEN":
                con.execute("UPDATE hc_devices SET fcm_token=NULL, token_hash=NULL WHERE id=?", (d["id"],))
        results.append({"device": d["id"][:8], "result": code})
    return {"sent": sum(r["result"] == "OK" for r in results), "devices": len(devices), "results": results}


def notify_event(db, payload):
    """controller.notify() 에서 기존 웹훅과 '함께' 부른다(대체 아님). 백그라운드 스레드."""
    kind = payload.get("type")
    ref = payload.get("id") or payload.get("call_id")
    if kind not in KIND_LABEL or not ref:
        if kind == "collector_needs_human":
            ref = "nh-" + _h("%s|%s|%s" % (payload.get("collector"), payload.get("case_no"), payload.get("at", "")))[:20]
        else:
            return
    threading.Thread(target=lambda: _safe_push(db, ref, kind, payload.get("collector")), daemon=True).start()


def _safe_push(db, ref, kind, collector):
    try:
        push(db, ref, kind, collector)
    except Exception as exc:  # 알림 실패가 관제기 본업을 멈추지 않게
        print("hc push error", type(exc).__name__)


# ---------------------------------------------------------------------------
# 기기 인증 (사람호출 PWA)
def _device(handler, con):
    raw = handler.headers.get("X-HC-Device", "")
    m = re.fullmatch(r"([0-9a-f]{32})\.([A-Za-z0-9_-]{30,80})", raw)
    if not m:
        return None
    r = con.execute("SELECT * FROM hc_devices WHERE id=? AND active=1", (m.group(1),)).fetchone()
    if not r or r["expires_at"] <= int(time.time()) or not hmac.compare_digest(r["secret_hash"], _h(m.group(2))):
        return None
    con.execute("UPDATE hc_devices SET last_seen=? WHERE id=?", (int(time.time()), r["id"]))
    return r


def _https_ok(handler):
    import ipaddress
    import ssl
    try:
        loopback = ipaddress.ip_address(handler.client_address[0]).is_loopback
    except ValueError:
        loopback = False
    proxy = (os.environ.get("CONTROLLER_TRUSTED_HTTPS_PROXY") == "1" and loopback
             and handler.headers.get("X-Forwarded-Proto", "").lower() == "https")
    local = loopback and not handler.headers.get("X-Forwarded-For") and not handler.headers.get("Forwarded")
    return isinstance(handler.connection, ssl.SSLSocket) or proxy or local


def _login(handler, con, body, admin_token):
    ip = handler.client_address[0]
    now = int(time.time())
    with _lock:
        fails = [t for t in _login_fail.get(ip, []) if now - t < 900]
        _login_fail[ip] = fails
    if len(fails) >= 5:
        return 429, {"ok": False, "error": "로그인 실패가 많아 15분 동안 막혔습니다."}
    tok = body.get("admin_token")
    if not admin_token or not isinstance(tok, str) or not hmac.compare_digest(tok, admin_token):
        with _lock:
            _login_fail.setdefault(ip, []).append(now)
        return 403, {"ok": False, "error": "관리인 열쇠가 맞지 않습니다."}
    label = re.sub(r"[^\w가-힣 .-]", "", str(body.get("label") or "휴대폰"))[:40] or "휴대폰"
    did, secret = secrets.token_hex(16), secrets.token_urlsafe(32)
    con.execute("INSERT INTO hc_devices(id,user_id,label,secret_hash,created_at,last_seen,expires_at,active) "
                "VALUES(?,?,?,?,?,?,?,1)", (did, admin_user(), label, _h(secret), now, now, now + DEVICE_DAYS * 86400))
    return 200, {"ok": True, "device": did + "." + secret, "device_id": did,
                 "expires_at": now + DEVICE_DAYS * 86400, "note": "이 기기 열쇠는 이 화면에만 한 번 보입니다."}


def _shot_b64(shots_dir, name):
    if name and re.fullmatch(r"[0-9a-f]{16}\.jpg", name) and (shots_dir / name).is_file():
        return base64.b64encode((shots_dir / name).read_bytes()).decode()
    return None


def _age_seconds(created_at):
    try:
        import datetime
        t = datetime.datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=datetime.timezone.utc)
        return time.time() - t.timestamp()
    except ValueError:
        return 10 ** 9


def _calls(con, shots_dir, cid=None):
    q = "SELECT * FROM calls WHERE kind IN ('escalation','ask')"
    args = []
    if cid:
        q += " AND id=?"
        args.append(cid)
    else:
        q += " AND status='pending' ORDER BY created_at DESC LIMIT 30"
    out = []
    for r in con.execute(q, args):
        d = {k: r[k] for k in ("id", "kind", "name", "created_at", "status", "reason", "goal", "map_w", "map_h")}
        d["version"] = r["created_at"]
        d["expired"] = _age_seconds(r["created_at"]) > ANSWER_WINDOW_SECONDS
        if cid and r["status"] == "pending":
            d["image_jpeg_b64"] = _shot_b64(shots_dir, r["shot"])
        out.append(d)
    return out


def _tickets(cid=None):
    """#64 의 sync_tickets 호출(읽기 전용). 응답 쓰기는 기존 콘솔(shared_hitl) 몫."""
    path = os.environ.get("CENTRAL_DB_PATH", "")
    if not path or not Path(path).is_absolute() or not Path(path).is_file():
        return []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=3)
        con.row_factory = sqlite3.Row
        with closing(con):
            q = ("SELECT t.call_id,t.status,t.reason,t.source_app,t.expires_at,c.collector,"
                 + ("t.screenshot_base64,t.screen_resolution,c.screen_id " if cid else "NULL AS screenshot_base64,NULL AS screen_resolution,NULL AS screen_id ")
                 + "FROM sync_tickets t JOIN controller_human_calls c USING(call_id) ")
            rows = con.execute(q + ("WHERE t.call_id=?" if cid else "WHERE t.status='PENDING' LIMIT 30"), (cid,) if cid else ())
            return [{"id": r["call_id"], "kind": "ticket", "name": r["collector"], "status": r["status"],
                     "reason": r["reason"], "source_app": r["source_app"], "expires_at": r["expires_at"],
                     "screen_id": r["screen_id"], "screen_resolution": json.loads(r["screen_resolution"]) if r["screen_resolution"] else None,
                     "image_png_b64": r["screenshot_base64"] if cid and r["status"] == "PENDING" else None,
                     "answer_here": False} for r in rows]
    except sqlite3.Error:
        return []


def _answer(handler, con, dev, cid, body, shots_dir):
    rows = _calls(con, shots_dir, cid)
    if not rows:
        return 404, {"ok": False, "error": "이 호출은 여기서 답할 수 없습니다(기존 콘솔 티켓이거나 없음)."}
    c = rows[0]
    if c["status"] != "pending":
        return 409, {"ok": False, "error": "이미 처리된 호출입니다(중복 응답 거부).", "status": c["status"]}
    if body.get("version") != c["version"]:
        return 409, {"ok": False, "error": "화면이 바뀌었습니다. 새 화면을 받아 다시 고르세요."}
    if c["expired"]:
        return 409, {"ok": False, "error": "15분이 지나 이 화면에는 클릭을 보내지 않습니다. 현장 확인이 필요합니다."}
    decision = body.get("decision")
    ans = {"decision": decision, "note": "사람호출 PWA"}
    if decision == "action":
        a = body.get("action") or {}
        x, y = a.get("x"), a.get("y")
        if a.get("action") != "CLICK" or not isinstance(x, int) or not isinstance(y, int) \
                or not (0 <= x < c["map_w"]) or not (0 <= y < c["map_h"]):
            return 400, {"ok": False, "error": "화면 안의 한 자리만 클릭으로 보낼 수 있습니다."}
        ans["action"] = {"action": "CLICK", "x": x, "y": y, "reason": "사람호출 PWA 지정"}
    elif decision == "type":
        ans["text"] = body.get("text")        # 기존 규칙: 메모리에만, 기록·로그 없음
    elif decision not in ("retry", "skip", "human", "stop"):
        return 400, {"ok": False, "error": "알 수 없는 응답"}
    con.commit()  # 기기 확인 기록의 쓰기 잠금을 먼저 풀어야 기존 응답 함수(별도 연결)가 막히지 않는다
    handler._store_answer(cid, ans, "hc:" + dev["id"][:8])
    return 200, {"ok": True, "status": "answered"}


# ---------------------------------------------------------------------------
STATIC = {"index.html": "text/html; charset=utf-8", "app.js": "text/javascript; charset=utf-8",
          "manifest.webmanifest": "application/manifest+json", "icon.svg": "image/svg+xml",
          "firebase-messaging-sw.js": "text/javascript; charset=utf-8"}


def _static(handler, name):
    if name == "":
        name = "index.html"
    if name not in STATIC:
        return False
    try:
        data = (PWA_DIR / name).read_bytes()
    except OSError:
        return False
    if name == "firebase-messaging-sw.js":
        data = data.replace(b"__FIREBASE_CONFIG__", json.dumps(web_config() or {}).encode())
    handler.send_response(200)
    handler.send_header("Content-Type", STATIC[name])
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-store" if name in ("firebase-messaging-sw.js", "index.html", "app.js") else "max-age=3600")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.send_header("Referrer-Policy", "no-referrer")
    if name == "firebase-messaging-sw.js":
        handler.send_header("Service-Worker-Allowed", "/hc/")
    handler.end_headers()
    handler.wfile.write(data)
    return True


def route(handler, method, p, q, db, admin_token, shots_dir):
    """controller._route 에서 부른다. 처리했으면 True."""
    if p == "/hc" and method == "GET":
        # 관제기 라우터는 끝의 '/' 를 지우므로 원래 주소로 판단한다
        if urllib.parse.urlparse(handler.path).path.endswith("/"):
            return _static(handler, "")
        handler.send_response(302)
        handler.send_header("Location", "/hc/")
        handler.end_headers()
        return True
    if p.startswith("/hc/"):
        return method == "GET" and _static(handler, p[4:])
    if not p.startswith("/api/hc/"):
        return False
    if p == "/api/hc/config" and method == "GET":
        return handler._json(200, {"ok": True, "version": VERSION, "firebase": web_config(),
                                   "push_configured": fcm().configured and web_config() is not None}) or True
    if not _https_ok(handler):
        return handler._json(403, {"ok": False, "error": "HTTPS 로만 사용할 수 있습니다."}) or True
    with closing(db()) as con, con:
        ensure(con)
        if p == "/api/hc/login" and method == "POST":
            code, out = _login(handler, con, handler._body(), admin_token)
            return handler._json(code, out) or True
        dev = _device(handler, con)
        if dev is None:
            return handler._json(401, {"ok": False, "error": "기기 로그인이 필요합니다."}) or True
        if p == "/api/hc/me" and method == "GET":
            log = [dict(r) for r in con.execute("SELECT at,ref,ok,code FROM hc_push_log WHERE device_id=? ORDER BY id DESC LIMIT 5", (dev["id"],))]
            return handler._json(200, {"ok": True, "device_id": dev["id"], "label": dev["label"], "has_token": bool(dev["fcm_token"]),
                                       "push_state": dev["push_state"], "expires_at": dev["expires_at"], "recent_push": log}) or True
        if p == "/api/hc/token" and method == "POST":
            tok = handler._body().get("fcm_token")
            if not isinstance(tok, str) or not 20 <= len(tok) <= 4096 or not re.fullmatch(r"[\w:.-]+", tok):
                return handler._json(400, {"ok": False, "error": "FCM 토큰 형식 오류"}) or True
            # 같은 토큰이 다른 기기 행에 있으면 그쪽에서 지운다(한 휴대폰 = 한 수신 대상)
            con.execute("UPDATE hc_devices SET fcm_token=NULL, token_hash=NULL WHERE token_hash=? AND id<>?", (_h(tok), dev["id"]))
            con.execute("UPDATE hc_devices SET fcm_token=?, token_hash=?, push_state='REGISTERED' WHERE id=?", (tok, _h(tok), dev["id"]))
            return handler._json(200, {"ok": True}) or True
        if p == "/api/hc/logout" and method == "POST":
            con.execute("UPDATE hc_devices SET active=0, fcm_token=NULL, token_hash=NULL WHERE id=?", (dev["id"],))
            return handler._json(200, {"ok": True}) or True
        if p == "/api/hc/calls" and method == "GET":
            return handler._json(200, {"ok": True, "calls": _calls(con, shots_dir), "tickets": _tickets()}) or True
        m = re.fullmatch(r"/api/hc/calls/([0-9a-f]{16}|[0-9a-f-]{36})(/answer)?", p)
        if m and method == "GET" and not m.group(2):
            rows = _calls(con, shots_dir, m.group(1)) or _tickets(m.group(1))
            if not rows:
                return handler._json(404, {"ok": False, "error": "호출을 찾을 수 없습니다."}) or True
            return handler._json(200, {"ok": True, "call": rows[0], "console_url": os.environ.get("HUMAN_CALL_CONSOLE_URL", "")}) or True
        if m and method == "POST" and m.group(2):
            code, out = _answer(handler, con, dev, m.group(1), handler._body(), shots_dir)
            return handler._json(code, out) or True
    if p == "/api/hc/test" and method == "POST":
        out = push(db, "test-" + secrets.token_hex(6), "test", "시험", only_device=dev["id"], test=True)
        return handler._json(200, {"ok": True, **out}) or True
    return handler._json(404, {"ok": False}) or True


# ---------------------------------------------------------------------------
def _cli(argv):
    import argparse
    sys.path.insert(0, str(HERE))
    import controller
    ap = argparse.ArgumentParser(description="BIDGUARD 사람호출 FCM 도구")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="FCM 설정·등록 기기 확인(토큰 미표시)")
    t = sub.add_parser("test-push", help="지정한 기기 한 대에만 시험 알림")
    t.add_argument("--device", required=True, help="기기 ID(앞 8자리 이상)")
    r = sub.add_parser("revoke", help="기기 로그인·알림 끊기")
    r.add_argument("--device", required=True)
    a = ap.parse_args(argv)
    controller.init()
    with closing(controller.db()) as con, con:
        ensure(con)
        rows = [dict(x) for x in con.execute("SELECT id,user_id,label,active,expires_at,push_state,fcm_token IS NOT NULL AS has_token FROM hc_devices ORDER BY created_at")]
    if a.cmd == "status":
        print(json.dumps({"fcm_server_configured": fcm().configured, "web_config": web_config() is not None,
                          "receiver_user": admin_user(),
                          "devices": [{**d, "id": d["id"][:8]} for d in rows]}, ensure_ascii=False, indent=1))
        return 0
    match = [d for d in rows if d["id"].startswith(a.device) and len(a.device) >= 8]
    if len(match) != 1:
        print("기기를 하나로 특정할 수 없습니다.")
        return 2
    if a.cmd == "revoke":
        with closing(controller.db()) as con, con:
            con.execute("UPDATE hc_devices SET active=0, fcm_token=NULL, token_hash=NULL WHERE id=?", (match[0]["id"],))
        print("끊었습니다:", match[0]["id"][:8])
        return 0
    out = push(controller.db, "test-" + secrets.token_hex(6), "test", "시험", only_device=match[0]["id"], test=True)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out["sent"] == 1 else 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
