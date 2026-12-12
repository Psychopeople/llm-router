import json

import pytest

from scripts import calibration_report as report
from scripts.replay_progress import main as run_replay
from scripts.replay_progress import replay
from scripts.run_swebench_suite import write_json
from test_effort_ledger import fake_run, IID, write_lines


async def test_read_only_replay_is_independent_of_posthoc_data(tmp_path, gateway, monkeypatch, capsys):
    plan = await fake_run(tmp_path, gateway, monkeypatch, ("low",))
    public = tmp_path / "baseline" / IID / "visible.json"
    public.write_text("offline content cannot be loaded")
    directory = tmp_path / "low" / IID
    (directory / "visible.json").write_text("offline content cannot be loaded")
    (directory / "broad.json").write_text("offline content cannot be loaded")
    (tmp_path / "low" / "evaluation.json").write_text("offline content cannot be loaded")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    run_replay([str(tmp_path), "--group", "low"])
    summary = json.loads(capsys.readouterr().out)
    assert summary["attempts"] == 3 and summary["versioned"] == 3
    assert summary["events"] == {"format_error": 1, "environment_error": 1, "empty_submission": 1}
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before
    legacy = replay(directory, {"limits": plan["limits"]})
    assert all(r["version"] is None and r["tests"] == "unknown" for r in legacy)


async def test_saved_state_cannot_replace_raw_execution_records(tmp_path, gateway, monkeypatch):
    await fake_run(tmp_path, gateway, monkeypatch, ("medium",))
    directory = tmp_path / "medium" / IID
    progress = directory / "progress.jsonl"
    rows = report.lines(progress)
    for bad in (dict(rows[1], targets="passed"), dict(rows[1], calibration_id="wrong"),
                dict(rows[1], remaining=dict(rows[1]["remaining"], requests=9000))):
        write_lines(progress, [rows[0], bad, rows[2]])
        with pytest.raises(ValueError, match="Replayed|budget"):
            report.build(tmp_path, ledger_only=True)
    write_lines(progress, rows)
    actions = directory / "actions.jsonl"
    events = report.lines(actions)
    for field, value in (("test_slice", [0, 4]), ("issue", "search_empty"), ("exit_code", 0)):
        write_lines(actions, [dict(events[0], **{field: value}), events[1]])
        with pytest.raises(ValueError, match="test records|tool evidence"):
            report.build(tmp_path, ledger_only=True)
    write_lines(actions, events)
    write_json(directory / "agent_tests.json", [{"step": "1"}])
    with pytest.raises(ValueError, match="Orphaned"):
        report.build(tmp_path, ledger_only=True)
