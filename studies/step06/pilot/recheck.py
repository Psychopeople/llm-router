"""Reparse original official reports on a worker without executing patches or calling a model."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import sys

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
from live.experiment import read, require, save, verify_image
from live.grade import check_tests


def recheck(host, only):
    from swebench.harness.grading import get_eval_report
    from swebench.harness.utils import load_swebench_dataset, make_test_spec

    cases = [c for c in read(ROOT/"pilot/cases.json") if c["host"] == host and
             (not only or c["issue"] in only)]
    ids = [c["issue"] for c in cases]
    require(ids and (not only or set(only) == set(ids)), "Unknown selection")
    examples = {e["instance_id"]: e for e in load_swebench_dataset("SWE-bench/SWE-bench_Verified", "test", ids)}
    for case in cases:
        iid = case["issue"]
        pin = read(ROOT/"pins"/(iid+".json"))
        require(pin["base_commit"] == examples[iid]["base_commit"], "Changed base commit")
        verify_image(pin)
        spec = make_test_spec(examples[iid])
        for arm in case["order"]:
            run = ROOT/"runs"/arm/iid
            result, pred = read(run/"result.json"), read(run/"prediction.json")
            patch = pred["model_patch"].encode()
            digest = sha256(patch).hexdigest()
            require(result["patch_sha256"] == digest and pred["instance_id"] == iid and
                    pred["model_name_or_path"] == arm and read(run/"environment.json") == pin["environment"],
                    "Different prediction or image")
            if not patch.strip():
                continue
            log, = (ROOT/"evaluation/logs/run_evaluation").glob("*/"+arm+"/"+iid)
            output = log/"test_output.txt"
            report = get_eval_report(test_spec=spec, prediction=pred, test_log_path=output,
                                     include_tests_status=True)[iid]
            require((log/"patch.diff").read_bytes() == patch and read(log/"report.json")[iid] == report
                    and report["patch_successfully_applied"] and not report.get("infra_failure"),
                    "Unverified official outcome")
            item = dict(issue=iid, arm=arm, patch_sha256=digest, status=result["status"],
                        resolved=report["resolved"], grade_id=log.parent.parent.name, tests=check_tests(spec, report),
                        outcome="passed" if report["resolved"] else "failed",
                        script=sha256((log/"eval.sh").read_bytes()).hexdigest(),
                        output=sha256(output.read_bytes()).hexdigest())
            path = ROOT/"scores"/arm/(iid+".json")
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                save(path, item)
            require(read(path) == item, "Changed verdict")
            print("VERIFIED", arm, iid, item["outcome"], item["tests"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("host")
    parser.add_argument("ids", nargs="*")
    opt = parser.parse_args()
    require(not os.environ.get("OPENAI_API_KEY"), "Worker does not need a credential")
    recheck(opt.host, opt.ids)
