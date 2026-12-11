import asyncio
import json

import pytest
from starlette.responses import JSONResponse

from conftest import NATIVE_RESPONSE, UNAVAILABLE, response_event


RESPONSES = "/v1/responses"


@pytest.mark.parametrize("kind", ["shell_call", "local_shell_call"])
async def test_native_shell_signals_and_typed_session_prefix(gateway, kind):
    image_url = "https://example.invalid/diagram.png"
    chat_prefix = [{"type": "text", "text": "Check the files."},
                   {"type": "image_url", "image_url": {"url": image_url, "detail": "low"}}]
    native_prefix = [{"type": "input_text", "text": "Check the files."},
                     {"type": "input_image", "image_url": image_url, "detail": "low"}]
    items = [
        {"type": "message", "role": "user", "content": native_prefix},
        {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "opaque"},
        {"type": "item_reference", "id": "msg_previous"},
    ]

    def shell_pair(i, command, stdout, stderr, code):
        if kind == "local_shell_call":
            return [{"type": kind, "id": f"lsc_{i}", "call_id": f"call_{i}", "status": "completed",
                     "action": {"type": "exec", "command": [command], "env": {}}},
                    {"type": kind + "_output", "id": f"lsc_{i}",
                     "output": json.dumps({"stdout": stdout, "stderr": stderr, "exit_code": code})}]
        return [{"type": kind, "call_id": f"call_{i}", "action": {"commands": [command]}},
                {"type": kind + "_output", "call_id": f"call_{i}",
                 "output": [{"stdout": stdout, "stderr": stderr, "outcome": {"type": "exit", "exit_code": code}}]}]

    gateway.config["context_engineering"] = {"masking": {"keep_recent_tool_outputs": 0}}
    gateway.save()
    async with gateway.run() as client:
        first = await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": chat_prefix}]},
                                  headers={"X-Force-Profile": "low"})
        items += shell_pair(1, "inspect", "a" * 5000, "ordinary progress", 0)
        healthy = (await client.post("/debug/dry_run", json={"input": items})).json()
        assert healthy["session_id"] == first.headers["x-session-id"] and healthy["prev_profile"] == "low"
        assert not healthy["signals"]["failure"] and not healthy["masking_triggered"]

        commentary = len(items)
        items.append({"role": "assistant", "content": "Perhaps the old report is empty."})
        items += shell_pair(2, "check", "", "", 3)
        failed = (await client.post("/debug/dry_run", json={"input": items})).json()
        assert failed["signals"]["failure"] and not failed["signals"]["tool_loop"]
        items += shell_pair(3, "check", "", "Traceback (most recent call last): changed", 0)
        repeated = (await client.post("/debug/dry_run", json={"input": items})).json()
        assert repeated["signals"]["failure"] and repeated["signals"]["tool_loop"]
        result = await client.post(RESPONSES, json={"input": items})
    assert result.status_code == 200 and result.headers["x-handoff-triggered"] == "true"
    assert result.headers["x-masking-triggered"] == "false"
    sent = gateway.upstream.requests[-1][2]["input"]
    assert sent[:commentary] == items[:commentary] and sent[commentary + 1:] == items[commentary + 1:]
    assert sent[commentary]["content"] == "[Prior weak-model commentary omitted for clean handoff]"


@pytest.mark.parametrize("reasoning", [None, {"summary": "auto"}, {"effort": "high", "summary": "auto"}])
async def test_native_json_reasoning_and_usage(gateway, reasoning):
    extras = gateway.config["profiles"][0]["extra_body"]
    extras.update(n=2, response_format={"type": "text"}, stream_options={"include_usage": True},
                  provider_setting=4)
    gateway.save()
    payload = {"model": "auto-router", "instructions": "Follow the task.", "input": "Hello",
               "metadata": {"job": "demo"}, "max_output_tokens": 40}
    if reasoning is not None:
        payload["reasoning"] = reasoning
    async with gateway.run() as client:
        response = await client.post(RESPONSES, json=payload, headers={"X-Session-Id": "native-json"})
    assert response.status_code == 200 and response.content == JSONResponse(NATIVE_RESPONSE).body
    (url, _, sent), = gateway.upstream.requests
    assert url.path == RESPONSES and sent["model"] == "mock-engine"
    assert sent["reasoning"] == {"effort": "low", **(reasoning or {})}
    assert set(sent).isdisjoint({"messages", "n", "response_format", "stream_options", "reasoning_effort"})
    assert {k: sent[k] for k in ("instructions", "input", "metadata", "max_output_tokens")} == {
        k: payload[k] for k in ("instructions", "input", "metadata", "max_output_tokens")
    }
    assert sent["provider_setting"] == 4
    record, = gateway.records()
    assert (record["prompt_tokens"], record["completion_tokens"], record["cached_tokens"],
            record["reasoning_tokens"]) == (100, 20, 40, 7)
    assert record["estimated_cost_usd"] == pytest.approx(0.00024) and record["ttft_ms"] is None


async def test_native_sse_flows_before_completion_with_diagnostics(gateway):
    upstream = gateway.upstream
    upstream.gate_after = 2
    payload = {"input": [{"role": "user", "content": [{"type": "input_text", "text": "Hello"}]}],
               "stream": True, "stream_options": {"include_obfuscation": False}}
    async with gateway.run() as client:
        async with asyncio.timeout(3), client.stream("POST", RESPONSES, json=payload,
                                                    headers={"X-Session-Id": "resp-stream"}) as response:
            headers = response.headers
            assert response.status_code == 200 and headers["content-type"].startswith("text/event-stream")
            assert headers["x-routed-profile"] == "low" and headers["x-route-path"] == "fast_rule"
            assert headers["x-route-reason"] and float(headers["x-decision-ms"]) >= 0
            assert headers["x-session-id"] == "resp-stream" and headers["x-switch-triggered"] == "false"
            assert headers["x-masking-triggered"] == headers["x-handoff-triggered"] == "false"
            chunks = response.aiter_raw()
            try:
                first = await anext(chunks) + await anext(chunks)
                assert first == b"".join(upstream.responses_chunks[:2]) and not upstream.closed.is_set()
            finally:
                upstream.release.set()
            remainder = b"".join([chunk async for chunk in chunks])
    assert first + remainder == b"".join(upstream.responses_chunks)
    assert upstream.requests[0][2]["input"] == payload["input"]
    assert upstream.requests[0][2]["stream_options"] == {"include_obfuscation": False}
    record, = gateway.records()
    assert record["stream_outcome"] == "completed" and record["http_status_code"] == record["status_code"] == 200
    assert 0 <= record["ttft_ms"] < record["total_ms"] and upstream.closed.is_set()
    assert (record["prompt_tokens"], record["completion_tokens"], record["cached_tokens"],
            record["reasoning_tokens"]) == (100, 20, 40, 7)


@pytest.mark.parametrize(("events", "outcome", "status", "has_token"), [
    (["response.created"], "incomplete", 502, False),
    (["response.function_call_arguments.delta", "response.completed"], "completed", 200, True),
    (["response.failed", "response.completed"], "upstream_error", 502, False),
    (["response.incomplete"], "incomplete", 200, False),
])
async def test_native_terminal_events_and_tool_ttft(gateway, events, outcome, status, has_token):
    upstream = gateway.upstream
    upstream.responses_chunks = [
        response_event(kind, delta='{"cmd":') if kind.endswith(".delta") else response_event(kind)
        for kind in events
    ]
    async with gateway.run() as client:
        result = await client.post(RESPONSES, json={"input": "Hello", "stream": True})
        preview = (await client.post("/debug/dry_run", json={"input": "Hello"})).json()
        expected_state = (2, "low") if outcome == "completed" else (1, None)
        assert (preview["step_index"], preview["prev_profile"]) == expected_state
    assert result.status_code == 200 and result.content == b"".join(upstream.responses_chunks)
    record, = gateway.records()
    assert (record["stream_outcome"], record["status_code"]) == (outcome, status)
    assert (record["ttft_ms"] is not None) == has_token and upstream.closed.is_set()


@pytest.mark.parametrize("has_usage", [True, False])
async def test_large_native_final_event_selects_only_response_usage(gateway, has_usage):
    fake = {"input_tokens": 80000, "output_tokens": 999}
    misleading = r'{"response":{"usage":{"input_tokens":999}}} \" } ['
    response = {"output": [{"text": "x" * 100000 + misleading, "usage": fake}],
                "metadata": {"response": {"usage": fake}}}
    if has_usage:
        response["usage"] = NATIVE_RESPONSE["usage"]
    response["after"] = {"usage": fake}
    raw = json.dumps({"response": response, "usage": fake, "type": "response.completed"}).encode()
    # Data-only event, escaped quote split across chunks, then a multiline SSE field.
    raw = raw.replace(b', "metadata"', b',\r\ndata: "metadata"')
    wire = b"data: " + raw + b"\r\n\r\n"
    escape = wire.index(b'\\"response') + 1
    cuts = [0, 65000, escape]
    if has_usage:
        cuts.append(wire.index(b'"cached_tokens"') + 4)
    cuts.extend([wire.index(b'"type": "response.completed"') + 4, len(wire)])
    gateway.upstream.responses_chunks = [wire[a:b] for a, b in zip(cuts, cuts[1:])]
    async with gateway.run() as client:
        result = await client.post(RESPONSES, json={"input": "Hello", "stream": True})
    assert result.content == wire and gateway.upstream.closed.is_set()
    record, = gateway.records()
    assert record["stream_outcome"] == "completed"
    assert (record["prompt_tokens"], record["completion_tokens"], record["cached_tokens"],
            record["reasoning_tokens"]) == ((100, 20, 40, 7) if has_usage else (None, None, None, None))


async def test_oversized_native_delta_records_ttft(gateway):
    generated = response_event("response.output_text.delta", delta="X" * 150000)
    chunks = [generated[:61000], generated[61000:100000], generated[100000:], response_event("response.completed")]
    gateway.upstream.responses_chunks = chunks
    async with gateway.run() as client:
        result = await client.post(RESPONSES, json={"input": "Hello", "stream": True})
    record, = gateway.records()
    assert result.content == b"".join(chunks) and record["stream_outcome"] == "completed"
    assert 0 <= record["ttft_ms"] < record["total_ms"]


async def test_native_5xx_and_cancellation_cleanup(gateway):
    upstream = gateway.upstream
    upstream.failure = "unavailable"
    async with gateway.run() as client:
        result = await client.post(RESPONSES, json={"input": "Hi", "stream": True})
        assert result.status_code == 503 and result.content == UNAVAILABLE
        upstream.failure = None
        upstream.gate_after = 1
        async with asyncio.timeout(3), client.stream("POST", RESPONSES, json={"input": "Hi", "stream": True}) as res:
            assert await anext(res.aiter_raw()) == upstream.responses_chunks[0]
        await asyncio.wait_for(upstream.closed.wait(), 2)
    before, after = gateway.records()
    assert before["status_code"] == 503
    assert after["status_code"] == 499 and after["ttft_ms"] is None
