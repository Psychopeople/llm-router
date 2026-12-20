"""Reproduce the comparisons from the public, redacted files with no SSH or model calls."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal
from hashlib import sha256
import json
from math import comb
from pathlib import Path
from random import Random
from statistics import quantiles

from .simple import next_level

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NEW = ("C", "E")
HIST = ("session", "alias", "low", "medium", "high", "none", "ladder")
FIELDS = "solved calls prompt hit write long output reasoning nano low medium high up down retry".split()
NAMES = dict(C="C · 单批有错即升档", E="E · 改进错误识别的 Session Policy",
             session="D · 原 Session Policy", alias="原策略复跑（alias）",
             low="固定 Low", medium="固定 Medium", high="固定 High", none="固定 None", ladder="Effort Ladder")


def read(path):
    with path.open(encoding="utf8", newline="") as f:
        yield from csv.DictReader(f)


def bill(row):
    p, r, w, t, o = (int(row[k]) for k in ("prompt", "hit", "write", "long", "output"))
    assert 0 <= t <= w and r >= 0 and p >= w + r and 0 <= int(row["reasoning"]) <= o
    nano = (p-r-w)*100 + r*10 + (w-t)*125 + t*250 + o*500
    assert nano == int(row["nano"]) == Decimal(row["usd"])*10**9
    return nano


def historical_check():
    results = []
    for path, arm, sep in (("dynamic", "session", ","), ("survey", "alias", "|")):
        data = [r for r in read(ROOT/path/"steps.csv") if r["arm"] == arm]
        level = defaultdict(lambda: "low")
        errors = same = 0
        for r in sorted(data, key=lambda r: tuple(int(r[k]) for k in ("index", "step", "attempt"))):
            i = int(r["index"])
            issues = r["issues"].split(sep)
            errors += int("error" in issues)
            level[i] = next_level(level[i], issues)
            same += int(level[i] == r["effort"])
        assert sorted(level) == list(range(50))
        results.append((arm, same, len(data), errors))
    return results


def paired(a, b):
    assert sorted(a) == sorted(b) == list(range(50))
    win = [i for i in range(50) if a[i]["solved"] > b[i]["solved"]]
    loss = [i for i in range(50) if a[i]["solved"] < b[i]["solved"]]
    n = len(win)+len(loss)
    p = min(1., 2*sum(comb(n, j) for j in range(min(len(win),len(loss))+1))/2**n)
    left = sum(r["nano"] for r in a.values())
    right = sum(r["nano"] for r in b.values())
    return dict(wins=win, losses=loss, pp=2*(len(win)-len(loss)), p=p, delta_nano=left-right,
                percent=100*(left/right-1), cheaper=sum(a[i]["nano"] < b[i]["nano"] for i in a))


def cost_interval(a, b, samples=20000, seed=606):
    """Percentile bootstrap of the ratio of totals, sampling whole task pairs."""
    assert sorted(a) == sorted(b) == list(range(50))
    rng = Random(seed)
    x,y = [[g[i]["nano"] for i in range(50)] for g in (a,b)]
    values = []
    for _ in range(samples):
        draw = rng.choices(range(50), k=50)
        values.append(100*(sum(x[i] for i in draw)/sum(y[i] for i in draw)-1))
    cuts = quantiles(values, n=40, method="inclusive")
    return cuts[0], cuts[-1]


def load():
    from .fleet import RUN
    tasks = [c["id"] for c in json.loads((ROOT/"cases.json").read_bytes())]
    pending = {("C", 20)} if RUN == "policy06" else set()
    deadline_ids = {}
    groups = {arm:{} for arm in NEW + HIST}
    for source, arms in ((ROOT/"dynamic", set(HIST)-{"alias"}), (ROOT/"survey", {"alias"}), (HERE, set(NEW))):
        for row in read(source/"pairs.csv"):
            arm = row["arm"]
            if arm not in arms:
                continue
            i = int(row["index"])
            assert i not in groups[arm] and tasks[i] == row["task"]
            bill(row)
            groups[arm][i] = Counter({k:int(row[k] or 0) for k in FIELDS})
            assert int(row["solved"]) in (0, 1)
            if arm in NEW:
                session = sha256(f"{RUN}/{arm}/{tasks[i]}".encode()).hexdigest()[:32]
                assert row["session"] == session
                assert (row["verdict"] == "TIMEOUT") == ((arm, i) in pending)
                if row["verdict"] == "TIMEOUT":
                    from .deadline import proof
                    rec = proof()
                    assert (arm,i) == ("C",20) and row["solved"] == "0" and not row["passed"]
                    assert row["patch"] == rec["ended"]["generated"]["sha256"]
                    assert row["session"] == rec["ended"]["generated"]["session"]
                    assert int(row["nano"]) == 2558840 and not row["verify_s"]
                    deadline_ids[arm, i] = rec["request_ids"]
                else:
                    assert row["verdict"] == ("PASSED" if int(row["solved"]) else "FAILED")
                    assert int(row["solved"]) == int(int(row["passed"]) == int(row["required"]))
    assert all(sorted(rows) == list(range(50)) for rows in groups.values())
    steps = list(read(HERE/"steps.csv"))
    assert len(set(x["request_id"] for x in steps)) == len(steps)
    for (a, task), ids in deadline_ids.items():
        assert [x["request_id"] for x in steps if x["arm"] == a and int(x["index"]) == task] == ids
    counts = {(arm,i):Counter() for arm in NEW for i in range(50)}
    last = defaultdict(lambda: "low")
    for row in steps:
        arm, i = row["arm"], int(row["index"])
        key = arm, i
        assert row["effort"] in ("low", "medium", "high")
        if arm == "C":
            assert next_level(last[key], row["issues"].split("|")) == row["effort"] and not row["filtered"]
        last[key] = row["effort"]
        if row["original_current"] != row["effort"]:
            assert row["filtered"] and arm == "E"
        d = int(row["delta"])
        counts[key].update({row["effort"]:1, "calls":1, "up":int(d>0), "down":int(d<0),
                            "retry":int(int(row["attempt"])>1), "nano":bill(row)})
        counts[key].update({k:int(row[k]) for k in ("prompt", "hit", "write", "long", "output", "reasoning")})
    for (arm, i), c in counts.items():
        assert all(c[k] == groups[arm][i][k] for k in FIELDS if k != "solved"), (arm, i)
    return tasks, groups, steps


def interventions(steps):
    rows = [x for x in steps if x["arm"] == "E"]
    label = Counter(s for x in rows if x["filtered"] for s in x["filtered"].split("|"))
    affected = [x for x in rows if x["filtered"]]
    marginal = [x for x in affected if x["original_current"] != x["effort"]]
    trace = [x for x in rows if x["original_effort"] != x["effort"]]
    return label, affected, marginal, trace


if __name__ == "__main__":
    print(historical_check())
    tasks, groups, steps = load()
    for name, batch in groups.items():
        s = sum(batch.values(), Counter())
        print(name, s["solved"], s["calls"], s["nano"]/1e9)
    for name in ("C", "session", "low", "medium"):
        print("E", name, paired(groups["E"], groups[name]))
    tags, affected, marginal, trace = interventions(steps)
    print(tags, len(affected), len(marginal), len(trace))
