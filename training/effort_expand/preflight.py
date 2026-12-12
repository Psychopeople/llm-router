"""Pull and test only public, preselected images. Never send model calls or read official outcomes."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess

from training.effort_pilot.prepare import check, read, write, sha
from training.effort_pilot.restore import isolated
from .design import assignment
from .extension import for_job
from .probe_env import workspace
from .storage import exclusive, large, minimum


def disk(root):
    return shutil.disk_usage(root).free//2**20


def inspect_image(image):
    info = subprocess.run(["docker", "image", "inspect", image, "--format", "{{.Id}}"],
                          capture_output=True, text=True, timeout=40)
    return info.stdout.strip() if info.returncode == 0 else None


def ensure_image(root, case, pull):
    exclusive(root,case)
    name = case["image"]
    previous = inspect_image(name)
    if not previous:
        check(pull and disk(root) >= (9340 if large(case) else 3550), "No image or insufficient capacity")
        print("PULL", case["job"], name, "free", disk(root), flush=True)
        proc = subprocess.run(["docker", "pull", "--quiet", name], text=True, capture_output=True, timeout=3600)
        if proc.returncode != 0:
            raise RuntimeError("Image pull failed: " + proc.stderr.strip()[-230:])
    identity = inspect_image(name)
    check(identity, "No image after pull")
    if previous is None:
        # A successful pull is durable even when a large image leaves too little room to run tests.
        receipt = root/"checks"/case["job"]/"pull.json"
        write(receipt, dict(name=name, identity=identity))
    required = minimum(root,1600,launch=True) if large(case) else 1600
    check(disk(root) >= required, "Insufficient disk margin after pull")
    return identity


def preflight(root, case, pull):
    from scripts.calibration_agent import select, docker, test_sessions, get_swebench_docker_image_name
    folder = root / "checks" / case["job"]
    folder.mkdir(exist_ok=True, parents=True)
    check({p.name for p in folder.iterdir()} <= {"pull.json"}, "Preserve and review the previous preflight first")
    image = ensure_image(root, case, pull)
    if (folder/"pull.json").exists():
        check(read(folder/"pull.json") == dict(name=case["image"], identity=image), "Different downloaded image")
    iid = case["iid"]
    instance = select(dict(cases=[iid]))[iid]
    check(get_swebench_docker_image_name(instance).removeprefix("docker.io/") == case["image"], "Wrong runner image")
    with workspace(root, instance, None, image) as (env, actual):
        isolated(env, image)
        for f in case["public_files"]:
            if docker(env, "git", "ls-files", "--", f).stdout.strip() == f:
                break
        else:
            raise ValueError("No suitable tracked public test file")
        env.config.env.update(ROUTER_STEP="preflight")
        result = env.execute({"command": "python -m pytest -q "+f}, timeout=240)
        tests = test_sessions(env)
        (folder/"public.log").write_text(result["output"], encoding="utf-8")
        check(len(tests) == 1 and tests[0]["executed"] > 0 and not tests[0].get("collection_errors")
              and tests[0]["exit_code"] == result["returncode"] in (0, 1), "Cannot observe public test run")
        meta = dict(case=case, image=image, environment=actual, public_file=f, executed=tests[0]["executed"],
                    public_status=result["returncode"], issue_digest=sha(instance["problem_statement"].encode()))
        write(folder/"ready.json", meta)
        print("READY", case["job"], iid, meta["executed"], "rc", meta["public_status"], disk(root), flush=True)


def ready(root, name):
    case = read(root/"checks"/name/"ready.json")
    plan = for_job(root,name)
    check(case["case"] == assignment(plan["cases"][name], case["case"]["slot"]), "Slot or assignment drift")
    exclusive(root,case["case"])
    check(case["image"] == inspect_image(case["case"]["image"]) == case["environment"]["image"], "Pinned image missing")
    return case


def main():
    os.umask(0o077)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--cases", nargs="+", required=True)
    ap.add_argument("--pull", action="store_true")
    args = ap.parse_args()
    for pair in args.cases:
        key, _, replacement = pair.partition("/")
        row = for_job(args.root,key)["cases"][key]
        slot = int(replacement or row["position"])
        c = assignment(row, slot)
        receipt = args.root / "checks" / key / "ready.json"
        if receipt.exists():
            check(c == ready(args.root, key)["case"], "Conflicting slot")
            continue
        preflight(args.root, c, args.pull)


if __name__ == "__main__":
    main()
