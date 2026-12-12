"""Offline request trace contracts for both wire protocols."""

import pytest


@pytest.mark.parametrize(("path", "field"), [("/v1/chat/completions", "messages"), ("/v1/responses", "input")])
async def test_attempt_audit_preserves_blocked_recommendation_and_disjoint_clocks(gateway, path, field):
    headers = {"x-session-id": "test", "x-agent-step": "1", "x-agent-attempt": "1",
               "x-router-calibration-id": "a" * 32, "x-router-ablation": "no_slow_path,no_handoff,no_masking"}
    body = {field: [{"role": "user", "content": "Say hello."}]}
    async with gateway.run() as client:
        await client.post(path, json={**body, "model": "high"}, headers=headers)
        response = await client.post(path, json=body, headers={**headers, "x-agent-attempt": "2",
                                                              "x-router-calibration-id": "b" * 32})
    assert response.status_code == 200
    explicit, retry = gateway.records()
    assert explicit["recommended_profile"] == explicit["target_effort"] == explicit["profile"] == "high"
    assert explicit["decision_path"] == "explicit" and explicit["switch_blocked_by"] is None
    assert retry["step_index"] == 1 and retry["attempt_index"] == 2 and retry["calibration_id"] == "b" * 32
    assert retry["recommendation_reason"] == "routine task" and retry["recommended_profile"] == "low"
    assert retry["profile"] == retry["target_effort"] == "high"
    assert retry["switch_blocked_by"] == "hysteresis" and retry["reason"] == "keep previous profile (hysteresis)"
    assert retry["ablations"] == ["no_handoff", "no_masking", "no_slow_path"]
    for row in (explicit, retry):
        parts = [row[k] for k in ("session_wait_ms", "decision_ms", "context_ms", "request_build_ms")]
        assert min(parts) >= 0 and sum(parts) <= row["pre_send_ms"] <= row["total_ms"]
    for _, outer, _ in gateway.upstream.requests:
        assert not {"x-agent-attempt", "x-agent-step", "x-router-calibration-id"}.intersection(outer)


async def test_untrusted_headers_do_not_make_a_valid_attempt_or_fake_send_timing(gateway):
    async with gateway.run() as client:
        for key, value in [("f" * 32, "1"), ("f" * 32, "0"), ("secret", "1"), ("c" * 32, "-2"),
                           ("a" * 32, "1" * 100)]:
            reply = await client.post("/v1/chat/completions", json={"messages": []},
                                      headers={"x-router-calibration-id": key, "x-agent-attempt": value})
            assert reply.status_code == 400
    assert [row["attempt_index"] for row in gateway.records()] == [1, None, None, None, None]
    assert all(row["request_build_ms"] is None and row["pre_send_ms"] is None for row in gateway.records())
    assert "secret" not in gateway.log.read_text()
