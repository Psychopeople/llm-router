"""Exercises the real Go process offline. Build it first with python -m policy07.build."""
from copy import deepcopy
import unittest

from dynamic.test_evidence import assistant, result
from .build import CACHE
from .decision import Decisions

PASS = "1 passed in 0.10s"
FAIL = "1 failed in 0.10s"


class RoutingTests(unittest.TestCase):
    def start(self, mode="bidir"):
        router = Decisions(mode, CACHE)
        self.addCleanup(router.close)
        self.assertEqual(router.decide([dict(role="user", content="issue")], {})["effort"], "low")
        self.agent = router
        return router

    def check(self, level, cmd, code=0, text="x"):
        seq = [assistant(cmd), result(code=code, output=text)]
        orig = deepcopy(seq)
        d = self.agent.decide(seq, {})
        self.assertEqual(d["effort"], level, d)
        self.assertEqual(seq, orig)
        self.assertNotIn("output", d["evidence"]["calls"][0])
        return d

    def high(self):
        self.start()
        self.check("medium", "false", 1)
        self.check("high", "false", 1)

    def test_adjacent_candidates_distinct_reads_then_recovery(self):
        self.high()
        d = self.check("high", "cat x")
        self.assertEqual(set(d["utility"]["actions"]), {"keep", "down"})
        self.assertFalse(d["utility"].get("pace"))
        d = self.check("medium", "git diff", text="patch")
        self.assertEqual(d["utility"]["chosen"], "keep")
        self.assertEqual(d["guard"]["applied"], "down")
        self.assertEqual(d["guard"]["reason"], "distinct_reads")
        self.assertGreaterEqual(d["guard"]["down_gain_micro_usd"], d["guard"]["margin_micro_usd"])
        d = self.check("medium", "cat x")
        self.assertEqual(set(d["utility"]["actions"]), {"keep", "effort_up", "down"})
        self.check("medium", "git diff", text="patch")
        self.check("medium", "git status", text="M a")
        self.check("low", "git diff --check", text="")
        d = self.check("medium", "pytest", 1, FAIL)
        self.assertEqual(set(d["utility"]["actions"]), {"keep", "effort_up"})
        self.check("low", "pytest", 0, PASS)

    def test_test_gate_independent_of_other_tests(self):
        self.start()
        self.check("medium", "pytest a", 1, FAIL)
        self.check("high", "pytest b", 2, "collection error")
        self.check("high", "pytest c", 0, PASS)
        self.check("high", "pytest a", 0, PASS)
        self.check("high", "ls")
        self.check("high", "git diff", text="patch")
        self.check("medium", "pytest b", 0, PASS)
        self.check("medium", "pytest b", 0, PASS)
        self.check("low", "go test ./...", 0, "ok  x/pkg  0.03s")

    def test_mixed_batches_do_not_release(self):
        self.high()
        for cmd, code in (("which unknown",127), ("cat x",1), ("sed -i 's/a/b/' a",0),
                          ("pytest -q | tail",0), ("rg missing",1), ("git apply x",0)):
            seq = [assistant("pytest", cmd), result(0, 0, PASS), result(1, code, "")]
            self.assertEqual(self.agent.decide(seq, {})["effort"], "high")
        incomplete = [assistant("pytest", "ls"), result(0, 0, PASS)]
        self.assertEqual(self.agent.decide(incomplete, {})["effort"], "high")
        truncated = [assistant("pytest"), result(output_tail=PASS, elided_chars=50)]
        self.assertEqual(self.agent.decide(truncated, {})["effort"], "high")
        d = self.agent.decide([assistant("pytest", "cat file"), result(1, 0, "file"), result(0, 0, PASS)], {})
        self.assertEqual(d["effort"], "medium")
        self.assertEqual(d["tests"], ["", "pass"])

    def test_no_stale_or_recycled_evidence(self):
        self.high()
        self.check("high", "cat a")
        self.check("high", "cat b")
        self.check("high", "ls", text="a b")
        self.check("high", "pytest | tail -1", text=FAIL)
        self.check("high", "cat foo")
        self.check("high", "python -c 'print(1)'")
        self.check("high", "git diff", text="change")
        for finish in ("length", "stop"):
            d = self.agent.decide([dict(role="user", extra=dict(interrupt_type="FormatError"))],
                                  dict(finish=finish, outcome="format_error"))
            self.assertEqual(d["effort"], "high")
            self.assertNotIn("guard", d)
        self.check("medium", "git status", text="M a")
        self.check("medium", "pytest", 0, FAIL)  # contradiction cannot release
        self.check("medium", "cat foo", text="file")
        self.check("medium", "git status", text="M foo")

    def test_batch_once_and_isolation(self):
        a = self.start()
        self.check("medium", "false", 1)
        seq = [assistant("ls", "git diff"), result(0, 0, "a"), result(1, 0, "patch")]
        self.assertEqual(a.decide(seq, {})["guard"]["read_batches"], 1)
        b = self.start()
        self.assertEqual(b.decide(seq, {})["effort"], "low")
        self.assertEqual(a.decide([assistant("head b"), result(output="file")], {})["effort"], "low")
        with self.assertRaises(ValueError):
            a.decide([dict(role="user")], {})

    def test_patch_review_is_not_a_test(self):
        self.high()
        stats = " 1 file changed, 3 insertions(+), 1 deletion(-)"
        cmd = "cd /repo && git diff --stat && git diff --check && git diff -- x | head -80"
        d = self.check("medium", cmd, text=stats)
        self.assertEqual(d["guard"]["signal"], "checked_patch")
        self.assertEqual(d["tests"], [""])
        self.check("medium", cmd, text=stats)
        self.check("high", "pytest", 1, FAIL)
        d = self.check("high", cmd, text=stats)
        self.assertEqual(d["guard"]["pending_tests"], 1)
        self.check("medium", "pytest", text=PASS)

    def test_old_E_does_not_release_on_reads(self):
        self.start("E")
        self.check("medium", "false", 1)
        self.check("medium", "ls")
        d = self.check("medium", "cat file", text="file")
        self.assertNotIn("guard", d)
        self.assertEqual(self.check("low", "pytest", 0, PASS)["utility"]["pace"], "faster")
