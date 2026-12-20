"""Billing decomposition uses integer prices and must not double count reasoning."""
import unittest
from unittest.mock import patch
from . import cost_components as c, verify_export as public


class CostParts(unittest.TestCase):
    def setUp(self):
        self.pair = dict(arm="stage", index=0, prompt=10, hit=3, write=5, long=2,
                         output=7, reasoning=2, nano=4605, cost_basis="known_subtotal")

    def test_exact_partition_and_export(self):
        row = self.pair
        expected = dict(ordinary=200, cache_read=30, cache_write=875, other_output=2500, reasoning=1000)
        self.assertEqual(c.parts(row), expected)
        parts, totals = c.split([row], [row])
        self.assertEqual(parts[0]["cost_basis"], "known_subtotal")
        pairs = {("stage",0):row}
        with patch.object(public,"rows",return_value=parts):
            public.component_totals(None,pairs,{"components":totals})
            # Keep the same total while shifting payments between reads and writes.
            parts[0]["cache_read_nano"] += 1
            parts[0]["cache_write_nano"] -= 1
            with self.assertRaisesRegex(ValueError,"component amounts"):
                public.component_totals(None,pairs,{"components":totals})

    def test_inconsistent_inputs(self):
        for change in (dict(nano=4606), dict(hit=7), dict(long=6), dict(reasoning=8),
                       dict(write=-1),dict(reasoning=2.0)):
            with self.assertRaises(ValueError):
                c.parts(dict(self.pair, **change))
        with self.assertRaises(ValueError):
            c.split([self.pair,self.pair], [self.pair])
        with self.assertRaises(ValueError):
            c.split([self.pair],[dict(self.pair, reasoning=1)])

    def test_known_differences(self):
        base = c.parts(self.pair)
        added = dict(base, ordinary=300, other_output=2800, reasoning=1100)
        self.assertIn("20.0%", c.gap(dict(medium=base,mom=added)))
        self.assertEqual(c.gap(dict(medium=base)), "")
