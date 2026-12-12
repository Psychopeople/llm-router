"""Export an audit companion. Never expose raw commands, observations, agent text or credentials."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re

from training.effort_pilot.export import TOKENS
from training.effort_pilot.prepare import check, read, rows, write, fingerprint
from .design import plan_at
from .ledger import audit
from .score import export


def failures(folder):
    actions = folder/"actions.jsonl"
    if not actions.exists():
        return []
    events = rows(actions)
    messages = read(folder/"trajectory.json")["messages"]
    info = {}
    for previous, msg in zip(messages, messages[1:]):
        if previous["role"] == "assistant" and msg["role"] == "tool":
            key = previous["extra"].get("calibration_id")
            info[key] = msg["extra"].get("exception_info") or ""
    results = []
    for a in events:
        if not a.get("exception"):
            continue
        key = a["calibration_id"]
        check(info.get(key), "Tool exception has no paired receipt")
        timeout = re.search(r"timed out after ([0-9.]+) seconds", info[key].lower())
        results.append(dict(key=key, timeout_seconds=float(timeout.group(1)) if timeout else None,
                            action_ms=a["action_ms"], exit_code=a["exit_code"]))
    return results


def companion(root, name):
    job = root/"jobs"/name
    gen = audit(job)
    check(gen == read(job/"generated.json"), "Generation audit changed")
    case = gen["case"]
    cohort = read(job/"points.json")
    payload = read(root/"dataset"/case["split"]/(name+".json"))
    check(payload == export(job,cohort,gen), "Labels changed")
    trunk = job/"trunk"
    batch = job/"batches"/name
    logs = {r["calibration_id"]:r for r in rows(batch/"routing.jsonl")}
    anchor = []
    for a in rows(trunk/"attempts.jsonl"):
        key = a["calibration_id"]
        log = logs[key]
        resp = read(batch/"wire"/(key+".response.json"))
        anchor.append(dict(request=key, step=a["step"], attempt=a["attempt"], target="medium", **resp,
                           estimate=a["estimate"], **{k:log[k] for k in TOKENS}))
    status = read(trunk/"end.json")
    arms = {}
    for s in payload["samples"]:
        p,e = s["point"],s["effort"]
        base = job/"results"/p/e
        res = read(base/"result.json")
        arms[p+"/"+e] = dict(seconds=res["duration_s"], exceptions=failures(base))
    ready = read(root/"checks"/name/"ready.json")
    item = dict(job=name, digest=payload["digest"], image=ready["image"],
                base=ready["environment"]["base_commit"], public_tests=ready["executed"],
                anchor=anchor, end=status, exceptions=failures(trunk), arms=arms)
    return item


def main():
    os.umask(0o077)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path,required=True)
    ap.add_argument("--jobs", nargs="+", required=True)
    args = ap.parse_args()
    root = args.root.resolve()
    plan = plan_at(root)
    for name in args.jobs:
        check(name in plan["cases"], "Job outside the plan")
        data = companion(root,name)
        part = read(root/"jobs"/name/"generated.json")["case"]["split"]
        folder = root/"dataset/diagnostics"/part
        folder.mkdir(parents=True,exist_ok=True)
        out = folder/(name+".json")
        if out.exists():
            check(read(out) == data,"Changed diagnostics")
        else:
            write(out, data)
        print("AUDITED",name,fingerprint(data)[:12], "tools", len(data["exceptions"]),
              sum(len(row["exceptions"]) for row in data["arms"].values()),flush=True)


if __name__ == "__main__":
    main()
