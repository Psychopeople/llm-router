"""Frozen queue. Use only previously unused SWE-bench Verified issues and public repositories."""
from __future__ import annotations

from itertools import permutations
from pathlib import Path
import argparse

from training.effort_pilot.prepare import check, EFFORTS, fingerprint, read, write

SEED = 20261212
COST_LIMIT = 3.00
RESERVE = .10
CALL_LIMIT = 5000
OLD = "602f26fe53b23a6a6dcb41a2aee63a48b97d5bedb4f89caf11712424a39fbef8"
POOL = {
    "pytest-dev__pytest": [10051, 7982, 7490, 10356, 8399, 7521, 10081, 7571, 7432, 7236, 7205],
    "sympy__sympy": [23824, 23950, 24066, 24213, 24443, 24539, 24562, 24661, 23534, 23413, 23262, 22914],
    "pydata__xarray": [6461, 6599, 6721, 6744, 6938, 6992, 7229, 7233, 7393, 4966, 4695, 4687],
    "sphinx-doc__sphinx": [9229, 9230, 9258, 9281, 9320, 9367, 9461, 9591, 9602, 9658, 9673, 9698, 9711],
}
EXCLUDED = {
    "astropy__astropy": [12907, 13033, 13236, 13398, 13453, 13579, 13977, 14096, 14182, 14309, 14365,
                         14369, 14508, 14539, 14598, 14995, 7166, 7336, 7606, 7671],
    "sphinx-doc__sphinx": [10323, 10435, 10449, 10466, 10614, 10673, 11445, 11510, 7440],
}
TEST_FILES = {
    "pytest-dev__pytest": ["testing/test_mark_expression.py", "testing/test_scope.py"],
    "sympy__sympy": ["sympy/core/tests/test_compatibility.py", "sympy/core/tests/test_cache.py",
                     "sympy/core/tests/test_sympify.py"],
    "pydata__xarray": ["xarray/tests/test_utils.py", "xarray/tests/test_formatting.py"],
    "sphinx-doc__sphinx": ["tests/test_util.py", "tests/test_util_nodes.py", "tests/test_util_osutil.py"],
}


def orders(index):
    perms = list(permutations(EFFORTS))
    # Every condition occurs in every position over a six-point cycle.
    first = list(perms[(index+SEED) % len(perms)])
    return [first, first[1:] + first[:1]]


def build():
    old = sorted(f"{repo}-{n}" for repo, numbers in EXCLUDED.items() for n in numbers)
    queue = {}
    for g, (repo, numbers) in enumerate(POOL.items()):
        for i, n in enumerate(numbers, 1):
            iid = f"{repo}-{n}"
            job = f"G{g+1}{i:02d}"
            queue[job] = dict(job=job, iid=iid, repository=repo, position=i, pool=g+1,
                              image="swebench/sweb.eval.x86_64."+iid.replace("__", "_1776_")+":latest",
                              public_files=TEST_FILES[repo],
                              planned=("reserve" if i>8 else "validation" if i in (3, 6) else "train"))
    check(len({c["iid"] for c in queue.values()}) == len(queue)
          and not set(old).intersection(c["iid"] for c in queue.values()), "Previously seen issue")
    return dict(model="gpt-6-luna", pilot=OLD, exclude=old, seed=SEED, cases=queue,
                budget_usd=COST_LIMIT, requests=CALL_LIMIT, stop_margin=RESERVE,
                input_features=14, active_per_repository=8, test_positions=[3, 6], limit_per_task=30,
                strategy="anchor_medium_then_matched_arms_followed_by_medium")


def plan_at(root):
    plan = read(Path(root)/"dataset/plan.json")
    check(plan == build(), "Frozen queue changed")
    return plan


def assignment(candidate, slot):
    check(1 <= slot <= candidate.get("slots",8) and (candidate["position"] == slot or candidate["planned"] == "reserve"), "Unknown slot")
    g = candidate["pool"]
    k = (g-1)*8+slot-1
    return dict(**candidate, slot=slot, serial=k, split="validation" if slot in (3, 6) else "train",
                repeat="early" if k % 2 == 0 else "later",
                order={name: orders(2*k+j) for j, name in enumerate(("early", "later"))})


def point_key(job, stage, repeat):
    return job + {"early":"A", "later":"B"}[stage] + str(repeat)


def choose(history, earlier, window=(2,4,7)):
    """Stop at the first qualifying state. No next-step action or outcome can affect selection."""
    n = len(history)
    start, minimum, cutoff = window
    if n == start and not earlier:
        return "early", "initial_context"
    if n < minimum or not earlier:
        return None
    h = history[-1]
    if h["tests"] == "failed" or h["kind"] == "test_failure":
        return "later", "failed_check"
    if h["exit_code"] != 0:
        return "later", "nonzero_action"
    if any(x["changed"] for x in history[start:]):
        return "later", "workspace_changed"
    if h["checks"]:
        return "later", "public_check"
    if n >= cutoff:
        return "later", "extended_search"
    return None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, required=True)
    args = ap.parse_args()
    payload = build()
    write(args.root/"dataset/plan.json", payload)
    print("Frozen design", fingerprint(payload), len(payload["cases"]), "candidates")
