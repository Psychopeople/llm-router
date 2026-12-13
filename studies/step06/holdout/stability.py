"""Compare the new holdout and the original development run, keeping their baselines separate."""
from __future__ import annotations

from collections import Counter, defaultdict
from random import Random
from pathlib import Path
from statistics import median
import json

from ..live.recheck import read_csv, decode, key, bill
from ..live.compare import compare, table, total, require
from ..live.campaign import cohorts
from ..live.design import ARMS
from .audit import paired, verify_order

HERE = Path(__file__).parent


def check(path):
    rows = list(map(decode, read_csv(path/"episodes.csv")))
    charges = read_csv(path/"events.csv")
    scores = read_csv(path/"checks.csv")
    report = json.loads((path/"final_info.json").read_bytes())
    counts = defaultdict(Counter)
    require(len(charges) == len(set(e["request"] for e in charges)), "Duplicate event")
    for e in charges:
        counts[key(e)].update(bill(e))
    require(len(rows) == len(scores) == len(counts), "Detached records")
    for row, grade in zip(rows, scores, strict=True):
        require(key(row) == key(grade) and grade["patch"] == row["patch"] and
                str(row["resolved"]) == grade["resolved"], "Judgment identity")
        if row["submitted"]:
            tests = [tuple(map(int, grade[k].split("/"))) for k in ("FAIL_TO_PASS","PASS_TO_PASS")]
            require(all(0 <= a <= b for a, b in tests) and tests[0][1] > 0 and
                    all(a == b for a, b in tests) == row["resolved"], "Coverage or grade mismatch")
        else:
            require(grade["outcome"] == "empty" and not row["resolved"], "Unsubmitted solution")
        amounts = counts.pop(key(row))
        for k in ("prompt","cached","writes","extended","output","reasoning","calls","low","medium","high","unknown","nano"):
            require(row[k] == amounts[k], "Wrong usage total")
    groups, outlay = cohorts(rows)
    ledger = dict(episodes=len(rows), calls=len(charges), known_nano=sum(x["nano"] for x in rows),
                  missing=sum(x["unknown"] for x in rows))
    require(report["ledger"] == ledger and report["outlay"] == outlay, "Incomplete bill")
    for k, group in groups.items():
        if group:
            require(compare(group) == report[k], "Summary differs")
    pairs = [{k: str(v) for k, v in x.items()} for x in paired(groups["complete"])]
    require(read_csv(path/"pairs.csv") == pairs, "Pair table differs")
    return groups["complete"], report


def by_repo(rows):
    blocks = table(rows)
    out = {}
    repos = sorted({iid.split("__")[0] for iid in blocks})
    for repo in repos:
        tasks = [block for iid, block in blocks.items() if iid.startswith(repo+"__")]
        ref = sum(x["base"]["nano"] for x in tasks)
        for k in ARMS:
            target = total([x[k] for x in tasks])
            out.setdefault(repo, {})[k] = dict(n=len(tasks), pass_count=target["resolved"], cost=target["nano"],
                calls=target["calls"], saving_pct=100*(1-target["nano"]/ref))
    return out


def sensitivity(rows, arm):
    data = table(rows)
    def result(group):
        return dict(issues=len(group), saving_pct=100*(1-sum(b[arm]["nano"] for b in group)/sum(b["base"]["nano"] for b in group)),
                    pass_diff=sum(int(b[arm]["resolved"])-int(b["base"]["resolved"]) for b in group))
    ratios = [100*(1-b[arm]["nano"]/b["base"]["nano"]) for b in data.values()]
    rank = sorted(data, key=lambda i: data[i]["base"]["nano"]-data[i][arm]["nano"], reverse=True)
    return dict(without_repo={repo:result([b for i,b in data.items() if not i.startswith(repo+"__")])
                              for repo in sorted({i.split("__")[0] for i in data})},
                without_top_two=result([data[i] for i in rank[2:]]), top_two=rank[:2], median_pct=median(ratios))


def shift(old, new, draws=20000):
    """Independent task bootstrap in each sample, resampling all four arms together within repo."""
    def strata(sample):
        groups = defaultdict(list)
        for iid, b in table(sample).items():
            groups[iid.split("__")[0]].append(tuple((b[a]["nano"], int(b[a]["resolved"])) for a in ARMS))
        return list(groups.values())
    population = [strata(x) for x in (old, new)]
    rng = Random(61214)
    values = {a:[[],[]] for a in ARMS[1:]}
    def sample(groups):
        tasks = [x for g in groups for x in rng.choices(g, k=len(g))]
        costs, passed = zip(*[(sum(x[0] for x in arm), sum(x[1] for x in arm)) for arm in zip(*tasks)])
        return [(100*(1-costs[i]/costs[0]), 100*(passed[i]-passed[0])/len(tasks)) for i in range(1,4)]
    for _ in range(draws):
        a, b = map(sample, population)
        for arm, x, y in zip(ARMS[1:], a, b):
            for j in (0,1):
                values[arm][j].append(y[j]-x[j])
    def interval(v):
        v.sort()
        return [v[int(.025*draws)],v[int(.975*draws)-1]]
    return {arm: dict(saving_pp=interval(c), pass_pp=interval(p)) for arm,(c,p) in values.items()}


def rebuild(folder):
    old, _ = check(HERE.parent/"live/evidence")
    new, report = check(folder)
    plan = json.loads((HERE/"allocation.json").read_bytes())
    verify_order(new, read_csv(folder/"events.csv"), plan["cases"])
    require(set(table(new)) == {x["issue"] for x in plan["cases"]} and
            not set(table(new)).intersection(set(table(old)) | set(plan["excluded"])), "Overlapping cohorts")
    result = dict(shift_interval=shift(old,new), holdout=by_repo(new), previous=by_repo(old),
                  sensitivity={k:sensitivity(new,k) for k in ARMS[1:]})
    return result, report["ledger"]


if __name__ == "__main__":
    import sys
    path = Path(sys.argv[1]) if len(sys.argv)>1 else HERE/"evidence"
    summary, ledger = rebuild(path)
    if (path/"stability.json").exists():
        require(json.loads((path/"stability.json").read_bytes()) == summary, "Drift")
    else:
        (path/"stability.json").write_text(json.dumps(summary, indent=2)+"\n", encoding="utf8")
    print(ledger)
