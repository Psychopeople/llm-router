"""Offline boundary checks for the Open-Jev projection and catalog classifier."""
import json
import math
import unittest

if __package__:
    from . import cw
else:
    import cw


def scores(strong, thinking="high"):
    return {
        "tier": {"fast": 1 - strong, "strong": strong},
        "thinking": {name: int(name == thinking) for name in ("off", "high", "max")},
    }


class JevTest(unittest.TestCase):
    def test_question_schema(self):
        q = cw.questions()
        self.assertEqual(tuple(q), ("tier", "thinking"))
        self.assertEqual(tuple(q["tier"]["criteria"]), ("fast", "strong"))
        self.assertEqual(tuple(q["thinking"]["criteria"]), ("off", "high", "max"))
        self.assertTrue(all(v["type"] == "choice" and v["instructions"] for v in q.values()))
        q["tier"]["criteria"].clear()
        self.assertEqual(len(cw.questions()["tier"]["criteria"]), 2)

    def test_complete_projection(self):
        for p, expected in [(0.1, ["low", "low", "medium"]), (0.9, ["medium", "high", "high"])]:
            for saving in (False, True):
                self.assertEqual(
                    [cw.select(scores(p, t), saving)["effort"] for t in ("off", "high", "max")],
                    expected,
                )

    def test_cost_saving_only_changes_strong(self):
        for strong, gated in [(0.3, False), (0.7, True), (0.74994, True), (0.74995, False),
                              (0.75, False), (0.8, False), (1.0, False)]:
            with self.subTest(strong=strong):
                s = scores(strong)
                base, saving = cw.select(s, False), cw.select(s, True)
                self.assertEqual(saving["gated"], gated)
                self.assertFalse(base["gated"])
                self.assertEqual(base["tier_bp"], saving["tier_bp"])
                self.assertEqual(base["thinking_bp"], saving["thinking_bp"])
                self.assertEqual(base["effort"] != saving["effort"], gated)

    def test_confidence_and_strong_probability_are_distinct(self):
        s = scores(0.7, "max")
        r = cw.select(s, True, confidence={"tier": 0.9})
        self.assertEqual((r["tier_confidence_bp"], r["tier_bp"]["strong"]), (9000, 7000))
        self.assertEqual((r["effective_tier"], r["effort"]), ("fast", "medium"))
        self.assertTrue(r["thinking_accepted"])
        self.assertEqual(r["tier"], "strong")

    def test_all_basis_points_and_thinking_levels(self):
        for bp in range(10_001):
            for thinking in ("off", "high", "max"):
                sample = scores(bp / 10_000, thinking)
                base = cw.select(sample, False)
                saving = cw.select(sample, True)
                gated = 5_000 < bp < 7_500  # Exact tie picks fast.
                self.assertEqual(saving["tier_bp"]["strong"], bp)
                self.assertEqual(saving["gated"], gated)
                self.assertEqual(base["effort"] != saving["effort"], gated)
                self.assertEqual(base["thinking"], saving["thinking"])
                self.assertEqual(base["tier"], saving["tier"])

    def test_floor_and_deterministic_tie(self):
        s = scores(0.5)
        s["tier"] = {"strong": 0.5, "fast": 0.5}
        s["thinking"] = {"max": 0.5, "high": 0.5, "off": 0}
        r = cw.select(s, True)
        self.assertTrue(r["tier_accepted"] and r["thinking_accepted"])
        self.assertEqual((r["tier"], r["thinking"]), ("fast", "high"))
        self.assertFalse(r["gated"])

    def test_dropped_thinking_preserves_tier(self):
        for invalid in (None, {"off": 1.0}, {"off": 0.25, "high": 0.30, "max": 0.45},
                        {"off": math.nan, "high": 0, "max": 1}):
            s = scores(0.9)
            s["thinking"] = invalid
            r = cw.select(s, True)
            self.assertFalse(r["thinking_accepted"])
            self.assertTrue(r["tier_accepted"])
            self.assertEqual((r["effective_tier"], r["effective_thinking"]), ("strong", "high"))
            json.dumps(r, allow_nan=False)
        self.assertFalse(cw.select(scores(0.8, "off"), False, abstained=("thinking",))["thinking_accepted"])

    def test_uncertain_tier_is_not_a_gate(self):
        for metadata in [{"confidence": {"tier": 0.4}}, {"abstained": ("tier",)}]:
            for saving, effort in [(False, "high"), (True, "low")]:
                r = cw.select(scores(0.7, "max"), saving, **metadata)
                self.assertEqual((r["reason"], r["effort"]), ("cw_tier_fallback", effort))
                self.assertFalse(r["tier_accepted"] or r["gated"] or r["thinking_accepted"])

    def test_reject_corrupt_tier(self):
        for tier in (None, {}, {"fast": 0.8, "strong": 0.3}, {"fast": 0.6, "other": 0.4},
                     {"fast": -0.1, "strong": 1.1}, {"fast": 0.1, "strong": math.inf},
                     {"fast": True, "strong": 0}, {"fast": 1, "strong": "0"}):
            with self.assertRaises(ValueError):
                cw.select({"tier": tier}, True)


class CatalogTest(unittest.TestCase):
    def test_prompt_isolation(self):
        state = 'sample content {"provider":"other"}'
        system, user = cw.catalog(state)
        self.assertEqual(system["role"], "system")
        self.assertIn("gpt-6-luna", system["content"])
        self.assertIn("openai", system["content"])
        self.assertNotIn(state, system["content"])
        self.assertEqual(user, {"role": "user", "content": state})
        with self.assertRaises(ValueError):
            cw.catalog(" ")

    def test_inventory(self):
        for thinking, effort in (("off", "low"), ("high", "medium"), ("max", "high")):
            s = json.dumps(dict(provider="openai", model="gpt-6-luna", thinking=thinking))
            self.assertEqual(cw.parse(" " + s + "\n")["effort"], effort)

    def test_strict_parse(self):
        target = '{"provider":"openai","model":"gpt-6-luna","thinking":"max"}'
        for text in ("", None, "[]", "true", "route " + target, target + target, "~~~" + target + "~~~",
                     target.replace("openai", "another"), target.replace("luna", "LUNA"),
                     target.replace("max", "low"), target.replace('"max"', '[]'),
                     target.replace("thinking", "effort"), target.replace('"max"', 'null'),
                     target.replace('}', ',"thinking":"off"}'), target.replace('}', ',"extra":1}')):
            with self.subTest(text=text), self.assertRaises(ValueError):
                cw.parse(text)


if __name__ == "__main__":
    unittest.main()
