import base64
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from cryptography.fernet import Fernet

import human_call_bridge as bridge
import shared_hitl


class Handler:
    name = "collector-a"

    def _collector_ok(self, con, identity):
        return True if identity == self.name else None

    def _body(self):
        return self.body

    def _json(self, code, body):
        self.response = code, body


class BridgeTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "hitl.db")
        env = patch.dict(os.environ, CENTRAL_DB_PATH=self.path, HUMAN_CALL_ADMIN_ID="manager",
                         ENCRYPTION_KEY=Fernet.generate_key().decode())
        env.start()
        self.addCleanup(env.stop)
        self.store = shared_hitl.SharedHITL(self.path)
        self.handler = Handler()
        self.call = {"name": "collector-a", "call_id": str(uuid4()), "screen_id": str(uuid4()),
                     "reason": "POPUP", "source_app": "court_auction", "screen_resolution": [20, 30],
                     "screenshot_base64": base64.b64encode(bytes.fromhex("89504e470d0a1a0a0000000d49484452")
                         + struct.pack(">II", 20, 30) + bytes(9)).decode()}

    def call_api(self, method="POST", suffix="", body=None, name="collector-a"):
        from sqlite3 import connect
        self.handler.body = body if body is not None else self.call
        self.assertTrue(bridge.route(self.handler, method, "/api/collector/human-calls" + suffix,
                                     {"name": name}, lambda: connect(":memory:")))
        return self.handler.response

    @property
    def cid(self):
        return self.call["call_id"]

    def test_owner_idempotency_and_receipt(self):
        self.assertEqual(self.call_api()[0], 201)
        self.assertEqual(self.call_api()[0], 200)
        self.assertEqual(len(self.store.pending_calls(user_id="manager")), 1)
        self.assertEqual(self.store.pending_calls(user_id="other"), [])
        self.assertEqual(self.call_api("GET", "/" + self.cid, name="other")[0], 403)
        self.handler.name = "other"
        self.assertEqual(self.call_api("GET", "/" + self.cid, name="other")[0], 404)
        self.handler.name = "collector-a"
        self.assertTrue(self.store.resolve(self.cid, [{"type": "CLICK", "x": 2, "y": 3, "value": None}],
                                           user_id="manager"))
        path = "/" + self.cid
        self.assertEqual(self.call_api(suffix=path + "/claim",
                                       body={**self.call, "screen_id": str(uuid4())})[0], 409)
        self.assertEqual(self.call_api(suffix=path + "/claim")[1]["actions"][0]["x"], 2)
        self.assertEqual(self.call_api(suffix=path + "/claim")[0], 409)
        for _ in range(2):
            self.assertEqual(self.call_api(suffix=path + "/receipt",
                                           body={**self.call, "result": "APPLIED"})[1]["status"], "APPLIED")

    def test_timeout_and_court_cooldown(self):
        self.assertEqual(self.call_api()[0], 201)
        with shared_hitl.database(self.path) as db, db:
            db.execute("UPDATE sync_tickets SET expires_at=unixepoch()-1")
        result = self.call_api("GET", "/" + self.cid)[1]
        self.assertEqual((result["status"], result["failure_reason"]), ("FAILED", "TIMEOUT"))
        self.assertEqual(result["retry_after"] - result["expires_at"], 900)

    def test_security_requires_local_operator(self):
        self.assertEqual(self.call_api(body={**self.call, "reason": "CAPTCHA"})[0], 422)
        self.assertEqual(self.store.pending_calls(user_id="manager"), [])


if __name__ == "__main__":
    unittest.main()
