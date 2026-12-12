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
from scripts.effort_plan import DEFAULT_STRATEGIES, PROGRESS, session_for
from scripts.run_swebench_suite import swe_python, write_json


IID = "fixture__repo-1"
ENV = {"head": "mock_head", "python": "mock_python", "cwd": "/testbed"}
SUBMIT = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt"
STRATEGIES = (*DEFAULT_STRATEGIES, PROGRESS)
COMMANDS = ["python -m pytest; pwd", "edit; python -m pytest; pwd", "python -m pytest; pwd # recheck",
            "git diff", "git status", SUBMIT]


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
        assert shell.executed == COMMANDS, shell.executed

    def observer(env, actual, model, config):
        def snapshot(cursor):
            n = len(env.executed)
            state = {"head": ENV["head"], "paths": ["fixture.py"] if n >= 2 else [],
                     "version": fingerprint(n >= 2)}
            tests = []
            if 1 <= n <= 3:
                tests.append(dict(calibration_id=model.current["calibration_id"], step=str(n),
                                  attempt=str(model.current["attempt"]), session=model.session,
                                  cwd=ENV["cwd"], python=ENV["python"], environment_id=fingerprint(ENV),
                                  environment_version=fingerprint("py"), environment_end=fingerprint("py"),
                                  version_start=state["version"], version_end=state["version"],
                                  selection_version=fingerprint("case"), selected=1, executed=1, collection_errors=[],
                                  duplicate_phase=False, exit_code=int(n > 1), outcomes={
                                      "test_example.py::test_a": dict(setup="passed", teardown="passed",
                                                                     call="passed" if n == 1 else "failed")}))
            return {"workspace": state, "cursor": cursor + len(tests), "sessions": tests}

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
    from scripts.replay_effort import compare

    with patch.dict(os.environ, ROUTER_CONFIG_PATH=str(ROOT / "config/profiles.yaml")):
        plan, config = runner.plan_for("fixture", mode="effort", cases={IID: "tests/test_example.py"},
                                       strategies=STRATEGIES, shadow=True, conflicts=True)
    for p in config["profiles"]:
        p.update(api_key_env="", base_url="http://offline.invalid/v1")
    write_json(root / "manifest.json", plan)
    baseline = root / "baseline" / IID
    baseline.mkdir(parents=True)
    write_json(baseline / "visible.json", {"environment": ENV})
    path = root / "gateway.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    calls = Counter()
    sent = []

    def offline(request):
        assert request.url.host == "offline.invalid"
        assert not any(k.startswith(("x-agent-", "x-router-")) for k in request.headers)
        body = json.loads(request.content)
        assert body["model"] == plan["model"] and body["max_output_tokens"] == plan["output_limit"]
        assert body["tool_choice"] == "required" and body["tools"][0]["name"] == "bash"
        key = body["prompt_cache_key"]
        changes = [item["reasoning"]["effort"] for item in body["input"]
                   if item.get("type") == "configuration_update"]
        sent.append((key, changes[-1] if changes else body["reasoning"]["effort"]))
        calls[key] += 1
        turn = calls[key]
        if turn == 1:
            item = {"type": "message", "content": [{"type": "output_text", "text": "missing action"}]}
        else:
            command = COMMANDS[turn - 2]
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
    assert len(calls) == len(STRATEGIES) and set(calls.values()) == {7}
    runner.collect_predictions(root, plan)
    print(build(root, ledger_only=True))
    for item in runner.read(root / "ledger_summary.json")["groups"].values():
        assert item["requests"] == item["priced"] == 7 and item["formats"] == item["retries"] == 1
        assert abs(item["cost"] - .0001323) < 1e-12
        assert item["effort_rules"]["H2_regression"] == item["effort_rules"]["M_already_handled"] == 1
    records = lines(log)
    assert Counter(row["progress_status"] for row in records) == {"initial": 5, "accepted": 30}
    assert sent == [(r["session_id"], r["target_effort"]) for r in records]
    active = [effort for key, effort in sent if key == session_for(plan, PROGRESS, IID)]
    assert active == ["medium"] * 3 + ["high"] * 3 + ["medium"], active
    for group in STRATEGIES:
        rows = [r["progress_policy"] for r in records if r["session_id"] == session_for(plan, group, IID)]
        assert [r["profile"] for r in rows] == active
        assert rows[4]["blocked_by"] == rows[5]["blocked_by"] == "cooldown"
        replayed, stats = await compare(root, group)
        assert stats["requests"] == 7 and [r["new_profile"] for r in replayed] == active
        assert [r["new_reason"] for r in replayed] == [r["rule"] for r in rows]
        assert [r["new_blocked_by"] for r in replayed] == [r["blocked_by"] for r in rows]
        if group == "auto-router":
            assert all(r["actual"] == r["old_profile"] for r in replayed)
    print("OK: 5 isolated sessions, 5 rejected actions, 30 linked updates, verified wire efforts, no external upstream")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(Path(sys.argv[2]), int(sys.argv[3]))
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--swe-venv", type=Path, default=Path("~/swe-venv"))
        args = parser.parse_args()
        with tempfile.TemporaryDirectory(prefix="effort-loopback-") as tmp:
            asyncio.run(run(Path(tmp), args.swe_venv))
