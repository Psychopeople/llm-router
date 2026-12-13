"""Optional distribution of the remaining task blocks. Only a gateway host needs credentials."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace

if __package__:
    from . import prompting
    from .experiment import check, read, require, save, verify_image, worker
    from .design import GROUP
else:
    from experiment import check, read, require, save, verify_image, worker
    from live import prompting
    from live.design import GROUP


SHARDS = {
    "deepswe": (1, 2, 3, 4, 5, 6),
    "llm-router-1": (7, 9),
    "llm-router-2": (11, 13, 15, 17),
    "llm-router-4": (8, 10, 12, 14, 16, 18),
}


def serve(home, spec, port):
    import yaml
    from scripts.run_calibration import plan_for
    from scripts.run_swebench_suite import gateway

    plan, cfg = plan_for(home.name, mode="effort", strategies=[GROUP], progress_version="v2",
                         cases={c["issue"]: c["target"] for c in spec["cases"]})
    manifest = read(home/"manifest.json")
    require(prompting.configure(plan, prompting.validate(manifest)) == manifest, "Different gateway parameters")
    log = home/"fleet"
    log.mkdir(exist_ok=True)
    settings = log/"settings.yaml"
    with settings.open("x") as dest:
        yaml.safe_dump(cfg, dest)
    try:
        with gateway(SimpleNamespace(manage_gateway=True, port=port), log, config_path=settings):
            print("Serving frozen gateway", flush=True)
            while not (log/"finished").exists():
                time.sleep(3)
    finally:
        settings.unlink(missing_ok=True)


def gateway_ready(port):
    # Allow for the cross-region round trip. This check never starts or retries a generation.
    from urllib.request import build_opener, ProxyHandler
    client = build_opener(ProxyHandler({}))
    with client.open(f"http://127.0.0.1:{port}/health", timeout=15) as response:
        info = json.load(response)
    return info.get("status") == "ok" and isinstance(info.get("profiles"), list)


def work(home, spec, args):
    require(not os.environ.get("OPENAI_API_KEY"), "Unneeded credential")
    indices = SHARDS[args.host]
    assignments = [spec["cases"][i-1] for i in indices]
    manifest = read(home/"manifest.json")
    require(manifest["run_id"] == home.name and manifest["config_sha256"] == spec["config"]
            and manifest["cases"] == {c["issue"]: c["target"] for c in spec["cases"]}, "Manifest mismatch")
    for case in assignments:
        verify_image(case)
    ident = dict(name=args.host, ids=list(indices), cases=[c["issue"] for c in assignments])
    if not (home/"shard.json").exists():
        save(home/"shard.json", ident)
    require(read(home/"shard.json") == ident, "Do not reshuffle jobs")
    if args.stage == "score":
        from grade import run
        run(home, True, allowed=set(ident["cases"]))
        return
    args.start, args.end, args.probe = 1, len(assignments), args.stage == "probe"
    if not args.probe:
        require(read(home/"probe.json")["ok"] and gateway_ready(args.port), "Check renderer and gateway first")
        require(not any((home/"runs"/arm/c["issue"]).exists() for c in assignments for arm in c["order"]),
                "Already started")
        (home/"shard.started").touch(exist_ok=False)
    print(args.stage, args.host, "compare all arms on", ident["cases"], flush=True)
    worker(home, dict(spec, cases=assignments), args)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("stage", choices=("serve", "probe", "run", "score"))
    cli.add_argument("--out_dir", type=Path, default=Path.cwd())
    cli.add_argument("--host", choices=tuple(SHARDS))
    cli.add_argument("--workers", type=int, default=2, choices=(1, 2, 3, 4))
    cli.add_argument("--port", type=int, default=21961)
    options = cli.parse_args()
    folder = options.out_dir.resolve()
    sys.path.insert(0, str(folder/"code"))
    document = check(folder)
    if options.stage == "serve":
        serve(folder, document, options.port)
    else:
        require(options.host is not None, "Choose one shard")
        os.environ.update(HF_DATASETS_OFFLINE="1", HF_HUB_OFFLINE="1", PYTHON_DOTENV_DISABLED="1",
                          MSWEA_SILENT_STARTUP="1", MSWEA_GLOBAL_CONFIG_DIR=str(folder/".mini"),
                          MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="1", LITELLM_LOCAL_MODEL_COST_MAP="True",
                          NO_PROXY="localhost,127.0.0.1", no_proxy="localhost,127.0.0.1")
        work(folder, document, options)
