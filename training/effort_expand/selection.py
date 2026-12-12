"""Explain decisions from saved predictions without changing the fit or exploring new cutoffs."""
from __future__ import annotations

from collections import Counter
from statistics import median

from training.effort_pilot.prepare import check
from training.effort_pilot.runtime import LEVELS, QUALITY_SLACK, RELATIVE_SAVING, decide
from .dataset import groups, state_key


def explain(prediction):
    """Use the original treatment order, tie breaking and exact boundary inequalities."""
    arms = [prediction["estimates"][e] for e in LEVELS]
    measure = "p_solved" if "p_solved" in arms[1] else "delta_vs_medium"
    quality = [v[measure] for v in arms]
    cost = [v["remaining_usd"] for v in arms]
    eligible = [i for i in (1,0,2) if quality[i] >= max(quality)-QUALITY_SLACK]
    best = min(eligible,key=cost.__getitem__)
    choice = decide(quality,cost)
    check(LEVELS[choice] == prediction["suggestion"] and min(cost) >= 0, "Prediction and decision differ")
    if 1 not in eligible:
        reason = "medium_outside_quality_range"
    elif len(eligible) == 1:
        reason = "only_medium_eligible"
    elif best == 1:
        reason = "medium_minimum_cost"
    elif choice == 1:
        reason = "saving_below_threshold"
    else:
        reason = "switch_for_saving"
    result = dict(choice=LEVELS[choice],reason=reason,measure=measure,spread=max(quality)-min(quality),
                  eligible=",".join(LEVELS[i] for i in eligible),cheapest_eligible=LEVELS[best],
                  saving_vs_medium=1-cost[best]/cost[1] if cost[1] else None)
    for i,level in enumerate(LEVELS):
        result[level+"_score"] = quality[i]
        result[level+"_usd"] = cost[i]
    return result


def explain_group(rows, predictions, scope):
    """One decision per unique model input. A different round cannot influence the recommendation."""
    triples = groups(rows)
    out = []
    summary = {}
    for model, estimates in predictions.items():
        check(estimates.keys() == triples.keys(), "Missing decisions")
        states = {}
        for pid, group in triples.items():
            row = group["medium"]
            key = state_key(row)
            entry = explain(estimates[pid])
            if key in states:
                check(states[key] == entry, "Different scores on an identical state")
                continue
            states[key] = entry
            out.append(dict(scope=scope,model=model,task=row["task"],first_input=row["first_input"],
                            first_step=row["first_step"],point=pid,**entry))
        spreads = [v["spread"] for v in states.values()]
        summary[model] = dict(states=len(states),reasons=dict(Counter(v["reason"] for v in states.values())),
                              median_spread=median(spreads),max_spread=max(spreads),
                              all_eligible=sum(v["eligible"].count(",") == 2 for v in states.values()),
                              quality_slack=QUALITY_SLACK,relative_saving=RELATIVE_SAVING)
    return summary,out
