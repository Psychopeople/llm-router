"""Dedicated loopback gateway with a content-free receipt for each real outgoing request."""
import contextvars
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re

from .prepare import check, fingerprint, write, EFFORTS

_key = contextvars.ContextVar("calibration")


def outgoing(body):
    payload = dict(body)
    session = payload.pop("prompt_cache_key")
    reasoning = dict(payload["reasoning"])
    target = reasoning.pop("effort")
    payload["reasoning"] = reasoning
    check(re.fullmatch(r"[0-9a-f]{32}", session) and target in EFFORTS
          and payload["model"] == "gpt-6-luna" and not payload.get("stream")
          and not any(m.get("type") == "configuration_update" for m in payload["input"]),
          "Unexpected pilot request")
    return dict(session=session, target=target, body_digest=fingerprint(payload), model=payload["model"])


class CalibrationKey:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        headers = dict(scope.get("headers", []))
        token = _key.set(headers.get(b"x-router-calibration-id", b"").decode("ascii", "ignore"))
        try:
            await self.app(scope, receive, send)
        finally:
            _key.reset(token)


def create():
    from app.main import create_app
    app = create_app()
    app.add_middleware(CalibrationKey)
    parent = app.router.lifespan_context
    where = Path(os.environ["ROUTER_LOG_PATH"]).parent / "wire"
    where.mkdir(exist_ok=False)
    allow = set(json.loads(os.environ["PILOT_SESSIONS"]))

    async def capture(request):
        key = _key.get()
        check(re.fullmatch(r"[a-f0-9]{32}", key) and request.url.path.endswith("/responses"),
              "Unknown calibration or target")
        info = outgoing(json.loads(request.content))
        check(info["session"] in allow, "Unauthorized pilot session")
        write(where / (key + ".request.json"), info)

    async def confirm(response):
        receipt = {"status": response.status_code, "reported_effort": None, "reported_model": None}
        if response.status_code == 200:
            await response.aread()
            if "json" in response.headers.get("content-type", ""):
                raw = response.json()
                if isinstance(raw, dict):
                    reasoning = raw.get("reasoning") or {}
                    if isinstance(reasoning, dict) and reasoning.get("effort") in EFFORTS:
                        receipt["reported_effort"] = reasoning["effort"]
                    if isinstance(raw.get("model"), str) and re.fullmatch(r"[\w./:-]{1,100}", raw["model"]):
                        receipt["reported_model"] = raw["model"]
        write(where / (_key.get() + ".response.json"), receipt)

    @asynccontextmanager
    async def audited_lifespan(app):
        async with parent(app):
            hooks = app.state.upstream.event_hooks
            hooks["request"].append(capture)
            hooks["response"].append(confirm)
            yield

    app.router.lifespan_context = audited_lifespan
    return app
