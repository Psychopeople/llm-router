"""Test the fixed-medium predictions on intact, previously unseen issues. Never fit on these runs."""
from __future__ import annotations

import argparse
from pathlib import Path
import numpy as np
from catboost import CatBoostClassifier, CatBoostRegressor

from .prepare import read, write, rows, features, check
from .experiment import macro, table
from .model import Models, options


def extract(source, training_tasks):
    design = read(source / "plan.json")
    items = design["cases"]
    tasks = {item["instance"] for item in items}
    check(len(tasks) == len(items) == 12 and not training_tasks & tasks, "Hold-out leakage or missing case")
    result = []
    for item in items:
        run, iid = source / "runs" / item["run_id"], item["instance"]
        meta = read(run / "manifest.json")
        check(meta["model"] == "gpt-6-luna" and meta["limits"]["step_limit"] == 30
              and meta["limits"]["cost_limit"] == .1 and meta["instance_ids"] == [iid], "Different test setup")
        folder = run / "medium" / iid
        grade, info = read(folder.parent / "evaluation.json"), read(folder / "result.json")
        check(not any(grade.get(k) for k in ("infra_failure_ids", "ambiguous_failure_ids", "error_ids")),
              "Infrastructure failure in held-out data")
        check((grade["completed_ids"] == [iid] and info["status"] == "Submitted")
              or (grade["empty_patch_ids"] == [iid] and not info["patch_bytes"] and info["status"] == "LimitsExceeded"),
              "Incomplete held-out data")
        history, actions = (rows(folder / k) for k in ("progress.jsonl", "actions.jsonl"))
        by_id = {m["calibration_id"]: m for m in rows(run / "routing.jsonl")}
        metered = [by_id[h["calibration_id"]] for h in history]
        check(len(history) == len(actions) == info["model_calls"] and all(
            a["calibration_id"] == h["calibration_id"] and h["session"] == m["session_id"] == info["session"]
            and m["profile"] == m["target_effort"] == "medium" and h["step"] == j and m["status_code"] == 200
            for j, (a, h, m) in enumerate(zip(actions, history, metered), 1)), "Invalid held-out binding")
        for j in range(1, len(history)):
            result.append(dict(task=iid, request=j+1, features=features(history[:j], actions[:j], metered[j-1]),
                               quality=int(iid in grade["resolved_ids"]),
                               cost=sum(m["estimated_cost_usd"] for m in metered[j:])))
    return result


def run(baseline, source, dest, candidate=None):
    train = read(baseline / "predictions.json")
    held = extract(source, {r["task"] for r in train})
    order = read(baseline / "features.json")["names"]
    x = np.array([[r["features"][k] for k in order] for r in held])
    q, c = CatBoostClassifier(), CatBoostRegressor()
    q.load_model(str(baseline / "quality.cbm"))
    c.load_model(str(baseline / "cost_milliusd.cbm"))
    y = {key: macro(train, key) for key in ("quality", "cost")}
    pred = dict(training_mean=np.tile([y["quality"], y["cost"]], (len(x), 1)),
                medium_only=np.column_stack([q.predict_proba(x, thread_count=1)[:, 1],
                                             np.maximum(c.predict(x, thread_count=1)/1000, 0)]))
    if candidate:
        reg = Models.load(candidate)
        pred["branch_model_at_medium"] = reg.estimates(np.stack([options(r["features"])[1] for r in held]))
    summary = dict(tasks=len({r["task"] for r in held}), n=len(held), actual_task_solved=macro(held, "quality"),
                   actual_task_usd=macro(held, "cost"))
    logs = []
    for name, estimates in pred.items():
        details = [dict(task=r["task"], request=r["request"], model=name, resolved=r["quality"], cost=r["cost"],
                        probability=prob, predicted_usd=amount, brier=(r["quality"]-prob)**2, mae_usd=abs(amount-r["cost"]))
                   for r, (prob, amount) in zip(held, estimates)]
        summary[name] = {k: macro(details, k) for k in ("brier", "mae_usd", "probability", "predicted_usd")}
        logs.extend(details)
    dest.mkdir(parents=True, exist_ok=False)
    write(dest / "final_info.json", summary)
    table(dest / "predictions.csv", logs)
    print("Unseen fixed-medium continuations (no policy comparison):", summary)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--source", type=Path, required=True)
    ap.add_argument("--out_dir", type=Path, required=True)
    ap.add_argument("--candidate", type=Path)
    args = ap.parse_args()
    run(args.baseline, args.source, args.out_dir, args.candidate)
