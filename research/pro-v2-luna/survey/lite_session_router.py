"""Opt-in LiteLLM 1.113.2 native pre-routing with caller-owned session IDs.

The original Router owns the classification rules and tier pins. Create one
instance per experiment, keep it for continuations, and give a task a fresh,
stable session id. No solver transport or request mutation is performed here.
"""
from copy import deepcopy

MODES = ("every_request", "user_turn", "session_affinity")
TIERS = dict(SIMPLE="luna-low", MEDIUM="luna-medium", COMPLEX="luna-high", REASONING="luna-high")


def from_service(mode, lite):
    """Reuse an open SystemOne.litellm() HTTP client for one isolated router."""
    if lite.client is None:
        raise ValueError("closed LiteLLM client")
    return build(mode, lite.client, model=lite.endpoint.model, timeout_ms=int(lite.endpoint.timeout*1000))


def build(mode, jev_client, *, model=None, timeout_ms=180000):
    if mode not in MODES or jev_client is None:
        raise ValueError("expected a LiteLLM mode and a Jev client")
    if type(timeout_ms) is not int or timeout_ms<=0:
        raise ValueError("positive timeout_ms is required")
    judge = {"timeout_ms": timeout_ms}
    if model is not None:
        if not isinstance(model,str) or not model.strip():
            raise ValueError("Jev model name is empty")
        judge["model"] = model
    import litellm
    from litellm.router_api import RoutingContext
    from litellm.router_strategy.complexity_router.complexity_router import ComplexityRouter
    config = dict(classifier_type="jev", jev_classifier_config=judge,
                  tiers=TIERS.copy(), classification_mode="user_turn" if mode=="user_turn" else "every_request",
                  session_affinity=mode=="session_affinity")
    return ComplexityRouter("complexity", RoutingContext(litellm.Router(model_list=[], num_retries=0)),
                            config, jev_client=jev_client, derive_savings_baseline=False)


async def route(router, prepared_messages, request_kwargs, session_id):
    """Return (effort, native cause) for a non-retry request. None tests absent metadata."""
    if {"model", "messages", "reasoning_effort", "reasoning"} & request_kwargs.keys():
        raise ValueError("pass unforced kwargs excluding model and messages")
    fields = deepcopy(request_kwargs)
    for key in ("metadata", "litellm_metadata"):
        meta = fields.get(key, {})
        if not isinstance(meta, dict) or "session_id" in meta or meta.get("litellm_session_id_generated"):
            raise ValueError("supply a single explicit session id")
    if session_id is not None:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("invalid session id")
        fields.setdefault("metadata", {})["session_id"] = session_id
    result = await router.async_pre_routing_hook(
        "complexity", fields, messages=deepcopy(prepared_messages), call_type="acompletion")
    if (not result or result.model not in TIERS.values() or not result.routing_decision
            or result.routing_decision.get("cause") not in {
                "jev_classifier", "session_affinity_pin", "user_turn_continuation"}):
        raise ValueError("unexpected LiteLLM choice")
    return result.model.removeprefix("luna-"), result.routing_decision["cause"]
