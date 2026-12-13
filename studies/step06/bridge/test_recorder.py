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


@pytest.mark.parametrize("command,output,exit_code", [
    ("pytest -q | tail", "1 failed in 0.20s", 0),
    ("pytest -q|tail", "1 failed in 0.20s", 1),
    ("printf '1 failed in 0.20s'; pytest -q", "1 failed in 0.20s", 0),
    ("pytest || printf '1 failed in 0.20s'", "1 failed in 0.20s", 0),
    ("pytest -q", "1 failed in 0.20s", 0),
    ("pytest a; pytest b", "1 failed in 0.20s\n1 passed in 0.1s", 0),
])
def test_candidate_failure_is_not_an_assertion_failure(trace, command, output, exit_code):
    p = trace.issue((command, output, exit_code))
    assert p["tests"] == "unknown" and not p["covered"]
    event, = trace.history.errors
    assert event["error"] == "suspected_test_failure" and event["confidence"] == "candidate"
    assert event["source"] == "runner_summary" and event["tool_call_id"] == "1-0"
    assert event["limitations"] and event["version"] == "a"*64
    assert not trace.history.results(p["version"])[0]["current"]


def test_untrusted_pass_missing_tool_and_real_failure(trace):
    assert trace.issue(("printf '1 passed in 0.20s'; pytest", PASS[1], 0))["tests"] == "unknown"
    assert trace.issue(("pytest | tail", "bash: pytest: command not found\n1 passed in 0.2s", 0))["tests"] == "unknown"
    error = trace.history.errors[-1]
    assert (error["error"], error["source"], error["confidence"]) == ("tool_missing", "tool_output", "observed")
    assert trace.history.tests[-1]["status"] == "unavailable"
    assert trace.issue(FAIL)["tests"] == "failed"
    assert trace.history.errors[-1]["error"] == "test_failure"
    assert trace.history.errors[-1]["confidence"] == "verified"


def test_only_same_version_and_unambiguous_call_can_be_verified(trace):
    p = trace.issue(FAIL, version="b")
    test, = trace.history.tests
    assert test["version_before"] == "a"*64 and test["version_after"] == "b"*64
    assert test["version"] is None and test["limitations"] == ["workspace_changed"]
    assert p["covered"] == 0 and trace.history.errors[0]["error"] == "suspected_test_failure"
    assert trace.issue(PASS, version=None)["tests"] == "unknown"
    assert trace.issue(PASS, requested=3)["tests"] == "unknown"
    assert trace.issue(PASS, requested=3)["tests"] == "unknown"


def test_actual_batch_stops_at_submission_and_keeps_boundaries(trace):
    # Load the real flush and execute methods without importing the optional mini runtime.
    from .api import digest
    class Submitted(Exception):
        messages = [{"extra":{"submission":"patch"}}]

    class Env:
        def execute(self, action):
            if action["command"] == "submit":
                raise Submitted()
            return {"output":FAIL[1], "returncode":1}

    agent = SimpleNamespace(digest=digest, fingerprint=digest, append=append)
    namespace = dict(Submitted=Submitted, agent=agent, analyze=analyze, time=time)
    for path, name in (("../native/executor.py", "RecordingEnvironment"), ("worker.py", "PassiveEnvironment")):
        source = Path(__file__).parent / path
        tree = ast.parse(source.read_text(encoding="utf8"))
        tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == name]
        exec(compile(tree, str(source), "exec"), namespace)
    recorder = trace.recorder
    samples = iter(["a", "b", "b"])
    recorder.reader = lambda: dict(head="test", version=next(samples)*64, paths=[])
    model = SimpleNamespace(current=dict(session="f"*32, calibration_id="1"*32, outcome="action",
                                        step=1, attempt=1), recorder=recorder, batch_size=4,
                            call_ids=["first", "second", "submit", "skipped"], directory=recorder.session.directory)
    env = namespace["PassiveEnvironment"](Env(), model)
    env.execute({"command":"pytest -q"})
    env.execute({"command":"pytest -q"})
    with pytest.raises(Submitted):
        env.execute({"command":"submit"})
    p = recorder.last
    assert p["kind"] == "submitted" and p["tests"] == "unknown"
    assert [r["tool_call_id"] for r in trace.history.recent] == ["first", "second", "submit"]
    first, second = trace.history.tests
    assert first["version"] == "a"*64 and first["version_after"] == second["version_before"]
    assert second["version"] is None and second["version_after"] == "b"*64
    assert first["requested"] == 4 and first["executed"] == 3
    assert all(e["error"] == "suspected_test_failure" and "multi_tool" in e["limitations"]
               for e in trace.history.errors)
    assert trace.history.recent[-1]["evidence"]["source"] == "submission"


def test_multi_tool_without_intermediate_snapshot_is_not_bound_to_batch_version(trace):
    p = trace.issue(PASS, FAIL)
    assert p["tests"] == "unknown" and not p["covered"]
    assert all(t["version"] is None and t["batch_version_after"] == "a"*64 for t in trace.history.tests)
    assert trace.history.errors[0]["error"] == "suspected_test_failure"
