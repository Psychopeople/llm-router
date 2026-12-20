from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from .submissions import submitted, before_grading, remote_source


class Reader(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.d=root/"survey05n"/"runs"/"adaptive"/"example"
        self.d.mkdir(parents=True)
        (root/"cases.json").write_text(json.dumps([{"id":"other"},{"id":"example"}]))
        self.session=sha256(b"survey05n/adaptive/example").hexdigest()[:32]
        self.base={"id":"example","session":self.session,"status":"Submitted"}
        self.record={"policy":"adaptive","session":self.session,"calibration_id":"1"*32}
        self.path=self.d/"generated.json"
        self.path.write_text(json.dumps(self.base))
        self.attempts=self.d/"attempts.jsonl"
        self.attempts.write_text(json.dumps(self.record))

    def test_replay_and_billing_only_meet_after_grade(self):
        expected=dict(self.base,arm="adaptive",index=1,ids=["1"*32])
        self.assertEqual(submitted(self.path),expected)
        from contextlib import chdir
        with chdir(self.d.parents[2]):
            self.assertEqual(submitted(Path("runs/adaptive/example/generated.json")),expected)
        (self.d/"done.json").write_text("not readable as a grade")
        (self.d/"verification.log").write_text("this file must not be parsed")
        self.assertEqual(submitted(self.path),expected)
        row=dict(expected,resolved=1,verify_s=15.2,estimated_nano=109)
        self.assertEqual(before_grading(row),expected)
        row["resolved"]=0
        self.assertEqual(before_grading(row),expected)
        self.assertNotEqual(before_grading(dict(row,ids=["2"*32])),expected)

    def test_missing_or_cross_session_evidence(self):
        for extra in ({"id":"other"},{"session":"other"},{"result":"PASSED"},{"passed":0},
                      {"ids":["x"]},{"resolved":0},{"estimated_nano":1}):
            with self.subTest(extra=extra),self.assertRaises(ValueError):
                self.path.write_text(json.dumps(dict(self.base,**extra)))
                submitted(self.path)
        self.path.write_text(json.dumps(self.base))
        for batch in ([],[self.record]*2,[dict(self.record,policy="mom")],
                      [dict(self.record,session="stale")],[dict(self.record,calibration_id="none")]):
            with self.subTest(attempts=batch),self.assertRaises(ValueError):
                self.attempts.write_text("\n".join(map(json.dumps,batch)))
                submitted(self.path)

    def test_embedded_collectors_run_without_a_checkout(self):
        for module in ("direct_input","stage_replay","native_turns","lite_trace","replay","openings","snapshot"):
            with self.subTest(module=module):
                code=remote_source(Path(__file__).with_name(module+".py"))
                scope=dict(__package__=None,__name__=module)
                exec(compile(code,module,"exec"),scope)
                self.assertEqual(scope["submitted"](self.path),submitted(self.path))
                if module not in ("openings","snapshot"):self.assertNotIn("done.json",code)
