"""Offline integration check using the real mini client, loopback gateway and an in-memory upstream."""

import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import run_calibration as runner
from scripts.effort_plan import ACTIVE
from scripts.run_swebench_suite import swe_python, write_json


IID = "fixture__repo-1"
ENV = {"head": "mock_head", "python": "mock_python", "cwd": "/testbed"}
SUBMIT = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt"


def worker(root, port):
    # Imported only with the separate SWE interpreter. Shell records actions, never runs them.
    from check_calibration_agent import Shell
    from scripts import calibration_agent as agent
    from scripts.progress_recorder import ProgressRecorder
    from scripts.workspace_evidence import fingerprint

    plan = runner.read(root / "manifest.json")
    case = {"instance_id": IID, "problem_statement": "Repair the local fixture"}

    @contextmanager
    def workspace(*args):
        shell = Shell()
        yield shell, ENV
        assert shell.executed == ["pwd", SUBMIT], shell.executed

    def observer(env, actual, model, config):
        def snapshot(cursor):
            state = {"head": ENV["head"], "paths": [], "version": fingerprint("fixture")}
            return {"workspace": state, "cursor": 0, "sessions": []}

        return ProgressRecorder(model.directory, model.session, actual, config["limits"], [], snapshot)

    with patch.object(agent, "workspace", workspace), patch.object(agent, "observe_workspace", observer):
        for group, iid in plan["order"]:
            assert iid == IID
            agent.episode(plan, root, port, group, case, ENV)


async def run(root, swe_venv):
    import httpx
    import uvicorn
    import yaml

    from app.main import create_app
    from scripts.calibration_report import build, lines

    with patch.dict(os.environ, ROUTER_CONFIG_PATH=str(ROOT / "config/profiles.yaml")):
        plan, config = runner.plan_for("fixture", mode="effort", cases={IID: "tests/test_example.py"})
    for p in config["profiles"]:
        p.update(api_key_env="", base_url="http://offline.invalid/v1")
    write_json(root / "manifest.json", plan)
    baseline = root / "baseline" / IID
    baseline.mkdir(parents=True)
    write_json(baseline / "visible.json", {"environment": ENV})
    path = root / "gateway.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    calls = Counter()

    def offline(request):
        assert request.url.host == "offline.invalid"
        assert not any(k.startswith(("x-agent-", "x-router-")) for k in request.headers)
        body = json.loads(request.content)
        assert body["model"] == plan["model"] and body["max_output_tokens"] == plan["output_limit"]
        assert body["tool_choice"] == "required" and body["tools"][0]["name"] == "bash"
        key = body["prompt_cache_key"]
        calls[key] += 1
        turn = calls[key]
        if turn == 1:
            item = {"type": "message", "content": [{"type": "output_text", "text": "missing action"}]}
        else:
            command = {2: "pwd", 3: SUBMIT}[turn]
            item = {"type": "function_call", "call_id": f"call_{turn}", "name": "bash",
                    "arguments": json.dumps({"command": command})}
        usage = {"input_tokens": 100, "input_tokens_details": {
            "cached_tokens": 40, "cache_write_tokens": 50, "cache_creation_tokens": 50,
            "cache_write_tokens_details": {"ttl_30m_tokens": 40, "ttl_12h_tokens": 10}},
            "output_tokens": 20, "output_tokens_details": {"reasoning_tokens": 7}, "total_tokens": 120}
        return httpx.Response(200, json={"id": f"resp_{turn}", "model": plan["model"], "status": "completed",
                                         "output": [item], "usage": usage})

    log = root / "routing.jsonl"
    app = create_app(path, log, httpx.MockTransport(offline))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Loopback server stopped")
                    await asyncio.sleep(.01)
            env = dict(runner.worker_env(root), HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1")
            proc = await asyncio.create_subprocess_exec(swe_python(swe_venv), str(Path(__file__).resolve()),
                                                        "--worker", str(root), str(port), cwd=root, env=env)
            try:
                if await asyncio.wait_for(proc.wait(), timeout=90):
                    raise RuntimeError("Offline worker failed")
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        finally:
            server.should_exit = True
            await task
    assert len(calls) == len(ACTIVE) and set(calls.values()) == {3}
    runner.collect_predictions(root, plan)
    print(build(root, ledger_only=True))
    for item in runner.read(root / "ledger_summary.json")["groups"].values():
        assert item["requests"] == item["priced"] == 3 and item["formats"] == item["retries"] == 1
        assert abs(item["cost"] - .0000567) < 1e-12
    assert Counter(row["progress_status"] for row in lines(log)) == {"initial": 4, "accepted": 8}
    print("OK: 4 isolated sessions, 4 rejected actions, 8 linked updates, no external upstream")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(Path(sys.argv[2]), int(sys.argv[3]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--swe-venv", type=Path, default=Path("~/swe-venv"))
        args = parser.parse_args()
        with tempfile.TemporaryDirectory(prefix="effort-loopback-") as tmp:
            asyncio.run(run(Path(tmp), args.swe_venv))
