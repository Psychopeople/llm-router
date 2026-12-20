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

    def test_records_the_original_subprocess_wait_decimal(self):
        for stamp in ("2999.9999852150213","3000.0"):
            self.log.write_bytes(self.error.replace("3000 seconds",stamp+" seconds").encode())
            self.assertEqual(self.read()["reported_wait_s"],stamp)
        for stamp in ("2999.99899","3000.01","2999.99","30"):
            self.log.write_bytes(self.error.replace("3000 seconds",stamp+" seconds").encode())
            with self.assertRaisesRegex(ValueError,"ambiguous"):
                self.read()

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

class DeadlinePublication(unittest.TestCase):
    def test_timed_out_verifier_stays_out_of_official_matching(self):
        from collections import Counter
        from . import metrics as m, verify_export, openings
        g={a:{i:Counter(solved=1,nano=2000,output=3,hit=5,prompt=10,calls=1)
              for i in range(50)} for a in m.ORDER}
        g["adaptive"][20].update(verifier_timeout=1,solved=-1)
        table=m.sensitivity(g)
        self.assertEqual({p["graded_n"] for p in table},{45})
        self.assertEqual({p["graded_exclude"] for p in table},{"17|18|20|27|32"})
        self.assertEqual({p["graded_solved"] for p in table},{45})
        rs=[dict(arm=a,index=i,opening_sha256="equal") for a in m.ORDER for i in range(50)]
        all_masks,_=openings.cohorts(rs,g,m.ARMS)
        self.assertTrue(all(t["n"]==45 and 20 not in t["indices"] for t in all_masks.values()))
        pairs={(a,i):dict(**{k:str(v[k]) for k in (*verify_export.BILL,"solved","calls","unpriced")},
                         verification="verifier_timeout" if v["verifier_timeout"] else "official")
               for a,t in g.items() for i,v in t.items()}
        with TemporaryDirectory() as folder:
            root=Path(folder)
            m.table(root/"sensitivity.csv",table)
            verify_export.omissions(root,pairs,dict(sensitivity=table))

    def test_export_separates_known_verification_durations(self):
        from . import verify_export as public
        pairs={("adaptive",i):dict(verify_s="3.264",verification="official") for i in range(49)}
        valid=dict(verify_s="",verify_s_known="159.936")
        public.check_verify_time("adaptive",valid,pairs,1)
        for k in valid:
            with self.assertRaisesRegex(ValueError,"durations"):
                public.check_verify_time("adaptive",dict(valid,**{k:"3159.936"}),pairs,1)

    def test_validate_bound_terminal_permission_only_in_memory(self):
        from . import audit,verifier_deadline as vd,verify_export
        from copy import deepcopy
        from unittest.mock import patch
        import json
        if not all((audit.CACHE/f"{i}.json.gz").exists() for i in range(5)):
            self.skipTest("requires preserved source receipts")
        data=audit.load()
        idx,required=audit.required_counts(audit.PRO)
        task=next(t for t,n in idx.items() if n==20)
        raw=data[2]["exported"].get("adaptive",{}).get(task,{})
        if "submission" not in raw or "trace_sha256" not in raw:
            self.skipTest("requires generation snapshot")
        v=deepcopy(raw)
        if "row" in v:
            self.fail("official grade should take precedence over any deadline")
        if "verifier_timeout" not in v:
            # Synthetic terminal evidence used only in this test, no worker files.
            v["verifier_timeout"]=dict(arm="adaptive",index=20,node=2,session=vd.SESSION,
                 reason="verifier_timeout",limit_s=3000,started_scheduler_s=1797732802,
                 worker_log_mtime_ns=1797735829*10**9,container_sha256=vd.CONTAINER,reported_wait_s="2999.9999852150213",
                 prefixes=vd.PREFIXES,files={**vd.FILES,"run.log":"1"*64,"20-adaptive.log":"2"*64})
            with self.assertRaisesRegex(ValueError,"unreviewed"):
                vd.record(2,"adaptive",20,v)
        doc=vd.proof(v)
        with TemporaryDirectory() as folder,patch.object(vd,"LOG",Path(folder)/"test.json"),patch.object(vd,"PIN",vd.digest(doc)):
            vd.LOG.write_text(json.dumps(doc))
            row=vd.record(2,"adaptive",20,v)
            self.assertNotIn("resolved",row["row"])
            self.assertNotIn("verify_s",row["row"])
            self.assertTrue(vd.last_decision(data[0]["adaptive"][-1],row))
            from . import metrics
            last={k:str(v) for k,v in metrics.workflow(data[0]["adaptive"])[-1].items()}
            verify_export.terminal_selection(doc["selection"],last)
            for name in ("role","reason","incumbent_after","tests_used_before","started","prior_hash"):
                with self.assertRaisesRegex(ValueError,"closing selector"):
                    verify_export.terminal_selection(doc["selection"],dict(last,**{name:"CHANGED"}))
            for change in (dict(sequence=48),dict(feedback={}),dict(finished=1),dict(patch=vd.PATCH)):
                e=dict(data[0]["adaptive"][-1],**change)
                with self.assertRaises(ValueError):vd.last_decision(e,row)
            for key,value in (("reward",0),("passed",0),("result","FAILED"),("required",1),("row",{})):
                with self.assertRaises(ValueError):vd.record(2,"adaptive",20,dict(v,**{key:value}))
            for key,value in (("reason","worker_error"),("limit_s",60),("node",1),("worker_log_mtime_ns",0)):
                x=deepcopy(v)
                x["verifier_timeout"][key]=value
                with self.assertRaises(ValueError):vd.record(2,"adaptive",20,x)
            x=deepcopy(v)
            x["attempts"][0]["estimate"]=10
            with self.assertRaises(ValueError):vd.record(2,"adaptive",20,x)
            pins=json.loads((audit.PRO/"pins.json").read_bytes())
            w=audit.unique_id(data[0]["wire"],"id")
            q=audit.unique_id(data[0]["routing"],"calibration_id")
            c,events=audit.episode("adaptive",20,task,row,required[task],pins[task],w,q,{})
            self.assertEqual((c["solved"],c["graded"],c["verifier_timeout"],len(events),c["nano"]),(0,0,1,8,2655075))
            reports,pairs=metrics.summaries({a:{20:c} if a=="adaptive" else {} for a in metrics.ORDER},
                         events,{"adaptive":{20:row}},json.loads((audit.PRO/"cases.json").read_bytes()),{2:[20]})
            self.assertEqual((reports[0]["graded"],reports[0]["solved_upper"]),(0,1))
            self.assertIsNone(reports[0]["verify_s"])
            self.assertEqual(reports[0]["verify_s_known"],0)
            def as_strings(r):return {k:"" if v is None else str(v) for k,v in r.items()}
            steps=list(map(as_strings,map(metrics.step_row,events)))
            pair=as_strings(pairs[0])
            verify_export.sequence(pair,steps,set())
            for field in ("passed","required","official_solved","verify_s"):
                with self.assertRaises(ValueError):verify_export.sequence(dict(pair,**{field:"0"}),steps,set())
