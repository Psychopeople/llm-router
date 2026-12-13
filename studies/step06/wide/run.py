"""Deploy in a separate directory with the unchanged native executor and holdout scorer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys

HOME = Path.cwd()
sys.path[:0] = [str(HOME / "code"), str(HOME)]
from native import run as baseline
from live.design import read
from live.experiment import require


def main(args):
    cases = read(HOME / "wide/cases.json")
    # The earlier entry point and its offline score checker read this deployment-local copy.
    require(cases == read(HOME / "pilot/cases.json"), "Deployment allocation mismatch")
    baseline.PORT = 23677
    if args.stage == "pin":
        from holdout.worker import verify, prepare, check_workspace
        from scripts import calibration_agent as agent
        plan = verify()
        require(set(plan["cases"]) == {c["issue"] for c in cases}, "Wrong plan")
        agent.check_environment = lambda env, instance: check_workspace(agent, env, instance)
        instances = agent.select(plan)
        assigned = [c for c in cases if c["host"] == args.host]
        require(assigned, "Unknown worker")

        def pin(c):
            item = prepare(agent, c, instances[c["issue"]])
            require(item["environment"]["image"] == c["image"], "Image changed since allocation")
            print("PINNED", c["issue"], flush=True)

        with ThreadPoolExecutor(args.jobs) as pool:
            list(pool.map(pin, assigned))
        return
    return baseline.main(args)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["gateway", "pin", "prepare", "run", "score"])
    parser.add_argument("--host")
    parser.add_argument("--jobs", type=int, default=2, choices=(1, 2))
    parser.set_defaults(repair=False)
    main(parser.parse_args())
