"""Offline loopback integration with a real mini/LiteLLM client and a mock Responses transport."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import httpx

from .api import Group
from .gateway import instrument


def mock_app(root):
    from native.gateway import prepare
    prepare(root)
    import yaml
    from scripts.run_calibration import plan_for

    _, config = plan_for(root.name, mode="effort", strategies=["auto-progress"], progress_version="v2",
                         cases={"pytest-dev__pytest-7432": "unused.py"})
    for p in config["profiles"]:
        p.update(api_key_env="BRIDGE_MOCK_KEY", base_url="https://offline.invalid")
    os.environ["BRIDGE_MOCK_KEY"] = "dummy"
    path = root / "mock.yaml"
    path.write_text(yaml.safe_dump(config))
    counts = {}

    def respond(req):
        assert req.url.host == "offline.invalid"
        body = json.loads(req.content)
        key = body["prompt_cache_key"]
        index = counts.get(key, 0)
        counts[key] = index + 1
        commands = [["pwd", "ls"], [], ["echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT && cat patch.txt"]][index]
        output = [dict(type="function_call", call_id=f"tool-{index}-{i}", name="bash",
                       arguments=json.dumps({"command": c})) for i, c in enumerate(commands)]
        return httpx.Response(200, json={"status": "completed" if commands else "incomplete",
            "id":f"resp_{index}", "output":output, "usage":{"input_tokens":100, "output_tokens":20,
            "total_tokens":120, "input_tokens_details":{"cached_tokens":40, "cache_write_tokens":50,
            "cache_write_tokens_details":{"ttl_30m_tokens":50, "ttl_12h_tokens":0}},
            "output_tokens_details":{"reasoning_tokens":15}}})

    return instrument(path, root, "offline-link-only", transport=httpx.MockTransport(respond))


def worker(home, port):
    os.environ.update(MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT="1", LITELLM_LOCAL_MODEL_COST_MAP="True",
                      NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    from check_calibration_agent import Shell
    from contextlib import contextmanager
    from scripts.run_calibration import plan_for
    from .worker import episode
    iid = "pytest-dev__pytest-7432"
    plan, _ = plan_for(home.name, mode="effort", strategies=["auto-progress"], progress_version="v2",
                       cases={iid:"unused.py"})
    with httpx.Client(trust_env=False) as client:
        if client.get(f"http://127.0.0.1:{port}/step06/identity").json() != {"experiment_hash":"offline-link-only"}:
            raise RuntimeError("Mock gateway required")

    @contextmanager
    def workspace(*args):
        yield Shell(), {"head": "head"}

    with TemporaryDirectory() as name:
        for group_name, constraint, expected in (("free", False, ["low","medium","high"]),
                                                  ("gate", True, ["low","low","low"])):
            config = dict(group=group_name, mode="external_step", router={"factory":__package__+".mock:Cycle"})
            if constraint:
                config["constraint"] = {"factory":__package__+".mock:KeepPrevious"}
            result = episode(Path(name), plan, dict(problem_statement="Read two files"), dict(issue=iid),
                             Group(config), port, workspace=workspace,
                             reader=lambda *_: lambda: dict(head="head", version="b"*64, paths=[]))
            rows = [json.loads(t) for t in (Path(name)/"runs"/group_name/iid/"requests.jsonl").read_text().splitlines()]
            assert [r["status"] for r in rows] == ["completed", "incomplete", "completed"]
            assert [r["recommended_effort"] for r in rows] == ["low","medium","high"]
            assert [r["upstream_effort"] for r in rows] == expected
            assert rows[-1]["previous_effort"] == "low" and result["total_tokens"] == 360
            assert rows[1]["switch_requested"] == (not constraint) and not rows[1]["switched"]
            assert rows[2]["switched"] == (not constraint)
            assert rows[2]["cache_before"] == rows[2]["cache_after"] == dict(read=40, write=50)
            assert result["status"] == "Submitted" and result["model_calls"] == 3
            print("PASS mock gateway link", group_name, expected, result["cost"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("side", choices=["gateway", "worker"])
    parser.add_argument("--port", type=int, default=23807)
    args = parser.parse_args()
    root = Path.cwd()
    sys.path[:0] = [str(root / "code"), str(root / "code/tests"), str(root / "studies/step06")]
    if args.side == "gateway":
        import uvicorn
        uvicorn.run(mock_app(root), host="127.0.0.1", port=args.port, access_log=False)
    else:
        worker(root, args.port)
