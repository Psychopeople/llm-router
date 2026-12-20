import unittest
from .audit import validate


class ReplayChecks(unittest.TestCase):
    def setUp(self):
        self.ev = dict(kind="tools", calls=[dict(original_issue="error", issue="search_miss",
                                                test_runner=False, returncode=1)])
        self.choice = dict(calibration_id="req", input_sha256="hash", effort="low", failures=0,
                           policy="E", utility={"chosen": "keep"}, evidence=self.ev)
        self.replay = dict(digest="hash", effort="low", previous_policy="medium", raw_current="medium",
                           changes=["search_miss"])

    def test_marginal_filter(self):
        row = validate(self.choice, self.replay, "low")
        self.assertEqual(row["original_current"], "medium")
        self.assertEqual(row["original_issues"], "error")

    def test_corrupt_replay(self):
        for key, bad in (("changes", []), ("effort", "high"), ("digest", "h")):
            with self.assertRaisesRegex(ValueError, "req"):
                validate(self.choice, {**self.replay, key: bad}, "low")

    def test_runner_cannot_be_filtered(self):
        self.ev["calls"][0].update(test_runner=True)
        with self.assertRaisesRegex(ValueError, "req"):
            validate(self.choice, self.replay, "low")

    def test_c_does_not_use_utility_or_skip_error(self):
        self.choice.update(policy="C", failures=1)
        self.ev["calls"] = [dict(issue="error")]
        self.replay.update(changes=[], raw_current="low")
        with self.assertRaisesRegex(ValueError, "req"):
            validate(self.choice, self.replay, "low")
        self.replay.update(raw_current="medium", effort="medium")
        self.choice.update(effort="medium")
        validate(self.choice, self.replay, "low")
