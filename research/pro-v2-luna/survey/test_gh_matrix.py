"""Offline coverage for all AWF cells and exact selector boundaries.

Run `python -B -m unittest survey.test_gh_matrix -v` from pro-v2-luna after gh_build.
The native selector consumes synthetic, ordered feedback only. No new model calls.
"""
from collections import Counter
import csv
from itertools import product
import json
from pathlib import Path
import unittest

if __package__:
    from . import gh_luna, gh_native
else:
    import gh_luna
    import gh_native


class OfficialTableMatrix(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        document = json.loads((gh_native.root() / "cost-balanced.json").read_bytes())
        cls.cells = {
            key: (index, entry["choices"])
            for index, entry in enumerate(document["rankings"])
            for key in entry["applies_to"]
        }
        cls.outputs = gh_luna._run([], matrix=True)

    def test_official_full_rank_including_unreachable_labels_and_all_subsets(self):
        # Expected order is read straight from the source, without Python routing.
        self.assertEqual(len(self.cells), 240)
        self.assertEqual(len(self.outputs), 240 * 2 * 7)
        actual = {(r["label"], r["all_openai"], r["mask"]) for r in self.outputs}
        self.assertEqual(actual, set(product(self.cells, (False, True), range(1, 8))))
        bits = {"low": 1, "medium": 2, "high": 4}
        for row in self.outputs:
            _, order = self.cells[row["label"]]
            prefix = "openai/" if row["all_openai"] else "openai/gpt-6-luna:"
            allowed = {key for key, bit in bits.items() if bit & row["mask"]}
            expected = [p for p in order if p.startswith(prefix) and p.rsplit(":", 1)[-1] in allowed]
            self.assertEqual(len(expected), len(allowed) * (9 if row["all_openai"] else 1))
            self.assertEqual(row["ranked"], expected)
            self.assertEqual(row["source_pair"], expected[0])
            self.assertEqual(row["effort"], expected[0].rsplit(":", 1)[1])
            self.assertEqual(order[row["position"]], expected[0])

    def test_narrowing_offers_changes_effort(self):
        lookup = json.loads(Path(__file__).with_name("gh_table.json").read_bytes())["choices"]
        projected, strict = {}, {}
        for row in self.outputs:
            if row["mask"] != 7:
                continue
            key = row["label"]
            if row["all_openai"]:
                self.assertEqual(lookup[key], [row["source_pair"], self.cells[key][0], row["position"]])
                projected[key] = row["effort"]
            else:
                strict[key] = row["effort"]
        self.assertEqual(Counter(projected.values()), {"low": 14, "medium": 40, "high": 186})
        self.assertEqual(Counter(strict.values()), {"low": 1, "medium": 49, "high": 190})
        self.assertEqual(sum(projected[k] != strict[k] for k in self.cells), 103)
        self.assertEqual(strict["implement/multi_file/trivial"], "low")
        self.assertEqual((projected["fix/subsystem/medium"], strict["fix/subsystem/medium"]),
                         ("medium", "high"))

    def test_input_batch_contract(self):
        text = "Debug this package"
        signal = {"difficulty": 2}
        rows = gh_luna.batch([(text, signal), {"text": text, "difficulty": 2},
                              {"opening": text, "signal": signal}])
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(rows[1], rows[2])
        self.assertEqual(rows[0]["label"], "fix/subsystem/medium")
        self.assertEqual(rows[0]["source_pair"], "openai/gpt-6-luna:high")
        with self.assertRaises(ValueError):
            gh_luna.batch([(text, dict(signal, sha256="0" * 64))])

    @unittest.skipUnless((gh_luna.VSR / "boundaries.json").is_file(), "archived opening text not installed")
    def test_opening_hashes(self):
        with (gh_native.HERE.parent / "vsr" / "signals.csv").open(encoding="utf8") as f:
            entries = list(csv.DictReader(f))
        digests = [x["sha256"] for x in entries]
        answers = gh_luna.from_hashes(digests)
        self.assertEqual([r["opening_sha256"] for r in answers], digests)
        self.assertEqual(len(set(digests)), 63)
        self.assertEqual({r["effort"] for r in answers}, {"high"})
        high = [e for e in entries if "high" in e["arms"].split("+")]
        self.assertEqual(len(high), 50)
        self.assertEqual({int(e["index"]) for e in high}, set(range(50)))
        with self.assertRaises(KeyError):
            gh_luna.from_hashes(["0" * 64])


def outcome(effort, solved, nano):
    return dict(effort=effort, solved=solved, usd=nano / 1_000_000_000)


class AdaptiveThresholds(unittest.TestCase):
    def test_takeover_needs_strict_improvement_at_one_nanodollar_resolution(self):
        # The native Beta means and optimistic cap make the following two scores
        # exactly equal at 2,495,497 and 1,877,750 nano-USD. Verify equality below.
        base = outcome("medium", 1, 2495497)
        results = gh_native._adaptives([[base, outcome("low", 1, 1877750 + delta)] for delta in (-1, 0, 1)])
        evidence = results[1]["evidence"]
        self.assertEqual(evidence["medium"]["hopeful_score"], evidence["low"]["p_score"])
        self.assertEqual([(r["role"], r["incumbent"]) for r in results],
                         [("serve", "low"), ("test", "medium"), ("test", "medium")])
        self.assertEqual([r["effort"] for r in results], ["low"] * 3)

    def test_equal_hopeful_scores_do_not_trigger_exploration(self):
        cost = 2495497
        results = gh_native._adaptives([
            [outcome("medium", 1, cost), outcome("low", 1, cost + delta)] for delta in (-1, 0, 1)
        ])
        evidence = results[1]["evidence"]
        self.assertEqual(evidence["medium"]["hopeful_score"], evidence["low"]["hopeful_score"])
        self.assertEqual([(r["effort"], r["role"]) for r in results],
                         [("low", "test"), ("medium", "serve"), ("medium", "serve")])

    def test_final_challenge_can_still_promote_then_fail_to_install(self):
        # Deliberately expensive incumbent. Even a long losing streak leaves a
        # cheap rival worth *testing*, but last_ok prevents its promotion.
        start = [outcome("medium", 1, 30000000)] + [outcome("low", 0, 100000)] * 19
        loss, win = outcome("low", 0, 100000), outcome("low", 1, 100000)
        last, denied, promote, rollback, install = gh_native._adaptives(
            [start, start + [loss], start + [win], start + [win, loss], start + [win, win]])
        self.assertLess(last["evidence"]["low"]["p_score"], last["evidence"]["medium"]["hopeful_score"])
        self.assertFalse(last["evidence"]["low"]["last_ok"])
        self.assertEqual((last["tests_used"], last["role"], last["incumbent"]), (19, "test", "medium"))
        self.assertEqual((denied["tests_used"], denied["role"], denied["effort"]), (20, "serve", "medium"))
        self.assertEqual(denied["reason"], "no_challenger")
        # This original upstream receipt denies the *next test* while selecting
        # the rival as incumbent. Looking only at reason would miss the switch.
        self.assertEqual(promote["reason"], "explore_denied")
        self.assertEqual((promote["incumbent_before"], promote["incumbent"]), ("medium", "low"))
        self.assertEqual((rollback["incumbent_before"], install["incumbent_before"]), ("medium", "low"))
        for r in (denied, promote, rollback, install):
            self.assertFalse(r["awf_receipt"]["explore_allowed"])
            self.assertEqual(r["role"], "serve")
            self.assertEqual(r["tests_used"], 20)

    def test_global_cap_with_neither_alias_at_its_own_cap(self):
        # Recorded synthetic zero-reward path. The JS driver revalidates each
        # effort while replaying the preceding results through gh-aw applyRun.
        fixtures = {
            "m": outcome("medium", 0, 4_000_000), "l": outcome("low", 0, 2_000_000),
            "h": outcome("high", 0, 7_000_000),
        }
        history = [fixtures[k] for k in "mllllmlhmlmllhmlmlhlmlhmlmlhl" + "m" * 21]
        rows = gh_native._adaptives([history[:i] for i in range(len(history))])
        tests = Counter()
        for row in rows:
            self.assertEqual(row["tests_used"], sum(tests.values()))
            if row["role"] == "test":
                tests[row["effort"]] += 1
        self.assertEqual(tests, {"low": 15, "high": 5})
        self.assertEqual(rows[28]["role"], "test")
        self.assertTrue(all(r["role"] == "serve" and r["effort"] == "medium" for r in rows[29:]))
        self.assertEqual(rows[30]["reason"], "explore_denied")


if __name__ == "__main__":
    unittest.main()
