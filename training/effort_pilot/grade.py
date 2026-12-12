"""Score every distinct task+patch in a clean official Verified evaluation. No model calls."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

from .prepare import check, read, sha, write
from .restore import cohort_at


def report_for(arm, run_id, iid, digest, *, review_ambiguous=None):
    d = arm / "logs/run_evaluation" / run_id / arm.name / iid
    summary = read(arm / "evaluation.json")
    check(summary["submitted_ids"] == summary["completed_ids"] == [iid] and not any(
        summary.get(key) for key in ("infra_failure_ids", "error_ids", "incomplete_ids")
    ), "Missing or unreliable official result")
    ambiguous = summary.get("ambiguous_failure_ids")
    check(not ambiguous or (ambiguous == [iid] and review_ambiguous is not None),
          "Missing or unreliable official result")
    check(sha((d / "patch.diff").read_bytes()) == digest, "Different patch in official grading")
    report = read(d / "report.json")[iid]
    solved = iid in summary["resolved_ids"]
    check(solved == report["resolved"] and not report.get("infra_failure")
          and report["patch_successfully_applied"], "Report is inconsistent")
    counts = {name: {k: len(rr[k]) for k in ("success", "failure")}
              for name, rr in report["tests_status"].items() if name in ("FAIL_TO_PASS", "PASS_TO_PASS")}
    check(sum(counts["FAIL_TO_PASS"].values()) > 0 and sum(counts["PASS_TO_PASS"].values()) > 0,
          "Missing official tests")
    extra = {}
    if ambiguous:
        check(not solved and summary["unresolved_ids"] == [iid], "Conflicting negative grade")
        audit = review_ambiguous(d, summary, report, iid)
        check(audit, "No proof for ambiguous failure")
        extra["review"] = audit
    return dict(instance_id=iid, patch_sha256=digest, resolved=int(solved), tests=counts, **extra,
                report_sha256=sha((d / "report.json").read_bytes()), kind="official", run_id=run_id)


def grade(root, pids):
    grade_points(root, cohort_at(root), pids)


def grade_points(root, cohort, pids, *, review_ambiguous=None, min_free_mib=1350):
    from scripts import run_swebench_suite as suite
    from scripts.run_calibration import worker_env
    groups = {}
    for pid in pids:
        p = cohort[pid]
        base = root / "results" / pid
        check(read(base / "matched.json")["order"] == p["order"], "Incomplete fork")
        for level in p["order"]:
            folder = base / level
            result, pred = read(folder / "result.json"), read(folder / "prediction.json")
            iid = p["instance_id"]
            digest = sha(pred["model_patch"].encode())
            check(iid == result["instance_id"] == pred["instance_id"] and digest == result["patch_sha256"],
                  "Prediction is misbound")
            key = iid + "_" + digest
            directory = root / "scores" / key
            if (directory / "label.json").is_file() or key in groups:
                continue
            directory.mkdir(parents=True, exist_ok=True)
            if not pred["model_patch"].strip():
                write(directory / "label.json", dict(instance_id=iid, patch_sha256=digest, resolved=0,
                      kind="empty_submission", tests={}))
                continue
            groups[key] = pred

    print("Distinct new patches to evaluate", len(groups), "across", len(pids), "states", flush=True)
    for key, pred in groups.items():
        iid = pred["instance_id"]
        folder = root / "scores" / key
        run_id = "effort-" + sha((root.name + key).encode())[:20]
        arm = folder / "candidate"
        arm.mkdir(exist_ok=True)
        item = {iid: dict(pred, model_name_or_path=arm.name)}
        if not (arm / "preds.json").exists():
            write(arm / "preds.json", item)
        check(read(arm / "preds.json") == item, "Evaluation input differs")
        check(min_free_mib >= 1152 and shutil.disk_usage(root).free > min_free_mib * 1024**2,
              "Not enough space for grading")
        if not (arm / "evaluation.json").exists():
            args = SimpleNamespace(swe_venv=Path(sys.prefix), subset="verified", split="test",
                                   workers=1, run_id=run_id)
            cmd = suite.eval_cmd(args, arm, [iid])
            with (folder / "grade.log").open("a") as log:
                subprocess.run(cmd, cwd=arm, env=worker_env(folder), stdout=log, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, timeout=2800, check=True)
            suite.collect_evaluation(arm, run_id, [iid])
        info = report_for(arm, run_id, iid, key[-64:], review_ambiguous=review_ambiguous)
        write(folder / "label.json", info)
        print("SCORED", iid, key[-10:], info["resolved"], json.dumps(info["tests"]), flush=True)


if __name__ == "__main__":
    import fcntl
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--points", nargs="+")
    args = parser.parse_args()
    root = args.root.resolve()
    with (root / "grade.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        grade(root, args.points or sorted(x.parent.name for x in (root / "results").glob("P*/matched.json")))
