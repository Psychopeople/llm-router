import math
import unittest
from .decision import select
from .metrics import contrast, exposure, INDICES


class Results(unittest.TestCase):
    def test_constant_distribution(self):
        a, b, c = select("sample", "test", 2, 0)[1]["selection"]
        x = exposure([1, 3])
        self.assertAlmostEqual(x["sample"], (1-a) + (1-a*a-b*b-c*c))
        self.assertAlmostEqual(x["stable"], 1-a)
        self.assertAlmostEqual(x["low"], 2+2*a)
        self.assertAlmostEqual(sum(x[k] for k in ("low","medium","high")), 4)

    def test_fixed_quantile_integral(self):
        ps = [[1., 0., 0.]] + [select("stable", "test", s, 0)[1]["selection"] for s in range(2, 18)]
        cuts = sorted({0., 1.} | {z for p in ps for z in (p[0], p[0]+p[1])})
        expected = 0.
        for lo, hi in zip(cuts, cuts[1:]):
            u = (lo+hi)/2
            levels = [int(u >= p[0])+int(u >= p[0]+p[1]) for p in ps]
            expected += (hi-lo)*sum(a != b for a,b in zip(levels, levels[1:]))
        self.assertAlmostEqual(exposure([17])["stable"], expected)
        self.assertLess(exposure([17])["stable"], exposure([17])["sample"])

    def test_pairs(self):
        a = {i:dict(solved=int(i==INDICES[0]), nano=3*(1+i)) for i in INDICES}
        b = {i:dict(solved=int(i==INDICES[1]), nano=4*(1+i)) for i in INDICES}
        r = contrast(a, b)
        self.assertTrue(all(math.isclose(r[k], -25) for k in ("lo","hi","pct")))
        self.assertEqual((r["wins"],r["losses"],r["cheaper"]),([INDICES[0]],[INDICES[1]],INDICES))


if __name__ == "__main__":
    unittest.main()
