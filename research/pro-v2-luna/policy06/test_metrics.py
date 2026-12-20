from collections import Counter
import unittest
from .metrics import paired, historical_check, interventions, bill, cost_interval


class MetricsTests(unittest.TestCase):
    def test_prior_trajectories(self):
        self.assertEqual(historical_check(), [("session", 506, 506, 39), ("alias", 517, 517, 32)])

    def test_prices_and_subset(self):
        row = dict(prompt=100, hit=60, write=30, long=10, output=8, reasoning=5,
                   nano=10600, usd="0.000010600")
        self.assertEqual(bill(row), 10600)
        with self.assertRaises(AssertionError):
            bill(dict(row, nano=10601, usd="0.000010601"))

    def test_paired(self):
        base = {i:dict(solved=0, nano=100) for i in range(50)}
        left = {i:dict(solved=int(i<5), nano=75) for i in range(50)}
        self.assertEqual(paired(base, base)["p"], 1)
        diff = paired(left, base)
        self.assertEqual((diff["pp"], diff["percent"], diff["p"]), (10,-25,0.0625))
        weights = {i:dict(solved=0, nano=4*(i+1)) for i in range(50)}
        other = {i:dict(solved=0, nano=3*(i+1)) for i in range(50)}
        self.assertEqual(cost_interval(other, weights, samples=200), (-25.,-25.))

    def test_effects(self):
        row = dict(arm="E", filtered="search_miss|lookup_error", original_current="medium",
                   effort="low", original_effort="medium")
        counts, affected, changed, trace = interventions([
            row, dict(row, filtered="", original_current="low"), dict(row, arm="C")])
        self.assertEqual(counts, Counter(search_miss=1, lookup_error=1))
        self.assertEqual((len(affected),len(changed),len(trace)), (1,1,2))
