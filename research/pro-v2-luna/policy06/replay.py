"""Run on a worker after grading. Reconstruct each batch from the visible trajectory only."""
from pathlib import Path
import json
import sys

from decision import Decisions, RefinedSession
from dynamic.decision import Decisions as Original

ROOT = Path(".").resolve()


def inputs(directory):
    msgs = json.loads((directory/"traj.json").read_bytes())["messages"]
    ids = {m.get("extra", {}).get("calibration_id"): i for i, m in enumerate(msgs) if m["role"] == "assistant"}
    choices, attempts = [[json.loads(l) for l in (directory/f"{key}.jsonl").read_bytes().splitlines()]
                         for key in ("choices", "attempts")]
    assert len(choices) == len(attempts)
    for k, (choice, attempt) in enumerate(zip(choices, attempts)):
        assert choice["calibration_id"] == attempt["calibration_id"]
        prev = attempts[k-1] if k else {}
        if not k:
            visible = [dict(role="user")]
        elif prev["outcome"] == "format_error":
            visible = [dict(role="user", extra=dict(interrupt_type="FormatError"))]
        else:
            begin = ids[prev["calibration_id"]]
            end = begin + 1
            while end < len(msgs) and msgs[end]["role"] == "tool":
                end += 1
            visible = msgs[begin:end]
        yield choice, visible, prev


def unfiltered_current(history, visible, prev):
    """Keep the prior E state by reproducing it. Change this batch alone, without sending a model request."""
    policy = RefinedSession(ROOT)
    try:
        for old, msgs, usage in history:
            assert policy.decide(msgs, usage)["effort"] == old["effort"]
        return Original.decide(policy, visible, prev)["effort"]
    finally:
        policy.close()


def check(directory, arm):
    policy = Decisions(arm, ROOT)
    original = Original("session", ROOT)
    history = []
    results = []
    try:
        for actual, visible, prev in inputs(directory):
            replayed = policy.decide(visible, prev)
            for key in ("effort", "input_sha256", "evidence", "tests", "move", "reason", "failures"):
                if replayed[key] != actual[key]:
                    raise ValueError((directory, actual["calibration_id"], key))
            baseline = original.decide(visible, prev)
            calls = actual["evidence"]["calls"]
            for c, raw in zip(calls, baseline["evidence"]["calls"], strict=True):
                assert c.get("original_issue", c["issue"]) == raw["issue"]
            changed = [c["issue"] for c in calls if c["issue"] != c.get("original_issue", c["issue"])]
            current = actual["effort"]
            if changed:
                assert arm == "E"
                current = unfiltered_current(history, visible, prev)
            results.append(dict(request_id=actual["calibration_id"], digest=actual["input_sha256"],
                                effort=replayed["effort"], previous_policy=baseline["effort"],
                                raw_current=current, changes=changed))
            history.append((actual, visible, prev))
    finally:
        policy.close()
        original.close()
    return results


if __name__ == "__main__":
    out = []
    for entry in sorted(ROOT.glob("runs/*/*/generated.json")):
        out.extend(check(entry.parent, entry.parent.parent.name))
    json.dump(out, sys.stdout, separators=(",", ":"))
