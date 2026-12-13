"""Isolated Step 06 paired prompt pilot. Run from a fresh deployment beside code, live and holdout."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import sys

HOME = Path.cwd()
sys.path[:0] = [str(HOME/"code"), str(HOME)]
from live import prompting
from live.design import CONFIG, GROUP, read
from live.experiment import episode, require, save
from live.fleet import gateway_ready, serve

PORT = 22973
PROFILES = {"P2": "official", "P3": "official-devskills", "P4": "official-openai"}


def gateway(cases):
    from scripts.run_calibration import plan_for
    spec = [dict(c, target="unused.py") for c in cases]
    plan, _ = plan_for(HOME.name, mode="effort", strategies=[GROUP], progress_version="v2",
                       cases={c["issue"]: c["target"] for c in spec})
    require(plan["config_sha256"] == CONFIG and not plan["public_targets"], "Configuration drift")
    require(prompting.validate(plan) == "legacy", "Expected frozen calibration inputs")
    if not (HOME/"manifest.json").exists():
        save(HOME/"manifest.json", plan)
    serve(HOME, dict(cases=spec), PORT)


def worker(args, cases):
    from holdout.worker import check_workspace, prepare, score, verify
    from live.resume import fresh_connections

    manifest = verify()
    require(set(manifest["cases"]) == {c["issue"] for c in cases}, "Wrong cases")
    cases = [c for c in cases if c["host"] == args.host]
    if args.only:
        cases = [c for c in cases if c["issue"] in args.only]
        require(len(cases) == len(args.only), "Unknown or duplicate task")
    require(cases, "No assigned cases")
    if args.stage == "score":
        return score(cases, args)
    from scripts import calibration_agent as agent
    agent.check_environment = lambda env, instance: check_workspace(agent, env, instance)
    instances = agent.select(manifest)
    plans = {arm: prompting.configure(manifest, profile) for arm, profile in PROFILES.items()}
    for arm, plan in plans.items():
        path = HOME / (arm + ".json")
        if not path.exists():
            save(path, plan)
        require(read(path) == plan, "Changed prompt")
    pinned = [prepare(agent, c, instances[c["issue"]]) for c in cases]
    if args.stage == "prepare":
        return
    require(gateway_ready(PORT), "Gateway not ready")
    fresh_connections(PORT)

    def run_case(case):
        iid = case["issue"]
        for arm in case["order"]:
            path = HOME/"runs"/arm/iid
            if (path/"result.json").exists():
                require(read(path/"result.json")["model_calls"] > 0, "Review previous failure")
                continue
            result = episode(agent, HOME, case, instances[iid], plans[arm], PORT, arm)
            require(result["model_calls"] > 1 or result["status"] == "Submitted", "Check first action")

    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(run_case, pinned))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("gateway", "prepare", "run", "score"))
    parser.add_argument("--host")
    parser.add_argument("--only", nargs="+", help="Subset of the host's cases, preserving all three arms")
    parser.add_argument("--jobs", type=int, choices=(1, 2, 3), default=2)
    parser.set_defaults(repair=False)
    args = parser.parse_args()
    cases = read(HOME/"pilot/cases.json")
    require(len({c["issue"] for c in cases}) == len(cases) == 5 and
            all(sorted(c["order"]) == sorted(PROFILES) for c in cases), "Bad design")
    if args.stage == "gateway":
        gateway(cases)
    else:
        worker(args, cases)
    print("DONE", args.stage, flush=True)
