"""Grade saved patches with the unmodified SWE-bench 5.0.2 harness, without a gateway."""
import argparse
from hashlib import sha256
from importlib.metadata import version
import os
from pathlib import Path
import shutil
import time
from uuid import uuid4

if __package__:
    from .experiment import check, read, require, save, verify_image
else:
    from experiment import check, read, require, save, verify_image


def grade(home, client, case, arm, example):
    from swebench.harness.grading import get_eval_report
    from swebench.harness.run_evaluation import run_instance
    from swebench.harness.utils import make_test_spec

    iid = case["issue"]
    dest = home/"runs"/arm/iid
    pred, result = read(dest/"prediction.json"), read(dest/"result.json")
    patch = pred["model_patch"]
    digest = sha256(patch.encode()).hexdigest()
    require(pred["instance_id"] == iid == example["instance_id"] and pred["model_name_or_path"] == arm
            and result["patch_sha256"] == digest and result["patch_bytes"] == len(patch.encode())
            and case["environment"] == read(dest/"environment.json")
            and case["environment"]["base_commit"] == example["base_commit"], "Wrong input to grading")
    base = dict(issue=iid, arm=arm, patch_sha256=digest, status=result["status"])
    if not patch.strip():
        return dict(base, resolved=False, grade_id=None, outcome="empty")
    verify_image(case)
    spec = make_test_spec(example)
    require(client.images.get(spec.image).id == case["environment"]["image"], "Wrong grading image")
    job = "s6-" + arm + "-" + uuid4().hex[:12]
    print("TEST", arm, iid, job, flush=True)
    run = run_instance(test_spec=spec, pred=pred, client=client, run_id=job, timeout=1800)
    require(run and run[0] == iid, "Missing official result")
    logs = Path("logs/run_evaluation")/job/arm/iid
    require((logs/"patch.diff").read_bytes() == patch.encode(), "Wrong evaluated patch")
    output = logs/"test_output.txt"
    reviewed = get_eval_report(test_spec=spec, prediction=pred, test_log_path=output, include_tests_status=True)
    report = read(logs/"report.json")[iid]
    require(report == run[1][iid] == reviewed[iid] and report["patch_successfully_applied"]
            and not report.get("infra_failure"), "Unverified SWE-bench report")
    counts = check_tests(spec, report)
    return dict(base, resolved=report["resolved"], grade_id=job, tests=counts,
                outcome="passed" if report["resolved"] else "failed",
                script=sha256((logs/"eval.sh").read_bytes()).hexdigest(),
                output=sha256(output.read_bytes()).hexdigest())


def check_tests(spec, report):
    tests = report["tests_status"]
    counts = {}
    for name, targets in (("FAIL_TO_PASS", spec.FAIL_TO_PASS), ("PASS_TO_PASS", spec.PASS_TO_PASS)):
        ok, fail = (tests[name][key] for key in ("success", "failure"))
        # Some official Verified specifications (e.g. pylint-4661) contain no regression targets.
        require(targets is not None and (name == "PASS_TO_PASS" or targets)
                and sorted(ok+fail) == sorted(targets), "Missing test IDs")
        counts[name] = [len(ok), len(targets)]
    require(report["resolved"] == all(a == b for a, b in counts.values()), "Inconsistent official decision")
    return counts


def run(home, watch, *, allowed=None):
    require(not os.environ.get("OPENAI_API_KEY"), "Do not give the grader upstream credentials")
    os.environ.update(HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1")
    require(version("swebench") == "5.0.2", "Evaluator version")
    cases = check(home)["cases"]
    if allowed is not None:
        cases = [c for c in cases if c["issue"] in allowed]
        require({c["issue"] for c in cases} == allowed and allowed, "Task selection mismatch")
    work = home/"evaluation"
    work.mkdir(exist_ok=True)
    os.chdir(work)
    from swebench.harness.run_evaluation import _docker_client
    from swebench.harness.utils import load_swebench_dataset

    ids = sorted(c["issue"] for c in cases)
    db = {r["instance_id"]: r for r in load_swebench_dataset("SWE-bench/SWE-bench_Verified", "test", ids)}
    require(sorted(db) == ids, "Incomplete benchmark")
    client = _docker_client()
    pending = [(c, a) for c in cases for a in c["order"]]
    failed = []
    while pending:
        queue = []
        for c, arm in pending:
            iid = c["issue"]
            path = home/"scores"/arm/(iid+".json")
            if path.exists():
                continue
            source = home/"runs"/arm/iid/"result.json"
            if not source.exists() or time.time()-source.stat().st_mtime < 2:
                queue.append((c, arm))
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            require(shutil.disk_usage(home).free > 1024**3, "Low disk space")
            try:
                verdict = grade(home, client, c, arm, db[iid])
                save(path, verdict)
                print("SCORED", iid, arm, verdict["outcome"], flush=True)
            except Exception as exc:
                print("CHECK", iid, arm, type(exc).__name__, str(exc)[:260], flush=True)
                failed.append((arm, iid))
        pending = queue
        if not watch or not pending:
            break
        time.sleep(12)
    client.close()
    print("Remaining", len(pending), "review", failed, flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out_dir", required=True, type=Path)
    cli.add_argument("--watch", action="store_true")
    opts = cli.parse_args()
    run(opts.out_dir.resolve(), opts.watch)
