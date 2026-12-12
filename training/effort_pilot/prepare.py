"""Validate the local pilot selection and freeze only pre-intervention features. Stdlib only."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re

EFFORTS = ("low", "medium", "high")


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def write(path, payload):
    with path.open("x", encoding="utf-8") as out:
        json.dump(payload, out, indent=2, sort_keys=True, allow_nan=False)
        out.write("\n")


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(obj):
    return sha(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode())


def paths(source, point):
    f = (source / point["relative_path"]).resolve()
    check(f.is_relative_to(source.resolve()) and f.parent.name == point["instance_id"]
          and f.parents[1].name == "auto-progress", "Unexpected source")
    return f, f.parents[2]


def prefix_sha(messages):
    h = hashlib.sha256()
    for m in messages:
        item = {"role": m["role"], "content": m.get("content")}
        if m.get("tool_calls"):
            item["actions"] = [{"name": t["function"]["name"], "args": json.loads(t["function"]["arguments"])}
                               for t in m["tool_calls"]]
        h.update((json.dumps(item, sort_keys=True, ensure_ascii=False) + "\n").encode())
    return h.hexdigest()


def features(history, actions, last_meter):
    """Inputs are completed steps, their receipts and the previous response's usage."""
    last = history[-1]
    observations = 0
    for item in reversed(history):
        if item["kind"] != "observation":
            break
        observations += 1
    edits = [i for i, item in enumerate(history, 1) if item["changed"]]
    remaining = last["remaining"]
    return {
        "steps_left": int(remaining["requests"]),
        "budget_used_fraction": 1 - float(remaining["estimated_usd"]) / 0.10,
        "recent_observations": observations,
        "repeated_in_last_four": int(any(a["command_sha256"] == actions[-1]["command_sha256"]
                                         for a in actions[-4:-1])),
        "recent_errors": sum(a["exit_code"] != 0 for a in history[-4:]),
        "file_count": len(last["paths"]),
        "edits": len(edits),
        "steps_since_edit": len(history) - edits[-1] if edits else -1,
        "test_passed": int(last["tests"] == "passed"),
        "test_failed": int(last["tests"] == "failed"),
        "last_step_test": int(bool(last["checks"])),
        "log_covered": round(math.log1p(last["covered"]), 10),
        "log_previous_tokens": round(math.log1p(last_meter["prompt_tokens"] + last_meter["completion_tokens"]), 10),
        "previous_cache_fraction": last_meter["cached_tokens"] / max(1, last_meter["prompt_tokens"]),
    }


def read_prefix(source, point):
    f, run = paths(source, point)
    n = point["request"] - 1
    prefix = read(f)["messages"][:point["message_count"]]
    check(len(prefix) == 2 + n * 2 and [m["role"] for m in prefix] ==
          ["system", "user"] + ["assistant", "tool"] * n, "Incomplete or malformed history")
    check(prefix_sha(prefix) == point["prefix_sha256"], "Prefix changed")
    plan = read(run / "manifest.json")
    check(plan["model"] == "gpt-6-luna" and plan["limits"]["step_limit"] == 30
          and plan["limits"]["cost_limit"] == .10, "Unexpected model or limits")
    d = f.parent
    history = rows(d / "progress.jsonl")[:n]
    actions = rows(d / "actions.jsonl")[:n]
    requests = rows(d / "attempts.jsonl")[:n]
    meter = {r["calibration_id"]: r for r in rows(run / "routing.jsonl")}
    check(len(history) == len(actions) == len(requests) == n, "Incomplete evidence")
    for k, (h, a, request) in enumerate(zip(history, actions, requests), 1):
        m, tool = prefix[2*k:2*k+2]
        key = m["extra"]["calibration_id"]
        met = meter[key]
        check(h["calibration_id"] == a["calibration_id"] == request["calibration_id"] == key
              and request["step"] == h["step"] == met["step_index"] == k and request["attempt"] == 1
              and request["session"] == h["session"] == met["session_id"] == history[0]["session"]
              and met["profile"] == met["target_effort"] == "medium" and met["status_code"] == 200,
              "Invalid historical binding or non-medium source")
        call, = m["tool_calls"]
        command = json.loads(call["function"]["arguments"])["command"]
        check(tool["tool_call_id"] == call["id"] and sha(command.encode()) == a["command_sha256"]
              and not a["submitted"] and a["workspace"]["version"] == h["version"]
              and a["exit_code"] == tool["extra"]["returncode"], "Unbound action")
    check(history[-1]["version"] == point["version"] and history[-1]["calibration_id"] == point["prior_id"]
          and history[-1]["remaining"]["requests"] == 30 - n, "Wrong fork state")
    return prefix, plan, history, actions, meter[history[-1]["calibration_id"]]


def build(source, data):
    items = table(data / "pilot-points.csv")
    arms = table(data / "branch-plan.csv")
    output = {}
    for row in items:
        pid, iid = row["point_id"], row["instance_id"]
        check(re.fullmatch(r"P[0-9]{2}", pid) and pid not in output and row["group"] == "auto-progress",
              "Bad point ID")
        lines = sorted([a for a in arms if a["point_id"] == pid], key=lambda a: int(a["order_in_point"]))
        order = [a["planned_effort"] for a in lines]
        check(sorted(order) == sorted(EFFORTS) and all(a["instance_id"] == iid
              and a["request_1based"] == row["request_1based"] and a["continuation_policy"] == "fixed_medium"
              and a["status"] == "not_run" for a in lines), "Invalid intervention plan")
        rel = Path(row["trajectory_path"]).relative_to(Path("experiments") / source.name)
        p = dict(instance_id=iid, relative_path=rel.as_posix(), request=int(row["request_1based"]),
                 message_count=int(row["prefix_message_count"]), prefix_sha256=row["normalized_prefix_sha256"],
                 version=row["prior_workspace_hash"], prior_id=row["prior_calibration_id"], order=order,
                 v2=row["v2_shadow_only"], stratum=row["v2_rule_for_audit"])
        prefix, plan, history, actions, previous = read_prefix(source, p)
        check(p["v2"] in EFFORTS and p["request"] == int(row["step_1based"]), "Bad comparison")
        p["features"] = features(history, actions, previous)
        p["remaining"] = history[-1]["remaining"]
        p["input_digest"] = fingerprint([prefix, plan, history, actions])
        output[pid] = p
    check(len(arms) == 3*len(output) and len({(p["instance_id"], p["request"]) for p in output.values()})
          == len(output), "Duplicate state or extra branch")
    return output


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", type=Path, required=True)
    ap.add_argument("--data", type=Path, required=True)
    args = ap.parse_args()
    cohort = build(args.source, args.data)
    write(args.data / "cohort.json", cohort)
    print("Validated", len(cohort), "states in", len({p["instance_id"] for p in cohort.values()}),
          "tasks, digest", fingerprint(cohort))
