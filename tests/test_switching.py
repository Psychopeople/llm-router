import httpx
import pytest
from pydantic import ValidationError

from app.config import PolicyConfig, RouterConfig
from app.plugins.slow_judge import SlowJudgeClassifier
from app.policy.engine import RoutingEngine
from app.schemas import CanonicalRequest
from app.state import SessionState


@pytest.fixture
async def engine(gateway):
    low, medium, high = gateway.config["profiles"]
    low.update(cost_in_per_1m=2, cache_group="fast")
    medium.update(cost_in_per_1m=3)
    high.update(cost_in_per_1m=20, cache_group="strong")
    config = RouterConfig.model_validate(gateway.config)
    async with httpx.AsyncClient(transport=httpx.MockTransport(pytest.fail)) as client:
        yield RoutingEngine(config, SlowJudgeClassifier(config.slow_judge, client))


def request(content="Hello", **extra):
    return CanonicalRequest(messages=[
        {"role": "system", "content": "x" * 4000},
        {"role": "user", "content": content},
    ], **extra)


async def test_same_cache_group_zero_penalty_even_for_long_prefix(gateway):
    gateway.config["profiles"][-1]["cost_in_per_1m"] = 10
    config = RouterConfig.model_validate(gateway.config)
    state = SessionState(prev_profile_id="high", estimated_prefix_tokens=1_000_000)
    async with httpx.AsyncClient(transport=httpx.MockTransport(pytest.fail)) as client:
        engine = RoutingEngine(config, SlowJudgeClassifier(config.slow_judge, client))
        decision = await engine.decide(request(), state, {}, dry_run=True)
    details = decision.switch_penalty_details
    assert decision.chosen_profile == "low" and details["direction"] == "downgrade"
    assert details["same_cache_group"] is True and details["cache_penalty_usd"] == 0
    assert details["blocked_by"] is None and details["net_savings_usd"] > details["hysteresis_margin"]


async def test_equal_price_effort_ladder_can_downgrade_on_expected_output_savings(gateway):
    for profile, expected in zip(gateway.config["profiles"], (100, 200, 400), strict=True):
        profile["expected_output_tokens"] = expected
    config = RouterConfig.model_validate(gateway.config)
    async with httpx.AsyncClient(transport=httpx.MockTransport(pytest.fail)) as client:
        engine = RoutingEngine(config, SlowJudgeClassifier(config.slow_judge, client))
        decision = await engine.decide(request(), SessionState(prev_profile_id="high"), {}, dry_run=True)
    details = decision.switch_penalty_details
    assert details["cache_penalty_usd"] == details["estimated_input_savings_usd"] == 0
    assert details["estimated_output_savings_usd"] == pytest.approx((400 - 100) * 5 / 1_000_000)
    assert details["net_savings_usd"] > details["hysteresis_margin"] and decision.chosen_profile == "low"


async def test_cross_group_hysteresis_and_cooldown_preview(engine):
    state = SessionState(prev_profile_id="medium", prev_cache_group="shared",
                         estimated_prefix_tokens=1000, cooldown_remaining=2)
    for remaining in (2, 1, 0):
        decision = await engine.decide(request(), state, {}, dry_run=True)
        details = decision.switch_penalty_details
        assert state.cooldown_remaining == details["cooldown_remaining"] == remaining
        assert details["recommended_profile"] == "low" and details["final_profile"] == "medium"
        assert details["cache_penalty_usd"] == pytest.approx(1000 * 2 / 1e6 * 0.75)
        assert details["weighted_cache_penalty_usd"] == pytest.approx(details["cache_penalty_usd"] * 0.8)
        assert details["blocked_by"] == ("cooldown" if remaining else "hysteresis")
        assert details["net_savings_usd"] < 0
        state = state.advance(step_index=state.step_index + 1, profile_id=decision.chosen_profile,
                              consecutive_errors=0, tool_signature=None, estimated_prompt_tokens=1000, cache_group="shared",
                              cooldown_remaining=details["next_cooldown_remaining"])


async def test_upgrade_cost_is_asymmetric_and_recovery_bypasses_it(engine):
    state = SessionState(prev_profile_id="low", prev_cache_group="fast", estimated_prefix_tokens=1000)
    body = request("Traceback (most recent call last):")
    first = await engine.decide(body, state, {})
    d = first.switch_penalty_details
    assert d["direction"] == "upgrade" and first.chosen_profile == "low" and d["blocked_by"] == "cache_penalty"
    assert d["direction_weight"] == 0.2 and d["weighted_cache_penalty_usd"] == pytest.approx(0.003)
    recovered = await engine.decide(body, state, {"x-tool-error-count": "2"})
    d = recovered.switch_penalty_details
    assert d["final_profile"] == "high" and d["blocked_by"] is None and d["next_cooldown_remaining"] == 2


async def test_compacted_prompt_caps_the_reusable_prefix(engine):
    state = SessionState(prev_profile_id="high", prev_cache_group="strong", estimated_prefix_tokens=100_000)
    result = await engine.decide(request(), state, {}, dry_run=True)
    details = result.switch_penalty_details
    current_tokens = result.signals["estimated_prompt_tokens"]
    assert current_tokens < state.estimated_prefix_tokens
    assert details["estimated_prefix_tokens"] == current_tokens
    assert details["cache_penalty_usd"] == pytest.approx(current_tokens * 2 / 1e6 * 0.75)
    assert result.chosen_profile == "low" and details["blocked_by"] is None


async def test_reload_keeps_cache_group_from_last_successful_turn(gateway, chat):
    high = gateway.config["profiles"][-1]
    high["cache_group"] = "old-group"
    gateway.save()
    async with gateway.run() as client:
        routed = await client.post("/v1/chat/completions", json=chat, headers={"X-Force-Profile": "high"})
        assert routed.status_code == 200 and routed.headers["x-routed-profile"] == "high"
        high["cache_group"] = gateway.config["profiles"][0]["cache_group"]
        gateway.save()
        assert (await client.post("/admin/reload")).status_code == 200
        trace = (await client.post("/debug/dry_run", json=chat)).json()
    details = trace["switch_penalty_details"]
    assert trace["prev_profile"] == "high" and details["recommended_profile"] == "low"
    assert details["same_cache_group"] is False
    assert details["cache_penalty_usd"] == pytest.approx(trace["signals"]["estimated_prompt_tokens"] * 2 / 1e6 * 0.75)


@pytest.mark.parametrize("headers,requested", [
    ({"x-force-profile": "low"}, "auto-router"),
    ({"x-router-ablation": " no_Masking , NO_cache_PENALTY "}, "auto-router"),
    ({}, "low"),
])
async def test_debug_baselines_use_requested_profile_through_cooldown(engine, headers, requested):
    state = SessionState(prev_profile_id="high", estimated_prefix_tokens=1_000_000, cooldown_remaining=2)
    decision = await engine.decide(request(model=requested), state, headers)
    details = decision.switch_penalty_details
    assert decision.chosen_profile == "low" and details["blocked_by"] is None
    assert details["next_cooldown_remaining"] == 1
    if "x-router-ablation" in headers:
        assert details["cache_policy_ablated"] is True
        assert details["cache_penalty_usd"] == details["direction_weight"] == 0
    else:
        assert details["applied"] is False


@pytest.mark.parametrize("headers", [{}, {"x-router-ablation": "no_cache_penalty"}])
async def test_error_downgrade_is_blocked_and_does_not_consume_healthy_step(engine, monkeypatch, headers):
    classify = engine.fast.classify
    def recommend_low(ctx):
        return classify(ctx).model_copy(update={"chosen_profile": "low"})
    monkeypatch.setattr(engine.fast, "classify", recommend_low)
    state = SessionState(prev_profile_id="high", cooldown_remaining=1)
    result = await engine.decide(request("exit code 1"), state, headers)
    assert result.chosen_profile == "high"
    assert result.switch_penalty_details["blocked_by"] == "active_error"
    assert result.switch_penalty_details["next_cooldown_remaining"] == 1


async def test_cache_ablation_keeps_hysteresis(engine):
    state = SessionState(prev_profile_id="high", estimated_prefix_tokens=90_000, cooldown_remaining=2)
    body = CanonicalRequest(messages=[{"role": "user", "content": "Hi"}])
    result = await engine.decide(body, state, {"x-router-ablation": "no_cache_penalty"})
    details = result.switch_penalty_details
    assert details["cache_penalty_usd"] == 0 and details["direction_weight"] == 0
    assert 0 < details["net_savings_usd"] < details["hysteresis_margin"]
    assert details["blocked_by"] == "hysteresis" and result.chosen_profile == "high"
    equal = engine.config.policy.model_copy(update={"hysteresis_margin": details["net_savings_usd"]})
    boundary = RoutingEngine(engine.config.model_copy(update={"policy": equal}), engine.judge)
    result = await boundary.decide(body, state, {"x-router-ablation": "no_cache_penalty"})
    assert result.switch_penalty_details["blocked_by"] == "hysteresis"
    equal_prices = [p.model_copy(update={"cost_in_per_1m": 2}) for p in engine.config.profiles]
    config = RouterConfig.model_validate({"profiles": equal_prices, "policy": {"hysteresis_margin": 0}})
    result = await RoutingEngine(config, engine.judge).decide(body, state, {"x-router-ablation": "no_cache_penalty"})
    assert result.switch_penalty_details["net_savings_usd"] == 0
    assert result.switch_penalty_details["blocked_by"] == "hysteresis"


async def test_reload_or_tool_pruning_cannot_keep_an_unavailable_profile(engine):
    prior = SessionState(prev_profile_id="removed", cooldown_remaining=2)
    decision = await engine.decide(request(), prior, {})
    assert decision.chosen_profile == "low" and decision.switch_penalty_details["direction"] == "initial"
    assert decision.switch_penalty_details["next_cooldown_remaining"] == 0

    profiles = tuple(p.model_copy(update={"supports_tools": p.id != "high"}) for p in engine.config.profiles)
    # Revalidate to create a fresh profile lookup along with the new pool.
    config = RouterConfig.model_validate({"profiles": profiles})
    fresh = RoutingEngine(config, engine.judge)
    decision = await fresh.decide(request(tools=[{"type": "function"}]), SessionState(
        prev_profile_id="high", cooldown_remaining=2, estimated_prefix_tokens=150_000,
    ), {})
    assert decision.chosen_profile == "low" and decision.switch_penalty_details["bypassed_by"] == "previous_profile_ineligible"


@pytest.mark.parametrize("key,value", [("hysteresis_margin", -1), ("lambda_down", float("inf")),
                                       ("downgrade_cooldown_steps", -1)])
def test_invalid_policy_config(key, value):
    with pytest.raises(ValidationError):
        PolicyConfig.model_validate({key: value})
