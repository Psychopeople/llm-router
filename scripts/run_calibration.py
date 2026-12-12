"""Run a bounded, fixed-profile text vs tool comparison in the existing SWE-bench setup."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.config import load_config
from app.schemas import ModelProfile
from scripts import run_swebench_suite as suite


def options(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--stage", choices=("prepare", "generate", "verify", "eval", "report", "all"),
                        required=True, help="Only generate and all send real model requests")
    parser.add_argument("--swe-venv", type=Path, default=Path("~/swe-venv"))
    parser.add_argument("--output-root", type=Path, default=Path("experiments"))
    parser.add_argument("--port", type=int, default=18247)
    parser.add_argument("--dry-run", action="store_true")
    parser.set_defaults(manage_gateway=True, workers=1, subset="verified", split="test")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,70}", args.run_id) or not 0 < args.port < 65536:
        parser.error("invalid run ID or port")
    return args


def plan_for(run_id):
    plan = yaml.safe_load((ROOT / "config/calibration.yaml").read_text(encoding="utf-8"))
    deploy = load_config(Path(os.environ.get("ROUTER_CONFIG_PATH") or ROOT / "config/profiles.yaml"))
    profile = deploy.by_id[plan["profile"]]
    if (not profile.supports_tools or profile.upstream_model != plan["model"]
            or profile.extra_body.get("reasoning_effort") != "medium"):
        raise ValueError("Calibration requires the configured tool-capable medium model")
    profile = ModelProfile.model_validate({**profile.model_dump(), **plan.pop("prices")})
    # Only the gateway needs the deployment endpoint and the name of the credential.
    gateway = {"profiles": [profile.model_dump(mode="json")]}
    plan["profile"] = dict(profile.model_dump(mode="json"), base_url="http://127.0.0.1", api_key_env="")
    a, b = plan["cases"]
    return {**plan, "run_id": run_id, "instance_ids": [a, b], "groups": ["text", "native"],
            "subset": "verified", "split": "test",
            "order": [["text", a], ["native", b], ["native", a], ["text", b]]}, gateway


def worker_env(root):
    return dict(suite.benchmark_env(root), LITELLM_LOCAL_MODEL_COST_MAP="True",
                MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="1", PYTHONUNBUFFERED="1")


def worker(args, root, phase):
    cmd = [suite.swe_python(args.swe_venv), str(ROOT / "scripts/calibration_agent.py"),
           str(root), "--port", str(args.port), "--phase", phase]
    subprocess.run(cmd, cwd=root, env=worker_env(root), check=True)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def collect_predictions(root, plan):
    for group in plan["groups"]:
        arm = root / group
        preds = {}
        for iid in plan["instance_ids"]:
            row = read(arm / iid / "prediction.json")
            meta = read(arm / iid / "result.json")
            if (row["model_name_or_path"] != group or row["instance_id"] != iid or
                    hashlib.sha256(row["model_patch"].encode()).hexdigest() != meta["patch_sha256"]):
                raise ValueError(f"Invalid prediction {group}/{iid}")
            preds[iid] = row
        suite.write_json(arm / "preds.json", preds)


def run(args):
    root = args.output_root.expanduser().resolve() / args.run_id
    manifest = root / "manifest.json"
    stages = ["prepare", "generate", "verify", "eval", "report"] if args.stage == "all" else [args.stage]
    if args.dry_run:
        plan, _ = plan_for(args.run_id)
        print(json.dumps(dict(path=str(root), stages=stages, order=plan["order"],
                              profile=plan["profile"]["id"], limits=plan["limits"]), indent=2))
        return
    if "prepare" in stages:
        plan, _ = plan_for(args.run_id)
        root.mkdir(exist_ok=False, parents=True, mode=0o700)
        suite.write_json(manifest, plan)
        checks = [suite.swe_python(args.swe_venv), str(ROOT / "tests/check_calibration_agent.py")]
        subprocess.run(checks, env=worker_env(root), cwd=root, check=True)
        worker(args, root, "prepare")
        (root / "preparation.complete").touch(exist_ok=False)
    plan = read(manifest)
    if plan["run_id"] != args.run_id:
        raise ValueError("Run ID differs from the manifest")
    if "generate" in stages:
        current, gateway_config = plan_for(args.run_id)
        if current != plan or not (root / "preparation.complete").is_file() or any(
                not (root / "baseline" / iid / "visible.json").exists() for iid in plan["cases"]):
            raise ValueError("Incomplete preparation or changed configuration")
        # Acquire before starting the gateway, never rerun paid work implicitly.
        (root / "generation.started").touch(exist_ok=False)
        path = root / ".gateway.yaml"
        path.write_text(yaml.safe_dump(gateway_config), encoding="utf-8")
        try:
            with suite.gateway(args, root, config_path=path):
                worker(args, root, "generate")
        finally:
            path.unlink(missing_ok=True)
        collect_predictions(root, plan)
    if "verify" in stages:
        worker(args, root, "verify")
    if "eval" in stages:
        collect_predictions(root, plan)
        for group in plan["groups"]:
            arm = root / group
            cmd = suite.eval_cmd(args, arm, plan["instance_ids"])
            subprocess.run(cmd, cwd=arm, env=worker_env(root), check=True)
            suite.collect_evaluation(arm, args.run_id, plan["instance_ids"])
    if "report" in stages:
        from scripts.calibration_report import build
        print(build(root))


if __name__ == "__main__":
    run(options())
