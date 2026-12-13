"""Run against a separate copy of the frozen Step 04 v2 snapshot. Worker has no upstream key."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from live import prompting, review, search
from live.design import ARMS, CONFIG, GROUP, SOURCE, read


def require(check, name):
    if not check:
        raise ValueError(name)


def save(path, value):
    with path.open("x", encoding="utf8") as file:
        json.dump(value, file, ensure_ascii=False)
        file.write("\n")


def check(home):
    require(sha256((home/"source.txt").read_bytes()).hexdigest() == SOURCE, "Unrecognized sources")
    subprocess.run(["sha256sum", "--quiet", "-c", "source.txt"], cwd=home, check=True)
    document = read(HERE/"plan.json")
    require(document["source"] == SOURCE and document["config"] == CONFIG, "Snapshot mismatch")
    require(len(document["cases"]) == 18 and
            all(sorted(c["order"]) == sorted(ARMS) for c in document["cases"]), "Different design")
    return document


def verify_image(case):
    ref = "swebench/sweb.eval.x86_64." + case["issue"].replace("__", "_1776_") + ":latest"
    image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", ref], text=True)
    require(image.strip() == case["environment"]["image"], "Changed image")


def launch(home, design, opt):
    import yaml
    from scripts.run_calibration import plan_for, worker_env
    from scripts.run_swebench_suite import gateway

    run_id = home.name
    plan, cfg = plan_for(run_id, mode="effort", strategies=[GROUP], progress_version="v2",
                         cases={c["issue"]: c["target"] for c in design["cases"]})
    require(plan["config_sha256"] == CONFIG and all(plan[k] == design[k] for k in ("model", "limits", "output_limit"))
            and not plan["public_targets"] and plan["progress_version"] == design["version"], "Configuration drift")
    args = [str(opt.swe_python), "-B", "-u", str(Path(__file__).resolve()), "--out_dir", str(home),
            "--port", str(opt.port), "--workers", str(opt.workers), "--stage", "worker",
            "--start", str(opt.start), "--end", str(opt.end)]
    env = dict(worker_env(home), HF_DATASETS_OFFLINE="1", HF_HUB_OFFLINE="1")
    require("OPENAI_API_KEY" not in env, "Unexpected worker credentials")
    manifest = home/"manifest.json"
    previous = read(manifest) if manifest.exists() else None
    profile = opt.prompt_profile or (prompting.validate(previous) if previous else prompting.DEFAULT)
    plan = prompting.configure(plan, profile)
    if not manifest.exists():
        save(manifest, plan)
    require(read(manifest) == plan, "Changed plan")
    if opt.stage == "probe":
        subprocess.run(args + ["--probe"], cwd=home, env=env, check=True)
        return
    require(read(home/"probe.json")["ok"], "Check the probe first")
    for case in design["cases"][opt.start-1:opt.end]:
        verify_image(case)
        require(not any((home/"runs"/a/case["issue"]).exists() for a in ARMS), "Already attempted")
    batch = f"generation-{opt.start}-{opt.end}"
    require(os.environ.get("OPENAI_API_KEY"), "Gateway credential not loaded")
    require(1 <= opt.workers <= 4, "Unexpected concurrency")
    print("Measure cost and official resolution on 18 tasks with neither, either, or both changes.", flush=True)
    with (home/(batch+".started")).open("x") as marker:
        marker.write(str(time.time()))
    config = home/("."+batch+".yaml")
    with config.open("x") as f:
        yaml.safe_dump(cfg, f)
    try:
        with gateway(SimpleNamespace(manage_gateway=True, port=opt.port), home, config_path=config):
            subprocess.run(args, cwd=home, env=env, check=True)
    finally:
        config.unlink(missing_ok=True)


def probe(agent, home, case, instance, plan, port):
    """Exercise the actual renderer and filesystem without a model call, in a disposable workspace."""
    folder = home/"probe"/case["issue"]
    folder.mkdir(parents=True, exist_ok=True)
    model = agent.make_model(plan, folder, GROUP, port)
    events = []
    with agent.workspace(instance, case["environment"]) as (env, actual):
        tools = search.detect(env.execute)
        require(tools["available"] is not None, "Search check failed")
        model.current = {"calibration_id": "probe"}
        review.attach(model, lambda paths: review.snapshot(agent.docker, env, actual["python"], paths), events.append)
        init = env.execute({"command": "echo example > s6_fixture.py && git add -N -- s6_fixture.py"})
        require(init["returncode"] == 0, "Failed to set up probe")
        act = dict(command="git diff -- s6_fixture.py > patch.txt", tool_call_id="probe")
        message = {"extra": {"actions": [act]}}
        raw = env.execute(act)
        shown, = model.format_observation_messages(message, [raw])
        require(events[-1]["outcome"] == "attached" and "+example" in shown["content"]
                and not shown["extra"]["raw_output"], "Review not fully visible")
        env.execute({"command": "echo changed >> s6_fixture.py"})
        fallback, = model.format_observation_messages(message, [raw])
        require(events[-1]["outcome"] == "fallback" and review.MARKER not in fallback["content"], "Stale preview")
    record = dict(ok=True, issue=case["issue"], tools=tools, events=events)
    print("PROBE", record, flush=True)
    save(home/"probe.json", record)


def episode(agent, home, case, instance, template, port, arm):
    profile = prompting.validate(template)
    iid = case["issue"]
    folder = home/"runs"/arm/iid
    folder.mkdir(parents=True, exist_ok=False)
    plan = dict(template, run_id=home.name + "-" + arm)
    model = agent.make_model(plan, folder, GROUP, port)
    start = time.monotonic()
    print("BEGIN", arm, iid, model.session, flush=True)
    task = plan["task"]
    flags = dict(review=arm in ("both", "review"), tools=arm in ("both", "tools"))
    with agent.workspace(instance, case["environment"]) as (env, actual):
        save(folder/"environment.json", actual)
        model.recorder = agent.observe_workspace(env, actual, model, plan)
        if flags["tools"]:
            capabilities = search.detect(env.execute)
            task = search.instructions(task, capabilities)
            flags.update(probe=capabilities, hint=task != plan["task"])
        if flags["review"]:
            task = review.instructions(task)
            review.attach(model, lambda paths: review.snapshot(agent.docker, env, actual["python"], paths),
                          lambda row: agent.append(folder/"review.jsonl", row))
        if profile != "legacy":
            flags.update(prompt_profile=profile, prompt_sha256=prompting.fingerprint(plan, task))
        save(folder/"options.json", dict(**flags, template=task, session=model.session))
        runner = agent.MeasuredAgent(model, env, system_template=plan["system"] + plan["action"][model.protocol],
                                     instance_template=task, output_path=folder/(iid+".traj.json"), **plan["limits"])
        try:
            info = runner.run(instance["problem_statement"])
        except Exception as exc:
            info = dict(exit_status=type(exc).__name__, submission="")
        save(folder/"agent_tests.json", model.recorder.tests)
        patch = info.get("submission") or ""
        save(folder/"prediction.json", dict(instance_id=iid, model_name_or_path=arm, model_patch=patch))
        record = dict(status=info["exit_status"], session=model.session, model_calls=runner.n_calls,
                      cost=runner.cost, duration_s=round(time.monotonic()-start, 3),
                      patch_sha256=agent.digest(patch), patch_bytes=len(patch.encode()))
        save(folder/"result.json", record)
    print("END", arm, iid, record["status"], runner.n_calls, record["cost"], flush=True)
    return record


def worker(home, design, opt):
    from scripts import calibration_agent as agent

    require(os.environ.get("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT") == "1" and
            not os.environ.get("OPENAI_API_KEY"), "Unexpected worker environment")
    versions = {k: version(k) for k in ("mini-swe-agent", "swebench", "litellm", "datasets")}
    require(versions == {"mini-swe-agent": "2.4.6", "swebench": "5.0.2", "litellm": "1.113.2",
                         "datasets": "5.2.0"}, "Dependencies drifted")
    plan = read(home/"manifest.json")
    profile = prompting.validate(plan)
    if getattr(opt, "prompt_profile", None):
        require(opt.prompt_profile == profile, "Worker prompt differs from manifest")
    instances = agent.select(plan)
    cases = design["cases"]
    if opt.probe:
        case = cases[0]
        return probe(agent, home, case, instances[case["issue"]], plan, opt.port)
    if not (home/"versions.json").exists():
        save(home/"versions.json", versions)
    require(read(home/"versions.json") == versions, "Different worker environment")
    cases = cases[opt.start-1:opt.end]
    from threading import Event
    stop = Event()

    def run_case(case):
        for arm in case["order"]:
            require(not stop.is_set(), "Investigate gateway")
            require(shutil.disk_usage(home).free > 1024**3, "Low disk space")
            value = episode(agent, home, case, instances[case["issue"]], plan, opt.port, arm)
            if not value["model_calls"] or (value["model_calls"] == 1 and value["status"] != "Submitted"):
                stop.set()
                raise RuntimeError("No action on first request, inspect receipts before continuing")
        return case["issue"]

    with ThreadPoolExecutor(opt.workers) as pool:
        pending = [pool.submit(run_case, c) for c in cases]
        for work in as_completed(pending):
            print("PAIRED", work.result(), flush=True)
    (home/f"generation-{opt.start}-{opt.end}.complete").touch(exist_ok=False)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out_dir", type=Path, required=True)
    parser.add_argument("--swe-python", type=Path, default=Path("/root/swe-venv/bin/python"))
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--port", type=int, default=21861)
    parser.add_argument("--stage", choices=("probe", "generate", "worker"), required=True)
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int, default=18)
    parser.add_argument("--probe", action="store_true")
    prompting.add_argument(parser)
    args = parser.parse_args()
    require(1 <= args.start <= args.end <= 18, "Invalid case range")
    folder = args.out_dir.resolve()
    sys.path.insert(0, str(folder/"code"))
    (worker if args.stage == "worker" else launch)(folder, check(folder), args)
