"""Sample one prospectively chosen issue. No uploaded commands or outcomes are used to select states."""
from __future__ import annotations

import argparse
import copy
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

from training.effort_pilot.collect import run_arm, session
from training.effort_pilot.prepare import EFFORTS, check, features, fingerprint, prefix_sha, read, rows, sha, write
from training.effort_pilot.restore import branch_env, isolated, snapshot, state
from .design import choose, point_key
from .extension import for_job
from .ledger import earlier, guard, settle
from .preflight import ready
from .probe_env import workspace, after_clone
from .storage import large, minimum


def prefixes(case, stage):
    return [(point_key(case["job"], stage, i+1), i+1, order)
            for i, order in enumerate(case["order"][stage]) if i == 0 or stage == case["repeat"]]


def validate_history(messages, history, actions, calls, meter, route):
    n = len(calls)
    check([m["role"] for m in messages] == ["system", "user"] + ["assistant", "tool"] * n
          and len(history) == len(actions) == n and n > 0, "Malformed trunk prefix")
    proof = []
    for step, (h, a, attempt) in enumerate(zip(history, actions, calls), 1):
        m, tool = messages[step*2:step*2+2]
        key = m["extra"]["calibration_id"]
        rec = meter[key]
        call, = m["tool_calls"]
        command = json.loads(call["function"]["arguments"])["command"]
        check(key == h["calibration_id"] == a["calibration_id"] == attempt["calibration_id"]
              and attempt["step"] == h["step"] == rec["step_index"] == step and attempt["attempt"] == 1
              and rec["session_id"] == h["session"] == attempt["session"] == route
              and rec["target_effort"] == rec["profile"] == "medium" and rec["status_code"] == 200
              and rec["calibration_id"] == key and attempt["outcome"] == "action"
              and sha(command.encode()) == a["command_sha256"] and tool["tool_call_id"] == call["id"]
              and not a["submitted"] and a["workspace"]["version"] == h["version"]
              and tool["extra"]["returncode"] == a["exit_code"] == h["exit_code"],
              "Unbound trunk action")
        proof.append(dict(step=step, exit=a["exit_code"], command_sha256=a["command_sha256"], key=key))
    check(history[-1]["remaining"]["requests"] == 30-n, "Wrong remaining requests")
    return proof


def freeze(job, batch, case, spec, stage, reason, env, actual, msgs, history):
    """Materialize the exact prefix and a private archive. Extract only inside a disposable testbed."""
    dest = job/"captures"/stage
    dest.mkdir(exist_ok=False, parents=True)
    actions, calls = [rows(job/"trunk"/(k+".jsonl")) for k in ("actions", "attempts")]
    meter = {r["calibration_id"]:r for r in rows(batch/"routing.jsonl")}
    steps = validate_history(msgs, history, actions, calls, meter, session(job, "trunk", "medium"))
    last = history[-1]
    data = features(history, actions, meter[last["calibration_id"]])
    anchor = state(env, actual)
    check(anchor["version"] == last["version"] and len(data) == 14, "Snapshot drift")
    digest = fingerprint([msgs, spec, history, actions])
    meta = dict(instance_id=case["iid"], request=len(calls)+1, message_count=len(msgs),
                stage=stage, stratum=reason, prefix_sha256=prefix_sha(msgs), input_digest=digest, v2=None,
                prior_id=last["calibration_id"], remaining=last["remaining"], features=data, version=last["version"])
    write(dest/"prefix.json", msgs)
    write(dest/"env.json", env.config.env)
    limits = dict(min_free_mib=minimum(job,1400), archive_mib=32) if large(case) else {}
    with snapshot(env, anchor, **limits) as (base, archive, size, stream):
        stream.seek(0)
        with (dest/"image.tar").open("xb") as out:
            shutil.copyfileobj(stream, out)
    proof = dict(image=archive, input_digest=digest, anchor=anchor, steps=steps,
                 archive_bytes=size, original_image=base)
    write(dest/"proof.json", proof)
    write(dest/"point.json", meta)
    print("FROZEN", job.name, stage, reason, "request", meta["request"], "bytes", size, flush=True)
    return {pid:dict(meta, repeat=repeat, order=order) for pid, repeat, order in prefixes(case, stage)}


def capture(job, batch, port, case, spec, instance, env, actual, budget):
    from scripts.calibration_agent import MeasuredAgent, make_model, observe_workspace
    target = job/"trunk"
    target.mkdir()
    model = make_model(spec, target, "medium", port)
    model.session = session(job, "trunk", "medium")
    model.recorder = observe_workspace(env, actual, model, spec)
    cohort = {}

    class Trunk(MeasuredAgent):
        def query(self):
            budget(job)
            return super().query()

        def step(self):
            observations = super().step()
            history = rows(target/"progress.jsonl")
            choice = choose(history, bool(cohort), case.get("window",(2,4,7)))
            if choice:
                stage, reason = choice
                cohort.update(freeze(job, batch, case, spec, stage, reason, env, actual,
                                     copy.deepcopy(self.messages), history))
                if stage == "later":
                    self.add_messages({"role": "exit", "content": "Snapshots complete",
                                       "extra": {"exit_status": "Captured", "submission": ""}})
            return observations

    agent = Trunk(model, env, system_template=spec["system"]+spec["action"]["native"],
                  instance_template=spec["task"], output_path=target/"trajectory.json", **spec["limits"])
    info = agent.run(instance["problem_statement"])
    check(info["exit_status"] in ("Submitted", "LimitsExceeded", "TimeExceeded", "RepeatedFormatError", "Captured"),
          "Unexpected trunk end")
    write(target/"end.json", dict(status=info["exit_status"], steps=agent.n_calls))
    write(job/"points.json", cohort)
    return cohort


def validate_capture(job, spec, stage, actual, case, cohort):
    folder = job/"captures"/stage
    msgs, proof, meta = [read(folder/(k+".json")) for k in ("prefix", "proof", "point")]
    n = meta["request"]-1
    history, actions, calls = [rows(job/"trunk"/(k+".jsonl"))[:n] for k in ("progress", "actions", "attempts")]
    meter = {r["calibration_id"]:r for r in rows(job/"batches"/job.name/"routing.jsonl")}
    check(validate_history(msgs, history, actions, calls, meter, session(job, "trunk", "medium")) == proof["steps"]
          and fingerprint([msgs, spec, history, actions]) == proof["input_digest"] == meta["input_digest"]
          and choose(history, stage == "later", case.get("window",(2,4,7))) == (stage, meta["stratum"])
          and meta["features"] == features(history, actions, meter[history[-1]["calibration_id"]])
          and meta["version"] == history[-1]["version"] == proof["anchor"]["version"]
          and meta["prefix_sha256"] == prefix_sha(msgs) and meta["instance_id"] == case["iid"]
          and meta["remaining"] == history[-1]["remaining"] and proof["original_image"] == actual["image"]
          and all(cohort[pid] == dict(meta, repeat=i, order=o) for pid, i, o in prefixes(case, stage)),
          "Captured input binding failed")
    return folder, msgs, proof


def run_points(job, batch, port, case, spec, instance, env, actual, cohort, budget):
    for stage in ("early", "later"):
        if not any(p["stage"] == stage for p in cohort.values()):
            continue
        folder, msgs, proof = validate_capture(job, spec, stage, actual, case, cohort)
        seen = set()
        env.config.env = read(folder/"env.json")
        with (folder/"image.tar").open("rb") as tar:
            check(hashlib.file_digest(tar, "sha256").hexdigest() == proof["image"], "Archive drift")
            image = (actual["image"], proof["image"], proof["archive_bytes"], tar)
            for pid, _, order in prefixes(case, stage):
                point = cohort[pid]
                target = job/"results"/pid
                target.mkdir(parents=True, exist_ok=False)
                evidence = dict(proof, point_id=pid)
                write(target/"evidence.json", evidence)
                for first in order:
                    with branch_env(env, image, actual, proof["anchor"]) as branch:
                        after_clone(branch, actual)
                        seen.add(run_arm(job, batch, port, pid, point, spec, msgs, instance,
                                         branch, first, evidence, guard=budget))
                    check(len(seen) == 1, "Unequal request bodies for identical states")
                write(target/"matched.json", dict(digest=next(iter(seen)), order=order, snapshot=proof["image"]))
                print("MATCHED", pid, "repeat", point["repeat"], flush=True)


def worker(root, name, port):
    from scripts.calibration_agent import select
    job = root/"jobs"/name
    batch = job/"batches"/name
    meta = ready(root, name)
    spec, launch = read(job/"manifest.json"), read(job/"launch.json")
    case = meta["case"]
    check(launch["case"] == case and launch["spec"] == fingerprint(spec) and launch["port"] == port,
          "Unexpected worker arguments")
    iid = case["iid"]
    instance = select(spec)[iid]
    check(sha(instance["problem_statement"].encode()) == meta["issue_digest"], "Issue drift")
    budget = partial(guard,previous=launch["prior"],serial_large=large(case))
    with workspace(root, instance, meta["environment"], meta["image"]) as (env, actual):
        isolated(env, actual["image"])
        points = capture(job, batch, port, case, spec, instance, env, actual, budget)
        run_points(job, batch, port, case, spec, instance, env, actual, points, budget)


def launch(args, name):
    import fcntl
    import yaml
    from scripts import run_swebench_suite as suite
    from scripts.run_calibration import plan_for, worker_env
    root = args.root
    plan = for_job(root,name)
    check(name in plan["cases"] and args.swe and args.swe.is_file(), "Unknown case or missing interpreter")
    with (root/"collect.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        meta = ready(root, name)
        case = meta["case"]
        job = root/"jobs"/name
        check(not job.exists(), "Job already exists. Refusing a paid rerun")
        (root/"jobs").mkdir(exist_ok=True)
        prior = earlier(root, job, case)
        guard(job,prior,serial_large=large(case))
        if large(case):
            check(shutil.disk_usage(root).free >= minimum(root,1600,launch=True)*2**20,
                  "Insufficient staging headroom")
        spec, config = plan_for("expand-"+name.lower(), mode="effort", strategies=list(EFFORTS),
                                cases={case["iid"]:meta["public_file"]})
        check(spec["model"] == plan["model"] and spec["limits"]["step_limit"] == plan["limit_per_task"]
              and spec["limits"]["cost_limit"] == .10, "Different task protocol")
        for profile in config["profiles"]:
            profile["use_configuration_update"] = False
        batch = job/"batches"/name
        keys = suite.gateway_env(batch)
        check(all(keys.get(p["api_key_env"]) for p in config["profiles"]), "No gateway credentials")
        sessions = [session(job, pid, e) for stage in ("early", "later")
                    for pid, _, _ in prefixes(case, stage) for e in EFFORTS]
        os.environ["PILOT_SESSIONS"] = json.dumps([session(job, "trunk", "medium"), *sessions])
        batch.mkdir(parents=True, exist_ok=False)
        write(job/"launch.json", dict(case=case, prior=prior, spec=fingerprint(spec),
                                       plan=fingerprint(plan), port=args.port))
        write(job/"manifest.json", spec)
        private = batch/"local.yaml"
        private.write_text(yaml.safe_dump(config), encoding="utf-8")
        original = suite.gateway_cmd

        def command(opts, owner):
            cmd = original(opts, owner)
            cmd[cmd.index("app.main:app")] = "training.effort_pilot.wire:create"
            return [*cmd, "--factory"]

        suite.gateway_cmd = command
        args.manage_gateway = True
        try:
            with suite.gateway(args, batch, config_path=private):
                cmd = [str(args.swe), "-u", "-m", "training.effort_expand.live", "--root", str(root),
                       "--port", str(args.port), "--worker", name]
                subprocess.run(cmd, cwd=suite.ROOT, env=worker_env(batch), check=True)
        finally:
            private.unlink(missing_ok=True)
            suite.gateway_cmd = original
        settle(job)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=39733)
    parser.add_argument("--swe", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--launch")
    mode.add_argument("--worker", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.root = args.root.resolve()
    if args.launch:
        launch(args, args.launch)
    else:
        check(args.worker in for_job(args.root,args.worker)["cases"], "Unknown worker")
        worker(args.root, args.worker, args.port)
