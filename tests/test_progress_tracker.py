"""Only the executor's current, comparable evidence can support a task-progress claim."""

import pytest

from scripts.progress_tracker import ProgressTracker, action_issue, observation_facts
from scripts.workspace_evidence import fingerprint


ENV = {"head": "original", "python": "/opt/testbed/python", "cwd": "/testbed", "image": "a"}
SESSION = "a" * 32
TARGET = "tests/test_module.py::test_target"
OTHER = "tests/test_module.py::test_other"


def tree(v):
    return {"head": ENV["head"], "version": fingerprint(v), "paths": ["module.py"] if v else []}


def ref(step=1, retry=1, outcome="action"):
    return {"session": SESSION, "calibration_id": fingerprint([step, retry])[:32],
            "step": step, "attempt": retry, "outcome": outcome}


def pytest_run(a, version, **changes):
    outcomes = changes.pop("results", {TARGET: "failed", OTHER: "passed"})
    phases = {node: dict(setup="passed", call=v, teardown="passed") for node, v in outcomes.items()}
    return {**a, "step": str(a["step"]), "attempt": str(a["attempt"]), "cwd": ENV["cwd"], "python": ENV["python"],
            "environment_id": fingerprint(ENV), "environment_version": fingerprint("env"),
            "environment_end": fingerprint("env"), "version_start": version, "version_end": version,
            "selection_version": fingerprint(sorted(outcomes)), "duplicate_phase": False,
            "executed": len(outcomes), "selected": len(outcomes), "outcomes": phases, "collection_errors": [],
            "exit_code": int("failed" in outcomes.values()), "failure_ids": {TARGET: fingerprint("line 3")}, **changes}


def update(tracker, number=1, v=0, retry=1, action=None, **changes):
    a = ref(number, retry)
    workspace = tree(v)
    run = pytest_run(a, workspace["version"], **changes)
    return tracker.observe(a, action=dict(calibration_id=a["calibration_id"], exit_code=run["exit_code"],
                                          **(action or {})), workspace=workspace, sessions=[run])


@pytest.fixture
def work():
    return ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET])


def test_first_reproduction_repeated_failure_new_regression_and_fix_are_separate(work):
    initial = update(work)
    assert initial["kind"] == "first_reproduction" and initial["targets"] == "failed"
    assert initial["progress"] == "observed" and initial["revision"] == 0
    same = update(work, 2)
    assert same["kind"] == "test_failure" and same["steps_without_progress"] == 1
    assert same["checks"][0]["same_failure_after_edit"] is None
    repeated = update(work, 3, 1)
    assert repeated["kind"] == "repeated_failure" and repeated["checks"][0]["existing_failures"] == [TARGET]
    assert repeated["checks"][0]["same_failure_after_edit"] == [TARGET]
    assert repeated["steps_without_progress"] == 0 and repeated["revision"] == 1
    regression = update(work, 4, 2, results={TARGET: "passed", OTHER: "failed"})
    assert regression["kind"] == "new_regression" and regression["checks"][0]["new_failures"] == [OTHER]
    assert regression["checks"][0]["fixed"] == [TARGET]
    assert regression["targets"] == "passed" and regression["tests"] == "failed"
    other = update(work, 5, 3, failure_ids={TARGET: fingerprint("different assertion")})
    assert other["kind"] == "test_failure" and other["checks"][0]["same_failure_after_edit"] == []


def test_no_target_inference_from_an_arbitrary_failure_or_partial_pass():
    tracker = ProgressTracker(SESSION, ENV, tree(0))
    assert update(tracker)["kind"] == "test_failure"
    assert update(tracker, 2, 1, results={OTHER: "passed"})["targets"] == "unknown"
    tracker = ProgressTracker(SESSION, ENV, tree(0), targets=[TARGET, OTHER])
    partial = update(tracker, results={OTHER: "passed"})
    assert partial["tests"] == "passed" and partial["targets"] == "partial"
    assert partial["covered"] == 1 and partial["tested_version"] == tree(0)["version"]


def test_success_is_revoked_after_edit_in_same_or_following_action(work):
    passed = update(work, results={TARGET: "passed"})
    assert passed["targets"] == "passed"
    a = ref(2)
    edited = work.observe(a, action=dict(calibration_id=a["calibration_id"], exit_code=0), workspace=tree(1))
    assert edited["kind"] == "edited" and edited["tests"] == edited["targets"] == "unknown"
    assert edited["tested_version"] is None and edited["revision"] == 1
    stale = update(work, 3, 2, results={TARGET: "passed"}, version_start=tree(1)["version"],
                   version_end=tree(1)["version"])
    assert stale["checks"] == [{"invalid": "stale_or_unknown_version"}]
    assert stale["tests"] == "unknown"
    # A later run really did take place on the final version.
    assert update(work, 4, 2, results={TARGET: "passed"})["targets"] == "passed"


@pytest.mark.parametrize("overrides", [
    {"version_end": "stale"}, {"environment_id": fingerprint("new environment")},
    {"session": "other"}, {"step": "0"}, {"attempt": "2"}, {"calibration_id": "bad"},
    {"python": "/wrong"}, {"cwd": "/tmp"}, {"environment_end": fingerprint("changed")},
    {"exit_code": 2}, {"collection_errors": ["import"]}, {"executed": 0}, {"exit_code": 1},
    {"selected": 9}, {"duplicate_phase": True}, {"selection_version": None},
    {"outcomes": {TARGET: {"setup": "passed", "call": "passed", "teardown": "failed"}}},
    {"results": {TARGET: "skipped"}}, {"outcomes": {TARGET: {"setup": "failed"}}},
])
def test_untrusted_tests_can_never_establish_a_pass(work, overrides):
    row = update(work, **{"results": {TARGET: "passed"}, **overrides})
    assert row["tests"] == row["targets"] == "unknown"
    assert row["kind"] == "unverified_tests" and row["covered"] == 0


@pytest.mark.parametrize("overrides", [
    {"environment_version": fingerprint("new env"), "environment_end": fingerprint("new env")},
    {"selection_version": fingerprint("changed flags")}, {"results": {OTHER: "failed"}},
])
def test_incomparable_or_absent_baselines_do_not_create_regressions(work, overrides):
    update(work)
    row = update(work, 2, 1, **{"results": {TARGET: "failed", OTHER: "failed"}, **overrides})
    check = row["checks"][0]
    assert row["kind"] == "test_failure"
    assert check["new_failures"] is check["fixed"] is check["same_failure_after_edit"] is None
    missing = ProgressTracker(SESSION, ENV, tree(0))
    assert update(missing, v=1)["checks"][0]["new_failures"] is None


def test_flaky_clean_observations_are_not_a_reliable_baseline(work):
    update(work)
    changed = update(work, 2, results={TARGET: "passed", OTHER: "passed"})
    assert changed["tests"] == "unknown" and changed["kind"] == "unverified_tests"
    later = update(work, 3, 1, results={TARGET: "passed", OTHER: "failed"})
    assert later["checks"][0]["new_failures"] is None


def test_invalid_format_has_no_command_and_never_advances_a_logical_step(work):
    error = ref(outcome="format_error")
    row = work.observe(error)
    assert row["kind"] == "format_error" and row["exit_code"] is None and row["steps_without_progress"] == 0
    for bad in (error, ref(2), dict(ref(1, 2), session="foreign")):
        with pytest.raises(ValueError, match="mismatched"):
            work.observe(bad)
    with pytest.raises(ValueError):
        work.observe(ref(1, 2), action={"calibration_id": "bad"})
    assert update(work, retry=2)["kind"] == "first_reproduction"


def test_tool_environment_and_missing_probe_are_distinguished(work):
    assert action_issue("rg name", "bash: rg: command not found", 127) == "environment_error"
    assert action_issue("grep x", "", 1) == "search_empty"
    assert action_issue("grep x | false", "", 1) == "command_error"
    assert action_issue("python -m pytest", "No module named pytest", 1) == "environment_error"
    assert action_issue("cat", "No module named my_application", 1) == "command_error"
    assert action_issue("cat", "1 failed", 0) is None
    assert action_issue("cat", "", 1, True) == "tool_error"
    for i, (cmd, code, output, expected) in enumerate([
        ("rg x", 127, "rg: command not found", "environment_error"),
        ("grep foo bar", 0, "x", "observation"),
        ("grep foo bar", 0, "x", "observation"),
        ("python -m pytest", 0, "all passed", "unverified_tests"),
    ], 1):
        a = ref(i)
        observed = observation_facts(cmd, dict(returncode=code, raw_output=output))
        action = dict(calibration_id=a["calibration_id"], exit_code=code, **observed)
        row = work.observe(a, action=action, workspace=tree(0))
        assert row["kind"] == expected and row["tests"] == "unknown"
        assert row["steps_without_progress"] == int(i == 3)
