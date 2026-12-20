from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from . import safe_drain as guard


class ChannelLifetime(unittest.TestCase):
    def test_export_is_fresh_and_trackable(self):
        with tempfile.TemporaryDirectory() as home:
            dst = Path(home)/"variant"
            guard.export(dst)
            pins = json.loads((dst/"drain-provenance.json").read_bytes())
            for filename, text in guard.original().items():
                self.assertEqual(pins[filename]["original"], sha256(text.encode()).hexdigest())
                stored = (dst/filename).read_bytes()
                self.assertEqual(pins[filename]["guarded"],sha256(stored).hexdigest())
                self.assertNotEqual(text, stored.decode())
            with self.assertRaises(FileExistsError):
                guard.export(dst)

    def test_only_shutdown_logic_changes(self):
        src = guard.original()
        new = guard.adapt(src)
        self.assertEqual(src["channel.py"].split('    while not Path("stop")')[0],
                         new["channel.py"].split("    # Only the scheduler")[0])
        self.assertEqual(src["run05.py"].split("def pipeline")[0],new["run05.py"].split("def pipeline")[0])
        self.assertIn("or stop.exists():",new["run05.py"])
        self.assertIn("os.getppid()==owner",new["channel.py"])
        self.assertIn('with open("defer.lock"',new["run05.py"])
        for file in src:
            wrong = dict(src)
            wrong[file] += src[file]
            with self.assertRaises(ValueError):
                guard.adapt(wrong)
