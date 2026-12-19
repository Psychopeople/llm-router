"""Offline verification of the actual Go and Node runners. Build first with gh_build."""
from collections import Counter
import csv
import hashlib
import json
import os
from pathlib import Path
import random
import unittest
from unittest.mock import patch

if __package__:
    from . import gh_native as native, gh_routes as reference
else:
    import gh_native as native
    import gh_routes as reference


class FilesTest(unittest.TestCase):
    def test_deployment(self):
        files = native.deployment()
        self.assertEqual(len(files), len({f.name for f in files}))
        self.assertTrue(all(p.is_file() for p in files))
        self.assertNotIn("gh_routes.py", [p.name for p in files])
        binary = next(f for f in files if f.name == "gh-table")
        header = binary.read_bytes()[:20]
        self.assertEqual(header[:6], b"\x7fELF\x02\x01")
        self.assertEqual(header[18:20], b"\x3e\x00")
        manifest = json.loads((native.root() / "gh_native_build.json").read_bytes())
        adapter = native.HERE / "gh_table_main.go"
        self.assertEqual(hashlib.sha256(adapter.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                         manifest["adapter"])

    def test_fail_closed(self):
        with patch.dict(os.environ, {"GH_NATIVE_DIR": str(native.HERE / "absent-awf-input")}):
            with self.assertRaises(FileNotFoundError):
                native.adaptive([])
            with self.assertRaises(FileNotFoundError):
                native.table("fix", {"difficulty": 1})
        with patch.dict(native.JS, {"adaptive-select.js": "0" * 64}):
            with self.assertRaisesRegex(RuntimeError, "adaptive-select.js"):
                native.adaptive([])
        with patch.dict(native.GO, {"cost-balanced.json": "0" * 64}):
            with self.assertRaisesRegex(RuntimeError, "cost-balanced.json"):
                native.table("Fix this module", {"difficulty": 1})


class NativeTableTest(unittest.TestCase):
    def test_official_examples(self):
        text = "workflow across services <pr_description>Please fix this package</pr_description>"
        examples = [(text, {"difficulty": n}) for n in ("1.1", "2", "2.5")]
        rows = native._tables([native._query(*x) for x in examples])
        self.assertEqual([x["effort"] for x in rows], ["low", "medium", "high"])
        self.assertEqual([x["label"] for x in rows],
                         ["fix/subsystem/easy", "fix/subsystem/medium", "fix/subsystem/hard"])
        self.assertEqual(rows, [reference.table(*x) for x in examples])

    def test_keyword_precedence(self):
        openings = ["fix", "Create a service", "how do we repair a crash?",
                    "Could you kindly debug this repository", "workflow bug across services",
                    "Upgrade this file", "architecture", "refactor both files", "hello",
                    "explain this function", "a_bug in m", "输入文字\n\"bug\""]
        signals = [{"difficulty": d} for d in (0, 1, 1.49, 1.5, 2, 2.5, 3, 4)]
        inputs = [(m, s) for m in openings for s in signals]
        expected = [reference.table(*x) for x in inputs]
        with patch.object(reference, "table", side_effect=AssertionError):
            self.assertEqual(native._tables([native._query(*x) for x in inputs]), expected)
        for score in (float("nan"), 4.1, -1):
            with self.assertRaises(ValueError):
                native.table("Fix this test", dict(difficulty=score))

    @unittest.skipUnless((native.LOCAL.parent.parent / "vsr" / "boundaries.json").is_file(),
                         "optional archived prompts unavailable")
    def test_public_opening_signals(self):
        # Only first user messages. Never inspect any trajectory's results.
        path = native.LOCAL.parent.parent / "vsr" / "boundaries.json"
        openings = {r["opening"] for r in json.loads(path.read_bytes())}
        with (native.HERE.parent / "vsr" / "signals.csv").open(encoding="utf8") as signals:
            sig = {r["sha256"]: r for r in csv.DictReader(signals)}
        samples = [(m, sig[hashlib.sha256(m.encode()).hexdigest()]) for m in sorted(openings)]
        self.assertEqual(len(samples), 63)
        self.assertEqual(native._tables([native._query(*x) for x in samples]),
                         [reference.table(*x) for x in samples])


class NativeAdaptiveTest(unittest.TestCase):
    def test_bound_receipts(self):
        history = [dict(effort="medium", solved=1, usd=.004),
                   dict(effort="low", solved=1, usd=.001),
                   dict(effort="low", solved=0, usd=.001)]
        with patch.object(reference, "adaptive", side_effect=AssertionError):
            cold, test, switch, cancel = native._adaptives([history[:i] for i in range(4)])
        self.assertEqual(cold["effort"], "medium")
        self.assertEqual((test["role"], test["effort"]), ("test", "low"))
        self.assertEqual(switch["reason"], "incumbent_switched")
        self.assertEqual(cancel["incumbent_before"], "medium")
        self.assertFalse(cancel["evidence"]["low"]["last_ok"])
        self.assertEqual(test["awf_receipt"]["costs"]["openai/luna-low@low"]["basis"], "estimated")
        self.assertEqual(switch["awf_receipt"]["costs"]["openai/luna-low@low"]["basis"], "measured")
        self.assertEqual(native.adaptive([]), cold)

    def test_conflict_and_bad_feedback(self):
        with self.assertRaisesRegex(RuntimeError, "Effort conflict"):
            native.adaptive([dict(effort="high", solved=True, usd=0.01)])
        for raw in [dict(effort="medium", solved=None, usd=1), dict(effort="medium", solved=1, usd=-1)]:
            with self.assertRaises(ValueError):
                native.adaptive([raw])

    def test_native_reducer_and_selector_in_serial(self):
        rng = random.Random(20261219)
        histories, expected, trials = [], [], []
        for j in range(32):
            history = []
            tested = Counter()
            for _ in range(50):
                choice = reference.adaptive(history)
                expected.append(choice)
                histories.append(history.copy())
                trials.append(tested.copy())
                arm = choice["effort"]
                tested[arm] += int(choice["role"] == "test")
                usd = dict(low=.002, medium=.004, high=.007)[arm]
                history.append(dict(effort=arm, solved=int(rng.random() < j / 31),
                                    usd=usd * rng.uniform(.1, 2.0)))
        with patch.object(reference, "adaptive", side_effect=AssertionError):
            actual = native._adaptives(histories)
        reasons = 0
        for i, (a, b) in enumerate(zip(actual, expected, strict=True)):
            for field in ("effort", "role", "incumbent", "incumbent_before", "tests_used"):
                self.assertEqual(a[field], b[field])
            self.assertEqual(a["awf_receipt"]["run"]["id"], str(i % 50 + 1))
            if a["reason"] != b["reason"]:
                # The upstream reducer records per-pair test counts in addition to
                # our total budget. If one alias spent all 20 slots it is ineligible.
                self.assertEqual((a["reason"], b["reason"]), ("no_challenger", "explore_denied"))
                self.assertEqual(a["tests_used"], 20)
                self.assertEqual(max(trials[i].values()), 20)
                reasons += 1
            for tier in native.LEVELS:
                x, y = a["evidence"][tier], b["evidence"][tier]
                self.assertEqual(x["last_ok"], y["last_ok"])
                for k in ("p", "hopeful", "wins", "losses", "measured", "usd", "p_score", "hopeful_score"):
                    self.assertAlmostEqual(x.get(k), y.get(k), places=13)
        self.assertEqual(reasons, 8)


if __name__ == "__main__":
    unittest.main()
