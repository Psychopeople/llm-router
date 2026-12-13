"""Join the new four-arm receipts, tool evidence and official scores. No gateway or model required."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import re
from pathlib import Path

from ..observations import describe, digest, index, lines, read, require
from ..records import metered, nano, price
from . import prompting, review, search
from .design import ARMS, CONFIG, GROUP, read as read_plan

REF = Path(__file__).with_name("plan.json")
FIELDS = ("prompt", "cached", "writes", "extended", "output", "reasoning", "nano")


def fingerprint(p):
    return sha256(p.read_bytes()).hexdigest()


def score(home, arm, iid, patch, logs=None):
    item = read(home/"scores"/arm/(iid+".json"))
    require(item["issue"] == iid and item["arm"] == arm and item["patch_sha256"] == digest(patch),
            "Prediction differs from grade")
    if not patch.strip():
        require(item["outcome"] == "empty" and not item["resolved"] and not item["grade_id"], "Empty patch score")
        return False
    log = (logs or home)/"evaluation"/"logs"/"run_evaluation"/item["grade_id"]/arm/iid
    require(fingerprint(log/"patch.diff") == item["patch_sha256"] and fingerprint(log/"test_output.txt") == item["output"]
            and fingerprint(log/"eval.sh") == item["script"], "Report attachment mismatch")
    grade = read(log/"report.json")[iid]
    require(grade["patch_successfully_applied"] and not grade.get("infra_failure"), "Non-evaluable patch")
    details = grade["tests_status"]
    checks = {test: [len(details[test]["success"]), sum(len(details[test][k]) for k in ("success", "failure"))]
              for test in ("FAIL_TO_PASS", "PASS_TO_PASS")}
    require(checks == item["tests"] and all(n > 0 for _, n in checks.values())
            and item["resolved"] == grade["resolved"] == all(n == k for k, n in checks.values()), "Wrong test counts")
    return item["resolved"]


def action_details(command):
    """Descriptive command patterns only. Never execute logged commands."""
    writing = bool(re.search(r"\bgit\s+diff\b[^\n;]*?>\s*(?:\./)?patch\.txt\b", command))
    reading = bool(re.search(r"(?:^|[\n;|&])\s*(?:cat|sed|head|tail|more|less|awk|nl)\s+"
                             r"[^\n;|&<>]*?\bpatch\.txt\b", command))
    if writing:
        return "combined" if reading else "write"
    if "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in command:
        return "submit"
    if reading:
        return "inspect"
    return "other"


def verify_task(manifest, arm, opts, messages):
    profile = prompting.validate(manifest)
    template = manifest["task"]
    require(opts["review"] == (arm in ("both", "review")) and opts["tools"] == (arm in ("both", "tools")),
            "Wrong treatment")
    if opts["tools"]:
        template = search.instructions(template, opts["probe"])
    if opts["review"]:
        template = review.instructions(template)
    if profile != "legacy":
        require(opts.get("prompt_profile") == profile and opts.get("prompt_sha256") ==
                prompting.fingerprint(manifest, template), "Unexpected effective prompt")
    require(opts["template"] == template and messages[1]["role"] == "user", "Wrong prompt template")
    actual = messages[1]["content"]
    prefix, suffix = template.rstrip().split("{{task}}")
    require(actual.startswith(prefix) and actual.rstrip().endswith(suffix)
            and messages[0]["role"] == "system"
            and messages[0]["content"].rstrip() == (manifest["system"]+manifest["action"]["native"]).rstrip(),
            "Rendered task instructions do not match")
    # Keep the original issue hash comparable even when the prompt adds a preamble.
    problem = actual.rstrip()[len(prefix):-len(suffix)]
    return digest("<pr_description>\n" + problem + "\n")


def lost_reply(attempt, step, messages, patch):
    return (attempt["outcome"] == "error" and attempt.get("http_status") == 500
            and attempt.get("error_class") == "InternalServerError" and not attempt.get("usage")
            and attempt.get("estimate") is None and not patch and "RemoteProtocolError" in str(messages[-1])
            and step["outcome"] == "error" and not step["changed"] and step["version"] == step["previous_version"])


def receipts(home, manifest, case, arm, routes, *, logs=None):
    iid = case["issue"]
    folder = home/"runs"/arm/iid
    out = read(folder/"result.json")
    pred = read(folder/"prediction.json")
    patch = pred["model_patch"]
    session = digest(f'{manifest["run_id"]}-{arm}/{GROUP}/{iid}')[:32]
    require(read(folder/"environment.json") == case["environment"] and pred["instance_id"] == iid
            and out["patch_sha256"] == digest(patch) and out["session"] == session, "Wrong session, image or patch")
    resolved = score(home, arm, iid, patch, logs)
    opts = read(folder/"options.json")
    traj = folder/(iid+".traj.json")
    messages = read(traj)["messages"]
    task = verify_task(manifest, arm, opts, messages)
    attempts = lines(folder/"attempts.jsonl")
    actions = index(lines(folder/"actions.jsonl")) if (folder/"actions.jsonl").exists() else {}
    steps = lines(folder/"progress.jsonl")
    good = [a for a in attempts if a["outcome"] != "format_error"]
    if not (folder/"actions.jsonl").exists():
        require(len(attempts) == len(steps) == 1 and lost_reply(attempts[0], steps[0], messages, patch),
                "Missing action ledger")
        accepted = iter([dict(action="request_error")])
    else:
        accepted = iter(describe(folder, traj, good, patch, validate_observation=True)["items"])
    rejected = {m["extra"]["calibration_id"] for m in messages if m.get("extra", {}).get("interrupt_type") == "FormatError"}
    require(rejected == {a["calibration_id"] for a in attempts if a["outcome"] == "format_error"}, "Missing retry")
    seen = [dict(action="format_error") if a["calibration_id"] in rejected else next(accepted) for a in attempts]
    previews = lines(folder/"review.jsonl") if (folder/"review.jsonl").exists() else []
    shown = {row["request"]: row for row in previews}
    require(len(shown) == len(previews) and (opts["review"] or not shown), "Unexpected review event")
    tools = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    ids = {m["extra"]["calibration_id"]: m["tool_calls"][0]["id"] for m in messages
           if m["role"] == "assistant" and m.get("tool_calls")}
    commands = {m["extra"]["calibration_id"]: json.loads(m["tool_calls"][0]["function"]["arguments"])["command"]
                for m in messages if m["role"] == "assistant" and m.get("tool_calls")}
    attached = False
    version = read(folder/"initial_workspace.json")["workspace"]["version"]
    counters = Counter()
    records = []
    for a, step, obs in zip(attempts, steps, seen, strict=True):
        key = a["calibration_id"]
        r = routes.pop(key, None)
        require(a["session"] == step["session"] == session and step["calibration_id"] == key
                and step["step"] == a["step"] and step["attempt"] == a["attempt"]
                and step["previous_version"] == version, "Mismatched progress or attempts")
        version = step["version"]
        if r is None:
            require(a is attempts[-1] and key not in actions and out["status"] == "InternalServerError"
                    and lost_reply(a, step, messages, patch), "Missing receipt without a transport failure")
            counters.update(calls=1, unknown=1, transport=1)
            records.append(dict(arm=arm, issue=iid, request=digest(key), step=a["step"], attempt=a["attempt"],
                                effort=None, status=500, progress=None, action="request_error", detail="transport",
                                changed=False, review=None, rg_missing=None, timeout=None, nano=None))
            continue
        require(r["session_id"] == session and r["step_index"] == a["step"]
                and r["attempt_index"] == a["attempt"], "Mismatched receipt")
        require(r["experiment_tag"] == GROUP and r["upstream_model"] == manifest["model"]
                and r["progress_policy"]["version"] == "v2" and r["progress_policy"]["mode"] == "active"
                and r["target_effort"] in ("low", "medium", "high")
                and sorted(r["ablations"]) == ["no_handoff", "no_masking", "no_slow_path"], "Routing changed")
        if key in rejected:
            bill = price(r)
            usage = a["usage"]
            require(r["status_code"] == 200 and bill["nano"] == nano(a["estimate"])
                    and usage["prompt_tokens"] == bill["prompt"] and usage["completion_tokens"] == bill["output"]
                    and usage["prompt_tokens_details"]["cached_tokens"] == bill["cached"]
                    and usage["prompt_tokens_details"]["cache_write_tokens"] == bill["writes"]
                    and usage["completion_tokens_details"]["reasoning_tokens"] == bill["reasoning"]
                    and key not in actions, "Missing rejected call charges")
            counters["format_errors"] += 1
            counters["format_nano"] += bill["nano"]
        else:
            bill = metered(r, a)
        counters["calls"] += 1
        counters[r["target_effort"]] += 1
        if bill["nano"] is None:
            counters["unknown"] += 1
            require(key not in actions, "Unpriced action")
        else:
            if key not in rejected:
                event = actions.pop(key)
                require(event["workspace"]["version"] == version, "Unexpected tool revision")
            counters.update(bill)
        tag = obs["action"]
        detail = action_details(commands.get(key, ""))
        if detail == "inspect":
            counters["separate"] += 1
            counters["separate_nano"] += bill["nano"]
            counters["after_attach"] += int(attached)
        elif detail == "combined":
            counters["model_combined"] += 1
        if detail in ("write", "combined") or step["changed"]:
            attached = False
        if tag in ("preview", "preview_status"):
            counters["reads"] += 1
            counters["read_nano"] += bill["nano"]
        if tag == "export" and obs["success"]:
            counters["exports"] += 1
        for flag in ("rg_missing", "rg_only", "timeout"):
            if obs.get(flag):
                counters[flag] += 1
        content = tools.get(ids.get(key), {}).get("content", "")
        visible = bool(patch and not obs.get("submitted") and patch in content)
        if visible:
            counters["visible_final"] = 1
            counters["combined_final"] |= int(detail == "combined")
        if obs.get("rg_only"):
            counters["rg_only_nano"] += bill["nano"]
        info = shown.pop(key, {})
        if info:
            require(tag == "export" and obs["success"], "Review without export")
            counters[info["outcome"]] += 1
            if info["outcome"] == "attached":
                attached = True
                text = tools[ids[key]]["content"]
                displayed = text.split(review.MARKER+"\n", 1)[1].encode()[:info["patch_bytes"]]
                require(sha256(displayed).hexdigest() == info["digest"], "Partial review")
                counters["equals_final"] += int(info["digest"] == digest(patch))
        records.append(dict(arm=arm, issue=iid, request=digest(key), step=a["step"], attempt=a["attempt"],
                            effort=r["target_effort"], status=r["status_code"], progress=r["progress_status"],
                            action=tag, detail=detail, visible_final=visible, changed=step["changed"], review=info.get("outcome"),
                            rg_missing=obs.get("rg_missing"), timeout=obs.get("timeout"), **bill))
    require(not shown and not actions and counters["calls"] == out["model_calls"]
            and counters["nano"] == nano(out["cost"]), "Unbalanced ledger")
    row = dict(arm=arm, issue=iid, position=case["order"].index(arm)+1, status=out["status"], resolved=resolved,
               submitted=bool(patch.strip()), patch=digest(patch), seconds=out["duration_s"],
               hint=bool(opts.get("hint")), problem=task, probe_ms=opts.get("probe", {}).get("elapsed_ms", 0),
               preview_ms=round(sum(x["elapsed_ms"] for x in previews), 3))
    for k in FIELDS + ("calls", "unknown", "transport", "reads", "read_nano", "separate", "separate_nano", "after_attach",
                       "model_combined", "format_errors", "format_nano", "exports", "attached", "fallback", "equals_final",
                       "visible_final", "combined_final", "rg_only_nano", "rg_missing", "rg_only", "timeout", "low", "medium", "high"):
        row[k] = counters[k]
    return row, records


def settings(home):
    manifest = read(home/"manifest.json")
    spec = read_plan(REF)
    require(manifest["config_sha256"] == CONFIG and manifest["public_targets"] == {}
            and manifest["model"] == spec["model"] and manifest["limits"] == spec["limits"]
            and manifest["output_limit"] == spec["output_limit"], "Different baseline")
    return manifest, spec


def collect(home, *, partial=False):
    manifest, spec = settings(home)
    routes = index(lines(home/"routing.jsonl"))
    data, events = [], []
    for c in spec["cases"]:
        group = []
        for arm in ARMS:
            if partial and not (home/"scores"/arm/(c["issue"]+".json")).exists():
                continue
            row, charges = receipts(home, manifest, c, arm, routes)
            data.append(row)
            events.extend(charges)
            group.append(row["problem"])
        require(len(set(group)) <= 1, "Different issue text across arms")
    if not partial:
        require(not routes and len(data) == 72, "Experiment incomplete or unexpected requests")
    return data, events
