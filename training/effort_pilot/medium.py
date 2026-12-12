"""Train a medium-only observational benchmark. No treatment-effect labels are inferred."""
import argparse
from collections import Counter
from pathlib import Path

import numpy as np
from catboost import CatBoostClassifier, CatBoostRegressor

from .prepare import read, rows, features, check, write
from .restore import cohort_at


def observations(root, source):
    files = {p["instance_id"]: source / p["relative_path"] for p in cohort_at(root).values()}
    examples = []
    for iid, trace in sorted(files.items()):
        run = trace.parents[2]
        meter = {a["calibration_id"]: a for a in rows(run / "routing.jsonl")}
        for group in ("medium", "auto-progress"):
            folder = run / group / iid
            history, actions = (rows(folder / name) for name in ("progress.jsonl", "actions.jsonl"))
            grade = read(folder.parent / "evaluation.json")
            check(grade["completed_ids"] == [iid] and not grade.get("error_ids"), "Unscored control")
            check(len(actions) == len(history) and all(a["calibration_id"] == h["calibration_id"]
                  for a, h in zip(actions, history)), "Unmatched actions")
            events = [meter[h["calibration_id"]] for h in history]
            check(all(e["profile"] == e["target_effort"] == "medium" and e["step_index"] == j
                      and e["status_code"] == 200 for j, e in enumerate(events, 1)), "Mixed history")
            for j in range(1, len(history)):
                x = features(history[:j], actions[:j], events[j-1])
                cost = sum(e["estimated_cost_usd"] for e in events[j:])
                examples.append(dict(task=iid, policy=group, request=j+1, features=x,
                                     quality=int(iid in grade["resolved_ids"]), cost=cost))
    return examples


def benchmark(examples, dest):
    names = sorted(examples[0]["features"])
    x = np.array([[r["features"][k] for k in names] for r in examples], dtype=float)
    y = np.array([r["quality"] for r in examples])
    cost = np.array([r["cost"] for r in examples])
    tasks = np.array([r["task"] for r in examples])
    counts = Counter(tasks)
    weights = np.array([1 / counts[k] for k in tasks])
    held = np.empty((len(y), 4))
    trials = []
    for task in [*sorted(counts), None]:
        train = tasks != task
        test = ~train
        w = weights[train] / weights[train].mean()
        params = dict(iterations=45, depth=3, learning_rate=.08, l2_leaf_reg=4, thread_count=1,
                      verbose=False, random_seed=20261212, allow_writing_files=False)
        q, c = CatBoostClassifier(**params), CatBoostRegressor(**params)
        q.fit(x[train], y[train], sample_weight=w)
        c.fit(x[train], cost[train] * 1000, sample_weight=w)
        if task is None:
            q.save_model(str(dest / "quality.cbm"))
            c.save_model(str(dest / "cost_milliusd.cbm"))
            write(dest / "features.json", dict(names=names, condition="medium throughout", cost_scale=1000))
            break
        held[test, 0] = q.predict_proba(x[test], thread_count=1)[:, 1]
        held[test, 1] = np.maximum(c.predict(x[test], thread_count=1)/1000, 0)
        held[test, 2] = np.average(y[train], weights=w)
        held[test, 3] = np.average(cost[train], weights=w)
        trials.append(dict(test=task, train=sorted(set(tasks[train].tolist())), n=int(test.sum())))
    def metrics(column):
        return dict(brier=float(np.average((held[:, column]-y)**2, weights=weights)),
                    mae_usd=float(np.average(np.abs(held[:, column+1]-cost), weights=weights)))
    result = dict(tasks=len(counts), examples=len(y), catboost=metrics(0), training_mean=metrics(2),
                  folds=trials, scope="medium only, observational, task macro-average")
    write(dest / "final_info.json", result)
    write(dest / "predictions.json", [dict(**r, probability=float(p[0]), cost_prediction=float(p[1]))
                                      for r, p in zip(examples, held)])
    print("Task-held-out scores:", result["tasks"], "tasks,", len(y), "observations", result["catboost"],
          "training mean", result["training_mean"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--source", type=Path, required=True)
    ap.add_argument("--out_dir", type=Path, required=True)
    args = ap.parse_args()
    print("Predict outcomes and remaining costs under fixed medium, excluding initial requests.")
    data = observations(args.root, args.source)
    args.out_dir.mkdir(exist_ok=False, parents=True)
    benchmark(data, args.out_dir)
