"""Offline unit tests and destructive-in-memory checks against saved official receipts."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import audit, control, gh_native, routing
from .plan import ARMS, QUEUES

class RoutingTest(unittest.TestCase):
    def test_coverage_and_placement(self):
        self.assertEqual(len(ARMS),len(set(ARMS)))
        self.assertEqual(len(ARMS),11)
        self.assertEqual(sorted(sum(QUEUES.values(),[])),list(range(50)))
        self.assertEqual(QUEUES[3],[])

    def test_missing_or_changed_opening_stops(self):
        with self.assertRaisesRegex(ValueError,"Missing exact Vela"):
            routing.vela("mom","changed")

    def test_official_aggregator_matches_all_frozen_scores(self):
        self.assertEqual(len(routing.SIGNAL),63)
        for sig in routing.SIGNAL.values():
            opening=routing.upstream.balance(sig)
            self.assertLess(abs(opening["score"]-float(sig["score"])),1e-6)
            self.assertEqual(opening["lane"],sig["lane"])
            self.assertEqual(routing.upstream.balance(sig,True)["lane"],"agentic")

    def test_one_live_history(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"sequence.json"
            api=control.Sequence(path)
            a=api.event("start",dict(index=2))
            self.assertEqual(a["decision"],gh_native.adaptive([]))
            self.assertEqual(api.event("start",dict(index=2)),a)
            self.assertTrue(api.event("start",dict(index=3))["wait"])
            feedback=dict(solved=1,usd=0.01,effort=a["decision"]["effort"])
            msg=dict(index=2,feedback=feedback,patch="1"*64)
            api.event("finish",msg)
            b=control.Sequence(path).event("start",dict(index=3))
            self.assertEqual(b["decision"],gh_native.adaptive([feedback]))
            self.assertEqual(b["sequence"],1)
            before=path.read_bytes()
            api.event("finish",msg)
            with self.assertRaises(ValueError):api.event("finish",dict(msg,patch="0"*64))
            self.assertEqual(before,path.read_bytes())

    def test_retry_uses_no_new_judge_or_charge(self):
        error=[dict(role="system",content="s"),dict(role="user",content="u"),
               dict(role="user",content="retry",extra={"interrupt_type":"FormatError"})]
        for arm in ("catalog","classifier","dual","saving","stage","task","table","mom","adaptive"):
            with patch.object(routing,"post",side_effect=AssertionError):
                run=routing.Survey(arm)
                run.held="high"
                c=run.decide(error,{},"a"*32)
                self.assertEqual((c["effort"],c["reason"]),("high","format_retry"))
                self.assertEqual(c["evidence"]["calls"],[])
                run.close()

@unittest.skipUnless(all((audit.CACHE/f"{i}.json.gz").exists() for i in range(5)),"Requires five offline snapshots")
class ReceiptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=audit.load()
        cls.idx,cls.required=audit.required_counts(audit.PRO)
        cls.pins=audit.json.loads((audit.PRO/"pins.json").read_bytes())

    def fixture(self,arm,index=None):
        for s in self.data:
            for task,v in s["exported"].get(arm,{}).items():
                if "row" not in v:continue
                i=self.idx[task]
                if index is not None and i!=index:continue
                ids=set(v["row"]["ids"])
                ids.update(c["catalog_receipt"]["id"] for c in v["choices"] if "catalog_receipt" in c)
                w={e["id"]:e for e in self.data[0]["wire"] if e["id"] in ids}
                q={e["calibration_id"]:e for e in self.data[0]["routing"] if e["calibration_id"] in ids}
                j={k:v for k,v in self.data[3]["scores"].items() if k in ids}
                return deepcopy([arm,i,task,v,self.required[task],self.pins[task],w,q,j])
        self.skipTest(f"Waiting for first grade for {arm}")

    def reject(self,args):
        with self.assertRaisesRegex(ValueError,f"{args[0]} #{args[1]}"):
            audit.episode(*args)

    def test_billing_before_grading_is_independent_from_the_verdict(self):
        args=self.fixture("stage")
        totals,events=audit.episode(*deepcopy(args))
        arm,i,task,v,required,pin,wires,receipts,scores=args
        for field in ("row","required","passed","result","reward"):
            v.pop(field)
        counts,early=audit.account(arm,i,task,v,pin,wires,receipts,scores)
        self.assertEqual(events,early)
        self.assertFalse(set(("solved","graded","verify_s")).intersection(counts))
        self.assertEqual(totals["nano"],counts["nano"])
        for change in ({"session":"new"},{"sha256":"0"*64},{"ids":[]},{"index":-1}):
            trial=self.fixture("stage")
            trial[3]["submission"].update(change)
            self.reject(trial)

    def test_closed_generation_audit_cannot_accept_missing_attempts(self):
        from unittest.mock import patch
        with patch.object(audit,"verify_deployment",return_value={n:data["queue"] for n,data in enumerate(self.data)}):
            sample=[dict(s,exported={}) for s in self.data]
            with self.assertRaisesRegex(ValueError,"生成记录未齐"):audit.generation_events(sample)
        if sum("submission" in v for s in self.data for g in s["exported"].values() for v in g.values())==550:
            events=audit.generation_events(self.data)
            self.assertEqual(len(events),sum(len(v["attempts"]) for s in self.data
                                             for g in s["exported"].values() for v in g.values()))


    def test_exact_timeout_does_not_weaken_other_cache_checks(self):
        original=self.fixture("classifier",18)
        counts,events=audit.episode(*deepcopy(original))
        self.assertEqual([e["expired_idle_s"] for e in events if e["expired_idle_s"] is not None],[3166.553])
        last=events[-1]
        self.assertIsNone(last["committed"])
        self.assertEqual((last["main"]["hit"],last["main"]["nano"],last["change"],counts["nano"]),
                         (0,2891425,0,8521060))
        for where,n,k,x in [(7,-1,"ts","2026-12-19T16:27:40+00:00"),(7,-2,"total_ms",50),
                            (6,-1,"updates",[dict(index=1,effort="high")]),(7,-3,"prev_profile",None),
                            (6,-3,"updates",[]),(7,-1,"cached_tokens",1)]:
            copy=deepcopy(original)
            copy[where][events[n]["key"]][k]=x
            self.reject(copy)

    def test_unknown_usage_is_neither_free_nor_a_second_decision(self):
        from . import metrics
        original=self.fixture("catalog",17)
        cnt,events=audit.episode(*deepcopy(original))
        self.assertEqual((cnt["unpriced"],cnt["nano"],cnt["main_calls"],cnt["router_calls"]),
                         (1,33171985,30,30))
        last=events[-1]
        row=metrics.step_row(last)
        self.assertTrue(all(row[k] is None for k in ["usd","nano","prompt","hit","output","reasoning"]))
        self.assertEqual(row["known_usd"],metrics.usd(row["router_nano"]))
        self.assertEqual((row["status"],row["finish"]),("error","http_error"))
        for where,field,value in [(7,"status_code",200),(7,"estimated_cost_usd",0.0),
                                  (6,"wire_effort","low"),(7,"completion_tokens",0)]:
            copy=deepcopy(original)
            copy[where][last["key"]][field]=value
            self.reject(copy)
        copy=deepcopy(original)
        del copy[7][last["choice"]["catalog_receipt"]["id"]]
        self.reject(copy)
        copy=deepcopy(original)
        copy[3]["row"]["unpriced"]=[]
        self.reject(copy)

    def test_adaptive_timeout_is_not_a_free_or_repeated_request(self):
        from . import metrics, recovery
        original=self.fixture("adaptive",32)
        cnt,events=audit.episode(*deepcopy(original))
        self.assertEqual((cnt["unpriced"],cnt["nano"],cnt["main_calls"],cnt["router_calls"]),
                         (1,765515,5,0))
        last=events[-1]
        self.assertEqual((last["http_status"],last["key"]),(504,recovery.timeout.FAILED))
        self.assertIsNone(metrics.step_row(last)["usd"])
        for where,field,value in [(7,"status_code",500),(7,"estimated_cost_usd",0.0),
                                  (6,"wire_effort","medium"),(7,"completion_tokens",0)]:
            copy=deepcopy(original)
            copy[where][last["key"]][field]=value
            self.reject(copy)
        copy=deepcopy(original)
        copy[3]["choices"][-1]["latency_us"]+=1
        self.reject(copy)
        copy=deepcopy(original)
        copy[3]["row"]["unpriced"]=[]
        self.reject(copy)

    def test_same_case_saving_failure_binds_all_three_jev_decisions(self):
        from . import recovery
        original=self.fixture("saving",32)
        counts,events=audit.episode(*deepcopy(original))
        self.assertEqual((counts["unpriced"],counts["nano"],counts["judge_calls"]),(1,502775,3))
        key=recovery.timeout.SAVING.FAILED
        self.assertEqual((events[-1]["key"],events[-1]["http_status"]),(key,500))
        changed=deepcopy(original)
        changed[3]["row"]["unpriced"]=[recovery.timeout.FAILED]
        self.reject(changed)
        changed=deepcopy(original)
        changed[7][key]["estimated_cost_usd"]=0.
        self.reject(changed)
        changed=deepcopy(original)
        del changed[8][key]
        self.reject(changed)

    def test_fees_changed_together(self):
        args=self.fixture("stage")
        row=args[3]["row"]
        row["estimated_nano"]+=1000
        a=args[3]["attempts"][0]
        a["estimate"]+=0.000001
        args[7][a["calibration_id"]]["estimated_cost_usd"]=a["estimate"]
        self.reject(args)

    def test_changed_efforts_and_prompt_cache_key(self):
        args=self.fixture("mom")
        c=args[3]["choices"][0]
        c["effort"]=args[3]["attempts"][0]["effort"]="medium" if c["effort"]=="low" else "low"
        self.reject(args)
        args=self.fixture("stage")
        args[6][args[3]["row"]["ids"][0]]["prompt_cache_key"]="x"
        self.reject(args)

    def test_forged_update(self):
        args=self.fixture("stage")
        args[6][args[3]["row"]["ids"][0]]["updates"]=[dict(index=1,effort="low")]
        self.reject(args)

    def test_judge_orphan_and_corrupt_probability(self):
        args=self.fixture("classifier")
        args[8].clear()
        self.reject(args)
        args=self.fixture("classifier")
        a=args[3]["choices"][0]["judge"]
        a["scores"]["route"]["medium"]=1.2
        args[8][a["id"]]=a
        self.reject(args)

    def test_independent_catalog_bill(self):
        args=self.fixture("catalog")
        t,events=audit.episode(*args)
        self.assertGreater(t["nano"],t["main_nano"])
        self.assertEqual(t["calls"],len(events)+t["router_calls"])
        self.assertFalse(args[6] or args[7])
        args=self.fixture("catalog")
        del args[7][args[3]["choices"][0]["catalog_receipt"]["id"]]
        self.reject(args)

    def test_wrong_grade_or_missing_request(self):
        args=self.fixture("stage")
        args[3]["required"]+=1
        self.reject(args)
        args=self.fixture("alias")
        args[3]["attempts"].pop()
        self.reject(args)

if __name__=="__main__":unittest.main()
