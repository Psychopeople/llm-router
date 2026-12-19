from copy import deepcopy
from hashlib import sha256
import json
import unittest

from . import gh_clock as g
from .metrics import latency_scope


class TimingTest(unittest.TestCase):
    def setUp(self):
        self.seq = []
        prior = []
        for i in range(50):
            fb = {"solved": 0, "usd": i/1000, "effort": "low"}
            self.seq.append(dict(sequence=i, index=49-i, decision={"n":i}, feedback=fb,
                prior_hash=sha256(json.dumps(prior, sort_keys=True).encode()).hexdigest()))
            prior.append(fb)

    def test_prefixes_are_measured_before_feedback_and_repeated_exactly_three_times(self):
        original = deepcopy(self.seq)
        observed = []
        def choose(history):
            observed.append(len(history))
            return {"n": len(history)}
        clock = iter([0, 1000, 2000, 5000, 6000, 8000]*50)
        rows = g.measure(self.seq, choose, lambda: next(clock))
        self.assertEqual(self.seq, original)
        self.assertEqual(observed, [i for i in range(50) for _ in range(3)])
        self.assertEqual(g.validate(rows, self.seq, True), [.002]*50)
        self.assertEqual(latency_scope("adaptive"), "worker_only_excludes_selector")
        self.assertEqual(latency_scope("table"), "worker_with_cached_vela")

    def test_unconfirmed_history_changed_selection_and_incomplete_coverage(self):
        with self.assertRaisesRegex(ValueError, "decision"):
            g.measure(self.seq, lambda h: {"n": 10})
        rows = g.measure(self.seq, lambda h: {"n":len(h)})
        for invalid in (rows[:-1], [rows[0]]*50, [dict(rows[0],elapsed_ns=[1,-2,3])]+rows[1:]):
            with self.assertRaises(ValueError):
                g.validate(invalid, self.seq, True)
        self.seq[3]["feedback"]["usd"] = 12
        with self.assertRaisesRegex(ValueError, "prefix"):
            g.measure(self.seq, lambda h: {"n":len(h)})
