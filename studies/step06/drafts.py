"""Recheck earlier Sphinx 10435 patches. Never replay model commands on the host."""
from __future__ import annotations

import argparse
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace


TASK = "sphinx-doc__sphinx-10435"
SUITE = "c07bd56e771ffd2f3532efefd62fc99c4f435a661c07798fa36c046dc56d75ee"
IMAGE = "sha256:30d33734839d5f49cb85de2ef78d99a2c8869693b72c9abeb4d999bf1ffc830f"
PATCHES = {
    "lean/20": "ddda73b1fdb7a23215f600986c670e258d21cd599e9a02c0cc7fbdec76badb74",
    "lean/final": "1d40096b878f1e5a697657ae0aa393982f92006350641be81e54c953c7d8a823",
    "mapped/18": "9543d308e9e4beef9a44b6b1ec748bed71bff522ef64254db3d7f3dcb69a4f99",
    "mapped/21": "d0c8e315d58b5478c6a44766b4c8201073d35da65e3671acb521a405a3744473",
    "mapped/24": "74ad7cb715dafc0433b96b2c522f7e7a3ff286262abafd18aa4a8cd0eaeae855",
    "mapped/final": "d0c8e315d58b5478c6a44766b4c8201073d35da65e3671acb521a405a3744473",
}


def check(ok, label):
    if not ok:
        raise ValueError(label)


def folder(runs, arm):
    path = runs/f"c5-{arm}-10435"/"auto-progress"
    return path/TASK, path/"logs"/"run_evaluation"/path.parent.name/path.name/TASK


def recover(runs, tag):
    arm, number = tag.split("/")
    src, log = folder(runs, arm)
    if number == "final":
        data = (log/"patch.diff").read_bytes()
    else:
        progress = [json.loads(s) for s in (src/"progress.jsonl").read_text(encoding="utf8").splitlines()]
        step, = [p for p in progress if p["step"] == int(number)]
        messages = json.loads((src/f"{TASK}.traj.json").read_text(encoding="utf8"))["messages"]
        pos, = [i for i, m in enumerate(messages) if m["role"] == "assistant"
                and m["extra"]["calibration_id"] == step["calibration_id"]]
        call, = messages[pos]["tool_calls"]
        answer = messages[pos+1]
        check(answer["role"] == "tool" and answer["tool_call_id"] == call["id"]
              and answer["extra"]["returncode"] == 0 and not step["changed"], "Unverified preview")
        value = answer["extra"]["raw_output"]
        check(value in answer["content"], "Truncated preview")
        data = value.removesuffix(" M sphinx/writers/latex.py\n?? patch.txt\n").encode()
    check(sha256(data).hexdigest() == PATCHES[tag], "Unknown patch")
    return data


def assess(path, reference):
    from swebench.harness.grading import EvalType, get_eval_report, get_logs_eval, parse_test_exit_code

    gold = {key: sorted(reference[key]["success"]+reference[key]["failure"])
            for key in ("FAIL_TO_PASS", "PASS_TO_PASS")}
    check([len(gold["FAIL_TO_PASS"]), len(gold["PASS_TO_PASS"])] == [1, 74], "Incomplete test set")
    spec = SimpleNamespace(instance_id=TASK, log_parser="parse_log_sphinx",
                           eval_type=EvalType.PASS_AND_FAIL, **gold)
    sm, parsed = get_logs_eval(spec, str(path))
    check(parsed and all(case in sm for cases in gold.values() for case in cases), "Missing tests")
    pred = {"instance_id": TASK, "model_patch": "nonempty"}
    grade = get_eval_report(spec, pred, str(path), True)[TASK]
    check(not grade["infra_failure"] and grade["patch_successfully_applied"], "Invalid evaluation")
    tests = grade["tests_status"]
    exit_code = parse_test_exit_code(path.read_text(encoding="utf8"))
    check(exit_code in (0, 1) and bool(grade["resolved"]) == (exit_code == 0), "Contradictory return code")
    missed = tests["PASS_TO_PASS"]["failure"]
    return dict(resolved=grade["resolved"], exit_code=exit_code, regressions=missed,
                fixed=len(tests["FAIL_TO_PASS"]["success"]), kept=len(tests["PASS_TO_PASS"]["success"]),
                output_sha256=sha256(path.read_bytes()).hexdigest())


def isolate(patch, script, network):
    check(sha256(script).hexdigest() == SUITE, "Unrecognized evaluation script")
    check(sha256(patch).hexdigest() in PATCHES.values(), "Unrecognized patch")
    command = ["docker", "run", "--pull=never", "--rm", f"--network={network}", "--cpus=0.65",
               "--memory=1536m", "--pids-limit=384", "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--entrypoint=/bin/bash", "-w", "/testbed", "-i", IMAGE, "-s"]
    payload = (b"set -e\necho " + b64encode(patch) + b" | base64 -d > /tmp/step06.diff\n"
               b"git apply --verbose /tmp/step06.diff\necho " + b64encode(script) +
               b" | base64 -d > /tmp/step06.sh\ntimeout -k 10 360 /bin/bash /tmp/step06.sh\n")
    result = subprocess.run(command, input=payload, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=420)
    check(result.returncode == 0, f"Container error {result.returncode}")
    return result.stdout


def validate(records, runs=None):
    by_tag = {r["tag"]: r for r in records}
    targets = {"mapped/18", "mapped/24", "lean/20", "mapped/final", "lean/final"}
    check(len(by_tag) == len(records) and set(by_tag) == targets | {"lean/control", "mapped/control"},
          "Missing or duplicated regrade")
    for tag in targets:
        rec = by_tag[tag]
        check(rec["network"] == "bridge" and rec["suite"] == SUITE and rec["image"] == IMAGE
              and rec["patch_sha256"] == PATCHES[tag], "Wrong run or patch binding")
        check(rec["fixed"] in (0, 1) and rec["kept"] == 74-len(rec["regressions"])
              and (rec["fixed"] + rec["kept"] == 75) == rec["resolved"] == (rec["exit_code"] == 0),
              "Conflicting grading evidence")
    for arm in ("lean", "mapped"):
        rerun, original = by_tag[arm+"/final"], by_tag[arm+"/control"]
        check(all(rerun[k] == original[k] for k in ("resolved", "exit_code", "fixed", "kept", "regressions")),
              "Control grade drift")
        if runs:
            _, log = folder(runs, arm)
            check(sha256((log/"test_output.txt").read_bytes()).hexdigest() == original["output_sha256"],
                  "Different reference log")
    if runs:
        for tag in PATCHES:
            recover(runs, tag)
    return by_tag


def evaluate(runs, tags, network):
    controls = {}
    patches = {tag: recover(runs, tag) for tag in PATCHES}
    for arm in ("lean", "mapped"):
        _, log = folder(runs, arm)
        saved = json.loads((log/"report.json").read_text())[TASK]
        golden = saved["tests_status"]
        original = assess(log/"test_output.txt", golden)
        check(original["resolved"] == saved["resolved"], "Cannot reproduce archived grade")
        controls[arm+"/final"] = original
        print(json.dumps(dict(tag=arm+"/control", **original)), flush=True)
    script = (log/"eval.sh").read_bytes()
    for tag in tags:
        with tempfile.TemporaryDirectory(prefix="step06-") as directory:
            output = Path(directory)/"test_output.txt"
            output.write_bytes(isolate(patches[tag], script, network))
            result = assess(output, golden)
            print(json.dumps(dict(tag=tag, patch_sha256=PATCHES[tag], suite=SUITE, image=IMAGE,
                                  network=network, **result)), flush=True)
            if tag in controls and network == "bridge":
                check(all(controls[tag][k] == v for k, v in result.items() if k != "output_sha256"),
                      "Control drift, do not interpret drafts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path)
    parser.add_argument("--network", choices=("none", "bridge"), default="none")
    parser.add_argument("tags", nargs="*")
    args = parser.parse_args()
    evaluate(args.runs, args.tags, args.network)
