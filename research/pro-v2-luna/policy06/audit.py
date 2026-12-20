"""Reconcile first verdicts, wire history, actual billing and offline replay."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
import gzip
import json
import sys
from unittest.mock import patch

import audit_tests
from dynamic import audit as raw
from .fleet import (HERE, ROOT, base, RUN, CACHE, QUEUES, ARMS,
                    FROZEN, ROUTER_SHA, PRIOR_SHA, CASES_SHA, PINS_SHA)
from .simple import LEVELS, next_level

check = audit_tests.check
FILTERS = {"search_error", "lookup_error", "search_miss", "shell_syntax"}


def replay(i):
    blob = base.remote(i, f"cd {RUN};python3 -B -", (HERE/"replay.py").read_bytes())
    data = json.loads(blob, object_pairs_hook=audit_tests.unique)
    (CACHE/f"{i}.replay.json").write_bytes(blob)
    print("Replay", i, len(data), flush=True)


def collect():
    return [json.loads(gzip.decompress((CACHE/f"{i}.json.gz").read_bytes()), object_pairs_hook=audit_tests.unique)
            for i in range(5)]


def validate(choice, replayed, old):
    rid = choice["calibration_id"]
    check(choice["input_sha256"] == replayed["digest"] and choice["effort"] == replayed["effort"]
          and replayed["previous_policy"] in LEVELS and replayed["raw_current"] in LEVELS, rid+" replay")
    effort = choice["effort"]
    calls = choice["evidence"]["calls"]
    issues = [c["issue"] for c in calls]
    prior = [c.get("original_issue", c["issue"]) for c in calls]
    changes = [i for i, j in zip(issues, prior) if i != j]
    check(changes == replayed["changes"] and choice["failures"] == issues.count("error"), rid+" evidence")
    if choice["policy"] == "C":
        check(not changes and effort == next_level(old, issues), rid+" C")
    else:
        check(choice["policy"] == "E" and all("original_issue" in c for c in calls), rid+" E")
        check(all(i == j or (j == "error" and i in FILTERS and not c["test_runner"]
                  and c["returncode"] in (1, 2)) for i, j, c in zip(issues, prior, calls)), rid+" E refinement")
        if choice["evidence"]["kind"] == "tools":
            check("utility" in choice, rid+" E utility")
    check(bool(changes) or replayed["raw_current"] == effort, rid+" control")
    return dict(original_issues="|".join(prior), issues="|".join(issues), filtered="|".join(changes),
                original_effort=replayed["previous_policy"], original_current=replayed["raw_current"])


def audit(data, final):
    for path, digest in ((FROZEN/"router", ROUTER_SHA), (FROZEN/"prior.json", PRIOR_SHA),
                         (ROOT/"cases.json", CASES_SHA), (ROOT/"pins.json", PINS_SHA)):
        check(sha256(path.read_bytes()).hexdigest() == digest, str(path))
    # Only the archived run has this documented timeout. Other runs require all 100 verdicts.
    deadline = final and RUN == "policy06"
    if final:
        check(len(data) == len(QUEUES), "unexpected node count")
    # Scope the old auditor's identifiers to this dataset. Its rates and all receipt checks stay intact.
    with patch.multiple(raw, RUN=RUN, QUEUES=QUEUES, ARMS=ARMS, CACHE=FROZEN):
        groups, events = raw.audit(data, final and not deadline)
    if not final:
        return groups, events, {}
    extras = {}
    if deadline:
        from .deadline import supplement
        extras['C',20] = supplement(data, groups, events)
    evidence = {}
    for node, doc in enumerate(data):
        ids = raw.unique_id(json.loads((CACHE/f"{node}.replay.json").read_bytes(),
                                       object_pairs_hook=audit_tests.unique), "request_id")
        for arm, cases in doc["exported"].items():
            for task, v in cases.items():
                if 'row' in v:
                    row = v["row"]
                    k = arm, row["index"]
                    extras[k] = dict(task=task, node=node, session=row["session"], verdict=v["result"],
                                     passed=v["passed"], required=v["required"], patch=v["patch"],
                                     status=row["status"], seconds=row["seconds"], verify_s=row["verify_s"])
                old = "low"
                for choice in v["choices"]:
                    rid = choice["calibration_id"]
                    evidence[rid] = validate(choice, ids.pop(rid), old)
                    old = choice["effort"]
        check(not ids, f"unmatched replay on node {node}")
    for i in range(50):
        a, b = (extras[arm, i] for arm in ARMS)
        check(a["node"] == b["node"] and a["task"] == b["task"] and a["session"] != b["session"], f"pair {i}")
    for row in events:
        row.update(evidence.pop(row["request_id"]))
    check(not evidence, "unmatched replay")
    return groups, events, extras


def write_csv(name, rows):
    with (HERE/name).open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def export(groups, events, extras):
    keys = "solved calls prompt hit write long output reasoning missing nano low medium high up down retry".split()
    rows = []
    for i in range(50):
        for arm in ARMS:
            s = groups[arm][i]
            rows.append(dict(index=i, arm=arm, **extras[arm, i], **{k: s[k] for k in keys}, usd=f"{s['nano']/1e9:.9f}"))
    write_csv("pairs.csv", rows)
    steps = []
    for v in sorted(events, key=lambda x: (x["index"], x["arm"], x["step"], x["attempt"])):
        row = v.copy()
        counts = row.pop("counts")
        row["tests"] = "|".join(row["tests"])
        row.update({k: counts[k] for k in "prompt hit write long output reasoning missing nano".split()})
        row["usd"] = f"{row['nano']/1e9:.9f}"
        steps.append(row)
    write_csv("steps.csv", steps)


def main():
    if "--replay" in sys.argv:
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(replay, range(5)))
    final = "--final" in sys.argv
    data = collect()
    groups, events, extras = audit(data, final)
    for arm, records in groups.items():
        counts = sum(records.values(), Counter())
        print(arm, counts["solved"], "/", len(records), counts["calls"], counts["nano"]/1e9,
              "up/down", counts["up"], counts["down"])
    print("gateway", Counter(x["status_code"] for x in data[0]["routing"]),
          "redelivered", len(data[0]["redeliveries"]), "archived", sum(len(x["interruptions"]) for x in data))
    if final:
        export(groups, events, extras)


if __name__ == "__main__":
    main()
