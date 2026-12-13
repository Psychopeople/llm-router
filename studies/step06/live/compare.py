"""Paired four-arm summaries with issue-level resampling and exact discordance counts."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import comb
from random import Random

from .design import ARMS


def require(check, msg):
    if not check:
        raise ValueError(msg)


def ratio(a, b):
    return a/b if b else None


def exact_p(wins, losses):
    """Exact two-sided McNemar, conditional on pairs with discordant answers."""
    n = wins + losses
    if n == 0:
        return 1.
    return min(1., 2*sum(comb(n, j) for j in range(min(wins, losses)+1))/2**n)


def table(rows):
    data = defaultdict(dict)
    for x in rows:
        block = data[x["issue"]]
        require(x["arm"] in ARMS and x["arm"] not in block, "Duplicate or unknown arm")
        block[x["arm"]] = x
    require(data and all(set(block) == set(ARMS) for block in data.values()), "Require complete pairs")
    return dict(sorted(data.items()))


def total(rows):
    keys = ["resolved", "submitted", "nano", "unknown", "transport", "format_errors", "format_nano", "calls", "reads", "read_nano", "exports", "attached",
            "fallback", "equals_final", "hint", "visible_final", "combined_final", "rg_only_nano", "rg_missing", "rg_only", "timeout", "low", "medium", "high",
            "probe_ms", "preview_ms", "seconds", "model_combined", "separate", "separate_nano", "after_attach", "output", "reasoning", "prompt", "cached", "writes", "extended"]
    counts = {k: sum(x.get(k, 0) for x in rows) for k in keys}
    counts.update(episodes=len(rows), rate=counts["resolved"]/len(rows),
                  per_solve=ratio(counts["nano"], counts["resolved"]), per_task=counts["nano"]/len(rows),
                  statuses=dict(Counter(x["status"] for x in rows)), output_nano=500*counts["output"],
                  input_nano=counts["nano"]-500*counts["output"])
    return counts


def estimates(blocks, draws, seed):
    # Reuse the same resampled task indices across all arms and contrasts.
    strata = defaultdict(list)
    for iid, group in blocks.items():
        strata[iid.split("__")[0]].append(tuple((group[k]["nano"], int(group[k]["resolved"])) for k in ARMS))
    rng = Random(seed)
    dist = {k: [[], []] for k in ARMS[1:]}
    for _ in range(draws):
        groups = [row for ids in strata.values() for row in rng.choices(ids, k=len(ids))]
        dollars, passes = zip(*[(sum(x[0] for x in arm), sum(x[1] for x in arm)) for arm in zip(*groups)])
        for j, k in enumerate(ARMS[1:], 1):
            dist[k][0].append(100*(1 - dollars[j]/dollars[0]))
            dist[k][1].append(100*(passes[j] - passes[0])/len(groups))
    def interval(a):
        a.sort()
        return [a[int(.025*draws)], a[int(.975*draws)-1]]
    return {k: dict(saving_pct=interval(v[0]), pass_pp=interval(v[1])) for k, v in dist.items()}


def compare(rows, *, draws=20000, seed=61213):
    blocks = table(rows)
    groups = {k: total([x[k] for x in blocks.values()]) for k in ARMS}
    ref = groups["base"]
    n = len(blocks)
    valid = not any(x["unknown"] for x in groups.values())
    resampled = estimates(blocks, draws, seed) if min(x["base"]["nano"] for x in blocks.values()) > 0 else {}
    diffs = {}
    for k in ARMS[1:]:
        cur = groups[k]
        gains, losses, deltas = [], [], {}
        for iid, block in blocks.items():
            a, b = block["base"], block[k]
            if b["resolved"] != a["resolved"]:
                (gains if b["resolved"] else losses).append(iid)
            deltas[iid] = a["nano"]-b["nano"]
        require(sum(deltas.values()) == ref["nano"]-cur["nano"], "Different paired total")
        leave = [100*(sum(deltas.values())-deltas[i])/(ref["nano"]-b["base"]["nano"])
                 for i, b in blocks.items() if b["base"]["nano"] < ref["nano"]]
        diffs[k] = dict(nano=sum(deltas.values()), saving_pct=100*sum(deltas.values())/ref["nano"],
                        pass_pp=100*(len(gains)-len(losses))/n, calls=ref["calls"]-cur["calls"],
                        cheaper=sum(v > 0 for v in deltas.values()), gains=gains, losses=losses,
                        pass_exact_p=exact_p(len(gains), len(losses)), deltas=deltas,
                        leave_one_pct=[min(leave), max(leave)] if leave else [],
                        intervals=resampled.get(k), complete_prices=valid)
    # Savings are positive when a treatment costs less. Interaction measures extra saving beyond additivity.
    a, b, c, d = [groups[k]["nano"] for k in ARMS]
    factorial = dict(review_nano=(a-b+c-d)/2, tools_nano=(a-c+b-d)/2, interaction_nano=b+c-a-d)
    return dict(arms=groups, differences=diffs, paired_tasks=n, factorial=factorial, complete_prices=valid,
                draws=draws, seed=seed)
