"""Measure CPU-only decision latency on in-memory pre-action history from new SWE tasks."""
from __future__ import annotations

import argparse
from math import ceil, isfinite
from pathlib import Path
from time import perf_counter_ns

from training.effort_pilot.contrast_runtime import ContrastRouter
from training.effort_pilot.prepare import check, features, fingerprint, read, rows, sha, write
from training.effort_pilot.runtime import Router


def contexts(root):
    result = {}
    for path in sorted((root/"jobs").glob("G*/generated.json")):
        job = path.parent
        gen, points = read(path), read(job/"points.json")
        check(fingerprint(points) == gen["cohort"] and gen["case"]["job"] == job.name, "Wrong frozen episode")
        if not points:
            continue
        history = rows(job/"trunk/progress.jsonl")
        actions = rows(job/"trunk/actions.jsonl")
        logs = {m["calibration_id"]:m for m in rows(job/"batches"/job.name/"routing.jsonl")}
        for pid,p in points.items():
            if p["repeat"] != 1:
                continue
            n = p["request"]-1
            key = history[n-1]["calibration_id"]
            check(key == p["prior_id"] and key == actions[n-1]["calibration_id"], "Wrong previous action")
            sample = (history[:n],actions[:n],logs[key])
            check(features(*sample) == p["features"], "Reconstructed features differ from exported data")
            result[pid] = sample
    return result


def latency(fn, samples, rounds):
    check(samples and rounds >= 1, "Need real states and at least one round")
    for i in range(60):
        fn(*samples[i%len(samples)])
    values = []
    for _ in range(rounds):
        for args in samples:
            start = perf_counter_ns()
            fn(*args)
            values.append((perf_counter_ns()-start)/1e6)
    values.sort()
    return dict(n=len(values), **{f"p{p}_ms":values[ceil(p*len(values)/100)-1] for p in (50,95,99)})


def verified_benchmark(report, checkpoints, samples):
    """Support an offline check without distributing the underlying agent transcripts."""
    ids = sorted({r["point"] for r in samples if r["repeat"] == 1 and r["stage"] != "pilot"})
    rounds = report["rounds"]
    check(report["checkpoints"] == checkpoints and report["clock"] == "perf_counter_ns",
          "Wrong latency model or clock")
    check(ids and report["points"] == ids and report["states"] == len(ids) and type(rounds) is int and rounds > 0,
          "Different timing population")
    check(set(report["timings"]) == {"features","direct","paired"}, "Missing latency measurement")
    for data in report["timings"].values():
        values = [data[k] for k in ("p50_ms","p95_ms","p99_ms")]
        check(data["n"] == rounds*len(ids) and values == sorted(values)
              and all(isfinite(x) and x >= 0 for x in values), "Invalid timing statistics")
    return report


def run(root, directory, rounds):
    states = contexts(root)
    keys = sorted(states)
    batch = [states[k] for k in keys]
    base, overlay = directory/"router.json", directory/"deltas.json"
    models = {"direct":Router(base),"paired":ContrastRouter(base,overlay)}
    info = dict(states=len(keys),points=keys,rounds=rounds, clock="perf_counter_ns",
                checkpoints={f.name:sha(f.read_bytes()) for f in (base,overlay)}, timings={})
    info["timings"]["features"] = latency(features,batch,rounds)
    for name, model in models.items():
        def choose(*args):
            return model.recommend(features(*args))
        info["timings"][name] = latency(choose,batch,rounds)
    return info


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root",type=Path,required=True)
    ap.add_argument("--models",type=Path,required=True)
    ap.add_argument("--rounds",type=int,default=60)
    ap.add_argument("--output",type=Path,required=True)
    args = ap.parse_args()
    report = run(args.root,args.models,args.rounds)
    write(args.output,report)
    print(report["states"],report["timings"])
