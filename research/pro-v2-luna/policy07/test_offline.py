"""Check the published decisions against the tracked 004 and 006 ledgers."""
from collections import Counter, defaultdict
import csv
import unittest

from .build import HERE
from .offline import ledger
from policy06.simple import LEVELS


class ReplayTests(unittest.TestCase):
    def test_public_decisions(self):
        expected = {r["request_id"]:r for group in ledger().values() for r in group}
        self.assertEqual(len(expected), 1504)
        last = defaultdict(lambda: "low")
        changed = set()
        down = Counter()
        with (HERE/"actions.csv").open(encoding="utf8", newline="") as stream:
            for row in csv.DictReader(stream):
                source = row["source"]
                key = source, row["index"]
                event = expected.pop(row["request_id"])
                self.assertEqual(source,event["arm"])
                for f in ("index","step","attempt"):
                    self.assertEqual(row[f],event[f])
                self.assertEqual(event["effort"],row["original"])
                if source == "E":
                    self.assertEqual(row["original"],row["control"])
                self.assertEqual(row["held"],last[key])
                delta = LEVELS.index(row["effort"]) - LEVELS.index(last[key])
                self.assertEqual(int(row["delta"]),delta)
                self.assertLessEqual(abs(delta),1)
                if row["kind"] in ("opening","retry"):
                    self.assertEqual(delta,0)
                    self.assertFalse(row["signal"])
                if delta < 0:
                    self.assertEqual(row["official"],"keep")
                    self.assertIn(row["signal"], ("passed_test","checked_patch","distinct_reads"))
                    self.assertEqual(row["pending"],"0")
                    self.assertFalse(row["barriers"].strip("|"))
                    self.assertGreaterEqual(int(row["gain_micro"]),100)
                    down[source] += 1
                if delta > 0:
                    self.assertEqual(row["official"],"effort_up")
                self.assertEqual(int(row["after_change"]),int(key in changed))
                different = row["effort"] != row["control"]
                self.assertEqual(int(row["first_change"]),int(different and key not in changed))
                if different:
                    changed.add(key)
                last[key] = row["effort"]
        self.assertFalse(expected)
        self.assertEqual(len(last),150)
        self.assertEqual(down,{"C":1, "E":2, "session":2})
        self.assertEqual(changed,{("E","33"),("session","15"),("session","37")})
