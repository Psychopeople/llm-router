"""Offline only. Select on observed prefixes, never infer counterfactual cost or success."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from .api import Group, RouterState
from .mock import Cycle
from .observe import History, analyze
from .report import records, require
from .run import read


def demo():
    # No dynamic imports from external configuration in this offline demo.
    group = Group(dict(group="cycle", mode="external_step", router={"factory":__package__+".mock:Cycle"}))
    select = group.session()
    efforts = []
    for i in range(3):
        state = RouterState(experiment_id="demo", group="cycle", session_id="demo-1", instance_id="example",
            step=i+1, attempt=1, request_id=f"demo-{i+1}", problem_statement="Example", messages=[],
            recent_tool_calls=[], recent_tool_results=[], modified_files=[], error_history=[], test_results=[],
            progress=None, previous_effort=efforts[-1]["effort"] if i else None, previous_usage=None,
            cache_statistics={}, remaining_budget=.1, remaining_steps=30-i, remaining_seconds=1800,
            effort_history=list(efforts))
        decision = select.select(state)["decision"]
        efforts.append(dict(effort=decision["effort"], request_id=state.request_id))
    return efforts


def replay(root):
    receipts = {r["calibration_id"]: r for r in records(root/"deepswe/fleet/routing.jsonl")}
    totals = Counter()
    router = Cycle()
    paths = sorted(root.glob("llm-router-*/runs/*/*/*.traj.json"))
    require(paths, "no trajectories")
    for path in paths:
        folder = path.parent
        messages = read(path)["messages"]
        options = read(folder/"options.json")
        attempts, progress = records(folder/"attempts.jsonl"), records(folder/"progress.jsonl")
        task = messages[1]["content"].split("description:\n", 1)[1].rsplit("\n</pr_description>", 1)[0]
        require(sha256(task.encode()).hexdigest() == options["problem"], str(path))
        history, efforts, calls = History(), [], []
        last = usage = None
        cache = dict(read_tokens=0, write_tokens=0, last_read=None, last_write=None)
        budget = dict(requests=30, seconds=1800, estimated_usd=.10)
        index = 2
        for attempt, p in zip(attempts, progress, strict=True):
            # From the current attempt use only preassigned correlation fields.
            key = attempt["calibration_id"]
            state = RouterState(experiment_id="wide-replay", group=folder.parent.name,
                session_id=options["session"], instance_id=folder.name,
                step=attempt["step"], attempt=attempt["attempt"], request_id=key,
                problem_statement=task, messages=messages[:index], recent_tool_calls=calls,
                recent_tool_results=history.recent, modified_files=last["paths"] if last else [],
                error_history=history.errors.copy(), test_results=history.results(last["version"] if last else None),
                progress=last, previous_effort=efforts[-1]["effort"] if efforts else None,
                previous_usage=usage, cache_statistics=cache.copy(), remaining_budget=budget["estimated_usd"],
                remaining_steps=budget["requests"], remaining_seconds=budget["seconds"],
                effort_history=efforts.copy())
            require(not any(m.get("extra", {}).get("calibration_id") == key or m["role"] == "exit"
                            for m in state.messages), key)
            totals[router.decide(state).effort] += 1
            totals["requests"] += 1
            # Reveal only this observed response and the subsequent actually executed tools.
            a = messages[index]
            receipt = receipts[key]
            require(a["role"] == "assistant" and a["extra"]["calibration_id"] == p["calibration_id"] == key
                    and receipt["session_id"] == state.session_id and receipt["status_code"] == 200
                    and attempt["outcome"] == "action" and receipt["estimated_cost_usd"] == attempt["estimate"], key)
            index += 1
            calls, results = a["tool_calls"], []
            totals["multi_call_requests"] += len(calls) > 1
            for call in calls:
                m = messages[index]
                if m["role"] == "exit":
                    break
                require(m["role"] == "tool" and m["tool_call_id"] == call["id"], key)
                index += 1
                cmd = json.loads(call["function"]["arguments"])["command"]
                extra = m["extra"]
                raw, code = extra["raw_output"], extra["returncode"]
                facts = analyze(cmd, raw, code, extra.get("exception_info"))
                results.append(dict(command=cmd, output=raw, tool_call_id=call["id"], returncode=code, **facts))
            totals["tool_returns"] += len(results)
            history.add(attempt["step"], results, p)
            last, budget = p, p["remaining"]
            usage = {k: receipt.get(k) for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens",
                      "cached_tokens", "cache_write_tokens", "cache_write_12h_tokens", "uncached_tokens")}
            cache["read_tokens"] += usage["cached_tokens"] or 0
            cache["write_tokens"] += usage["cache_write_tokens"] or 0
            cache.update(last_read=usage["cached_tokens"], last_write=usage["cache_write_tokens"])
            efforts.append(dict(request_id=key, step=state.step, attempt=state.attempt,
                                effort=receipt["target_effort"], status="completed", committed=True))
        require(index == len(messages)-1 and messages[index]["role"] == "exit", str(path))
        totals["episodes"] += 1
    return dict(totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshots", type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(args.snapshots) if args.snapshots else demo(), indent=2))
