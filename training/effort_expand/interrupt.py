"""Seal an ungraded first triple interrupted by an unmetered HTTP 400. No inference, replay or labels."""
from __future__ import annotations

import argparse
from math import fsum
import os
from pathlib import Path

from training.effort_pilot.collect import session
from training.effort_pilot.export import TOKENS, recost
from training.effort_pilot.prepare import check, fingerprint, read, rows, write
from .design import RESERVE, assignment, point_key


def totals(receipts):
    return dict(calls=len(receipts), usd=fsum(a["estimate"] for a in receipts if a["estimate"] is not None))


def verify(doc, plan, replacement=None):
    """Keep the unknown charge separate from the known token estimate, with extra headroom."""
    c, receipts = doc["case"], doc["receipts"]
    check(c == assignment(plan["cases"][c["job"]],c["slot"]) and doc["plan"] == fingerprint(plan)
          and doc["kind"] == "unmetered_http_400" and doc["withheld_usd"] == RESERVE
          and doc["digest"] == fingerprint(receipts) and doc["total"] == totals(receipts),
          "Invalid interruption summary")
    if replacement is not None:
        check(replacement["planned"] == "reserve" and replacement["serial"] == c["serial"]
              and replacement["split"] == c["split"] and replacement["iid"] != c["iid"],
              "Wrong replacement slot")
    order = c["order"]["early"][0]
    anchor = [a for a in receipts if a["arm"] == "trunk"]
    arms = list(dict.fromkeys(a["arm"] for a in receipts if a["arm"] != "trunk"))
    check(arms and arms == order[:len(arms)] and doc["finished_unpaired"] == arms[:-1]
          and doc["anchor"] == totals(anchor) and anchor
          and len({a["request"] for a in receipts}) == len(receipts), "Invalid incomplete triple")
    start = c.get("window",[2])[0]+1
    check([a["arm"] for a in receipts] == sorted([a["arm"] for a in receipts],key=["trunk",*order].index),
          "Changed arm order")
    steps = {"trunk":1, **dict.fromkeys(arms,start)}
    for i,a in enumerate(receipts):
        arm = a["arm"]
        target = arm if arm != "trunk" and steps[arm] == start else "medium"
        check(a["attempt"] == 1 and a["step"] == steps[arm] <= 30 and a["target"] == target,
              "Wrong interruption step")
        steps[arm] += 1
        if i == len(receipts)-1:
            check(a["status"] == 400 and a["estimate"] is None and all(a[k] is None for k in TOKENS)
                  and a["reported_effort"] is None and a["reported_model"] is None, "Not an unmetered rejection")
        else:
            check(a["status"] == 200 and a["reported_effort"] in (None,target)
                  and a["reported_model"] in (None,plan["model"]) and a["estimate"] is not None
                  and abs(recost(a)-a["estimate"]) < 1e-10, "Undocumented cost before interruption")
    return doc


def audit_failure(job):
    from .extension import for_job
    from .ledger import attempts
    plan = for_job(job.parents[1],job.name)
    launch = read(job/"launch.json")
    case = launch["case"]
    check(case["job"] == job.name and launch["spec"] == fingerprint(read(job/"manifest.json"))
          and not (job/"generated.json").exists() and not (job/"scores").exists()
          and not list(job.glob("results/*/matched.json")), "Refuse to exclude a paired or graded job")
    pid = point_key(job.name,"early",1)
    point = read(job/"points.json")[pid]
    batch = job/"batches"/job.name
    log = rows(batch/"routing.jsonl")
    calls = attempts(job)
    ids = {a["calibration_id"] for a in calls}
    check(len(ids) == len(calls) == len(log) and ids == {r["calibration_id"] for r in log},
          "Unmatched interrupted attempts")
    for kind in ("request","response"):
        check(ids == {f.name.split(".")[0] for f in (batch/"wire").glob("*."+kind+".json")},
              "Missing interrupted wire receipts")
    attempts_by_id = {a["calibration_id"]:a for a in calls}
    routes = {session(job,pid,e):e for e in point["order"]}
    routes[session(job,"trunk","medium")] = "trunk"
    receipts = []
    for i,r in enumerate(log):
        key = r["calibration_id"]
        a = attempts_by_id[key]
        req = read(batch/"wire"/(key+".request.json"))
        resp = read(batch/"wire"/(key+".response.json"))
        check(req["session"] == r["session_id"] == a["session"] and req["model"] == plan["model"]
              and req["target"] == r["profile"] == r["target_effort"]
              and not r["handoff_triggered"] and not r["masked_until_index"]
              and resp["status"] == r["status_code"] == r["http_status_code"]
              and a["step"] == r["step_index"] and a["attempt"] == r["attempt_index"]
              and r["estimated_cost_usd"] == a.get("estimate"), "Interrupted wire mismatch")
        if i == len(log)-1:
            check(a["outcome"] == "error" and a["error_class"] == "BadRequestError"
                  and a["http_status"] == 400, "Unexpected terminal event")
        else:
            check(a["outcome"] == "action", "Unexpected earlier error")
        receipts.append(dict(request=key,arm=routes[req["session"]],target=req["target"],step=a["step"],
                             attempt=a["attempt"],estimate=a.get("estimate"),**resp,**{k:r[k] for k in TOKENS}))
    finished = [e for e in point["order"] if (job/"results"/pid/e/"result.json").is_file()]
    check(len(finished) == len(list(job.glob("results/*/*/result.json"))), "Other completed arms")
    total = totals(receipts)
    doc = dict(kind="unmetered_http_400",case=case,plan=launch["plan"],receipts=receipts,
               digest=fingerprint(receipts),total=total,withheld_usd=RESERVE,finished_unpaired=finished,
               anchor=totals([a for a in receipts if a["arm"] == "trunk"]),
               cumulative={k:total[k]+launch["prior"][k] for k in total})
    return verify(doc,plan)


def sealed(job):
    doc = audit_failure(job)
    check(doc == read(job/"interruption.json"), "Changed interruption record")
    return doc


if __name__ == "__main__":
    import fcntl
    from .preflight import ready
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root",required=True,type=Path)
    cli.add_argument("--job",required=True)
    cli.add_argument("--seal",action="store_true")
    args = cli.parse_args()
    root = args.root.resolve()
    check(args.job.startswith("G") and args.job[1:].isdigit() and len(args.job)==4, "Bad job name")
    job = root/"jobs"/args.job
    with (root/"collect.lock").open("a") as gen, (root/"grade.lock").open("a") as grade:
        for file in (gen,grade):
            fcntl.flock(file,fcntl.LOCK_EX | fcntl.LOCK_NB)
        event = audit_failure(job)
        check(event["case"] == ready(root,args.job)["case"], "Wrong environment")
        print("EXCLUDED",args.job,event["total"],"unpaired",event["finished_unpaired"],
              "additional reserve",event["withheld_usd"],fingerprint(event))
        if args.seal:
            write(job/"interruption.json",event)
