import json
import tempfile
import unittest
from pathlib import Path
from relay03_start import merged, DEVICE
from controller_recovery import stage03

class Registration(unittest.TestCase):
    def test_registration(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)/'private'
            stage03(folder)
            path = folder/'collector03.entry.json'
            before = json.dumps({'grok':'test-only','second':'other'})
            after = merged(before, path)
            self.assertEqual(merged(after, path), after)
            data = json.loads(after)
            token = data.pop(DEVICE)
            self.assertEqual(data, json.loads(before))
            for bad in ('{}', '{"x":"a","x":"b"}', json.dumps({'grok':token}),
                        json.dumps({DEVICE:'different'})):
                with self.assertRaises(ValueError):
                    merged(bad, path)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                merged(before, path)
