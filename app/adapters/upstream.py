"""Native OpenAI Chat Completions and Responses forwarding with passive usage observation."""

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from functools import partial
from time import perf_counter

import httpx
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from ..schemas import ModelProfile, chat_url
from ..telemetry import AuditLogger, AuditRecord
from .bridge import chat_completion
from .bridge_stream import ChatStreamBridge
from .sse import SSEObserver, json_object


CHAT_ONLY = {
    "messages", "n", "stop", "seed", "max_tokens", "max_completion_tokens", "response_format",
    "functions", "function_call", "frequency_penalty", "presence_penalty", "logit_bias", "logprobs",
    "audio", "modalities", "prediction", "verbosity", "web_search_options",
}
OnSuccess = Callable[[str | None], None]


class _UpstreamStream(StreamingResponse):
    def __init__(self, upstream: httpx.Response, headers: dict[str, str],
                 audit: AuditRecord, logger: AuditLogger, profile: ModelProfile, choices: int,
                 responses: bool, on_success: OnSuccess, bridge: ChatStreamBridge | None = None) -> None:
        self.upstream = upstream
        self.audit = audit
        self.logger = logger
        self.on_success = on_success
        self.observer = SSEObserver(audit, profile, choices, responses)
        self.bridge = bridge
        self.profile = profile
        self.eof = False
        self.transport_failure: tuple[str, int] | None = None
        super().__init__(self._chunks(), headers=headers, status_code=upstream.status_code,
                         media_type="text/event-stream")

    async def _chunks(self) -> AsyncIterator[bytes]:
        try:
            chunks = self.bridge.chunks(self.upstream) if self.bridge else self.upstream.aiter_bytes()
            async for chunk in chunks:
                yield chunk
            self.eof = True
        except httpx.TimeoutException:
            self.transport_failure = ("timeout", 504)
            raise
        except httpx.HTTPError:
            self.transport_failure = ("transport_error", 502)
            raise

    def _outcome(self) -> tuple[str, int]:
        if self.bridge and self.bridge.premature_eof:
            return "incomplete", 502
        if self.observer.error_seen:
            return "upstream_error", 502
        if self.transport_failure:
            return self.transport_failure
        if self.observer.incomplete or (self.bridge and self.bridge.incomplete):
            return "incomplete", self.status_code
        if self.observer.done or (self.observer.finished and all(self.observer.finished)):
            return "completed", self.status_code
        if self.eof:
            return "incomplete", 502
        return "client_disconnect", 499

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_observed(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                self.audit.http_status_code = message["status"]
            elif message["type"] == "http.response.body":
                self.observer.feed(message.get("body", b""), perf_counter())

        try:
            await super().__call__(scope, receive, send_observed)
        finally:
            try:
                try:
                    await self.body_iterator.aclose()
                finally:
                    await self.upstream.aclose()
            finally:
                if self.bridge and self.bridge.usage is not None:
                    self.audit.capture_usage(self.bridge.usage, self.profile, responses=True)
                self.audit.stream_outcome, status = self._outcome()
                if self.audit.stream_outcome == "completed":
                    self.on_success(self.observer.response_id)
                await self.logger.record(self.audit, status)


class _BufferedResponse(Response):
    """Run audit backpressure only after the buffered response is sent."""

    def __init__(self, response: Response, audit: AuditRecord, logger: AuditLogger,
                 on_success: Callable[[], None] | None) -> None:
        super().__init__(response.body, response.status_code, response.headers)
        self.audit = audit
        self.logger = logger
        self.on_success = on_success

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_observed(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                self.audit.http_status_code = message["status"]

        status = 499
        try:
            await super().__call__(scope, receive, send_observed)
            status = self.status_code
            if self.on_success is not None:
                self.on_success()
        finally:
            await self.logger.record(self.audit, status)


def _error(status: int, message: str) -> Response:
    error_type = "invalid_request_error" if status == 400 else "upstream_error"
    return JSONResponse(
        {"error": {"type": error_type, "message": message, "param": None, "code": None}},
        status_code=status,
    )


def prepare_chat(
    client: httpx.AsyncClient, profile: ModelProfile, payload: dict, *,
    include_usage: bool, stream: bool, responses: bool = False,
) -> tuple[httpx.Request, int] | Response:
    """Prepare the routed request without performing any upstream I/O."""
    headers = {"accept-encoding": "identity"}
    if profile.api_key_env:
        key = os.environ.get(profile.api_key_env)
        if not key:
            return _error(503, "The selected profile has no configured upstream credential.")
        if not key.isascii() or not key.isprintable() or key != key.strip():
            return _error(503, "The selected profile has an invalid upstream credential.")
        headers["authorization"] = f"Bearer {key}"
    overrides = profile.extra_body.copy()
    profile_options = overrides.pop("stream_options", None)
    body = {**payload, **overrides, "model": profile.upstream_model}
    client_options = payload.get("stream_options")
    if client_options is not None and not isinstance(client_options, dict):
        return _error(400, "stream_options must be an object.")
    inject_usage = include_usage and stream and not responses
    if profile_options is not None or inject_usage:
        options = {**(client_options or {}), **(profile_options or {})}
        if inject_usage:
            options["include_usage"] = True
        body["stream_options"] = options
    if responses:
        # 保留适配器锁定的缓存设置，防止档位附加参数改写会话缓存键或截断历史。
        for key in ("truncation", "prompt_cache_key"):
            if key in payload:
                body[key] = payload[key]
        effort = body.pop("reasoning_effort", None)
        if "reasoning" in payload:
            body["reasoning"] = payload["reasoning"]
        reasoning = body.get("reasoning", {})
        if effort is not None and isinstance(reasoning, dict):
            body["reasoning"] = {"effort": effort, **reasoning}
        for key in CHAT_ONLY:
            body.pop(key, None)
        if isinstance(body.get("stream_options"), dict) and "include_usage" in body["stream_options"]:
            options = dict(body.pop("stream_options"))
            options.pop("include_usage")
            if options:
                body["stream_options"] = options
    try:
        url = httpx.URL(profile.base_url.rstrip("/") + "/responses") if responses else chat_url(profile.base_url)
        try:
            request = client.build_request("POST", url, json=body, headers=headers)
        except (ValueError, RecursionError):
            return _error(400, "The chat payload contains a value that cannot be sent as JSON.")
    except (httpx.InvalidURL, UnicodeError):
        return _error(502, "The selected profile has an invalid upstream URL.")
    # A shared connection pool must not reuse another session's upstream cookie.
    request.headers.pop("cookie", None)
    if responses and stream:
        options = {**(client_options or {}), **(profile_options or {})}
        request.extensions["chat_stream_usage"] = include_usage or options.get("include_usage") is True
    choices = body.get("n")
    if choices is None:
        choices = 1
    return request, choices if type(choices) is int else 0


async def forward_chat(
    client: httpx.AsyncClient, profile: ModelProfile, prepared: tuple[httpx.Request, int] | Response,
    *, headers: dict[str, str], audit: AuditRecord, logger: AuditLogger, on_success: OnSuccess, responses: bool = False,
) -> Response:
    if isinstance(prepared, Response):
        response = prepared
    else:
        request, choices = prepared
        try:
            response = await _open_chat(client, profile, request, choices, audit, logger, responses, on_success)
        except asyncio.CancelledError:
            await logger.record(audit, 499)
            raise
        except Exception:
            await logger.record(audit, 500)
            raise
    if isinstance(response, _UpstreamStream):
        response.headers.update(headers)
        return response
    commit = None
    if 200 <= response.status_code < 300:
        body = json_object(response.body)
        bridge = not responses and profile.upstream_api == "responses"
        uses_responses = responses or bridge
        audit.capture_usage(body.get("usage"), profile, responses=uses_responses)
        if bridge:
            metadata = {k: v for k, v in response.headers.items() if k not in ("content-length", "content-type")}
            if body.get("status") == "failed" or body.get("error") is not None:
                response = JSONResponse({"error": body.get("error") or {"message": "上游 Responses 请求失败。"}},
                                        status_code=502, headers=metadata)
            else:
                try:
                    if body.get("status") not in ("completed", "incomplete"):
                        raise ValueError("上游返回非终止状态。")
                    converted = chat_completion(body, profile.upstream_model)
                    response = JSONResponse(converted, status_code=response.status_code, headers=metadata)
                except (ValueError, KeyError, TypeError, AttributeError):
                    response = _error(502, "上游 Responses 未返回有效的完成响应。")
                    response.headers.update(metadata)
        if (response.status_code < 300 and body and body.get("error") is None
                and (not uses_responses or body.get("status", "completed") == "completed")):
            response_id = body.get("id") if responses else None
            commit = partial(on_success, response_id if isinstance(response_id, str) else None)
    response.headers.update(headers)
    return _BufferedResponse(response, audit, logger, commit)


async def _open_chat(
    client: httpx.AsyncClient, profile: ModelProfile, request: httpx.Request,
    choices: int, audit: AuditRecord, logger: AuditLogger, responses: bool, on_success: OnSuccess,
) -> Response:
    upstream = None
    stream_owns_response = False
    try:
        audit.pre_send_ms = (perf_counter() - audit.started) * 1000
        upstream = await client.send(request, stream=True)
        response_headers = {
            key: value for key, value in upstream.headers.items()
            if key in {"content-type", "retry-after", "x-request-id", "cache-control"}
            or key.startswith("x-ratelimit-")
        }
        content_type = upstream.headers.get("content-type", "text/event-stream").split(";")[0].strip().lower()
        if audit.stream and upstream.is_success and content_type == "text/event-stream":
            bridge = None
            if not responses and profile.upstream_api == "responses":
                bridge = ChatStreamBridge(profile.upstream_model, request.extensions.get("chat_stream_usage", False))
            response = _UpstreamStream(upstream, response_headers, audit, logger, profile, choices,
                                       responses, on_success, bridge)
            stream_owns_response = True
            return response
        raw = await upstream.aread()
        return Response(raw, status_code=upstream.status_code, headers=response_headers)
    except (httpx.InvalidURL, UnicodeError):
        return _error(502, "The selected profile has an invalid upstream URL.")
    except httpx.TimeoutException:
        return _error(504, "The upstream request timed out.")
    except httpx.HTTPError:
        return _error(502, "The upstream request failed.")
    finally:
        if upstream is not None and not stream_owns_response:
            await upstream.aclose()
