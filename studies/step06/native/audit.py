"""Verify the native mini run against the old issue/image pins, gateway receipts and SWE reports."""
import argparse
import json
import csv
from pathlib import Path

import yaml

from ..live.audit import CONFIG, GROUP, digest, fingerprint, index, lines, nano, price, read, require, score
from ..pilot.audit import check_design

BASE = Path(__file__).resolve().parent.parent
OFFICIAL = "9a9c86ac10428b86b932c972b15fefc2f7b6e92230bac5ebdc47e83232a8315e"
ARMS = {"P2": None, "P3": "devskills.txt", "P4": "openai.txt"}
MARKER = "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
TOTALS = ("prompt", "cached", "writes", "extended", "output", "reasoning", "nano",
          "executed", "multi", "format_errors", "no_action", "format_nano", "late_marker", "accepted")


def verify_input(record, opts, default, arm, old):
    info = record["info"]
    cfg = info["config"]
    model, agent = cfg["model"], cfg["agent"]
    kwargs = model["model_kwargs"]
    require(info["mini_version"] == "2.4.6" and cfg["agent_type"] == "minisweagent.agents.default.DefaultAgent"
            and cfg["environment_type"] == "minisweagent.environments.docker.DockerEnvironment"
            and cfg["environment"]["run_args"] == ["--rm", "--network=none", "--pull=never"]
            and kwargs["parallel_tool_calls"] and "tool_choice" not in kwargs
            and kwargs["max_completion_tokens"] == 16384 and model["model_name"] == GROUP
            and all(model[k] == default["model"][k] for k in ("format_error_template", "observation_template")),
            "Nonstandard native protocol")
    system = default["agent"]["system_template"]
    if guide := ARMS[arm]:
        system += "\n" + (BASE/"live/prompts"/guide).read_text(encoding="utf8").strip() + "\n"
    msgs = record["messages"]
    template = default["agent"]["instance_template"]
    require(opts["source"] == OFFICIAL and agent["system_template"] == system
            and agent["instance_template"] == template and agent["max_consecutive_format_errors"] == 3
            and (agent["step_limit"], agent["wall_time_limit_seconds"], agent["cost_limit"]) == (30, 1800, 0.10)
            and msgs[0]["role"] == "system" and msgs[0]["content"] == system.rstrip("\n")
            and msgs[1]["role"] == "user", "Unexpected guidance or limits")
    left, right = template.rstrip("\n").split("{{task}}")
    body = msgs[1]["content"]
    require(body.startswith(left) and body.endswith(right), "Changed task instructions")
    issue = body[len(left):-len(right)]
    require(digest(issue) == opts["problem"] and digest("<pr_description>\n" + issue + "\n") == old["problem"],
            "Different issue statement from pilot")


def actions_for(batch, reply, tools):
    calls = reply["tool_calls"]
    executed = batch["calls"]
    require(len(calls) == batch["requested"] and 0 < len(executed) <= len(calls)
            and (batch["submitted"] or len(calls) == len(executed)), "Lost tool actions")
    late = 0
    for call, action in zip(calls, executed):
        command = call["function"]["arguments"]
        if isinstance(command, str):
            command = json.loads(command)
        require(call["function"]["name"] == "bash" and digest(command["command"]) == action["command_sha256"],
                "Executed command differs from requested tool")
        if not batch["submitted"]:
            output = tools.pop(0)
            require(output["tool_call_id"] == call["id"] and output["extra"]["returncode"] == action["exit_code"],
                    "Unexpected tool result")
            lines_out = output["extra"]["raw_output"].lstrip().splitlines()
            late += int(action["exit_code"] == 0 and MARKER in lines_out[1:])
    return len(calls), len(executed), late


def check_episode(node, case, arm, old, default, ledger, order):
    iid = case["issue"]
    run = node/"runs"/arm/iid
    opts = read(run/"options.json")
    result = read(run/"result.json")
    record = read(run/(iid+".traj.json"))
    pin = read(node/"pins"/(iid+".json"))
    verify_input(record, opts, default, arm, old)
    require(pin["environment"] == read(run/"environment.json") and all(pin[k] == v for k, v in case.items())
            and pin["environment"]["image"] == old["image"]
            and pin["environment"]["base_commit"] == case["base_commit"], "Changed environment")
    prediction = read(run/"prediction.json")
    patch = prediction["model_patch"]
    require(prediction["instance_id"] == iid and prediction["model_name_or_path"] == arm
            and result["patch_sha256"] == digest(patch) and record["info"].get("submission", "") == patch
            and result["status"] == record["info"]["exit_status"], "Unexpected prediction")
    solved = score(node, arm, iid, patch)
    messages = record["messages"]
    tools = [m for m in messages if m["role"] == "tool"]
    replies = index([dict(calibration_id=m["extra"]["calibration_id"], message=m)
                     for m in messages if m["role"] == "assistant" and m.get("tool_calls")])
    batches = index(lines(run/"actions.jsonl") if (run/"actions.jsonl").exists() else [])
    attempts = lines(run/"attempts.jsonl")
    progress = lines(run/"progress.jsonl")
    require(result["model_calls"] == len(attempts) == record["info"]["model_stats"]["api_calls"],
            "Unexpected request count")
    events = []
    previous = None
    for attempt, fact in zip(attempts, progress, strict=True):
        key = attempt["calibration_id"]
        r = ledger.pop(key)
        require(r["session_id"] == opts["session"] == result["session"] == attempt["session"] == fact["session"]
                and key == fact["calibration_id"] and attempt["step"] == fact["step"] == r["step_index"]
                and attempt["attempt"] == fact["attempt"] == r["attempt_index"]
                and r["progress_status"] == ("initial" if not previous else "accepted")
                and r["progress_from"] == previous, "Broken request/progress chain")
        previous = key
        require(r["status_code"] == 200 and r["experiment_tag"] == GROUP and r["upstream_model"] == "gpt-6-luna"
                and r["progress_policy"]["version"] == "v2" and r["progress_policy"]["mode"] == "active"
                and sorted(r["ablations"]) == ["no_handoff", "no_masking", "no_slow_path"], "Gateway mismatch")
        bill = price(r)
        usage = attempt["usage"]
        details = usage["prompt_tokens_details"]
        require(bill["nano"] == nano(attempt["estimate"]) and usage["prompt_tokens"] == bill["prompt"]
                and usage["completion_tokens"] == bill["output"]
                and usage["completion_tokens_details"]["reasoning_tokens"] == bill["reasoning"]
                and details["cached_tokens"] == bill["cached"] and details["cache_write_tokens"] == bill["writes"],
                "Token receipt mismatch")
        error = attempt["outcome"] == "format_error"
        if error:
            requested, executed, late = attempt["actions_found"], 0, 0
            require(fact["kind"] == "format_error" and key not in batches, "Rejected action executed")
        else:
            require(attempt["outcome"] == "action", "Unexpected transport error")
            requested, executed, late = actions_for(batches.pop(key), replies.pop(key)["message"], tools)
        events.append(dict(arm=arm, issue=iid, request=digest(key), sequence=order[key], step=fact["step"],
                           attempt=fact["attempt"], effort=r["target_effort"], finish=attempt["finish"],
                           progress=r["progress_status"], accepted=int(r["progress_status"] == "accepted"),
                           requested=requested, executed=executed, multi=int(executed > 1),
                           format_errors=int(error), no_action=int(error and not requested),
                           format_nano=bill["nano"] if error else 0, late_marker=late, **bill))
    require(not (batches or tools or replies) and sum(e["nano"] for e in events) == nano(result["cost"]),
            "Unaccounted actions or costs")
    counts = read(node/"scores"/arm/(iid+".json")).get("tests", {})
    total = {k: sum(e[k] for e in events) for k in TOTALS}
    return dict(arm=arm, issue=iid, host=node.name, status=result["status"], resolved=int(solved),
                patch=digest(patch), image=old["image"], problem=old["problem"],
                fix="/".join(map(str, counts.get("FAIL_TO_PASS", []))),
                regression="/".join(map(str, counts.get("PASS_TO_PASS", []))),
                calls=len(events), **total), events


def audit(root):
    cases = read(BASE/"pilot/cases.json")
    check_design(cases)
    hub = root/"deepswe"
    manifest = read(hub/"manifest.json")
    require(manifest["config_sha256"] == CONFIG and not manifest["public_targets"]
            and set(manifest["cases"]) == {c["issue"] for c in cases}, "Unexpected gateway plan")
    source = root/"swebench.yaml"
    require(fingerprint(source) == OFFICIAL, "Unknown mini template")
    default = yaml.safe_load(source.read_bytes())
    ledger = index(lines(hub/"fleet/routing.jsonl"))
    order = {k: i for i, k in enumerate(ledger)}
    with (BASE/"pilot/episodes.csv").open(encoding="utf8") as f:
        old = {(r["issue"], r["arm"]): r for r in csv.DictReader(f)}
    episodes, events = [], []
    for case in cases:
        node = root/case["host"]
        require(read(node/"manifest.json") == manifest, "Different gateway parameters")
        pos = -1
        for arm in case["order"]:
            row, calls = check_episode(node, case, arm, old.pop((case["issue"], arm)), default, ledger, order)
            for call in calls:
                require(call["sequence"] > pos, "Different execution order")
                pos = call["sequence"]
            episodes.append(row)
            events.extend(calls)
    require(not ledger and not old and len(episodes) == 15, "Incomplete reconciliation")
    return episodes, events


def main():
    p = argparse.ArgumentParser()
    p.add_argument("snapshots", type=Path)
    p.add_argument("destination", type=Path)
    args = p.parse_args()
    episodes, events = audit(args.snapshots)
    args.destination.mkdir(parents=True, exist_ok=False)
    for name, rows in (("episodes", episodes), ("requests", events)):
        with (args.destination / (name+".csv")).open("x", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, rows[0].keys(), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    for arm in ARMS:
        print(arm, {k: sum(r[k] for r in episodes if r["arm"] == arm)
                    for k in ("resolved", "calls", *TOTALS)})


if __name__ == "__main__":
    main()
