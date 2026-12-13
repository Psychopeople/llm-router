"""Run only in a private deployment. No remote upstream or credential needed."""
import json
import os
from pathlib import Path
import sys

import httpx
from fastapi.testclient import TestClient
import yaml

from .api import request_headers
from .gateway import instrument


def main():
    root = Path.cwd()
    sys.path[:0] = [str(root / "code"), str(root / "studies/step06")]
    from native.gateway import prepare
    prepare(root)
    from scripts.run_calibration import plan_for
    from app.progress import ProgressDelta
    from native.check_sync import check
    from live.design import CONFIG
    (root / "sync").mkdir()
    check(root / "sync")
    plan, config = plan_for(root.name, mode="effort", strategies=["auto-progress"],
                            progress_version="v2", cases={"pytest-dev__pytest-7432": "unused.py"})
    assert plan["config_sha256"] == CONFIG
    for p in config["profiles"]:
        p.update(api_key_env="BRIDGE_MOCK_KEY", base_url="https://offline.invalid")
    os.environ["BRIDGE_MOCK_KEY"] = "dummy"
    path = root / "offline.yaml"
    path.write_text(yaml.safe_dump(config))
    payloads = []

    def respond(req):
        assert req.url.host == "offline.invalid"
        payloads.append(json.loads(req.content))
        return httpx.Response(200, json={"status": status, "id":"resp_mock", "output": [],
            "usage": {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 60,
                       "cache_write_tokens": 30}, "output_tokens": 20,
                      "output_tokens_details": {"reasoning_tokens": 8}}})

    session = "c"*32
    messages = [{"role":"system", "content":"P2"}, {"role":"user", "content":"problem"}]
    app = instrument(path, root, "mock", transport=httpx.MockTransport(respond))
    with TestClient(app) as client:
        def send(idx, label, step, attempt, previous=None):
            ident = f"{idx:032x}"
            headers = {"X-Session-Id": session, "X-Agent-Step":str(step), "X-Agent-Attempt":str(attempt),
                       "X-Router-Calibration-Id":ident}
            if previous:
                old, last, count, kind = previous
                delta = ProgressDelta(session=session, calibration_id=f"{old:032x}", next_id=ident, step=last,
                    attempt=count, kind=kind, version="b"*64, previous_version="b"*64, revision=0,
                    tested_version=None, environment_id="d"*64, phase="blocked", progress="unknown",
                    tests="unknown", targets="unknown", steps_without_progress=0, covered=0, new_failures=None,
                    fixed=None)
                headers["X-Router-Progress"] = delta.header()
            res = client.post("/v1/chat/completions", json={"model":"auto-progress", "messages":messages},
                              headers=request_headers({"forced":label}, {}, headers))
            assert res.status_code == (502 if status == "failed" else 200), res.text
            receipt = client.get(f"/step06/receipt/{session}/{ident}").json()
            assert receipt["status"] == status and receipt["prompt_cache_key"] == session, receipt
            assert receipt["progress_status"] == ("accepted" if previous else "initial")
            if label:
                assert receipt["profile"] == receipt["wire_effort"] == receipt["target_effort"] == label
                assert receipt["decision_path"] == "forced" and not receipt["ablations"]
            if status != "failed":
                assert receipt["cached_tokens"] == 60 and receipt["cache_write_tokens"] == 30
            return receipt

        status = "completed"
        assert send(1, "low", 1, 1)["committed_effort"] == "low"
        messages.append({"role":"user", "content":"next"})
        assert send(2, "high", 2, 1, (1, 1, 1, "observation"))["updates"] == [{"index":2, "effort":"high"}]
        messages.append({"role":"user", "content":"again"})
        before = app.state.sessions.peek(session)
        status = "incomplete"
        inc = send(3, "medium", 3, 1, (2, 2, 1, "observation"))
        assert inc["committed_effort"] == "high"
        pending = app.state.sessions.peek(session)
        assert pending.effort_transitions == before.effort_transitions and pending.pending_progress_step == 3
        assert pending.cooldown_remaining == before.cooldown_remaining
        messages.append({"role":"user", "content":"format correction"})
        status = "completed"
        ok = send(4, "medium", 3, 2, (3, 3, 1, "format_error"))
        assert ok["baseline_effort"] == "low" and ok["updates"] == [
            {"index":2, "effort":"high"}, {"index":5, "effort":"medium"}]
        # Earlier configuration_update items count on the wire but not in original history.
        assert ok["committed_updates"] == {"2": "high", "4": "medium"}
        assert ok["committed_effort"] == "medium"
        before = app.state.sessions.peek(session)
        status = "failed"
        send(5, "high", 4, 1, (4, 3, 2, "observation"))
        assert app.state.sessions.peek(session) == before
        status = "completed"
        session = "e"*32
        auto = send(6, None, 1, 1)
        assert auto["decision_path"] == "progress_rule" and not auto["updates"]
        for i, mode in enumerate(("low", "medium", "high"), 7):
            session = f"{i+50:032x}"
            assert send(i, mode, 1, 1)["baseline_effort"] == mode
        assert len(payloads) == 9
    # The cache update flag belongs to the deployment. Recheck a switch without it.
    for profile in config["profiles"]:
        profile["use_configuration_update"] = False
    path.write_text(yaml.safe_dump(config))
    session = "f"*32
    messages = messages[:2]
    with TestClient(instrument(path, root, "off", transport=httpx.MockTransport(respond))) as client:
        send(10, "medium", 1, 1)
        messages.append({"role":"user", "content":"again"})
        off = send(11, "high", 2, 1, (10, 1, 1, "observation"))
        assert off["baseline_effort"] == "high" and off["updates"] == []
        assert len(payloads) == 11
    print("PASS gateway: forced profiles, auto, history replay, usage, isolation and incomplete/error commits")


if __name__ == "__main__":
    main()
