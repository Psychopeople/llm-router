"""Read-only replay of executor evidence. Does not open baseline, verification or grading files."""

import argparse
from collections import Counter
from itertools import pairwise
import json
from math import isclose, isfinite
from pathlib import Path

from scripts.progress_tracker import ProgressTracker, observation_facts


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def tool_facts(trajectory):
    facts = {}
    for request, response in pairwise(trajectory["messages"]):
        extra = request.get("extra", {})
        key = extra.get("calibration_id")
        actions = extra.get("actions", [])
        result = response.get("extra", {})
        if not key or len(actions) != 1 or "returncode" not in result:
            continue
        command = actions[0]
        if (key in facts or (command.get("tool_call_id") is not None
                             and command["tool_call_id"] != response.get("tool_call_id"))):
            raise ValueError("Unpaired or duplicated tool observation")
        facts[key] = {"exit_code": result["returncode"], **observation_facts(command["command"], result)}
    return facts


def check_remaining(limits, remaining, attempts, cost):
    seconds = remaining["seconds"]
    estimate = remaining["estimated_usd"]
    if (remaining["requests"] != max(0, limits["step_limit"] - attempts)
            or not 0 <= seconds <= limits["wall_time_limit_seconds"]
            or (cost is None) != (estimate is None)
            or (cost is not None and not isclose(estimate, max(0, limits["cost_limit"] - cost), abs_tol=1e-12))):
        raise ValueError("Inconsistent remaining budget")


def replay(directory, plan, *, attempts=None, actions=None, trajectory=None):
    """Rebuild every state without trusting saved conclusions. Old logs have no tree versions."""
    effort = plan.get("mode") == "effort"
    environment = read(directory / "environment.json")
    initial = read(directory / "initial_workspace.json")["workspace"] if effort else {}
    session = read(directory / "result.json")["session"]
    tracker = ProgressTracker(session, environment, initial, targets=plan.get("public_targets", {}).get(directory.name, ()))
    tests = read(directory / "agent_tests.json")
    if attempts is None:
        attempts = lines(directory / "attempts.jsonl")
    if actions is None:
        path = directory / "actions.jsonl"
        source = lines(path) if path.exists() else []
        actions = {r["calibration_id"]: r for r in source}
        if len(source) != len(actions):
            raise ValueError("Duplicate action ID")
    facts = tool_facts(trajectory or read(directory / f"{directory.name}.traj.json"))
    pending = dict(actions)
    saved = lines(directory / "progress.jsonl") if effort else []
    if effort and len(saved) != len(attempts):
        raise ValueError("Missing progress records")
    rows = []
    cursor = 0
    cost = 0.
    for number, a in enumerate(attempts, 1):
        key = a["calibration_id"]
        event = pending.pop(key, None)
        runs = []
        workspace = None
        if event is not None:
            event = dict(event)
            observed = facts.pop(key, None)
            if observed:
                if any(event.get(k) != v for k, v in observed.items() if effort or k == "exit_code"):
                    raise ValueError(f"Conflicting tool evidence at {key}")
                event.update(observed)
            elif effort and not (event.get("submitted") or event.get("exception")):
                raise ValueError(f"Missing tool observation at {key}")
            if effort:
                workspace = event["workspace"]
                span = event["test_slice"]
                if span is None:
                    runs = None
                else:
                    start, end = span
                    if start != cursor or not start <= end <= len(tests):
                        raise ValueError("Shifted or duplicated test records")
                    runs = tests[start:end]
                    cursor = end
            else:
                # A step number alone is insufficient for a current-version pass.
                runs = [s for s in tests if s.get("step") == str(a["step"])]
        budget = None
        if effort:
            estimate = a.get("estimate")
            cost = None if cost is None or estimate is None else cost + estimate
            budget = saved[number - 1]["remaining"]
            check_remaining(plan["limits"], budget, number, cost)
        row = tracker.observe(a, action=event, workspace=workspace, sessions=runs, budget=budget)
        if effort:
            original = saved[number - 1]
            ms = original["capture_ms"]
            if not isfinite(ms) or ms < 0 or dict(row, capture_ms=ms) != original:
                raise ValueError(f"Replayed progress differs at {key}")
            row = original
        rows.append(row)
    if pending or facts or (effort and cursor != len(tests)):
        raise ValueError("Orphaned action, test or observation")
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--group", help="One strategy/repeat label, or native/text in a protocol calibration")
    parser.add_argument("--details", action="store_true", help="Emit one local JSON line per attempt")
    args = parser.parse_args(argv)
    plan = read(args.root / "manifest.json")
    if args.group and args.group not in plan["groups"]:
        parser.error("Unknown group")
    for group in [args.group] if args.group else plan["groups"]:
        for iid in plan["instance_ids"]:
            rows = replay(args.root / group / iid, plan)
            if args.details:
                for r in rows:
                    print(json.dumps(dict(group=group, instance_id=iid, **r)))
            else:
                print(json.dumps(dict(group=group, instance_id=iid, attempts=len(rows),
                                      versioned=sum(r["version"] is not None for r in rows),
                                      events=Counter(r["kind"] for r in rows))))


if __name__ == "__main__":
    main()
