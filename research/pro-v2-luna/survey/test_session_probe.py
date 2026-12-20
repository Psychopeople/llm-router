"""vLLM policy isolation, tool identity and sensitivity aggregation."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
import sys

from dynamic import evidence
from . import session_probe as sp


class Probe(TestCase):
    def test_environment_hold_is_applied_after_each_proposal(self):
        options=dict.fromkeys(("reference",*sp.MODES),"medium")
        self.assertEqual(sp.apply(options,1,"low"),options)
        self.assertEqual(set(sp.apply(options,0,"low").values()),{"low"})
        for bad in ({},dict(options,extra="low"),dict(options,prior="high"),dict(options,tariff=None)):
            with self.assertRaises(ValueError):sp.apply(bad,1,"low")

    def test_summary_match_is_not_test_success(self):
        commands=["echo unrelated", "pytest -q | tail", "pytest -q", "pytest -q", "pytest -q"]
        values=[("hello",0,""),("3 passed",0,"pass"),("1 failed",0,"fail"),("1 failed",1,"fail"),("?",1,"")]
        assistant=dict(role="assistant",extra=dict(actions=[
            dict(tool_call_id=str(i),command=c) for i,c in enumerate(commands)]))
        msg=[assistant]+[dict(role="tool",tool_call_id=str(i),content=dict(output=v,returncode=code))
                         for i,(v,code,_) in enumerate(values)]
        ev=evidence.batch(msg)
        from hashlib import sha256
        for c in ev["calls"]:c["output_hash"]=sha256(c.pop("output").encode()).hexdigest()
        labels=[v[2] for v in values]
        with patch.dict(sys.modules,evidence=evidence):
            got=sp.attribution(msg,len(msg),ev,labels,["","","","fail",""])
            with self.assertRaisesRegex(ValueError,"admission"):
                sp.attribution(msg,len(msg),ev,labels,["","pass","","fail",""])
        self.assertEqual([c["tool_index"] for c in got],[1,2,3,4])
        self.assertEqual([c["why"] for c in got],["unparsed_command","exit_mismatch","accepted","no_summary"])
        check=dict(signals=got,tools=5,runners=3,valid_calls=5,parsed_pass=1,parsed_fail=2,
                   accepted_pass=0,accepted_fail=1)
        sp.compare_signal(check,ev["calls"],"example")
        for field,wrong in (("tool_index",0),("output","other"),("code",23),("accepted","pass")):
            altered=deepcopy(check)
            altered["signals"][0][field]=wrong
            with self.assertRaises(ValueError):sp.compare_signal(altered,ev["calls"],"wrong")

    def test_retry_and_opening_are_not_counterfactuals(self):
        entry=dict(arm="alias",index=3,step=1,attempt=1,request_id="r",session="s",trace_sha256="sealed",
                   source_hash="input",kind="opening",tools=0,valid_calls=0,runners=0,
                   signals=[],parsed_pass=0,parsed_fail=0,accepted_pass=0,accepted_fail=0,held=None,
                   candidates=0,actual="low",utility_sha256=None,**dict.fromkeys(sp.MODES))
        choice=dict(session="s",evidence={"kind":"opening","calls":[]},calibration_id="r",
                    effort="low",source_hash="input",step=1,attempt=1)
        head=dict(session="s",trace_sha256="sealed")
        sp.compare_event(entry,choice,head,None)
        for change in ({"actual":"high"},{"session":"z"},{"prior":"low"},{"kind":"retry"},{"source_hash":"changed"}):
            with self.assertRaises(ValueError):sp.compare_event(entry|change,choice,head,None)
        r=entry|dict(kind="tools",tools=1,valid_calls=1,candidates=2,**dict.fromkeys(sp.MODES,"low"))
        result=sp.stats([entry,r|dict(prior="medium"),r|dict(prior="medium")])["alias"]
        self.assertEqual(result["batches"],2)
        self.assertEqual(result["effects"]["prior"],dict(changed=2,tasks=1,higher=2))
