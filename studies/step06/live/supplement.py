"""Score already saved, hash-checked remote predictions and transport sensitivity runs only."""
import argparse
import os
from pathlib import Path
from importlib.metadata import version

from experiment import check, read, require, save
from grade import grade


def extra(home, kind, numbers):
    require(not os.environ.get("OPENAI_API_KEY"), "Unneeded credential")
    os.environ.update(HF_DATASETS_OFFLINE="1", HF_HUB_OFFLINE="1")
    require(version("swebench") == "5.0.2", "Different evaluator")
    examples = {x["issue"]: x for x in check(home)["cases"]}
    jobs = []
    sources = [home/"assist"] if kind == "assist" else sorted((home/"recovery").glob("*"))
    for source in sources:
        for path in sorted((source/"runs").glob("*/*/result.json")):
            arm, iid = path.parents[1].name, path.parent.name
            if numbers and iid.rsplit("-", 1)[1] not in numbers:
                continue
            target = source/"scores"/arm/(iid+".json")
            if not target.is_file():
                jobs.append((source, arm, iid, target))
    if not jobs:
        print("No extra predictions awaiting evaluation")
        return
    workspace = home/"evaluation"
    workspace.mkdir(exist_ok=True)
    os.chdir(workspace)
    from swebench.harness.run_evaluation import _docker_client
    from swebench.harness.utils import load_swebench_dataset

    client = _docker_client()
    dataset = load_swebench_dataset("SWE-bench/SWE-bench_Verified", "test", sorted({j[2] for j in jobs}))
    cases = {q["instance_id"]: q for q in dataset}
    for source, arm, iid, target in jobs:
        verdict = grade(source, client, examples[iid], arm, cases[iid])
        target.parent.mkdir(exist_ok=True, parents=True)
        save(target, verdict)
        print("SCORED", kind, arm, iid, verdict["outcome"], flush=True)
    client.close()


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("kind", choices=("recovery", "assist"))
    cli.add_argument("numbers", nargs="*")
    args = cli.parse_args()
    extra(Path.cwd(), args.kind, args.numbers)
