from collections import Counter
from copy import deepcopy
import unittest
from . import order_replay as o


class OrderTest(unittest.TestCase):
    def setUp(self):
        self.arms={k:{i:Counter(solved=i%2,nano=10000*(t+1)+i) for i in range(50)}
                   for t,k in enumerate(["low","medium","high","session"])}
        self.g=o.cohort(self.arms)

    def test_receives_observed_prefix_only(self):
        seen=[]
        def choose(histories):
            self.assertTrue(all(len(h)==len(seen) for h in histories))
            seen.append(deepcopy(histories))
            return [dict(effort="low" if h else "medium",role="serve",tests_used=0) for h in histories]
        rows=o.play(self.g,o.orders(0),selector=choose)
        self.assertEqual(seen[0],[[],[]])
        self.assertEqual(seen[1][0],[dict(effort="medium",solved=0,usd=.000020)])
        self.assertEqual(seen[1][1],[dict(effort="medium",solved=1,usd=.000020049)])
        self.assertEqual(seen[2][0][1],dict(effort="low",solved=1,usd=.000010001))
        self.assertEqual(rows[0]["efforts"],"M"+"L"*49)
        self.assertEqual(rows[0]["solved"],25)

    def test_missing_task_overbudget_and_failed_initialization(self):
        order=o.orders(0)[0]
        for task,effort,roles in [(order[:-1],"M"*50,"s"*50),(order,"H"*50,"s"*50),
                                  (order,"M"*50,"s"*29+"t"*21)]:
            with self.assertRaises(ValueError):o.assemble(self.g,0,task,effort,roles)
        self.arms["low"].pop(17)
        with self.assertRaises(ValueError):o.cohort(self.arms)

    def test_permutation_summary_excludes_given_and_reversed_rows(self):
        schedule=o.orders(4)
        self.assertEqual(schedule,o.orders(4))
        rows=[o.assemble(self.g,j,order,"M"+("H" if j<2 else "L")*49,"s"*50) for j,order in enumerate(schedule)]
        stats=o.summarize(rows,self.arms)
        self.assertEqual((stats["samples"],stats["medium_meets"],stats["session_meets"]),(4,4,4))
        self.assertEqual(stats["high"]["max"],0)
