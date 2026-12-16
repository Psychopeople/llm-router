"""Paired replay of complete matching paths only. No joining branches at a switch."""
from collections import Counter
import csv
import json
import os
from pathlib import Path
import subprocess
import sys

from collect import LOCAL
from rules import BRIEF, active, balance, ladder, session
from vela import digest, DSL, REV

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import compare
from report import check, rows

ARMS = compare.ARMS


def load():
    root = HERE.parent
    cases = json.loads((root / "cases.json").read_bytes())
    records = json.loads((LOCAL / "boundaries.json").read_bytes())
    by_key = {(r["arm"], r["task"]): r for r in records}
    check(len(records) == len(by_key) == 200, "ambiguous trace set")
    receipts = {q["calibration_id"]: q for f in ("0.jsonl", "compare/gateway.jsonl")
                for q in rows(root / "local" / f)}
    sequences = {}
    for parent in ("", "compare/"):
        for node in range(int(parent == ""), 5):
            for r in rows(root / "local" / f"{parent}{node}.jsonl"):
                arm, i = r.get("arm", "high"), r["index"]
                key = arm, cases[i]["id"]
                ep = by_key.pop(key)
                check(key[1] == r["id"] and [x["id"] for x in ep["turns"]] == r["ids"], str(key))
                for j, t in enumerate(ep["turns"]):
                    q = receipts[t["id"]]
                    check(q["session_id"] == r["session"] and q["target_effort"] == arm, str(key))
                    check(t["retry"] == (q["attempt_index"] == 2) and q["attempt_index"] in (1, 2), str(key))
                    check(t["last"] in ("user", "tool") and (t["last"] == "tool") == (t["results"] > 0)
                          and 0 <= t["failed"] <= t["results"], str(key))
                    check((not active(t)) == (j == 0) and t["retry"] == t["after_tool"], str(key))
                    check(q["prompt_tokens"] < 200_000, "long_context needs separate handling")
                    # Only the Go probe sees these, after it scores the corresponding boundary.
                    t.update(prompt=q["prompt_tokens"], hit=q["cached_tokens"], output=q["completion_tokens"])
                ep["sha"] = digest(ep.pop("opening"))
                sequences[arm, i] = ep
    check(not by_key, "unused episodes")
    return sequences


def probe(seq):
    episodes = [seq["low", i]["turns"] for i in range(50)]
    exe = LOCAL / ("probe.exe" if os.name == "nt" else "probe")
    result = subprocess.run([str(exe)], input=json.dumps(episodes).encode(),
                            check=True, capture_output=True)
    traces = json.loads(result.stdout)
    check(len(traces) == len(episodes) and all(len(s) == len(t)
          for s, t in zip(traces, episodes)), "incomplete utility trace")
    (LOCAL / "utility.json").write_bytes(result.stdout)
    return traces


def match(policy, turns, arm):
    held = None
    for j, t in enumerate(turns):
        choice = policy(held, t, j)
        if choice != arm:
            return j
        held = choice
    return None


def decide(seq, traces, use_vela):
    plan = []
    for i in range(50):
        turns = seq["low", i]["turns"]
        shadow = traces[i]
        # Corrections from the executor aren't human feedback. Stress the lock
        # separately by requesting an upgrade on every continuation, even successes.
        rules = lambda held, t, j: ladder(held, t, "keep")
        stress = lambda held, t, j: ladder(held, t, "up")
        utility = lambda held, t, j: session(held, t, shadow[j])
        for label, fn in (("ladder", rules), ("ladder_stress", stress), ("session", utility)):
            check(match(fn, turns, "low") is None, f"unmatched {label} case {i}")
        row = dict(index=i, low_requests=len(turns), low_retries=sum(t["retry"] for t in turns),
                   low_tool_results=sum(t["results"] for t in turns),
                   low_nonzero=sum(t["failed"] for t in turns),
                   low_adjacent_nonzero=int(any(x["failed"] and y["failed"]
                                               for x, y in zip(turns, turns[1:]))),
                   shadow_clean_up=sum(x["chosen"] == "effort_up" and not x["evidence"]["tool_failures"]
                                       for x in shadow),
                   shadow_up=sum(x["chosen"] == "effort_up" for x in shadow),
                   ladder="low", session="low")
        if use_vela:
            high = seq["high", i]
            a = json.loads((LOCAL / "inference" / (high["sha"] + ".json")).read_bytes())
            check((a["sha256"], a["model"], a["dsl"]) == (high["sha"], REV, DSL), str(i))
            lane, first, score = balance(a, a["sha256"] in use_vela["brief"])
            fn = lambda held, t, j: "high" if active(t) else first
            divergence = match(fn, high["turns"], "high")
            row.update(high_requests=len(high["turns"]), high_retries=sum(t["retry"] for t in high["turns"]),
                       opening_sha256=high["sha"], lane=lane, first=first, score=round(score, 6),
                       mom="high" if divergence is None else "unmatched")
            for arm in ARMS:
                row[arm + "_path"] = "".join("R" if t["retry"] else "T" if active(t) else "U"
                                             for t in seq[arm, i]["turns"])
        plan.append(row)
    return plan


def save(name, records):
    with (HERE / name).open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def signals(seq):
    items = json.loads((LOCAL / "boundaries.json").read_bytes())
    brief = {digest(r["opening"]) for r in items if any(b in r["opening"].lower() for b in BRIEF)}
    scores = {}
    for (arm, i), ep in sorted(seq.items()):
        key = ep["sha"]
        if key not in scores:
            a = json.loads((LOCAL / "inference" / (key + ".json")).read_bytes())
            check((a["sha256"], a["model"], a["dsl"]) == (key, REV, DSL), key)
            lane, first, score = balance(a, key in brief)
            scores[key] = dict(index=i, arms=arm, **a, brief=int(key in brief), lane=lane,
                               first=first, score=round(score, 6))
        else:
            check(scores[key]["index"] == i, "duplicate prompt")
            scores[key]["arms"] += "+" + arm
    save("signals.csv", sorted(scores.values(), key=lambda x: (x["index"], x["sha256"])))
    print("unique prompts", len(scores), Counter(a["lane"] for a in scores.values()))
    return {"brief": brief}


def run(with_vela):
    seq = load()
    traces = probe(seq)
    plan = decide(seq, traces, signals(seq) if with_vela else None)
    print("low totals", {k: sum(r[k] for r in plan) for k in
                         ("low_requests", "low_retries", "low_tool_results", "low_nonzero", "shadow_up")})
    # Grading is downstream. No task outcomes, future usage or prices select the actions.
    cases, data, _, _ = compare.audit(HERE.parent, True)
    for name in ["ladder", "session"] + (["mom"] if with_vela else []):
        total = Counter()
        for i, row in enumerate(plan):
            arm = row[name]
            if arm == "unmatched":
                continue
            total.update(data[arm][i])
        print(name, total)
    if with_vela:
        for i, row in enumerate(plan):
            row["instance_id"] = cases[i]["id"]
            for arm in ARMS:
                c = data[arm][i]
                for k in ("solved", "calls", "prompt", "hit", "write", "output", "reasoning", "nano"):
                    row[f"{arm}_{k}"] = c[k]
        save("replay.csv", plan)


if __name__ == "__main__":
    run("--rules-only" not in sys.argv)
