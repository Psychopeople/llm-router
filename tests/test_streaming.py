import asyncio
import json

import httpx
import pytest

from app.adapters import upstream as upstream_adapter
from conftest import DONE, TOKEN, UNAVAILABLE


pytestmark = pytest.mark.asyncio
CHAT = "/v1/chat/completions"


async def test_forwards_first_token_before_upstream_finishes(gateway, chat):
    upstream = gateway.upstream
    gateway.config["profiles"][0]["extra_body"]["stream_options"] = {"server_option": 1, "include_usage": False}
    gateway.save()
    upstream.gate_after = 3  # Hold all usage and termination events after the first content delta.
    payload = {**chat, "stream": True, "stream_options": {"include_obfuscation": False}}
    async with gateway.run() as client:
        async with asyncio.timeout(5), client.stream("POST", CHAT, json=payload) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert response.headers["X-Routed-Profile"] == "low"
            assert response.headers["X-Route-Path"] == "fast_rule"
            assert response.headers["X-Route-Reason"]
            assert float(response.headers["X-Decision-Ms"]) >= 0
            assert response.headers["X-Session-Id"]
            assert response.headers["X-Switch-Triggered"] == "false"
            body = bytearray()
            chunks = response.aiter_raw()
            expected_prefix = b"".join(upstream.chunks[:3])
            try:
                async with asyncio.timeout(3):
                    while len(body) < len(expected_prefix):
                        body.extend(await anext(chunks))
                assert body == expected_prefix and not upstream.closed.is_set()
            finally:
                upstream.release.set()
            async for chunk in chunks:
                body.extend(chunk)
    assert body == b"".join(upstream.chunks) and upstream.closed.is_set()
    assert upstream.requests[0][2]["stream_options"] == {
        "include_usage": True, "include_obfuscation": False, "server_option": 1,
    }
    record, = gateway.records()
    assert record["stream"] is True and record["status_code"] == 200
    assert record["http_status_code"] == 200 and record["stream_outcome"] == "completed"
    assert 0 <= record["ttft_ms"] <= record["total_ms"]
    assert record["prompt_tokens"] == 100 and record["cached_tokens"] == 40
    assert record["completion_tokens"] == 20 and record["reasoning_tokens"] == 7
    assert record["estimated_cost_usd"] == pytest.approx(0.00024)


@pytest.mark.parametrize("tool_delta", [False, True])
async def test_optional_usage_and_first_generated_delta(gateway, chat, tool_delta):
    gateway.config["include_stream_usage"] = False
    gateway.save()
    upstream = gateway.upstream
    chunks = upstream.chunks[:2]
    if tool_delta:
        chunks.append(b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"run"}}]}}]}\n\n')
    upstream.chunks = [*chunks, upstream.chunks[-1]]
    async with gateway.run() as client:
        result = await client.post(CHAT, json={**chat, "stream": True, "stream_options": None})
        assert result.content == b"".join(upstream.chunks)
    _, _, sent = upstream.requests[0]
    assert "include_usage" not in (sent.get("stream_options") or {})
    record, = gateway.records()
    assert record["estimated_cost_usd"] is None and record["prompt_tokens"] is None
    assert (record["ttft_ms"] is not None) == tool_delta


async def test_client_disconnect_releases_upstream(gateway, chat):
    upstream = gateway.upstream
    upstream.gate_after = 1
    async with gateway.run() as client:
        async with asyncio.timeout(5), client.stream("POST", CHAT, json={**chat, "stream": True}) as response:
            assert await anext(response.aiter_raw()) == upstream.chunks[0]
        await asyncio.wait_for(upstream.closed.wait(), 3)
    record, = gateway.records()
    assert record["status_code"] == 499 and record["ttft_ms"] is None
    assert record["http_status_code"] == 200 and record["stream_outcome"] == "client_disconnect"


async def test_client_close_after_done_is_success(gateway, chat):
    upstream = gateway.upstream
    upstream.gate_after = len(upstream.chunks)
    upstream.chunks.append(b": trailing heartbeat\r\n\r\n")
    async with gateway.run() as client:
        async with asyncio.timeout(5), client.stream("POST", CHAT, json={**chat, "stream": True}) as response:
            async for line in response.aiter_lines():
                if line == "data: [DONE]":
                    break
            else:
                pytest.fail("The upstream did not deliver its completion marker")
            assert not upstream.closed.is_set()
        await asyncio.wait_for(upstream.closed.wait(), 3)
    record, = gateway.records()
    assert record["status_code"] == 200
    assert record["stream_outcome"] == "completed"
    assert record["prompt_tokens"] == 100 and record["completion_tokens"] == 20
    assert record["cached_tokens"] == 40 and record["reasoning_tokens"] == 7


async def test_stream_interrupted_after_headers_is_audited(gateway, chat):
    upstream = gateway.upstream
    upstream.chunks = upstream.chunks[:3]
    upstream.failure = "truncated"
    async with gateway.run() as client:
        async with client.stream("POST", CHAT, json={**chat, "stream": True}) as response:
            assert response.status_code == 200
            received = bytearray()
            with pytest.raises(httpx.ReadError):
                async for chunk in response.aiter_raw():
                    received.extend(chunk)
            assert received == b"".join(upstream.chunks)
    record, = gateway.records()
    assert upstream.closed.is_set() and record["status_code"] == 502
    assert record["http_status_code"] == 200 and record["stream_outcome"] == "transport_error"
    assert record["ttft_ms"] is not None and record["prompt_tokens"] is None


async def test_reload_during_stream_keeps_original_profile_and_pricing(gateway, chat):
    upstream = gateway.upstream
    upstream.gate_after = 3
    async with gateway.run() as client:
        async with asyncio.timeout(5), client.stream("POST", CHAT, json={**chat, "stream": True}) as first:
            changes = gateway.config["profiles"][0]
            changes.update(id="economy", cost_in_per_1m=4, cost_out_per_1m=10)
            gateway.save()
            assert (await client.post("/admin/reload")).status_code == 200
            second = await client.post(CHAT, json=chat, headers={"X-Session-Id": "independent-after-reload"})
            assert first.headers["X-Routed-Profile"] == "low"
            assert second.headers["X-Routed-Profile"] == "economy"
            upstream.release.set()
            assert await first.aread() == b"".join(upstream.chunks)
    costs = {record["profile"]: record["estimated_cost_usd"] for record in gateway.records()}
    assert costs == pytest.approx({"low": 0.00024, "economy": 0.00048})


@pytest.mark.parametrize("inject", [False, True])
async def test_null_profile_stream_options_preserve_client_fields(gateway, chat, inject):
    gateway.config["profiles"][0]["extra_body"]["stream_options"] = None
    gateway.config["include_stream_usage"] = inject
    gateway.save()
    options = {"include_obfuscation": False, "include_usage": False}
    async with gateway.run() as client:
        result = await client.post(CHAT, json={**chat, "stream": True, "stream_options": options})
        assert result.status_code == 200
    assert gateway.upstream.requests[0][2]["stream_options"] == {**options, "include_usage": inject}


@pytest.mark.parametrize("stream", [False, True])
async def test_preserves_upstream_5xx_status_and_bytes(gateway, chat, stream):
    gateway.upstream.failure = "unavailable"
    async with gateway.run() as client:
        response = await client.post(CHAT, json={**chat, "stream": stream})
        assert response.status_code == 503 and response.content == UNAVAILABLE
        assert response.headers["retry-after"] == "7"
    record, = gateway.records()
    assert record["http_status_code"] == record["status_code"] == 503


@pytest.mark.parametrize("event", [
    b'data: {"error":{"message":"provider failed"}}\n\n',
    b'event: error\r\ndata: {"message":"provider failed"}\r\n\r\n',
])
async def test_error_event_wins_over_done(gateway, chat, event):
    gateway.upstream.chunks = [TOKEN, event, DONE]
    async with gateway.run() as client:
        response = await client.post(CHAT, json={**chat, "stream": True})
        assert response.status_code == 200
        assert response.content == TOKEN + event + DONE
    record, = gateway.records()
    assert gateway.upstream.closed.is_set()
    assert (record["http_status_code"], record["status_code"], record["stream_outcome"]) == (200, 502, "upstream_error")


@pytest.mark.parametrize(("n", "finished", "outcome", "status"), [
    (1, [], "incomplete", 502),
    (1, [0], "completed", 200),
    (2, [0, 0], "incomplete", 502),
    (2, [1, 0], "completed", 200),
])
async def test_eof_without_done_requires_all_finish_reasons(gateway, chat, n, finished, outcome, status):
    chunks = [TOKEN]
    for index in finished:
        choice = {"index": index, "delta": {}, "finish_reason": "stop"}
        chunks.append(b"data: " + json.dumps({"choices": [choice]}).encode() + b"\n\n")
    gateway.upstream.chunks = chunks
    async with gateway.run() as client:
        response = await client.post(CHAT, json={**chat, "stream": True, "n": n})
        assert response.status_code == 200 and response.content == b"".join(chunks)
    record, = gateway.records()
    assert gateway.upstream.closed.is_set()
    assert (record["http_status_code"], record["status_code"], record["stream_outcome"]) == (200, status, outcome)


async def test_forwarder_handles_late_invalid_url(gateway, chat, monkeypatch):
    def invalid_url(_):
        raise httpx.InvalidURL("invalid address")

    async with gateway.run() as client:
        monkeypatch.setattr(upstream_adapter, "chat_url", invalid_url)
        response = await client.post(CHAT, json=chat)
        assert response.status_code == 502 and response.json()["error"]["type"] == "upstream_error"
    assert not gateway.upstream.requests


async def test_cancelled_upgrade_leaves_the_next_turn_at_the_last_success(gateway, chat):
    headers = {"X-Session-Id": "cancel-upgrade"}
    failure = {**chat, "messages": [*chat["messages"], {"role": "user", "content": "ValueError: invalid report"}]}
    async with gateway.run() as client:
        assert (await client.post(CHAT, json=chat, headers=headers)).headers["x-routed-profile"] == "low"
        gateway.upstream.gate_after = 1
        async with asyncio.timeout(3), client.stream("POST", CHAT, json={**failure, "stream": True}, headers=headers) as res:
            assert res.headers["x-routed-profile"] == "high"
            assert await anext(res.aiter_raw()) == gateway.upstream.chunks[0]
            preview = (await client.post("/debug/dry_run", json=failure, headers=headers)).json()
            assert (preview["step_index"], preview["prev_profile"]) == (2, "low")
            assert preview["signals"]["consecutive_errors"] == 1
            assert preview["switch_penalty_details"]["cooldown_remaining"] == 0
            # A real follow-up in the same session waits for this stream's outcome.
            retry = asyncio.create_task(client.post(CHAT, json=failure, headers=headers))
            await asyncio.sleep(0)
            assert len(gateway.upstream.requests) == 2
        assert (await asyncio.wait_for(retry, 2)).headers["x-routed-profile"] == "high"
        after = (await client.post("/debug/dry_run", json=failure, headers=headers)).json()
        assert (after["step_index"], after["prev_profile"], after["signals"]["consecutive_errors"]) == (3, "high", 2)
        assert after["switch_penalty_details"]["cooldown_remaining"] == 2
    initial, interrupted, retried = gateway.records()
    assert initial["step_index"] == 1
    assert (interrupted["status_code"], interrupted["stream_outcome"]) == (499, "client_disconnect")
    assert (retried["step_index"], retried["prev_profile"]) == (2, "low")


@pytest.mark.parametrize("fault", ["http_503", "error_event", "premature_eof"])
async def test_failed_dispatch_does_not_establish_session(gateway, chat, fault):
    if fault == "http_503":
        gateway.upstream.failure = "unavailable"
    else:
        gateway.upstream.chunks = [TOKEN]
        if fault == "error_event":
            gateway.upstream.chunks += [b'data: {"error":{"message":"provider failed"}}\n\n', DONE]
    async with gateway.run() as client:
        result = await client.post(CHAT, json={**chat, "stream": fault != "http_503"}, headers={"X-Force-Profile": "high"})
        assert result.status_code == (503 if fault == "http_503" else 200)
        next_turn = (await client.post("/debug/dry_run", json=chat)).json()
        assert (next_turn["step_index"], next_turn["prev_profile"]) == (1, None)
        assert next_turn["switch_penalty_details"]["cooldown_remaining"] == 0
