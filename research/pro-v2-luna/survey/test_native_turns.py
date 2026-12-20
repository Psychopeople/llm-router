"""Offline contracts for the two extra upstream input paths."""
from copy import deepcopy
import unittest
from . import native_turns as nt, direct_contrast as dc


class Tokenizer:
    def apply_chat_template(self,messages,**kwargs):
        return messages[0]["content"]

    def __call__(self,msgs,**kwargs):
        assert not kwargs["truncation"]
        return {"input_ids":[list(range(len(msg))) for msg in msgs]}


class TurnTests(unittest.TestCase):
    def test_compiles_every_option_and_both_questions(self):
        records=[dict(id="tier",answer_keys=["fast","strong"]),dict(id="thinking",answer_keys=["off","high","max"])]
        prompts=lambda q:q["answer_keys"]
        self.assertEqual(dc.lengths(Tokenizer(),records,prompts,"dual"),[4,6,3,4,3])
        with self.assertRaises(ValueError):dc.lengths(Tokenizer(),records[:1],prompts,"dual")
        with self.assertRaises(ValueError):dc.lengths(Tokenizer(),records,prompts,"classifier")
        with self.assertRaises(ValueError):dc.lengths(Tokenizer(),records,prompts,"complexity")
        tiers=[dict(id="tier",answer_keys=["SIMPLE","MEDIUM","COMPLEX","REASONING"])]
        self.assertEqual(dc.lengths(Tokenizer(),tiers,prompts,"complexity"),[6,6,7,9])

    def test_controls_and_clipped_scores_are_not_interchangeable(self):
        from . import audit, routing
        if not all((audit.CACHE/f"{n}.json.gz").exists() for n in range(5)):
            self.skipTest("requires original checkpoints")
        data=audit.load()
        _,events,_=audit.audit(data)
        groups=("dual","saving","complexity")
        known={arm:{e["index"] for e in events if e["arm"]==arm} for arm in groups}
        overlap=set.intersection(*known.values())
        if not overlap:
            self.skipTest("requires one matched opening")
        idx=min(overlap)
        blocks={arm:[e for e in events if e["index"]==idx and e["arm"]==arm] for arm in groups}
        test={}
        for arm in ("dual","complexity"):
            case=blocks[arm][0]
            rec=case["choice"]["judge"]
            key=case["key"]
            row=dict(arm=arm,request_id=key,index=idx,summary_hash=rec["state_hash"],native_hash="e"*64,
                     question_hash=rec["question_hash"],opening=case["choice"]["opening_sha256"],
                     trace="0"*64,native_bytes=1000)
            # Synthetic score fixture: only tests accounting, not model behavior.
            native={k:deepcopy(rec[k]) for k in ("answers","scores","logits","question_hash","compute_ms")}
            if arm=="dual":
                row.update(saving_trace="e"*64,saving_id=blocks["saving"][0]["key"],
                           user_chars=4150,latest_chars=4003,cutoff=1)
                selected={label:routing.cw_decision(native,label=="saving") for label in ("dual","saving")}
                sizes=[103]*5
            else:
                repeated={e["key"]:case["effort"] for e in blocks[arm] if e["choice"].get("judge")}
                row.update(calls=len(repeated),same_as_opening=len(repeated),skipped=0,distinct=1,
                           prefix_states=[row["native_hash"]]*len(repeated),
                           state_chain=nt.digest([row["native_hash"]]*len(repeated)),
                           retry=len(blocks[arm])-len(repeated),outer_changes=0)
                selected={arm:dict(effort=case["effort"],tier=rec["answers"]["tier"]["choice"],
                            reason="jev_classifier",lite_alias="luna-"+case["effort"],identical_input=repeated)}
                sizes=[204]*4
            native.update(state_hash=row["native_hash"],processed=300,logical=sum(sizes))
            test[key]=dict(native=native,row=row,control=True,sizes=sizes,selected=selected)
        args=[events,{i:s["queue"] for i,s in enumerate(data)},{},False]
        checked=nt.validate(test,*args)
        self.assertEqual(len(checked),3)
        self.assertEqual(sum(v["control"] for v in checked),2)
        self.assertEqual(sum(v["different"] for v in checked),0)
        self.assertEqual(nt.summarize(checked)["complexity"]["matched"],len(repeated))
        for arm in ("dual","complexity"):
            key=blocks[arm][0]["key"]
            for field,new in (("native_hash","b"*64),("summary_hash","z"*64),("opening","x"*64)):
                altered=deepcopy(test)
                altered[key]["row"][field]=new
                with self.assertRaises(ValueError):nt.validate(altered,*args)
            altered=deepcopy(test)
            altered[key]["sizes"][-1]=4097
            with self.assertRaises(ValueError):nt.validate(altered,*args)
        altered=deepcopy(test)
        altered[blocks["dual"][0]["key"]]["row"]["latest_chars"]=4000
        with self.assertRaises(ValueError):nt.validate(altered,*args)
        for field,changed in (("state_chain","f"*64),("distinct",2),("prefix_states",["a"*64])):
            altered=deepcopy(test)
            altered[key]["row"][field]=changed
            with self.assertRaises(ValueError):nt.validate(altered,*args)
        altered=deepcopy(test)
        altered[key]["selected"]["complexity"]["identical_input"]["unrelated"]="medium"
        with self.assertRaises(ValueError):nt.validate(altered,*args)
        with self.assertRaises(ValueError):nt.validate(test,events,args[1],{},True)
