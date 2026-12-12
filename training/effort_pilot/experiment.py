"""Offline training, grouped out-of-fold evaluation, model export and timing."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
from pathlib import Path
import sys
from time import perf_counter_ns

import catboost
import numpy as np
import sklearn

if __package__:
    from .model import FEATURES, LEVELS, SEEDS, Linear, Models, decide, options, vector
else:
    from model import FEATURES, LEVELS, SEEDS, Linear, Models, decide, options, vector


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, payload):
    with path.open("x", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, allow_nan=False, ensure_ascii=False)
        f.write("\n")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def table(path, data):
    with path.open("x", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, list(data[0]))
        writer.writeheader()
        writer.writerows(data)


def group(data):
    rows = data["samples"]
    if sha(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()) != data["digest"]:
        raise ValueError("Label file checksum mismatch")
    groups = {}
    for r in rows:
        g = groups.setdefault(r["point"], {})
        if (r["effort"] not in LEVELS or r["effort"] in g or r["resolved"] not in (0, 1)
                or not (np.isfinite(r["cost"]) and r["cost"] >= 0)
                or r["repository"] != r["task"].rsplit("-", 1)[0]):
            raise ValueError("Invalid branch or label")
        vector(r["features"])
        g[r["effort"]] = r
    for g in groups.values():
        if set(g) != set(LEVELS):
            raise ValueError("All arms must be present")
        for key in ("task", "features", "first_input", "snapshot", "v2", "stratum", "first_step"):
            if not all(row[key] == g["medium"][key] for row in g.values()):
                raise ValueError("Inconsistent fork: " + key)
        if sorted(r["order"] for r in g.values()) != [1, 2, 3]:
            raise ValueError("Bad trial order")
    return groups


def flat_price(r):
    t = r["tokens"]
    return (.10 * t["prompt_tokens"] + .50 * t["completion_tokens"]) / 1e6


def macro(rows, key):
    tasks = sorted({r["task"] for r in rows})
    return float(np.mean([np.mean([r[key] for r in rows if r["task"] == t]) for t in tasks]))


def evaluate(groups, by):
    """Keep complete issues, all repetitions and all branches together."""
    training, predictions, scores, folds = [], [], [], []
    for key in sorted({g["medium"][by] for g in groups.values()}):
        train = [r for g in groups.values() for r in g.values() if r[by] != key]
        test = [g for g in groups.values() if g["medium"][by] == key]
        left = sorted({r["task"] for r in train})
        right = sorted({g["medium"]["task"] for g in test})
        if not train or set(left).intersection(right):
            raise ValueError("Empty training fold or overlapping tasks")
        folds.append({"held": key, "train": left, "test": right, "train_rows": len(train),
                      "test_states": len(test), "train_quality_labels": sorted(set(r["resolved"] for r in train))})
        trees, linear = Models().fit(train), Linear().fit(train)
        means = [macro(train, k) for k in ("resolved", "cost")]
        for g in test:
            m = g["medium"]
            x = options(m["features"])
            individual = trees.estimates(x, individual=True)
            estimates = {"catboost": individual.mean(axis=0), "linear": linear.estimates(x),
                         "train_mean": np.tile(means, (3, 1))}
            estimates.update({f"seed_{s}": individual[i] for i, s in enumerate(SEEDS)})
            base = dict(fold=by, held=key, point=m["point"], task=m["task"], request=m["first_step"])
            assignments = {e: e for e in LEVELS}
            assignments["v2"] = m["v2"]
            for name, values in estimates.items():
                if name != "train_mean":
                    assignments[name] = LEVELS[decide(values[:, 0], values[:, 1])]
                for e, (prob, cost) in zip(LEVELS, values):
                    actual = g[e]
                    training.append(dict(**base, method=name, effort=e, probability=float(prob),
                                         estimated_cost=float(cost), actual_cost=actual["cost"],
                                         actual_solved=actual["resolved"], brier=float((prob-actual["resolved"])**2),
                                         absolute_error=float(abs(cost-actual["cost"]))))
            for method, effort in assignments.items():
                selected = g[effort]
                predictions.append(dict(**base, method=method, selected=effort, actual_solved=selected["resolved"],
                                        actual_cost=selected["cost"], uniform_cost=flat_price(selected),
                                        quality_delta=selected["resolved"]-m["resolved"],
                                        cost_delta=selected["cost"]-m["cost"], calls=selected["calls"]))
    for method in sorted({p["method"] for p in predictions}):
        chosen = [r for r in predictions if r["method"] == method]
        scores.append(dict(fold=by, method=method, n=len(chosen),
                           task_macro_solved=macro(chosen, "actual_solved"), task_macro_usd=macro(chosen, "actual_cost"),
                           task_macro_flat_usd=macro(chosen, "uniform_cost"), task_macro_calls=macro(chosen, "calls"),
                           solved=sum(r["actual_solved"] for r in chosen), total_usd=sum(r["actual_cost"] for r in chosen),
                           flat_usd=sum(r["uniform_cost"] for r in chosen),
                           gained=sum(r["quality_delta"] == 1 for r in chosen),
                           lost=sum(r["quality_delta"] == -1 for r in chosen),
                           **{level: sum(r["selected"] == level for r in chosen) for level in LEVELS}))
    metrics = {name: {k: macro([r for r in training if r["method"] == name], k)
                      for k in ("brier", "absolute_error")}
               for name in sorted({r["method"] for r in training})}
    return dict(folds=folds, scores=scores, regression=metrics), predictions, training


def timed(call, states, rounds):
    for i in range(60):
        call(states[i % len(states)])
    values = []
    for _ in range(rounds):
        for state in states:
            t = perf_counter_ns()
            call(state)
            values.append((perf_counter_ns()-t)/1e6)
    return dict(samples=len(values), **{f"p{p}_ms": float(np.percentile(values, p)) for p in (50, 95, 99)})


def train(data, folder):
    groups = group(data)
    folder.mkdir(parents=True, exist_ok=False)
    rows = data["samples"]
    print(f"Matched intervention data: {len(rows)} rows from {len(groups)} states. Hold out complete tasks.")
    result = dict(cohort=data["cohort"], samples_digest=data["digest"], points=len(groups), branches=len(rows),
                  task_count=len(set(r["task"] for r in rows)), request_count=sum(r["calls"] for r in rows),
                  total_generation_usd=sum(r["cost"] for r in rows), seeds=SEEDS,
                  distinct_patches=len({(r["task"], r["patch_sha256"]) for r in rows}),
                  discordant_states=[pid for pid, g in groups.items() if len({r["resolved"] for r in g.values()})>1],
                  server_confirmed=sum(a["reported_effort"] == a["target"] for r in rows for a in r["receipts"]),
                  runtime=dict(python=sys.version.split()[0], catboost=catboost.__version__,
                               numpy=np.__version__, sklearn=sklearn.__version__, platform=platform.platform(),
                               logical_cpu_count=os.cpu_count(), inference_threads_per_model=1))
    actions, heads, reports = [], [], []
    for criterion in ("task", "repository"):
        print("Evaluating without crossing", criterion, "boundaries", flush=True)
        summary, selected, estimates = evaluate(groups, criterion)
        actions.extend(selected)
        heads.extend(estimates)
        reports.extend(summary["scores"])
        result[criterion] = summary
        print(criterion, next(r for r in summary["scores"] if r["method"] == "catboost"), flush=True)
    table(folder / "decisions.csv", actions)
    table(folder / "head_predictions.csv", heads)
    table(folder / "comparison.csv", reports)
    table(folder / "observed.csv", [
        {**{k: r[k] for k in ("task", "point", "first_step", "stratum", "effort", "order", "status", "calls",
                                "retries", "resolved", "cost", "patch_sha256")}, "uniform_cost": flat_price(r),
         "first_reasoning": r["receipts"][0]["reasoning_tokens"], **r["tokens"]} for r in rows])
    print("Refit on development data only, then verify CBM round-trip and time single-thread inference.")
    ensemble = Models().fit(rows)
    ensemble.save(folder / "weights")
    loaded = Models.load(folder / "weights")
    states = [g["medium"]["features"] for g in groups.values()]
    for state in states:
        np.testing.assert_allclose(ensemble.estimates(options(state)), loaded.estimates(options(state)),
                                   atol=1e-11, rtol=1e-11)
        if loaded.recommend(state)["suggestion"] != ensemble.recommend(state)["suggestion"]:
            raise ValueError("Prediction changed after serialization")
    write(folder / "example_features.json", states[0])
    write(folder / "example_output.json", loaded.recommend(states[0]))
    result["model_only"] = timed(loaded.recommend, states, 100)
    print("Precomputed state → three options → suggested effort, ms:", result["model_only"])
    write(folder / "final_info.json", result)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=Path("dataset/triples.json"))
    ap.add_argument("--out_dir", type=Path, required=True)
    args = ap.parse_args()
    train(read(args.data), args.out_dir)
