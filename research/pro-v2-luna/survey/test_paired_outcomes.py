from unittest import TestCase
from . import paired_outcomes as api


ORDER=("medium","session","other","timed_out","copy")
LABELS={k:k for k in ORDER}


def sample():
    rows=[]
    for i,results in enumerate(((1,1,1,1,1),(1,0,0,1,1),(0,1,1,None,0),(0,0,0,0,0))):
        for a,v in zip(ORDER,results):
            rows.append(dict(arm=a,index=i,task=f"test-{i}",solved=v or 0,official_solved=v,
                             verification="verifier_timeout" if v is None else "official"))
    return rows


class Outcomes(TestCase):
    def test_equal_counts_need_not_have_common_pass_sets(self):
        table,stats=api.summarize(sample(),ORDER)
        self.assertEqual((stats["all_solved"],stats["any_solved"]),(1,3))
        self.assertEqual(stats["identical"],["copy"])
        self.assertEqual(stats["uncovered"][0],dict(index=2,passed=["session","other"],ungraded=["timed_out"]))
        self.assertEqual(table[2]["graded"],4)
        self.assertEqual(table[2]["missed"],"medium|copy")
        self.assertEqual(table[2]["ungraded"],"timed_out")
        text=api.describe(stats,LABELS)
        self.assertIn("第 3 题由session、other通过（timed_out判分超时）",text)
        self.assertIn("第 4 题没有通过记录",text)
        self.assertEqual(api.describe({},LABELS),"")

    def test_missing_evidence_is_not_a_failure(self):
        rows=sample()
        for invalid in (rows[:-1],rows[5:],rows+[rows[0]],[],[dict(rows[0],task="different"),*rows[1:]],
                        [dict(rows[0],official_solved=None),*rows[1:]],[dict(rows[0],solved=0),*rows[1:]]):
            with self.assertRaises(ValueError):api.summarize(invalid,ORDER)
