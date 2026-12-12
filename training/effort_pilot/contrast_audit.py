"""Independently reconstruct the exploratory decisions from saved group-held-out predictions."""
from collections import defaultdict
from math import isclose
from statistics import mean

from .prepare import table, check, read, EFFORTS
from .runtime import decide, QUALITY_SLACK
from .contrast_runtime import ContrastRouter


def paired_results(folder):
    ext = folder.parent / "paired_1"
    if folder.name != "run_1" or not ext.exists():
        return {}
    metrics = read(ext / "final_info.json")
    check(metrics["samples_digest"] == read(folder / "final_info.json")["samples_digest"],
          "Paired model used different intervention data")
    base = {(r["fold"], r["point"], r["effort"]): r for r in table(folder / "head_predictions.csv")
            if r["method"] == "catboost"}
    observed = {(r["point"], r["effort"]): r for r in table(folder / "observed.csv")}
    extra = table(ext / "paired_decisions.csv")
    result = {}
    for by in ("task", "repository"):
        items = [r for r in extra if r["fold"] == by]
        count = metrics[by]
        check(len(items) == count["n"] and {r["point"] for r in items} == {p for p, _ in observed},
              "Missing paired predictions")
        costs, flat, solved = (defaultdict(list) for _ in range(3))
        decisions = {}
        gained, lost, blocked, margin = [], [], [], []
        for row in items:
            task, pid = row["task"], row["point"]
            projections = [base[by, pid, e] for e in EFFORTS]
            check(all(q["task"] == task and q["held"] == row["held"] for q in projections), "Fold drift")
            price = [float(q["estimated_cost"]) for q in projections]
            prob = [float(q["probability"]) for q in projections]
            change = [float(row["low_pred"]), 0., float(row["high_pred"])]
            margin.append(prob[2]-prob[1])
            viable = [i for i in (1, 0, 2) if prob[i] >= max(prob)-QUALITY_SLACK]
            if min(viable, key=lambda i: price[i]) != decide(prob, price):
                blocked.append(pid)
            arm = EFFORTS[decide(change, price)]
            check(arm == row["selected"] and EFFORTS[decide(prob, price)] == row["comparison"],
                  "Choice did not follow the recorded values")
            selected = observed[pid, arm]
            m = int(observed[pid, "medium"]["resolved"])
            q = int(selected["resolved"])
            check(q == int(row["solved"]) and q-m == int(row["delta"])
                  and float(selected["cost"]) == float(row["usd"]), "Misattributed outcome")
            if q > m:
                gained.append(pid)
            if q < m:
                lost.append(pid)
            costs[task].append(float(selected["cost"]))
            flat[task].append(float(selected["uniform_cost"]))
            solved[task].append(q)
            decisions[pid] = dict(selected=arm, change=dict(zip(EFFORTS, change)))
        rate, usd, uniform = (mean(mean(v) for v in data.values()) for data in (solved, costs, flat))
        success = sum(sum(v) for v in solved.values())
        counts = {e: sum(d["selected"] == e for d in decisions.values()) for e in EFFORTS}
        check(isclose(usd, count["task_macro"]["usd"]) and isclose(rate, count["task_macro"]["solved"])
              and len(gained) == count["gained"] and len(lost) == count["lost"] and success == count["solved"]
              and counts == {e: count["selected"].get(e, 0) for e in EFFORTS}, "Mismatched paired metrics")
        result[by] = dict(method="paired", task_macro_usd=usd, task_macro_flat_usd=uniform, solved=success,
                          task_macro_solved=rate, gained=len(gained), lost=len(lost), gained_points=gained,
                          lost_points=lost, decisions=decisions, original_saving_gate=blocked,
                          max_high_margin=max(margin), **counts)
    return result


def verify_contrast(folder, cohort):
    paired = paired_results(folder)
    if paired:
        model = ContrastRouter(folder / "router.json", folder.parent / "paired_1/deltas.json")
        for p in cohort.values():
            pred = model.recommend(p["features"])
            check(pred["suggestion"] in EFFORTS and pred["estimates"]["medium"]["delta_vs_medium"] == 0.,
                  "Unsupported contrast prediction")
    return paired
