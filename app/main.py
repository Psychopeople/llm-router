"""HTTP entry points and lifespan for the routing gateway."""

import asyncio
import os
from collections.abc import Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import httpx
from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from .adapters.bridge import chat_input, chat_payload
from .adapters.responses import ResponsesRequest, decorate_responses
from .adapters.upstream import forward_chat, prepare_chat
from .config import load_config
from .plugins.harness_signals import estimate_prompt_tokens
from .plugins.heuristic import session_id_for
from .plugins.slow_judge import SlowJudgeClassifier
from .policy.engine import RoutingEngine
from .policy.handoff import DEFAULT_HANDOFF, HandoffStrategy, ProcessedContext, process_context
from .progress import receive_progress
from .schemas import CanonicalRequest, DecisionResult
from .state import SessionState, SessionStore
from .telemetry import AuditLogger, AuditRecord

ROOT = Path(__file__).resolve().parents[1]
CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"


class RequestLifetime:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] in (CHAT, RESPONSES):
            # Keep the session turn alive through the ASGI response, including disconnect cleanup.
            async with AsyncExitStack() as lifetime:
                scope.setdefault("state", {}).update(started=perf_counter(), lifetime=lifetime)
                await self.app(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def client_error(message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": message, "type": "invalid_request_error", "code": None}},
        status_code=400,
    )


def step_index(request: Request) -> int | None:
    value = request.headers.get("x-agent-step", "")
    return int(value) if len(value) <= 10 and value.isascii() and value.isdigit() else None


def calibration_id(request: Request) -> str | None:
    """Only accept the opaque per-attempt ID, never arbitrary header values."""
    value = request.headers.get("x-router-calibration-id", "")
    return value if len(value) == 32 and all(c in "0123456789abcdef" for c in value) else None


def attempt_index(request: Request, key: str | None) -> int | None:
    value = request.headers.get("x-agent-attempt", "")
    return int(value) if key and len(value) <= 10 and value.isascii() and value.isdigit() else None


def start_audit(request: Request, **fields) -> AuditRecord:
    key = calibration_id(request)
    return AuditRecord(started=request.state.started, calibration_id=key, step_index=step_index(request),
                       attempt_index=attempt_index(request, key) or None, **fields)


def create_app(
    config_path: Path | None = None,
    log_path: Path | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
    *, handoff_strategy: HandoffStrategy = DEFAULT_HANDOFF,
) -> FastAPI:
    if config_path is None:
        config_path = Path(os.environ.get("ROUTER_CONFIG_PATH") or ROOT / "config" / "profiles.yaml")
    if log_path is None:
        log_path = Path(os.environ.get("ROUTER_LOG_PATH") or ROOT / "logs" / "routing.jsonl")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = await asyncio.to_thread(load_config, config_path)
        app.state.sessions = SessionStore()
        app.state.reload_lock = asyncio.Lock()
        logger = AuditLogger(log_path)
        await logger.start()
        app.state.audit = logger
        try:
            async with httpx.AsyncClient(
                transport=upstream_transport,
                timeout=httpx.Timeout(120, connect=10, pool=10),
            ) as client:
                app.state.upstream = client
                app.state.engine = RoutingEngine(config, SlowJudgeClassifier(config.slow_judge, client))
                yield
        finally:
            await logger.close()

    app = FastAPI(title="Agent Router", version="0.1.0", lifespan=lifespan)
    app.add_middleware(RequestLifetime)

    @app.exception_handler(HTTPException)
    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError | HTTPException):
        if isinstance(exc, HTTPException) and (
            exc.status_code != 400 or request.url.path not in (CHAT, RESPONSES, "/debug/dry_run")
        ):
            return await http_exception_handler(request, exc)
        if request.url.path in (CHAT, RESPONSES):
            audit = start_audit(request, reason="Invalid model request")
            if isinstance(exc, RequestValidationError) and isinstance(exc.body, dict):
                model = exc.body.get("model", "auto-router")
                if isinstance(model, str):
                    audit.experiment_tag = model
            await app.state.audit.record(audit, 400)
        return client_error("Invalid request. Supply valid chat messages or Responses input.")

    @app.get("/health")
    async def health():
        return {"status": "ok", "profiles": list(app.state.engine.config.by_id)}

    @app.get("/v1/models")
    async def models():
        config = app.state.engine.config
        ids = ("auto-router", *config.by_id)
        if config.progress_routing:
            ids = (*ids, "auto-progress")
        rows = [
            {"id": name, "object": "model", "created": 0, "owned_by": "agent-router"}
            for name in ids
        ]
        return {"object": "list", "data": rows}

    @app.post("/admin/reload")
    async def reload_profiles():
        async with app.state.reload_lock:
            try:
                replacement = await asyncio.to_thread(load_config, config_path)
            except ValueError as exc:
                return client_error(str(exc))
            current = app.state.engine
            judge = current.judge
            if replacement.slow_judge != current.config.slow_judge:
                judge = SlowJudgeClassifier(replacement.slow_judge, app.state.upstream)
            app.state.engine = RoutingEngine(replacement, judge)
            return {"status": "ok", "profiles": list(replacement.by_id)}

    async def route(
        engine: RoutingEngine, body: CanonicalRequest, previous: SessionState,
        headers: Mapping[str, str], *, dry_run: bool = False, upstream_base_url: str | None = None,
        incremental: bool = False, audit: AuditRecord | None = None,
    ) -> tuple[DecisionResult, ProcessedContext]:
        decision = await engine.decide(body, previous, headers, dry_run=dry_run, upstream_base_url=upstream_base_url)
        context_started = perf_counter()
        prior = engine.config.by_id.get(previous.prev_profile_id)
        chosen = engine.config.by_id[decision.chosen_profile]
        signals = decision.signals
        previous_group = previous.prev_cache_group or (prior.cache_group if prior else None)
        context = process_context(
            body.messages, engine.config.context_engineering,
            upgrade=prior is not None and chosen.tier > prior.tier,
            failed=bool(signals["failure"] or signals["tool_loop"]),
            ablations=frozenset(decision.ablations), strategy=handoff_strategy,
            masked_until_index=0 if incremental else previous.masked_until_index,
            cache_group_changed=previous_group is not None and chosen.cache_group != previous_group,
        )
        if audit is not None:
            audit.context_ms = (perf_counter() - context_started) * 1000
            details = decision.switch_penalty_details
            audit.recommended_profile = details["recommended_profile"]
            audit.recommendation_reason = details["recommendation_reason"]
            audit.progress_policy = signals.get("progress_policy")
            audit.switch_blocked_by = details["blocked_by"]
            audit.cooldown_remaining = details["cooldown_remaining"]
            audit.ablations = tuple(decision.ablations)
            audit.decision_path = decision.decision_path
            audit.decision_ms = decision.decision_ms
        return decision, context

    def routing_input(
        wire: CanonicalRequest | ResponsesRequest, request: Request,
    ) -> tuple[CanonicalRequest, str, str | None, bool]:
        explicit = request.headers.get("x-session-id")
        group = request.headers.get("x-router-experiment-group")
        if isinstance(wire, ResponsesRequest):
            body = wire.canonical()
            session, base_url = wire.routing_session(body, explicit, app.state.sessions, group=group)
            return body, session, base_url, wire.previous_response_id is not None
        return wire, session_id_for(wire, explicit, group=group), None, False

    @app.post("/debug/dry_run")
    async def dry_run(body: CanonicalRequest | ResponsesRequest, request: Request):
        try:
            body, session, base_url, incremental = routing_input(body, request)
            previous = app.state.sessions.peek(session)
            config = app.state.engine.config
            if config.progress_routing or config.progress_shadow:
                key = calibration_id(request)
                _, delta = receive_progress(
                    request.headers.get("x-router-progress"), previous, session=session, key=key,
                    step=step_index(request), attempt=attempt_index(request, key),
                )
                previous = replace(previous, progress=delta)
            elif previous.progress is not None:
                previous = replace(previous, progress=None)
            decision, context = await route(
                app.state.engine, body, previous, request.headers, dry_run=True, upstream_base_url=base_url,
                incremental=incremental,
            )
        except ValueError as exc:
            return client_error(str(exc))
        return {
            **decision.model_dump(), "session_id": session, "step_index": decision.signals["step_index"],
            "experiment_tag": body.model,
            "prev_profile": previous.prev_profile_id,
            "switch_triggered": previous.would_switch_to(decision.chosen_profile),
            "masking_triggered": context.masking_triggered, "handoff_triggered": context.handoff_triggered,
            "masked_until_index": context.masked_until_index,
        }

    @app.post(CHAT)
    async def chat(body: CanonicalRequest, request: Request) -> Response:
        return await complete(body, request)

    @app.post(RESPONSES)
    async def responses(body: ResponsesRequest, request: Request) -> Response:
        return await complete(body, request)

    async def complete(wire: CanonicalRequest | ResponsesRequest, request: Request) -> Response:
        # Keep the same validated pool and pricing through any concurrent reload.
        engine = app.state.engine
        config = engine.config
        audit = start_audit(request, stream=wire.stream, experiment_tag=wire.model)
        try:
            native = isinstance(wire, ResponsesRequest)
            body, session, base_url, incremental = routing_input(wire, request)
            audit.session_id = session
            sessions = app.state.sessions
            wait_started = perf_counter()
            previous = await request.state.lifetime.enter_async_context(sessions.turn(session))
            audit.session_wait_ms = (perf_counter() - wait_started) * 1000
            if config.collect_progress:
                progress_started = perf_counter()
                status, delta = receive_progress(
                    request.headers.get("x-router-progress"), previous, session=session,
                    key=audit.calibration_id, step=audit.step_index, attempt=audit.attempt_index,
                )
                audit.progress_status = status
                if delta is not None:
                    audit.progress_from = delta.calibration_id
                    audit.progress_digest = delta.digest()
                # Preserve the usual success-only session commit. Missing or invalid
                # facts clear the old evidence without changing the routing policy.
                linked = status in ("initial", "accepted")
                previous = replace(previous, progress=delta, last_attempt_id=audit.calibration_id if linked else None,
                                   last_attempt_index=audit.attempt_index if linked else None)
                audit.progress_ms = (perf_counter() - progress_started) * 1000
            elif previous.last_attempt_id is not None or previous.progress is not None:
                previous = replace(previous, progress=None, last_attempt_id=None, last_attempt_index=None)
            decision, context = await route(
                engine, body, previous, request.headers, upstream_base_url=base_url, incremental=incremental, audit=audit,
            )
            build_started = perf_counter()
            signals = decision.signals
            profile = config.by_id[decision.chosen_profile]
            if native:
                payload = wire.payload(body, context.messages)
                history = wire.input
            else:
                payload = wire.model_dump(exclude={"messages"}, exclude_unset=True)
                payload["messages"] = context.messages
                if profile.upstream_api == "responses":
                    payload = chat_payload(payload)
                    history = payload["input"] if context.messages is body.messages else chat_input(body.messages)
            upstream_responses = native or profile.upstream_api == "responses"
            if upstream_responses:
                payload, effort_state, audit.target_effort = decorate_responses(
                    payload, profile, previous, session, history=history,
                )
            else:
                effort_state = previous.without_effort_history()
                target = profile.extra_body.get("reasoning_effort", payload.get("reasoning_effort"))
                audit.target_effort = target if isinstance(target, str) else None
            prepared = prepare_chat(
                app.state.upstream, profile, payload, responses=upstream_responses,
                include_usage=config.include_stream_usage, stream=body.stream,
            )
            audit.request_build_ms = (perf_counter() - build_started) * 1000
            audit.prev_profile = previous.prev_profile_id
            audit.step_index = signals["step_index"]
            if not isinstance(prepared, Response):
                audit.switch_triggered = previous.would_switch_to(profile.id)
                audit.handoff_triggered = context.handoff_triggered
                audit.masking_triggered = context.masking_triggered
                audit.masked_until_index = context.masked_until_index
        except asyncio.CancelledError:
            # Cancellation can arrive while this turn waits for the session or judge.
            await app.state.audit.record(audit, 499)
            raise
        except ValueError as exc:
            audit.reason = "Invalid routing selection or session"
            await app.state.audit.record(audit, 400)
            return client_error(str(exc))

        audit.profile = profile.id
        audit.upstream_model = profile.upstream_model
        audit.reason = decision.reason
        headers = {
            "X-Routed-Profile": profile.id,
            "X-Route-Reason": decision.reason,
            "X-Route-Path": decision.decision_path,
            "X-Decision-Ms": f"{decision.decision_ms:.4f}",
            "X-Session-Id": audit.session_id,
            "X-Switch-Triggered": str(audit.switch_triggered).lower(),
            "X-Handoff-Triggered": str(audit.handoff_triggered).lower(),
            "X-Masking-Triggered": str(audit.masking_triggered).lower(),
        }
        prefix_tokens = signals["estimated_prompt_tokens"]
        if context.messages is not body.messages:
            prefix_tokens = estimate_prompt_tokens(context.messages, payload.get("tools"))
        updated = effort_state.advance(
            step_index=audit.step_index, profile_id=profile.id, cache_group=profile.cache_group,
            consecutive_errors=signals["consecutive_errors"], tool_signature=signals["tool_signature"],
            estimated_prompt_tokens=prefix_tokens,
            # 增量 input 的位置属于本次追加内容，沿用之前的完整历史边界。
            masked_until_index=previous.masked_until_index if incremental else context.masked_until_index,
            cooldown_remaining=decision.switch_penalty_details["next_cooldown_remaining"],
            progress_memory=decision.progress_memory, shadow_memory=decision.shadow_memory,
        )

        def commit(response_id: str | None) -> None:
            if audit.http_status_code != 200:
                return
            sessions.commit(session, updated)
            if response_id:
                sessions.remember_response(response_id, session, profile.base_url)

        return await forward_chat(
            app.state.upstream,
            config.metered_profiles[profile.id],
            prepared,
            responses=native,
            on_success=commit,
            headers=headers,
            audit=audit,
            logger=app.state.audit,
        )

    return app


app = create_app()
