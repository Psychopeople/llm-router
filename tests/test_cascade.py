import asyncio

import pytest


CHAT = "/v1/chat/completions"
DRY = "/debug/dry_run"


def enable_judge(gateway):
    gateway.config["slow_judge"] = {
        "enabled": True, "protocol": "jev", "base_url": "http://judge.local/classify",
        "api_key_env": "", "model": "offline-judge", "fail_threshold": 2,
    }
    gateway.save()


@pytest.mark.parametrize("headers", [{}, {"X-Session-Id": "binding-test"}], ids=["derived", "explicit"])
async def test_turn_state_and_dry_run(gateway, chat, headers):
    failure = {"role": "tool", "content": "Build finished with exit code 1."}
    failed_turn = {**chat, "messages": [*chat["messages"], failure]}
    retry_call = {"id": "retry", "type": "function", "function": {"name": "rerun_tests", "arguments": "{}"}}
    healthy_turn = {**chat, "messages": [*failed_turn["messages"], {"role": "assistant", "tool_calls": [retry_call]},
                                         {"role": "tool", "tool_call_id": "retry", "content": "0 tests failed."}]}
    async with gateway.run() as client:
        first = await client.post(CHAT, json=chat, headers={**headers, "X-Agent-Step": "7"})
        session = first.headers["X-Session-Id"]
        assert first.headers["X-Switch-Triggered"] == "false"
        for _ in range(2):
            preview = (await client.post(DRY, json=failed_turn, headers=headers)).json()
            assert (preview["step_index"], preview["prev_profile"]) == (8, "low")
            assert preview["switch_triggered"] is True
            assert preview["signals"]["consecutive_errors"] == 1
        second = await client.post(CHAT, json=failed_turn, headers=headers)
        assert second.headers["X-Session-Id"] == session
        assert second.headers["X-Switch-Triggered"] == "true"
        again = (await client.post(DRY, json=failed_turn, headers=headers)).json()
        assert again["signals"]["consecutive_errors"] == 2 and again["confidence"] == 1
        assert again["chosen_profile"] == "high"
        healthy = (await client.post(DRY, json=healthy_turn, headers=headers)).json()
        assert healthy["signals"]["consecutive_errors"] == 0
        assert healthy["switch_penalty_details"]["recommended_profile"] == "low"
        assert healthy["switch_penalty_details"]["blocked_by"] == "cooldown"
        await client.post(CHAT, json=healthy_turn, headers=headers)
    rows = gateway.records()
    assert [r["session_id"] for r in rows] == [session] * 3
    assert [(r["step_index"], r["prev_profile"], r["profile"], r["switch_triggered"]) for r in rows] == [
        (7, None, "low", False), (8, "low", "high", True), (9, "high", "high", False),
    ]
    assert len(gateway.upstream.requests) == 3 and not gateway.upstream.judge_requests


async def test_parallel_turns_and_rejected_turn(gateway, chat):
    async with gateway.run() as client:
        invalid = await client.post(CHAT, json=chat, headers={"X-Force-Profile": "missing"})
        assert invalid.status_code == 400
        unencodable = await client.post(
            CHAT, content=b'{"messages":[{"role":"user","content":"Say hello."}],"factor":NaN}',
            headers={"Content-Type": "application/json"},
        )
        assert unencodable.status_code == 400 and not gateway.upstream.requests
        replies = await asyncio.gather(*(client.post(CHAT, json=chat) for _ in range(8)))
        assert all(reply.status_code == 200 for reply in replies)
    rows = sorted((r for r in gateway.records() if r["status_code"] == 200), key=lambda r: r["step_index"])
    assert [r["step_index"] for r in rows] == list(range(1, 9))
    assert [r["prev_profile"] for r in rows] == [None] + ["low"] * 7


async def test_cascade_shortcuts_and_slow_result(gateway, chat):
    enable_judge(gateway)
    uncertain = {**chat, "messages": [{"role": "user", "content": "Design a database migration."}]}
    async with gateway.run() as client:
        easy = await client.post(CHAT, json=chat)
        assert easy.headers["X-Route-Path"] == "fast_rule"
        preview = (await client.post(DRY, json=uncertain)).json()
        assert preview["signals"]["would_consult_judge"] and preview["chosen_profile"] == "medium"
        ablated = await client.post(CHAT, json=uncertain, headers={"X-Router-Ablation": "other, no_slow_path"})
        assert ablated.headers["X-Route-Path"] == "fast_rule"
        forced = await client.post(CHAT, json=uncertain, headers={"X-Force-Profile": "low"})
        assert forced.headers["X-Route-Path"] == "forced"
        assert not gateway.upstream.judge_requests
        judged = await client.post(CHAT, json=uncertain)
        assert judged.headers["X-Route-Path"] == "slow_judge" and judged.headers["X-Routed-Profile"] == "high"
        assert judged.headers["X-Switch-Triggered"] == "true"
    assert len(gateway.upstream.judge_requests) == 1
    assert gateway.upstream.requests[-1][2]["reasoning_effort"] == "high"
    assert gateway.records()[-1]["decision_path"] == "slow_judge"


async def test_fail_open_and_judge_reload_validation(gateway, chat):
    enable_judge(gateway)
    gateway.upstream.judge_status = 500
    chat["messages"][0]["content"] = "Design a database migration."
    async with gateway.run() as client:
        for _ in range(2):
            reply = await client.post(CHAT, json=chat)
            assert reply.status_code == 200
            assert reply.headers["X-Route-Path"] == "fallback_slow_error"
            assert reply.headers["X-Routed-Profile"] == "medium"
        assert (await client.post("/admin/reload")).status_code == 200
        preview = (await client.post(DRY, json=chat)).json()
        assert preview["decision_path"] == "fallback_breaker_open"
        assert preview["signals"]["would_consult_judge"] is False
        gateway.config["slow_judge"]["base_url"] = "http://127.0.0.999/judge"
        gateway.save()
        assert (await client.post("/admin/reload")).status_code == 400
        reply = await client.post(CHAT, json=chat, headers={"X-Session-Id": "another-session"})
        assert reply.status_code == 200 and reply.headers["X-Route-Path"] == "fallback_breaker_open"
    assert len(gateway.upstream.judge_requests) == 2 and len(gateway.upstream.requests) == 3


async def test_threshold_is_inclusive_and_judge_timeout_still_forwards(gateway, chat):
    enable_judge(gateway)
    gateway.config["cascade"] = {"fast_confidence_threshold": 0.72}
    gateway.config["slow_judge"]["timeout_ms"] = 25
    gateway.save()
    chat["messages"][0]["content"] = "Design a database migration."
    async with gateway.run() as client:
        local = await client.post(CHAT, json=chat)
        assert local.headers["X-Route-Path"] == "fast_rule" and not gateway.upstream.judge_requests
        gateway.config["cascade"]["fast_confidence_threshold"] = 0.8
        gateway.save()
        assert (await client.post("/admin/reload")).status_code == 200
        gateway.upstream.judge_release = asyncio.Event()
        async with asyncio.timeout(2):
            reply = await client.post(CHAT, json=chat)
        assert reply.status_code == 200 and reply.headers["X-Route-Path"] == "fallback_slow_error"
        assert reply.headers["X-Routed-Profile"] == "medium"
    assert len(gateway.upstream.judge_requests) == 1 and len(gateway.upstream.requests) == 2


async def test_cancel_during_judgment_releases_session(gateway, chat):
    enable_judge(gateway)
    gateway.upstream.judge_release = asyncio.Event()
    uncertain = {**chat, "messages": [{"role": "user", "content": "Design a database migration."}]}
    headers = {"X-Session-Id": "held-session"}
    async with gateway.run() as client:
        task = asyncio.create_task(client.post(CHAT, json=uncertain, headers=headers))
        try:
            await asyncio.wait_for(gateway.upstream.judge_entered.wait(), 2)
            other = await client.post(CHAT, json=chat, headers={"X-Session-Id": "independent"})
            assert other.status_code == 200 and not task.done()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            gateway.upstream.judge_release.set()
        assert (await client.post(CHAT, json=chat, headers=headers)).status_code == 200
    rows = [r for r in gateway.records() if r["session_id"] == "held-session"]
    assert [r["status_code"] for r in rows] == [499, 200]
    assert (rows[-1]["step_index"], rows[-1]["prev_profile"]) == (1, None)
