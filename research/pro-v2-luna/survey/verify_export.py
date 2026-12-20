"""Read-only consistency checks for published Survey 005 tables (Python stdlib).

No model calls, repositories, private receipts or SSH. Does not authenticate
the source data or re-run SWE-bench. For a primary-source audit use audit.py.
"""
from collections import Counter, defaultdict
import csv
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
HISTORY = ("none", "low", "medium", "high", "ladder", "session")
NEW = ("mom", "task", "classifier", "stage", "dual", "catalog", "saving", "complexity", "alias", "table", "adaptive")
LEVELS = ("low", "medium", "high")
JEV = ("classifier", "dual", "saving", "complexity")
TOKENS = ("prompt", "hit", "write", "long", "output", "reasoning")
BILL = (*TOKENS, "nano")
NAMES = (*BILL, "unpriced", "calls", "main_calls", "router_calls", "judge_calls", "main_nano", "router_nano")
MOVES = (*LEVELS, "up", "down", "changed", "retry", "wire_changes", "tool_calls", "multi", "incomplete", "jev_tokens")
TASK_DIGEST = "66d8f7ab10f573410339a44cebd0ba0d25b8bb46b2b9d6093d83c288c6dcb9b1"


def check(value, message):
    if not value:
        raise ValueError(message)


def rows(folder, name):
    with (folder / (name + ".csv")).open(encoding="utf8", newline="") as f:
        yield from csv.DictReader(f)


def unique(records, key, table):
    result = {}
    for r in records:
        k = key(r)
        check(k not in result, f"{table}: duplicate {k}")
        result[k] = r
    return result


def episode(r):
    return r["arm"], int(r["index"])


def money(nano):
    return f"{Decimal(nano) / 1_000_000_000:.9f}"


def charge(r, prefix, ctx):
    result = Counter({k: int(r[prefix + k]) for k in BILL})
    p, h, w, long, out, reasoning = (result[k] for k in TOKENS)
    check(min(result.values()) >= 0 and long <= w and h + w <= p and reasoning <= out, ctx + " invalid tokens")
    check(result["nano"] == 100*(p-h-w) + 10*h + 125*(w-long) + 250*long + 500*out, ctx + " bad price " + prefix)
    return result


def compare_totals(expected, record, keys, ctx):
    for k in keys:
        check(int(record[k]) == expected[k], f"{ctx} {k} {record[k]} != {expected[k]}")
    for k in ("", "main_", "router_"):
        check(record[k + "usd"] == money(expected[k + "nano"]), ctx + " USD " + k)
    check(record["cost_basis"] == ("known_subtotal" if expected["unpriced"] else "complete"), ctx + " basis")


def sequence(pair, requests, seen):
    arm, idx = episode(pair)
    name = f"{arm}[{idx}]"
    check(requests and pair["solved"] == str(int(int(pair["passed"]) == int(pair["required"]))), name + " verdict")
    check(0 <= int(pair["passed"]) <= int(pair["required"]) and int(pair["required"]) > 0, name + " tests")
    step = attempt = 1
    baseline = prior = committed = ""
    updates = 0
    total = Counter()
    for pos, r in enumerate(requests):
        ctx = name + " " + r["request_id"]
        level = r["effort"]
        kind = "retry" if attempt > 1 else "tools" if pos else "opening"
        check(episode(r) == (arm, idx) and r["session"] == pair["session"] and
              (int(r["step"]), int(r["attempt"])) == (step, attempt) and r["kind"] == kind, ctx + " prefix")
        check(r["opening_sha256"] == requests[0]["opening_sha256"] and level in LEVELS and
              r["previous"] == prior and (kind != "retry" or level == prior) and
              (arm not in ("adaptive", "table", "mom") or level == requests[0]["effort"]), ctx + " effort")
        if r["expired_idle_s"]:
            check(float(r["expired_idle_s"]) > 1800, ctx + " expiry")
            baseline = committed = ""
            updates = 0
        changed = int(bool(committed) and committed != level)
        delta = LEVELS.index(level) - LEVELS.index(prior or level)
        check((r["level0"], r["committed"], int(r["updates"]), int(r["delta"]), int(r["change"])) ==
              (baseline or level, committed, updates + changed, delta, changed), ctx + " cache history")
        local = arm in JEV and kind != "retry"
        catalog = arm == "catalog" and kind != "retry"
        for k in ("judge_input", "judge_question", "judge_answers", "jev_tokens"):
            check(bool(r[k]) == local, ctx + " " + k)
        check(bool(r["routing_id"]) == catalog, ctx + " catalog calls")
        if local:
            answers = {k:v["choice"] for k,v in json.loads(r["judge_answers"]).items()}
            if arm == "classifier":
                check(answers == {"route": level}, ctx + " DirectClassifier")
            elif arm == "complexity":
                mapping = dict(SIMPLE="low", MEDIUM="medium", COMPLEX="high", REASONING="high")
                check(answers == {"tier": r["tier"]} and mapping[r["tier"]] == level, ctx + " complexity")
            else:
                check(answers == {"tier": r["tier"], "thinking": r["thinking"]}, ctx + " CodeWhale")
        if arm == "alias" or arm == "complexity" and local:
            check(r["alias"] == "luna-" + level, ctx + " LiteLLM alias")
        for key in (r["request_id"], r["routing_id"]) if catalog else (r["request_id"],):
            check(re.fullmatch("[0-9a-f]{32}", key) and key not in seen, ctx + " duplicate request")
            seen.add(key)
        failed = r["status"] == "error"
        check(r["status"] in ("error", "action", "format_error") and int(r["unpriced"]) == int(failed), ctx + " status")
        if failed:
            check(pos == len(requests)-1 and r["http_status"] in ("500", "504") and r["finish"] == "http_error"
                  and all(not r[k] for k in (*BILL, "usd")), ctx + " missing receipt")
        else:
            check(r["http_status"] == "200" and r["finish"] in ("stop","tool_calls","length","content_filter"), ctx + " HTTP")
        main = Counter() if failed else charge(r, "", ctx)
        extra = charge(r, "router_", ctx)
        check(catalog or not any(extra.values()), ctx + " extra charge")
        known = money(main["nano"] + extra["nano"])
        check(r["known_usd"] == known and (failed or r["usd"] == known), ctx + " request USD")
        total.update(main)
        total.update(extra)
        partial = r["finish"] in ("length", "content_filter")
        total.update({level: 1, "main_calls": 1, "calls": 1 + catalog, "unpriced": int(failed),
                      "main_nano": main["nano"], "router_nano": extra["nano"], "router_calls": int(catalog),
                      "judge_calls": int(local), "jev_tokens": int(r["jev_tokens"] or 0), "incomplete": int(partial),
                      "up": int(delta>0), "down": int(delta<0), "retry": int(attempt>1), "wire_changes": changed,
                      "tool_calls": int(r["tools"]), "multi": int(int(r["tools"])>1)})
        if not (partial or failed):
            committed, baseline = level, baseline or level
            updates += changed
        prior = level
        if r["status"] == "action":
            step, attempt = step+1, 1
        else:
            attempt += 1
    total["changed"] = int(bool(total["up"] + total["down"]))
    check(pair["efforts"] == "".join(r["effort"][0].upper() for r in requests), name + " action list")
    compare_totals(total, pair, NAMES + MOVES, name)


def comparisons(folder, pairs, count):
    expected = {(a,b) for a in NEW for b in ("low","medium","high","session")} | {("saving","dual")}
    table = unique(rows(folder,"paired"), lambda r:(r["arm"],r["baseline"]), "paired")
    check(set(table)==expected, "missing comparisons")
    for (a,b), r in table.items():
        ctx = a+" vs "+b
        votes = Counter(int(pairs[a,i]["solved"])-int(pairs[b,i]["solved"]) for i in range(count))
        check([int(r[k]) for k in ("wins","ties","losses","n")] == [votes[1],votes[0],votes[-1],count], ctx+" votes")
        known, ref = [sum(int(pairs[x,i]["nano"]) for i in range(count)) for x in (a,b)]
        missing = sum(int(pairs[a,i]["unpriced"]) for i in range(count))
        check(int(r["known_nano"])==known and int(r["reference_nano"])==ref and int(r["unpriced"])==missing,ctx+" bill")
        check(r["missing_to_parity_usd"]==(money(ref-known) if missing and ref>known else ""), ctx+" parity")
        check(abs(float(r["saved_pct"])-100*(1-known/ref))<=0.000051 and
              abs(float(r["pp"])-100*(votes[1]-votes[-1])/count)<=0.000051, ctx+" deltas")


def evidence(folder, groups, pairs):
    """Bind the published cross-checks for all five projects back to their requests."""
    openings = unique(rows(folder,"vllm_routes"), lambda r:int(r["index"]), "vllm_routes")
    check(set(openings)==set(range(50)), "Vela coverage")
    for i, v in openings.items():
        for arm in ("mom","task","table"):
            first = groups[arm,i][0]
            check(v["opening_sha256"]==first["opening_sha256"] and v[arm+"_effort"]==first["effort"],
                  f"{arm}[{i}] Vela opening")
    timeline = list(rows(folder,"workflow"))
    check(len(timeline)==50 and {int(r["index"]) for r in timeline}==set(range(50)), "workflow coverage")
    for pos, r in enumerate(timeline,1):
        key = "adaptive", int(r["index"])
        pair = pairs[key]
        check(int(r["sequence"])==pos and r["effort"]==groups[key][0]["effort"] and
              r["usd"]==pair["usd"] and r["usd_basis"]==pair["cost_basis"] and
              r["solved"]==pair["solved"] and r["patch"]==pair["patch"], f"adaptive[{key[1]}] feedback")
    checks = [
        ("stage_observations", ("stage",), "request_id", "effort"),
        ("lite_transport", ("alias","complexity"), "request_id", "effort"),
        ("same_state", ("dual","saving"), "id", None),
        ("decision_check", JEV, "request_id", None),
        ("direct_contrast", ("classifier",), "request_id", "summary"),
        ("native_inputs", ("complexity","dual","saving"), "request_id", "summary"),
    ]
    for name, arms, field, selected in checks:
        src = unique(rows(folder,name),lambda r:r[field],name)
        targets = {r["request_id"]:r for (a,_),records in groups.items() if a in arms for r in records
                   if (name=="lite_transport" or r["kind"]!="retry") and (name!="native_inputs" or r["kind"]=="opening")}
        check(src.keys()==targets.keys(), name+" coverage")
        for key, r in targets.items():
            other = src[key]
            check(other["index"]==r["index"] and other.get("arm",r["arm"])==r["arm"], f"{name} {key} task")
            label = r["arm"] if name=="same_state" else selected
            if label:
                check(other[label]==r["effort"], f"{name} {key} target")
            if name in ("direct_contrast", "native_inputs"):
                limit = int(other["native_longest" if name=="direct_contrast" else "max_tokens"])
                check((limit<=4096)==bool(other["native"])==bool(int(other["eligible"])) and
                      other["summary_hash"]==r["judge_input"], f"{name} {key} native input")


def verify(folder=ROOT):
    cases = (folder.parent/"cases.json").read_bytes().replace(b"\r\n",b"\n")
    check(sha256(cases).hexdigest()==TASK_DIGEST,"different case list")
    tasks = [x["id"] for x in json.loads(cases)]
    check(len(tasks)==len(set(tasks))==50,"task count")
    base = unique(rows(folder.parent/"dynamic","pairs"),episode,"historical pairs")
    summary = unique(rows(folder,"summary"),lambda r:r["arm"],"summary")
    pairs = unique(rows(folder,"pairs"),episode,"pairs")
    check(set(summary)==set(HISTORY+NEW) and set(pairs)=={(a,i) for a in summary for i in range(50)},"17 x 50")
    groups = defaultdict(list)
    for r in rows(folder,"steps"):
        groups[episode(r)].append(r)
    check(set(groups)=={(a,i) for a in NEW for i in range(50)},"550 request sequences")
    seen = set()
    sessions = set()
    totals = defaultdict(Counter)
    for (arm, idx), p in pairs.items():
        ctx = f"{arm}[{idx}]"
        check(p["task"]==tasks[idx],ctx+" case order")
        if arm in NEW:
            check(re.fullmatch("[0-9a-f]{32}",p["session"]) and p["session"] not in sessions, ctx+" shared session")
            sessions.add(p["session"])
            sequence(p, groups[arm,idx], seen)
        else:
            before = base[arm,idx]
            check(all(p[k]==before[k] for k in (*BILL,"solved","calls","task")) and p["unpriced"]=="0",ctx+" history")
            charge(p,"",ctx)
        total = totals[arm]
        total.update({k:int(p[k]) for k in (*NAMES,"solved",*(MOVES if arm in NEW else ()))})
    for arm, row in summary.items():
        totals[arm]["n"] = 50
        compare_totals(totals[arm],row,(*NAMES,"solved","n",*(MOVES if arm in NEW else ())),arm)
        check(float(row["rate"])==2*totals[arm]["solved"],arm+" rate")
    comparisons(folder,pairs,len(tasks))
    evidence(folder,groups,pairs)
    total = sum((totals[a] for a in NEW), Counter())
    check(total["calls"]==len(seen),"receipt coverage")
    details = json.loads((folder/"details.json").read_bytes())
    check(details["final"] and details["task_count"]==550 and details["total_nano"]==total["nano"] and
          details["unpriced"]==total["unpriced"],"report totals")
    print(f"17 x 50 tasks, {len(groups)} new episodes, {len(seen)} API requests, "
          f"{total['judge_calls']} local decisions, known USD {money(total['nano'])}, {total['unpriced']} unpriced")


if __name__=="__main__":
    verify()
