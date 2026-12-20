import unittest
from .cache_turns import annotate, describe


def event(kind="opening",**values):
    return dict(dict(arm="stage",index=0,session="s",request_id="x",kind=kind,
                     prompt=1200,hit=0,write=1200,unpriced=0,previous=None,committed=None,
                     change=0,updates=0,expired_idle_s=None,effort="low",finish="tool_calls",status="action"),**values)


class CacheChecks(unittest.TestCase):
    def test_gap_uses_last_main_input_not_current_input(self):
        a=event()
        b=event("tools",previous="low",committed="low",effort="high",change=1,updates=1,
                prompt=5100,hit=1197,write=3903)
        c=event("tools",previous="high",committed="high",effort="low",change=1,updates=2,
                prompt=6100,hit=5097,write=1003)
        d=event("tools",previous="low",committed="low",updates=2,prompt=8200,hit=6097)
        rows,stats=annotate([a,b,c,d])
        self.assertEqual([v["cache_turn"] for v in (a,b,c,d)],["opening","up","down","stay"])
        self.assertEqual(len(rows),6)
        self.assertEqual(c["previous_prompt"],5100)
        self.assertEqual([v["cache_gap"] for v in (a,b,c,d)],[None,3,3,3])
        self.assertIn("1 / 1",describe(stats))
        within,=stats["within"]
        self.assertEqual((within["index"],within["switch_n"],within["stay_n"]),(0,2,1))
        self.assertEqual((within["switch_gap"],within["stay_gap"]),(6,3))
        self.assertIn("同组同题",describe(stats))

    def test_expiry_missing_usage_incomplete_and_retry_are_not_cold_switches(self):
        for reason,prev,values in (
            ("expired",event(),dict(expired_idle_s=1850)),
            ("incomplete",event(finish="length"),dict()),
            ("unpriced",event(),dict(unpriced=1,status="error",hit=None))):
            b=event("tools",previous="low",**values)
            rows,stats=annotate([prev,b])
            self.assertFalse(rows)
            self.assertEqual(b["cache_turn"],reason)
            self.assertIsNone(b["cache_gap"])
        a=event(status="format_error",finish="stop")
        b=event("retry",previous="low",committed="low",hit=1100,prompt=3000)
        c=event("tools",previous="low",committed="low",hit=3003,prompt=3300)
        rows,stats=annotate([a,b,c])
        self.assertEqual(c["cache_gap"],-3)
        self.assertIsNone(b["cache_gap"])
        self.assertEqual(rows[0]["gap_counts"],"-3=1")

    def test_unreported_earlier_writes_and_inconsistent_session(self):
        b=event("tools",previous="low",committed="low")
        rows,stats=annotate([event(write=0),b])
        self.assertEqual(rows[0]["no_read_after_uncached"],1)
        for bad in (dict(session="other"),dict(updates=2),dict(committed="high"),dict(effort="high"),
                    dict(change=1,updates=1),dict(index=1)):
            with self.subTest(change=bad),self.assertRaises(ValueError):
                annotate([event(),dict(b,**bad)])

    def test_exclude_never_switching_and_no_cache_predecessors_from_paired(self):
        both=[event(write=0),event("tools",previous="low",committed="low",
                                    effort="high",change=1,updates=1),
              event("tools",previous="high",committed="high",effort="high",updates=1)]
        stayed=[event(index=3),event("tools",index=3,previous="low",committed="low",hit=1197)]
        _,summary=annotate(both+stayed)
        self.assertEqual(summary["within"],[])
        self.assertEqual(summary["counts"]["up"],1)
        self.assertEqual(summary["counts"]["stay"],2)

    def test_published_warm_pair_and_independent_reads(self):
        from . import metrics, verify_export as verify
        from tempfile import TemporaryDirectory
        from pathlib import Path
        import json
        steps=[event(step=1,delta=0),
               event("tools",previous="low",committed="low",effort="medium",change=1,updates=1,
                     step=2,delta=1,hit=1197,prompt=1800),
               event("tools",previous="medium",committed="medium",effort="medium",updates=1,
                     step=3,delta=0,hit=1797,prompt=2400)]
        rows,stats=annotate(steps)
        with TemporaryDirectory() as scratch:
            folder=Path(scratch)
            metrics.table(folder/"steps.csv",steps)
            groups={("stage",0):list(verify.rows(folder,"steps"))}
            metrics.table(folder/"cache_turns.csv",rows)
            def verify_stats():
                metrics.table(folder/"cache_within.csv",stats["within"])
                verify.check_cache(folder,groups,{"cache":json.loads(json.dumps(stats))})
            verify_stats()
            stats["within"][0]["stay_gap"]+=1
            with self.assertRaisesRegex(ValueError,"warm stay"):verify_stats()
            counts=dict(hit=2994,prompt=6000)
            v=dict(counts,hit_pct=49.9,main_hit=2994,main_prompt=5400,main_hit_pct=55.444)
            verify.check_reads({"stage":v},{"stage":counts},groups)
            for bad in (dict(main_prompt=6000),dict(main_hit_pct=49.9),dict(hit_pct=55.444)):
                with self.subTest(change=bad),self.assertRaisesRegex(ValueError,"read share"):
                    verify.check_reads({"stage":dict(v,**bad)},{"stage":counts},groups)
