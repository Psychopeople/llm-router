"""Fit both frozen pilot estimators to expanded, task-balanced training data. No holdout inputs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import platform
from time import monotonic

import catboost
import numpy as np

from training.effort_pilot import contrast
from training.effort_pilot.contrast_runtime import ContrastRouter
from training.effort_pilot.experiment import timed
from training.effort_pilot.model import Models, SEEDS, options
from training.effort_pilot.portable import pack
from training.effort_pilot.prepare import EFFORTS, check, fingerprint, read, sha, write
from training.effort_pilot.runtime import Router, FEATURES, LEVELS, decide

from .dataset import check_rows, groups, legacy, load_split, weights
from .design import plan_at
from .extension import extension_at
from .metrics import evaluate, repeatability


def fit(rows):
    check(rows and all(r["split"] == "train" for r in rows), "Refuse to train on validation rows")
    triples = list(groups(rows).values())
    main = Models().fit(rows, weights=weights(rows))
    paired = contrast.fit(triples, weights=weights([g["medium"] for g in triples]))
    return main, paired


def predict(model, rows):
    main, paired = model
    gs = groups(rows)
    raw = main.estimates(np.vstack([options(g["medium"]["features"]) for g in gs.values()]))
    result = dict(direct={}, paired={})
    for idx, (pid, g) in enumerate(gs.items()):
        y = raw[idx*3:(idx+1)*3,:]
        change = contrast.predict(paired, g)
        cost = list(map(float, y[:,1]))
        for name, k, values in (("direct","p_solved",list(map(float, y[:,0]))), ("paired","delta_vs_medium",change)):
            result[name][pid] = dict(suggestion=LEVELS[decide(values, cost)], estimates={
                e: {k:float(values[j]), "remaining_usd":cost[j]} for j, e in enumerate(LEVELS)})
    return result


def cross_validation(rows, by):
    forecasts = dict(direct={}, paired={})
    folds = []
    for value in sorted({r[by] for r in rows}):
        train = [r for r in rows if r[by] != value]
        test = [r for r in rows if r[by] == value]
        ids, held = [{r["task"] for r in v} for v in (train,test)]
        check(not ids.intersection(held) and ids and held, "Contaminated fold")
        model = fit(train)
        predictions = predict(model, test)
        for key, records in predictions.items():
            check(not forecasts[key].keys() & records.keys(), "Duplicated CV point")
            forecasts[key].update(records)
        folds.append(dict(group=value, train=sorted(ids), test=sorted(held), test_points=sorted(predictions["direct"])))
    return dict(folds=folds, predictions=forecasts, metrics=evaluate(rows,forecasts))


def compact(file,payload):
    with file.open("x",encoding="utf-8") as f:
        json.dump(payload, f, allow_nan=False, separators=(",",":"), sort_keys=True)


def save(model, folder, digest):
    main, paired = model
    d = folder/"weights"
    main.save(d)
    restored = Models.load(d)
    schema = read(d/"schema.json")
    schema.update(format="effort-pilot-v1", samples_digest=digest, heads=[[pack(q),pack(c)] for q,c in restored.heads])
    base = folder/"router.json"
    compact(base, schema)
    deltas = dict(format="paired-pilot-v1", features=FEATURES, development_only=True,
                  base_sha256=sha(base.read_bytes()), samples_digest=digest,
                  deltas={e:[pack(h) for h in paired[e]] for e in contrast.OTHER})
    compact(folder/"deltas.json", deltas)
    return router_pair(folder)


def router_pair(directory):
    base = directory/"router.json"
    return dict(direct=Router(base), paired=ContrastRouter(base,directory/"deltas.json"))


def compare(reference, routers, rows):
    diff = 0.
    for pid, g in groups(rows).items():
        for name, router in routers.items():
            result = router.recommend(g["medium"]["features"])
            expected = reference[name][pid]
            check(expected["suggestion"] == result["suggestion"], "Wrong exported choice")
            for e in EFFORTS:
                for k,v in expected["estimates"][e].items():
                    diff = max(diff, abs(result["estimates"][e][k]-v))
    check(diff < 1e-10, "Exported weights differ from CatBoost")
    return diff


def refit(folder, rows, manifest):
    folder.mkdir(parents=True, exist_ok=False)
    start = monotonic()
    stats = check_rows(rows)
    digest = fingerprint(rows)
    report = dict(training=stats, samples_digest=digest, plan=manifest, seeds=list(SEEDS),
                  tasks=sorted({r["task"] for r in rows}), repeatability=repeatability(rows),
                  versions=dict(python=platform.python_version(),numpy=np.__version__,catboost=catboost.__version__),
                  development_only=True, continuation="medium", weight="equal_task_then_state_then_repeat")
    for by in ("task","repository"):
        check(len({r[by] for r in rows}) > 1, "At least two groups needed")
        cv = cross_validation(rows, by)
        write(folder/(by+".json"), cv)
        report[by] = cv["metrics"]
        print("CV", by, len(cv["folds"]), "folds", "seconds", round(monotonic()-start,2), flush=True)
    model = fit(rows)
    expected = predict(model,rows)
    write(folder/"refit_checks.json",expected)
    routers = save(model,folder,digest)
    report["max_abs_error"] = compare(expected,routers,rows)
    states = [g["medium"]["features"] for g in groups(rows).values()]
    write(folder/"example_features.json",states[0])
    report["latency"] = {n:timed(router.recommend, states, 25) for n,router in routers.items()}
    report["seconds"] = monotonic()-start
    report["artifacts"] = {name:sha((folder/name).read_bytes()) for name in
                           ("router.json","deltas.json","task.json","repository.json","refit_checks.json")}
    write(folder/"training.json",report)
    print("FROZEN", digest, stats, "max error", report["max_abs_error"],flush=True)
    return report


def train(root, folder, *, primary_only=False):
    new, ledger = load_split(root,"train",primary_only=primary_only)
    pilot = legacy(root)
    check({r["task"] for r in pilot}.isdisjoint(r["task"] for r in new), "Pilot overlap")
    manifest = dict(design=fingerprint(plan_at(root)), jobs=fingerprint(ledger))
    if not primary_only and (root/"dataset/extension.json").exists():
        manifest["extension"] = fingerprint(extension_at(root))
    return refit(folder,pilot+new,manifest)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--out_dir", type=Path, required=True)
    ap.add_argument("--primary-only", action="store_true", help="Fit only the original 32-issue campaign and pilot")
    args = ap.parse_args()
    train(args.root.resolve(),args.out_dir.resolve(),primary_only=args.primary_only)
