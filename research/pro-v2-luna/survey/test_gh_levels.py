import unittest
from . import gh_levels as m


class LevelTest(unittest.TestCase):
    def test_price_unit_is_shared_for_all_native_tiers(self):
        for level in m.LEVELS:
            data=m.driver(level).decode()
            self.assertIn("const level = '"+level+"';",data)
            self.assertIn("const unitsPerDollar = awf.PRICE.balanced / 0.005;",data)
            self.assertIn("buildSummary({state, run:task, level",data)
        with self.assertRaises(ValueError):m.driver("other")

    @unittest.skipUnless((m.gh.root()/"adaptive-select.js").exists(),"requires official JS artifacts")
    def test_original_balanced_trace_and_two_additional_levels(self):
        sample=[[]]
        prior=[]
        for j in range(6):
            d=m.gh.adaptive(prior)
            prior=prior+[dict(effort=d["effort"],usd=.003+j*.0001,solved=int(j!=2))]
            sample.append(prior)
        with m.selector("balanced") as choose:
            self.assertEqual(choose(sample),m.gh_runtime.decisions(sample))
        for k in ("economy","robust"):
            with m.selector(k) as choose:
                [d]=choose([[]])
                self.assertEqual((d["effort"],d["role"]),("medium","serve"))
