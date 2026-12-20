"""Regression tests for redacted actions and the local receipt snapshots."""
import copy
import unittest

from .audit import CACHE, load, reconcile, validate
from .decision import select


class TestSelection(unittest.TestCase):
    def test_direct(self):
        task = "check"
        level, trace = select("stable", task, 4, 12345)
        row = dict(policy="stable", calibration_id="req", effort=level, step=4, direct=trace,
                   evidence=dict(selector="stable", task=task, step=4, kind="tools", prompt=12000, output=345))
        validate(row, task, "low")
        for key, changed in (("draw", .999), ("selection", [.5, .25, .25]), ("length", 12)):
            with self.assertRaisesRegex(ValueError, "req"):
                validate({**row, "direct":dict(trace, **{key:changed})}, task, "low")
        with self.assertRaisesRegex(ValueError, "req"):
            validate(dict(row, effort="low"), task, "low")


class TestSnapshots(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        files = [CACHE/f"{i}.json.gz" for i in range(5)]
        if not all(path.is_file() for path in files):
            raise unittest.SkipTest("Local snapshots only")
        cls.data = [load(path) for path in files]

    def test_scoped_rules(self):
        groups, events = reconcile(self.data, False)
        self.assertTrue(any(x["arm"] == "argmin" and x["delta"] == 2 for x in events))
        self.assertTrue(all(abs(x["delta"]) <= 1 for x in events if x["arm"] == "bidir"))
        self.assertEqual(len(events), sum(v["calls"] for g in groups.values() for v in g.values()))

    def test_bad_wire_and_fees(self):
        data = copy.deepcopy(self.data)
        ep = next(v for d in data for v in d["exported"]["argmin"].values() if "row" in v)
        a = ep["attempts"][1]
        rid = a["calibration_id"]
        wire = next(w for w in data[0]["wire"] if w["id"] == rid)
        receipt = next(q for q in data[0]["routing"] if q["calibration_id"] == rid)
        old = wire["updates"]
        wire["updates"] = []
        with self.assertRaisesRegex(ValueError, rid):
            reconcile(data, False)
        wire["updates"] = old
        a["estimate"] += .01
        receipt["estimated_cost_usd"] += .01
        ep["row"]["estimated_nano"] += 10_000_000
        with self.assertRaisesRegex(ValueError, rid):
            reconcile(data, False)


if __name__ == "__main__":
    unittest.main()
