"""用本地模拟网关及真实测试子进程验证多轮练习。"""

import json
import re
import subprocess

import httpx
import pytest
from openai import OpenAI

from scripts import demo_agent as demo


def response(call, stream):
    completion = {"id": "mock-1", "created": 0, "model": "mock"}
    if not stream:
        message = {"role": "assistant", "content": None, "tool_calls": [call]}
        return httpx.Response(200, json={**completion, "object": "chat.completion",
                                        "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}]})
    fn = call["function"]
    deltas = [
        ({"tool_calls": [{"index": 0, "id": call["id"], "type": "function",
                          "function": {"name": fn["name"][:3], "arguments": fn["arguments"][:3]}}]}, None),
        ({"tool_calls": [{"index": 0, "function": {"name": fn["name"][3:], "arguments": fn["arguments"][3:]}}]}, None),
        ({}, "tool_calls"),
    ]
    events = []
    for delta, reason in deltas:
        chunk = {**completion, "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        events.append(f"data: {json.dumps(chunk)}\n\n")
    return httpx.Response(200, text="".join(events) + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"})


@pytest.mark.parametrize("task, stream, old, new", [
    ("lower_bound", False, "<= target", "< target"),
    ("merge_intervals", True, "start < merged", "start <= merged"),
])
def test_offline_repair_loop(task, stream, old, new, capsys):
    source = (demo.TEMPLATES / task / "solution.py").read_text(encoding="utf-8")
    fix = source.replace(old, new)
    assert fix != source
    actions = [("read_file", {"path": "solution.py"}), ("run_pytest", {"target": "."}),
               ("write_file", {"path": "solution.py", "content": fix}), ("run_pytest", {"target": "test_solution.py"})]
    requests = []

    def handle(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/chat/completions" and body["model"] == "auto-router"
        assert body["stream"] is stream and len(body["tools"]) == 3
        assert [request.headers[k] for k in ("X-Session-Id", "X-Force-Profile", "X-Router-Ablation")] == [
            "experiment-1", "low", "no_handoff",
        ]
        step = len(requests)
        if step:
            result = body["messages"][-1]
            assert result["role"] == "tool" and result["tool_call_id"] == f"call-{step - 1}"
            observation = json.loads(result["content"])
            if step == 1:
                assert observation["content"] == source
            elif step == 2:
                assert observation["returncode"] == 1 and "failed" in observation["stdout"]
            else:
                assert observation["written_chars"] == len(fix)
        requests.append(body)
        name, args = actions[step]
        reply = response({"id": f"call-{step}", "type": "function",
                          "function": {"name": name, "arguments": json.dumps(args)}}, stream)
        reply.headers.update(dict.fromkeys(demo.DIAGNOSTICS.values(), "ok"))
        return reply

    with demo.workspace(task) as box, OpenAI(api_key="local-test", base_url="http://mock.local/v1",
            http_client=httpx.Client(transport=httpx.MockTransport(handle)), max_retries=0) as client:
        assert demo.run_agent(client, box, task, stream=stream, force_profile="low", ablation="no_handoff",
                              session_id="experiment-1", max_steps=4)
        assert box.read_file("solution.py")["content"] == fix
    assert not box.root.exists() and (demo.TEMPLATES / task / "solution.py").read_text(encoding="utf-8") == source
    printed = capsys.readouterr().out
    for label in demo.DIAGNOSTICS:
        assert printed.count(f"{label}=ok") == 4
    assert "退出码 1" in printed and "退出码 0" in printed


def test_workspace_boundary_and_test_target(tmp_path, monkeypatch):
    monkeypatch.setattr(demo.tempfile, "tempdir", str(tmp_path))
    with demo.workspace("lower_bound", keep=True) as box:
        for path in ["../solution.py", str(tmp_path / "outside"), r"..\solution.py", "--version", "test_solution.py::test_first_equal_value"]:
            with pytest.raises(ValueError):
                box.read_file(path)
            with pytest.raises(ValueError):
                box.write_file(path, "")
            with pytest.raises(ValueError):
                box.run_pytest(path)
        with pytest.raises(ValueError):
            box.write_file("test_solution.py", "")
        box.write_file("solution.py", "from pathlib import Path")
        result = box.run_pytest(".")
        assert result["returncode"] != 0 and "纯算法" in result["stderr"]
    assert box.root.is_dir() and box.root.parent == tmp_path


def test_max_steps_and_generated_session():
    session_ids = []

    def handle(request):
        session_ids.append(request.headers["X-Session-Id"])
        return response({"id": "call-read", "type": "function", "function": {
            "name": "read_file", "arguments": '{"path":"solution.py"}',
        }}, stream=False)

    with demo.workspace("lower_bound") as box, OpenAI(api_key="local-test", base_url="http://mock.local/v1",
            http_client=httpx.Client(transport=httpx.MockTransport(handle)), max_retries=0) as client:
        assert not demo.run_agent(client, box, "lower_bound", max_steps=2)
    assert len(session_ids) == 2 and session_ids[0] == session_ids[1]
    assert re.fullmatch(r"lower_bound-[0-9a-f]{32}", session_ids[0])


def test_pytest_timeout_and_clean_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-placeholder")
    def timeout(command, **options):
        assert command[0] == demo.sys.executable and "-m" in command and "pytest" in command
        assert options["timeout"] > 0 and "OPENAI_API_KEY" not in options["env"]
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(subprocess, "run", timeout)
    with demo.workspace("lower_bound") as box:
        result = box.run_pytest("test_solution.py")
    assert result["returncode"] == 124 and "终止" in result["stderr"]
