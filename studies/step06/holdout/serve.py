"""Start only the frozen loopback gateway. Credentials stay on the gateway machine."""
import argparse
from pathlib import Path
import os
import sys

root = Path.cwd()
sys.path[:0] = [str(root/"code"), str(root)]
from live.experiment import read, require, save
from live import prompting
from live.fleet import serve
from scripts.run_calibration import plan_for


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    prompting.add_argument(parser)
    args = parser.parse_args()
    cases = [dict(c, target="unused.py") for c in read(root/"holdout/allocation.json")["cases"]]
    plan, _ = plan_for(root.name, mode="effort", strategies=["auto-progress"], progress_version="v2",
                       cases={c["issue"]: c["target"] for c in cases})
    ref = read(root/"reference.json")
    for key in ("model", "config_sha256", "public_targets", "limits", "output_limit", "task", "system", "action",
                "progress_policy", "progress_version", "forecast_rates", "profiles"):
        require(plan[key] == ref[key], key)
    save(root/"manifest.json", prompting.configure(plan, args.prompt_profile or prompting.DEFAULT))
    serve(root, dict(cases=cases), 22471)


if __name__ == "__main__":
    main()
