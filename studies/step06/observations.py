"""Classify archived tool calls without executing commands or exporting their contents.

This file can also be streamed to the data host with python3 -B - <campaign> <pilot>.
Only completed arms named in the local branch ledger are requested.
"""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import shlex
import sys


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return sha256(value.encode()).hexdigest()


def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))


def lines(p):
    return [json.loads(s) for s in p.read_text(encoding="utf-8-sig").splitlines() if s.strip()]


def index(rows):
    out = {r["calibration_id"]: r for r in rows}
    require(len(rows) == len(out) and all(out), "Missing or duplicated request ID")
    return out


def command_kind(command):
    """Recognize only literal single-purpose actions and a narrow optional status check."""
    cmd = command.removeprefix("cd /testbed && ")
    if cmd == "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt":
        return "submit"
    if cmd in ("cat patch.txt", "cat patch.txt && git status --short", "cat patch.txt; git status --short"):
        return "preview" if cmd == "cat patch.txt" else "preview_status"
    match = re.fullmatch(r"git diff -- ([A-Za-z0-9_./ -]+) > patch\.txt", cmd)
    if match:
        paths = match[1].split(" ")
        if all(p and not p.startswith(("-", "/")) and ".." not in p.split("/") and p != "patch.txt"
               for p in paths):
            return "export"
    return "other"


def matching_preview(raw, patch, mode):
    """Compare the entire patch, allowing only short git-status lines after its last byte."""
    if not patch or not raw.startswith(patch) or mode not in ("preview", "preview_status"):
        return False
    tail = raw[len(patch):]
    if not tail:
        return True
    return mode == "preview_status" and patch.endswith("\n") and all(
        re.fullmatch(r"(?:[ MADRCUT][ MADRCUT]|\?\?) [^\r\n]+", line) for line in tail.splitlines()
    )


MISSING_RG = re.compile(r"(?m)^bash: (?:line \d+: )?rg: command not found[ \t\r]*$")
SEARCH = re.compile(r"(?:^|[;&|\n])\s*(rg|grep)\s+")


def family(cmd):
    """Descriptive only. This is not a shell parser or a permission to skip execution."""
    if SEARCH.search(cmd):
        return "search"
    token = cmd.strip().removeprefix("cd /testbed && ").lstrip().split(maxsplit=1)
    head = token[0] if token else ""
    if head in {"sed", "cat", "head", "tail", "awk", "nl", "wc", "less"}:
        return "read"
    if head == "find":
        return "search"
    if head in {"pwd", "ls", "git", "tree"}:
        return "workspace"
    if head in {"python", "python3"}:
        return "python"
    return "other"


def pattern(cmd, name):
    """First search text. Restrict leading options to combinations without arguments."""
    match = SEARCH.search(cmd)
    if not match or match[1] != name:
        return None
    try:
        for part in shlex.split(cmd[match.end():]):
            if not part.startswith("-"):
                return part or None
            if not re.fullmatch(r"-[nRrIiEFwHh]+", part):
                return None
    except ValueError:
        return None
    return None


def exploration(cmd, raw, code, previous):
    """Only for full trajectories. Never serialize search strings or command bodies."""
    missing = bool(MISSING_RG.search(raw))
    only = missing and not MISSING_RG.sub("", raw).strip()
    grep = bool(raw.strip() and (match := SEARCH.search(cmd)) and match[1] == "grep")
    flags = dict(family=family(cmd), rg_missing=missing, rg_only=only,
                 rg_zero=missing and code == 0, grep_result=grep,
                 same_pattern=bool(previous and grep and previous == pattern(cmd, "grep")))
    return flags, pattern(cmd, "rg") if only else None


def describe(folder, trajectory, attempts, patch, *, validate_observation=False):
    actions = index(lines(folder/"actions.jsonl"))
    messages = read(trajectory)["messages"]
    replies = index([dict(calibration_id=m["extra"]["calibration_id"], item=m)
                     for m in messages if m["role"] == "assistant" and m.get("extra", {}).get("calibration_id")])
    tools = [m for m in messages if m["role"] == "tool"]
    by_call = {m["tool_call_id"]: m for m in tools}
    require(len(by_call) == len(tools), "Duplicate tool reply")
    prompt = "\n".join(str(m["content"]) for m in messages[:2] if m["role"] in ("system", "user"))
    protocol = all(s in prompt for s in ("git diff", "Inspect patch.txt in a separate action.",
                                         "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt"))
    result, history, outputs, raw_history = [], [], [], []
    prior_search = None
    for attempt in attempts:
        key = attempt["calibration_id"]
        action = actions.pop(key, None)
        if not action:
            require(attempt["outcome"] in ("error", "request_error") and key not in replies, "Missing action")
            prior_search = None
            result.append(dict(action="request_error", tool_id=digest(key)))
            continue
        msg = replies[key]["item"]
        call, = msg["tool_calls"]
        func = call["function"]
        args = json.loads(func["arguments"])
        require(func["name"] == "bash" and set(args) == {"command"}, "Unexpected tool schema")
        cmd = args["command"]
        require(digest(cmd) == action["command_sha256"], "Command hash mismatch")
        if action["submitted"]:
            require(patch and action["patch_sha256"] == digest(patch), "Submission mismatch")
            raw, visible, error = "", "", ""
        else:
            reply = by_call[call["id"]]
            details = reply["extra"]
            require(action["exit_code"] == details["returncode"] and
                    bool(action.get("exception")) == bool(details.get("exception_info")), "Action mismatch")
            raw, visible = details.get("raw_output") or "", reply["content"]
            error = str(details.get("exception_info") or "")
            if validate_observation:
                expected = digest(json.dumps(raw)) if raw.strip() else None
                require(action["observation_sha256"] == expected, "Observation hash mismatch")

        signature = (func["name"], cmd)
        prev = len(history) - history[::-1].index(signature) if signature in history else 0
        value = (raw, action["exit_code"], bool(error))
        # Adapt LiteLLM's recent-call count to parsed bash arguments. Ignore transport IDs.
        loop = history[-20:].count(signature) >= 2
        literal = json.dumps(msg["tool_calls"], sort_keys=True, default=str)
        mode = command_kind(cmd)
        result.append(dict(
            action=mode, success=action["exit_code"] == 0 and not error,
            timeout="timed out" in error.lower() or "timeoutexpired" in error.lower(),
            exception=bool(error), action_ms=action.get("action_ms"), submitted=bool(action["submitted"]),
            repeated=prev, same_output=bool(prev and raw.strip() and outputs[prev-1] == value),
            loop=loop, literal_repeat=literal in raw_history,
            preview_diff=raw.startswith("diff --git "), visible_patch=bool(matching_preview(raw, patch, mode) and raw in visible),
            raw_patch=matching_preview(raw, patch, mode),
            patch_review=bool(raw.startswith("diff --git ") and raw in visible),
            empty_search=bool(re.search(r"(?:^|[;&|]\s*)(?:rg|grep)\s", cmd)) and
                        action["exit_code"] == 1 and not raw.strip(),
            reads_preview="/tmp/obs." in cmd,
            tool_id=digest(key),
        ))
        if validate_observation:
            info, prior_search = exploration(cmd, raw, action["exit_code"], prior_search)
            result[-1].update(info)
        history.append(signature)
        raw_history.append(literal)
        outputs.append(value)
    require(not actions and sum(x.get("submitted", False) for x in result) == int(bool(patch)),
            "Unmatched actions or inconsistent submission")
    return dict(protocol=protocol, items=result)


def describe_branch(folder, point, effort):
    final = read(folder/"result.json")
    patch = read(folder/"prediction.json")["model_patch"]
    attempts = lines(folder/"attempts.jsonl")
    require((final["pid"], final["effort"]) == (point, effort) and len(attempts) == final["calls"]
            and final["patch_sha256"] == digest(patch), "Wrong branch")
    observed = describe(folder, folder/"trajectory.json", attempts, patch)
    return dict(point=point, effort=effort, status=final["status"], task=final["instance_id"],
                patch_sha256=digest(patch), **observed)


if __name__ == "__main__":
    base, pilot = map(Path, sys.argv[1:3])
    for point in sys.argv[3:]:
        require(re.fullmatch(r"(?:P\d{2}|G\d{3}[AB][12])", point), "Invalid point")
        prefix = pilot if point.startswith("P") else base/"jobs"/point[:4]
        for effort in ("low", "medium", "high"):
            record = describe_branch(prefix/"results"/point/effort, point, effort)
            print(json.dumps(record, separators=(",", ":"), allow_nan=False))
