import pytest


pytestmark = pytest.mark.asyncio
CHAT = "/v1/chat/completions"


async def test_discovery_and_atomic_reload(gateway, chat):
    async with gateway.run() as client:
        health = (await client.get("/health")).json()
        assert health["status"] == "ok"
        assert set(health["profiles"]) == {"low", "medium", "high"}
        models = (await client.get("/v1/models")).json()
        assert {row["id"] for row in models["data"]} == {"auto-router", "low", "medium", "high"}

        gateway.config["profiles"][0]["id"] = "economy"
        gateway.save()
        assert (await client.post("/admin/reload")).status_code == 200
        for invalid in ("profiles: [", "duplicate"):
            if invalid == "duplicate":
                gateway.config["profiles"][1]["id"] = "economy"
                gateway.save()
            else:
                gateway.path.write_text(invalid, encoding="utf-8")
            assert (await client.post("/admin/reload")).status_code == 400
            decision = await client.post("/debug/dry_run", json=chat)
            assert decision.json()["chosen_profile"] == "economy"
    assert not gateway.upstream.requests


@pytest.mark.parametrize(("role", "text", "expected"), [
    ("user", "Say hello.", "low"),
    ("user", "Design a migration for this schema.", "medium"),
    ("tool", "Traceback (most recent call last):\nValueError: argument", "high"),
])
async def test_heuristic_dry_run_matches_chat(gateway, chat, role, text, expected):
    chat["messages"] = [
        {"role": "system", "content": "Traceback, debug, design, think step by step. " * 500},
        {"role": "user", "content": "Help with this."},
        {"role": role, "content": text},
    ]
    async with gateway.run() as client:
        dry = await client.post("/debug/dry_run", json=chat)
        assert dry.status_code == 200
        decision = dry.json()
        assert decision["chosen_profile"] == expected
        assert decision["signals"] and decision["decision_path"] == "fast_rule"
        assert decision["decision_ms"] >= 0
        assert decision["switch_penalty_details"]["applied"] is False
        assert not gateway.upstream.requests
        response = await client.post(CHAT, json=chat)
        assert response.headers["X-Routed-Profile"] == expected
        assert response.headers["X-Route-Path"] == decision["decision_path"]


async def test_profile_selection_and_validation(gateway, chat):
    chat["model"] = "medium"
    async with gateway.run() as client:
        selected = await client.post(CHAT, json=chat)
        assert selected.headers["X-Routed-Profile"] == "medium"
        assert selected.headers["X-Route-Path"] == "explicit"
        forced = await client.post(CHAT, json=chat, headers={"X-Force-Profile": "high"})
        assert forced.headers["X-Routed-Profile"] == "high"
        assert forced.headers["X-Route-Path"] == "forced"
        assert gateway.upstream.requests[-1][0].hostname == "strong.local"
        for payload, headers in ((chat, {"X-Force-Profile": "missing"}), ({**chat, "model": "missing"}, {})):
            rejected = await client.post(CHAT, json=payload, headers=headers)
            assert rejected.status_code == 400
            assert rejected.json()["error"]["message"]
    assert len(gateway.upstream.requests) == 2


async def test_passthrough_headers_session_and_audit(gateway, chat):
    chat.update({
        "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
        "tool_choice": "auto", "temperature": 0, "provider_flag": {"mode": "custom"},
        "reasoning_effort": "high",
    })
    chat["messages"].append({"role": "user", "content": [
        {"type": "text", "text": "Read this"},
        {"type": "image_url", "image_url": {"url": "https://image.invalid/1"}},
    ]})
    async with gateway.run() as client:
        res = await client.post(CHAT, json=chat, headers={"Authorization": "Bearer client-only", "X-Session-Id": "workflow-42"})
        assert res.status_code == 200 and res.json() == gateway.upstream.answer
        headers = res.headers
        assert headers["X-Routed-Profile"] == "low" and headers["X-Route-Reason"]
        assert headers["X-Route-Path"] == "fast_rule" and float(headers["X-Decision-Ms"]) >= 0
        assert headers["X-Session-Id"] == "workflow-42" and headers["X-Switch-Triggered"].lower() == "false"
        url, upstream_headers, payload = gateway.upstream.requests[0]
        assert url.hostname == "upstream.local"
        assert upstream_headers["Authorization"] == "Bearer local-dummy"
        for key in ("messages", "tools", "tool_choice", "temperature", "provider_flag"):
            assert payload[key] == chat[key]
        assert payload["reasoning_effort"] == "low" and payload["model"] == "mock-engine"
    record, = gateway.records()
    assert record["session_id"] == "workflow-42" and record["profile"] == "low"
    assert record["ts"] and record["reason"] == headers["X-Route-Reason"]
    assert record["decision_path"] == "fast_rule" and record["decision_ms"] >= 0
    assert record["total_ms"] >= 0 and record["ttft_ms"] is None
    assert record["prev_profile"] is None and "step_index" in record
    assert all(record[key] is False for key in ("stream", "switch_triggered", "handoff_triggered", "masking_triggered"))
    assert record["status_code"] == 200 and record["upstream_model"] == "mock-engine"
    assert record["prompt_tokens"] == 100 and record["completion_tokens"] == 20
    assert record["cached_tokens"] == 40 and record["reasoning_tokens"] == 7
    assert record["estimated_cost_usd"] == pytest.approx((60 * 2 + 40 * .25 * 2 + 20 * 5) / 1_000_000)
    audit_text = gateway.log.read_text(encoding="utf-8")
    assert "local-dummy" not in audit_text and "client-only" not in audit_text


async def test_fallback_session_hash_stable_across_turns(gateway, chat):
    async with gateway.run() as client:
        first = (await client.post(CHAT, json=chat)).headers["X-Session-Id"]
        chat["messages"] += [{"role": "assistant", "content": "hello"}, {"role": "user", "content": "again"}]
        assert (await client.post(CHAT, json=chat)).headers["X-Session-Id"] == first
        chat["messages"][0]["content"] = "Different goal."
        assert (await client.post(CHAT, json=chat)).headers["X-Session-Id"] != first


@pytest.mark.parametrize(("failure", "expected"), [("throttle", 429), ("timeout", 504)])
@pytest.mark.parametrize("stream", [True, False])
async def test_upstream_errors_before_headers(gateway, chat, failure, expected, stream):
    gateway.upstream.failure = failure
    async with gateway.run() as client:
        response = await client.post(CHAT, json={**chat, "stream": stream})
        assert response.status_code == expected
        if failure == "throttle":
            assert response.json() == {"error": {"message": "busy", "type": "rate_limit"}}
        assert response.headers["X-Routed-Profile"] == "low"
    record, = gateway.records()
    assert record["status_code"] == expected
    assert record["prompt_tokens"] is None and record["estimated_cost_usd"] is None


@pytest.mark.parametrize("raw", [
    b'{"messages":',
    b'{"messages":[{"role":"user","content":"\xff"}]}',
    b'{"messages":[{"role":"user","content":"ok"}],"stream_options":[]}',
    b'{"messages":[{"role":"user","content":"ok"}],"provider_factor":NaN}',
])
async def test_invalid_chat_is_audited_once(gateway, raw):
    async with gateway.run() as client:
        response = await client.post(CHAT, content=raw, headers={"Content-Type": "application/json"})
        assert response.status_code == 400 and response.json()["error"]["message"]
    record, = gateway.records()
    assert record["status_code"] == 400 and not gateway.upstream.requests


async def test_missing_upstream_key_allows_dry_run(gateway, chat, monkeypatch):
    monkeypatch.delenv("ROUTER_TEST_KEY")
    async with gateway.run() as client:
        assert (await client.post("/debug/dry_run", json=chat)).json()["chosen_profile"] == "low"
        response = await client.post(CHAT, json=chat)
        assert response.status_code == 503 and response.json()["error"]["message"]
    record, = gateway.records()
    assert record["status_code"] == 503 and not gateway.upstream.requests


async def test_upstream_cookie_isolated_across_clients(gateway, chat):
    gateway.upstream.response_headers = {"set-cookie": "provider_session=first-user; Path=/v1"}
    async with gateway.run() as client:
        first = await client.post(CHAT, json=chat, headers={"X-Session-Id": "user-1"})
        assert first.status_code == 200 and "set-cookie" not in first.headers
        second = await client.post(CHAT, json=chat, headers={"X-Session-Id": "user-2", "cookie": "client=other"})
        assert second.status_code == 200
    assert all("cookie" not in headers for _, headers, _ in gateway.upstream.requests)
