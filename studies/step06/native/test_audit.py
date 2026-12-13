"""Small fixtures for action accounting, independent of the model and the Docker daemon."""
import json

import pytest

from .audit import actions_for, digest, MARKER


def batch(*commands, submitted=False):
    actions = [{"command_sha256": digest(s), "exit_code": 0} for s in commands]
    calls = [{"id": str(i), "function": {"name": "bash", "arguments": json.dumps({"command": s})}}
             for i, s in enumerate(commands)]
    results = [{"tool_call_id": str(i), "extra": {"returncode": 0, "raw_output": "ok"}} for i in range(len(commands))]
    return {"calls": actions, "submitted": submitted, "requested": len(calls)}, {"tool_calls": calls}, results


def test_multi_and_nonleading_marker():
    record, reply, outputs = batch("pwd", "ls")
    outputs[1]["extra"]["raw_output"] = "patch\n" + MARKER + "\n"
    assert actions_for(record, reply, outputs) == (2, 2, 1)
    assert not outputs


def test_early_submit_skips_later_actions():
    record, reply, _ = batch("pwd", "submit", "skipped", submitted=True)
    record["calls"].pop()
    assert actions_for(record, reply, []) == (3, 2, 0)


def test_reject_mismatched_call_and_command():
    a, b, outputs = batch("pwd", "ls")
    with pytest.raises(ValueError, match="tool result"):
        actions_for(a, b, outputs[::-1])
    a["calls"][0]["command_sha256"] = "forged"
    with pytest.raises(ValueError, match="command"):
        actions_for(a, b, outputs)
