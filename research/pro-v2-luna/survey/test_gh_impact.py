import unittest
from collections import Counter
from copy import deepcopy
from . import gh_impact as g


def make():
    prior,seq = [],[]
    for i in range(50):
        index = 32 if i == 42 else 42 if i == 32 else i
        observation = dict(effort="low",solved=int(i!=42),usd=g.timeout.MAIN_NANO/1e9)
        seq.append(dict(index=index,sequence=i,prior_hash=g.fingerprint(prior),feedback=observation,
                        decision=dict(effort="low",role="serve",reason="no_challenger")))
        prior.append(observation)
    events = [dict(arm="adaptive",effort="low",index=i,main=Counter(nano=value)) for i,value in
              [(0,100),(1,200),(2,300),(3,400),(46,99999999)]]
    events.append(dict(arm="adaptive",index=32,key=g.timeout.FAILED,effort="low",main=Counter(unpriced=1)))
    return seq,events


class ImpactTests(unittest.TestCase):
    def test_verify_and_stop_at_first_changed_choice(self):
        seq, events = make()
        original = deepcopy(seq)
        seen = []
        def select(histories):
            good = []
            seen.append(len(histories))
            for prior in histories:
                self.assertEqual(prior[:42],[s["feedback"] for s in seq[:42]])
                self.assertEqual(prior[43:],[s["feedback"] for s in seq[43:len(prior)]])
                level = "medium" if prior[42]["usd"] > .08 else "low"
                good.append(dict(effort=level,role="serve",reason="no_challenger"))
            return good
        rows = g.replay(seq,events,final=True,choose=select)
        self.assertEqual(seen,[8]+[6]*6)
        s = g.summary(rows)
        self.assertEqual(s["prior_low_max"]["extra_nano"],400)
        self.assertEqual(s["prior_low_lower_median"]["extra_nano"],200)
        self.assertEqual(s["plus_100"]["first_change"],44)
        self.assertEqual(s["recorded"]["checked"],7)
        self.assertEqual(seq,original)
        self.assertEqual(g.replay(seq[:43],events,choose=select),[])
        with self.assertRaises(ValueError):g.summary(rows+rows[:8])

    def test_reject_missing_feedback_or_wrong_identity(self):
        seq,events=make()
        with self.assertRaises(ValueError):g.replay(seq[:-1],events,final=True)
        with self.assertRaises(ValueError):g.replay(seq,events[:-1],final=True)
        with self.assertRaises(ValueError):g.replay(seq,events,choose=lambda inputs: [{} for _ in inputs])
        seq[-1]["prior_hash"]="changed"
        with self.assertRaises(ValueError):g.replay(seq,events,final=True)

    def test_formal_javascript_with_a_nontrivial_repair_history(self):
        from . import audit
        if not all((audit.CACHE/f"{n}.json.gz").exists() for n in range(5)):
            self.skipTest("needs preserved survey data")
        data=audit.load()
        sequence=data[0]["adaptive"]
        if len(sequence)<44:
            self.skipTest("needs a decision following the incident")
        _,events,_=audit.audit(data)
        rows=g.replay(sequence,events)
        check=g.summary(rows)
        self.assertEqual(check["recorded"]["checked"],len(sequence)-43)
        self.assertEqual(check["prior_low_max"]["extra_nano"],1198305)
        self.assertEqual(check["prior_low_lower_median"]["extra_nano"],267655)
        self.assertEqual(check["plus_100"]["first_change"],44)
        self.assertTrue(all(r["index"]==sequence[r["sequence"]-1]["index"] for r in rows))

    def test_cost_replay_only_requires_feedback_before_the_last_choice(self):
        seq,events=make()
        choose=lambda histories: [seq[0]["decision"] for _ in histories]
        original=g.replay(seq,events,choose=choose,final=True)
        del seq[-1]["feedback"]
        self.assertEqual(g.replay(seq,events,choose=choose,final=True),original)
        del seq[-2]["feedback"]
        with self.assertRaisesRegex(ValueError,"intermediate verdict"):
            g.replay(seq,events,choose=choose,final=True)
