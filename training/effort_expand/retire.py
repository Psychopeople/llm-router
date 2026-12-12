"""Remove only an explicitly named, newly pulled evaluation tag after its durable, verified export."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from training.effort_pilot.prepare import check, fingerprint, read, write
from training.effort_pilot.restore import cmd
from .extension import for_job
from .ledger import audit
from .interrupt import sealed
from .preflight import disk, inspect_image, ready
from .score import export


def validate_owned(image, identity, inventory, receipt):
    existing = [line.split() for line in inventory.splitlines() if line.strip()]
    check(existing and all(len(row) == 2 and row[1].startswith("sha256:") for row in existing),
          "Missing or malformed existing image inventory")
    check(image.startswith("swebench/sweb.eval.x86_64.") and image.endswith(":latest")
          and all(row[0].removeprefix("docker.io/") != image and row[1] != identity for row in existing)
          and receipt == dict(name=image, identity=identity),
          "Image is not a new campaign pull")


def retire(root, name):
    check(name in for_job(root,name)["cases"], "Unexpected job name")
    folder = root/"checks"/name
    if (folder/"retired.json").exists():
        print("ALREADY RETIRED", name, flush=True)
        return
    meta = ready(root, name)
    case = meta["case"]
    tag, identity = case["image"], meta["image"]
    validate_owned(tag, identity, (root/"logs/preexisting.txt").read_text(), read(folder/"pull.json"))
    job = root/"jobs"/name
    if (job/"interruption.json").exists():
        data = sealed(job)
        check(data["case"] == case and not (root/"dataset"/case["split"]/(name+".json")).exists(),
              "An interrupted job cannot have a training export")
    else:
        data = read(root/"dataset"/case["split"]/(name+".json"))
        generation = read(job/"generated.json")
        check(audit(job) == generation and data == export(job, read(job/"points.json"), generation)
              and data["digest"] == fingerprint(data["samples"]) and case == generation["case"],
              "Missing verified output")
    check(not cmd("ps", "-aq", "--filter", "ancestor="+identity) and inspect_image(tag) == identity,
          "In-use or changed image")
    before = disk(root)
    # No --force, wildcard deletion or Docker-wide prune.
    cmd("image", "rm", "--no-prune", tag, timeout=180)
    check(inspect_image(tag) is None, "Image not released")
    after = disk(root)
    write(folder/"retired.json", dict(tag=tag, identity=identity, digest=data["digest"],
                                       free_before_mib=before, free_after_mib=after))
    print("RETIRED", name, before, after, flush=True)


if __name__ == "__main__":
    import fcntl
    os.umask(0o077)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--jobs", nargs="+", required=True)
    args = ap.parse_args()
    with (args.root/"grade.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in args.jobs:
            retire(args.root.resolve(), name)
