"""Strict reconciliation of the pilot. Local input files only. No API requests."""
from collections import Counter
import csv
import gzip
import inspect
import json
from math import isclose
import sys


import audit_tests
from dynamic import audit as raw
from policy06 import fleet
from policy06.metrics import read
from .decision import select
from .plan import ARMS, CACHE, CASES, HERE, INDICES, QUEUES, ROOT, RUN

check = raw.check
KEYS = "solved calls prompt hit write long output reasoning missing nano low medium high up down retry".split()


def load(path):
    data = path.read_bytes()
    if path.suffix == ".gz":
        data = gzip.decompress(data)
    return json.loads(data, object_pairs_hook=audit_tests.unique)


def reconcile(data, final):
    # Keep every 004 accounting, verdict and wire-history check. The three
    # direct selectors can jump two rungs. The control is still adjacent only.
    namespace = dict(vars(raw), RUN=RUN, CACHE=CACHE, QUEUES=QUEUES, ARMS=ARMS, INDICES=INDICES)
    code = fleet.replace_once(inspect.getsource(raw.episode), "abs(delta)<=1",
                              'abs(delta)<=(1 if arm=="bidir" else 2)')
    code += "\n" + fleet.replace_once(inspect.getsource(raw.audit), "len(g)==50",
                                      "set(g)==set(INDICES)")
    exec(compile(code, "<004 scoped to 008>", "exec"), namespace)
    return namespace["audit"](data, final)


def validate(choice, task, old):
    arm = choice["policy"]
    rid, ev = choice["calibration_id"], choice["evidence"]
    step, effort = choice["step"], choice["effort"]
    if arm == "bidir":
        if ev["kind"] == "tools":
            g = choice["guard"]
            check(g["official"] == choice["utility"]["chosen"] and
                  choice["utility"]["steps"][g["applied"]]["effort"] == effort, rid+" guard")
            if g["applied"] == "down":
                check(g["pending_tests"] == 0 and all(not c["barrier"] for c in ev["calls"])
                      and g["signal"] in {"passed_test", "checked_patch", "distinct_reads"}
                      and g["down_gain_micro_usd"] >= g["margin_micro_usd"], rid+" release")
        return
    check((arm, step, task) == (ev["selector"], ev["step"], ev["task"]), rid+" step")
    if ev["kind"] != "tools":
        check(effort == old and choice["direct"] is None, rid+" retry")
        return
    level, trace = select(arm, task, step, ev["prompt"] + ev["output"])
    check(level == effort, rid+" policy")
    for key, val in trace.items():
        got = choice["direct"][key]
        if isinstance(val, list):
            check(len(got) == len(val) and all(isclose(x, y, rel_tol=1e-12) for x, y in zip(got, val)), rid+key)
        else:
            check(got == val, rid+key)


def write(name, rows):
    with (HERE/name).open("w", encoding="utf8", newline="") as f:
        out = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        out.writeheader()
        out.writerows(rows)


def export(data, groups, events):
    headers, extras, traces = {}, {}, {}
    archive = {int(r["index"]):r for r in read(ROOT/"survey/openings.csv") if r["arm"] == "session"}
    for node, doc in enumerate(data):
        check(not doc.get("interruptions"), "unexpected interruption")
        replay = load(CACHE/f"{node}.replay.json")
        for x in load(CACHE/f"{node}.headers.json"):
            pair = x["arm"], x["index"]
            check(pair not in headers and x["node"] == node and x["index"] in QUEUES[node], pair)
            headers[pair] = x
            for key in ("image_sha256", "system_sha256", "normalized_sha256", "settings_sha256"):
                check(x[key] == archive[x["index"]][key], (pair, key))
        for arm, tasks in doc["exported"].items():
            for task, v in tasks.items():
                row = v["row"]
                i = row["index"]
                h = headers[arm, i]
                check((h["session"], h["first_id"]) == (row["session"], row["ids"][0])
                      and task == CASES[i]["id"], (arm, i))
                extras[arm, i] = dict(task=task, node=node, session=row["session"], verdict=v["result"],
                                     passed=v["passed"], required=v["required"], patch=v["patch"],
                                     status=row["status"], seconds=row["seconds"], verify_s=row["verify_s"])
                old = "low"
                for choice in v["choices"]:
                    rid = choice["calibration_id"]
                    check(replay.pop(rid) == [arm, task, choice["effort"], choice["input_sha256"]], rid)
                    validate(choice, task, old)
                    old = choice["effort"]
                    traces[rid] = choice
        check(not replay, "orphan replay")
    check(headers.keys() == extras.keys(), "unpaired generation")
    pairs, steps = [], []
    for i in INDICES:
        for key in ("opening_sha256", "system_sha256", "settings_sha256", "image_sha256", "kernel"):
            check(len({headers[a, i][key] for a in ARMS}) == 1, (i, key))
        check(len({headers[a, i]["session"] for a in ARMS}) == len(ARMS), (i, "session"))
        for arm in ARMS:
            s = groups[arm][i]
            pairs.append(dict(index=i, arm=arm, **extras[arm, i], **{k:s[k] for k in KEYS},
                              usd=f"{s['nano']/1e9:.9f}"))
    for event in sorted(events, key=lambda r:(r["index"], r["arm"], r["step"], r["attempt"])):
        row = event.copy()
        choice = traces.pop(row["request_id"])
        info = choice.get("direct") or {}
        for field in ("issues", "tests"):
            row[field] = "|".join(row[field])
        counts = row.pop("counts")
        row.update({k:counts[k] for k in "prompt hit write long output reasoning missing nano".split()})
        row.update(usd=f"{counts['nano']/1e9:.9f}", draw=info.get("draw"),
                   signal=choice.get("guard", {}).get("signal"))
        for key in ("selection", "objective_micro", "cost_micro"):
            for j, level in enumerate(("low", "medium", "high")):
                row[key+"_"+level] = info[key][j] if info else None
        steps.append(row)
    check(not traces, "orphan choices")
    write("openings.csv", [headers[a,i] for i in INDICES for a in ARMS])
    write("pairs.csv", pairs)
    write("steps.csv", steps)


if __name__ == "__main__":
    final = "--final" in sys.argv
    data = [load(CACHE/f"{i}.json.gz") for i in range(5)]
    print("gateway", Counter(r["status_code"] for r in data[0]["routing"]), "retransmissions",
          len(data[0]["redeliveries"]))
    groups, events = reconcile(data, final)
    for arm, group in groups.items():
        t = sum(group.values(), Counter())
        print(arm, t["solved"], "/", len(group), "calls", t["calls"], "USD", t["nano"]/1e9,
              "low med high", t["low"], t["medium"], t["high"], "moves", t["up"], t["down"])
    if final:
        export(data, groups, events)
