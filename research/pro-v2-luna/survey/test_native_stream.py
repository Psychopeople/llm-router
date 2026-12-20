"""Transport isolation tests on the controller. Actual native outputs are compared on workers."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

from . import native_stream as st

SCRIPT="""
import sys,json,os,time
for ln in sys.stdin:
    row=json.loads(ln)
    if "slow" in row:time.sleep(1)
    if "stop" in row:break
    if "error" in row:print('{"error":"bad"}',flush=True)
    elif "bad" in row:print('invalid',flush=True)
    else:print(json.dumps(dict(pid=os.getpid(),item=row)),flush=True)
"""


class StreamTest(unittest.TestCase):
    def setUp(self):
        self.args=[sys.executable,"-I","-B","-c",SCRIPT]
        self.io=st.Transport()
        self.addCleanup(self.io.close)

    def send(self,doc,timeout=4):
        r=self.io.run(self.args,input=doc,capture_output=True,check=True,timeout=timeout)
        return [json.loads(line) for line in r.stdout.splitlines()]

    def test_same_executable_new_inputs_no_answer_cache(self):
        x,y=self.send(b'{"x":1}\n{"x":2}\n')
        z,=self.send(b'{"x":1}')
        self.assertEqual(len({v["pid"] for v in (x,y,z)}),1)
        self.assertEqual([v["item"]["x"] for v in (x,y,z)],[1,2,1])
        self.assertEqual((self.io.frames,len(self.io.pipes)),(3,1))
        # gh_native._call inspects returncode instead of setting check=True.
        r=self.io.run(self.args,input=b'{"x":3}\n',capture_output=True,timeout=4)
        self.assertEqual((r.returncode,json.loads(r.stdout)["pid"]),(0,x["pid"]))
        self.io.close()
        self.io.close()
        with self.assertRaisesRegex(RuntimeError,"inactive"):self.send(b"{}")

    def test_original_cw_reject_then_parse_in_same_process(self):
        from . import cw_native
        from unittest.mock import patch
        with patch.object(cw_native,"subprocess",self.io):
            with self.assertRaisesRegex(ValueError,"Unknown inventory selection"):
                cw_native.parse("not JSON")
            process,=self.io.pipes.values()
            self.assertFalse(process.closed)
            good=cw_native.parse(json.dumps(dict(provider="openai",model="gpt-6-luna",thinking="high")))
            self.assertEqual(good["effort"],"medium")
            self.assertIs(process,next(iter(self.io.pipes.values())))
            self.assertEqual(self.io.frames,2)
            with self.assertRaises(RuntimeError):cw_native._call("not-a-command")
            self.assertTrue(self.io.failed)

    def test_per_episode_memoization(self):
        from functools import lru_cache
        calls=[]
        @lru_cache(2)
        def project(x):calls.append(x)
        @lru_cache(1)
        def questions():calls.append("template")
        module=SimpleNamespace(cw=SimpleNamespace(_questions=questions),upstream=SimpleNamespace(project=project))
        for _ in range(2):
            st.begin_episode(module)
            for _ in range(3):
                project("features")
                questions()
        self.assertEqual(calls,["features","template"]*2)

    def test_refuse_reuse_after_timeout(self):
        with self.assertRaises(TimeoutError):self.send(b'{"slow":1}',0.015)
        pipe,=self.io.pipes.values()
        self.assertIsNotNone(pipe.p.poll())
        with self.assertRaises(RuntimeError):self.send(b"{}")
        self.assertEqual(self.io.frames,1)

    def test_never_resend_malformed_missing_or_error_reply(self):
        for case in ("bad","error","stop"):
            with self.subTest(case=case):
                t=st.Transport()
                with self.assertRaises(ValueError):
                    list(t.request(self.args,[json.dumps({case:1}).encode()],4))
                self.assertTrue(t.failed)
                self.assertEqual(t.frames,1)
                with self.assertRaises(ValueError):list(t.request(self.args,[b"{}"],4))

    def test_classifier_waiting_for_reply_is_discarded_on_callback_error(self):
        class Fake(st.Transport):
            def request(self,args,frames,timeout):
                for frame in frames:
                    self.frames+=1
                    yield b'{"input":"first","questions":{}}'
        io=Fake()
        mod=SimpleNamespace(BIN=Path("here"),visible=lambda msgs:msgs)
        def reject(req):raise LookupError("stale")
        with self.assertRaisesRegex(LookupError,"stale"):io.libsy(mod,[],"classifier",reject)
        self.assertEqual((io.failed,io.frames),(True,1))

    def test_source_change_prevents_install_and_releases_lock(self):
        fake=SimpleNamespace(upstream=None,HERE=None)
        with tempfile.TemporaryDirectory() as root:
            fake.HERE=Path(root)
            (fake.HERE/"cw-native").write_bytes(b"wrong")
            for _ in range(2):
                with self.assertRaisesRegex(ValueError,"deployment cw-native"):
                    with st.installed(fake,{"cw-native":"bad"}):self.fail()

class PairedResults(unittest.TestCase):
    def test_mismatched_execution_time_and_frame_count_are_refused(self):
        from . import stream_replay as sr
        from hashlib import sha256
        obs=dict(session="s",arm="classifier",index=1,request_id="k",reason="direct")
        proof=dict(s=dict(arm="classifier",index=1))
        digest=sha256(json.dumps(proof,sort_keys=True).encode()).hexdigest()
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            (folder/"replay-1.json").write_text(json.dumps(proof),encoding="utf8")
            def pair(persistent,evidence=digest):
                rec=dict(cache_scope="episode",fresh={"k":[2,0]},persistent=persistent,evidence=evidence)
                (folder/"stream-1.json").write_text(json.dumps(rec),encoding="utf8")
                out=obs.copy()
                sr.worker_times(folder,1,[out])
                return out
            self.assertEqual(pair({"k":[4,2]})["replay_reused_ns"],4)
            for bad in ({"k":[4,1]},{"k":[0,2]},{"other":[3,2]}):
                with self.assertRaises(ValueError):pair(bad)
            with self.assertRaises(ValueError):pair({"k":[4,2]},"stale")

    def test_warmup_and_cache_hits_remain_in_timing(self):
        from . import stream_replay as sr
        rec=sr.summarize("task","worker",[(1,5,1),(2,1,0),(1,1,0)],lambda vals,q:sum(vals))
        self.assertEqual((rec["invoked"],rec["frames"],rec["n"],rec["faster"]),(1,1,3,1))

    def test_task_key_is_recomputed_per_episode_and_checked_against_process_io(self):
        from . import stream_replay as sr
        def step(kind,prompt,n,session="s"):
            return dict(arm="task",kind=kind,session=session,opening_sha256="hash",prompt=prompt,replay_frames=n,
                        vela_lane="agentic",effort="high",latency_us=1200,reason="lane_agentic")
        series=[step("opening",100,1),step("tools",199999,1),step("tools",200000,0),step("tools",500,1),
                step("retry",550,0),step("tools",510,0),step("opening",510,1,"other")]
        def checked():return sr.task_lookups(series,lambda vals,q:sum(vals),True)
        totals=checked()
        self.assertEqual([s["task_lookup"] for s in series],["first","first","repeat","first",None,"repeat","first"])
        self.assertEqual((totals["first"]["n"],totals["repeat"]["n"]),(4,2))
        series[5]["replay_frames"]=1
        with self.assertRaisesRegex(ValueError,"wrong task invocation"):checked()
        series[5].update(replay_frames=0,effort="medium")
        with self.assertRaisesRegex(ValueError,"task projection drift"):checked()
