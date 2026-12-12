"""Check out-of-fold actions against the actual forks and describe small-sample sensitivity."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import math
from pathlib import Path
from statistics import mean, median

from .prepare import EFFORTS, check, fingerprint, read, table, write
from .runtime import decide


def macro(items):
    return mean(mean(v) for v in items.values())


def one_case_out(items):
    return {task: macro({t: v for t, v in items.items() if t != task}) for task in items}


def branch_summary(rows):
    first = [r["receipts"][0] for r in rows]
    reasoning = [f["reasoning_tokens"] for f in first if f["reasoning_tokens"] is not None]
    return dict(n=len(rows), solved=sum(r["resolved"] for r in rows), calls=sum(r["calls"] for r in rows),
                status=dict(Counter(r["status"] for r in rows)),
                first_reasoning_observed=len(reasoning), first_reasoning_zero=reasoning.count(0),
                first_reasoning_median=median(reasoning) if reasoning else None,
                first_reasoning_mean=mean(reasoning) if reasoning else None,
                first_completion_mean=mean(f["completion_tokens"] for f in first),
                first_cache_hit=sum(f["cached_tokens"] for f in first)/sum(f["prompt_tokens"] for f in first),
                first_mean_usd=mean(f["estimate"] for f in first),
                first_reused=sum(f["cached_tokens"] > 0 for f in first),
                remaining_mean_usd=mean(r["cost"] for r in rows))


def summarize(rows):
    by_point = defaultdict(dict)
    for r in rows:
        check(r["effort"] not in by_point[r["point"]], "Repeated branch")
        by_point[r["point"]][r["effort"]] = r
    check(all(set(g) == set(EFFORTS) for g in by_point.values()), "Missing branch")
    types = defaultdict(list)
    for pid, g in by_point.items():
        types["".join(str(g[e]["resolved"]) for e in EFFORTS)].append(pid)
    receipt = [a for r in rows for a in r["receipts"]]
    check(len({a["request"] for a in receipt}) == len(receipt), "Duplicate API calls")
    return dict(outcomes_low_medium_high=dict(types),
                all_same_patch=[p for p, g in by_point.items() if len({r["patch_sha256"] for r in g.values()}) == 1],
                distinct_official=len({(r["task"], r["patch_sha256"]) for r in rows if r["grade"]["kind"] == "official"}),
                empty_branches=sum(r["grade"]["kind"] == "empty_submission" for r in rows),
                server_models=dict(Counter(a["reported_model"] for a in receipt)),
                reattempts=sum(r["retries"] for r in rows),
                first_by_effort={e: branch_summary([r for r in rows if r["effort"] == e]) for e in EFFORTS},
                first_by_order={i: branch_summary([r for r in rows if r["order"] == i]) for i in (1, 2, 3)})


def review(data, folder):
    info = read(folder / "final_info.json")
    rows = data["samples"]
    check(info["samples_digest"] == data["digest"] == fingerprint(rows), "Wrong labels")
    diag = summarize(rows)
    lookup = {(r["point"], r["effort"]): r for r in rows}
    preds = table(folder / "head_predictions.csv")
    choices = table(folder / "decisions.csv")
    points = {p for p, _ in lookup}
    tasks = {r["task"] for r in rows}
    check(len(tasks) >= 2, "Need two or more tasks")
    raw = {(r["fold"], r["method"], r["point"], r["effort"]): r for r in preds}
    check(len(raw) == len(preds), "Repeated prediction")
    for by in ("task", "repository"):
        details = {}
        splits = {f["held"]: f for f in info[by]["folds"]}
        for held, f in splits.items():
            check(set(f["train"]) == {r["task"] for r in rows if r[by] != held}
                  and set(f["test"]) == {r["task"] for r in rows if r[by] == held}
                  and not set(f["train"]).intersection(f["test"]), "Leakage in grouped validation")
        for score in info[by]["scores"]:
            method = score["method"]
            c = [r for r in choices if r["fold"] == by and r["method"] == method]
            check({r["point"] for r in c} == points and len(c) == len(points), "Missing held-out decision")
            q, cost, same = defaultdict(list), defaultdict(list), []
            for row in c:
                point, e = row["point"], row["selected"]
                r, m = lookup[point, e], lookup[point, "medium"]
                task = r["task"]
                check(r[by] == row["held"] and task == row["task"] and task in splits[row["held"]]["test"]
                      and int(row["actual_solved"]) == r["resolved"] and float(row["actual_cost"]) == r["cost"],
                      "Wrong fold, assessment or intervention")
                if method in EFFORTS or method == "v2":
                    expected = m["v2"] if method == "v2" else method
                else:
                    options = [raw[by, method, point, l] for l in EFFORTS]
                    prob = [float(o["probability"]) for o in options]
                    prices = [float(o["estimated_cost"]) for o in options]
                    expected = EFFORTS[decide(prob, prices)]
                check(e == expected, "Decision inconsistent with held-out values")
                q[task].append(r["resolved"])
                cost[task].append(r["cost"])
                if r["resolved"] == m["resolved"]:
                    same.append(r["cost"] - m["cost"])
            check(math.isclose(macro(q), score["task_macro_solved"], abs_tol=1e-10)
                  and math.isclose(macro(cost), score["task_macro_usd"], abs_tol=1e-10), "Macro score differs")
            details[method] = dict(per_task={t: dict(n=len(q[t]), rate=mean(q[t]), mean_usd=mean(cost[t]))
                                             for t in sorted(tasks)},
                                   selected_points={e: [r["point"] for r in c if r["selected"] == e] for e in EFFORTS},
                                   equal_result_points=len(same),
                                   total_delta_usd_when_equal=sum(same),
                                   omit_task_solved=one_case_out(q), omit_task_usd=one_case_out(cost))
        for d in details.values():
            baseline = details["medium"]
            # These are robustness checks on the *same out-of-fold predictions*, not new train/test splits.
            for name in ("solved", "usd"):
                v = "omit_task_" + name
                delta = [x - baseline[v][k] for k, x in d[v].items()]
                d["sensitivity_" + name] = [min(delta), max(delta)]
        diag[by] = details
    return diag


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--folder", type=Path, required=True)
    args = ap.parse_args()
    report = review(read(args.data), args.folder)
    write(args.folder / "diagnostics.json", report)
    print("Audited predictions and labels", report["outcomes_low_medium_high"])
