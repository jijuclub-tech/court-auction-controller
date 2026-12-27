"""The controller must recover when silent peers use up every file handle (outage of 2026-12-26)."""
import os
import resource
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
LAUNCH = ("import sys, controller\n"
          "if controller.Handler.timeout: controller.Handler.timeout = 3   # 60 s in service, short here\n"
          "sys.argv = ['controller.py'] + sys.argv[1:]\ncontroller.main()")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(os.path.isdir("/proc/self/fd"), "needs /proc")
class ExhaustionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.port = free_port()
        env = dict(os.environ, CONTROLLER_DATA=self.tmp.name, PYTHONPATH=str(ROOT),
                   CONTROLLER_ADMIN_TOKEN="a" * 40, CONTROLLER_SYNC_TOKEN="s" * 40)
        self.proc = subprocess.Popen(
            [sys.executable, "-c", LAUNCH, "--host", "127.0.0.1", "--port", str(self.port)], env=env,
            cwd=self.tmp.name, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64)))
        for _ in range(50):
            if self.health():
                break
            time.sleep(0.1)

    def tearDown(self):
        self.proc.kill()
        self.proc.wait()
        self.tmp.cleanup()

    def get(self, path, headers=None):
        with urlopen(Request("http://127.0.0.1:%d%s" % (self.port, path), headers=headers or {}), timeout=2) as r:
            return r.status

    def health(self):
        try:
            return self.get("/api/health") == 200
        except OSError:
            return False

    def fds(self):
        return len(os.listdir("/proc/%d/fd" % self.proc.pid))

    def test_recovers_after_silent_connections(self):
        peers = []
        try:
            for _ in range(75):
                s = socket.socket()
                s.settimeout(0.5)
                try:
                    s.connect(("127.0.0.1", self.port))
                except OSError:
                    s.close()
                    break
                peers.append(s)
                time.sleep(0.005)   # listen queue holds only 5
            time.sleep(0.5)
            self.assertFalse(self.health(), "the outage must be reproduced first")
            time.sleep(6)   # peers stay connected and silent
            self.assertTrue(self.health(), "server must drop silent peers and accept again")
        finally:
            for s in peers:
                s.close()

    def test_requests_do_not_accumulate_database_handles(self):
        before = self.fds()
        for _ in range(150):
            self.assertEqual(200, self.get("/api/admin/sync/status", {"X-Admin-Token": "a" * 40}))
        self.assertLessEqual(self.fds(), before + 3)


if __name__ == "__main__":
    unittest.main()
