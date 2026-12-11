import asyncio
import json

import pytest

from conftest import NATIVE_RESPONSE, USAGE, response_event


CHAT = "/v1/chat/completions"


@pytest.fixture
def bridge(gateway):
    for profile in gateway.config["profiles"]:
        profile.update(upstream_api="responses", base_url=gateway.config["base_url"])
    gateway.save()
    return gateway


def call(name, arguments):
    return {"type": "function_call", "id": f"fc_{name}", "call_id": f"call_{name}",
            "name": name, "arguments": arguments}


def chat_call(native):
    return {"id": native["call_id"], "type": "function",
            "function": {"name": native["name"], "arguments": native["arguments"]}}


async def test_chat_tools_and_usage_round_trip(bridge, monkeypatch):
    calls = [call("search", '{"q":"中"}'), call("read", '{"p":4}')]
    monkeypatch.setitem(NATIVE_RESPONSE, "output", [*NATIVE_RESPONSE["output"], *calls])
    tools = [{"type": "function", "function": {"name": c["name"], "parameters": {"type": "object"}}} for c in calls]
    payload = {
        "model": "low+no_handoff", "messages": [
            {"role": "system", "content": "system"}, {"role": "developer", "content": "dev"},
            {"role": "user", "content": [{"type": "text", "text": "go"},
                                        {"type": "image_url", "image_url": {"url": "https://img.invalid/a"}}]},
            {"role": "assistant", "content": None, "tool_calls": [chat_call(c) for c in calls]},
            *[{"role": "tool", "tool_call_id": c["call_id"], "content": "result"} for c in calls]],
        "temperature": 0, "parallel_tool_calls": True, "tools": tools, "max_completion_tokens": 124,
        "response_format": {"type": "json_schema", "json_schema": {"name": "out", "schema": {"type": "object"}}},
        "tool_choice": {"type": "function", "function": {"name": "read"}}}
    async with bridge.run() as client:
        result = await client.post(CHAT, json=payload, headers={"X-Router-Ablation": "no_masking"})
    assert result.status_code == 200 and result.headers["x-routed-profile"] == "low"
    url, _, body = bridge.upstream.requests[0]
    assert url.path == "/v1/responses" and "messages" not in body
    assert body["tools"] == [{**t["function"], "type": "function"} for t in tools]
    assert body["input"] == [*payload["messages"][:2], {"role": "user", "content": [
        {"type": "input_text", "text": "go"}, {"type": "input_image", "image_url": "https://img.invalid/a"}]},
        *[{k: v for k, v in c.items() if k != "id"} for c in calls],
        *[{"type": "function_call_output", "call_id": c["call_id"], "output": "result"} for c in calls]]
    assert body["text"] == {"format": {"type": "json_schema", "name": "out", "schema": {"type": "object"}}}
    assert body["tool_choice"] == {"type": "function", "name": "read"}
    assert body["max_output_tokens"] == 124 and body["parallel_tool_calls"] and body["temperature"] == 0
    reply = result.json()
    assert reply["object"] == "chat.completion" and reply["usage"] == USAGE
    assert reply["choices"] == [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": "ready", "tool_calls": [chat_call(c) for c in calls]}}]
    record, = bridge.records()
    assert (record["prompt_tokens"], record["completion_tokens"], record["cached_tokens"],
            record["reasoning_tokens"]) == (100, 20, 40, 7)


async def test_stream_delivers_text_before_terminal_and_interleaves_tools(bridge, chat):
    calls = [call("first", '{"k":"值"}'), call("next", "[2]")]
    upstream = bridge.upstream
    terminal = response_event("response.completed", response={
        **NATIVE_RESPONSE, "output": [*NATIVE_RESPONSE["output"], *calls]})
    upstream.responses_chunks = [
        *upstream.responses_chunks[:2],
        *[response_event("response.output_item.added", item={**c, "arguments": ""}, output_index=i)
          for i, c in enumerate(calls, 1)],
        response_event("response.function_call_arguments.delta", item_id="fc_first", delta='{"k":'),
        response_event("response.function_call_arguments.delta", item_id="fc_next", delta="["),
        response_event("response.function_call_arguments.delta", item_id="fc_first", delta='"值"}'),
        response_event("response.function_call_arguments.done", output_index=2, arguments="[2]"),
        terminal[:31], terminal[31:]]
    upstream.gate_after = 2
    async with bridge.run() as client:
        async with asyncio.timeout(5), client.stream("POST", CHAT, json={**chat, "stream": True}) as result:
            lines = result.aiter_lines()
            packets = []
            try:
                async for line in lines:
                    if line.startswith("data: "):
                        packets.append(json.loads(line[6:]))
                    if packets and packets[-1]["choices"][0]["delta"].get("content") == "ready":
                        break
                assert not upstream.closed.is_set()
            finally:
                upstream.release.set()
            frames = [line[6:] async for line in lines if line.startswith("data: ")]
    assert frames[-1] == "[DONE]"
    packets += [json.loads(frame) for frame in frames[:-1]]
    assert all(p["object"] == "chat.completion.chunk" and p["id"] == NATIVE_RESPONSE["id"] for p in packets)
    assert packets[0]["choices"][0]["delta"]["role"] == "assistant"
    deltas = [p["choices"][0]["delta"] for p in packets if p["choices"]]
    assert "".join(d.get("content", "") for d in deltas) == "ready"
    parts = [c for delta in deltas for c in delta.get("tool_calls", [])]
    for index, native in enumerate(calls):
        fragments = [c for c in parts if c["index"] == index]
        assert fragments[0]["id"] == native["call_id"] and fragments[0]["function"]["name"] == native["name"]
        assert "".join(c["function"]["arguments"] for c in fragments) == native["arguments"]
    assert packets[-2]["choices"][0]["finish_reason"] == "tool_calls"
    assert packets[-1]["choices"] == [] and packets[-1]["usage"] == USAGE
    record, = bridge.records()
    assert upstream.closed.is_set() and record["stream_outcome"] == "completed"
    assert record["cached_tokens"] == 40 and record["reasoning_tokens"] == 7 and record["ttft_ms"] is not None


@pytest.mark.parametrize("end,outcome,code", [
    ("response.failed", "upstream_error", 502), ("response.incomplete", "incomplete", 200),
    ("eof", "incomplete", 502), ("disconnect", "client_disconnect", 499)])
async def test_stream_terminal_cleanup_and_rollback(bridge, chat, end, outcome, code):
    upstream = bridge.upstream
    upstream.responses_chunks = upstream.responses_chunks[:2]
    if end.startswith("response."):
        upstream.responses_chunks.append(response_event(end, response={"status": end.split(".")[1]}))
    if end == "disconnect":
        upstream.gate_after = 1
    async with bridge.run() as client:
        async with asyncio.timeout(5), client.stream("POST", CHAT, json={**chat, "stream": True}) as res:
            if end == "disconnect":
                assert b'"assistant"' in await anext(res.aiter_bytes())
            else:
                raw = await res.aread()
                assert (b"[DONE]" in raw) == (end == "response.incomplete")
                assert (b'"error"' in raw) == (end in ("response.failed", "eof"))
        await asyncio.wait_for(upstream.closed.wait(), 2)
        preview = (await client.post("/debug/dry_run", json=chat)).json()
        assert (preview["step_index"], preview["prev_profile"]) == (1, None)
    record, = bridge.records()
    assert (record["stream_outcome"], record["status_code"]) == (outcome, code)


async def test_http_error_preserves_body_and_headers(bridge, chat):
    bridge.upstream.failure = "unavailable"
    async with bridge.run() as client:
        result = await client.post(CHAT, json=chat)
    assert result.status_code == 503 and result.headers["retry-after"] == "7"
    assert result.json()["error"]["code"] == "overloaded"


async def test_refusal_remains_in_replayed_assistant_history(bridge, chat, monkeypatch):
    monkeypatch.setitem(NATIVE_RESPONSE, "output", [{"type": "message", "content": [
        {"type": "refusal", "refusal": "无法执行。"}]}])
    async with bridge.run() as client:
        reply = (await client.post(CHAT, json=chat)).json()["choices"][0]["message"]
        assert reply == {"role": "assistant", "content": None, "refusal": "无法执行。"}
        chat["messages"] += [reply, {"role": "user", "content": "继续。"}]
        assert (await client.post(CHAT, json=chat)).status_code == 200
        assert bridge.upstream.requests[-1][2]["input"][-2] == {"role": "assistant", "content": "无法执行。"}


@pytest.mark.parametrize("status", ["queued", "in_progress"])
async def test_buffered_response_must_reach_terminal_state(bridge, chat, monkeypatch, status):
    monkeypatch.setitem(NATIVE_RESPONSE, "status", status)
    monkeypatch.setitem(NATIVE_RESPONSE, "output", [])
    async with bridge.run() as client:
        result = await client.post(CHAT, json=chat)
        preview = (await client.post("/debug/dry_run", json=chat)).json()
    assert result.status_code == 502 and result.json()["error"]["type"] == "upstream_error"
    assert (preview["step_index"], preview["prev_profile"]) == (1, None)
    assert bridge.records()[0]["status_code"] == 502


async def test_text_agent_replays_effort_and_cache_key_across_turns(bridge):
    for profile in bridge.config["profiles"]:
        profile["use_configuration_update"] = True
    bridge.save()
    messages = [{"role": "system", "content": "只回复一个 bash 代码块。"},
                {"role": "user", "content": "修复当前仓库中的函数。"}]
    headers = {"X-Session-Id": "agent-17", "X-Router-Ablation": "no_cache_penalty"}
    previous = []
    async with bridge.run() as client:
        for step, effort in enumerate(("low", "high", "high", "low")):
            reply = await client.post(CHAT, headers={**headers, "X-Force-Profile": effort}, json={
                "model": "auto-router+no_handoff+no_masking", "messages": messages, "temperature": 0})
            assert reply.status_code == 200
            assert reply.headers["x-routed-profile"] == effort
            url, _, body = bridge.upstream.requests[-1]
            assert url.path == "/v1/responses" and body["prompt_cache_key"] == "agent-17"
            assert body["reasoning"]["effort"] == "low" and body["truncation"] == "disabled"
            current = body["input"]
            assert json.dumps(current[:len(previous)], ensure_ascii=False) == json.dumps(previous, ensure_ascii=False)
            changes = [item["reasoning"]["effort"] for item in current if item.get("type") == "configuration_update"]
            assert changes == ([], ["high"], ["high"], ["high", "low"])[step]
            if step in (1, 3):
                assert current[-2] == {"type": "configuration_update", "reasoning": {"effort": effort}}
            previous = current
            messages.extend([reply.json()["choices"][0]["message"],
                             {"role": "user", "content": f"<output>第 {step + 1} 步</output>"}])
    records = bridge.records()
    assert [row["profile"] for row in records] == ["low", "high", "high", "low"]
    assert [row["target_effort"] for row in records] == ["low", "high", "high", "low"]
    assert all(row["cached_tokens"] == 40 for row in records)


async def test_large_delta_and_server_side_usage_without_client_usage_chunk(bridge, chat):
    bridge.config["include_stream_usage"] = False
    bridge.save()
    text = "完整行" * 30000
    event = response_event("response.output_text.delta", output_index=0, content_index=0, delta=text)
    bridge.upstream.responses_chunks = [
        event[:5], event[5:75000], event[75000:],
        response_event("response.completed", response={**NATIVE_RESPONSE, "output": []})]
    async with bridge.run() as client:
        reply = await client.post(CHAT, json={**chat, "stream": True})
    packets = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: {")]
    assert "".join(p["choices"][0]["delta"].get("content", "") for p in packets) == text
    assert all("usage" not in p for p in packets)
    record, = bridge.records()
    assert record["cached_tokens"] == 40 and record["reasoning_tokens"] == 7 and record["ttft_ms"] is not None
