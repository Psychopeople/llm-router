"""Exploratory, matched-state quality regression. Reuse the initial held-out cost predictions exactly."""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import numpy as np
from catboost import CatBoostRegressor

from .contrast_runtime import ContrastRouter
from .experiment import group, macro, sha, table, timed, write
from .model import SEEDS, vector
from .portable import pack
from .prepare import check, read, table as load_csv
from .runtime import FEATURES, LEVELS, decide

OTHER = ("low", "high")


def state(g):
    return g["medium"]["features"]


def diff(g, e):
    return g[e]["resolved"] - g["medium"]["resolved"]


def fit(train):
    counts = Counter(g["medium"]["task"] for g in train)
    w = np.array([1/counts[g["medium"]["task"]] for g in train])
    w /= w.mean()
    x = np.stack([vector(state(g)) for g in train])
    out = {}
    for e in OTHER:
        y = np.array([diff(g, e) for g in train], dtype=np.float64)
        out[e] = []
        for seed in SEEDS:
            if len(set(y)) == 1:
                model = float(y[0])
            else:
                model = CatBoostRegressor(iterations=50, depth=3, l2_leaf_reg=4, learning_rate=.07,
                                          random_seed=seed, thread_count=1, verbose=False, allow_writing_files=False)
                model.fit(x, y, sample_weight=w)
            out[e].append(model)
    return out


def predict(heads, g):
    x = vector(state(g)).reshape(1, -1)
    def predict_one(h):
        return h if isinstance(h, float) else float(h.predict(x, thread_count=1)[0])
    return [0. if e == "medium" else float(np.clip(np.mean([predict_one(h) for h in heads[e]]), -1, 1))
            for e in LEVELS]


def evaluate(groups, by, manifest, forecasts):
    outcomes = []
    for f in manifest["folds"]:
        kept = [g for g in groups.values() if g["medium"][by] != f["held"]]
        held = [g for g in groups.values() if g["medium"][by] == f["held"]]
        left, right = [{g["medium"]["task"] for g in side} for side in (kept, held)]
        check(not left & right and sorted(left) == f["train"] and sorted(right) == f["test"],
              "Issue or repository leakage")
        heads = fit(kept)
        for g in held:
            m = g["medium"]
            pid = m["point"]
            costs = [forecasts[by, pid, e] for e in LEVELS]
            check(all(row["held"] == f["held"] and row["task"] == m["task"] for row in costs),
                  "Different cost fold")
            price = [float(row["estimated_cost"]) for row in costs]
            previous = [float(row["probability"]) for row in costs]
            change = predict(heads, g)
            y = [diff(g, e) for e in LEVELS]
            e = LEVELS[decide(change, price)]
            def mse(pred):
                return sum((pred[i]-y[i])**2 for i in (0, 2))/2
            outcomes.append(dict(fold=by, held=f["held"], point=pid, task=m["task"],
                                 high_pred=change[2], low_pred=change[0], high_actual=y[2], low_actual=y[0],
                                 comparison=LEVELS[decide(previous, price)], selected=e, solved=g[e]["resolved"],
                                 usd=g[e]["cost"], delta=diff(g, e), zero_mse=mse([0., 0., 0.]),
                                 original_mse=mse([q-previous[1] for q in previous]), paired_mse=mse(change)))
    check(len(outcomes) == len(groups) and {x["point"] for x in outcomes} == set(groups), "Incomplete split")
    return dict(n=len(outcomes), selected=dict(Counter(r["selected"] for r in outcomes)),
                solved=sum(r["solved"] for r in outcomes), gained=sum(r["delta"] == 1 for r in outcomes),
                lost=sum(r["delta"] == -1 for r in outcomes), task_macro={k: macro(outcomes, k)
                 for k in ("solved", "usd", "zero_mse", "original_mse", "paired_mse")}), outcomes


def run(root, folder):
    src = root / "results/run_1"
    data = read(root / "dataset/triples.json")
    groups = group(data)
    report = read(src / "final_info.json")
    check(report["samples_digest"] == data["digest"], "Wrong base experiment")
    forecasts = {(r["fold"], r["point"], r["effort"]): r for r in load_csv(src / "head_predictions.csv")
                 if r["method"] == "catboost"}
    orig = {(r["fold"], r["point"]): r["selected"] for r in load_csv(src / "decisions.csv")
            if r["method"] == "catboost"}
    folder.mkdir(exist_ok=False, parents=True)
    details = []
    summary = dict(exploratory=True, samples_digest=data["digest"], seeds=SEEDS)
    for name in ("task", "repository"):
        summary[name], cases = evaluate(groups, name, report[name], forecasts)
        check(all(r["comparison"] == orig[name, r["point"]] for r in cases), "Baseline replay differs")
        print(name, summary[name], flush=True)
        details.extend(cases)
    table(folder / "paired_decisions.csv", details)
    heads = fit(list(groups.values()))
    base = src / "router.json"
    overlay = folder / "deltas.json"
    payload = dict(format="paired-pilot-v1", features=FEATURES, development_only=True,
                   base_sha256=sha(base.read_bytes()), deltas={e: [pack(h) for h in heads[e]] for e in OTHER})
    write(overlay, payload)
    model = ContrastRouter(base, overlay)
    err = []
    for g in groups.values():
        ref = predict(heads, g)
        local = model.recommend(state(g))["estimates"]
        err.extend(abs(local[e]["delta_vs_medium"] - ref[i]) for i, e in enumerate(LEVELS))
    check(max(err) < 1e-10, "Portable model disagrees")
    summary["portable_max_error"] = max(err)
    summary["model_only"] = timed(model.recommend, [state(g) for g in groups.values()], 100)
    write(folder / "final_info.json", summary)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--out_dir", type=Path, required=True)
    args = ap.parse_args()
    run(args.root, args.out_dir)
