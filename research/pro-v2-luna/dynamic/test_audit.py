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
