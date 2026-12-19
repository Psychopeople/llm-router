"""Offline checks. First run prepare.py, then build the pinned Rust CLI."""
from hashlib import sha256
import json
import subprocess
import unittest

from . import binary, catalog, parse, questions, select, state


def scores(p=0.7, t="max"):
    return {"tier": {"fast": 1-p, "strong": p},
            "thinking": {k: int(k == t) for k in ("off", "high", "max")}}


def digest(value):
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


@unittest.skipUnless(binary().is_file(), "Build cw-native first (see cw_native/README.md)")
class Native(unittest.TestCase):
    def test_official_templates(self):
        q = questions()
        self.assertEqual(digest(q), "619cc38ac869a7ef3233cef6c4d8ccdeafc42409dca2494574c5687f44148877")
        self.assertEqual(set(q["tier"]["criteria"]["fast"]), {"what", "not_for"})
        self.assertEqual(list(q["thinking"]["criteria"]), ["off", "high", "max"])
        q["tier"]["criteria"]["fast"].clear()
        self.assertTrue(questions()["tier"]["criteria"]["fast"])
        prompt = catalog("unit example")
        self.assertEqual(digest(prompt), "ce601608d3d67aa8ddb3b55dc083f676310c9105c7fd99ee6ae822ec557689bf")
        self.assertNotIn("unit example", prompt[0]["content"])
        self.assertIn("unit example", prompt[1]["content"])

    def test_original_state_and_unicode_cutoff(self):
        data = "Coding task: " + "测"*4001 + "\nCompleted assistant turns: 1."
        result = state(data)
        self.assertEqual(result["latest_request"], "测"*4000 + "...")
        self.assertEqual(result["recent_context"], "Completed assistant turns: 1.")
        self.assertEqual(result["selected_thinking_mode"], "auto")
        self.assertIn(result["latest_request"], catalog(data)[1]["content"])
        self.assertEqual(state("tiny")["recent_context"], "No prior context.")
        with self.assertRaises(ValueError):
            state(" ")

    def test_base_confidence_then_gate(self):
        s = scores()
        # P(strong)=0.70 stays fixed. Confidence changes independently.
        for conf, passed, gate in [(0.49, False, False), (0.5, True, True), (0.8, True, True)]:
            r = select(s, True, confidence={"tier": conf, "thinking": 1.0})
            self.assertEqual((r["tier_accepted"], r["gated"]), (passed, gate))
            self.assertEqual(r["tier_bp"]["strong"], 7000)
            self.assertEqual(r["effort"], "medium" if passed else "low")
            self.assertEqual(r["tier_confidence_bp"], round(10_000*conf))
        for p, gated in [(0.74994, True), (0.74995, False), (0.75, False), (0.9, False)]:
            self.assertEqual(select(scores(p), True)["gated"], gated)

    def test_projection(self):
        for p, targets in [(0.1, ["low", "low", "medium"]), (0.9, ["medium", "high", "high"])]:
            for saving in (False, True):
                self.assertEqual([select(scores(p, t), saving)["effort"] for t in ("off", "high", "max")],
                                 targets)

    def test_dropped_effort_and_abstention(self):
        for extra in [{"confidence": {"tier": 0.9, "thinking": 0.49}}, {"abstained": ("thinking",)}]:
            r = select(scores(0.2), True, **extra)
            self.assertEqual((r["tier_accepted"], r["thinking_accepted"]), (True, False))
            self.assertEqual((r["thinking"], r["effective_thinking"], r["effort"]), ("max", "high", "low"))
        for saving in (False, True):
            r = select(scores(), saving, abstained=("tier",))
            self.assertEqual((r["gated"], r["tier_accepted"]), (False, False))
            self.assertEqual(r["effort"], "low" if saving else "high")

    def test_decision_validation(self):
        with self.assertRaises(ValueError):
            select(scores(), True, choices={"tier": "fast", "thinking": "max"})
        with self.assertRaises(ValueError):
            select({"tier": {"fast": 0.5, "strong": 0.9}}, False)
        malformed = scores()
        malformed["thinking"]["off"] = 1
        self.assertFalse(select(malformed, False)["thinking_accepted"])
        # A true tie is resolved by the upstream answer, if available.
        r = select(scores(0.5), False, choices={"tier": "strong", "thinking": "max"})
        self.assertEqual(r["tier"], "strong")

    def test_original_parser(self):
        raw = '{"provider":"openai","model":"gpt-6-luna","thinking":"max"}'
        self.assertEqual(parse("~~~\n" + raw + "\n~~~")["effort"], "high")
        self.assertEqual(parse(raw.replace("thinking", "effort").replace("max", "none"))["effort"], "low")
        self.assertEqual(parse(raw.replace("max", "high"))["effort"], "medium")
        self.assertIsNone(parse(raw.replace("max", "unknown"))["thinking"])
        for value in ["{}", raw.replace("openai", "other"), raw.replace("luna", "new"), raw + raw]:
            with self.assertRaises(ValueError):
                parse(value)

    def test_full_gate_sweep(self):
        # Cost-saving threshold at every basis point with independently valid confidence.
        requests = []
        for bp in range(10_001):
            p = bp / 10_000
            tier = dict(type="choice", choice="strong" if p > 0.5 else "fast", confidence=0.9,
                        probabilities={"fast": 1-p, "strong": p})
            requests.append(json.dumps(dict(op="select", saving=True, response={"answers": {"tier": tier}})))
        payload = ("\n".join(requests) + "\n").encode()
        result = subprocess.run([str(binary())], input=payload, check=True, capture_output=True, timeout=45)
        replies = result.stdout.splitlines()
        self.assertEqual(len(replies), 10_001)
        for bp, raw in enumerate(replies):
            native = json.loads(raw)["result"]
            self.assertEqual(native["tier"], "strong" if bp >= 7_500 else "fast")
            self.assertEqual(native["decision"].get("cost_saving_kept_fast", False), 5000 < bp < 7500)


if __name__ == "__main__":
    unittest.main()
