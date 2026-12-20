"""Local transport tests. Real libsy equivalence is checked by stage_session_replay."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import stage_session as api, stage_session_replay as replay, verify_export as public
from .stage_native.check import OPEN, batch, READ, FATAL, RETRY
from .stage_native import session_build


class MockPipe:
    def __init__(self):
        self.closed = False
        self.frames = []
        self.count = 0
        self.change = {}

    def ask(self, data, timeout):
        frame = json.loads(data)
        self.frames.append(frame)
        self.count += len(frame["append"])
        out = dict(session=frame["session"], drives=len(self.frames), messages=self.count,
                   decision=dict(effort="low",reason="pool_hold",
                                 upstream={"source":"pool_hold"},diagnostics={}))
        out.update(self.change)
        return api.encode(out)

    def close(self,abort=False):
        self.closed = True


class ProofTest(unittest.TestCase):
    def setUp(self):
        self.session="a"*32
        self.archive=dict(arm="stage",index="0",node="1",calls="4",session=self.session,trace_sha256="c"*64)
        self.items=[]
        for n,(kind,calls,length,total) in enumerate([("opening",0,2,1),("tools",3,6,2),
                                                       ("retry",0,7,0),("tools",1,9,3)]):
            self.items.append(dict(index=0,node=1,session=self.session,request_id="r"+str(n),
                trace_sha256="c"*64,decision_sha256="d"*64,step=n+1,attempt=1,reason="test",effort="low",
                kind=kind,tool_calls=calls,prefix_messages=length,full_drives=total,delta_drives=int(bool(total)),
                first=("full","delta")[n%2],full_bytes=15*total,delta_bytes=13*int(bool(total)),
                full_ns=50000*(n+1),delta_ns=11000*(n+1)))

    def test_replay_artifact_has_the_same_build(self):
        self.assertEqual(sha256(session_build.source()).hexdigest(),replay.PUBLISHED_HOST)
        with TemporaryDirectory() as tmp:
            path=Path(tmp)
            (path/"stage-session.json").write_text("[]")
            (path/"stage_session").write_bytes(b"not the same")
            with self.assertRaisesRegex(ValueError,"host changed"):replay.published(path,[],{},{})

    def test_duplicate_host_and_invalid_counters_rejected(self):
        p=dict(node=1,binary="host",checks=dict(episodes=4,decisions=21,rejected=11),rows=[])
        with self.assertRaisesRegex(ValueError,"duplicate host"):
            replay.validate([p,p],[],{},{1:[0]},"host")
        replay.counters(self.items)
        for i,change in ((0,dict(first="delta")),(1,dict(prefix_messages=7)),(2,dict(delta_drives=1)),
                         (2,dict(full_bytes=1)),(3,dict(full_drives=4)),(1,dict(full_ns=0)),
                         (1,dict(tool_calls=1)),(3,dict(delta_drives=True))):
            rows=deepcopy(self.items)
            rows[i].update(change)
            with self.subTest(change=change),self.assertRaises(ValueError):replay.counters(rows)

    def test_independent_csv_check_ties_transport_to_step_and_trajectory(self):
        pack=lambda r:{k:str(v) for k,v in r.items()}
        traces=[self.archive]
        steps={("stage",0):[pack(dict(v,tools=v["tool_calls"])) for v in self.items]}
        pairs={("stage",0):dict(self.archive)}
        evidence=dict(stage_session=replay.stats(self.items))
        self.assertEqual(evidence["stage_session"],dict(cases=1,requests=4,tools=2,retries=1,multiple=1,
            full_drives=6,delta_drives=3,full_bytes=90,delta_bytes=39,full_tool_ms=.15,delta_tool_ms=.033))
        with patch.object(public,"rows",side_effect=lambda folder,name:
                         traces if name=="replay" else [pack(r) for r in self.items]):
            public.stage_transport(None,steps,pairs,evidence)
            for change in (dict(delta_bytes=34),dict(trace_sha256="z"*64),dict(effort="high"),
                           dict(delta_drives=2),dict(delta_ns=300000),dict(request_id="r0")):
                original=self.items[1]
                self.items[1]=dict(original,**change)
                with self.subTest(change=change),self.assertRaises(ValueError):
                    public.stage_transport(None,steps,pairs,evidence)
                self.items[1]=original


class SessionTest(unittest.TestCase):
    def make(self):
        self.pipe = MockPipe()
        return api.StageSession("a"*32,lambda x:x,self.pipe)

    def test_correction_is_held_and_included_once_at_the_next_boundary(self):
        with self.make() as s:
            s.decide(OPEN)
            self.assertEqual(s.decide(OPEN+[RETRY]),dict(reason="format_retry",effort="low"))
            self.assertEqual(s.last_bytes,0)
            self.assertEqual(s.drives,1)
            s.libsy(OPEN+[RETRY]+batch(READ,FATAL),"stage")
            self.assertEqual(s.drives,2)
            self.assertEqual([m["append"] for m in self.pipe.frames],[OPEN,[RETRY]+batch(READ,FATAL)])
        self.assertTrue(s.pipe.closed)
        with self.assertRaises(ValueError):s.decide(OPEN)
        self.assertEqual(len(self.pipe.frames),2)

    def test_full_visible_history_is_immutable_and_cannot_rewind(self):
        s = self.make()
        history = deepcopy(OPEN)
        s.decide(history)
        history[1]["content"] += " modified"
        with self.assertRaisesRegex(ValueError,"prefix"):s.decide(history+batch(READ))
        self.assertEqual(len(self.pipe.frames),1)
        self.assertTrue(self.pipe.closed)
        for bad in (OPEN,OPEN[:-1],OPEN+batch(READ)+[RETRY]):
            with self.make() as s:
                s.decide(OPEN)
                with self.assertRaises(ValueError):s.decide(bad)
                self.assertTrue(self.pipe.closed)

    def test_invalid_or_misdirected_replies_never_retry(self):
        for k,v in (("session","b"*32),("drives",True),("drives",2),("messages",7),
                    ("decision",dict(reason="high"))):
            with self.make() as s:
                self.pipe.change[k] = v
                with self.assertRaises(ValueError):s.decide(OPEN)
                with self.assertRaises(ValueError):s.decide(OPEN)
                self.assertEqual(len(self.pipe.frames),1)
                self.assertTrue(self.pipe.closed)

    def test_bad_configuration_before_start(self):
        with TemporaryDirectory() as d,patch.object(api,"Pipe") as pipe:
            f = Path(d)/"stage_session"
            f.write_bytes(b"fixture")
            with self.assertRaises(ValueError):api.StageHost(f,"0"*64,dict)
            host = api.StageHost(f,sha256(f.read_bytes()).hexdigest(),dict)
            with self.assertRaises(ValueError):host.episode("missing")
            pipe.assert_not_called()
            with host.episode("b"*32) as episode:
                with self.assertRaises(ValueError):episode.libsy(OPEN,"classifier")
            pipe.assert_called_once()

    def test_build_uses_original_transport_and_does_not_overwrite_another_example(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"crates/libsy").mkdir(parents=True)
            (root/"Cargo.lock").write_bytes(b"locked")
            with self.assertRaisesRegex(ValueError,"wrong workspace"):
                session_build.write(root)
            with patch.object(session_build,"LOCK",sha256(b"locked").hexdigest()):
                key = session_build.write(root)
                example = root/"crates/libsy/examples/stage_session.rs"
                self.assertEqual(sha256(example.read_bytes()).hexdigest(),key)
                original = (session_build.BASE/"stage05.rs").read_bytes().replace(b"\r\n",b"\n")
                self.assertIn(original,example.read_bytes())
                self.assertEqual(session_build.write(root),key)
                example.write_bytes(b"another host")
                with self.assertRaisesRegex(ValueError,"fresh build"):session_build.write(root)
                self.assertEqual(example.read_bytes(),b"another host")
