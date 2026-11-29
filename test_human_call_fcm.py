"""사람호출 FCM·PWA 시험 (오프라인). 가짜 기기·가짜 FCM 응답·시험 전용 RSA 키만 사용."""
import base64
import importlib
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 64


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class FakeFCM:
    configured = True

    def __init__(self):
        self.sent, self.reply = [], "OK"

    def send(self, token, title, body, link, ref):
        self.sent.append({"token": token, "title": title, "body": body, "link": link, "ref": ref})
        return self.reply


class FCMClientTests(unittest.TestCase):
    def setUp(self):
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.primitives import serialization
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        self.pub = key.public_key()
        self.tmp = tempfile.TemporaryDirectory()
        self.file = os.path.join(self.tmp.name, "sa.json")
        with open(self.file, "w") as f:
            json.dump({"project_id": "test-proj", "client_email": "svc@test-proj.iam.example", "private_key": pem}, f)
        import human_call_fcm
        self.m = human_call_fcm
        self.calls = []

    def tearDown(self):
        self.tmp.cleanup()

    def opener(self, replies):
        def op(url, data, headers):
            self.calls.append((url, data, headers))
            if "oauth2" in url:
                return 200, json.dumps({"access_token": "ya29.test", "expires_in": 3600}).encode()
            return replies.pop(0)
        return op

    def test_jwt_signed_token_cached_and_payload_has_no_reason(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        c = self.m.FCM(self.file, opener=self.opener([(200, b"{}"), (200, b"{}")]), sleep=lambda s: None)
        self.assertTrue(c.configured)
        self.assertEqual(c.send("tok-A", self.m.TITLE, "수집기 c1 · 관리인 호출 · 눌러서 확인", "/hc/#call=x", "x"), "OK")
        self.assertEqual(c.send("tok-A", self.m.TITLE, "b", "/hc/#call=y", "y"), "OK")
        auth = [x for x in self.calls if "oauth2" in x[0]]
        self.assertEqual(len(auth), 1, "OAuth 토큰은 재사용")
        assertion = dict(p.split("=", 1) for p in auth[0][1].decode().split("&"))["assertion"]
        h, b, s = assertion.split(".")
        pad = lambda x: x + "=" * (-len(x) % 4)
        self.pub.verify(base64.urlsafe_b64decode(pad(s)), (h + "." + b).encode(), padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(base64.urlsafe_b64decode(pad(b)))
        self.assertEqual(claims["scope"], self.m.FCM_SCOPE)
        url, data, headers = self.calls[1]
        self.assertEqual(url, "https://fcm.googleapis.com/v1/projects/test-proj/messages:send")
        msg = json.loads(data)["message"]
        self.assertEqual(msg["webpush"]["headers"]["Urgency"], "high")
        self.assertEqual(set(msg["data"]), {"ref", "link"})

    def test_invalid_token_and_retry(self):
        c = self.m.FCM(self.file, opener=self.opener([(404, b'{"error":{"status":"NOT_FOUND","details":[{"errorCode":"UNREGISTERED"}]}}')]), sleep=lambda s: None)
        self.assertEqual(c.send("t", "a", "b", "l", "r"), "INVALID_TOKEN")
        c2 = self.m.FCM(self.file, opener=self.opener([(503, b""), (503, b""), (503, b"")]), sleep=lambda s: None)
        self.assertEqual(c2.send("t", "a", "b", "l", "r"), "FAILED_503")
        c3 = self.m.FCM(self.file, opener=self.opener([(500, b""), (200, b"{}")]), sleep=lambda s: None)
        self.assertEqual(c3.send("t", "a", "b", "l", "r"), "OK")

    def test_not_configured_without_absolute_file(self):
        self.assertFalse(self.m.FCM("relative.json").configured)
        self.assertEqual(self.m.FCM("").send("t", "a", "b", "l", "r"), "NOT_CONFIGURED")


class HumanCallPWATests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ["CONTROLLER_DATA"] = cls.tmp.name
        os.environ["CONTROLLER_ADMIN_TOKEN"] = "adm-test-token"
        os.environ["HUMAN_CALL_ADMIN_ID"] = "manager-test"
        cfg = os.path.join(cls.tmp.name, "web.json")
        with open(cfg, "w") as f:
            json.dump({"apiKey": "AIza-test", "projectId": "test-proj", "messagingSenderId": "1", "appId": "1:1:web:1", "vapidKey": "BPtest"}, f)
        os.environ["FCM_WEB_CONFIG_FILE"] = cfg
        os.environ.pop("CONTROLLER_AI", None)
        import controller
        import human_call_fcm
        cls.c = importlib.reload(controller)
        cls.f = human_call_fcm
        cls.c.init()
        cls.fake = FakeFCM()
        cls.f._fcm = cls.fake
        port = free_port()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", port), cls.c.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % port
        cls.key = "synthetic-device-key-hc1-AAAAA"
        with cls.c.db() as con:
            con.execute("INSERT INTO collectors(name,type,status,first_seen,token_hash) VALUES('hc1','control','approved',?,?)",
                        (cls.c.now(), cls.c.th(cls.key)))

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.tmp.cleanup()

    def req(self, path, body=None, dev=None, headers=None, raw=False):
        h = {"Content-Type": "application/json", **(headers or {})}
        if dev:
            h["X-HC-Device"] = dev
        r = Request(self.base + path, data=json.dumps(body).encode() if body is not None else None, headers=h,
                    method="POST" if body is not None else "GET")
        try:
            with urlopen(r, timeout=5) as resp:
                data = resp.read()
                return resp.status, (data if raw else json.loads(data or b"{}"))
        except HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def login(self, label="시험폰"):
        st, d = self.req("/api/hc/login", {"admin_token": "adm-test-token", "label": label})
        self.assertEqual(st, 200)
        return d["device"]

    def new_call(self):
        st, d = self.req("/api/escalations", {"name": "hc1", "reason": "알 수 없는 팝업", "goal": "확인 누르기",
                                              "image_jpeg_b64": base64.b64encode(JPEG).decode(), "map_size": [192, 108], "phone": True},
                         headers={"X-Collector-Token": self.key})
        self.assertEqual(st, 200)
        return d["id"]

    def wait_push(self, ref, n=1):
        for _ in range(50):
            if sum(1 for s in self.fake.sent if s["ref"] == ref) >= n:
                return
            time.sleep(0.05)

    def test_01_static_pwa_and_config(self):
        st, sw = self.req("/hc/firebase-messaging-sw.js", raw=True)
        self.assertEqual(st, 200)
        self.assertIn(b'"projectId": "test-proj"', sw)
        self.assertNotIn(b"__FIREBASE_CONFIG__", sw)
        st, page = self.req("/hc/", raw=True)
        self.assertEqual(st, 200)
        self.assertIn("BIDGUARD 사람호출".encode(), page)
        self.assertNotIn(b"innerHTML", open(os.path.join(os.path.dirname(__file__), "hc_pwa", "app.js"), "rb").read())
        st, man = self.req("/hc/manifest.webmanifest", raw=True)
        self.assertEqual(json.loads(man)["scope"], "/hc/")
        st, d = self.req("/api/hc/config")
        self.assertEqual(d["firebase"]["vapidKey"], "BPtest")

    def test_02_login_rules(self):
        self.assertEqual(self.req("/api/hc/me")[0], 401)
        self.assertEqual(self.req("/api/hc/me", dev="0" * 32 + "." + "x" * 40)[0], 401)
        dev = self.login()
        st, d = self.req("/api/hc/me", dev=dev)
        self.assertEqual((st, d["has_token"]), (200, False))
        with self.c.db() as con:
            row = con.execute("SELECT secret_hash FROM hc_devices WHERE id=?", (dev.split(".")[0],)).fetchone()
        self.assertNotIn(dev.split(".")[1], row["secret_hash"], "기기 비밀값 원문 저장 안 함")

    def test_03_lock_after_five_wrong_tokens(self):
        self.f._login_fail.clear()
        for _ in range(5):
            self.assertEqual(self.req("/api/hc/login", {"admin_token": "wrong"})[0], 403)
        self.assertEqual(self.req("/api/hc/login", {"admin_token": "adm-test-token"})[0], 429)
        self.f._login_fail.clear()

    def test_04_push_on_new_call_only_to_registered_devices_once(self):
        dev = self.login("푸시폰")
        self.assertEqual(self.req("/api/hc/token", {"fcm_token": "fake-fcm-token:APA91" + "b" * 30}, dev=dev)[0], 200)
        cid = self.new_call()
        self.wait_push(cid)
        sent = [s for s in self.fake.sent if s["ref"] == cid]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["title"], "BIDGUARD 관제기 — 수집기 사용자 확인 요청")
        self.assertNotIn("팝업", sent[0]["body"], "사유는 푸시에 싣지 않음")
        self.assertTrue(sent[0]["link"].endswith("/hc/#call=" + cid))
        self.f.push(self.c.db, cid, "collector_manager_call", "hc1")
        self.assertEqual(sum(1 for s in self.fake.sent if s["ref"] == cid), 1, "같은 호출 중복 알림 없음")
        with self.c.db() as con:
            logs = [dict(r) for r in con.execute("SELECT * FROM hc_push_log")]
        self.assertFalse(any("fake-fcm-token" in json.dumps(l) for l in logs), "로그에 토큰 없음")

    def test_05_test_push_goes_only_to_this_device(self):
        a, b = self.login("A"), self.login("B")
        self.req("/api/hc/token", {"fcm_token": "tok-A:" + "a" * 30}, dev=a)
        self.req("/api/hc/token", {"fcm_token": "tok-B:" + "b" * 30}, dev=b)
        before = len(self.fake.sent)
        st, d = self.req("/api/hc/test", {}, dev=a)
        self.assertEqual((st, d["sent"], d["devices"]), (200, 1, 1))
        new = self.fake.sent[before:]
        self.assertEqual([s["token"][:5] for s in new], ["tok-A"])
        self.assertEqual(new[0]["title"], "BIDGUARD 관제기 — 수집기 사용자 확인 요청 (시험)")

    def test_06_answer_bound_to_version_pending_and_range(self):
        dev = self.login("응답폰")
        cid = self.new_call()
        st, d = self.req("/api/hc/calls/" + cid, dev=dev)
        call = d["call"]
        self.assertIsNotNone(call["image_jpeg_b64"])
        self.assertEqual(self.req("/api/hc/calls/%s/answer" % cid, {"version": "old", "decision": "retry"}, dev=dev)[0], 409)
        self.assertEqual(self.req("/api/hc/calls/%s/answer" % cid, {"version": call["version"], "decision": "action",
                                                                     "action": {"action": "CLICK", "x": 500, "y": 5}}, dev=dev)[0], 400)
        self.assertEqual(self.req("/api/hc/calls/%s/answer" % cid, {"version": call["version"], "decision": "erase"}, dev=dev)[0], 400)
        st, d = self.req("/api/hc/calls/%s/answer" % cid, {"version": call["version"], "decision": "action",
                                                          "action": {"action": "CLICK", "x": 40, "y": 30}}, dev=dev)
        self.assertEqual(st, 200)
        self.assertEqual(self.req("/api/hc/calls/%s/answer" % cid, {"version": call["version"], "decision": "retry"}, dev=dev)[0], 409, "중복 응답 거부")
        # 기존 경로: 수집기가 폴링해 같은 클릭을 받는다
        r = Request(self.base + "/api/escalations/%s?name=hc1" % cid, headers={"X-Collector-Token": self.key})
        with urlopen(r) as resp:
            poll = json.loads(resp.read())
        self.assertEqual((poll["status"], poll["action"]["action"], poll["action"]["x"]), ("answered", "CLICK", 40))
        with self.c.db() as con:
            who = con.execute("SELECT answered_by FROM calls WHERE id=?", (cid,)).fetchone()[0]
        self.assertTrue(who.startswith("hc:"))

    def test_07_expired_call_refuses_click(self):
        dev = self.login("만료폰")
        cid = self.new_call()
        with self.c.db() as con:
            con.execute("UPDATE calls SET created_at='2020-01-01T00:00:00+00:00' WHERE id=?", (cid,))
        call = self.req("/api/hc/calls/" + cid, dev=dev)[1]["call"]
        self.assertTrue(call["expired"])
        st, d = self.req("/api/hc/calls/%s/answer" % cid, {"version": call["version"], "decision": "retry"}, dev=dev)
        self.assertEqual(st, 409)

    def test_08_logout_revokes(self):
        dev = self.login("해제폰")
        self.assertEqual(self.req("/api/hc/logout", {}, dev=dev)[0], 200)
        self.assertEqual(self.req("/api/hc/me", dev=dev)[0], 401)

    def test_09_existing_webhook_path_untouched(self):
        sent = []
        orig = self.c.NOTIFY_URL
        self.assertEqual(orig, os.environ.get("NOTIFY_URL", ""), "NOTIFY_URL 설정 방식 그대로")
        src = open(os.path.join(os.path.dirname(__file__), "controller.py"), encoding="utf-8").read()
        self.assertIn("urlopen(req, timeout=10).read()", src, "기존 웹훅 전송 코드 보존")
        self.assertIn("human_call_fcm.notify_event(db, payload)", src)


if __name__ == "__main__":
    unittest.main()
