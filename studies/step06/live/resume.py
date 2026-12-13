"""Continue pending work or start a separate sensitivity run after a verified connection interruption."""
import argparse
import json
import os
from pathlib import Path
import sys


def interrupted(folder, missing):
    attempts = [json.loads(x) for x in (folder/"attempts.jsonl").read_text().splitlines()]
    row = attempts[-1]
    if row["calibration_id"] not in missing:
        return None
    exit_message = json.loads((folder/(folder.name+".traj.json")).read_text())["messages"][-1]
    if (row["outcome"] != "error" or row.get("usage") or row.get("estimate") is not None
            or row.get("error_class") != "InternalServerError" or "RemoteProtocolError" not in str(exit_message)
            or json.loads((folder/"prediction.json").read_text())["model_patch"]):
        raise ValueError("Not an unmetered transport error")
    return row["calibration_id"]


def continue_unstarted(home, port, missing):
    sys.path.insert(0, str(home/"code"))
    from experiment import check, episode, read, require, verify_image
    from fleet import gateway_ready
    from scripts import calibration_agent as agent

    require(not os.environ.get("OPENAI_API_KEY") and gateway_ready(port), "Check the gateway")
    manifest = read(home/"manifest.json")
    instances = agent.select(manifest)
    assigned = read(home/"shard.json")["cases"]
    used = set()
    for case in check(home)["cases"]:
        iid = case["issue"]
        if iid not in assigned:
            continue
        verify_image(case)
        for arm in case["order"]:
            directory = home/"runs"/arm/iid
            output = home
            if directory.exists():
                require((directory/"result.json").exists(), "Pending action, cannot resume")
                key = interrupted(directory, missing)
                if not key:
                    continue
                used.add(key)
                output = home/"recovery"/key
                if (output/"runs"/arm/iid/"result.json").exists():
                    continue
            # A scored supplement is separate from the first attempt and has independent routing state.
            plan = manifest
            if output != home and (directory/"actions.jsonl").exists():
                plan = dict(manifest, run_id=manifest["run_id"]+"-supplement")
            value = episode(agent, output, case, instances[iid], plan, port, arm)
            require(value["model_calls"] > 1 or value["status"] == "Submitted", "Check transport")
    require(used == set(missing), "Supplied interruption not matched")
    print("Shard accounted for", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=21961)
    cli.add_argument("--missing", nargs="*", default=[], help="Transport errors confirmed absent from the gateway ledger")
    args = cli.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1", PYTHON_DOTENV_DISABLED="1",
                      MSWEA_SILENT_STARTUP="1", MSWEA_GLOBAL_CONFIG_DIR=str(Path.cwd()/".mini"),
                      MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="1", LITELLM_LOCAL_MODEL_COST_MAP="True",
                      NO_PROXY="localhost,127.0.0.1", no_proxy="localhost,127.0.0.1")
    continue_unstarted(Path.cwd(), args.port, args.missing)
