import unittest

from .decision import Direct, select, uniform
from .plan import CASES, INDICES


class Selectors(unittest.TestCase):
    def test_hard_minimum(self):
        for i in INDICES:
            x = [select("argmin", CASES[i]["id"], s, 10000)[0] for s in range(2, 12)]
            self.assertEqual(x, ["high"]*3 + ["medium"]*4 + ["low"]*3)
        _, a = select("argmin", "x", 6, 10000)
        self.assertAlmostEqual(a["cost_micro"][0], 967.92)
        self.assertAlmostEqual(a["cost_micro"][2], 1143.42)
        self.assertEqual(a["selection"], [0, 1, 0])

    def test_smoothing_and_quantiles(self):
        for i in INDICES:
            t = CASES[i]["id"]
            for s in range(2, 31):
                level, a = select("sample", t, s, 200)
                other, b = select("stable", t, s, 60000)
                self.assertEqual(a["selection"], b["selection"])
                self.assertAlmostEqual(sum(a["selection"]), 1.)
                self.assertTrue(all(0 < p < 1 for p in a["selection"]))
                self.assertEqual(a["draw"], uniform(t, s))
                self.assertEqual(b["draw"], uniform(t, 2))
                if s == 2:
                    self.assertEqual(level, other)
                if s == 4:
                    self.assertEqual(a["outputs"], [106.75, 176.25, 253.75])
                if s == 9:
                    self.assertEqual(a["outputs"], [110.5, 327., 460.75])

    def test_batch_and_retry(self):
        calls = [dict(id=str(i), function=dict(name="bash", arguments='{"command":"ls"}'))
                 for i in (1, 2)]
        batch = [dict(role="assistant", tool_calls=calls)] + [
            dict(role="tool", tool_call_id=str(i), extra=dict(returncode=0),
                 content='{"returncode":0,"output":"ok"}') for i in (2, 1)]
        last = {"usage": {"prompt_tokens": 200, "completion_tokens": 11}}
        for arm in ("argmin", "sample", "stable"):
            r = Direct(arm, "check")
            self.assertEqual(r.decide([dict(role="user")], {})["effort"], "low")
            c = r.decide(batch, last)
            self.assertEqual(len(c["evidence"]["calls"]), 2)
            self.assertEqual(c["direct"]["length"], 211)
            self.assertEqual(c["direct"]["step"], 2)
            self.assertEqual(c["effort"], "high")
            for _ in range(2):
                out = r.decide([dict(role="user", extra={"interrupt_type": "FormatError"})], last)
                self.assertEqual(out["effort"], c["effort"])
                self.assertIsNone(out["direct"])
                self.assertFalse(out["evidence"]["calls"])
            self.assertEqual(r.decide(batch, last)["direct"]["step"], 3)


if __name__ == "__main__":
    unittest.main()
