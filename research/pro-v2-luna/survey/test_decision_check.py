from copy import deepcopy
from types import SimpleNamespace
import unittest
from . import decision_check as dc


class ProofTest(unittest.TestCase):
    def setUp(self):
        self.events=[dict(arm="dual",key="a",index=3,choice=dict(effort="low",reason="x",judge={"id":"a"})),
                     dict(arm="dual",key="b",index=3,choice=dict(effort="low",reason="format_retry"))]
        [self.row]=dc.pack_rows(self.events)
        j=self.row["choice"]["judge"]
        j.update(question_hash="q",scores={},answers={})
        self.p=dict(request_id="a",arm="dual",index=3,input=dc.fingerprint(self.row),
                    decision=dc.validate_selection(self.row,dc.decision(self.row)),calibration=dc.calibration_digest("a",j))

    def test_complete_requires_unique_evidence(self):
        self.assertEqual(dc.validate([self.p],self.events,True),[self.p])
        self.assertEqual(dc.validate([],self.events,False),[])
        for proof in ([],[self.p,self.p],[dict(self.p,request_id="other")],[dict(self.p,index=4)],
                      [dict(self.p,decision="c"*64)],[dict(self.p,calibration="d"*64)]):
            with self.assertRaises(ValueError):dc.validate(proof,self.events,True)

    def test_rejects_changed_answer_or_choice(self):
        events=deepcopy(self.events)
        events[0]["choice"]["judge"]["id"]="z"
        with self.assertRaises(ValueError):dc.validate([self.p],events,True)
        for s in ({"effort":"high","reason":"x"},{"effort":"low","reason":"y"},{"effort":"low"}):
            with self.assertRaises(ValueError):dc.validate_selection(self.row,s)

    def test_validation_starts_from_raw_logits(self):
        questions=dict(tier={"type":"choice"})
        r=self.row
        answers=dict(tier={"probabilities":{"fast":.6,"strong":.4}})
        r["choice"]["judge"].update(arm="dual",question_hash=dc.fingerprint(questions),logits=dict(tier=[1.,0.]),
            scores=dict(tier=dict(fast=.6,strong=.4)),answers=answers)
        def compile_request(_,q):
            self.assertEqual(q,questions)
            return [dict(id="tier",answer_keys=["fast","strong"])]
        def format_response(_,v):
            self.assertEqual(v,[[.6,.4]])
            return {"answers":answers}
        def convert(raw,dtype):
            self.assertEqual(raw,[1.,0.])
            return 6.
        def softmax(t,dim):
            self.assertEqual((t,dim),(2.,0))
            return SimpleNamespace(tolist=lambda:[.6,.4])
        api=SimpleNamespace(tensor=convert,softmax=softmax,float32="float")
        dc.calibrated(r,questions,compile_request,format_response,api,3.)
        r["choice"]["judge"]["scores"]["tier"]["fast"]=.8
        with self.assertRaises(ValueError):dc.calibrated(r,questions,compile_request,format_response,api,3.)
