"""The same experiment price sheet must not change profile selection."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from app.config import RouterConfig, UsagePrices
from app.telemetry import AuditRecord


PRICES = dict(cost_in_per_1m=.10, cache_discount=.10, cache_write_per_1m=.125,
              cache_write_12h_per_1m=.25, cost_out_per_1m=.50)
USAGE = dict(prompt_tokens=100, completion_tokens=20, completion_tokens_details={"reasoning_tokens": 7},
             prompt_tokens_details={"cached_tokens": 40, "cache_creation_tokens": 50, "cache_write_tokens": 50,
                                    "cache_write_tokens_details": {"ttl_30m_tokens": 40, "ttl_12h_tokens": 10}})


async def test_metering_preserves_forecasts_and_legacy_downgrade(gateway, chat):
    gateway.config["policy"] = {"downgrade_cooldown_steps": 0, "hysteresis_margin": .0005}
    for p, expected in zip(gateway.config["profiles"], (128, 384, 768)):
        p.update(cache_group="same", expected_output_tokens=expected)
    gateway.upstream.answer = dict(gateway.upstream.answer, usage=USAGE)
    for tariff in (None, PRICES):
        gateway.config["usage_prices"] = tariff
        gateway.save()
        headers = {"x-session-id": "one"}
        async with gateway.run() as client:
            await client.post("/v1/chat/completions", json={**chat, "model": "high"}, headers=headers)
            decision = (await client.post("/debug/dry_run", json=chat, headers=headers)).json()
            assert decision["chosen_profile"] == "low"
            assert decision["switch_penalty_details"]["estimated_output_savings_usd"] == pytest.approx(.0032)
            response = await client.post("/v1/chat/completions", json=chat, headers=headers)
            assert response.headers["x-routed-profile"] == "low"
    rows = gateway.records()
    assert [r["profile"] for r in rows] == ["high", "low"] * 2
    assert [r["estimated_cost_usd"] for r in rows] == pytest.approx([.00024] * 2 + [.0000189] * 2)
    assert gateway.upstream.requests[0][2] == gateway.upstream.requests[2][2]


@pytest.mark.parametrize("invalid", [{"cache_discount": 1.1}, {"cost_in_per_1m": -1},
                                     {"cache_write_per_1m": None}, {"tier": 4}, {"cost_out_per_1m": float("inf")}])
def test_tariff_is_complete_and_cannot_override_routing(invalid):
    with pytest.raises(ValidationError):
        UsagePrices.model_validate({**PRICES, **invalid})


@pytest.mark.parametrize("key,field,value", [
    ("prompt_tokens_details", "cache_creation_tokens", -1),
    ("prompt_tokens_details", "cache_write_tokens", True),
    ("prompt_tokens_details", "cache_write_tokens_details", {"ttl_30m_tokens": -1, "ttl_12h_tokens": 10}),
    ("completion_tokens_details", "reasoning_tokens", 21),
])
def test_inconsistent_counters_are_not_savings(gateway, key, field, value):
    cfg = RouterConfig.model_validate({**gateway.config, "usage_prices": PRICES})
    record = AuditRecord()
    raw = deepcopy(USAGE)
    raw[key][field] = value
    record.capture_usage(raw, cfg.metered_profiles["medium"])
    assert record.estimated_cost_usd is None
