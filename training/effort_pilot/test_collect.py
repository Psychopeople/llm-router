"""Offline tests only. No deployed endpoint or live key is used."""
import json
from uuid import uuid4

import httpx
import pytest
import yaml

from training.effort_pilot.collect import expected_effort, session, spend_guard
from training.effort_pilot.restore import tests_equal as equivalent
from training.effort_pilot.prepare import read
from training.effort_pilot import wire


def test_trial_guards(tmp_path):
    d = tmp_path / "results/P01/medium"
    d.mkdir(parents=True)
    for amount in (None, .75):
        (d / "attempts.jsonl").write_text(json.dumps({"estimate": amount}) + "\n")
        with pytest.raises(ValueError):
            spend_guard(tmp_path)
    assert expected_effort(dict(request=9), "high", 9) == "high"
    assert expected_effort(dict(request=9), "high", 10) == "medium"
    assert not equivalent([dict(exit_code=0, outcomes={"a": "passed"})],
                          [dict(exit_code=0, outcomes={"a": "failed"})])


@pytest.mark.asyncio
async def test_explicit_effort_reaches_request(tmp_path, monkeypatch):
    import app.main as main
    from scripts.run_calibration import plan_for
    _, config = plan_for("pilot-test", mode="effort")
    for p in config["profiles"]:
        p.update(use_configuration_update=False, api_key_env="PILOT_TEST_KEY",
                 base_url="https://non-routable.invalid/v1")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump(config))
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("PILOT_TEST_KEY", "offline")
    monkeypatch.setenv("ROUTER_CONFIG_PATH", str(cfg))
    monkeypatch.setenv("ROUTER_LOG_PATH", str(tmp_path / "routing.jsonl"))
    sessions = [session(tmp_path, "P07", e) for e in wire.EFFORTS]
    monkeypatch.setenv("PILOT_SESSIONS", json.dumps(sessions))
    sent = []

    def respond(req):
        body = json.loads(req.content)
        sent.append(body["reasoning"]["effort"])
        return httpx.Response(200, json={"id": "resp_test", "object": "response", "model": body["model"],
            "created_at": 1, "reasoning": body["reasoning"], "status": "completed",
            "output": [{"type": "function_call", "id": "fc_1", "call_id": "call_1",
                        "name": "bash", "arguments": '{"command": "pwd"}'}],
            "usage": {"input_tokens": 5, "output_tokens": 9, "total_tokens": 14}})

    real_create = main.create_app
    monkeypatch.setattr(main, "create_app", lambda: real_create(upstream_transport=httpx.MockTransport(respond)))
    app = wire.create()
    first = []
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for sid, effort in zip(sessions, wire.EFFORTS):
                for n, level in enumerate((effort, "medium"), 9):
                    key = uuid4().hex
                    msg = {"role": "user", "content": "Diagnose the public test failure"}
                    res = await client.post("/v1/chat/completions", json={"model": level, "messages": [msg]},
                                            headers={"X-Session-Id": sid, "X-Agent-Step": str(n),
                                                     "X-Router-Calibration-Id": key})
                    assert res.status_code == 200
                    sent_info = read(tmp_path / "wire" / (key + ".request.json"))
                    assert sent_info["target"] == level and sent_info["session"] == sid
                    confirm = read(tmp_path / "wire" / (key + ".response.json"))
                    assert confirm["reported_effort"] == level
                    if n == 9:
                        first.append(sent_info["body_digest"])
    assert len(set(first)) == 1
    assert sent == ["low", "medium", "medium", "medium", "high", "medium"]
