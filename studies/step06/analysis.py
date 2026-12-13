"""Observed cost envelopes, not a simulator of alternative model behavior."""
from __future__ import annotations

from collections import Counter, defaultdict
from random import Random
from statistics import fmean

from .observations import require


def preview(call):
    return call["action"] in ("preview", "preview_status") and call["success"]


def export(call):
    return call["action"] == "export" and call["success"]


def bucket(c):
    if c["action"] != "other":
        return "preview" if preview(c) else c["action"]
    if c["timeout"]:
        return "timeout"
    if c.get("changed"):
        return "edit"
    if c.get("tested") or c.get("pytest_requested"):
        return "check"
    if c["reads_preview"]:
        return "readback"
    if not c["success"]:
        return "nonzero"
    return c.get("family", "other")


def follows_missing_search(first, second):
    return (first.get("rg_only") and second.get("grep_result") and second.get("success")
            and not second.get("rg_missing")
            and all(x.get("nano") is not None and x.get("changed") is False and x["action"] == "other"
                    and not any(x.get(k) for k in ("tested", "pytest_requested", "exception"))
                    for x in (first, second)))


def annotate(run):
    """Mark overlapping diagnostics separately from disjoint cost buckets."""
    calls = run["calls"]
    start = next((i for i, c in enumerate(calls) if c.get("test_signal")), None)
    changes = [i for i, c in enumerate(calls) if c.get("changed")]
    final_edit = max(changes, default=-1)
    first_pair = None
    result = []
    for i, c in enumerate(calls):
        flags = {k for k in ("timeout", "repeated", "same_output", "stable_repeat", "loop", "literal_repeat",
                             "same_seen", "empty_search", "reads_preview", "test_signal", "changed",
                             "rg_missing", "rg_zero", "rg_only") if c.get(k)}
        if c["action"] == "request_error":
            flags.add("request_error")
        if i+1 < len(calls) and follows_missing_search(c, calls[i+1]):
            following = calls[i+1]
            flags.add("rg_fallback")
            if following.get("same_pattern"):
                flags.add("rg_same_pattern")
            # Keep first input, reasoning from BOTH steps and the eventual grep command.
            avoided = (following["nano"] - 500*following["output"]
                       + 500*(c["output"] - c["reasoning"]))
            c = dict(c, search_estimate_nano=avoided)
        if c.get("repeated") and "revision" in c:
            prev = calls[c["repeated"]-1]
            if prev["revision"] != c["revision"]:
                flags.add("revision_differs")
        if c.get("stable_repeat") and c.get("same_output"):
            flags.add("confirmed_repeat")
        if c.get("action_ms", 0) > 30_000 and not c["timeout"]:
            flags.add("not_timeout_30")
            if c["success"]:
                flags.add("successful_30")
        if c.get("submitted") and c["action"] == "submit":
            flags.add("submit")
        if export(c):
            flags.add("export")
            if i+1 == len(calls) or not preview(calls[i+1]):
                flags.add("no_matching_read")
        if preview(c):
            flags.add("preview")
            if (i and c["visible_patch"] and c.get("same_seen") == calls[i-1]["step"]
                    and c["action"] == "preview" and not c.get("changed")):
                flags.add("same_preview")
            if i and export(calls[i-1]):
                flags.add("prefetch")
                if first_pair is None:
                    first_pair = i
                    flags.add("first_prefetch")
                if c["action"] == "preview_status":
                    flags.add("with_status")
                if c["patch_review"]:
                    flags.add("full_view")
                if c["visible_patch"]:
                    flags.add("matches_final")
                if not c["raw_patch"]:
                    flags.add("draft_or_no_submission")
                if c["raw_patch"] and not c["visible_patch"]:
                    flags.add("truncated")
                if i < final_edit:
                    flags.add("edit_after_preview")
                if i+1 == len(calls):
                    flags.add("no_followup")
        if start is not None:
            if i == start:
                flags.add("first_pass")
                if final_edit > start:
                    flags.add("pass_then_edit")
                if not run["passed"]:
                    flags.add("pass_but_unresolved")
            if i > start:
                flags.add("after_pass")
                if final_edit <= start:
                    flags.add("after_pass_stable")
                    if c["action"] == "other":
                        flags.add("after_pass_other")
        result.append(dict(c, bucket=bucket(c), flags=sorted(flags)))
    if (len(calls) >= 3 and export(calls[-3]) and preview(calls[-2]) and calls[-2]["raw_patch"]
            and calls[-1].get("submitted") and calls[-1]["action"] == "submit"):
        for j, c in enumerate(result[-3:]):
            marks = {"terminal_triple"}
            if j:
                marks.add("terminal_pair")
            if j == 1:
                marks.add("terminal_preview")
            if calls[-2]["visible_patch"]:
                marks.add("terminal_full")
                if j == 1:
                    marks.add("strict_preview")
            c["flags"] = sorted(set(c["flags"]) | marks)
    if (start is not None and final_edit <= start and len(result)-start == 4
            and preview(calls[-2]) and calls[-1].get("submitted")):
        for c in result[-3:]:
            c["flags"].append("prior_pattern")
        result[-2]["flags"].append("prior_read")
    return dict(run, calls=result)


def aggregate(pairs):
    fees = Counter()
    issues, runs = set(), set()
    for r, s in pairs:
        issues.add(r["issue"])
        runs.add(r["id"])
        fees["calls"] += 1
        if s["nano"] is None:
            fees["unknown"] += 1
        else:
            fees.update({k: s[k] for k in ("nano", "prompt", "cached", "output", "reasoning")})
        for key in ("action_ms", "model_ms", "capture_ms"):
            if s.get(key) is not None:
                fees[key] += s[key]
                fees[key+"_n"] += 1
    record = dict(issues=len(issues), runs=len(runs))
    for key in ("calls", "unknown", "nano", "prompt", "cached", "output", "reasoning"):
        record[key] = fees[key]
    for key in ("action_ms", "model_ms", "capture_ms"):
        record[key] = round(fees[key], 3) if fees[key+"_n"] else None
    record["input_nano"] = record["nano"] - 500*record["output"]
    return record


def combined(runs):
    """Add independent line items, counting both sides of each search retry as occupied."""
    if not all(r["cohort"] != "branches" for r in runs):
        return None
    result = {}
    for key, preview_tag, search_tag in (("subset", "strict_preview", "rg_same_pattern"),
                                         ("broad", "prefetch", "rg_fallback")):
        records = set()
        removed = amount = involved = 0
        for run in runs:
            occupied = set()
            for i, c in enumerate(run["calls"]):
                read = preview_tag in c["flags"]
                retry = search_tag in c["flags"]
                if not (read or retry):
                    continue
                linked = {i, i+1} if retry else {i}
                require(not (read and retry) and max(linked) < len(run["calls"])
                        and occupied.isdisjoint(linked), "Overlapping savings")
                occupied.update(linked)
                records.add(run["id"])
                removed += 1
                amount += c["search_estimate_nano"] if retry else c["nano"]
            involved += len(occupied)
        result[key] = dict(runs=len(records), involved_calls=involved, avoided_calls=removed, estimate_nano=amount)
    return result


def summarize(runs):
    items = [(r, s) for r in runs for s in r["calls"]]
    all_items = aggregate(items)
    all_items["solved"] = sum(r["passed"] for r in runs)
    all_items["unsubmitted"] = sum(r["status"] != "Submitted" for r in runs)
    tags, parts = defaultdict(list), defaultdict(list)
    for r, s in items:
        parts[s["bucket"]].append((r, s))
        for flag in s["flags"]:
            tags[flag].append((r, s))
    buckets = {k: aggregate(v) for k, v in sorted(parts.items())}
    for metric in ("calls", "unknown", "nano", "prompt", "cached", "output", "reasoning"):
        require(sum(t[metric] for t in buckets.values()) == all_items[metric], "Double-counted cost partition")
    signals = {k: aggregate(v) for k, v in sorted(tags.items())}
    pct = None
    if all_items["nano"]:
        pct = 100*sum(s["nano"] for _, s in tags["prefetch"])/all_items["nano"]
    for k in ("rg_fallback", "rg_same_pattern"):
        if k in signals:
            signals[k]["estimate_nano"] = sum(c["search_estimate_nano"] for _, c in tags[k])
    return dict(total=all_items, buckets=buckets, tags=signals, share=pct, combined=combined(runs))


def groups(runs, key):
    out = defaultdict(list)
    for r in runs:
        out[key(r)].append(r)
    return dict(sorted(out.items()))


def sensitivity(runs, draws=10000):
    """Resample whole issues within repository and experimental panel; never resample steps."""
    require(all(r["cohort"] == "main" for r in runs), "Expected primary runs only")
    strata, values = defaultdict(list), []
    for task, group in groups(runs, lambda r: r["issue"]).items():
        report = summarize(group)
        require(not report["total"]["unknown"], "Unknown primary cost")
        value = (report["total"]["nano"], *[report["tags"].get(key, {}).get("nano", 0)
                                            for key in ("prefetch", "strict_preview")])
        key = task.rsplit("-", 1)[0], tuple(sorted(r["group"] for r in group))
        strata[key].append(value)
        values.append(value)
    rng = Random(60261213)
    samples = [[], []]
    for _ in range(draws):
        draw = [v for group in strata.values() for v in rng.choices(group, k=len(group))]
        total, first, second = map(sum, zip(*draw))
        samples[0].append(100*first/total)
        samples[1].append(100*second/total)
    bounds = {}
    for i, tag in enumerate(("prefetch", "strict_preview"), 1):
        a = sorted(samples[i-1])
        leave_one = [100*sum(v[i] for j, v in enumerate(values) if j != omitted) /
                     sum(v[0] for j, v in enumerate(values) if j != omitted) for omitted in range(len(values))]
        bounds[tag] = dict(bootstrap=[a[int(.025*draws)], a[int(.975*draws)-1]],
                           equal_issue=fmean(100*v[i]/v[0] for v in values),
                           leave_one=[min(leave_one), max(leave_one)])
    return dict(seed=60261213, draws=draws, strata=list(map(len, strata.values())), estimates=bounds)


def analyze(data):
    from .legacy import describe_legacy
    runs = [annotate(r) for r in data["runs"]]
    cohorts = groups(runs, lambda r: r["cohort"])
    series = groups(runs, lambda r: r["group"])
    full = cohorts["main"] + cohorts["supplement"]
    selector = {k: summarize(v) for k, v in cohorts.items()}
    selector["full"] = summarize(full)
    selector["prior60"] = summarize([r for r in full if r["group"].startswith(("v2-", "c-"))])
    return runs, dict(cohorts=selector, arms={k: summarize(v) for k, v in series.items()},
                      sensitivity=sensitivity(cohorts["main"]), legacy=describe_legacy(data),
                      calibration=data["calibration"], drafts=data["drafts"])
