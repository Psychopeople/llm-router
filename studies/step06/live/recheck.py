"""Recompute token charges, cohort summaries and paired comparisons from the shareable tables."""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import sys

from .campaign import cohorts
from .compare import compare, require, table
from .design import ARMS


def read_csv(p):
    with p.open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def key(r):
    return (r["issue"], r["arm"], int(r["iteration"]))


def decode(r):
    def value(k, v):
        if k in ("arm", "issue", "status", "patch", "problem", "host"):
            return v
        if v in ("True", "False"):
            return v == "True"
        if k in ("probe_ms", "preview_ms", "seconds"):
            return float(v)
        return int(v)
    return {k: value(k, v) for k, v in r.items()}


def bill(e):
    if e["detail"] == "transport":
        require(e["nano"] == "" and e["status"] == "500", "Wrong interruption")
        return {"unknown": 1, "calls": 1}
    require(e["status"] == "200", "Unexpected response")
    data = {k: int(e[k]) for k in ("prompt", "cached", "writes", "extended", "output", "reasoning", "nano")}
    p, c, w, x, o, r, n = data.values()
    require(min(data.values()) >= 0 and p >= c+w and w >= x and o >= r, "Invalid tokens")
    require(n == 100*(p-c-w)+10*c+125*(w-x)+250*x+500*o, "Invalid price")
    return dict(data, calls=1, **{e["effort"]: 1})


def recheck(path):
    report = json.loads((path/"final_info.json").read_text(encoding="utf8"))
    plan = json.loads(Path(__file__).with_name("plan.json").read_text(encoding="utf8"))
    rows = list(map(decode, read_csv(path/"episodes.csv")))
    events = read_csv(path/"events.csv")
    tests = read_csv(path/"checks.csv")
    test_map = {key(t): t for t in tests}
    charges = defaultdict(Counter)
    require(len(events) == len({e["request"] for e in events}), "Duplicate receipt")
    for e in events:
        charges[key(e)].update(bill(e))
    require(len(test_map) == len(tests) == len(rows) == len(set(map(key, rows))), "Duplicate episode")
    for row in rows:
        check = test_map[key(row)]
        require(check["patch"] == row["patch"] and check["resolved"] == str(row["resolved"]), "Wrong grade")
        if row["submitted"]:
            counts = [tuple(map(int, check[t].split("/"))) for t in ("FAIL_TO_PASS", "PASS_TO_PASS")]
            require(all(0 <= a <= b and b > 0 for a, b in counts) and all(a == b for a, b in counts) == row["resolved"],
                    "Wrong tests")
        else:
            require(not row["resolved"] and check["outcome"] == "empty", "Wrong empty grade")
        c = charges.pop(key(row))
        for k in ("prompt", "cached", "writes", "extended", "output", "reasoning", "nano",
                  "calls", "unknown", "low", "medium", "high"):
            require(c[k] == row[k], "Wrong event totals")
    require(not charges, "Unassigned receipt")
    groups, outlay = cohorts(rows)
    require(set(table(groups["first"])) == {x["issue"] for x in plan["cases"]}, "Unexpected population")
    ledger = dict(episodes=len(rows), calls=len(events), known_nano=sum(r["nano"] for r in rows),
                  missing=sum(r["unknown"] for r in rows))
    require(ledger == report["ledger"] and outlay == report["outlay"], "Wrong expenditure")
    for name, group in groups.items():
        require(compare(group) == report[name], "Different summary")
    pairs = read_csv(path/"pairs.csv")
    paired = table(groups["complete"])
    require(len(pairs) == len({(r["issue"], r["arm"]) for r in pairs}) == len(paired)*(len(ARMS)-1), "Missing pair")
    for r in pairs:
        block = paired[r["issue"]]
        a, b = block["base"], block[r["arm"]]
        require(r["arm"] in ARMS[1:] and a["nano"]-b["nano"] == int(r["saving_nano"])
                and a["calls"]-b["calls"] == int(r["fewer_calls"])
                and b["resolved"]-a["resolved"] == int(r["pass_change"]), "Wrong paired difference")
    return ledger


if __name__ == "__main__":
    print(recheck(Path(sys.argv[1])))
