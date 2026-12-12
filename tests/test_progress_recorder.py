import subprocess

import pytest

from scripts.calibration_report import lines, read
from scripts.progress_recorder import ProgressRecorder
from scripts.run_calibration import plan_for
from test_progress_tracker import ENV, SESSION, TARGET, pytest_run, ref, tree


LIMITS = dict(step_limit=6, wall_time_limit_seconds=50, cost_limit=1)


def test_observer_links_attempts_to_exact_test_ranges_and_never_reuses_old_results(tmp_path):
    snapshots = [
        (tree(0), []),
        (tree(0), [pytest_run(ref(), tree(0)["version"])]),
        (tree(2), [pytest_run(ref(2), tree(1)["version"], results={TARGET: "passed"})]),
        (tree(2), [pytest_run(ref(3), tree(2)["version"], results={TARGET: "passed"})]),
    ]
    offsets = []

    def capture(offset):
        offsets.append(offset)
        workspace, sessions = snapshots.pop(0)
        return {"cursor": offset + 10, "workspace": workspace, "sessions": sessions}

    recorder = ProgressRecorder(tmp_path, SESSION, ENV, LIMITS, [TARGET], capture)
    for i in (1, 2, 3):
        a = ref(i)
        event = {"calibration_id": a["calibration_id"], "exit_code": int(i == 1)}
        recorder.record(dict(a, estimate=.1), event)
        assert event["test_slice"] == [i - 1, i]
        assert recorder.tests[i - 1]["calibration_id"] == a["calibration_id"]
    recorder.record(dict(ref(4, outcome="format_error"), estimate=.2))
    recorder.record(ref(4, 2, "error"))
    assert offsets == [0, 10, 20, 30]
    assert read(tmp_path / "initial_workspace.json")["workspace"] == tree(0)
    data = lines(tmp_path / "progress.jsonl")
    assert [r["kind"] for r in data] == ["first_reproduction", "unverified_tests", "tests_passed",
                                         "format_error", "request_error"]
    assert data[1]["targets"] == "unknown" and data[2]["targets"] == "passed"
    assert all(r["capture_ms"] >= 0 for r in data)
    assert data[3]["remaining"]["estimated_usd"] == pytest.approx(.5)
    assert data[4]["remaining"]["estimated_usd"] is None and data[4]["remaining"]["requests"] == 1


def test_lost_probe_retains_action_but_discards_current_verification(tmp_path):
    def capture(offset):
        if offset > 0:
            raise subprocess.TimeoutExpired("read snapshot", 5)
        return {"cursor": 10, "workspace": tree(0), "sessions": []}

    recorder = ProgressRecorder(tmp_path, SESSION, ENV, LIMITS, [], capture)
    event = {"calibration_id": ref()["calibration_id"], "exit_code": 0}
    recorder.record(ref(), event)
    assert event["test_slice"] is None
    assert recorder.last["version"] is None and recorder.last["tests"] == "unknown"
    assert recorder.last["checks"] == [{"invalid": "probe_unavailable"}]
    assert recorder.last["exit_code"] == 0


def test_public_targets_are_opt_in_not_inferred_from_offline_verification():
    plan, _ = plan_for("example", mode="effort")
    assert plan["public_targets"] == {}
    iid = plan["instance_ids"][0]
    other, _ = plan_for("example", mode="effort", targets={iid: [TARGET]})
    assert other["public_targets"] == {iid: [TARGET]}
    assert plan["task"] == other["task"] and plan["system"] == other["system"]
    for invalid in ({"wrong_case": [TARGET]}, {iid: [TARGET, TARGET]}, {iid: ["not a test"]}, {iid: "abc"}):
        with pytest.raises(ValueError):
            plan_for("example", mode="effort", targets=invalid)
