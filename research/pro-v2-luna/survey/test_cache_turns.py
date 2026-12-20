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
