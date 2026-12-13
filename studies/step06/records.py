"""Rebuild joined timelines. Costs are integer billionths of USD throughout."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import subprocess

from .observations import describe, digest, index, lines, read, require


CAMPAIGNS = (("v1", "step04-mini-6x5-20261212T0750Z"),
             ("v2", "step04-v2-12x2-20261212T1044Z"),
             ("c", "step05-cache-20261212T1416Z"))
DATASET = "effort-expand-20261212T1240Z"
PILOT = "effort-train-20261212T1109Z"
SECONDARY = {"c-confirm", "c-guard"}
TOKENS = ("prompt_tokens", "uncached_tokens", "cached_tokens", "cache_write_tokens",
          "cache_write_12h_tokens", "completion_tokens", "reasoning_tokens")


def nano(f):
    v = f * 1_000_000_000
    require(abs(v-round(v)) < 0.0001 and v >= 0, "Invalid monetary precision")
    return round(v)


def price(receipt):
    """Verify inputs, writes, durations and the original calibration tariff."""
    total, plain, cached, writes, extended, output, reasoning = (receipt[k] for k in TOKENS)
    if writes == 0 and extended is None:
        extended = 0
    require(all(type(x) is int and x >= 0 for x in (total, plain, cached, writes, extended, output, reasoning))
            and plain+cached+writes == total and extended <= writes and reasoning <= output,
            "Inconsistent token counts")
    fee = 100*plain + 10*cached + 125*(writes-extended) + 250*extended + 500*output
    reported = receipt.get("estimate", receipt.get("estimated_cost_usd"))
    require(fee == nano(reported), "Tariff mismatch")
    return dict(nano=fee, prompt=total, cached=cached, writes=writes, extended=extended,
                output=output, reasoning=reasoning)


def metered(row, attempt):
    if row["status_code"] != 200:
        require(row["status_code"] == attempt["http_status"] == 400 and row["estimated_cost_usd"] is None
                and not attempt.get("usage") and attempt["outcome"] == "error", "Unexpected failed request")
        return dict(nano=None)
    paid = price(row)
    usage = attempt["usage"]
    detail = usage["prompt_tokens_details"]
    require(attempt["outcome"] == "action" and paid["nano"] == nano(attempt["estimate"]) and
            all(usage[k] == row[k] for k in ("prompt_tokens", "completion_tokens")) and
            all(detail[k] == row[k] for k in ("cached_tokens", "cache_write_tokens")) and
            usage["completion_tokens_details"]["reasoning_tokens"] == paid["reasoning"], "Usage mismatch")
    return paid


def official(folder, patch, status):
    src = folder.parent/"logs"/"run_evaluation"/folder.parents[1].name/folder.parent.name/folder.name
    if not patch:
        require(status == "空补丁", "Missing patch")
        return False
    require((src/"patch.diff").read_bytes() == patch.encode(), "Applied patch differs")
    grade = read(src/"report.json")[folder.name]
    require(grade["patch_successfully_applied"] and not grade.get("infra_failure")
            and status == ("通过" if grade["resolved"] else "未通过"), "Incomplete grade")
    tests = [grade["tests_status"][k] for k in ("FAIL_TO_PASS", "PASS_TO_PASS")]
    require(all(v["success"] or v["failure"] for v in tests) and
            grade["resolved"] == all(not v["failure"] for v in tests), "Grade mismatch")
    return grade["resolved"]


def full_run(phase, folder, routes, summary):
    run = folder.parents[1].name
    task, arm = folder.name, folder.parent.name
    group = phase + "-" + (run.split("-")[1] if phase == "c" else arm)
    label, = [v for v in summary["tasks"] if v["label"] == arm and v["instance_id"] == task]
    result = read(folder/"result.json")
    pred = read(folder/"prediction.json")
    patch = pred["model_patch"]
    require(task == pred["instance_id"] and result["patch_sha256"] == digest(patch)
            and result["status"] == label["status"] and result["patch_bytes"] == len(patch.encode()),
            "Prediction mismatch")
    resolved = official(folder, patch, label["official"]["status"])
    attempts = lines(folder/"attempts.jsonl")
    steps = lines(folder/"progress.jsonl")
    actions = index(lines(folder/"actions.jsonl"))
    observed = describe(folder, folder/(task+".traj.json"), attempts, patch, validate_observation=True)
    require(observed["protocol"], "Unexpected submission instructions")
    previous = read(folder/"initial_workspace.json")["workspace"]["version"]
    seen = {}
    calls = []
    for e, b, item in zip(steps, attempts, observed["items"], strict=True):
        key = b["calibration_id"]
        route = routes.pop(key)
        require(e["calibration_id"] == key and e["step"] == b["step"] == route["step_index"]
                and e["attempt"] == b["attempt"] == route["attempt_index"]
                and result["session"] == b["session"] == e["session"] == route["session_id"]
                and e["previous_version"] == previous, "Broken request or version chain")
        bill = metered(route, b)
        act = actions.get(key)
        if act:
            require(act["workspace"]["version"] == e["version"] and act["exit_code"] == e["exit_code"]
                    and e["changed"] == (previous != e["version"]), "Inconsistent workspace movement")
        require((act is None) == (bill["nano"] is None), "Action without receipt")
        observation = act.get("observation_sha256") if act else None
        old = (e["environment_id"], e["version"], e["exit_code"], observation)
        item["same_seen"] = seen.get(old, 0) if observation else 0
        if observation:
            seen[old] = e["step"]
        previous = e["version"]
        repeat = item["repeated"] if act else 0
        same_version = bool(repeat and previous and previous == steps[repeat-1]["version"]
                            and previous == e["previous_version"] and not steps[repeat-1]["changed"]
                            and e["environment_id"] == steps[repeat-1]["environment_id"])
        confirmed = bool(e["checks"] and e["tests"] == "passed" and e["tested_version"]
                         and e["tested_version"] == previous and e["paths"] and e["exit_code"] == 0)
        calls.append(dict(step=e["step"], attempt=e["attempt"], effort=route["target_effort"],
                          kind=e["kind"], changed=e["changed"], revision=e["revision"],
                          tested=bool(e["checks"]), test_signal=confirmed, targets=e["targets"],
                          new_tests=sum(v.get("new_coverage", 0) or 0 for v in e["checks"]),
                          pytest_requested=bool(act and act.get("pytest_requested")),
                          tests=e["tests"], stable_repeat=same_version, capture_ms=e["capture_ms"],
                          model_ms=route["total_ms"], **bill, **item))
    require(len(calls) == result["model_calls"] == label["requests"]
            and sum(s["nano"] or 0 for s in calls) == nano(label["known_cost"]) == nano(result["cost"])
            and sum(s["nano"] is not None for s in calls) == label["priced"], "Trajectory total mismatch")
    return dict(id=run+"."+arm, issue=task, group=group, status=result["status"], passed=resolved,
                cohort="supplement" if group in SECONDARY else "main", calls=calls)


def full_runs(root):
    runs = []
    for phase, campaign in CAMPAIGNS:
        base = root/campaign/"runs"
        for event in sorted(base.glob("*/routing.jsonl")):
            routes = index(lines(event))
            summary = read(event.parent/"summary.json")
            for p in sorted(event.parent.glob("*/*/progress.jsonl")):
                runs.append(full_run(phase, p.parent, routes, summary))
            require(not routes, "Unallocated gateway request")
    return runs


def training_rows(root):
    home = root/DATASET/"dataset"
    for f in [home/"pilot.json", *sorted(home.glob("train/G*.json")), *sorted(home.glob("validation/G*.json"))]:
        for row in read(f)["samples"]:
            yield row


def fetch_branches(root, destination):
    """Optional remote read. Only a sanitized metadata file is written, locally."""
    points = sorted({s["point"] for s in training_rows(root)})
    require(len(points) == 142 and all(re.fullmatch(r"(?:P[0-9]{2}|G[0-9]{3}[AB][12])", s)
                                      for s in points), "Unexpected point IDs")
    command = ["ssh", "-T", "-o", "IPQoS=none", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
               "deepswe", "python3", "-B", "-", "/root/workspace/"+DATASET, "/root/workspace/"+PILOT, *points]
    process = subprocess.run(command, input=Path(__file__).with_name("observations.py").read_bytes(),
                             stdout=subprocess.PIPE, timeout=180, check=True)
    with destination.open("xb") as out:
        out.write(process.stdout)


def branches(root, sanitized):
    meta = lines(sanitized)
    by_arm = {(r["point"], r["effort"]): r for r in meta}
    require(len(by_arm) == len(meta), "Repeated branch metadata")
    runs = []
    for row in training_rows(root):
        key = row["point"], row["effort"]
        obs = by_arm.pop(key)
        require(obs["protocol"] and obs["task"] == row["task"] and obs["status"] == row["status"]
                and obs["patch_sha256"] == row["patch_sha256"] == row["grade"]["patch_sha256"]
                and row["resolved"] == row["grade"]["resolved"] and row["task"] == row["grade"]["instance_id"],
                "Branch label mismatch")
        calls = []
        for q, item in zip(row["receipts"], obs["items"], strict=True):
            require(item["tool_id"] == digest(q["request"]) and q["status"] == 200
                    and q["step"] == row["first_step"]+len(calls) and q["attempt"] == 1
                    and q["target"] == (row["effort"] if not calls else "medium"), "Branch receipt mismatch")
            calls.append(dict(step=q["step"], attempt=q["attempt"], effort=q["target"], **price(q), **item))
        require(len(calls) == row["calls"] and sum(s["nano"] for s in calls) == nano(row["cost"]),
                "Branch total mismatch")
        group = "pilot" if key[0].startswith("P") else row["split"]
        runs.append(dict(id=".".join(key), issue=row["task"], group=group, status=row["status"],
                         cohort="branches", passed=bool(row["resolved"]), calls=calls))
    require(not by_arm, "Orphan branch metadata")
    return runs


def check_collection(runs):
    ids = [c["tool_id"] for r in runs for c in r["calls"]]
    require(len({r["id"] for r in runs}) == len(runs) and len(ids) == len(set(ids)),
            "Duplicate runs or calls")
    require(Counter(r["cohort"] for r in runs) == {"main": 78, "supplement": 12, "branches": 426},
            "Incomplete archive")
    return runs
