"""Run actual gateway routing in memory, with no live model, SWE data or evaluator."""

import csv
import hashlib
import json

import pytest

import conftest
from app.progress import ProgressDelta
from scripts import calibration_report as report
from scripts import run_calibration as runner
from scripts.effort_plan import DEFAULT_STRATEGIES, ABLATIONS, PROGRESS, session_for
from scripts.progress_recorder import ProgressRecorder
from scripts.progress_tracker import observation_facts
from scripts.run_swebench_suite import write_json


IID = "example__repo-1"
USAGE = dict(input_tokens=100, output_tokens=20, output_tokens_details={"reasoning_tokens": 7},
             input_tokens_details={"cached_tokens": 40, "cache_creation_tokens": 50,
                                   "cache_write_tokens_details": {"ttl_30m_tokens": 40, "ttl_12h_tokens": 10}})


def write_lines(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


async def fake_run(root, gateway, monkeypatch, strategies=(*DEFAULT_STRATEGIES, PROGRESS)):
    plan, config = runner.plan_for(root.name, mode="effort", strategies=strategies, cases={IID: "test_x.py"},
                                   shadow=True)
    user = {"role": "user", "content": "Fix this bug"}
    system = {"role": "system", "content": "One native action"}
    write_json(root / "manifest.json", plan)
    baseline = root / "baseline" / IID
    baseline.mkdir(parents=True)
    environment = {"id": "known", "head": "original"}
    write_json(baseline / "visible.json", {"environment": environment})
    gateway.config = config
    for p in gateway.config["profiles"]:
        p.update(api_key_env="", base_url="http://upstream.local/v1")
    gateway.save()
    gateway.log = root / "routing.jsonl"
    monkeypatch.setitem(conftest.NATIVE_RESPONSE, "usage", USAGE)
    monkeypatch.setitem(conftest.NATIVE_RESPONSE, "model", plan["model"])

    async with gateway.run() as client:
        for group in plan["groups"]:
            session = session_for(plan, group, IID)
            tag = plan["arms"][group]["model"]
            directory = root / group / IID
            directory.mkdir(parents=True)
            recorder = ProgressRecorder(directory, session, environment, plan["limits"], [],
                                        lambda offset: dict(cursor=0, sessions=[], workspace={
                                            "head": "original", "version": sha("clean"), "paths": []}))
            attempts, actions, messages = [], [], [system, user]
            for step, attempt, command in [(1, 1, None), (1, 2, "rg name"), (2, 1, "submit")]:
                key = sha(f"{session}/{step}/{attempt}")[:32]
                headers = {"X-Session-Id": session, "X-Router-Calibration-Id": key,
                           "X-Agent-Step": str(step), "X-Agent-Attempt": str(attempt),
                           "X-Router-Ablation": ",".join(ABLATIONS)}
                if recorder.last:
                    headers["X-Router-Progress"] = ProgressDelta.for_request(recorder.last, key).model_dump_json()
                reply = await client.post("/v1/chat/completions", headers=headers, json={
                    "model": tag, "messages": [system, user], "tools": [
                        {"type": "function", "function": {"name": "bash", "parameters": {"type": "object"}}}],
                })
                assert reply.status_code == 200
                response = reply.json()
                extra = dict(calibration_id=key, response=response, cost=.0000189)
                event = None
                observed = None
                if command:
                    extra.update(actions=[{"command": command}])
                    event = dict(calibration_id=key, command_sha256=sha(command), exit_code=127 if step == 1 else 0,
                                 action_ms=9, returned_as="tool", submitted=step == 2)
                    if step == 2:
                        event.update(patch_sha256=sha(""), empty=True)
                    else:
                        observed = dict(raw_output="rg: command not found", returncode=127)
                        event.update(observation_facts(command, observed))
                    actions.append(event)
                else:
                    extra.update(interrupt_type="FormatError")
                messages.append({"extra": extra})
                if observed:
                    messages.append({"role": "tool", "extra": observed})
                attempts.append(dict(calibration_id=key, step=step, attempt=attempt, session=session,
                                     outcome="action" if command else "format_error", estimate=.0000189,
                                     model=plan["model"], usage=response["usage"], elapsed_s=.03))
                recorder.record(attempts[-1], event)
            stats = {"api_calls": 3, "instance_cost": .0000567}
            write_json(directory / "environment.json", environment)
            write_json(directory / "agent_tests.json", recorder.tests)
            write_json(directory / "result.json", {"model_calls": 3, "cost": .0000567, "session": session,
                       "patch_sha256": sha(""), "status": "Submitted", "patch_bytes": 0, "duration_s": 1})
            write_json(directory / f"{IID}.traj.json", {"messages": messages, "info": {
                "submission": "", "exit_status": "Submitted", "model_stats": stats}})
            write_json(directory / "prediction.json", {"instance_id": IID, "model_name_or_path": group,
                                                       "model_patch": ""})
            write_lines(directory / "attempts.jsonl", attempts)
            write_lines(directory / "actions.jsonl", actions)
    runner.collect_predictions(root, plan)
    return plan


async def test_three_fixed_and_two_automatic_paths_join_once_and_preserve_empty_submissions(tmp_path, gateway,
                                                                                           monkeypatch):
    plan = await fake_run(tmp_path, gateway, monkeypatch)
    assert report.build(tmp_path, ledger_only=True) == "Reconciled 15 attempts in 5 groups"
    assert not (tmp_path / "summary.json").exists()
    with (tmp_path / "ledger.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len({r["calibration_id"] for r in rows}) == len(rows) == 15
    assert {r["decision_path"] for r in rows} == {"progress_rule", "explicit", "fast_rule"}
    assert {r["group"] for r in rows} == set(plan["groups"])
    assert {r["protocol"] for r in rows} == {"native"}
    for group in plan["groups"]:
        retry, action, submit = [r for r in rows if r["group"] == group]
        assert retry["outcome"] == "format_error" and retry["command_exit"] == ""
        assert action["command_exit"] == "127" and action["attempt"] == "2"
        assert submit["submitted"] == "True" and submit["step"] == "2"
        assert all(row["profile"] == row["target_effort"] for row in (retry, action, submit))
        if group in ("low", "medium", "high"):
            assert {row["profile"] for row in (retry, action, submit)} == {group}
        assert action["action_ms"] == "9" and float(action["context_ms"]) >= 0
        assert action["kind"] == "environment_error" and float(action["capture_ms"]) >= 0
        assert submit["progress_from"] == action["calibration_id"] and submit["progress_status"] == "accepted"
        assert submit["effort_mode"] == ("active" if group == PROGRESS else "shadow")
        assert submit["effort_rule"] == "M_environment_error"
        assert action["effort_rule"] == "retry_same_effort"
        assert all(r["effort_profile"] == r["effort_recommended"] == "medium" for r in (retry, action, submit))
        # Offline grades are entirely absent until this point.
        write_json(tmp_path / group / IID / "agent_tests.json", [])
        write_json(tmp_path / group / "evaluation.json", {"submitted_ids": [IID], "empty_patch_ids": [IID]})
    rendered = report.build(tmp_path)
    assert rendered.count("空补丁") == 5
    assert "| auto-progress | 实际选档 |" in rendered and rendered.count("| 影子记录 |") == 4
    assert rendered.count("M_environment_error") == 5
    summary = report.read(tmp_path / "summary.json")
    for g in summary["groups"].values():
        assert g["retries"] == g["formats"] == 1
        assert g["cost"] == pytest.approx(.0000567)
        assert g["priced"] == g["requests"] == 3
        assert g["effort_recommended"] == g["effort_profiles"] == {"medium": 3}
        assert g["effort_blocks"] == {}


async def test_corrupt_ledger_rejected_before_writing_outputs(tmp_path, gateway, monkeypatch):
    plan = await fake_run(tmp_path, gateway, monkeypatch, strategies=("high", "auto-router"))
    rows = gateway.records()
    for change in ({"rule": "H2_regression"}, {"recommended": "low"}, {"profile": "low"}, {"mode": "active"},
                   {"used": 13}, {"stall_observed": True}):
        altered = dict(rows[0], progress_policy=dict(rows[0]["progress_policy"], **change))
        write_lines(gateway.log, [altered, *rows[1:]])
        with pytest.raises(ValueError, match="progress policy"):
            report.build(tmp_path, ledger_only=True)
    for change in ({"attempt_index": 3}, {"profile": "medium"}, {"recommended_profile": "low"},
                   {"decision_path": "forced"}, {"target_effort": "low"}, {"session_id": "wrong"},
                   {"step_index": 0}, {"masking_triggered": True}, {"estimated_cost_usd": 0}, {"ablations": []},
                   {"progress_status": "accepted"}, {"progress_digest": sha("wrong")}):
        write_lines(gateway.log, [dict(rows[0], **change), *rows[1:]])
        with pytest.raises(ValueError):
            report.build(tmp_path, ledger_only=True)
    for invalid in (rows[1:], rows + [rows[0]], rows + [dict(rows[0], calibration_id="unmatched")]):
        write_lines(gateway.log, invalid)
        with pytest.raises(ValueError):
            report.build(tmp_path, ledger_only=True)
    write_lines(gateway.log, rows)
    path = tmp_path / "high" / IID / "actions.jsonl"
    actions = report.lines(path)
    write_lines(path, actions + [actions[0]])
    with pytest.raises(ValueError, match="duplicated"):
        report.build(tmp_path, ledger_only=True)
    write_lines(path, actions)
    plan["arms"]["auto-router"]["strategy"] = PROGRESS
    write_json(tmp_path / "manifest.json", plan)
    with pytest.raises(ValueError, match="Control condition"):
        report.build(tmp_path, ledger_only=True)
    assert not (tmp_path / "ledger.csv").exists()
