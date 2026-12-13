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


def pending(home, arm, iid, missing, used):
    # episode() derives its session from the output folder name. A separate directory
    # per verified failed request isolates both its history and its gateway state.
    output = home
    while (directory := output/"runs"/arm/iid).exists():
        if not (directory/"result.json").exists():
            raise ValueError("Pending action, cannot resume")
        key = interrupted(directory, missing)
        if not key:
            return None
        if key in used or len(key) != 32 or any(x not in "0123456789abcdef" for x in key):
            raise ValueError("Invalid interruption ID")
        used.add(key)
        output = home/"recovery"/key
    return output


def fresh_connections(port):
    # A keep-alive socket can expire while a docker tool is running. Close only the
    # worker's localhost connection after each response. Never retry a model call.
    import httpx
    original = httpx.Client.send

    def send(client, request, **kwargs):
        if request.url.host == "127.0.0.1" and request.url.port == port:
            request.headers["Connection"] = "close"
        return original(client, request, **kwargs)

    httpx.Client.send = send


def continue_unstarted(home, port, missing, jobs=1):
    sys.path.insert(0, str(home/"code"))
    from experiment import check, episode, read, require, verify_image
    from fleet import gateway_ready
    from scripts import calibration_agent as agent

    require(not os.environ.get("OPENAI_API_KEY") and gateway_ready(port), "Check the gateway")
    manifest = read(home/"manifest.json")
    instances = agent.select(manifest)
    assigned = read(home/"shard.json")["cases"]
    fresh_connections(port)
    from concurrent.futures import ThreadPoolExecutor
    used = set()
    groups = []
    for case in check(home)["cases"]:
        iid = case["issue"]
        if iid not in assigned:
            continue
        verify_image(case)
        todo = [(arm, pending(home, arm, iid, missing, used)) for arm in case["order"]]
        groups.append((case, [(arm, root) for arm, root in todo if root is not None]))
    require(used == set(missing), "Supplied interruption not matched")

    def one(group):
        case, todo = group
        for arm, output in todo:
            value = episode(agent, output, case, instances[case["issue"]], manifest, port, arm)
            require(value["model_calls"] > 1 or value["status"] == "Submitted", "Check transport")

    with ThreadPoolExecutor(jobs) as pool:
        list(pool.map(one, groups))
    print("Shard accounted for", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--port", type=int, default=21961)
    cli.add_argument("--jobs", type=int, choices=(1, 2, 3, 4), default=1)
    cli.add_argument("--missing", nargs="*", default=[], help="Transport errors confirmed absent from the gateway ledger")
    args = cli.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1", PYTHON_DOTENV_DISABLED="1",
                      MSWEA_SILENT_STARTUP="1", MSWEA_GLOBAL_CONFIG_DIR=str(Path.cwd()/".mini"),
                      MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="1", LITELLM_LOCAL_MODEL_COST_MAP="True",
                      NO_PROXY="localhost,127.0.0.1", no_proxy="localhost,127.0.0.1")
    continue_unstarted(Path.cwd(), args.port, args.missing, args.jobs)
