"""Offline reconstruction must not read later actions or evaluation results as router input."""
import csv
import json
from pathlib import Path
import subprocess
import sys

from scripts.run_swebench_suite import write_json
from test_effort_ledger import fake_run, IID

ROOT = Path(__file__).resolve().parents[1]


def test_legacy_inputs_recover_only_preceding_executor_facts():
    from scripts.replay_effort import legacy_deltas
    session = "a" * 32

    def step(command):
        return {"role": "assistant", "extra": {"response": {"usage": {}}, "actions": [{"command": command}]}}

    def result(code, output):
        return {"role": "user", "extra": {"returncode": code, "raw_output": output}}

    rejected = {"role": "user", "extra": {"response": {"usage": {}}, "interrupt_type": "FormatError"}}
    history = [{"role": "user", "content": "pytest failed"}, rejected, step("rg x"),
               result(127, "rg: command not found"), step("pytest test_x.py"),
               result(0, "1 passed"), step("grep missing x"), result(1, ""), step("submit")]
    seen = legacy_deltas(history, session)
    assert [r.kind if r else None for r in seen] == [
        None, "format_error", "environment_error", "unverified_tests", "search_empty"]
    assert all(r.version is None and r.tests == "unknown" and not r.evidence for r in seen[1:])
    assert [(r.step, r.attempt) for r in seen[1:]] == [(1, 1), (1, 2), (2, 1), (3, 1)]
    assert legacy_deltas(history[:-2] + [result(0, "new result"), step("submit")], session)[:-1] == seen[:-1]
    # No claim can be inferred from an unbound or absent observation.
    assert legacy_deltas([step("rg x"), step("submit")], session) == [None, None]


def test_historical_recheck_never_executes_changed_commands(tmp_path):
    case = "astropy__astropy-12907"
    path = tmp_path / "native" / case
    path.mkdir(parents=True)
    write_json(path / (case + ".traj.json"), {"messages": [
        {"role": "assistant", "extra": {"actions": [{"command": "unreviewed"}]}}]})
    dest = tmp_path.parent / (tmp_path.name + "-recheck")
    p = subprocess.run([sys.executable, "tests/check_progress_history.py", str(tmp_path), "--out", str(dest)],
                       cwd=ROOT, capture_output=True)
    assert p.returncode and b"unreviewed command" in p.stderr.lower()
    assert not dest.exists()


async def test_replay_prefixes_actual_and_simulated_are_separate(tmp_path, gateway, monkeypatch):
    root = tmp_path / "run"
    root.mkdir()
    await fake_run(root, gateway, monkeypatch, ("low",))
    directory = root / "low" / IID
    traj = directory / (IID + ".traj.json")
    data = json.loads(traj.read_text())
    markers = [m for m in data["messages"] if "calibration_id" in m.get("extra", {})]
    for i, m in enumerate(markers):
        m.update(role="user" if i == 0 else "assistant", content="retry" if i == 0 else "")
    data["messages"][1]["content"] = "ValueError: example"
    data["messages"][-1]["content"] = "never expose future response"
    write_json(traj, data)
    for path in (root / "baseline" / IID / "visible.json", directory / "broad.json", root / "low" / "evaluation.json"):
        path.write_text("no access to posthoc data")
    original = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    dest = tmp_path / "replayed"
    args = [sys.executable, "-m", "scripts.replay_effort", str(root), "--group", "low", "--out", str(dest),
            "--rounds", "3"]
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert result.returncode == 0, result.stderr
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == original
    with (dest / "decisions.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3
    assert [r["evidence_kind"] for r in rows] == ["initial", "format_error", "environment_error"]
    assert [r["attempt"] for r in rows] == ["1", "2", "1"]
    assert all(r["tests"] == r["targets"] == "unknown" and r["new_failures"] == "" for r in rows)
    assert all(r["conflicts"] == r["repairs"] == "0" for r in rows)
    assert all(r["actual"] == "low" and r["new_profile"] == "medium" for r in rows)
    assert rows[0]["old_recommended"] == "high"
    assert rows[1]["new_reason"] == "retry_same_effort"
    summary = json.loads((dest / "summary.json").read_text())
    assert summary["requests"] == 3 and summary["timing"]["n"] == 9
    assert summary["new_profile"] == {"medium": 3}
    assert summary["new_blocks"] == {} and summary["old_blocks"] == {}
    assert summary["new_switches"] == 0
    assert summary["old_matches_actual"] == sum(r["old_profile"] == r["actual"] for r in rows)
    assert summary["verified"] == 0 and summary["forecast_source"] == "manifest"
    assert "never expose" not in (dest / "decisions.csv").read_text(encoding="utf-8-sig")
    # Never overwrite an existing report or write into the source run.
    for unsafe in (dest, root / "another-report"):
        blocked = subprocess.run(args[:6] + ["--out", str(unsafe)], cwd=ROOT, capture_output=True)
        assert blocked.returncode != 0 and not (root / "another-report").exists()
