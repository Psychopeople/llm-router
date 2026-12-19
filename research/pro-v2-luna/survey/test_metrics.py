"""Accounting and pairing tests with small constructed outcomes."""
from collections import Counter
import unittest
import numpy as np
from . import metrics as m

class ComparisonTests(unittest.TestCase):
    def test_bootstrap_is_paired_and_reproducible(self):
        first={i:Counter(solved=i%2,nano=i+10) for i in range(50)}
        same={i:Counter(solved=i%2,nano=2*(i+10)) for i in reversed(range(50))}
        groups=dict(mom=first,medium=same)
        resample=np.random.default_rng(m.SEED).integers(0,50,(m.RESAMPLES,50))
        row=m.comparison(groups,"mom","medium",resample)
        self.assertEqual([row[k] for k in ("wins","losses","ties","pp_low","pp_high","exact_p")],[0,0,50,0,0,1])
        self.assertEqual([row[k] for k in ("saved_pct","saved_low","saved_high")],[50,50,50])

    def test_equal_totals_distinct_outcomes(self):
        a={i:Counter(solved=i%2,nano=1) for i in range(4)}
        b={i:Counter(solved=1-i%2,nano=2) for i in range(4)}
        row=m.comparison(dict(adaptive=a,session=b),"adaptive","session",np.array([[0]*4,[1]*4]))
        self.assertEqual((row["wins"],row["losses"],row["pp"]),(2,2,0))
        self.assertIsNone(row["exact_p"])
        self.assertLess(row["pp_low"],0)
        self.assertGreater(row["pp_high"],0)

    def test_cost_includes_unsolved_cases_and_classifier(self):
        g={a:{} for a in m.ORDER}
        g["catalog"]={0:Counter(graded=1,solved=1,nano=1000,main_nano=900,router_nano=100,prompt=10),
                      1:Counter(graded=1,solved=0,nano=2000,main_nano=1800,router_nano=200,prompt=5)}
        rows,pairs=m.summaries(g,[],{},[dict(id="a"),dict(id="b")])
        self.assertEqual(len(pairs),2)
        self.assertEqual(rows[0]["per_solved"],"0.000003000")
        self.assertEqual(rows[0]["per_case"],"0.000001500")
        self.assertEqual(rows[0]["router_usd"],"0.000000300")

    def test_switch_only_uses_visible_tool_turns(self):
        steps=[dict(arm="alias",choice=dict(reason="ok",evidence=dict(kind=k),effort="low"),effort="low",
                    status="action",change=sw,main=dict(hit=h,prompt=p))
               for k,sw,h,p in (("opening",0,0,100),("retry",0,30,30),("tools",0,10,20),("tools",1,50,60))]
        out=m.behavior("alias",steps)
        self.assertEqual(out["stay"]["rate"],50.)
        self.assertEqual(out["switch"]["rate"],83.333)
        self.assertEqual(out["switch"]["calls"],1)

if __name__=="__main__":unittest.main()
