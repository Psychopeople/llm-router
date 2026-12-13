"""Public protocol. All states are snapshots from BEFORE the given model request."""
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from importlib import import_module
import json
import math
import re
from time import perf_counter
from typing import Protocol
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

EFFORTS = ("low", "medium", "high")
MODES = {*("fixed_" + x for x in EFFORTS), "auto_progress", "external_task",
         "external_step", "external_stage"}


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return sha256(encoded(value)).hexdigest()


def detached(value):
    return json.loads(encoded(value))


@dataclass(frozen=True)
class RouterState:
    experiment_id: str
    group: str
    session_id: str
    instance_id: str
    step: int
    attempt: int
    request_id: str
    problem_statement: str
    messages: list[dict]
    recent_tool_calls: list[dict]
    recent_tool_results: list[dict]
    modified_files: list[str] | None
    error_history: list[dict]
    test_results: list[dict]
    progress: dict | None
    previous_effort: str | None
    previous_usage: dict | None
    cache_statistics: dict
    remaining_budget: float
    remaining_steps: int
    remaining_seconds: float
    effort_history: list[dict]


@dataclass(frozen=True)
class RouterDecision:
    effort: str
    probabilities: dict[str, float] = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.effort not in EFFORTS:
            raise ValueError("Map raw labels to low/medium/high in the adapter")
        p = self.probabilities
        if not isinstance(p, dict) or not isinstance(self.metadata, dict):
            raise ValueError("probabilities and metadata must be objects")
        if p and (any(not isinstance(k, str) or type(v) not in (int, float) or not 0 <= v <= 1
                      for k, v in p.items()) or not math.isclose(sum(p.values()), 1, abs_tol=1e-5)):
            raise ValueError("Expected a normalized distribution")
        encoded(asdict(self))


class ExternalRouter(Protocol):
    def decide(self, state: RouterState) -> RouterDecision: ...


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Router endpoint must not redirect experiment data")


class HTTPRouter:
    def __init__(self, url, timeout=10):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query or parts.fragment:
            raise ValueError("Expected a router service base URL without credentials")
        if not 0 < timeout <= 120:
            raise ValueError("Invalid router timeout")
        self.url, self.timeout = url.rstrip("/"), timeout
        self.client = build_opener(ProxyHandler({}), NoRedirect())

    def post(self, method, body, key):
        req = Request(self.url + "/" + method, data=encoded(body), headers={
            "Content-Type": "application/json", "Idempotency-Key": key})
        with self.client.open(req, timeout=self.timeout) as reply:
            data = reply.read(1_048_577)
            if len(data) > 1_048_576:
                raise ValueError("Oversized router reply")
            return json.loads(data) if data else None

    def decide(self, state):
        return self.post("decide", asdict(state), state.request_id)

    def stage(self, state):
        return self.post("stage", asdict(state), state.request_id + "-stage")["stage"]

    def apply(self, state, decision):
        payload = dict(state=asdict(state), decision=asdict(decision))
        return self.post("apply", payload, state.request_id + "-apply")


def plugin(spec):
    if "url" in spec:
        return HTTPRouter(**spec)
    if set(spec) - {"factory", "kwargs"}:
        raise ValueError("Unknown Python adapter options")
    module, name = spec["factory"].split(":")
    return getattr(import_module(module), name)(**detached(spec.get("kwargs", {})))


def validate(config):
    allowed = {"group", "mode", "router", "constraint", "feedback", "ablations", "configuration_update"}
    if set(config) - allowed or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,63}", config["group"]):
        raise ValueError("Unknown settings or invalid group")
    mode = config["mode"]
    if mode not in MODES or mode.startswith("external_") != bool(config.get("router")):
        raise ValueError("An external mode needs exactly one adapter")
    if config.get("constraint") and not mode.startswith("external_"):
        raise ValueError("Fixed and auto_progress modes cannot use an external constraint")
    if config.get("feedback", "frozen") not in ("frozen", "request", "episode", "both"):
        raise ValueError("Unknown feedback mode")
    if not mode.startswith("external_") and config.get("feedback", "frozen") != "frozen":
        raise ValueError("No callback target for this mode")
    if not isinstance(config.get("ablations", []), list) or set(config.get("ablations", [])) - {
            "no_handoff", "no_masking", "no_slow_path", "no_cache_penalty"}:
        raise ValueError("Unknown ablation")
    if type(config.get("configuration_update", True)) is not bool:
        raise ValueError("configuration_update must be boolean")
    encoded(config)


def normalize(output):
    if isinstance(output, RouterDecision):
        output = asdict(output)
    if not isinstance(output, dict):
        raise ValueError("Expected a RouterDecision or its JSON representation")
    return RouterDecision(**detached(output))


class Group:
    """One adapter instance per experiment arm, shared across its ordered tasks."""
    def __init__(self, config):
        validate(config)
        self.config = detached(config)
        self.router = plugin(config["router"]) if "router" in config else None
        self.constraint = plugin(config["constraint"]) if config.get("constraint") else None

    def session(self):
        return Selection(self)


class Selection:
    """Only the recommendation is reused. An optional gate runs for each request."""
    def __init__(self, group):
        self.group = group
        self.previous_stage = None
        self.recommendation = None

    def select(self, state):
        config = self.group.config
        mode, router = config["mode"], self.group.router
        start = perf_counter()
        stage = None
        reused = False
        if mode == "external_stage":
            stage = router.stage(RouterState(**detached(asdict(state))))
            if not isinstance(stage, str) or not stage.strip():
                raise ValueError("stage(state) must return a nonempty string")
        if mode == "auto_progress":
            decision = None
        elif mode.startswith("fixed_"):
            decision = RouterDecision(mode.removeprefix("fixed_"))
        elif self.recommendation and (mode == "external_task" or
                                      mode == "external_stage" and stage == self.previous_stage):
            decision, reused = self.recommendation, True
        else:
            decision = normalize(router.decide(RouterState(**detached(asdict(state)))))
            self.previous_stage, self.recommendation = stage, decision
        duration = (perf_counter() - start) * 1000
        gate = self.group.constraint
        gated = None
        if gate:
            gated = normalize(gate.apply(RouterState(**detached(asdict(state))), normalize(decision)))
        choice = gated or decision
        return dict(mode=mode, stage=stage, reused=reused, decision=asdict(decision) if decision else None,
                    constraint=asdict(gated) if gated else None, forced=choice.effort if choice else None,
                    router_ms=duration, total_ms=(perf_counter() - start) * 1000)


def request_headers(selected, config, original):
    """Only transport controls cross to the model gateway. No injected messages."""
    headers = {k: v for k, v in original.items() if k.lower() not in ("x-router-ablation", "x-force-profile")}
    if selected["forced"]:
        headers["X-Force-Profile"] = selected["forced"]
    if config.get("ablations"):
        headers["X-Router-Ablation"] = ",".join(config["ablations"])
    return headers
