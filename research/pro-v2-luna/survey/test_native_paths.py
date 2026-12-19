"""Synthetic boundary checks without invoking a solver."""
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from . import native_paths as n


def event(i, level="high", arm="catalog", retry=False, finish="stop"):
    kind="retry" if retry else ("opening" if i==1 else "tools")
    c=dict(evidence={"kind":kind},latency_us=150,reason="format_retry" if retry else "cw_catalog")
    if not retry:
        if arm=="catalog":c.update(catalog_receipt=dict(finish=finish),thinking="max")
        else:c.update(judge={})
    return dict(arm=arm,index=5,step=i,attempt=1,effort=level,choice=c,
                extra=Counter(nano=10*i,prompt=60,output=9) if arm=="catalog" and not retry else Counter(),
                judge=Counter(compute_us=i*7) if arm!="catalog" and not retry else Counter())


class NativePathsTest(unittest.TestCase):
    def test_cost_is_only_post_opening_and_not_the_agent(self):
        g=[event(1),event(2,finish="length"),event(3,retry=True)]
        [row]=n.turns(reversed(g))
        self.assertEqual((row["nonstop"],row["retry"],row["extra_calls"],row["different_steps"]),(1,1,1,0))
        self.assertEqual((row["first_nano"],row["extra_nano"],row["extra_output"]),(10,20,9))
        self.assertIsNone(row["first_difference"])

    def test_non_opening_divergence(self):
        g=[event(1,arm="dual"),event(2,"low","dual"),event(3,"low","dual",True),event(4,arm="dual")]
        stats=n.turn_stats(n.turns(g))
        self.assertEqual(stats["dual"]["different_cases"],1)
        self.assertEqual(stats["dual"]["different_steps"],2)
        self.assertEqual(stats["dual"]["extra_compute_us"],42)
        self.assertEqual(stats["dual"]["extra_nano"],0)
        self.assertEqual(stats["dual"]["extra_calls"],2)
        self.assertEqual(stats["catalog"]["n"],0)

    def test_invalid_retry_and_double_opening_rejected(self):
        with self.assertRaises(ValueError):n.turns([event(1),event(2,"low",retry=True)])
        with self.assertRaises(ValueError):n.turns([event(1),event(1)])
        with self.assertRaises(ValueError):n.turns([event(2)])
        extra=event(2,retry=True)
        extra["choice"]["catalog_receipt"]={}
        with self.assertRaises(ValueError):n.turns([event(1),extra])

    def test_separate_inputs_and_label_guard(self):
        with TemporaryDirectory() as tmp, patch.object(n.gh_luna,"VSR",Path(tmp)):
            Path(tmp,"boundaries.json").write_text(json.dumps([dict(arm="high",task="a",opening="h")]))
            e=event(1,arm="table",level="medium")
            e["index"]=0
            e["choice"].update(opening_sha256="a"*64,label="fix",difficulty=2,source_pair="example",effort="medium")
            def answers(keys):
                self.assertNotEqual(keys[0],keys[1])
                return [dict(opening_sha256=k,effort="high",label="fix",difficulty=2) for k in keys]
            with patch.object(n.gh_luna,"from_hashes",side_effect=answers):
                v=n.pool_stats(n.pool([e],[{"id":"a"}]))
                self.assertEqual(v["high_history"]["different"],0)
                self.assertEqual(v["table"]["different"],1)
                e["choice"]["difficulty"]=3
                with self.assertRaises(ValueError):n.pool([e],[{"id":"a"}])
