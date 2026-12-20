"""Offline edge cases for original-vs-summary Open-Jev predictions."""
from copy import deepcopy
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import direct_contrast as dc
from . import audit


class ContrastTest(unittest.TestCase):
    def test_warmup_checks_initial_logits_and_ignores_duration_only(self):
        import json
        from hashlib import sha256
        from unittest.mock import patch
        old=dict(logits={"probe":[.02,.04]},scores={},answers={},processed=9,logical=12,
                 state_hash="state",question_hash="question")
        stamp=sha256(json.dumps(old,sort_keys=True,separators=(",",":")).encode()).hexdigest()
        def startup(arm,prompt,questions):
            self.assertEqual((arm,prompt),("classifier","Run the focused tests."))
            self.assertEqual(list(questions["probe"]["criteria"]),["test","edit"])
            return dict(old,compute_ms=99)
        with patch.object(dc,"WARMUP_SHA",stamp):
            dc.warmup(startup)
            with self.assertRaisesRegex(ValueError,"startup"):
                dc.warmup(lambda *args:dict(old,logical=13))
        dc.same_control("abc",dict(old,compute_ms=20),dict(old,compute_ms=10))
        for name in old:
            with self.assertRaisesRegex(ValueError,"abc "+name):
                dc.same_control("abc",dict(old,**{name:None}),old)

    def inputs(self):
        proofs, inputs, events = {}, [], []
        queues = {i: [i] for i in audit.WORKERS}
        for i in audit.WORKERS:
            key = str(i) * 32
            info = dict(index=i, request_id=key, step=1, kind="opening", native_fits=0,
                        native_hash="a"*64, question_hash="b"*64, summary_hash="c"*64)
            inputs.append(info)
            events.append(dict(key=key, index=i, arm="classifier", effort="low", choice={"judge": True}))
            probs = dict(low=.25, medium=.5, high=.25)
            answers = dict(choice="medium", probabilities=probs, confidence=.25)
            result = dict(logits=dict(route=[0, math.log(2)*audit.PINS["jev"]["temperature"], 0]),
                          scores=dict(route=probs), answers=dict(route=answers), processed=4100,
                          logical=12285, state_hash="a"*64, question_hash="b"*64, compute_ms=40)
            proofs[key] = dict(row=info.copy(), sizes=[4094, 4095, 4096], control=True,
                               selected="medium", native=result)
        return proofs, inputs, events, queues

    def test_exact_limit_scored_larger_input_skipped_without_changing_denominator(self):
        proofs, inputs, events, queues = self.inputs()
        d = proofs["1"*32]
        d["sizes"][-1] += 1
        d["native"] = None
        del d["selected"]
        rows = dc.compare(proofs, inputs, events, queues, True)
        self.assertIsNone(rows[1]["native"])
        stats = dc.stats(rows)["opening"]
        self.assertEqual((stats["n"], stats["over"], stats["higher"], stats["changed"],
                          stats["over_http"], stats["controls"]), (4, 1, 3, 3, 3, 4))

    def test_wrong_label_hash_logits_or_unjustified_omission_are_rejected(self):
        orig = self.inputs()
        for k, x in (("selected", "low"), ("native", None), ("sizes", [4097]*3), ("control", False)):
            data = deepcopy(orig)
            data[0]["0"*32][k] = x
            with self.assertRaises(ValueError):
                dc.compare(*data, True)
        for k, x in (("state_hash", "c"*64), ("logits", dict(route=[0, 0, 0])), ("logical", 0)):
            data = deepcopy(orig)
            data[0]["0"*32]["native"][k] = x
            with self.assertRaises(ValueError):
                dc.compare(*data, True)
        data = deepcopy(orig)
        del data[0]["1"*32]
        with self.assertRaises(ValueError):
            dc.compare(*data, True)

    def test_cache_identity_and_separate_controls(self):
        calls = []
        def predict(arm, value, q):
            calls.append(arm)
            return dict(state_hash=dc.hash_json(value), question_hash=dc.hash_json(q))
        with TemporaryDirectory() as d:
            opts = (Path(d), predict, "e"*32, ["visible"], dict(route=1))
            import json
            stamp="a"*64
            for tag in ("native","native","summary","summary"):
                dc.infer_cached(*opts,tag,"classifier",stamp)
            self.assertEqual(len(calls),3)
            self.assertEqual(len(list(Path(d).glob("*.json"))),1)
            for raw,arm,model in ((["changed"],"classifier",stamp),(["visible"],"dual",stamp),
                                  (["visible"],"classifier","b"*64)):
                with self.assertRaisesRegex(ValueError,"cached response"):
                    dc.infer_cached(*opts[:3],raw,dict(route=1),"native",arm,model)
            path,=Path(d).glob("*.json")
            record=json.loads(path.read_bytes())
            record["response"]["logits"]=[1000]
            path.write_text(json.dumps(record))
            with self.assertRaisesRegex(ValueError,"cached response"):
                dc.infer_cached(*opts,"native","classifier",stamp)
            self.assertEqual(len(calls),3)

    def test_rust_return_channel_receives_only_eligible_choices(self):
        row = dict(request_id="x", kind="tools")
        probe = dict(request_id="y", kind="tools")
        def measured(visit):
            self.assertIsNone(visit(probe, [], {}, "summary"))
            self.assertEqual(visit(row, [], {}, "summary"), "response")
            return [dict(row, selected="low"), dict(probe, selected="high")]
        vals = {"x": dict(row=row, native="response"), "y": dict(row=probe, native=None)}
        self.assertEqual(dc.worker(measured, vals, "return"), {"x":"low"})

    def test_inputs_must_cover_all_confirmed_ids_and_trace_sources(self):
        key="1"*32
        h=dc.hash_json
        q={"route":"prompt"}
        record=dict(question_hash=h(q),state_hash=h("summary"))
        c=dict(judge=record,session="s",opening_sha256="x",evidence=dict(kind="opening"))
        event=dict(arm="classifier",choice=c,key=key,step=1,attempt=1,index=9)
        queues={1:[9],3:[]}
        item=dict(row=dict(request_id=key,step=1,attempt=1,index=9,kind="opening",
                           question_hash=h(q),summary_hash=h("summary"),native_hash=h("raw")),
                  questions=q,control="summary",state="raw")
        ledger=([event],queues,{"s":"trace"})
        ids={1:[key]}
        proof=dict(item["row"],session="s",trace_sha256="trace",node=1,opening_sha256="x")
        dc.check_work([item],ids,ledger,windows=[proof])
        with self.assertRaisesRegex(ValueError,"missing independent windows"):
            dc.check_work([item],ids,ledger)
        # A changed native state with its *own* valid hash still cannot replace the witness.
        altered=dict(item,state="not from the trajectory",row=dict(item["row"],native_hash=h("not from the trajectory")))
        for test,window in ((altered,proof),(item,dict(proof,trace_sha256="stale")),
                            (item,dict(proof,session="other")),(item,dict(proof,node=3))):
            with self.assertRaisesRegex(ValueError,"native window drift"):
                dc.check_work([test],ids,ledger,windows=[window])
        for items,owners in (([],ids),([item],{3:[key]}),([item,item],ids),([item],{1:[key,key]}),
                             ([dict(item,state="replaced")],ids),([dict(item,control=None)],ids),
                             ([dict(item,row=dict(item["row"],attempt=2))],ids)):
            with self.subTest(owners=owners),self.assertRaises(ValueError):
                dc.check_work(items,owners,ledger,windows=[proof])
        items=[]
        by_arm=[]
        for a,k in (("dual","2"*32),("complexity","3"*32)):
            items.append(dict(item,row=dict(item["row"],request_id=k,arm=a,opening="x",trace="trace")))
            by_arm.append(dict(event,arm=a,key=k))
        ids={1:[e["key"] for e in by_arm]}
        dc.check_work(items,ids,(by_arm,*ledger[1:]),True)
        items[-1]["row"]["trace"]="other"
        with self.assertRaisesRegex(ValueError,"trajectory"):
            dc.check_work(items,ids,(by_arm,*ledger[1:]),True)

    def test_format_retry_has_to_match_before_skipping(self):
        from . import direct_input as di
        row=dict(ids=["a","b"],session="s")
        choices=[dict(calibration_id=k,session="s",reason=reason)
                 for k,reason in zip(row["ids"],("classifier","format_retry"))]
        messages=[dict(extra=dict(calibration_id=k)) for k in row["ids"]]
        self.assertEqual(len(list(di.positions(row,messages,[0,1],choices))),2)
        with self.assertRaisesRegex(ValueError,"count"):di.positions(row,messages,[0],choices)
        for wrong in (dict(calibration_id="c"),dict(session="other")):
            with self.assertRaisesRegex(ValueError,"identity"):
                di.positions(row,messages,[0,1],[choices[0],dict(choices[1],**wrong)])
        messages[1]["extra"]["calibration_id"]="c"
        with self.assertRaisesRegex(ValueError,"identity"):di.positions(row,messages,[0,1],choices)

    def test_assets_change_when_weight_or_tokenizer_changes(self):
        from unittest.mock import patch
        with TemporaryDirectory() as d,patch("importlib.metadata.version",return_value="test"):
            root=Path(d)
            hf=root/"data/hf/hub/models--org--model/snapshots/test"
            matrices=root/"qbench/cache/int8"
            hf.mkdir(parents=True)
            matrices.mkdir(parents=True)
            cfg=dict(model_id="org/model",revision="test",max_length=4096)
            (hf/"base.safetensors").write_bytes(b"weights")
            (hf/"tokenizer.json").write_bytes(b"template")
            with self.assertRaisesRegex(ValueError,"weights"):dc.local_assets(root,cfg)
            for n in range(150):(matrices/f"{n}.safetensors").write_bytes(bytes([n]))
            stamp=dc.local_assets(root,cfg)
            (hf/"tokenizer.json").write_bytes(b"Template")
            self.assertNotEqual(dc.local_assets(root,cfg)["base"],stamp["base"])
            (matrices/"0.safetensors").write_bytes(b"X")
            self.assertNotEqual(dc.local_assets(root,cfg)["quantized"],stamp["quantized"])

class OriginalLengthCheck(unittest.TestCase):
    def test_native_length_check_precedes_transport(self):
        from unittest.mock import Mock,patch
        from . import jev_window as guard
        state=[{"role":"user","content":"a\nb"}]
        questions={"route":{}}
        send=Mock(return_value="received")
        tokenizer=object()
        with patch.object(guard,"upstream") as make:
            compile_request,encode=Mock(),Mock()
            make.return_value=(compile_request,encode)
            callback=guard.bind(send,tokenizer)
            encode.side_effect=ValueError(guard.OVER)
            with self.assertRaisesRegex(ValueError,"max_length"):
                callback(state,questions)
            send.assert_not_called()
            self.assertIs(encode.call_args.args[0].tokenizer,tokenizer)
            self.assertEqual(encode.call_args.args[0].max_length,4096)
            self.assertIs(encode.call_args.args[1],compile_request.return_value)
            encode.side_effect=None
            self.assertEqual(callback(state,questions),"received")
            compile_request.assert_called_with(state,questions)
            send.assert_called_once_with(state,questions)
            self.assertIs(send.call_args.args[0],state)
            self.assertIs(send.call_args.args[1],questions)

    def test_reject_invalid_callbacks_and_limits(self):
        from . import jev_window as guard
        for options in ((None,object(),4096),(print,None,100),(print,object(),True),(print,object(),0)):
            with self.subTest(options=options),self.assertRaises(ValueError):
                guard.bind(*options)
