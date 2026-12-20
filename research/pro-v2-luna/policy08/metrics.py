"""Validate the published CSVs, calculate paired results and quantify draw imbalance."""
from collections import Counter, defaultdict
from hashlib import sha256
from math import isclose
from random import Random
from statistics import quantiles

from policy06.metrics import bill, read
from .decision import LEVELS, select
from .plan import ARMS, CASES, HERE, INDICES, QUEUES, RUN

TOKENS = "prompt hit write long output reasoning missing".split()
FIELDS = TOKENS + "solved calls nano low medium high up down retry".split()


def check(cond, message):
    if not cond:
        raise ValueError(message)


def task_data(index, arm, rows, pair):
    """Recompute all tabulated prices, time boundaries, selectors and moves."""
    totals = Counter(solved=int(pair["solved"]))
    check(pair["task"] == CASES[index]["id"] and index in QUEUES[int(pair["node"])], pair["task"])
    check(pair["session"] == sha256(f"{RUN}/{arm}/{pair['task']}".encode()).hexdigest()[:32], pair["task"])
    check(0 <= int(pair["passed"]) <= int(pair["required"]) and
          totals["solved"] == int(pair["passed"] == pair["required"]) and
          pair["verdict"] == ("PASSED" if totals["solved"] else "FAILED"), (index, arm))
    step, attempt, old, last, previous_delta, committed = 1, 1, "low", 0, 0, ""
    for r in rows:
        rid = r["request_id"]
        level = r["effort"]
        delta = LEVELS.index(level)-LEVELS.index(old)
        check(int(r["step"]) == step and int(r["attempt"]) == attempt and int(r["delta"]) == delta, rid)
        check(r["previous"] == (old if totals["calls"] else "") and r["gateway_previous"] == committed
              and int(r["wire_switch"]) == int((committed or "low") != level), rid)
        check(int(r["committed"]) == int(r["finish"] not in {"length", "content_filter"}), rid)
        if int(r["committed"]):
            committed = level
        if step == 1 or attempt > 1:
            check(old == level and r["draw"] == "", rid)
        else:
            if arm == "bidir":
                check(abs(delta) <= 1 and not r["selection_low"], rid)
            else:
                a, trace = select(arm, pair["task"], step, last)
                check(a == level and (float(r["draw"]) if r["draw"] else None) == trace["draw"], rid)
                for key in ("selection", "cost_micro", "objective_micro"):
                    for j, tag in enumerate(LEVELS):
                        check(isclose(float(r[key+"_"+tag]), trace[key][j], rel_tol=1e-12), rid)
            totals.update(decisions=1, reversals=int(previous_delta*delta < 0), jumps=int(abs(delta) == 2))
            previous_delta = delta
        totals.update({k:int(r[k]) for k in TOKENS})
        totals.update({level:1, "calls":1, "up":int(delta > 0), "down":int(delta < 0),
                       "retry":int(attempt > 1), "nano":bill(r), "switches":int(delta != 0)})
        old, last = level, int(r["prompt"])+int(r["output"])
        if r["status"] == "action":
            step, attempt = step+1, 1
        else:
            check(r["status"] == "format_error", rid)
            attempt += 1
    check(totals["nano"] == bill(pair) and all(totals[k] == int(pair[k]) for k in FIELDS), (arm, index))
    return totals


def load():
    expected = {(a, i) for i in INDICES for a in ARMS}
    requests, ids, head = defaultdict(list), set(), {}
    for r in read(HERE/"steps.csv"):
        check(r["request_id"] not in ids, r["request_id"])
        ids.add(r["request_id"])
        requests[r["arm"], int(r["index"])].append(r)
    check(requests.keys() == expected, "incomplete steps")
    for x in read(HERE/"openings.csv"):
        k = x["arm"], int(x["index"])
        check(k not in head and x["first_id"] == requests[k][0]["request_id"], k)
        head[k] = x
    check(head.keys() == expected, "incomplete headers")
    for i in INDICES:
        for key in ("opening_sha256", "system_sha256", "settings_sha256", "image_sha256", "node", "kernel"):
            check(len({head[a, i][key] for a in ARMS}) == 1, (i, key))
    pairs = {a:{} for a in ARMS}
    for p in read(HERE/"pairs.csv"):
        a, i = p["arm"], int(p["index"])
        check(i not in pairs[a] and p["session"] == head[a,i]["session"] and p["node"] == head[a,i]["node"], (a,i))
        pairs[a][i] = task_data(i, a, requests[a, i], p)
    check(all(sorted(g) == INDICES for g in pairs.values()), "incomplete pairs")
    return pairs, requests


def contrast(a, b):
    """Ratios on paired tasks, without treating requests as independent trials."""
    wins = [i for i in INDICES if a[i]["solved"] > b[i]["solved"]]
    losses = [i for i in INDICES if a[i]["solved"] < b[i]["solved"]]
    cheaper = [i for i in INDICES if a[i]["nano"] < b[i]["nano"]]
    def diff(indices):
        return 100*(sum(a[i]["nano"] for i in indices)/sum(b[i]["nano"] for i in indices)-1)
    rng = Random(808)
    boot = [diff(rng.choices(INDICES, k=len(INDICES))) for _ in range(20000)]
    cuts = quantiles(boot, n=40, method="inclusive")
    return dict(wins=wins, losses=losses, cheaper=cheaper, pct=diff(INDICES), lo=cuts[0], hi=cuts[-1])


def exposure(lengths):
    """Integrate over U on fixed non-retry lengths, including the opening Low."""
    avg = Counter()
    for n in lengths:
        previous = [1., 0., 0.]
        avg["low"] += 1
        for step in range(2, n+1):
            p = select("sample", "fixed", step, 0)[1]["selection"]
            avg.update(dict(zip(LEVELS, p)))
            # For fixed U the overlap of the two inverse-CDF bins gives P(keep).
            overlap = sum(max(0., min(sum(previous[:i+1]), sum(p[:i+1])) -
                              max(sum(previous[:i]), sum(p[:i]))) for i in range(3))
            avg["stable"] += 1 - overlap
            avg["sample"] += 1 - sum(a*b for a, b in zip(previous, p))
            previous = p
    return avg


if __name__ == "__main__":
    pairs, requests = load()
    for a, group in pairs.items():
        print(a, sum(group.values(), Counter()))
        if a != "bidir":
            print(contrast(group, pairs["bidir"]))
    print("sample vs stable", contrast(pairs["sample"], pairs["stable"]))
    print("On fixed stable lengths", exposure([v["calls"]-v["retry"] for v in pairs["stable"].values()]))
