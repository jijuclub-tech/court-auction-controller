"""Check actual install manifests in an isolated staging directory, no sudo."""
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from install.check_upgrade import check


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parent
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.staged = Path(temp.name)/"stage"
        self.old = Path(temp.name)/"old"
        self.staged.mkdir()
        script = (root/"install/install_controller.sh").read_text()
        self.version = re.search(r'^VERSION="([^"]+)"',script,re.M)[1]
        self.assertLess(script.index('python3 "$STAGE/check_upgrade.py"'),script.index("systemctl stop"))
        self.assertNotIn("-type f -delete",script)
        for name in re.search(r'^FILES="([^"]+)"',script,re.M)[1].split():
            shutil.copy(root/name,self.staged)
        shutil.copytree(self.staged,self.old)

    def test_complete_manifest_then_missing_module(self):
        check(self.old,self.staged,self.version)
        (self.staged/"pico_registry.py").unlink()
        with self.assertRaises(SystemExit):
            check(self.old,self.staged,self.version)

    def test_missing_route_and_tab(self):
        with (self.old/"admin.html").open("a") as doc:
            doc.write('<button data-t="legacy">old</button>')
        with self.assertRaisesRegex(SystemExit,"tabs"):
            check(self.old,self.staged,self.version)
        with (self.old/"controller.py").open("a") as src:
            src.write('\nlegacy = "/api/legacy/keep"\n')
        with self.assertRaisesRegex(SystemExit,"legacy"):
            check(self.old,self.staged,self.version)

    def test_field_install_cannot_lose_mailbox(self):
        (self.old/"collector_mailbox.py").touch()
        (self.staged/"collector_mailbox.py").unlink(missing_ok=True)
        with self.assertRaisesRegex(SystemExit,"collector_mailbox"):
            check(self.old,self.staged,self.version)
