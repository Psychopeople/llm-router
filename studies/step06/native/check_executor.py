"""Run in the mini 2.4.6 worker venv. No network or paid inference."""
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

root = Path.cwd()
sys.path[:0] = [str(root / "code/tests"), str(root / "code"), str(root)]
from check_calibration_agent import Shell, SUBMIT, fake_response
from scripts.progress_recorder import ProgressRecorder
from native.executor import RecordingEnvironment, DefaultAgent, model_for, settings, official


def check(directory):
    plan = json.loads(Path("manifest.json").read_text())
    model = model_for(plan, directory, 9090)
    shell = Shell()
    capture = lambda cursor: dict(workspace={"version": "a"*64, "paths": []}, sessions=[], cursor=0)
    model.recorder = ProgressRecorder(directory, model.session, {}, plan["limits"], [], capture)
    env = RecordingEnvironment(shell, model)
    cfg = settings(plan, "P2")
    agent = DefaultAgent(model, env, **cfg)
    assert agent.config.max_consecutive_format_errors == 3
    assert cfg["instance_template"] == official()["agent"]["instance_template"]
    assert model.config.format_error_template == official()["model"]["format_error_template"]
    assert all(settings(plan, a)["instance_template"] == cfg["instance_template"] for a in ("P3", "P4"))

    def calls(*commands):
        return fake_response(calls=[json.dumps({"command": v}) for v in commands])

    with patch("litellm.completion", side_effect=[
        calls("ls", "pwd"), fake_response(finish="length"), fake_response(finish="length"),
        calls(SUBMIT, "never")]) as transport:
        result = agent.run("offline test")
        assert all(c.kwargs["parallel_tool_calls"] and "tool_choice" not in c.kwargs
                   for c in transport.call_args_list)
    assert result["exit_status"] == "Submitted" and agent.n_calls == 4
    assert shell.executed == ["ls", "pwd", SUBMIT]
    actions = [json.loads(v) for v in (directory/"actions.jsonl").read_text().splitlines()]
    assert [len(a["calls"]) for a in actions] == [2, 1]
    assert actions[-1]["requested"] == 2 and actions[-1]["submitted"]
    progress = [json.loads(v) for v in (directory/"progress.jsonl").read_text().splitlines()]
    assert [(x["step"], x["attempt"]) for x in progress] == [(1, 1), (2, 1), (2, 2), (2, 3)]
    print("PASS: upstream multi-action loop, retry limit, early submit, once-per-request capture")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
