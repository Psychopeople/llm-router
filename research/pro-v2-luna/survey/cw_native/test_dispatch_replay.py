"""The upstream dispatcher only sees synthetic answers in these tests."""
from copy import deepcopy
import unittest

from . import dispatch_replay as d
from .test_catalog_contract import ARCHIVE


def item(key, confidence):
    return dict(id=key, answers={
        "tier": dict(type="choice", choice="strong", probabilities=dict(fast=.3,strong=.7), confidence=confidence),
        "thinking": dict(type="choice", choice="max", probabilities=dict(off=.05,high=.05,max=.90), confidence=.85)
    })


@unittest.skipUnless(ARCHIVE.exists() and d.toolchain() and d.binary().is_file(), "Build pinned native crate first")
class Dispatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.actual = d.run([item("weak",.4), item("gate",.9)])
        cls.expected = [dict(id="weak", tier="strong", dual="high", saving="low", accepted=0,
                             difference="fallback",gate=0),
                        dict(id="gate", tier="strong", dual="high", saving="medium", accepted=1,
                             difference="gate",gate=1)]

    def test_valid_thinking_is_lost_on_low_tier_confidence(self):
        first, second = d.join(self.actual, self.expected)
        self.assertEqual(first["native_thinking"], "high")
        self.assertEqual((first["qualified"],first["used"]), (1,0))
        self.assertEqual(second["native_thinking"], "max")
        self.assertEqual(d.summarize([first,second]),
                         dict(n=2,accepted=1,fallback=1,qualified=2,used=1,gate=1))

    def test_reject_order_and_overwritten_gate(self):
        for field,value in [("gate",False),("tier","strong"),("thinking","off"),
                            ("reason","fallback"),("qualified",False),("used",False)]:
            rows = deepcopy(self.actual)
            rows[1]["saving"][field] = value
            with self.assertRaises(ValueError):
                d.join(rows, self.expected)
        with self.assertRaises(ValueError):
            d.join(self.actual[::-1], self.expected)
