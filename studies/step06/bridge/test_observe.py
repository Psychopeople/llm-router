import json
from pathlib import Path

import pytest

from .observe import analyze, History


@pytest.mark.parametrize("command,output,exit_code,status", [
    ("pytest -q", "====== 3 passed, 1 skipped in 0.15s ======", 0, "passed"),
    ("pytest", "1 failed, 4 passed in 1.23s", 1, "failed"),
    ("pytest", "no tests ran in 0.23s", 5, "no_tests"),
    ("pytest", "ERROR collecting test_io", 2, "collection_error"),
    ("python bin/test a.py", "== tests finished: 45 passed, 1 failed, in 0.3 seconds ==", 1, "failed"),
    ("python bin/test", "== tests finished: 3 passed, 2 expected to fail, in 3.4 seconds ==", 0, "passed"),
    ("python -m unittest", "Ran 4 tests in 0.03s\n\nOK", 0, "passed"),
    ("python tests/runtests.py", "Ran 4 tests in 0.04s\n\nFAILED (errors=1)", 1, "failed"),
    ("pytest -q", "4 passed in 0.01s", 1, "partial"),
    ("pytest", "9 skipped in 0.10s", 0, "no_tests"),
])
def test_runners(command, output, exit_code, status):
    assert analyze(command, output, exit_code)["test"]["status"] == status


def test_no_false_success_or_hidden_pipeline_error():
    assert analyze("echo '4 passed'", "4 passed in 1.0s", 0)["test"] is None
    assert not analyze("pytest || echo '4 passed in 1.0s'", "4 passed in 1.0s", 0)["test"]["direct"]
    assert not analyze("echo '1 passed in 1.0s'; pytest", "1 passed in 1.0s", 0)["test"]["direct"]
    assert analyze("cd /testbed && PYTHONPATH=. pytest", "1 passed in 1.0s", 0)["test"]["direct"]
    error = analyze("rg a | head", "bash: line 1: rg: command not found", 0)
    assert error["error"] == "tool_missing"
    missing = analyze("python -m pytest", "python: No module named pytest", 1)
    assert missing["error"] == "dependency_missing"
    history = History()
    for i in (1, 2):
        history.add(i, [error, error], {})
    assert [e["prior_failed_turns"] for e in history.errors] == [0, 0, 1, 1]
    history.add(3, [analyze("pytest", "3 passed in 0.02s", 0)], dict(version="a", previous_version="a"))
    assert history.results("a")[0]["current"] and not history.results("b")[0]["current"]


def test_real_observations_if_available():
    path = Path("experiments/step06-wide-20261213T1143Z/snapshots")
    if not path.exists():
        pytest.skip("Local raw Step06 snapshots not distributed in Git")
    files = list(path.glob("llm-router-*/runs/*/*/*.traj.json"))
    counts = dict(rg=0, pytest=0, sympy=0, probe=0)
    for f in files:
        messages = json.loads(f.read_text(encoding="utf8"))["messages"]
        commands = {tc["id"]: json.loads(tc["function"]["arguments"])["command"]
                    for m in messages for tc in m.get("tool_calls") or []}
        for m in messages:
            if m["role"] != "tool":
                continue
            info = m["extra"]
            raw = info["raw_output"]
            out = analyze(commands[m["tool_call_id"]], raw, info["returncode"], info.get("exception_info"))
            if "rg: command not found" in raw:
                assert out["tool"] == "rg"
                counts["rg"] += 1
            if "No module named pytest" in raw or "pytest: command not found" in raw:
                assert out["tool"] == "pytest"
                counts["pytest"] += 1
            if "tests finished:" in raw and "sympy__" in f.name:
                assert out["test"]["status"] in ("passed", "failed")
                counts["sympy"] += 1
            if "No module named 'probe'" in raw:
                assert out["error"] == "observer_error"
                counts["probe"] += 1
    assert len(files) == 48 and counts == dict(rg=29, pytest=16, sympy=12, probe=1)
