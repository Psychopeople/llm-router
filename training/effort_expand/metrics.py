"""Matched one-decision policy scoring. Issues, not branches, are the evaluation units."""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations
from random import Random
from statistics import fmean

from training.effort_pilot.prepare import EFFORTS, check
from .dataset import groups, state_key, weights
from .design import SEED


def mean_rows(rows, key):
    w = weights(rows)
    return sum(x*r[key] for x,r in zip(w,rows))/sum(w)


def boot(pairs, repetitions=5000):
    """Paired issue bootstrap over the sampled tasks. Exploratory, particularly with only eight tasks."""
    if not pairs:
        return None
    rng = Random(SEED)
    draws = [fmean(rng.choices(pairs, k=len(pairs))) for _ in range(repetitions)]
    draws.sort()
    return [draws[int(repetitions*.025)], draws[int(repetitions*.975)-1]]


def outcomes(rows, suggestions):
    """Retrieve one actual trajectory per intervention. A deterministic policy must ignore repeat ID."""
    gs = groups(rows)
    check(set(suggestions) == set(gs), "Incomplete predictions")
    choices = {}
    data = []
    for pid, g in gs.items():
        ref = g["medium"]
        effort = suggestions[pid]
        check(effort in g and choices.setdefault(state_key(ref), effort) == effort, "Repeat-dependent policy")
        chosen = g[effort]
        data.append(dict(point=pid, task=ref["task"], first_input=ref["first_input"], repository=ref["repository"],
                         stage=ref["stage"], selected=effort, solved=chosen["resolved"], cost=chosen["cost"],
                         medium=ref["resolved"], delta=chosen["resolved"]-ref["resolved"],
                         medium_cost=ref["cost"], cost_delta=chosen["cost"]-ref["cost"],
                         calls=chosen["calls"], cached=chosen["tokens"]["cached_tokens"],
                         prompt=chosen["tokens"]["prompt_tokens"]))
    return data


def summary(data, intervals=False):
    by_task = defaultdict(list)
    for r in data:
        by_task[r["task"]].append(r)
    states = {state_key(r): r["selected"] for r in data}
    totals = {k:mean_rows(data, k) for k in ("solved", "medium", "delta", "cost", "medium_cost", "cost_delta", "calls")}
    totals["relative_cost"] = totals["cost"]/totals["medium_cost"]-1
    totals["cache_fraction"] = sum(r["cached"] for r in data)/max(1, sum(r["prompt"] for r in data))
    out = dict(tasks=len(by_task), states=len(states), triples=len(data), solved_count=sum(r["solved"] for r in data),
               decisions=dict(Counter(states.values())), decisions_repeats=dict(Counter(r["selected"] for r in data)),
               wins=sum(r["delta"] > 0 for r in data), losses=sum(r["delta"] < 0 for r in data),
               macro=totals)
    if intervals:
        out["bootstrap"] = {k: boot([mean_rows(v,k) for _,v in sorted(by_task.items())])
                            for k in ("delta","cost_delta")}
    return out


def evaluate(rows, methods, intervals=False):
    gs = groups(rows)
    policies = {e:dict.fromkeys(gs,e) for e in EFFORTS}
    policies.update({k:{i:r["suggestion"] for i,r in v.items()} for k,v in methods.items()})
    result = {}
    for name, mapping in policies.items():
        data = outcomes(rows, mapping)
        report = summary(data, intervals)
        for col in ("repository", "stage"):
            report[col] = {value:summary([r for r in data if r[col]==value]) for value in sorted({r[col] for r in data})}
        if name in methods:
            errors = []
            for pid,g in gs.items():
                pred = methods[name][pid]["estimates"]
                a = g["medium"]
                loss = dict(task=a["task"], first_input=a["first_input"])
                loss["cost_mae"] = fmean(abs(pred[e]["remaining_usd"]-g[e]["cost"]) for e in EFFORTS)
                if "p_solved" in pred["medium"]:
                    loss["brier"] = fmean((pred[e]["p_solved"]-g[e]["resolved"])**2 for e in EFFORTS)
                    changes = {e:pred[e]["p_solved"]-pred["medium"]["p_solved"] for e in EFFORTS}
                else:
                    changes = {e:pred[e]["delta_vs_medium"] for e in EFFORTS}
                loss["effect_mse"] = fmean((changes[e]-g[e]["resolved"]+a["resolved"])**2 for e in ("low","high"))
                loss["null_effect_mse"] = fmean((g[e]["resolved"]-a["resolved"])**2 for e in ("low","high"))
                errors.append(loss)
            report["errors"] = {k:mean_rows(errors,k) for k in sorted(errors[0].keys()-{"task","first_input"})}
        result[name] = report
    return result


def repeatability(rows):
    by_state = defaultdict(list)
    for g in groups(rows).values():
        by_state[state_key(g["medium"])].append(g)
    copies = [sorted(v, key=lambda g:g["medium"]["repeat"]) for v in by_state.values() if len(v) == 2]
    check(all(len(v) in (1,2) for v in by_state.values()), "Unexpected repetition count")
    if not copies:
        return dict(states=0)
    counts = {}
    for e in EFFORTS:
        counts[e] = dict(flipped=sum(x[e]["resolved"] != y[e]["resolved"] for x,y in copies),
                         patch_changed=sum(x[e]["patch_sha256"] != y[e]["patch_sha256"] for x,y in copies),
                         abs_cost_diff=fmean(abs(x[e]["cost"]-y[e]["cost"]) for x,y in copies))
    compared = Counter()
    for first, second in copies:
        for e in ("low","high"):
            a, b = [g[e]["resolved"]-g["medium"]["resolved"] for g in (first, second)]
            if a:
                compared["round_one_contrasts"] += 1
                compared["same_sign" if a == b else "tie" if not b else "opposite_sign"] += 1
                if a > 0:
                    compared["round_one_gains"] += 1
                    compared["gain_repeated"] += int(b > 0)
    same = sum(v["flipped"] for v in counts.values())
    different = sum(g[e]["resolved"] != g[f]["resolved"] for pair in copies for g in pair
                    for e,f in combinations(EFFORTS,2))
    return dict(states=len(copies), by_effort=counts, flipped=same, comparisons=3*len(copies),
                same_effort_disagreement=same/(3*len(copies)), other_effort_disagreement=different/(6*len(copies)),
                paired=dict(compared))
