"""Standard-library replication of the archived decisions and paired totals."""
import csv
from collections import Counter
from pathlib import Path
import json

from rules import balance, ladder, session

HERE = Path(__file__).resolve().parent
ARMS = ("none", "low", "medium", "high")


def require(ok, context):
    if not ok:
        raise ValueError(context)


def table(name):
    with (HERE / name).open(encoding="utf8", newline="") as stream:
        return list(csv.DictReader(stream))


def run():
    cases = json.loads((HERE.parent / "cases.json").read_bytes())
    plan = table("replay.csv")
    require(len(cases) == len(plan) == 50, "not the frozen sample")
    signals = {}
    for r in table("signals.csv"):
        a = {k: float(r[k]) for k in ("needs.tools", "needs.deliberation", "needs.verification",
                                      "difficulty", "precise_facts", "correction", "tool_use")}
        lane, effort, score = balance(dict(a, task=r["task"]), bool(int(r["brief"])))
        require((lane, effort, round(score, 6)) == (r["lane"], r["first"], float(r["score"])), r["sha256"])
        for arm in r["arms"].split("+"):
            key = int(r["index"]), arm
            require(key not in signals, key)
            signals[key] = r
    require(len(signals) == 200, "missing opening")
    measured = Counter()
    totals = {}
    for i, r in enumerate(plan):
        require(r["index"] == str(i) and r["instance_id"] == cases[i]["id"], i)
        for arm in ARMS:
            path = r[arm + "_path"]
            require(path.startswith("U") and not set(path[1:]) - set("TR"), (i, arm))
            require(len(path) == int(r[arm + "_calls"]), (i, arm))
            measured.update(path)
        for name, arm in [("ladder", "low"), ("session", "low"), ("mom", "high")]:
            selected = []
            a = signals[i, arm]
            for c in r[arm + "_path"]:
                t = dict(last="tool" if c == "T" else "user", retry=c == "R", after_tool=c == "R")
                held = selected[-1] if selected else None
                if name == "ladder":
                    decision = ladder(held, t, "up")
                elif name == "session":
                    decision = session(held, t, {"actions": {}})
                else:
                    decision = a["first"] if c == "U" else "high"
                selected.append(decision)
            require(r[name] == (arm if set(selected) == {arm} else "unmatched"), (i, name))
            if name == "mom":
                require(a["sha256"] == r["opening_sha256"] and a["lane"] == r["lane"], i)
        for name in (*ARMS, "ladder", "session", "mom"):
            arm = name if name in ARMS else r[name]
            if arm == "unmatched":
                continue
            c = Counter({k: int(r[arm + "_" + k]) for k in
                         ("solved", "calls", "prompt", "hit", "write", "output", "reasoning", "nano")})
            require(c["solved"] in (0, 1) and c["reasoning"] <= c["output"], (i, name))
            ordinary = c["prompt"] - c["hit"] - c["write"]
            require(ordinary >= 0 and c["nano"] == ordinary * 100 + c["hit"] * 10
                    + c["write"] * 125 + c["output"] * 500, (i, name, "price"))
            totals.setdefault(name, Counter()).update(c)
            totals[name]["matched"] += 1
    print("Boundaries", measured)
    reference = [signals[i, "high"] for i in range(50)]
    def band(score):
        return "off" if score < .4 else "medium" if score < .675 else "high" if score < 1.15 else "max"
    print("First turn", Counter(x["task"] for x in reference), Counter(x["lane"] for x in reference))
    print("Score before applying lane priorities", Counter(band(float(x["score"])) for x in reference))
    print("Variant disagreement", sum(len({signals[i, arm]["lane"] for arm in ARMS}) > 1
                                       for i in range(50)))
    print("Go probe", sum(int(r["shadow_up"]) for r in plan), "up,",
          sum(int(r["shadow_clean_up"]) for r in plan), "without nonzero exits")
    for field, threshold in [("low_nonzero", 1), ("low_nonzero", 2), ("low_adjacent_nonzero", 1),
                             ("low_retries", 1)]:
        selected = [r for r in plan if int(r[field]) >= threshold]
        print(field, threshold, len(selected), "cases,",
              sum(int(r["low_solved"]) for r in selected), "Low solved,",
              sum(int(r["low_solved"]) < int(r["medium_solved"]) for r in selected), "Medium-only")
    for name, c in totals.items():
        print(f"{name:8} {c['solved']}/{c['matched']}  {c['calls']} calls  "
              f"{c['prompt'] + c['output']:,} tokens  ${c['nano']/1e9:.6f}")


if __name__ == "__main__":
    run()
