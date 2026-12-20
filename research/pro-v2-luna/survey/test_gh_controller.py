"""The real AWF controller, with a local conversation, planner and eligibility fixture."""
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import gh_controller as ctrl, gh_pipeline_build as build


def request(index=0,**fields):
    issue="Fix the failing check"
    return dict(dict(op="decide",sequence=index+1,index=index,issue=issue,
                issueHash=sha256(issue.encode()).hexdigest(),rank=["high","low","medium"],
                block=None,label="fix/unknown/medium"),**fields)


def ack(d,**fields):
    return dict(dict(op="feedback",sequence=d["sequence"],index=d["index"],
                     effort=d["effort"],solved=1,nano=5000000),**fields)


class Boundaries(unittest.TestCase):
    def test_no_current_result_before_selection(self):
        seen=[]
        class Protected(dict):
            def __getitem__(self,k):
                if seen!=["decide"] or k!="medium":
                    raise AssertionError("unselected cell read")
                return {0:{"solved":1,"nano":8}}
        def ask(v):
            seen.append(v["op"])
            if v["op"]=="feedback":
                self.assertEqual(v,dict(op="feedback",effort="medium",sequence=1,index=0,solved=1,nano=8))
                return dict(confirmed=1)
            self.assertEqual(v,request())
            return dict(sequence=1,index=0,guard_order="high|low|medium",ordinary="high",
                        effort="medium",role="serve",tests=0,receipt_sha256="e"*64)
        ctrl.play([request()],"model_ranked",Protected(),ask)
        self.assertEqual(seen,["decide","feedback"])

    def test_bad_feedback_not_confirmed(self):
        cells={"high":{0:dict(solved=1,nano=130)}}
        def ask(q):
            if q["op"]=="feedback":return dict(confirmed=0)
            return dict(sequence=1,index=0,guard_order="high|low|medium",ordinary="high",
                        effort="high",role="serve",tests=0,receipt_sha256="d"*64)
        with self.assertRaisesRegex(ValueError,"unbound feedback"):
            ctrl.play([request()],"model_cold",cells,ask)
        cells["high"][0]["unpriced"]=1
        with self.assertRaisesRegex(ValueError,"incomplete historical"):
            ctrl.play([request()],"model_cold",cells,ask)

    def test_changed_dependency_stops_before_extraction(self):
        with TemporaryDirectory() as temp,patch.object(build,"NPM",{"ajv":"0"*64}):
            import base64
            root=Path(temp)
            (root/"01.tgz").write_bytes(b"modified")
            rec=dict(version="8.20.0",integrity="sha512-"+base64.b64encode(b"\x01").decode(),
                     resolved="https://packagefeedproxy.microsoft.io/npm/ajv/-/ajv-8.20.0.tgz")
            with self.assertRaisesRegex(ValueError,"wrong npm"):
                build.packages({"node_modules/ajv":rec},root,root)
            self.assertFalse((root/"node_modules").exists())


class Controller(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack=ExitStack()
        cls.addClassCleanup(stack.close)
        try:
            ctrl.gh_runtime.node()
            cls.root=stack.enter_context(build.workspace())
        except FileNotFoundError as err:
            raise unittest.SkipTest("missing pinned offline AWF fixture: "+str(err))

    def test_controller_checks_guards_before_writing_one_receipt(self):
        with ctrl.channel(self.root,"model_cold") as ask:
            d=ask(request(block="high"))
            self.assertEqual(d["guard_order"],"high|low|medium")
            self.assertEqual((d["effort"],d["ordinary"]),("low","low"))
            self.assertEqual(ask(ack(d)),dict(confirmed=1))
            with self.assertRaisesRegex(ValueError,"feedback"):ask(ack(d))

    def test_cannot_skip_pending_verdict_or_mismatch_arm(self):
        with ctrl.channel(self.root,"aliases_fixed") as ask:
            d=ask(request())
            self.assertEqual(d["ordinary"],"medium")
            with self.assertRaisesRegex(ValueError,"rejected"):ask(request(1))
        with ctrl.channel(self.root,"model_ranked") as ask:
            d=ask(request())
            self.assertEqual((d["ordinary"],d["effort"]),("high","medium"))
            with self.assertRaisesRegex(ValueError,"rejected"):ask(ack(d,effort="high"))

    def test_rejects_leaked_outcome_and_duplicate_offers(self):
        for frame in (request(solved=1),request(rank=["low","high","low"])):
            with self.subTest(keys=tuple(frame)),ctrl.channel(self.root,"model_ranked") as ask:
                with self.assertRaisesRegex(ValueError,"rejected"):ask(frame)

    def test_two_fresh_histories_do_not_share_initial_choice(self):
        for mode,effort in [("model_cold","high"),("model_ranked","medium")]:
            with ctrl.channel(self.root,mode) as ask:
                d=ask(request())
                self.assertEqual(d["effort"],effort)
                self.assertEqual(ask(ack(d)),dict(confirmed=1))
                e=ask(request(1))
                self.assertEqual(e["tests"],0)
                self.assertEqual(e["effort"],effort)
                self.assertEqual(ask(ack(e)),dict(confirmed=2))
