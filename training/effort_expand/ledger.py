"""Lock-independent checks for the single-writer campaign ledger."""
from __future__ import annotations

import math
from pathlib import Path
import shutil

from training.effort_pilot.collect import session
from training.effort_pilot.export import assemble_points, recost
from training.effort_pilot.prepare import check, fingerprint, read, rows, write
from .design import CALL_LIMIT, COST_LIMIT, RESERVE, assignment
from .extension import for_job
from .interrupt import sealed
from .storage import minimum


def attempts(job):
    files = [job/"trunk/attempts.jsonl", *(job/"results").glob("*/*/attempts.jsonl")]
    return [a for file in files if file.exists() for a in rows(file)]


def consumed(records):
    values = [r.get("estimate") for r in records]
    check(all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values),
          "Unpriced or non-finite generation")
    return dict(calls=len(values), usd=math.fsum(values))


def guard(job, previous, *, serial_large=False):
    now = consumed(attempts(job))
    check(previous["calls"] + now["calls"] < CALL_LIMIT and previous["usd"] + now["usd"] + previous.get("withheld_usd",0.) < COST_LIMIT - RESERVE,
          "Campaign spending threshold reached")
    required = minimum(job.parent,1450) if serial_large else 1450
    check(shutil.disk_usage(job.parent).free >= required*1024**2, "Low disk space")


def earlier(root, current, case):
    previous = dict(calls=0, usd=0.)
    seen = {case["serial"]}
    for other in sorted((root/"jobs").glob("G*")):
        if other == current:
            continue
        if (other/"interruption.json").is_file():
            event = sealed(other)
            previous["withheld_usd"] = previous.get("withheld_usd",0.) + event["withheld_usd"]
            for k,v in event["total"].items():
                previous[k] += v
            if event["case"]["serial"] == case["serial"]:
                check(case["planned"] == "reserve", "Reuse of interrupted slot")
            continue
        settled = read(other/"generated.json")
        key = settled["case"]["serial"]
        check(key not in seen and other.name == settled["case"]["job"], "Duplicate or renamed campaign slot")
        seen.add(key)
        totals = consumed(attempts(other))
        check(totals == settled["total"], "Changed past metering")
        for k in ("calls","usd"):
            previous[k] += totals[k]
    return previous


def audit(job):
    """Reconcile the trunk, each arm, every wire receipt, and the gateway ledger before labels."""
    root = job.parents[1]
    plan = for_job(root,job.name)
    spec = read(job/"manifest.json")
    launch = read(job/"launch.json")
    case = launch["case"]
    check(case == assignment(plan["cases"][job.name], case["slot"]) and launch["plan"] == fingerprint(plan)
          and fingerprint(spec) == launch["spec"], "Plan drift")
    cohort = read(job/"points.json")
    sample = assemble_points(job, cohort, cohort.keys(), False)
    calls = attempts(job)
    batch = job/"batches"/job.name
    log = rows(batch/"routing.jsonl")
    records = {m["calibration_id"]:m for m in log}
    ids = {r["calibration_id"] for r in calls}
    check(len(ids) == len(calls) == len(log) and ids == set(records), "Extra or missing gateway receipt")
    for suffix in ("request", "response"):
        check(ids == {p.name.split(".")[0] for p in (batch/"wire").glob("*."+suffix+".json")},
              "Extra or missing wire receipt")
    trunk = rows(job/"trunk/attempts.jsonl")
    for a in trunk:
        key = a["calibration_id"]
        r = records[key]
        out = read(batch/"wire"/(key+".request.json"))
        resp = read(batch/"wire"/(key+".response.json"))
        check(out["session"] == r["session_id"] == a["session"] == session(job, "trunk", "medium")
              and out["target"] == r["target_effort"] == r["profile"] == "medium"
              and not r["masked_until_index"] and not r["handoff_triggered"]
              and a["step"] == r["step_index"] and a["outcome"] in ("action", "format_error")
              and resp["reported_effort"] in (None, "medium") and resp["status"] == r["status_code"] == 200
              and abs(recost(r)-a["estimate"]) < 1e-10 and abs(recost(r)-r["estimated_cost_usd"]) < 1e-10,
              "Wrong or mispriced anchor")
    total = consumed(calls)
    check(len(trunk) + sum(r["calls"] for r in sample) == total["calls"]
          and abs(consumed(trunk)["usd"] + sum(r["cost"] for r in sample) - total["usd"]) < 1e-9,
          "Unbound continuation requests")
    previous = launch["prior"]
    check(total["usd"]+previous["usd"]+previous.get("withheld_usd",0.) <= COST_LIMIT and total["calls"]+previous["calls"] <= CALL_LIMIT,
          "Exceeded campaign ceiling")
    for stage in ("early", "later"):
        peers = [s for s in sample if cohort[s["point"]]["stage"] == stage]
        if peers:
            check(len(peers) == 3*(1+(stage == case["repeat"])) and
                  len({(r["first_input"], r["snapshot"], fingerprint(r["features"])) for r in peers}) == 1,
                  "Incomplete or mismatched repeated states")
    events = []
    if case["planned"] == "reserve":
        for path in sorted((root/"jobs").glob("G*/interruption.json")):
            event = sealed(path.parent)
            if event["case"]["serial"] == case["serial"]:
                events.append(event)
    return dict(case=case, plan=fingerprint(plan), cohort=fingerprint(cohort), branches=len(sample),
                **({"interruptions":events} if events else {}),
                audited=fingerprint(sample), anchor=consumed(trunk), total=total,
                state_count=len({r["snapshot"] for r in sample}),
                cumulative={k:total[k]+previous[k] for k in total})


def settle(job):
    result = audit(job)
    write(job/"generated.json", result)
    print("GENERATED", job.name, result["branches"], result["total"], result["cumulative"], flush=True)
