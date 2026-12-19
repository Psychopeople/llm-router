import concurrent.futures as cf
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from hashlib import sha256
import unittest
from .serial import SingleSlot, entry


class SlotTest(unittest.TestCase):
    def test_only_one_slot(self):
        first=threading.Event()
        release=threading.Event()
        second=threading.Event()
        def occupy():
            first.set()
            release.wait(2)
        normal=cf.ThreadPoolExecutor
        with SingleSlot(4) as jobs:
            a=jobs.submit(occupy)
            self.assertTrue(first.wait(1))
            b=jobs.submit(second.set)
            self.assertFalse(second.wait(.05))
            release.set()
            a.result(timeout=2)
            b.result(timeout=2)
            self.assertTrue(second.is_set())
        self.assertIs(cf.ThreadPoolExecutor,normal)

    def test_only_approved_worker_entry_points(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)/"survey05n"
            root.mkdir()
            (root/"node-id").write_text("4")
            (root/"run05.py").write_bytes(b"scheduler")
            with patch("survey.serial.FROZEN",sha256(b"scheduler").hexdigest()), \
                 patch("survey.serial.EXTRA",sha256(b"adapter").hexdigest()):
                self.assertEqual(entry(root,["4"]),"run05.py")
                for args in ([],["2"],["0"],["4","0"]):
                    with self.assertRaises(RuntimeError):entry(root,args)
                (root/"node-id").write_text("0")
                (root/"queue.json").write_text("[4,39]")
                (root/"vela_extra.py").write_bytes(b"adapter")
                with self.assertRaises(RuntimeError):entry(root,["0"])
                (root/"review-39/not-sent").mkdir(parents=True)
                (root/"review-39/not-sent/attempts.jsonl").touch()
                (root/"review-39/not-sent.log").touch()
                self.assertEqual(entry(root,["0"]),"vela_extra.py")
                for name in ("pause","stop"):
                    (root/name).touch()
                    with self.assertRaises(RuntimeError):entry(root,["0"])
                    (root/name).unlink()
                for name,new in (("queue.json",b"[39,4]"),("run05.py",b"x"),("vela_extra.py",b"x")):
                    original=(root/name).read_bytes()
                    (root/name).write_bytes(new)
                    with self.assertRaises(RuntimeError):entry(root,["0"])
                    (root/name).write_bytes(original)
