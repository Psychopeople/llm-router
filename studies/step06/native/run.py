"""Five paired tasks. The frozen pilot driver supplies the separate gateway and scoring entry points."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys

HOME = Path.cwd()
sys.path[:0] = [str(HOME / "code"), str(HOME)]
from live.design import read
from live.experiment import require, verify_image
from pilot import run as pilot

PORT = 23569


def main(args):
    cases = read(HOME / "pilot/cases.json")
    if args.stage == "gateway":
        from native.gateway import prepare
        prepare(HOME)
        pilot.PORT = PORT
        return pilot.gateway(cases)
    from holdout.worker import verify, score, identity
    plan = verify()
    require(set(plan["cases"]) == {c["issue"] for c in cases} and not plan["public_targets"], "Wrong plan")
    cases = [c for c in cases if c["host"] == args.host]
    require(cases, "Unknown worker")
    if args.stage == "score":
        return score(cases, args)

    from native.executor import agent, episode, workspace, official, settings, model_for
    from live.resume import fresh_connections
    from live.fleet import gateway_ready
    fresh_connections(PORT)
    instances = agent.select(plan)
    require(gateway_ready(PORT), "Gateway unavailable")

    def one(case):
        iid = case["issue"]
        pin = read(identity(case))
        require(all(pin[k] == v for k, v in case.items()) and
                instances[iid]["base_commit"] == case["base_commit"], "Wrong issue")
        verify_image(pin)
        if args.stage == "prepare":
            model = model_for(plan, HOME / iid, PORT)
            assert model.config.model_kwargs["parallel_tool_calls"]
            assert "tool_choice" not in model.config.model_kwargs
            assert settings(plan, "P2")["system_template"] == official()["agent"]["system_template"]
            with workspace(instances[iid], pin):
                print("READY", iid, flush=True)
            return
        for arm in case["order"]:
            dst = HOME / "runs" / arm / iid
            if (dst / "result.json").is_file():
                require(read(dst / "result.json")["model_calls"] > 0, "Unexpected empty run")
                continue
            result = episode(HOME, plan, instances[iid], pin, arm, PORT)
            require(result["status"] in ("Submitted", "LimitsExceeded", "TimeExceeded",
                                         "RepeatedFormatError"), "Inspect episode before continuing")

    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(one, cases))


if __name__ == "__main__":
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument("stage", choices=["gateway", "prepare", "run", "score"])
    p.add_argument("--host")
    p.add_argument("--jobs", type=int, default=2, choices=(1, 2))
    p.set_defaults(repair=False)
    main(p.parse_args())
