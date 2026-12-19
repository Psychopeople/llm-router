"""Offline edge cases for original-vs-summary Open-Jev predictions."""
from copy import deepcopy
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import direct_contrast as dc
from . import audit


class ContrastTest(unittest.TestCase):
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
            dc.infer_cached(*opts, "native")
            dc.infer_cached(*opts, "native")
            dc.infer_cached(*opts, "summary")
            self.assertEqual(len(calls), 2)
            with self.assertRaises(ValueError):
                dc.infer_cached(*opts[:3], ["changed"], dict(route=1), "native")

    def test_rust_return_channel_receives_only_eligible_choices(self):
        row = dict(request_id="x", kind="tools")
        probe = dict(request_id="y", kind="tools")
        def measured(visit):
            self.assertIsNone(visit(probe, [], {}, "summary"))
            self.assertEqual(visit(row, [], {}, "summary"), "response")
            return [dict(row, selected="low"), dict(probe, selected="high")]
        vals = {"x": dict(row=row, native="response"), "y": dict(row=probe, native=None)}
        self.assertEqual(dc.worker(measured, vals, "return"), {"x":"low"})
