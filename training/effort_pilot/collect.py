"""Launch a single explicitly selected pilot wave. Worker and gateway use separate environments."""
from __future__ import annotations

import argparse
import copy
from functools import partial
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from .prepare import EFFORTS, check, read, rows, sha, write, prefix_sha
from .restore import cohort_at, visit, branch_env

COST_LIMIT = 0.75
MAX_REQUESTS = 600


def session(root, pid, effort):
    return sha(f"{root.name}/{pid}/{effort}".encode())[:32]


def spend_guard(root):
    attempts = [a for f in (root / "results").glob("P*/**/attempts.jsonl") for a in rows(f)]
    check(all(a.get("estimate") is not None and a["estimate"] >= 0 for a in attempts), "Unreconciled request")
    check(len(attempts) < MAX_REQUESTS and sum(a["estimate"] for a in attempts) < COST_LIMIT,
          "Pilot spending threshold reached")
    check(shutil.disk_usage(root).free > 1200*1024**2, "Insufficient disk")


def expected_effort(point, first, step):
    return first if step == point["request"] else "medium"


def run_arm(root, batch, port, pid, point, spec, msgs, instance, env, first, proof, *, guard=spend_guard):
    from scripts.calibration_agent import make_model, MeasuredAgent
    iid = point["instance_id"]
    folder = root / "results" / pid / first
    folder.mkdir(exist_ok=False)
    route = session(root, pid, first)
    model = make_model(spec, folder, first, port)
    model.session = route
    model.step = point["request"]
    env.config.env.update(ROUTER_SESSION=route)
    start_step = model.step
    remaining = point["remaining"]
    limits = spec["limits"]

    class Resume(MeasuredAgent):
        def query(self):
            if not self.n_calls:
                check(self.messages[:2] == msgs[:2], "Prompt reconstruction mismatch")
                self.messages = copy.deepcopy(msgs)
                check(prefix_sha(self.messages) == point["prefix_sha256"], "Wrong seeded prefix")
                self.n_calls = start_step - 1
                self.cost = limits["cost_limit"] - remaining["estimated_usd"]
                self._start_time = time.time() - (limits["wall_time_limit_seconds"] - remaining["seconds"])
            self.model.config.model_name = expected_effort(point, first, self.model.step)
            guard(root)
            return super().query()

    agent = Resume(model, env, system_template=spec["system"] + spec["action"]["native"],
                   instance_template=spec["task"], output_path=folder / "trajectory.json", **limits)
    began = time.monotonic()
    print("BEGIN", pid, first, "from request", start_step, flush=True)
    write(folder / "start.json", dict(pid=pid, first=first, session=route, snapshot=proof["image"],
                                     batch=batch.name, input_digest=point["input_digest"]))
    info = agent.run(instance["problem_statement"])
    calls = rows(folder / "attempts.jsonl")
    check(len(calls) == agent.n_calls - start_step + 1 and calls and calls[0]["step"] == start_step,
          "Mismatched continuation length")
    check(info["exit_status"] in ("Submitted", "LimitsExceeded", "TimeExceeded", "RepeatedFormatError"),
          "Invalid episode end")
    patch = info.get("submission") or ""
    proof_rows = []
    for a in calls:
        key = a["calibration_id"]
        request = read(batch / "wire" / (key + ".request.json"))
        response = read(batch / "wire" / (key + ".response.json"))
        target = expected_effort(point, first, a["step"])
        check(request["session"] == route and request["target"] == target
              and response["status"] == 200 and response["reported_effort"] in (None, target),
              "Outbound or response effort mismatch")
        proof_rows.append(dict(key=key, **request, **response))
    cost = sum(a["estimate"] for a in calls)
    check(abs(agent.cost - (limits["cost_limit"] - remaining["estimated_usd"]) - cost) < 1e-8,
          "Unreconciled cost")
    write(folder / "prediction.json", dict(instance_id=iid, model_patch=patch))
    receipt = dict(pid=pid, effort=first, instance_id=iid, snapshot=proof["image"], input_digest=point["input_digest"],
                   cost=cost, calls=len(calls), retries=sum(a["outcome"] == "format_error" for a in calls),
                   status=info["exit_status"], patch_sha256=sha(patch.encode()), patch_bytes=len(patch.encode()),
                   duration_s=round(time.monotonic()-began, 3), wire=proof_rows, session=route, batch=batch.name)
    write(folder / "result.json", receipt)
    print("DONE", pid, first, receipt["status"], len(calls), round(cost, 8), receipt["patch_sha256"][:9],
          "provider", proof_rows[0]["reported_effort"], flush=True)
    return proof_rows[0]["body_digest"]


def fork(pid, point, spec, msgs, instance, original, image, actual, proof, *, root, batch, port):
    target = root / "results" / pid
    target.mkdir(exist_ok=False)
    write(target / "evidence.json", proof)
    initial = []
    for first in point["order"]:
        with branch_env(original, image, actual, proof["anchor"]) as env:
            initial.append(run_arm(root, batch, port, pid, point, spec, msgs, instance, env, first, proof))
        check(len(set(initial)) == 1, "Other request fields changed across arms")
    write(target / "matched.json", dict(digest=initial[0], order=point["order"], snapshot=proof["image"]))


def launch(args, cohort):
    import fcntl
    import json
    import yaml
    from scripts.run_calibration import plan_for, worker_env
    from scripts import run_swebench_suite as suite
    from .prepare import paths
    root, source, ids = args.root, args.source, args.launch
    check(args.swe and ids and len(ids) == len(set(ids)) and all(i in cohort for i in ids),
          "Missing interpreter or invalid points")
    batch = root / "batches" / args.batch
    with (root / "collect.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check(all(not (root / "results" / pid).exists() for pid in ids), "Existing job, refusing a paid rerun")
        spend_guard(root)
        batch.mkdir(exist_ok=False, parents=True)
        config = None
        for pid in ids:
            _, run = paths(source, cohort[pid])
            old = read(run / "manifest.json")
            frozen, config = plan_for(old["run_id"], mode="effort", strategies=old["groups"], cases=old["cases"])
            check(frozen == old, "Source configuration drift")
        for profile in config["profiles"]:
            profile["use_configuration_update"] = False
        keys = suite.gateway_env(batch)
        check(all(keys.get(p["api_key_env"]) for p in config["profiles"]), "Gateway credentials missing")
        os.environ["PILOT_SESSIONS"] = json.dumps([session(root, pid, e) for pid in ids for e in EFFORTS])
        private = batch / "local.yaml"
        private.write_text(yaml.safe_dump(config), encoding="utf-8")
        write(batch / "launch.json", dict(points=ids, thresholds=[COST_LIMIT, MAX_REQUESTS], port=args.port))
        original_cmd = suite.gateway_cmd

        def gateway_cmd(opts, owner):
            result = original_cmd(opts, owner)
            result[result.index("app.main:app")] = "training.effort_pilot.wire:create"
            return [*result, "--factory"]

        suite.gateway_cmd = gateway_cmd
        args.manage_gateway = True
        try:
            with suite.gateway(args, batch, config_path=private):
                cmd = [str(args.swe), "-u", "-m", "training.effort_pilot.collect", "--root", str(root),
                       "--source", str(source), "--port", str(args.port), "--batch", args.batch, "--worker", *ids]
                subprocess.run(cmd, cwd=suite.ROOT, env=worker_env(batch), check=True)
        finally:
            suite.gateway_cmd = original_cmd
            private.unlink(missing_ok=True)


def main():
    import re
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--swe", type=Path)
    parser.add_argument("--port", type=int, default=39723)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--launch", nargs="+")
    mode.add_argument("--worker", nargs="+", help=argparse.SUPPRESS)
    args = parser.parse_args()
    check(re.fullmatch("[a-z][a-z0-9-]{0,40}", args.batch), "Invalid batch name")
    args.root, args.source = args.root.resolve(), args.source.resolve()
    cohort = cohort_at(args.root)
    if args.launch:
        launch(args, cohort)
    else:
        batch = args.root / "batches" / args.batch
        check(read(batch / "launch.json")["points"] == args.worker, "Different worker selection")
        visit(args.source, cohort, args.worker, batch / "captures",
              partial(fork, root=args.root, batch=batch, port=args.port))


if __name__ == "__main__":
    main()
