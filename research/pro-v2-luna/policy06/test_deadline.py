"""Deadline evidence and accounting regressions for the archived C/E comparison."""
import unittest
from unittest.mock import patch

from . import audit, deadline, metrics
from .fleet import CACHE, FROZEN, RUN


@unittest.skipUnless(RUN == "policy06", "archive-specific evidence")
class PublicDeadlineTests(unittest.TestCase):
    def test_ungraded_submission_keeps_its_six_bills(self):
        record = deadline.proof()
        tasks, groups, steps = metrics.load()
        self.assertEqual(tasks[20], deadline.TASK)
        self.assertEqual((groups["C"][20]["solved"], groups["C"][20]["nano"]), (0, 2558840))
        ids = [s["request_id"] for s in steps if (s["arm"], s["index"]) == ("C", "20")]
        self.assertEqual(ids, record["request_ids"])
        self.assertEqual(len(ids), 6)
        self.assertEqual(len(steps), 998)

    def test_reject_relabel_or_unrelated_request(self):
        source = metrics.read
        for key, bad in (("solved", "1"), ("verdict", "FAILED"), ("request_id", "other")):
            def changed(path):
                for row in source(path):
                    if path.parent == metrics.HERE and row["arm"] == "C" and row["index"] == "20":
                        if key in row:
                            row[key] = bad if key != "request_id" else "other-" + row["request_id"]
                    yield row

            with self.subTest(key=key), patch.object(metrics, "read", changed):
                with self.assertRaises(AssertionError):
                    metrics.load()


@unittest.skipUnless(RUN == "policy06" and (FROZEN/"router").is_file()
                     and all((CACHE/f"{i}.{suffix}").is_file() for i in range(5)
                             for suffix in ("json.gz", "replay.json")), "requires private snapshots")
class ReceiptTests(unittest.TestCase):
    def test_full_accounting(self):
        data = audit.collect()
        groups, events, details = audit.audit(data, True)
        self.assertEqual(len(details), 100)
        self.assertEqual(len(events), 998)
        self.assertEqual(len(set(r["request_id"] for r in events)), 998)
        self.assertEqual(sum(s["graded"] for g in groups.values() for s in g.values()), 99)
        self.assertEqual(sum(s["nano"] for g in groups.values() for s in g.values()), 329129490)
        self.assertEqual(details["C", 20]["verdict"], "TIMEOUT")
        self.assertEqual(details["C", 20]["passed"], "")
        case = data[2]["exported"]["C"][deadline.TASK]
        self.assertNotIn("row", case)
        self.assertNotIn("reward", case)

    def test_cannot_add_a_reward_or_change_both_cost_estimates(self):
        data = audit.collect()
        case = data[2]["exported"]["C"][deadline.TASK]
        case["reward"] = 1
        with self.assertRaisesRegex(ValueError, "pending submission"):
            audit.audit(data, True)
        del case["reward"]
        attempt = case["attempts"][0]
        receipt = next(x for x in data[0]["routing"] if x["calibration_id"] == attempt["calibration_id"])
        attempt["estimate"] += .01
        receipt["estimated_cost_usd"] += .01
        with self.assertRaisesRegex(ValueError, attempt["calibration_id"]):
            audit.audit(data, True)

    def test_cannot_drop_another_verdict(self):
        data = audit.collect()
        del data[2]["exported"]["E"][deadline.TASK]["row"]
        with self.assertRaisesRegex(ValueError, "another missing verdict"):
            audit.audit(data, True)
