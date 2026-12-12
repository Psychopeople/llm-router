"""Official grading and deidentified exports. Run separately from the generation loop."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from training.effort_pilot.export import assemble_points
from training.effort_pilot.grade import grade_points
from training.effort_pilot.prepare import check, fingerprint, read, write
from .extension import for_job
from .ledger import audit
from .live import validate_capture
from .preflight import ready
from .review import nested_pytest
from .storage import large, minimum


def export(job, cohort, generation):
    rows = assemble_points(job, cohort, cohort.keys())
    check(fingerprint([{k:v for k, v in s.items() if k not in ("grade", "resolved")} for s in rows])
          == generation["audited"], "Generation changed during grading")
    case = generation["case"]
    for row in rows:
        point = cohort[row["point"]]
        row.update(stage=point["stage"], repeat=point["repeat"], split=case["split"], serial=case["serial"],
                   episode=job.name, prefix=point["prefix_sha256"], input_digest=point["input_digest"])
    return dict(job=job.name, generation=generation, samples=rows, digest=fingerprint(rows))


def score(root, name):
    check(name in for_job(root,name)["cases"], "Unknown job")
    job = root/"jobs"/name
    generation = read(job/"generated.json")
    check(generation == audit(job), "Incomplete or changed generation")
    meta = ready(root, name)
    check(generation["case"] == meta["case"], "Case identity changed")
    cohort = read(job/"points.json")
    spec = read(job/"manifest.json")
    for stage in {p["stage"] for p in cohort.values()}:
        validate_capture(job, spec, stage, meta["environment"], meta["case"], cohort)
    directory = root/"dataset"/meta["case"]["split"]
    directory.mkdir(exist_ok=True)
    out = directory/(name+".json")
    if out.exists():
        check(read(out) == export(job, cohort, generation), "Export drift")
        return
    required = minimum(job,1350) if large(meta["case"]) else 1350
    grade_points(job, cohort, list(cohort), review_ambiguous=nested_pytest, min_free_mib=required)
    payload = export(job, cohort, generation)
    write(out, payload)
    print("EXPORTED", name, "arms", len(payload["samples"]), "distinct patches",
          len({r["patch_sha256"] for r in payload["samples"]}), "sha", payload["digest"][:12], flush=True)


if __name__ == "__main__":
    import fcntl
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--jobs", nargs="+", required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    with (root/"grade.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in args.jobs:
            score(root, name)
