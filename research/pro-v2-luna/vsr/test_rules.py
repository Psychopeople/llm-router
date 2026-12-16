import unittest

from rules import active, balance, ladder, session
from replay import match

OPEN = dict(last="user", retry=False, after_tool=False)
TOOL = dict(last="tool", retry=False, after_tool=False)
REPAIR = dict(last="user", retry=True, after_tool=True)
ANSWER = {"task": "code", "difficulty": 2.5, "needs.tools": 0.1,
          "needs.deliberation": 0.1, "needs.verification": 0.1,
          "precise_facts": 0.01, "tool_use": 0.05, "correction": 0.1}


class PolicyTests(unittest.TestCase):
    def test_tool_loop_and_repair(self):
        self.assertFalse(active(OPEN))
        for t in (TOOL, REPAIR):
            self.assertTrue(active(t))
            self.assertEqual(ladder("low", t, "up"), "low")
            self.assertEqual(ladder("high", t, "down"), "high")
            self.assertEqual(session("low", t, {}), "low")

    def test_movable_when_unlocked(self):
        self.assertEqual(ladder(None, OPEN), "low")
        self.assertEqual(ladder("low", OPEN, "up"), "medium")
        self.assertEqual(ladder("high", OPEN, "up"), "high")
        self.assertEqual(ladder("medium", OPEN, "down"), "low")
        trace = {"chosen": "effort_up", "steps": {"effort_up": {"effort": "medium"}}}
        self.assertEqual(session("low", OPEN, trace), "medium")

    def test_priority(self):
        self.assertEqual(balance(ANSWER)[:2], ("code", "medium"))
        self.assertEqual(balance(dict(ANSWER, difficulty=4))[:2], ("frontier", "high"))
        self.assertEqual(balance(dict(ANSWER, task="facts", precise_facts=.8))[:2], ("facts", "low"))
        self.assertEqual(balance(dict(ANSWER, difficulty=0))[:2], ("fast", "none"))
        for extra in ({"task": "agentic"}, {"tool_use": .4}, {"needs.tools": .5}):
            self.assertEqual(balance({**ANSWER, **extra})[:2], ("agentic", "high"))
        with self.assertRaises(ValueError):
            balance({})

    def test_mismatch_stops_replay(self):
        def choose(held, t, j):
            return "low" if not j else "high"
        self.assertEqual(match(choose, [OPEN, TOOL, TOOL], "low"), 1)
        self.assertEqual(match(choose, [OPEN, TOOL, TOOL], "high"), 0)


if __name__ == "__main__":
    unittest.main()
