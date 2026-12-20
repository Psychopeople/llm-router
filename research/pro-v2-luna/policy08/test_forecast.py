import unittest
from .forecast import errors


class Forecast(unittest.TestCase):
    def test_length_retry_and_tail(self):
        rows = [dict(step=step, attempt=attempt, prompt=9000, output=1000, nano=nano, effort="low")
                for step, attempt, nano in [(1,1,10000), (6,1,100000), (6,2,200000),
                                             (7,1,300000), (8,1,400000)]]
        result = list(errors(rows, {"low":dict(nano=1000000, requests=5)}))
        self.assertEqual(len(result),3)
        self.assertEqual(result[0][0],0)
        self.assertAlmostEqual(result[0][1],367.92)
        self.assertAlmostEqual(result[0][2],367.92)
        self.assertAlmostEqual(result[1][0],100.)
        self.assertAlmostEqual(result[2][0],200.)
        self.assertAlmostEqual(result[2][1]-result[2][2],3.75)
