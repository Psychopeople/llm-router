"""Tamper checks using an already judged pair, never issue an HTTP request."""
import copy
import unittest
from . import audit


class ReconciliationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not all((audit.CACHE/f"{n}.json.gz").is_file() for n in range(5)):
            raise unittest.SkipTest("need dynamic04 offline snapshots")
        cls.data=audit.snapshot()
        for s in cls.data:
            for tasks in s["exported"].values():
                for v in tasks.values():
                    if v.get("row") and len(v["choices"])>=2:
                        cls.key=v["row"]["ids"][1]
                        return
        raise unittest.SkipTest("need a judged multi-step episode")

    def setUp(self):
        self.sample=copy.deepcopy(self.data)
        self.g=self.sample[0]
        self.v=next(v for s in self.sample for group in s["exported"].values() for v in group.values()
                    if self.key in v.get("row",{}).get("ids",[]))
        self.receipt=next(r for r in self.g["routing"] if r["calibration_id"]==self.key)
        self.wire=next(r for r in self.g["wire"] if r["id"]==self.key)

    def reject(self):
        with self.assertRaisesRegex(ValueError,self.key):
            audit.audit(self.sample)

    def test_original(self):
        audit.audit(self.sample)

    def test_duplicate(self):
        self.g["wire"].append(self.wire)
        self.reject()

    def test_joint_effort(self):
        level="high" if self.receipt["profile"]!="high" else "low"
        self.receipt.update(profile=level,target_effort=level,recommended_profile=level)
        self.v["attempts"][1]["effort"]=self.v["choices"][1]["effort"]=level
        self.reject()

    def test_joint_cost(self):
        self.receipt["estimated_cost_usd"]+=.01
        self.v["attempts"][1]["estimate"]+=.01
        self.v["row"]["estimated_nano"]+=10_000_000
        self.reject()

    def test_cache(self):
        self.wire["prompt_cache_key"]="wrong"
        self.reject()

    def test_progress(self):
        self.v["choices"][1]["evidence"]["kind"]="opening"
        self.reject()

    def test_verification(self):
        self.v["reward"]^=1
        with self.assertRaisesRegex(ValueError,"判分"):
            audit.audit(self.sample)

    def test_missing_host(self):
        with self.assertRaisesRegex(ValueError,"节点数量异常"):
            audit.audit(self.sample[:-1],final=True)

    def test_length_limited_switch_and_format_retry(self):
        for s in self.sample:
            for v in s["exported"].get("session",{}).values():
                if v.get("row",{}).get("index")!=36:
                    continue
                rows=v["attempts"]
                at=next(i for i,r in enumerate(rows) if r["finish"]=="length")
                key=rows[at+1]["calibration_id"]
                groups,events=audit.audit(self.sample)
                t=groups["session"][36]
                self.assertEqual((t["calls"],t["up"],t["retry"]),(12,2,1))
                self.assertEqual(t["nano"],sum(round(x["estimate"]*1e9) for x in rows))
                pair=[e for e in events if e["index"]==36 and e["arm"]=="session" and e["step"]==7]
                self.assertEqual([(e["delta"],e["wire_switch"],e["committed"]) for e in pair],
                                 [(1,1,0),(0,1,1)])
                rec=next(r for r in self.g["routing"] if r["calibration_id"]==key)
                rec.update(prev_profile="medium",switch_triggered=False)
                with self.assertRaisesRegex(ValueError,key):
                    audit.audit(self.sample)
                return
        self.skipTest("requires the original 004 session 36 length-limited turn")

    def test_archive_only_uncosted_opening_timeout(self):
        a,c=self.v["attempts"][0],self.v["choices"][0]
        key=a["calibration_id"]
        task=self.v["row"]["id"]
        q=next(r for r in self.g["routing"] if r["calibration_id"]==key)
        w=next(r for r in self.g["wire"] if r["id"]==key)
        a.update(outcome="error",error_class="Timeout",http_status=504)
        a.pop("usage")
        a.pop("estimate",None)
        q.update(status_code=504,http_status_code=504,estimated_cost_usd=None)
        for name in ("prompt","completion","cached","cache_write","cache_write_12h","uncached","reasoning"):
            q[name+"_tokens"]=None
        v=dict(arm=a["policy"],task=task,key=key,choices=[c],attempts=[a])
        audit.interrupted_opening(v,{key:w},{key:q})
        for change in (dict(prompt_tokens=1),dict(estimated_cost_usd=.01),dict(status_code=200),dict(step_index=2)):
            with self.assertRaisesRegex(ValueError,key):
                audit.interrupted_opening(v,{key:w},{key:q|change})
        with self.assertRaisesRegex(ValueError,key):
            audit.interrupted_opening(v|dict(attempts=[a,a]),{key:w},{key:q})
