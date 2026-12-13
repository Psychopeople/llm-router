"""Isolated holdout driver for the existing Step 06 generation and grading functions."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HOME = Path.cwd()
sys.path[:0] = [str(HOME/"code"), str(HOME)]
from live.design import GROUP, CONFIG, SOURCE
from live.experiment import episode, probe, read, require, save, verify_image
from live.fleet import gateway_ready
from live.grade import grade
from live.resume import fresh_connections, pending


def check_workspace(agent, env, instance):
    # Django and SymPy images may use their native test runners with no pytest installed.
    # Record the original state without installing tools or changing the image.
    command = """python - <<'PY'
import json,os,sys,shutil,importlib.util
info=dict(cwd=os.getcwd(),python=sys.executable,pytest_path=shutil.which("pytest"),pytest=None)
if importlib.util.find_spec("pytest") is not None:
    import pytest
    info["pytest"]=pytest.__version__
print(json.dumps(info))
PY"""
    reply = env.execute({"command": command})
    require(reply["returncode"] == 0, "Python check")
    info = json.loads(reply["output"].strip().splitlines()[-1])
    commit = instance["base_commit"]
    head = agent.docker(env, "git", "rev-parse", "HEAD").stdout.strip()
    require(head == commit or agent.docker(env, "git", "rev-parse", "HEAD^").stdout.strip() == commit, "Base mismatch")
    prefix = "/opt/miniconda3/envs/testbed/bin/"
    require(info["cwd"] == "/testbed" and info["python"] == prefix+"python"
            and info["pytest_path"] in (None, prefix+"pytest") and
            not agent.docker(env, "git", "status", "--porcelain").stdout.strip(), "Unclean checkout or interpreter")
    image = subprocess.check_output(["docker", "inspect", "--format", "{{.Image}}", env.container_id],
                                    text=True, timeout=15).strip()
    return dict(info, head=head, base_commit=commit, image=image)


def verify():
    require(not os.environ.get("OPENAI_API_KEY"), "Worker must have no API key")
    require(sha256((HOME/"source.txt").read_bytes()).hexdigest() == SOURCE, "Changed snapshot")
    subprocess.run(["sha256sum", "--quiet", "-c", "source.txt"], check=True)
    versions = {p: version(p) for p in ["mini-swe-agent", "swebench", "litellm", "datasets"]}
    require(list(versions.values()) == ["2.4.6", "5.0.2", "1.113.2", "5.2.0"], "Dependency drift")
    plan = read(HOME/"manifest.json")
    require(plan["config_sha256"] == CONFIG and plan["run_id"] == HOME.name, "Wrong gateway plan")
    return plan


def identity(c):
    return HOME/"pins"/(c["issue"]+".json")


def prepare(agent, c, instance):
    path = identity(c)
    require(instance["base_commit"] == c["base_commit"], "Dataset drift")
    if not path.exists():
        with agent.workspace(instance, None) as (_, actual):
            item = dict(c, environment=actual)
            verify_image(item)
        path.parent.mkdir(exist_ok=True)
        save(path, item)
    item = read(path)
    require(all(item[k] == v for k, v in c.items()), "Allocation changed")
    verify_image(item)
    return item


def run(cases, args, plan):
    from scripts import calibration_agent as agent
    original = agent.check_environment
    agent.check_environment = lambda env, instance: check_workspace(agent, env, instance)
    instances = agent.select(plan)
    fresh_connections(args.port)
    try:
        pinned = [prepare(agent, c, instances[c["issue"]]) for c in cases]
        if not (HOME/"probe.json").exists():
            c = pinned[0]
            probe(agent, HOME, c, instances[c["issue"]], plan, args.port)
        require(read(HOME/"probe.json")["ok"], "Probe failed")
        if args.stage == "prepare":
            return
        require(gateway_ready(args.port), "Gateway unreachable")
        used = set()
        jobs = []
        for c in pinned:
            iid = c["issue"]
            jobs.append((c, [(a, pending(HOME, a, iid, args.missing, used)) for a in c["order"]]))
        require(used == set(args.missing), "Interruption selection")
        def one(pair):
            c, todo = pair
            for arm, root in todo:
                if root is None:
                    continue
                result = episode(agent, root, c, instances[c["issue"]], plan, args.port, arm)
                require(result["model_calls"] > 1 or result["status"] == "Submitted", "Check first response")
            print("PAIRED", c["issue"], flush=True)
        with ThreadPoolExecutor(args.jobs) as pool:
            list(pool.map(one, jobs))
    finally:
        agent.check_environment = original


def score(cases, args):
    from swebench.harness.run_evaluation import _docker_client
    from swebench.harness.utils import load_swebench_dataset
    ids = [c["issue"] for c in cases]
    data = load_swebench_dataset("SWE-bench/SWE-bench_Verified", "test", ids)
    examples = {d["instance_id"]: d for d in data}
    require(sorted(examples) == sorted(ids), "Wrong test cases")
    (HOME/"evaluation").mkdir(exist_ok=True)
    os.chdir(HOME/"evaluation")
    client = _docker_client()
    roots = [HOME] if not args.repair else sorted((HOME/"recovery").glob("*"))
    todo = [(root, c, a) for c in cases for a in c["order"] for root in roots
            if root == HOME or (root/"runs"/a/c["issue"]/"result.json").is_file()]
    def evaluate(job):
        root, c, arm = job
        iid = c["issue"]
        path = root/"scores"/arm/(iid+".json")
        result = grade(root, client, read(identity(c)), arm, examples[iid])
        path.parent.mkdir(parents=True, exist_ok=True)
        save(path, result)
        print("SCORED", iid, arm, result["outcome"], flush=True)
    errors = []
    with ThreadPoolExecutor(args.jobs) as pool:
        active = {}
        while todo or active:
            waiting = []
            for job in todo:
                root, c, arm = job
                iid = c["issue"]
                if (root/"scores"/arm/(iid+".json")).exists():
                    continue
                src = root/"runs"/arm/iid/"result.json"
                if len(active) < args.jobs and src.is_file() and time.time()-src.stat().st_mtime > 2:
                    active[pool.submit(evaluate, job)] = job
                else:
                    waiting.append(job)
            todo = waiting
            for future in list(active):
                if future.done():
                    _, c, arm = active.pop(future)
                    if future.exception():
                        errors.append((c["issue"], arm, type(future.exception()).__name__, str(future.exception())[:160]))
                        print("CHECK", errors[-1], flush=True)
            if active or todo:
                time.sleep(5)
    client.close()
    require(not errors, str(errors))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["prepare", "run", "score"])
    parser.add_argument("host")
    parser.add_argument("ids", nargs="+", type=int)
    parser.add_argument("--jobs", type=int, default=2, choices=range(1, 5))
    parser.add_argument("--missing", nargs="*", default=[])
    parser.add_argument("--port", type=int, default=22471)
    parser.add_argument("--repair", action="store_true")
    opt = parser.parse_args()
    manifest = verify()
    local = [x for x in read(HOME/"holdout/allocation.json")["cases"] if x["host"] == opt.host]
    require(len(opt.ids) == len(set(opt.ids)) and min(opt.ids) >= 0, "Duplicate or invalid tasks")
    selected = [local[i] for i in opt.ids]
    if opt.stage == "score":
        score(selected, opt)
    else:
        run(selected, opt, manifest)
    print("DONE", opt.stage, flush=True)
