"""Exercise the worker's actual Recorder against the pinned tracker without importing mini."""
import ast
from hashlib import sha256
import importlib
from pathlib import Path
import sys
import time
from types import ModuleType, SimpleNamespace

import pytest

from .deploy import FROZEN
from .observe import History, analyze
from .session import append, write


@pytest.fixture
def trace(tmp_path, monkeypatch):
    scripts = FROZEN / "frozen/scripts"
    if not scripts.exists():
        pytest.skip("Step04 v2 frozen snapshot required")
    package = ModuleType("scripts")
    package.__path__ = [str(scripts)]
    monkeypatch.setitem(sys.modules, "scripts", package)
    for name in ("scripts.workspace_evidence", "scripts.progress_tracker"):
        monkeypatch.setitem(sys.modules, name, None)
        del sys.modules[name]
    tracker = importlib.import_module("scripts.progress_tracker").ProgressTracker
    source = Path(__file__).with_name("worker.py")
    tree = ast.parse(source.read_text(encoding="utf8"))
    tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Recorder"]
    namespace = dict(ProgressTracker=tracker, time=time, append=append, write=write)
    exec(compile(tree, str(source), "exec"), namespace)
    session = SimpleNamespace(directory=tmp_path, ids={"session_id":"f"*32}, history=History(),
        remaining=lambda: dict(remaining_budget=.1, remaining_seconds=600, remaining_steps=25))
    workspace = dict(head="test", version="a"*64, paths=[])
    recorder = namespace["Recorder"](session, {"head":"test"}, workspace.copy)

    def issue(*items, version="a", submitted=False, requested=None):
        step = 1 + len(rows)
        workspace["version"] = version*64 if version else None
        row = dict(step=step, attempt=1, session="f"*32, calibration_id=f"{step:032x}", outcome="action")
        calls = []
        for i, (cmd, output, code) in enumerate(items):
            calls.append(dict(command=cmd, command_sha256=sha256(cmd.encode()).hexdigest(), output=output,
                tool_call_id=f"{step}-{i}", index=i, returncode=code, exit_code=code,
                observation_sha256=sha256(output.encode()).hexdigest(), **analyze(cmd, output, code)))
        if submitted:
            calls.append(dict(submitted=True, returncode=0, exit_code=0, tool_call_id=f"{step}-{len(calls)}"))
        batch = dict(calls[-1], calls=calls, requested=requested or len(calls),
                     calibration_id=row["calibration_id"], issue="command_error" if any(
                         c.get("error") for c in calls) else None)
        recorder.record(row, batch)
        rows.append(recorder.last)
        assert recorder.last["steps_without_progress"] == recorder.tracker._idle
        return recorder.last

    rows = []
    return SimpleNamespace(issue=issue, rows=rows, history=session.history, recorder=recorder)


PASS = ("pytest -q", "1 passed in 0.20s", 0)
FAIL = ("pytest -q", "FAILED test_a.py::abc\n1 failed in 0.20s", 1)
COLLECT = ("pytest -q", "ERROR collecting test_a.py", 2)


def test_same_result_stalls_but_different_failure_and_version_reset(trace):
    trace.issue(FAIL)
    trace.issue(FAIL)
    trace.issue((FAIL[0], FAIL[1].replace("0.20s", "1.13s"), 1))
    assert [(p["progress"], p["steps_without_progress"]) for p in trace.rows] == [
        ("observed", 0), ("unchanged", 1), ("unchanged", 2)]
    assert trace.issue((FAIL[0], FAIL[1].replace("abc", "xyz"), 1))["progress"] == "observed"
    assert trace.issue(FAIL, version="b")["tests"] == "unknown"
    assert trace.issue(FAIL, version="b")["steps_without_progress"] == 0


@pytest.mark.parametrize("retry", [COLLECT, ("pytest -q", "no tests ran in 1.0s", 5),
                                   ("pytest -q", "output cut short", 0)])
def test_inconclusive_rerun_retires_previous_pass(trace, retry):
    trace.issue(PASS)
    p = trace.issue(retry)
    assert (p["tests"], p["covered"], p["tested_version"]) == ("unknown", 0, None)
    observations = trace.history.results(p["version"])
    assert len(observations) == 2 and observations[0]["status"] == "passed" and not observations[0]["current"]
    assert trace.issue(PASS)["tests"] == "passed"


def test_independent_commands_keep_their_evidence(trace):
    trace.issue(FAIL)
    trace.issue(("pytest -q tests/b.py", PASS[1], 0))
    p = trace.issue(COLLECT)
    assert p["covered"] == 1 and p["tests"] == "partial"
    assert trace.history.results(p["version"])[1]["current"]
    assert trace.issue(("git status", "", 0), version="b")["covered"] == 0
    trace.issue(("git status", "", 0), version="a")
    assert not any(t["current"] for t in trace.history.results("a"*64))
