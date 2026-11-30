import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import controller


class ReceivedFilesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.inbox = Path(tmp.name) / "inbox #1.sqlite"
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"CONTROLLER_RELAY_INBOX": str(self.inbox)}).start()
        patch.object(controller, "ADMIN_TOKEN", "test-admin").start()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), controller.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}/api/admin/received-files"

    def get(self, suffix="", token="test-admin"):
        try:
            with urlopen(Request(self.base + suffix, headers={"X-Admin-Token": token}), timeout=5) as response:
                return response.status, response.headers, response.read()
        except HTTPError as error:
            with error:
                return error.code, error.headers, error.read()

    def test_existing_rows_and_pagination(self):
        sample = "사건번호,물건번호\n시험-1,1\n".encode()
        digest = hashlib.sha256(sample).hexdigest()
        with closing(sqlite3.connect(self.inbox)) as db, db:
            db.execute("CREATE TABLE inbox (device TEXT, digest TEXT, name TEXT, data BLOB, PRIMARY KEY(device,digest))")
            db.executemany("INSERT INTO inbox VALUES (?,?,?,?)",
                           [(f"device-{i}", digest, "법원목록.csv", sample) for i in range(51)])
        self.assertEqual(self.get(token="collector")[0], 403)
        status, _, body = self.get()
        self.assertEqual(status, 200)
        page = json.loads(body)
        self.assertEqual(len(page["files"]), 50)
        tail = json.loads(self.get("?before=" + page["next_before"])[2])
        self.assertEqual([row["id"] for row in tail["files"]], ["1"])
        self.assertIsNone(tail["next_before"])
        suffix = "/1/" + digest
        self.assertEqual(self.get(suffix, token="collector")[0], 403)
        status, headers, data = self.get(suffix)
        self.assertEqual((status, data), (200, sample))
        self.assertIn("filename*=UTF-8''", headers["Content-Disposition"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(self.get("/999/" + digest)[0], 404)
        self.assertEqual(self.get("?before=-1")[0], 400)
        with closing(sqlite3.connect(self.inbox)) as db, db:
            db.execute("UPDATE inbox SET data=? WHERE rowid=1", (b"damaged",))
        self.assertEqual(self.get(suffix)[0], 500)

    def test_missing_inbox_does_not_create_empty_database(self):
        self.assertEqual(self.get()[0], 503)
        self.assertFalse(self.inbox.exists())
