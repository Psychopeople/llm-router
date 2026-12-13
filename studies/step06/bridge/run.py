"""Entrypoints for a private Step06 deployment. Worker generation needs an explicit opt-in."""
import argparse
from contextlib import chdir
import json
import os
from pathlib import Path
import sys

from .api import Group, digest, validate
from .session import episode_feedback, write


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def allocation(spec, host):
    groups = [cfg["group"] for cfg in spec["groups"]]
    tasks = [case for case in spec["cases"] if case["host"] == host]
    if not tasks:
        raise ValueError("No tasks for this host")
    for index, case in enumerate(tasks):
        start = index % len(groups)
        yield case, groups[start:] + groups[:start]


def grade_episode(home, group, pin, result, docker):
    from swebench.harness.utils import load_swebench_dataset
    from live.grade import grade
    arm, iid = group.config["group"], pin["issue"]
    folder = home / "runs" / arm / iid
    # Load the official grading data only after the agent has submitted.
    example, = load_swebench_dataset("SWE-bench/SWE-bench_Verified", "test", [iid])
    if example["base_commit"] != pin["base_commit"]:
        raise ValueError("Mismatched evaluation revision")
    work = home / "evaluation"
    work.mkdir(exist_ok=True)
    with chdir(work):
        verdict = grade(home, docker, pin, arm, example)
    score = home / "scores" / arm / (iid + ".json")
    score.parent.mkdir(parents=True, exist_ok=True)
    write(score, verdict)
    print("SCORED", arm, iid, verdict["outcome"], flush=True)
    # An empty prediction has a benchmark loss but no official test report to learn from.
    if not verdict.get("grade_id") or group.config.get("feedback") not in ("both", "episode"):
        return

    def events(name):
        return [json.loads(line) for line in (folder / name).read_text(encoding="utf8").splitlines()]
    trajectory = dict(experiment_id=home.name, session_id=result["session"], group=arm,
                      official=read(folder / (iid + ".traj.json")), requests=events("requests.jsonl"),
                      actions=events("actions.jsonl") if (folder / "actions.jsonl").exists() else [],
                      progress=events("progress.jsonl"))
    episode_feedback(group, folder, iid, trajectory, verdict, result["cost"], result["total_tokens"])


def worker(home, spec, args):
    import httpx
    from holdout.worker import verify
    from .worker import agent, episode, sandbox
    from swebench.harness.run_evaluation import _docker_client
    plan = verify()
    if (plan["bridge"]["spec"] != digest(spec) or plan["public_targets"]
            or set(plan["cases"]) != {c["issue"] for c in spec["cases"]}
            or plan["model"] != "gpt-6-luna" or plan["output_limit"] != 16384
            or plan["limits"]["step_limit"] != 30 or plan["limits"]["cost_limit"] != .1
            or plan["limits"]["wall_time_limit_seconds"] != 1800):
        raise ValueError("Unexpected worker settings")
    tasks = list(allocation(spec, args.host))
    examples = agent.select(plan)
    pins = home / "pins"
    pins.mkdir(exist_ok=True)
    if args.stage == "prepare":
        for case, order in tasks:
            iid = case["issue"]
            path = pins / (iid + ".json")
            with sandbox(examples[iid], case) as (_, actual):
                pin = dict(case, order=order, environment=actual)
                if not path.exists():
                    write(path, pin)
                if read(path) != pin:
                    raise ValueError("Changed pin")
            print("READY", iid, flush=True)
        return

    from live.resume import fresh_connections
    fresh_connections(args.port)
    with httpx.Client(trust_env=False, timeout=15) as client:
        identity = client.get(f"http://127.0.0.1:{args.port}/step06/identity").raise_for_status().json()
        if identity["experiment_hash"] != digest(plan):
            raise ValueError("Wrong gateway")
    groups = {cfg["group"]: Group(cfg) for cfg in spec["groups"]}
    docker = _docker_client()
    try:
        for case, order in tasks:
            iid = case["issue"]
            pin = read(pins / (iid + ".json"))
            if (pin["order"] != order or any(pin[k] != v for k, v in case.items())
                    or examples[iid]["base_commit"] != case["base_commit"]):
                raise ValueError("Changed task or group order")
            for arm in order:
                group = groups[arm]
                result = episode(home, plan, examples[iid], pin, group, args.port)
                grade_episode(home, group, pin, result, docker)
    finally:
        docker.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("gateway", "prepare", "worker"))
    parser.add_argument("--port", type=int, default=23806)
    parser.add_argument("--host")
    parser.add_argument("--allow-paid", action="store_true")
    args = parser.parse_args()
    if args.stage == "worker" and not args.allow_paid:
        parser.error("This command generates paid model requests. For offline checks use check_worker.")
    home = Path.cwd()
    if not (home / "source.txt").is_file() or not (home / "code").is_dir():
        parser.error("Run from a private deployment")
    spec = read(home / "experiment.json")
    if spec["experiment_id"] != home.name:
        raise ValueError("Use the same isolated experiment directory name on all machines")
    for config in spec["groups"]:
        validate(config)
    if (not spec["groups"] or len({c["group"] for c in spec["groups"]}) != len(spec["groups"])
            or len({c.get("configuration_update", True) for c in spec["groups"]}) != 1):
        raise ValueError("Invalid group identities or gateway settings")
    sys.path[:0] = [str(home / "code"), str(home / "studies/step06")]
    if args.stage == "gateway":
        from .gateway import serve
        serve(spec, args.port)
    else:
        if (home / "runtime/datasets").is_dir():
            os.environ.setdefault("HF_DATASETS_CACHE", str(home / "runtime/datasets"))
        os.environ.update(PYTHON_DOTENV_DISABLED="1", HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1",
                          MSWEA_GLOBAL_CONFIG_DIR=str(home / ".mini"), MSWEA_SILENT_STARTUP="1",
                          MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="1", LITELLM_LOCAL_MODEL_COST_MAP="True")
        for k in ("NO_PROXY", "no_proxy"):
            os.environ[k] = "127.0.0.1,localhost," + os.environ.get(k, "")
        if not args.host:
            parser.error("Worker and prepare need --host matching the case allocation")
        if os.environ.get("OPENAI_API_KEY"):
            parser.error("Model credentials belong only on the gateway")
        worker(home, spec, args)


if __name__ == "__main__":
    main()
