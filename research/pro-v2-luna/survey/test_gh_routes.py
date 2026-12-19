"""Unit tests with optional, pinned parity checks against an upstream AWF tarball."""
import hashlib
import io
import json
import math
import os
from pathlib import Path
import random
import subprocess
import tarfile
import unittest

if __package__:
    from . import gh_routes as gh
else:
    import gh_routes as gh


class TableTest(unittest.TestCase):
    def test_schema(self):
        choices, _, _ = gh._lookup()
        self.assertEqual(len(choices), 240)
        self.assertEqual(set(v[1] for v in choices.values()), set(range(160)))
        for code, (model, _, pos) in choices.items():
            self.assertEqual(len(code.split("/")), 3)
            self.assertGreaterEqual(pos, 0)
            self.assertTrue(model.startswith("openai/"))
            self.assertIn(model.rsplit(":", 1)[1], gh.ORDER)
        self.assertEqual(choices["review/local/easy"][0], "openai/gpt-6.2-sol:medium")

    def test_survey_examples_and_template(self):
        request = ("Please solve this issue in the repository, across services. "
                   "<pr_description>Please fix this module.</pr_description>"
                   "Example: refactor the frontend and backend")
        for n, level in enumerate(("low", "medium", "high"), 1):
            answer = gh.table(request, {"difficulty": str(n)})
            self.assertEqual(answer["effort"], level)
            self.assertEqual(answer["label"], "fix/subsystem/" + gh.DIFFICULTY[n])
            self.assertEqual(answer["source_pair"], "openai/gpt-6.1-sol:" + level)
        self.assertEqual(gh._lookup()[0]["review/subsystem/hard"][0], "openai/gpt-6.1-terra:medium")

    def test_heuristic_precedence_and_rounding(self):
        cases = [
            ("Could you please fix this function?", 0, "fix/local/trivial"),
            ("Upgrade this module across services", 2.5, "chore/cross_system/hard"),
            ("Implement the design in two files", 1.5, "implement/multi_file/medium"),
            ("Refactor this component", 4, "refactor/local/expert"),
            ("buggy inverse_repository", 2.49, "unknown/unknown/medium"),
            ("Why is this test failing?", 1.1, "fix/local/easy"),
        ]
        for text, d, label in cases:
            self.assertEqual(gh.table(text, {"difficulty": d})["label"], label)

    def test_bad_inputs(self):
        for d in (math.nan, "NaN", math.inf, -1, 4.1, "oops"):
            with self.assertRaises(ValueError):
                gh.table("fix bug", {"difficulty": d})
        with self.assertRaises(ValueError):
            gh.table(" ", {"difficulty": 2})
        with self.assertRaises(ValueError):
            gh.projection(b"{}", b"{}")


def row(effort, solved, usd):
    return dict(effort=effort, solved=solved, usd=usd)


class AdaptiveTest(unittest.TestCase):
    def test_cold_start_frozen_feedback(self):
        self.assertEqual(gh.adaptive([])["effort"], "medium")
        history = [row("medium", 1, 0.006)]
        first = gh.adaptive(history)
        self.assertEqual((first["effort"], first["role"]), ("low", "test"))
        self.assertEqual(first["tests_used"], 0)
        self.assertAlmostEqual(first["evidence"]["low"]["usd"], 0.006 * gh.PRIOR["low"] / gh.PRIOR["medium"])
        self.assertEqual(first["evidence"]["low"]["p"], 0.9)
        self.assertEqual(first["evidence"]["low"]["hopeful"], 0.999)
        self.assertEqual(first, gh.adaptive(history))
        history.append(row("low", 1, 0.001))
        next_choice = gh.adaptive(history)
        self.assertEqual((next_choice["incumbent"], next_choice["reason"]), ("low", "incumbent_switched"))
        self.assertEqual(next_choice["tests_used"], 1)
        self.assertEqual(gh.adaptive([])["incumbent"], "medium")

    def test_failed_takeover_rechecked_after_serving(self):
        history = [row("medium", 1, 0.006), row("low", 1, 0.001), row("low", 0, 0.001)]
        new = gh.adaptive(history)
        self.assertEqual(new["incumbent_before"], "medium")
        self.assertEqual(new["incumbent"], "medium")
        self.assertFalse(new["evidence"]["low"]["last_ok"])
        self.assertGreater(new["evidence"]["low"]["wins"], 0)

    def test_high_cost_no_promotion_and_last_win_not_sufficient(self):
        history = [row("medium", 1, 0.005), row("low", 1, 0.010)]
        new = gh.adaptive(history)
        self.assertEqual((new["incumbent"], new["effort"]), ("medium", "medium"))
        self.assertEqual(new["evidence"]["low"]["measured"], 0.010)

    def test_decay_and_moving_cost(self):
        s = gh._summary([(1, 1, 0.003), (3, 0, 0.007)], 4)
        self.assertAlmostEqual(s["wins"], 0.98 ** 3)
        self.assertAlmostEqual(s["losses"], 0.98)
        self.assertAlmostEqual(s["measured"], 0.0034)
        self.assertAlmostEqual(s["p"], (4.5 + 0.98 ** 3) / (5 + 0.98 ** 3 + 0.98))
        self.assertGreater(s["hopeful"], s["p"])

    def test_budget_and_no_promotion_on_loss(self):
        history = []
        trials = 0
        for _ in range(50):
            d = gh.adaptive(history)
            self.assertEqual(d["tests_used"], trials)
            self.assertEqual(d["incumbent"], "medium")
            trials += int(d["role"] == "test")
            history.append(row(d["effort"], 0, {"medium": .004, "low": .002, "high": .007}[d["effort"]]))
        self.assertEqual(trials, 20)

    def test_history_rejected(self):
        for bad in (row("low", 1, 0.01), row("medium", None, 1), row("medium", 2, 1),
                    row("medium", 0, math.nan), row("medium", 0, -1), row("medium", 1, True)):
            with self.assertRaises(ValueError):
                gh.adaptive([bad])


def compare_selector(source):
    """Run the pinned, self-contained JS selector in Node against synthetic evidence."""
    digest = "f311a062a674a9b608354990ab50e8434828c74fa105639bd3c894ba12db8121"
    if hashlib.sha256(source).hexdigest() != digest:
        raise ValueError("unsupported AWF selector")
    vectors = []
    rng = random.Random(20261219)
    for trial in range(32):
        history = []
        for i in range(50):
            d = gh.adaptive(history)
            vectors.append(d)
            base = dict(low=.002, medium=.004, high=.007)[d["effort"]]
            history.append(row(d["effort"], int(rng.random() < trial / 31), base * rng.uniform(.1, 2.0)))
    driver = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const pair = t => 'openai/luna-' + t + '@' + t;
let mismatches = [];
for (let [i, d] of input.vectors.entries()) {
    const job = {workflow:'swe', run_id:String(i), attempt:1};
    const pairs = input.rank.filter(t => d.evidence[t].measured !== null).map(t => {
        const e=d.evidence[t];
        const credits = e.measured * 100000;
        return {pair:pair(t),wins:e.wins,losses:e.losses,runs:1,credits,model_credits:credits,
                last_ok:e.last_ok,bills:1,tests:0,tokens:{input:1,cache_read:0,cache_write:0,output:1,reasoning:0}};
    });
    const summary = {v:2,workflow:'swe',run:{id:String(i),attempt:1},mode:'live',generation:'5',
        scope:'repair',level:'balanced',incumbent:pair(d.incumbent_before),pairs,
        explore:{allowed:d.tests_used<20,turn:true,in_flight:0}};
    const js = module.exports.selectAdaptive({summary,rank:input.rank.map(pair),job,
        price:name=>input.price[name.split('@')[1]]});
    if (js.reason !== d.reason || js.selected !== pair(d.effort) || js.role !== d.role ||
        js.incumbent.after !== pair(d.incumbent)) mismatches.push(i);
}
console.log(JSON.stringify(mismatches));
"""
    test = json.dumps(dict(vectors=vectors, rank=gh.ORDER, price=gh.PRIOR))
    out = subprocess.run(["node", "-e", source.decode() + "\n" + driver], input=test, text=True,
                         check=True, stdout=subprocess.PIPE, timeout=60)
    return json.loads(out.stdout)


def compare_archive(data):
    root = "gh-aw-firewall-" + gh.AWF + "/containers/"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        source = tar.extractfile(root + "api-proxy/adaptive-select.js").read()
        table = tar.extractfile(root + "router/routing/cost-balanced.json").read()
        heuristics = tar.extractfile(root + "router/heuristics.go").read()
    projected = json.loads(Path(gh.__file__).with_name("gh_table.json").read_bytes())
    if gh.projection(table, heuristics) != projected:
        raise ValueError("AWF projection mismatch")
    return compare_selector(source)


@unittest.skipUnless(os.environ.get("AWF_ARCHIVE"), "optional upstream cross-check")
class UpstreamTest(unittest.TestCase):
    def test_awf(self):
        self.assertEqual(compare_archive(Path(os.environ["AWF_ARCHIVE"]).read_bytes()), [])


if __name__ == "__main__":
    unittest.main()
