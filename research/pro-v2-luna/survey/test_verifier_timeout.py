"""A verifier timeout is evidence of non-completion, never a test verdict."""
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
import os
import unittest

from .snapshot import verifier_timeout


class Capture(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"survey05n"
        self.d=self.root/"runs"/"adaptive"/"example"
        self.d.mkdir(parents=True)
        self.row=dict(arm="adaptive",index=20,session="x")
        self.log=self.root/"20-adaptive.log"
        self.scheduler=self.root/"run.log"
        self.error=("subprocess.TimeoutExpired: Command '['docker', 'exec', '"+("a"*64)+
                    "', 'bash', '/tests/test.sh']' timed out after 3000 seconds\n")
        self.entry="100 VERIFY 20 adaptive\n"
        self.exit="RuntimeError: review 20-adaptive.log verify (1)\n"
        self.scheduler.write_bytes((self.entry+self.exit).encode())
        self.log.write_bytes(self.error.encode())
        for path in (self.root/"worker05.py",self.root/"20.lease",self.root.parent/"worker_compare.py",
                     *(self.d/f for f in ("generated.json","model.patch","traj.json","attempts.jsonl",
                                          "choices.jsonl","verification.log"))):
            path.write_bytes(b"fixture")
        (self.root/"node-id").write_bytes(b"2")

    def read(self):
        return verifier_timeout(self.root,self.d,self.row)

    def test_captures_only_hashes_without_a_grade_or_write(self):
        before=sorted(self.root.rglob("*"))
        record=self.read()
        self.assertEqual(record["container_sha256"],sha256(b"a"*64).hexdigest())
        self.assertEqual(record["files"]["model.patch"],sha256(b"fixture").hexdigest())
        self.assertEqual((record["reason"],record["limit_s"]),("verifier_timeout",3000))
        self.assertTrue(not set(record).intersection(("reward","passed","required","result","resolved")))
        self.assertEqual(before,sorted(self.root.rglob("*")))

    def test_pending_or_unrelated_scheduler_failure_is_not_an_outcome(self):
        for value in (self.entry,self.entry+"traceback\n",self.entry+self.exit.replace("adaptive","stage")):
            self.scheduler.write_bytes(value.encode())
            self.assertIsNone(self.read())
        self.scheduler.write_bytes((self.entry+self.exit).encode())
        self.log.write_bytes(b"network unreachable\n")
        self.assertIsNone(self.read())

    def test_rejects_mismatched_command_or_second_attempt(self):
        for wrong in (self.error.replace("3000","30"),self.error.replace("/tests/","/tmp/"),
                      self.error.replace("exec","run"),self.error*2):
            with self.subTest(command=wrong),self.assertRaisesRegex(ValueError,"ambiguous"):
                self.log.write_bytes(wrong.encode())
                self.read()
        self.log.write_bytes(self.error.encode())
        self.scheduler.write_bytes((self.entry*2+self.exit).encode())
        with self.assertRaisesRegex(ValueError,"ambiguous"):self.read()

    def test_never_supersede_a_grade_or_sent_feedback(self):
        for p in (self.d/"done.json",self.root/"20.sent",self.d/"verifier"/"reward.txt"):
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(b"0")
            with self.subTest(path=p.name),self.assertRaisesRegex(ValueError,"ambiguous"):self.read()
            p.unlink()
        for v in (b"RESULT: FAILED",b"RESULT: PASSED",b"Required tests: 10",b"Required tests that passed: 5",b""):
            (self.d/"verification.log").write_bytes(v)
            with self.subTest(text=v),self.assertRaisesRegex(ValueError,"ambiguous"):self.read()

    def test_short_interval_or_active_scheduler(self):
        pid=self.root/"run.pid"
        pid.write_text(str(os.getpid()))
        if Path("/proc",str(os.getpid())).exists():
            self.assertIsNone(self.read())
        pid.unlink()
        os.utime(self.log,(1000,1000))
        with self.assertRaisesRegex(ValueError,"premature"):self.read()
