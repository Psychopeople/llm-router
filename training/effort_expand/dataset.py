"""Independent checks and hierarchical weighting for exported, complete intervention triples."""
from __future__ import annotations

from collections import Counter, defaultdict
import math
import re

from training.effort_pilot.export import recost, TOKENS
from training.effort_pilot.prepare import EFFORTS, check, fingerprint, read, sha
from training.effort_pilot.runtime import FEATURES
from .design import OLD, assignment, plan_at, point_key
from .extension import extension_at, for_job
from .interrupt import verify as verify_interruption


def state_key(row):
    # A workspace hash can be shared by different turns with different conversations.
    return row["task"], row["first_input"]


def weights(rows):
    counts = Counter(state_key(r) for r in rows)
    sizes = Counter(task for task, _ in counts)
    return [1/(sizes[r["task"]]*counts[state_key(r)]) for r in rows]


def groups(rows):
    out = defaultdict(dict)
    for row in rows:
        pid, e = row["point"], row["effort"]
        check(e in EFFORTS and e not in out[pid], "Duplicate or unknown arm")
        out[pid][e] = row
    for data in out.values():
        check(set(data) == set(EFFORTS) and sorted(r["order"] for r in data.values()) == [1,2,3],
              "Incomplete or misordered intervention")
        for k in ("first_step", "task", "features", "snapshot", "first_input", "stratum", "repository"):
            check(all(r[k] == data["medium"][k] for r in data.values()), "Different state within a triple")
    return dict(out)


def grade_of(r):
    grade = r["grade"]
    check(grade["instance_id"] == r["task"] and grade["patch_sha256"] == r["patch_sha256"]
          and grade["resolved"] == r["resolved"] in (0, 1), "Unbound grade")
    if grade["kind"] == "empty_submission":
        check(not r["resolved"] and r["patch_sha256"] == sha(b""), "Unexpected empty submission")
    else:
        check(grade["kind"] == "official" and re.fullmatch("[a-f0-9]{64}", grade["report_sha256"]),
              "Unverified official label")
        counts = [grade["tests"][s] for s in ("FAIL_TO_PASS", "PASS_TO_PASS")]
        check(all(set(d) == {"success", "failure"} and sum(d.values()) > 0
                  and all(type(v) is int and v >= 0 for v in d.values()) for d in counts)
              and bool(r["resolved"]) == all(not d["failure"] for d in counts), "Inconsistent official grade")
    if "review" in grade:
        v = grade["review"]
        check(grade["kind"] == "official" and not grade["resolved"]
              and r["task"].startswith("pytest-dev__pytest-")
              and v["kind"] == "nested_pytest_collection" and v["reason"] == "no_tests_collected"
              and v["child_warnings"] > 0 and v["outer_collected"] >= sum(sum(d.values()) for d in counts)
              and v["outer_failed"] == sum(d["failure"] for d in counts) > 0
              and all(re.fullmatch("[a-f0-9]{64}",v[k]) for k in ("log_sha256","output_sha256")),
              "Unverified nested pytest review")
    return grade


def check_rows(rows):
    unique, labels = set(), {}
    grouped = groups(rows)
    for r in rows:
        check(set(r["features"]) == set(FEATURES)
              and all(type(k) in (int, float) and math.isfinite(k) for k in r["features"].values())
              and r["features"]["steps_left"] == 31-r["first_step"]
              and r["repository"] == r["task"].rsplit("-", 1)[0], "Invalid decision features")
        key = r["task"], r["patch_sha256"]
        grade = grade_of(r)
        check(labels.setdefault(key, grade) == grade, "Conflicting official outcomes for the same patch")
        reqs = r["receipts"]
        check(0 < r["calls"] == len(reqs) <= r["features"]["steps_left"], "Bad attempt count")
        step, attempt = r["first_step"], 1
        for i, a in enumerate(reqs):
            level = r["effort"] if step == r["first_step"] else "medium"
            check(a["request"] not in unique and a["status"] == 200 and a["target"] == level
                  and a["reported_effort"] in (None, level) and a["reported_model"] in (None, "gpt-6-luna")
                  and a["step"] == step and a["attempt"] == attempt
                  and abs(recost(a)-a["estimate"]) < 1e-10, "Broken intervention or request ledger")
            unique.add(a["request"])
            if i+1 < len(reqs) and reqs[i+1]["step"] == step:
                attempt += 1
            else:
                step, attempt = step+1, 1
        check(abs(sum(a["estimate"] for a in reqs)-r["cost"]) < 1e-10
              and all(sum(a[k] or 0 for a in reqs) == r["tokens"][k] for k in TOKENS),
              "Cost or token totals differ")
    return dict(branches=len(rows), triples=len(grouped), tasks=len({r["task"] for r in rows}),
                states=len({state_key(r) for r in rows}), requests=len(unique), patches=len(labels),
                discordant=sum(len({s["resolved"] for s in g.values()}) > 1 for g in grouped.values()))


def check_job(payload, plan, split):
    name, gen, rows = payload["job"], payload["generation"], payload["samples"]
    case = gen["case"]
    check(case == assignment(plan["cases"][name], case["slot"]) and case["split"] == split
          and gen["plan"] == fingerprint(plan) and payload["digest"] == fingerprint(rows)
          and gen["branches"] == len(rows), "Wrong split or altered job")
    for event in gen.get("interruptions",[]):
        verify_interruption(event,plan,case)
    check(gen["total"]["calls"] == gen["anchor"]["calls"]+sum(r["calls"] for r in rows)
          and abs(gen["total"]["usd"]-gen["anchor"]["usd"]-sum(r["cost"] for r in rows)) < 1e-9,
          "Missing anchor cost or continuation")
    stages = {r["stage"] for r in rows}
    check(stages in (set(), {"early"}, {"early", "later"}), "Unknown episode state")
    expected = {point_key(name, stage, rep): (stage, rep)
                for stage in stages for rep in range(1, 2+(stage == case["repeat"]))}
    gs = groups(rows)
    check(set(gs) == set(expected), "Missing paired repeat")
    bindings = {}
    start, minimum, cutoff = case.get("window",(2,4,7))
    for r in rows:
        stage, rep = expected[r["point"]]
        order = case["order"][stage][rep-1]
        check((r["stage"], r["repeat"]) == (stage, rep) and r["task"] == case["iid"]
              and r["repository"] == case["repository"] and r["split"] == split and r["episode"] == name
              and r["serial"] == case["serial"] and r["order"] == order.index(r["effort"])+1
              and (r["first_step"] == start+1 if stage == "early" else minimum < r["first_step"] <= cutoff+1),
              "Wrong issue, intervention order or timing")
        key = (r["snapshot"], r["first_input"], r["prefix"], r["input_digest"], fingerprint(r["features"]))
        check(bindings.setdefault(stage, key) == key, "Unmatched repeats")
    check(len({k[1] for k in bindings.values()}) == len(stages), "Duplicate decision state")
    raw = [{k:v for k,v in r.items() if k not in
            ("stage", "repeat", "split", "serial", "episode", "prefix", "input_digest", "grade", "resolved")}
           for r in rows]
    check(fingerprint(raw) == gen["audited"], "Generation audit drift")
    return case["serial"]


def legacy(root):
    data = read(root/"dataset/pilot.json")
    check(fingerprint(data["samples"]) == data["digest"] == OLD, "Changed original pilot")
    return [dict(r, stage="pilot", repeat=1, episode="pilot", split="train") for r in data["samples"]]


def load_split(root, split, *, primary_only=False):
    """Open exactly one preassigned split. Training has no dependency on any validation files."""
    check(split in ("train", "validation"), "Unknown split")
    plans = [plan_at(root)]
    if not primary_only and (root/"dataset/extension.json").exists():
        plans.append(extension_at(root))
    expected = {assignment(c, c["position"])["serial"] for plan in plans
                for c in plan["cases"].values() if c["planned"] == split}
    seen, rows, receipts = set(), [], {}
    for path in sorted((root/"dataset"/split).glob("G*.json")):
        if primary_only and path.stem.startswith(("G5","G6")):
            continue
        data = read(path)
        serial = check_job(data, for_job(root,path.stem), split)
        check(path.stem == data["job"] and serial not in seen, "Duplicate allocation")
        seen.add(serial)
        receipts[path.stem] = data["generation"]
        rows.extend(data["samples"])
    check(seen == expected, "Incomplete split")
    check_rows(rows)
    return rows, receipts
