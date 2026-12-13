"""Second-machine check of the saved raw test outputs. This parser never executes model code."""
from __future__ import annotations

from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import sys


def require(value, message):
    if not value:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_bytes())


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def pack(snapshot, dest):
    """Stage only nonempty submissions; their reports are compared locally after parsing."""
    from .audit import score
    from .campaign import audit_fleet
    from .fleet import SHARDS

    rows, _ = audit_fleet(snapshot, partial=True)
    dest.mkdir(exist_ok=False, parents=True)
    entries = []
    for name in SHARDS:
        host = snapshot/name
        for side in [host, *sorted((host/"recovery").glob("*"))]:
            for f in sorted(side.glob("scores/*/*.json")):
                grade = load(f)
                iid, arm = grade["issue"], grade["arm"]
                prediction = load(side/"runs"/arm/iid/"prediction.json")
                score(side, arm, iid, prediction["model_patch"], logs=host)
                if not grade["grade_id"]:
                    continue
                job = grade["grade_id"]
                path = host/"evaluation/logs/run_evaluation"/job/arm/iid
                item = dest/job
                item.mkdir()
                for filename in ("patch.diff", "test_output.txt"):
                    (item/filename).write_bytes((path/filename).read_bytes())
                entries.append(dict(job=job, issue=iid, arm=arm, patch=grade["patch_sha256"], output=grade["output"]))
    require(len(entries) == sum(r["submitted"] for r in rows), "Unverified submission")
    (dest/"index.json").write_text(json.dumps(entries), encoding="utf8")


def parse(source):
    os.environ.update(HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1")
    require(not os.environ.get("OPENAI_API_KEY") and version("swebench") == "5.0.2", "Check isolated runtime")
    from swebench.harness.grading import get_eval_report
    from swebench.harness.utils import load_swebench_dataset, make_test_spec
    batches = load(source/"index.json")
    ids = sorted({x["issue"] for x in batches})
    dataset = load_swebench_dataset("SWE-bench/SWE-bench_Verified", "test", ids)
    specs = {x["instance_id"]: make_test_spec(x) for x in dataset}
    results = {}
    for x in batches:
        item = source/x["job"]
        output, patch = item/"test_output.txt", item/"patch.diff"
        require(digest(output) == x["output"] and digest(patch) == x["patch"], "Corrupt transfer")
        spec = specs[x["issue"]]
        pred = dict(instance_id=x["issue"], model_name_or_path=x["arm"], model_patch=patch.read_bytes().decode())
        report = get_eval_report(test_spec=spec, prediction=pred, test_log_path=output, include_tests_status=True)
        require(x["job"] not in results, "Duplicate job")
        results[x["job"]] = summarize(report[x["issue"]])
    return results


def summarize(report):
    encoded = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    return dict(resolved=report["resolved"], sha256=sha256(encoded).hexdigest())


def verify(snapshot, records):
    expected = {}
    for pattern in ("*/scores/*/*.json", "*/recovery/*/scores/*/*.json"):
        for p in snapshot.glob(pattern):
            grade = load(p)
            job = grade["grade_id"]
            if not job:
                continue
            host = snapshot/p.relative_to(snapshot).parts[0]
            f = host/"evaluation/logs/run_evaluation"/job/grade["arm"]/grade["issue"]/"report.json"
            require(job not in expected, "Duplicate evidence")
            expected[job] = summarize(load(f)[grade["issue"]])
    require(expected and expected == records, "Independent test transcript verification failed")
    return len(expected)


if __name__ == "__main__":
    root = Path(sys.argv[1])
    res = parse(root)
    with (root/"parsed.json").open("x") as target:
        json.dump(res, target)
    print("Parsed", len(res))
