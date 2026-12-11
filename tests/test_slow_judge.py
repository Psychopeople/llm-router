import asyncio
import json

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.config import RouterConfig, SlowJudgeConfig
from app.plugins.slow_judge import CircuitBreaker, SlowJudgeClassifier
from app.schemas import CanonicalRequest, RoutingContext


def local_client(handler):
    app = Starlette(routes=[Route("/{path:path}", handler, methods=["POST"])])
    return httpx.AsyncClient(transport=httpx.ASGITransport(app))


@pytest.fixture
def ctx(gateway):
    messages = [
        {"role": "system", "content": "PRIVATE SYSTEM" * 2000},
        {"role": "user", "content": "OLD USER GOAL"},
        {"role": "assistant", "content": "Recent plan"},
        {"role": "developer", "content": "PRIVATE DEVELOPER"},
        {"role": "tool", "content": [{"type": "text", "text": "log" * 500 + "TAIL"}]},
        {"role": "user", "content": "Choose next step"},
    ]
    return RoutingContext(
        request=CanonicalRequest(messages=messages),
        candidates=RouterConfig.model_validate(gateway.config).profiles,
        signals={"consecutive_errors": 1, "tool_loop": False, "unused_feature": "PRIVATE SIGNAL"},
    )


@pytest.mark.parametrize("protocol", ["jev", "openai_chat"])
async def test_judge_wire_format_clipping_and_selection(ctx, protocol, monkeypatch):
    monkeypatch.setenv("TEST_JUDGE_KEY", "dummy")
    async def handle(request):
        body = await request.json()
        assert request.headers["authorization"] == "Bearer dummy"
        assert "cookie" not in request.headers
        assert body["model"] == "tiny"
        if protocol == "jev":
            assert request.url.path == "/api/classify"
            assert [p["id"] for p in body["candidates"]] == ["low", "medium", "high"]
            context = body["context"]
            result = {"tier": 3}
        else:
            assert request.url.path == "/v1/chat/completions"
            instruction, prompt = body["messages"]
            assert "high" in instruction["content"]
            context = prompt["content"]
            result = {"choices": [{"message": {"content": '{"profile":"high"}'}}]}
        assert len(context) <= 150 and "TAIL" in context and "Choose next step" in context
        assert "consecutive_errors=1" in context and "Recent plan" not in context
        assert "PRIVATE" not in json.dumps(body) and "OLD USER GOAL" not in context
        return JSONResponse(result)

    path = "/api/classify" if protocol == "jev" else "/v1"
    config = SlowJudgeConfig(enabled=True, protocol=protocol, base_url="http://judge.invalid" + path,
                             model="tiny", api_key_env="TEST_JUDGE_KEY", max_chars=150, max_turns=2)
    async with local_client(handle) as client:
        client.cookies.set("user_secret", "first-user", domain="judge.invalid")
        judge = SlowJudgeClassifier(config, client)
        assert judge.breaker.allow_request()
        result = await judge.classify(ctx)
    assert result.chosen_profile == "high" and result.decision_path == "slow_judge"
    assert result.signals == ctx.signals


@pytest.mark.parametrize("raw", [
    b'{"tier":true}', b'{"tier":"1"}', b'{"tier":NaN}', b'{"tier":1,"tier":3}',
    b'{"profile":"unknown"}', b'{"profile":"low","tier":1}', b"not JSON",
])
async def test_malformed_judge_result_fails_open(ctx, raw):
    async def handle(request):
        return Response(raw, media_type="application/json")
    cfg = SlowJudgeConfig(enabled=True, base_url="http://judge.invalid/classify", fail_threshold=1)
    async with local_client(handle) as client:
        judge = SlowJudgeClassifier(cfg, client)
        assert judge.breaker.allow_request() and await judge.classify(ctx) is None
        assert judge.breaker.state == "OPEN"


async def test_deadline_cancels_stalled_judge(ctx):
    cancelled = asyncio.Event()
    async def handle(request):
        try:
            await asyncio.Future()
        finally:
            cancelled.set()
    cfg = SlowJudgeConfig(enabled=True, base_url="http://judge.invalid", timeout_ms=20, fail_threshold=1)
    async with local_client(handle) as client:
        judge = SlowJudgeClassifier(cfg, client)
        async with asyncio.timeout(2):
            assert judge.breaker.allow_request() and await judge.classify(ctx) is None
        assert cancelled.is_set() and judge.breaker.state == "OPEN"


@pytest.mark.parametrize("probe_result", ["success", "http_error", "cancel"])
async def test_circuit_allows_one_probe_and_settles(ctx, probe_result):
    now = 100.0
    requests = 0
    probing, release = asyncio.Event(), asyncio.Event()
    async def handle(request):
        nonlocal requests
        requests += 1
        if requests < 3:
            return Response(status_code=500)
        probing.set()
        await release.wait()
        return JSONResponse({"tier": 2}, status_code=500 if probe_result == "http_error" else 200)
    cfg = SlowJudgeConfig(enabled=True, base_url="http://judge.invalid")
    async with local_client(handle) as client:
        judge = SlowJudgeClassifier(cfg, client)
        judge.breaker = circuit = CircuitBreaker(2, 5, clock=lambda: now)
        assert circuit.allow_request() and await judge.classify(ctx) is None
        assert circuit.state == "CLOSED"
        assert circuit.allow_request() and await judge.classify(ctx) is None
        assert circuit.state == "OPEN" and not circuit.allow_request()
        now += 5
        assert circuit.would_allow() and circuit.state == "OPEN"
        assert circuit.allow_request() and circuit.state == "HALF_OPEN"
        probe = asyncio.create_task(judge.classify(ctx))
        await asyncio.wait_for(probing.wait(), 2)
        assert not circuit.allow_request() and requests == 3
        if probe_result == "cancel":
            probe.cancel()
            with pytest.raises(asyncio.CancelledError):
                await probe
        else:
            release.set()
            result = await probe
            assert (result is not None) == (probe_result == "success")
        assert circuit.state == ("CLOSED" if probe_result == "success" else "OPEN")
        assert circuit.allow_request() == (probe_result == "success")


def test_stale_request_cannot_recover_a_newer_circuit():
    circuit = CircuitBreaker(1, 0)
    assert circuit.allow_request()
    old = circuit.generation
    circuit.record(old, success=False)
    assert circuit.allow_request() and circuit.state == "HALF_OPEN"
    circuit.record(old, success=True)
    assert circuit.state == "HALF_OPEN" and not circuit.allow_request()
