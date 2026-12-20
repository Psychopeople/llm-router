import unittest
from copy import deepcopy
from . import vllm_openings as v


class BalanceOpeningTests(unittest.TestCase):
    def test_only_probed_signal_changes(self):
        q=v.native.query(task="agentic",tools=.75,use=.84,difficulty=2.1,
                         verification=.33,deliberation=.12,Active=False,Tokens=0)
        saved=deepcopy(q)
        p=v.probes(q)
        self.assertEqual(q,saved)
        self.assertEqual(len(p),9)
        for name,sample in p.items():
            self.assertEqual(sample["Values"]["systemone:difficulty"],2.1)
            self.assertEqual(sample["Values"]["systemone:needs:verification"],.33)
            self.assertEqual(sample["Values"]["systemone:needs:deliberation"],.12)
            if name.endswith("_only"):
                self.assertEqual(sample["Task"],"agentic" if name=="task_only" else "writing")
                self.assertEqual(sample["Values"]["systemone:needs:tools"],.75 if name=="tools_only" else 0)
                self.assertEqual(sample["Values"]["systemone:tool_use"],.84 if name=="use_only" else 0)
        self.assertEqual(p["disabled"],dict(q,Disabled=True))
        with self.assertRaises(ValueError):v.probes(dict(q,Active=True))

    def test_real_compiled_paths(self):
        if not v.native.LIVE.exists() or not v.native.NATIVE.exists():
            self.skipTest("requires compiled original Go predicates")
        data=list(v.native_rows().values())
        self.assertEqual(len(data),64)
        self.assertEqual({r["index"] for r in data}, set(range(50)))
        self.assertTrue(all(r["original_lane"]==r["active_lane"]==r["tools_only_lane"]=="agentic"
                            and r["no_tools_lane"]==r["disabled_lane"]!="agentic" and
                            r["none_only_lane"]!="agentic" and r["long_input_lane"]=="long_context"
                            for r in data))
        self.assertEqual(sum(r["task_only_lane"]=="agentic" for r in data),60)
        self.assertEqual(sum(r["use_only_lane"]=="agentic" for r in data),31)

    def test_bind_all_three_arms_and_followup_evidence(self):
        lookup={"h":dict(index=0,original_lane="agentic",active_lane="agentic",long_input_lane="long_context",
                          band="medium",score=.57)}
        def make(arm,kind,prompt):
            lane="long_context" if prompt>=200000 else "agentic"
            choice=dict(reason="weighted_medium" if arm=="mom" else "lane_"+lane,
                        vela_input="h",opening_sha256="h",vela_lane=lane,vela_score=.57,
                        evidence=dict(kind=kind,prompt=prompt))
            return dict(index=0,arm=arm,choice=choice,key="test",effort="medium" if arm=="mom" else "high")
        events=[make(arm,"opening",0) for arm in ("mom","table","task")]
        events.extend([make("task","tools",199999),make("task","retry",500),make("task","tools",200000)])
        row,=v.checked_rows(lookup,events,False)
        self.assertEqual((row["active_turns"],row["long_turns"],row["task_decisions"]),(1,1,3))
        with self.assertRaises(ValueError):v.checked_rows(lookup,events,True)
        for i,key,value in ((0,"reason","weighted_low"),(1,"vela_input","other"),(2,"vela_score",.5),
                            (3,"vela_lane","long_context"),(4,"opening_sha256","changed"),(5,"vela_lane","agentic")):
            tmp=deepcopy(events)
            tmp[i]["choice"][key]=value
            with self.assertRaises(ValueError):v.checked_rows(lookup,tmp,False)
