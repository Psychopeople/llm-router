from collections import Counter
import unittest
from .replicates import contrasts,ARMS


class ControlsTest(unittest.TestCase):
    def test_fee_decomposition_and_outcome_disagreement(self):
        g={a:{} for a in ARMS}
        g["high"]={0:Counter(nano=100,solved=1),1:Counter(nano=200,solved=0)}
        g["catalog"]={0:Counter(nano=130,solved=0,main_nano=110,router_nano=20,main_calls=1,high=1,unpriced=1),
                      1:Counter(nano=170,solved=1,main_nano=140,router_nano=30,main_calls=2,high=2)}
        [c]=contrasts(g)
        self.assertEqual((c["baseline"],c["wins"],c["losses"],c["same_outcome"],c["unpriced"]),("high",1,1,0,1))
        self.assertEqual((c["main_difference"],c["router_nano"],c["total_difference"]),(-50,50,0))
        g["catalog"][1].update(low=1,high=-1)
        self.assertEqual(contrasts(g),[])

    def test_alias_is_always_a_policy_repeat(self):
        g={a:{} for a in ARMS}
        g["session"]={0:Counter(nano=10,solved=1)}
        g["alias"]={0:Counter(nano=11,main_nano=11,main_calls=1,low=1,solved=1)}
        [c]=contrasts(g)
        self.assertEqual((c["baseline"],c["reason"]),("session","same_selector"))
        g["alias"][0].update(low=1)
        with self.assertRaises(ValueError):contrasts(g)
