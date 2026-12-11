"""In-process OpenAI upstream and an ASGI transport that exposes chunks as sent."""

import asyncio
import json
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import yaml
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse

from app.main import create_app


class ASGIBody(httpx.AsyncByteStream):
    def __init__(self, events, producer):
        self.events = events
        self.producer = producer
        self.finished = False

    async def __aiter__(self):
        while not self.finished:
            event = await self.events.get()
            if isinstance(event, Exception):
                raise event
            assert event["type"] == "http.response.body"
            self.finished = not event.get("more_body", False)
            if event.get("body"):
                yield event["body"]

    async def aclose(self):
        if not self.finished:
            self.producer.cancel()
        with suppress(asyncio.CancelledError):
            await self.producer


class StreamingASGITransport(httpx.AsyncBaseTransport):
    """HTTPX's stock ASGI transport collects all response body events first."""

    def __init__(self, app):
        self.app = app

    async def handle_async_request(self, request):
        content = await request.aread()
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": request.method, "scheme": request.url.scheme,
            "path": request.url.path, "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query, "headers": [(k.lower(), v) for k, v in request.headers.raw],
            "client": ("mock-client", 50000), "server": (request.url.host, 80),
        }
        pending = True
        events = asyncio.Queue(maxsize=1)

        async def receive():
            nonlocal pending
            if pending:
                pending = False
                return {"type": "http.request", "body": content, "more_body": False}
            await asyncio.Future()

        async def serve():
            try:
                await self.app(scope, receive, events.put)
            except Exception as exc:
                await events.put(exc)

        producer = asyncio.create_task(serve())
        try:
            event = await events.get()
            if isinstance(event, Exception):
                raise event
            assert event["type"] == "http.response.start"
        except BaseException:
            producer.cancel()
            with suppress(asyncio.CancelledError):
                await producer
            raise
        return httpx.Response(event["status"], headers=event["headers"], stream=ASGIBody(events, producer))


USAGE = {
    "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
    "prompt_tokens_details": {"cached_tokens": 40},
    "completion_tokens_details": {"reasoning_tokens": 7},
}
COMMENT = b": heartbeat\r\n\r\n"
ROLE = b'data: {"choices":[{"delta":{"role":"assistant","content":""}}]}\r\n\r\n'
TOKEN = 'data: {"choices":[{"delta":{"content":"早"}}]}\r\n\r\n'.encode()
USAGE_EVENT = ("data: " + json.dumps({"choices": [], "usage": USAGE}) + "\r\n\r\n").encode()
DONE = b"data: [DONE]\r\n\r\n"
UNAVAILABLE = b'{ "error": {"message": "maintenance", "code": "overloaded"} }\n'
RESPONSES_USAGE = {
    "input_tokens": 100, "input_tokens_details": {"cached_tokens": 40},
    "output_tokens": 20, "output_tokens_details": {"reasoning_tokens": 7}, "total_tokens": 120,
}
NATIVE_RESPONSE = {
    "id": "resp_local", "object": "response", "created_at": 0, "model": "mock-engine",
    "status": "completed", "output": [{"type": "message", "id": "msg_local", "role": "assistant",
        "status": "completed", "content": [{"type": "output_text", "text": "ready", "annotations": []}]}],
    "usage": RESPONSES_USAGE,
}


def response_event(kind, **fields):
    data = json.dumps({"type": kind, **fields}, ensure_ascii=False)
    return f"event: {kind}\r\ndata: {data}\r\n\r\n".encode("utf-8")


class MockUpstream:
    def __init__(self):
        self.requests = []
        self.judge_requests = []
        self.judge_status = 200
        self.judge_entered = asyncio.Event()
        self.judge_release = None
        self.response_headers = {}
        self.failure = None
        self.chunks = [COMMENT, ROLE, TOKEN, USAGE_EVENT[:31], USAGE_EVENT[31:-1], USAGE_EVENT[-1:], DONE]
        terminal = response_event("response.completed", response=NATIVE_RESPONSE)
        self.responses_chunks = [
            response_event("response.created", response={"id": "resp_local", "status": "in_progress"}),
            response_event("response.output_text.delta", delta="ready", item_id="msg_local", output_index=0,
                           content_index=0, sequence_number=1), terminal[:45], terminal[45:],
        ]
        self.gate_after = None
        self.release = asyncio.Event()
        self.closed = asyncio.Event()
        self.answer = {
            "id": "chatcmpl-local", "object": "chat.completion", "model": "mock-engine",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "早"}, "finish_reason": "stop"}],
            "usage": USAGE, "provider_metadata": {"local": True},
        }

    async def __call__(self, scope, receive, send):
        request = Request(scope, receive)
        payload = await request.json()
        if request.url.hostname == "judge.local":
            assert request.method == "POST" and request.url.path == "/classify"
            self.judge_requests.append(payload)
            self.judge_entered.set()
            if self.judge_release is not None:
                await self.judge_release.wait()
            await JSONResponse({"profile": "high"}, status_code=self.judge_status)(scope, receive, send)
            return
        assert request.method == "POST" and request.url.path in ("/v1/chat/completions", "/v1/responses")
        native = request.url.path == "/v1/responses"
        self.requests.append((request.url, request.headers, payload))
        if self.failure == "timeout":
            raise httpx.ReadTimeout("injected")
        if self.failure == "throttle":
            response = JSONResponse({"error": {"message": "busy", "type": "rate_limit"}}, status_code=429)
        elif self.failure == "unavailable":
            response = Response(UNAVAILABLE, status_code=503, media_type="application/json",
                                headers={"retry-after": "7"})
        elif payload.get("stream"):
            response = StreamingResponse(self.stream(self.responses_chunks if native else self.chunks),
                                         media_type="text/event-stream")
        else:
            response = JSONResponse(NATIVE_RESPONSE if native else self.answer)
        response.headers.update(self.response_headers)
        await response(scope, receive, send)

    async def stream(self, chunks):
        try:
            for index, chunk in enumerate(chunks):
                if index == self.gate_after:
                    await self.release.wait()
                yield chunk
            if self.failure == "truncated":
                raise httpx.ReadError("injected stream interruption")
        finally:
            self.closed.set()


@dataclass
class Gateway:
    path: Path
    log: Path
    config: dict
    upstream: MockUpstream

    def save(self):
        self.path.write_text(yaml.safe_dump(self.config), encoding="utf-8")

    @asynccontextmanager
    async def run(self):
        app = create_app(config_path=self.path, log_path=self.log, upstream_transport=StreamingASGITransport(self.upstream))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=StreamingASGITransport(app), base_url="http://gateway.local") as client:
                yield client

    def records(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    monkeypatch.setenv("ROUTER_TEST_KEY", "local-dummy")
    profiles = [
        {
            "id": effort, "tier": tier, "upstream_model": "mock-engine", "cache_group": "shared",
            "api_key_env": "ROUTER_TEST_KEY", "extra_body": {"reasoning_effort": effort},
            "cost_in_per_1m": 2.0, "cost_out_per_1m": 5.0, "cache_discount": 0.25,
        }
        for tier, effort in enumerate(("low", "medium", "high"), 1)
    ]
    profiles[-1]["base_url"] = "http://strong.local/v1"
    config = {"base_url": "http://upstream.local/v1", "include_stream_usage": True, "profiles": profiles}
    instance = Gateway(tmp_path / "profiles.yaml", tmp_path / "routing.jsonl", config, MockUpstream())
    instance.save()
    return instance


@pytest.fixture
def chat():
    return {"model": "auto-router", "messages": [{"role": "user", "content": "Say hello."}]}
