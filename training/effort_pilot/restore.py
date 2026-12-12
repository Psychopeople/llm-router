"""Offline restoration. Never execute unaudited history or logged shell commands on the host."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

from .prepare import check, fingerprint, paths, read, read_prefix, sha, write

# The digest locks every command of the reviewed, network-isolated six-task pilot.
COHORT_SHA = "228a531c11c52b90569ee9eed8896f2a30feaa5f42f5011db14d3030d27636b5"
TEST_KEYS = ("exit_code", "executed", "outcomes", "collection_errors", "selected", "deselected",
             "version_start", "version_end", "failure_ids", "cwd", "python", "selection_version")


def cohort_at(root):
    data = read(root / "dataset/frozen.json")
    check(fingerprint(data) == COHORT_SHA, "Unverified cohort or changed commands")
    return data


def cmd(*args, timeout=60):
    return subprocess.run(["docker", *args], check=True, timeout=timeout, text=True,
                          capture_output=True).stdout.strip()


def isolated(env, image):
    config = json.loads(cmd("inspect", "--format", "{{json .}}", env.container_id))
    check(config["Image"] == image and not config["Mounts"] and not config["HostConfig"]["Privileged"]
          and config["HostConfig"]["NetworkMode"] == "none" and not env.config.forward_env,
          "Wrong image, mount or network settings")


def state(env, actual):
    from scripts.calibration_agent import docker
    root = env.config.env["ROUTER_TEST_LOG"].rsplit("/", 1)[0]
    result = docker(env, actual["python"], "-I", root + "/workspace_evidence.py", actual["cwd"],
                    root + "/events", "0")
    work = json.loads(result.stdout)["workspace"]
    patch = docker(env, "sh", "-c", 'if test -f patch.txt; then sha256sum patch.txt; fi').stdout
    return dict(version=work["version"], head=work["head"], paths=work["paths"],
                exported_patch=patch.split()[0] if patch else None)


@contextmanager
def snapshot(env, anchor, *, min_free_mib=1400, archive_mib=500):
    """Archive every changed project file, exported patch, test caches and temp files.

    The task images and checkout must be immutable outside these paths. Prefixes in this
    frozen pilot do not install packages or delete tracked files. Never unpack on the host.
    """
    import tempfile
    import hashlib
    check(min_free_mib >= 1152 and 0 < archive_mib <= 500
          and shutil.disk_usage(".").free >= min_free_mib * 1024**2, "Insufficient free disk")
    base = cmd("inspect", "--format", "{{.Image}}", env.container_id)
    isolated(env, base)
    changed = anchor["paths"]
    check(all(re.fullmatch(r"[a-zA-Z0-9_./-]+", name) and ".." not in Path(name).parts
              and not name.startswith("/") for name in changed), "Invalid workspace path")
    names = ["tmp", "testbed/.git/index", *("testbed/" + name for name in changed)]
    if anchor["exported_patch"]:
        names.append("testbed/patch.txt")
    for rel in ("testbed/.pytest_cache", "testbed/.cache"):
        if cmd("exec", env.container_id, "sh", "-c", 'test ! -d "$1" || echo yes', "sh", "/" + rel):
            names.append(rel)
    # No interactive shell actions between snapshot creation and cloning.
    with tempfile.TemporaryFile() as data:
        args = ["tar", "-C", "/", "-cpf", "-", "--", *names]
        if archive_mib < 500:
            # Bound stdout in the isolated container, before writing any oversized file on the host.
            args = ["bash","-o","pipefail","-c", 'size=$1; shift; "$@" | head -c "$size"',
                    "bounded-tar", str(archive_mib*2**20), *args]
        subprocess.run(["docker", "exec", env.container_id, *args], stdout=data,
                       stderr=subprocess.PIPE, check=True, timeout=150)
        size = data.tell()
        check(1024 <= size < archive_mib * 1024**2, "Unexpected archive size")
        data.seek(0)
        digest = hashlib.file_digest(data, "sha256").hexdigest()
        yield base, digest, size, data


@contextmanager
def branch_env(original, image, actual, anchor):
    base, digest, size, data = image
    opts = original.config.model_dump()
    opts.update(image=original.config.image, run_args=["--rm", "--pull=never", "--network=none", "--memory=2200m",
                                                     "--pids-limit=512", "--cpu-shares=256"])
    env = type(original)(**opts)
    try:
        isolated(env, base)
        # Extract and byte-compare only in an independent, networkless, unmounted testbed.
        for flag in ("-xpf", "-df"):
            data.seek(0)
            subprocess.run(["docker", "exec", "-i", env.container_id, "tar", "-C", "/", flag, "-"],
                           stdin=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180, check=True)
        check(state(env, actual) == anchor, "Cloned state mismatch")
        yield env
    finally:
        cmd("stop", "-t", "2", env.container_id)
        env.container_id = None


def tests_equal(a, b):
    return len(a) == len(b) and all(all(x.get(k) == y.get(k) for k in TEST_KEYS) for x, y in zip(a, b))


def visit(source, cohort, pids, captures, callback):
    """Rebuild once per task in chronological order, keeping one ephemeral snapshot at a time."""
    from scripts.calibration_agent import workspace, select, observe_workspace
    check(fingerprint(cohort) == COHORT_SHA and len(pids) == len(set(pids)), "Unknown plan")
    cases = {}
    for pid in pids:
        cases.setdefault(cohort[pid]["instance_id"], []).append(pid)
    instances = select({"cases": cases})
    for iid, ids in cases.items():
        ids.sort(key=lambda k: cohort[k]["request"])
        point = cohort[ids[-1]]
        file, _ = paths(source, point)
        d = file.parent
        prefix, plan, history, actions, _ = read_prefix(source, point)
        check(fingerprint([prefix, plan, history, actions]) == point["input_digest"], "Source changed")
        expected = read(d / "environment.json")
        records = read(d / "agent_tests.json")
        folder = captures / iid
        folder.mkdir(parents=True, exist_ok=False)
        model = SimpleNamespace(directory=folder, session=uuid4().hex)
        print("RESTORING", iid, ids, flush=True)
        with workspace(instances[iid], expected) as (env, actual):
            isolated(env, expected["image"])
            probe = observe_workspace(env, actual, model, plan)
            check(read(folder / "initial_workspace.json")["workspace"] ==
                  read(d / "initial_workspace.json")["workspace"], "Wrong base revision")
            cursor = probe.cursor
            seen = []
            pivots = {cohort[key]["request"] - 1: key for key in ids}
            for step, (h, a) in enumerate(zip(history, actions), 1):
                previous, tool = prefix[step*2:step*2+2]
                text = json.loads(previous["tool_calls"][0]["function"]["arguments"])["command"]
                env.config.env.update(ROUTER_STEP=str(step), ROUTER_ATTEMPT_ID=h["calibration_id"],
                                      ROUTER_ATTEMPT="1")
                result = env.execute({"command": text}, timeout=180)
                check(result["returncode"] == a["exit_code"] and not result.get("exception_info"),
                      f"Historical return code mismatch at {iid} step {step}, got {result['returncode']}")
                start, end = a["test_slice"]
                same_text = result["output"] == tool["extra"]["raw_output"]
                if step in pivots or start != end or h["changed"]:
                    capture = probe.capture(cursor)
                    cursor = capture["cursor"]
                    check(capture["workspace"] == a["workspace"], f"Changed workspace at {iid} step {step}")
                    check(tests_equal(capture["sessions"], records[start:end]),
                          f"Public test record mismatch at {iid} step {step}")
                seen.append(dict(step=step, exit=a["exit_code"], raw_output_match=same_text,
                                 tests=end-start, command_sha256=sha(text.encode())))
                if step not in pivots:
                    continue
                pid = pivots[step]
                p = cohort[pid]
                msgs, spec, hist, acts, _ = read_prefix(source, p)
                check(fingerprint([msgs, spec, hist, acts]) == p["input_digest"]
                      and msgs == prefix[:p["message_count"]], "Inconsistent nested history")
                anchor = state(env, actual)
                check(anchor["version"] == p["version"], "Fork version mismatch")
                with snapshot(env, anchor) as image:
                    proof = dict(point_id=pid, input_digest=p["input_digest"], image=image[1], archive_bytes=image[2], anchor=anchor,
                                 steps=seen.copy(), original_image=actual["image"])
                    write(folder / (pid + ".json"), proof)
                    callback(pid, p, spec, msgs, instances[iid], env, image, actual, proof)
                    print("VERIFIED", pid, "steps", step, "tests", sum(r["tests"] for r in seen),
                          "output_variants", [r["step"] for r in seen if not r["raw_output_match"]], flush=True)


def dry_check(pid, p, spec, msgs, instance, env, image, actual, proof):
    with branch_env(env, image, actual, proof["anchor"]) as copy:
        check(copy.container_id != env.container_id, "Workspace not independent")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--check", nargs="+", required=True)
    args = parser.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1")
    visit(args.source, cohort_at(args.root), args.check, args.root / "checks" / uuid4().hex, dry_check)
