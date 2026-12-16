import os
import unittest
from pathlib import Path

from dynamic.test_evidence import assistant, result
from dynamic.decision import Decisions


class DecisionsTest(unittest.TestCase):
    def start(self, arm):
        folder = Path(__file__).resolve().parents[1] / "local/dynamic04"
        self.router = Decisions(arm, folder, "router.exe" if os.name == "nt" else "router")
        self.addCleanup(self.router.close)
        d = self.router.decide([{"role":"user","content":"problem"}], {})
        self.assertEqual(d["effort"], "low")

    def send(self, command, rc, output):
        return self.router.decide([assistant(command), result(code=rc, output=output)], {})

    def test_ladder(self):
        self.start("ladder")
        self.assertEqual(self.send("rg foo",1,"")["failures"],0)
        self.assertEqual(self.send("cat bad",1,"fail")["effort"],"low")
        self.assertEqual(self.send("cat bad",1,"fail")["effort"],"medium")
        self.assertEqual(self.send("pytest",1,"1 failed in 0.1s")["effort"],"high")
        self.assertEqual(self.send("pytest",0,"1 passed in 0.1s")["effort"],"medium")

    def test_session(self):
        self.start("session")
        self.assertEqual(self.send("ls",0,"ok")["effort"],"low")
        self.assertEqual(self.send("pytest",127,"pytest: command not found")["effort"],"low")
        self.assertEqual(self.send("cat bad",1,"missing file")["effort"],"medium")
        d = self.router.decide([{"role":"user","extra":{"interrupt_type":"FormatError"}}],{})
        self.assertEqual(d["effort"],"medium")
        self.assertEqual(d["evidence"]["calls"],[])
        self.assertEqual(self.send("ls",0,"ok")["effort"],"medium")
        self.assertEqual(self.send("go test ./...",1,"--- FAIL: TestA (0.01s)")["effort"],"high")
        self.assertEqual(self.send("go test ./...",0,"ok  test/pkg  0.01s")["effort"],"medium")

    def test_only_one_move_per_batch(self):
        for arm in ("ladder","session"):
            self.start(arm)
            msgs = [assistant("pytest","cat fail"),result(0,1,"1 failed in 0.1s"),result(1,1,"fail")]
            d = self.router.decide(msgs,{})
            self.assertEqual(d["effort"],"medium")
            self.assertEqual(d["failures"],2)
            self.assertNotIn("output",d["evidence"]["calls"][0])
            self.assertEqual(self.send("echo '1 passed in 0.1s'",0,"1 passed in 0.1s")["tests"],[""])


if __name__=="__main__":
    unittest.main()
