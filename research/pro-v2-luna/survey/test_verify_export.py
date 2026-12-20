"""Local tests for the standalone CSV verifier. Synthetic counts only."""
import unittest

from . import verify_export as public


def example():
    pair = dict(arm="alias",index="0",session="9"*32,passed="2",required="2",solved="1",efforts="LH",
                cost_basis="complete",router_usd="0.000000000")
    pair.update({k:"0" for k in public.NAMES+public.MOVES})
    # Per request, 4 plain + 1 hit + 1 short write + 1 long write + 2 output.
    bill = dict(prompt="7",hit="1",write="2",long="1",output="2",reasoning="1",nano="1785")
    pair.update({k:str(2*int(v)) for k,v in bill.items()})
    pair.update(main_nano="3570",calls="2",main_calls="2",low="1",high="1",up="1",changed="1",
                wire_changes="1",tool_calls="1",usd=public.money(3570),main_usd=public.money(3570))
    first = dict(arm="alias",index="0",step="1",attempt="1",kind="opening",request_id="a"*32,
                 session=pair["session"],opening_sha256="b"*64,previous="",committed="",expired_idle_s="",
                 level0="low",effort="low",alias="luna-low",delta="0",updates="0",change="0",tools="0",
                 judge_input="",judge_question="",judge_answers="",jev_tokens="",routing_id="",status="action",
                 http_status="200",unpriced="0",finish="tool_calls",known_usd=public.money(1785),usd=public.money(1785),
                 **bill,**{"router_"+k:"0" for k in bill})
    second = dict(first,step="2",kind="tools",request_id="c"*32,previous="low",committed="low",tools="1",
                  delta="2",updates="1",change="1",effort="high",alias="luna-high")
    return pair,[first,second]


class PublicTest(unittest.TestCase):
    def test_linked_requests_and_repricing(self):
        pair,seq=example()
        public.sequence(pair,seq,set())
        for change in (dict(request_id="a"*32),dict(previous="high"),dict(level0="high"),dict(updates="0"),
                       dict(step="1"),dict(effort="low",alias="luna-low"),dict(alias="luna-medium"),dict(hit="0"),
                       dict(nano="0"),dict(committed=""),dict(usd="0.0"),dict(unpriced="1")):
            with self.subTest(change=change),self.assertRaisesRegex(ValueError,"alias"):
                public.sequence(pair,[seq[0],dict(seq[1],**change)],set())
        with self.assertRaisesRegex(ValueError,"bad price"):
            public.sequence(dict(pair,nano="3585",main_nano="3585"),
                            [seq[0],dict(seq[1],nano="1800",known_usd=public.money(1800),usd=public.money(1800))],set())

    def test_unpriced_is_not_zero(self):
        pair,seq=example()
        seq[1].update({k:"" for k in public.BILL})
        seq[1].update(status="error",finish="http_error",http_status="500",unpriced="1",usd="",known_usd=public.money(0))
        pair.update({k:seq[0][k] for k in public.BILL})
        pair.update(unpriced="1",main_nano="1785",main_usd=public.money(1785),usd=public.money(1785),
                    cost_basis="known_subtotal")
        public.sequence(pair,seq,set())
        with self.assertRaisesRegex(ValueError,"basis"):
            public.sequence(dict(pair,cost_basis="complete"),seq,set())
        seq[1]["nano"]="0"
        with self.assertRaisesRegex(ValueError,"missing receipt"):
            public.sequence(pair,seq,set())

    def test_stale_aggregate_amount(self):
        pair,seq=example()
        with self.assertRaisesRegex(ValueError,"wire_changes"):
            public.sequence(dict(pair,wire_changes="2"),seq,set())
        self.assertEqual(public.money(1),"0.000000001")
        with self.assertRaisesRegex(ValueError,"duplicate"):
            public.unique([pair,pair],public.episode,"pairs")
