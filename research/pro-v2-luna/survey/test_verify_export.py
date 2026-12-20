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
    def test_task_digest_locks_windows_and_git_copy_without_tolerating_edits(self):
        original = (public.ROOT.parent/"cases.json").read_bytes()
        unix = original.replace(b"\r\n",b"\n")
        windows = unix.replace(b"\n",b"\r\n")
        self.assertEqual(public.frozen_tasks(windows),public.frozen_tasks(unix))
        for changed in (unix+b" ",unix.replace(b"\n",b"\r\n",1),windows.replace(b'"id"',b'"ID"',1)):
            with self.assertRaisesRegex(ValueError,"case list"):
                public.frozen_tasks(changed)

    def test_recompute_native_effort_and_reject_malformed_choices(self):
        direct={"route":{"low":.2,"medium":.3,"high":.5}}
        self.assertEqual(public.native_choice("classifier",direct,"x")["native"],"high")
        simple={"tier":{"SIMPLE":.4,"MEDIUM":.3,"COMPLEX":.2,"REASONING":.1}}
        self.assertEqual(public.native_choice("complexity",simple,"x")["native"],"low")
        cw=dict(tier={"fast":.3,"strong":.7},thinking={"off":.1,"high":.1,"max":.8})
        self.assertEqual(public.native_choice("dual",cw,"x")["native"],"high")
        self.assertEqual(public.native_choice("saving",cw,"x"),
                         dict(native="low",native_tier="strong",accepted="0",gate="0"))
        cw["tier"]={"fast":.8,"strong":.2}
        self.assertEqual(public.native_choice("saving",cw,"x")["native"],"medium")
        for p in ({"low":1.0}, {"low":-1,"medium":1,"high":1}, {"low":.3,"medium":.2,"high":.1}):
            with self.assertRaisesRegex(ValueError,"probabilities"):
                public.native_choice("classifier",{"route":p},"x")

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

    def test_matches_fail_closed_on_different_subset_cost_or_vote(self):
        def row(nano,solved):
            return dict(nano=str(nano),solved=str(solved),unpriced="0",prompt="1",hit="0",output="1",
                        reasoning="0",calls="1")
        pairs={("stage",0):row(10,0),("stage",2):row(20,1),
               ("medium",0):row(30,1),("medium",2):row(30,0)}
        result=dict(row(30,1),n="2",indices="0|2",usd=public.money(30),prompt="2",output="2",calls="2",
                    medium_wins="1",medium_losses="1",medium_saved_pct="50",
                    session_wins="",session_losses="",session_saved_pct="")
        def check(rec):public.matches(pairs,"stage",[0,2],rec,("medium",),"stage")
        check(result)
        for v in (dict(n="3"),dict(indices="2|0"),dict(indices="0|0"),dict(medium_wins="0"),
                  dict(session_wins="0"),dict(medium_saved_pct="51"),dict(nano="31"),dict(usd="0.00")):
            with self.subTest(change=v),self.assertRaisesRegex(ValueError,"stage"):check(dict(result,**v))
        pairs["stage",0]["unpriced"]="1"
        with self.assertRaisesRegex(ValueError,"unknown amount"):check(result)

    def test_sensitivity_csv_and_json_must_match_independent_totals(self):
        from . import metrics
        from collections import Counter
        from pathlib import Path
        from tempfile import TemporaryDirectory
        g={a:{i:Counter(solved=int(i%2==0),nano=1000+i,prompt=4,hit=1,output=2,reasoning=1,calls=1)
              for i in range(50)} for a in metrics.ORDER}
        g["saving"][32]["unpriced"]=1
        p={(a,i):{k:str(v[k]) for k in (*public.BILL,"solved","calls","unpriced")}
           for a,d in g.items() for i,v in d.items()}
        with TemporaryDirectory() as scratch:
            folder=Path(scratch)
            table=metrics.sensitivity(g)
            def run():
                metrics.table(folder/"sensitivity.csv",table)
                public.omissions(folder,p,dict(sensitivity=table))
            run()
            for key in ("nano","priced_solved","common_n","clean_output","medium_clean_saved_pct",
                        "exclude_both_nano","session_exclude_both_saved_pct"):
                table[0][key]+=1
                with self.subTest(column=key),self.assertRaises(ValueError):run()
                table[0][key]-=1

    def test_workflow_rebuilds_prefix_before_feedback_and_never_invents_last_grade(self):
        import json
        from hashlib import sha256
        def h(seq):
            return sha256(json.dumps(seq,sort_keys=True).encode()).hexdigest()
        a,b=("adaptive",1),("adaptive",0)
        history=[dict(effort="low",solved=1,usd=.001)]
        groups={a:[dict(effort="low")],b:[dict(effort="high")]}
        pairs={a:dict(usd="0.001000000",cost_basis="complete",solved="1",patch="a"*64),
               b:dict(verification="verifier_timeout",solved="0")}
        first=dict(sequence="1",index="1",started="10",finished="15",prior_hash=h([]),
                   effort="low",feedback_received="1",solved="1",usd="0.001000000",
                   usd_basis="complete",patch="a"*64)
        last=dict(sequence="2",index="0",started="16",finished="",prior_hash=h(history),
                  effort="high",feedback_received="0",solved="",usd="",usd_basis="",patch="")
        public.check_workflow([first,last],groups,pairs)
        for bad in (dict(solved="0"),dict(usd="0.00"),dict(finished="20"),dict(feedback_received="1"),
                    dict(usd_basis="complete"),dict(patch="b"*64),dict(prior_hash=h([])),dict(started="12")):
            with self.subTest(change=bad),self.assertRaisesRegex(ValueError,"decision 2"):
                public.check_workflow([first,dict(last,**bad)],groups,pairs)
        groups[a].append(dict(effort="medium"))
        with self.assertRaisesRegex(ValueError,"decision 1"):public.check_workflow([first,last],groups,pairs)

class NativeTransport(unittest.TestCase):
    def test_actual_http_attested_separately_from_the_paid_summary(self):
        source = dict(index="8",step="2",native_hash="abc",question="q",http_fits="0",
                      native_longest="3800",native_logical="11350",summary="low",native="high",different="1")
        row = dict(request_id="id",arm="classifier",index="8",step="2",trace_sha256="t",source_id="id",
                   state_sha256="abc",question_sha256="q",prior_http_fits="0",model="Qwen/Qwen3.5-2B",
                   request_sha256="a"*64,logical="11350",formal="low",local="high",http="high",
                   input_changed="1",http_changed="0",answer_changes="0",max_p="1e-7",max_conf="0",
                   cw_valid="",continuations="0")
        public.native_transport_row(row,source,"t",0)
        for k,v in dict(logical="11351",formal="medium",local="low",http="low",input_changed="0",http_changed="1",
                        max_conf="nan",cw_valid="1",continuations="1",source_id="one",prior_http_fits="1",
                        state_sha256="other",question_sha256="h",trace_sha256="X").items():
            with self.subTest(field=k),self.assertRaises(ValueError):
                public.native_transport_row(row|{k:v},source,"t",0)
