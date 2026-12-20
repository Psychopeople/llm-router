import unittest
from . import judge_time as timer


def record(key, kind="tools", moved=0):
    return dict(request_id=key, arm="complexity", index=18, step=3, attempt=1, kind=kind, change=moved,
                judge_compute_ms=1.001, judge_input="abc", queue_ms=2.75, latency_us=3901)


class Timings(unittest.TestCase):
    def test_micros_and_cohort(self):
        series = [record("a","opening"),record("b"),dict(record("c",moved=1),latency_us=5000),
                  dict(record("d","retry"),judge_input=None,judge_compute_ms=None,queue_ms=None)]
        rows, stats = timer.summarize(series)
        self.assertEqual(len(rows),6)
        total = stats["all"]
        self.assertEqual((total["n"],total["total_us"],total["tool_compute_us"]), (3,12802,2002))
        self.assertEqual(total["other_us"],1549)
        self.assertEqual(total["peak"]["request_id"],"c")
        self.assertEqual(total, stats["complexity"])
        self.assertIn("第 19 题",timer.note(stats))

    def test_bad_receipt(self):
        for change in (dict(judge_compute_ms=-1),dict(queue_ms=2.5555),dict(arm="stage"),
                       dict(kind="retry"),dict(latency_us=1),dict(judge_input=None)):
            with self.assertRaises(ValueError):
                timer.summarize([dict(record("k"), **change)])
        with self.assertRaises(ValueError):
            timer.summarize([record("k"),record("k")])
        self.assertEqual(timer.summarize([]), ([],{}))
