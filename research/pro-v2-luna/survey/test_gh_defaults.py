"""Run the archived Go and JavaScript sources. No provider or agent process."""
from collections import Counter
import csv
import unittest

from . import gh_defaults as defaults, gh_luna, gh_runtime


class OfficialEntryPointTests(unittest.TestCase):
    def test_no_classifier_reaches_the_original_heuristics_and_both_pools(self):
        with (defaults.gh.HERE.parent/"vsr"/"signals.csv").open(encoding="utf8") as f:
            key=next(csv.DictReader(f))["sha256"]
        (opening,signal),=gh_luna.resolve([key])
        actual=defaults.gh.table(opening,signal)
        strict,=gh_luna.from_hashes([key])
        offer=dict(origin="table",index=0,opening_sha256=key,label=actual["label"],
                   projection_source=actual["source_pair"],actual=actual["effort"],strict=strict["effort"])
        rows=defaults.plain_table([offer])
        self.assertEqual(len(rows),4)
        self.assertEqual({(r["pool"],r["input"]) for r in rows},
                         {(x,y) for x in ("projected","luna") for y in ("issue","full")})
        self.assertTrue(all(r["native_label"].endswith("/unknown") for r in rows))
        self.assertTrue(all((r["text_sha256"]==key)==(r["input"]=="full") for r in rows))
        self.assertEqual(defaults.pool_summary(rows)["projected"]["n"],1)
        with self.assertRaisesRegex(ValueError,"coverage"):defaults.pool_summary(rows[:-1])
        with self.assertRaises(ValueError):gh_luna._run([],matrix=True,defaults=True)

    def test_no_logical_aliases_removes_a_challenger_at_the_exact_same_prefix(self):
        histories=[[],[dict(effort="medium",solved=1,usd=0.009)]]
        with defaults.single_model() as plain:
            a,b=plain(histories)
        x,y=gh_runtime.decisions(histories)
        self.assertEqual(a["effort"],x["effort"])
        self.assertEqual((b["role"],b["effort"],b["reason"]),("serve","medium","no_challenger"))
        self.assertEqual(b["awf_receipt"]["selected"],"openai/gpt-6-luna@medium")
        self.assertEqual((y["role"],y["effort"]),("test","low"))

    def test_each_stream_receives_only_its_selected_historical_cell(self):
        seq=[dict(sequence=i+1,index=k) for i,k in enumerate((1,2,0))]
        fixed={a:{i:Counter(solved=int(a!="low"),nano=9_000_000+100*i) for i in range(3)}
               for a in ("low","medium","high")}
        source=defaults.replay(seq,fixed)
        self.assertEqual([v["index"] for v in source],[1,2,0])
        self.assertEqual(defaults.identity_summary(source)["first"],2)
        self.assertEqual([v["same_model_solved"] for v in source],[1,1,1])
        self.assertEqual(source[1]["aliased_solved"],0)
        self.assertEqual(source[1]["aliased_nano"],9_000_200)
        with self.assertRaisesRegex(ValueError,"order"):defaults.replay(seq[::-1],fixed)
        with self.assertRaisesRegex(ValueError,"order"):defaults.replay(seq+[dict(sequence=4,index=0)],fixed)
        for invalid in (Counter(nano=1000),Counter(nano=1000,solved=0,unknown=1),
                        Counter(nano=1000,solved=1,unpriced=1)):
            fixed["medium"][1]=invalid
            with self.assertRaisesRegex(ValueError,"incomplete historical cell"):
                defaults.replay(seq[:1],fixed)
