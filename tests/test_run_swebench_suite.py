import io
import json
from pathlib import Path
import signal
import subprocess
import sys
from unittest.mock import MagicMock

import pytest
import yaml

from scripts import run_swebench_suite as suite


def forbidden(*args, **kwargs):
    pytest.fail("本项测试禁止启动子进程、联网或读取网关环境")


def test_dry_run_is_offline_and_lists_commands(tmp_path, monkeypatch, capsys):
    for target, name in [(subprocess, "run"), (subprocess, "Popen"),
                         (suite, "ready"), (suite, "gateway_env")]:
        monkeypatch.setattr(target, name, forbidden)
    assert suite.main(["--dry-run", "--run-eval", "--port", "8123", "--subset", "lite",
                       "--slice", "1:3", "--filter", "repo__.*", "--run-id", "sample",
                       "--output-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    for model in suite.MODELS.split(","):
        assert f"--model {model} " in out
        assert f"X-Router-Experiment-Group=sample/{model}" in out
    assert "127.0.0.1:8123/v1" in out
    assert "--subset lite --split test" in out and "--workers 2" in out
    assert out.count(suite.HARNESS) == 5
    assert "_select" in out and "eval_merge.py" in out and "report.md" in out
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("subset, dataset", [("verified", "SWE-bench/SWE-bench_Verified"),
                                            ("lite", "SWE-bench/SWE-bench_Lite")])
def test_grader_uses_official_dataset_with_selected_instance_ids(tmp_path, subset, dataset):
    args = suite.options(["--subset", subset])
    ids = ["astropy__astropy-12907"]
    command = suite.eval_cmd(args, tmp_path, ids)
    assert command[command.index("--dataset_name") + 1] == dataset
    assert command[command.index("--instance_ids") + 1:] == ids


def test_config_uses_text_actions_and_only_local_placeholder():
    config = yaml.safe_load((suite.ROOT / "config/miniswe_swebench.yaml").read_text(encoding="utf-8"))
    assert config["environment"] == {"pull_timeout": 900, "env": {"BASH_ENV": "/root/.bashrc"}}
    model = config["model"]
    assert model["model_class"] == "litellm_textbased"
    assert model["cost_tracking"] == "ignore_errors"
    assert model["model_kwargs"] == {"api_base": "http://127.0.0.1:8000/v1", "api_key": "router-local",
                                     "custom_llm_provider": "openai"}
    cmd = suite.mini_cmd(suite.options([]), Path("example"), "auto-router")
    assert cmd.index("swebench_backticks.yaml") < cmd.index(str(suite.ROOT / "config/miniswe_swebench.yaml"))


@pytest.mark.parametrize("flags", [["--run-id", "../foreign"], ["--models", "a,a"],
                                   ["--workers", "0"], ["--port", "65536"], ["--slice", "::0"]])
def test_invalid_flags(flags):
    with pytest.raises(SystemExit):
        suite.options(flags)


def test_only_gateway_receives_credentials(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "ROOT", tmp_path)
    monkeypatch.setenv("CUSTOM_PROVIDER_KEY", "from-process")
    monkeypatch.delenv("AUX_KEY", raising=False)
    (tmp_path / ".env").write_text("CUSTOM_PROVIDER_KEY=from-file\nexport AUX_KEY='a b#c' # 本地配置\n",
                                   encoding="utf-8")
    env = suite.gateway_env(tmp_path)
    assert env["CUSTOM_PROVIDER_KEY"] == "from-process" and env["AUX_KEY"] == "a b#c"
    assert env["ROUTER_LOG_PATH"] == str(tmp_path / "routing.jsonl")
    child = suite.benchmark_env(tmp_path)
    assert "CUSTOM_PROVIDER_KEY" not in child and "AUX_KEY" not in child


def test_external_gateway_ownership_and_log(monkeypatch, tmp_path):
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(suite, "gateway_env", forbidden)
    monkeypatch.setattr(suite, "ready", lambda port, owner: port == 8000 and owner is None)
    args = suite.options(["--no-manage-gateway"])
    with pytest.raises(RuntimeError, match="ROUTER_LOG_PATH"):
        with suite.gateway(args, tmp_path):
            pytest.fail("未检查外部网关日志")
    (tmp_path / "routing.jsonl").touch()
    with suite.gateway(args, tmp_path):
        pass


def test_health_rejects_unrelated_process(monkeypatch):
    def opener(*args):
        response = io.BytesIO(b'{"status":"ok","profiles":["low"]}')
        response.headers = {"X-Suite-Owner": "other"}
        mock = MagicMock()
        mock.open.return_value = response
        return mock

    monkeypatch.setattr(suite, "build_opener", opener)
    assert not suite.ready(8000, "new-owner")
    assert suite.ready(8000, None)


@pytest.mark.parametrize("failure", ["work", "sigterm", "timeout", "exited"])
def test_gateway_reaps_owned_child(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(suite, "gateway_env", lambda _: {})
    popen = MagicMock()
    proc = popen.return_value.__enter__.return_value
    proc.poll.return_value = 1 if failure == "exited" else None
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(suite, "ready", lambda port, owner: failure in {"work", "sigterm"} and bool(owner))
    counter = iter((0, 40))
    monkeypatch.setattr(suite.time, "monotonic", lambda: next(counter))
    if failure == "timeout":
        proc.wait.side_effect = [subprocess.TimeoutExpired("uvicorn", 10), None]
    with pytest.raises(SystemExit if failure == "sigterm" else RuntimeError) as error:
        with suite.gateway(suite.options([]), tmp_path):
            if failure == "sigterm":
                suite.terminate(signal.SIGTERM, None)
            assert failure == "work"
            raise RuntimeError("模拟推理失败")
    if failure == "sigterm":
        assert error.value.code == 128 + signal.SIGTERM
    if failure == "exited":
        proc.kill.assert_not_called()
        proc.terminate.assert_not_called()
    else:
        assert proc.send_signal.called or proc.terminate.called
        assert proc.wait.called
        assert proc.kill.called == (failure == "timeout")


def test_suite_runs_isolated_jobs_and_preserves_denominator(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "ROOT", tmp_path / "router")
    monkeypatch.setenv("PROVIDER_CUSTOM_SECRET", "synthetic-test")
    ids = ["repo__repo-1", "repo__repo-2"]
    run_dir = tmp_path / "results" / "trial"
    run_dir.mkdir(parents=True)
    (run_dir / "routing.jsonl").touch()
    monkeypatch.setattr(suite, "ready", lambda port, owner: True)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    stages = []

    def fake_run(cmd, *, cwd, env, check):
        assert check and "PROVIDER_CUSTOM_SECRET" not in env
        if "_select" in cmd:
            assert cmd[0] == suite.swe_python(tmp_path / "swe venv")
            Path(cmd[-1]).write_text(json.dumps(ids), encoding="utf-8")
            stages.append("select")
        elif suite.MINI in cmd:
            model = cmd[cmd.index("--model") + 1]
            assert cwd == run_dir / model
            if model == "low":
                subset = {ids[0]: {"instance_id": ids[0], "model_name_or_path": model, "model_patch": "diff"}}
                (cwd / "preds.json").write_text(json.dumps(subset), encoding="utf-8")
            stages.append("mini")
        elif suite.HARNESS in cmd:
            assert cmd[cmd.index("--instance_ids") + 1:] == ids
            preds = json.loads((cwd / "preds.json").read_text(encoding="utf-8"))
            assert list(preds) == ids and preds[ids[1]]["model_patch"] == ""
            report = {"total_instances": 2, "submitted_ids": ids, "resolved_ids": []}
            if cwd.name == "low":
                report["resolved_ids"] = ids[:1]
                report["total_instances"] = 500
                path = cwd / "low.trial.json"
            else:
                assert preds[ids[0]]["model_patch"] == ""
                path = cwd / "logs" / "run_evaluation" / "trial" / "results.json"
                path.parent.mkdir(parents=True)
            path.write_text(json.dumps(report), encoding="utf-8")
            stages.append("eval")
        else:
            assert cmd == [sys.executable, str(suite.ROOT / "scripts/eval_merge.py"), str(run_dir),
                           "--output", str(run_dir / "report.md")]
            stages.append("merge")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert suite.main(["--no-manage-gateway", "--models", "low,high", "--run-id", "trial", "--run-eval",
                       "--swe-venv", str(tmp_path / "swe venv"), "--output-root", str(run_dir.parent)]) == 0
    assert stages == ["select", "mini", "eval", "mini", "eval", "merge"]
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["instance_ids"] == ids and manifest["groups"] == ["low", "high"]
    assert json.loads((run_dir / "high/evaluation.json").read_text())["resolved_ids"] == []


def test_rejects_mixed_evaluation_sets(tmp_path):
    (tmp_path / f"{tmp_path.name}.trial.json").write_text(
        '{"total_instances": 500, "submitted_ids": ["other"], "resolved_ids": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="选题清单"):
        suite.collect_evaluation(tmp_path, "trial", ["one"])


def test_propagates_real_subprocess_failure(tmp_path, monkeypatch):
    def failed(cmd, **kwargs):
        raise subprocess.CalledProcessError(12, cmd)

    monkeypatch.setattr(subprocess, "run", failed)
    assert suite.main(["--run-id", "failed", "--output-root", str(tmp_path)]) == 12
