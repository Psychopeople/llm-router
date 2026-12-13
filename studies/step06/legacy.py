"""Keep the original text protocol separate from current single-tool trajectories."""
from __future__ import annotations

from collections import defaultdict

from .observations import index, lines, read, require
from .records import nano, price


def signature(row):
    return tuple(row[k] for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens"))


def usage_of(message):
    usage = message["extra"]["response"]["usage"]
    detail = usage["prompt_tokens_details"]
    write = detail["cache_write_tokens"]
    extended = detail["cache_write_tokens_details"]["ttl_12h_tokens"]
    plain = usage["prompt_tokens"] - detail["cached_tokens"] - write
    return dict(prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"],
                reasoning_tokens=usage["completion_tokens_details"]["reasoning_tokens"],
                cached_tokens=detail["cached_tokens"], uncached_tokens=plain,
                cache_write_tokens=write, cache_write_12h_tokens=extended)


def align(sessions, group, messages):
    """Legacy logs have no attempt IDs. Require a unique complete vector match within arm."""
    vector = [signature(usage_of(m)) for m in messages]
    hits = [sid for sid, rows in sessions.items() if all(q["experiment_tag"] == group for q in rows)
            and [signature(q) for q in rows if q["status_code"] == 200] == vector]
    require(len(hits) == 1, "Ambiguous legacy session")
    return hits[0]


def legacy(root):
    d = root/"verified-10x5-20261211T150214Z"
    sessions = defaultdict(list)
    for row in lines(d/"routing.jsonl"):
        sessions[row["session_id"]].append(row)
    out, matched = [], set()
    for file in sorted(d.glob("*/*/*.traj.json")):
        arm, task = file.parents[1].name, file.parent.name
        trial = read(file)
        messages = [m for m in trial["messages"] if m.get("extra", {}).get("response")]
        sid = align(sessions, arm, messages)
        require(sid not in matched and len(messages) == trial["info"]["model_stats"]["api_calls"],
                "Duplicated session or missing format error")
        matched.add(sid)
        report = read(file.parents[1]/"evaluation.json")
        require(task in report["completed_ids"] or not trial["info"]["submission"],
                "Unexpected missing legacy evaluation")
        calls, streak = [], 0
        ok = [q for q in sessions[sid] if q["status_code"] == 200]
        for m, r in zip(messages, ok, strict=True):
            use = usage_of(m)
            total, outputs, cached, reasoning = signature(use)
            original = (total-cached)*1000 + cached*250 + outputs*4000
            require(nano(r["estimated_cost_usd"]) == original, "Legacy price mismatch")
            adjusted = (use["uncached_tokens"]*100 + cached*10 + outputs*500 +
                        (use["cache_write_tokens"]+use["cache_write_12h_tokens"])*125)
            current = price(dict(use, estimate=adjusted/1e9))
            malformed = m["extra"].get("interrupt_type") == "FormatError"
            require(malformed or m["role"] == "assistant", "Missing protocol outcome")
            streak = streak+1 if malformed else 0
            calls.append(dict(step=r["step_index"], streak=streak, effort=r["target_effort"],
                              old_nano=original, **current))
        bad = [r for r in sessions[sid] if r["status_code"] != 200]
        require(all(r["estimated_cost_usd"] is None for r in bad), "Unexpected priced legacy failure")
        out.append(dict(arm=arm, issue=task, passed=task in report["resolved_ids"], missing=len(bad),
                        status=trial["info"]["exit_status"], calls=calls))
    require(len(matched) == len(sessions) == 50, "Incomplete legacy history")
    return out


def calibration(root):
    d = root/"calibration-2x2-20261212T0513Z"
    route = index(lines(d/"routing.jsonl"))
    cases = []
    for f in sorted(d.glob("*/*/attempts.jsonl")):
        attempts = lines(f)
        charges = []
        for attempt in attempts:
            r = route.pop(attempt["calibration_id"])
            cost = price(r)
            require(r["status_code"] == 200 and nano(attempt["estimate"]) == cost["nano"],
                    "Invalid calibration receipt")
            charges.append(cost["nano"])
        cases.append(dict(arm=f.parents[1].name, issue=f.parent.name, nano=sum(charges),
                          calls=len(attempts), errors=sum(a["outcome"] == "format_error" for a in attempts)))
    require(not route and len(cases) == 4, "Incomplete calibration")
    return cases


def describe_legacy(data):
    cases = data["legacy"]
    all_calls = [s for r in cases for s in r["calls"]]
    bad = [s for s in all_calls if s["streak"]]
    blocked = [r for r in cases if any(s["streak"] == 2 for s in r["calls"])]
    result = dict(
        runs=len(cases), issues=len({r["issue"] for r in cases}),
        metered=len(all_calls), missing=sum(r["missing"] for r in cases),
        errors=len(bad), third_errors=sum(s["streak"] == 3 for s in bad),
        reached_two=len(blocked), later_submitted=sum(r["status"] == "Submitted" for r in blocked),
        later_passed=sum(r["passed"] for r in blocked),
    )
    for k in ("old_nano", "nano", "output", "reasoning"):
        result[k] = sum(s[k] for s in all_calls)
        result["error_"+k] = sum(s[k] for s in bad)
        result["third_"+k] = sum(s[k] for s in bad if s["streak"] == 3)
    return result
