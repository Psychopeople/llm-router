"""Offline mini 2.4.6 integration. Replace completion before running the official agent."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from .api import Group, digest


def check(folder, plan, mode):
    from check_calibration_agent import Shell, SUBMIT, fake_response
    from app.progress import ProgressDelta
    from .worker import episode
    from native.executor import official
    from jinja2 import Template

    shell = Shell()
    calls, receipts = [], {}
    fixture = (["ls", "pwd"], [], [], [SUBMIT, "never"])
    config = dict(group=mode, mode=mode)
    if mode.startswith("external_"):
        config["router"] = {"factory":"studies.step06.bridge.mock:Cycle"}
    group = Group(config)

    @contextmanager
    def environment(instance, pin):
        yield shell, dict(head="head", image="same")

    def complete(**kwargs):
        idx = len(calls)
        calls.append(kwargs)
        h = kwargs["extra_headers"]
        assert "X-Router-Ablation" not in h
        if mode == "auto_progress":
            assert "X-Force-Profile" not in h
        if idx:
            p = ProgressDelta.model_validate_json(h["X-Router-Progress"])
            assert p.calibration_id == calls[-2]["extra_headers"]["X-Router-Calibration-Id"]
        sid, key = h["X-Session-Id"], h["X-Router-Calibration-Id"]
        selected = h.get("X-Force-Profile", "medium")
        receipts[sid, key] = dict(session_id=sid, calibration_id=key, profile=selected,
            wire_effort=selected, wire_model="gpt-6-luna", prompt_cache_key=sid,
            status="completed" if fixture[idx] else "incomplete",
            step_index=int(h["X-Agent-Step"]), attempt_index=int(h["X-Agent-Attempt"]),
            progress_status="initial" if not idx else "accepted", progress_from=p.calibration_id if idx else None,
            prompt_tokens=100, completion_tokens=20, reasoning_tokens=15, cached_tokens=40,
            cache_write_tokens=50, estimated_cost_usd=.00001765)
        return fake_response(calls=[json.dumps({"command": c}) for c in fixture[idx]],
                             finish=None if fixture[idx] else "length")

    iid, task = "pytest-dev__pytest-7432", "visible problem"
    with patch("litellm.completion", side_effect=complete):
        result = episode(folder, plan, dict(problem_statement=task, gold="FORBIDDEN"), dict(issue=iid),
                         group, 1, workspace=environment, lookup=lambda s,k: receipts[s,k],
                         reader=lambda env,actual: lambda: dict(head="head", version="a"*64, paths=[]))
    dst = folder / "runs" / mode / iid
    def rows(name):
        return list(map(json.loads, (dst / (name + ".jsonl")).read_text().splitlines()))
    assert shell.executed == ["ls", "pwd", SUBMIT] and shell.config.env == {}
    assert result["status"] == "Submitted" and result["model_calls"] == 4 and result["total_tokens"] == 480
    assert round(result["cost"]*1e9) == 4 * 17650
    assert len(rows("attempts")) == len(rows("progress")) == len(rows("requests")) == 4
    assert [(r["step"],r["attempt"]) for r in rows("requests")] == [(1,1),(2,1),(2,2),(2,3)]
    states = [json.loads((dst / "inputs" / (r["request_id"] + ".json")).read_text()) for r in rows("requests")]
    assert [len(s["messages"]) for s in states] == [2,5,6,7]
    assert len(states[1]["recent_tool_results"]) == len(states[1]["recent_tool_calls"]) == 2
    assert [r["tool_call_id"] for r in states[1]["recent_tool_results"]] == ["call_0", "call_1"]
    assert states[3]["previous_effort"] == states[1]["previous_effort"]
    assert [e["attempt"] for e in states[3]["error_history"] if e["error"] == "format_error"] == [1, 2]
    assert states[3]["modified_files"] == []
    assert abs(states[3]["progress"]["remaining"]["estimated_usd"] - states[3]["remaining_budget"]) < 1e-10
    assert states[3]["remaining_steps"] == 27 and states[3]["cache_statistics"]["read_tokens"] == 120
    assert "FORBIDDEN" not in json.dumps(states)
    templates = official()["agent"]
    for sent, s in zip(calls, states, strict=True):
        assert sent["parallel_tool_calls"] and "tool_choice" not in sent
        assert s["messages"][0]["content"] == sent["messages"][0]["content"] == Template(templates["system_template"]).render()
        assert s["messages"][1]["content"] == sent["messages"][1]["content"] == Template(templates["instance_template"]).render(task=task)
    if mode == "external_step":
        assert [r["gateway_effort"] for r in rows("requests")] == ["low","medium","high","low"]
    print("PASS", mode, "P2, batched calls, format retries, accounting, submission")
    return digest(calls[0]["messages"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--docker", action="store_true")
    args = parser.parse_args()
    home = Path.cwd()
    sys.path[:0] = [str(home / "code"), str(home / "code/tests"), str(home / "studies/step06")]
    os.environ.update(HF_DATASETS_OFFLINE="1", HF_HUB_OFFLINE="1", LITELLM_LOCAL_MODEL_COST_MAP="True",
                      MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="1", PYTHON_DOTENV_DISABLED="1")
    from scripts.run_calibration import plan_for
    from .api import MODES
    plan, _ = plan_for(home.name, mode="effort", strategies=["auto-progress"], progress_version="v2",
                       cases={"pytest-dev__pytest-7432":"unused.py"})
    with tempfile.TemporaryDirectory() as tmp:
        assert len({check(Path(tmp), plan, mode) for mode in sorted(MODES)}) == 1
    if args.docker:
        from .worker import sandbox, capture
        case = next(c for c in json.loads((home / "experiment.json").read_text())["cases"]
                    if c["issue"] == "scikit-learn__scikit-learn-13135")
        with sandbox(dict(instance_id=case["issue"], base_commit=case["base_commit"]), case) as (env, actual):
            assert "PYTEST_PLUGINS" not in env.config.env
            before = capture(env, actual)()
            response = env.execute({"command": "cd /testbed && PYTHONPATH=. pytest -q "
                                   "sklearn/preprocessing/tests/test_discretization.py --disable-warnings --maxfail=1"})
            assert before["version"] and "No module named 'probe'" not in response["output"]
            print("Docker #13135", response["returncode"], response["output"][-240:])
            assert "passed" in response["output"]


if __name__ == "__main__":
    main()
