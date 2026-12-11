"""Run one agent transcript through each public protocol and inspect the actual wire payload."""

from copy import deepcopy

import pytest


CHAT, RESPONSES, DRY = "/v1/chat/completions", "/v1/responses", "/debug/dry_run"
SYSTEM = "Keep the original schema and preserve all verified files. " * 15
GOAL = "Find the missing field in the local report."
INVENTORY = "Inventory verified. " * 12
GUESS = "I suspect the manifest is out of date. " * 8
HANDOFF = "[Prior weak-model commentary omitted for clean handoff]"


def profiles(gateway):
    low, _, high = gateway.config["profiles"]
    low.update(cache_group="small", cost_in_per_1m=1)
    high.update(cache_group="large", cost_in_per_1m=40)
    gateway.config["profiles"] = [low, high]
    gateway.config["context_engineering"] = {
        "masking": {"keep_recent_tool_outputs": 5, "min_chars_to_mask": 128, "mask_batch_stride": 1},
    }
    gateway.save()


def transcript(endpoint, count):
    history = [{"role": "user", "content": GOAL}]
    actions = [
        ("list", "List the verified files.", INVENTORY),
        ("check_schema", GUESS, "ValueError: required field missing"),
        ("load_manifest", GUESS, "Traceback (most recent call last): KeyError: region"),
        ("read_defaults", "Read the regional defaults.", "Defaults contain region."),
        ("apply_default", "Use the verified default.", "One field updated."),
        ("validate", "Verify the report.", "100 tests passed, 0 tests failed."),
    ]
    for index, (name, prose, output) in enumerate(actions[:count], start=1):
        call = {"id": f"call-{index}", "type": "function", "function": {"name": name, "arguments": "{}"}}
        if endpoint == CHAT:
            history += [{"role": "assistant", "content": prose, "tool_calls": [call]},
                        {"role": "tool", "name": name, "tool_call_id": call["id"], "content": output}]
        else:
            history += [{"role": "assistant", "content": prose, "type": "message"},
                        {"type": "function_call", "call_id": call["id"], **call["function"]},
                        {"type": "function_call_output", "call_id": call["id"], "output": output}]
    if endpoint == CHAT:
        return {"model": "auto-router", "messages": [{"role": "system", "content": SYSTEM}, *history]}
    return {"model": "auto-router", "instructions": SYSTEM, "input": history}


@pytest.mark.parametrize("endpoint", [CHAT, RESPONSES])
async def test_seven_agent_steps(gateway, endpoint):
    profiles(gateway)
    chosen = ["low", "low", "low", "high", "high", "high", "low"]
    holds = [None, None, "cache_penalty", None, "cooldown", "cooldown", None]
    cooldowns = [0, 0, 0, 2, 1, 0, 0]
    async with gateway.run() as client:
        for turn, profile in enumerate(chosen, start=1):
            body = transcript(endpoint, turn - 1)
            preview = (await client.post(DRY, json=body)).json()
            details = preview["switch_penalty_details"]
            assert (preview["step_index"], details["final_profile"], details["blocked_by"]) == (turn, profile, holds[turn - 1])
            assert details["next_cooldown_remaining"] == cooldowns[turn - 1]
            assert preview["handoff_triggered"] is (turn == 4) and preview["masking_triggered"] is (turn == 7)
            assert len(gateway.upstream.requests) == turn - 1
            reply = await client.post(endpoint, json=body)
            assert reply.status_code == 200
            assert reply.headers["x-session-id"] == preview["session_id"]
            assert reply.headers["x-routed-profile"] == profile and reply.headers["x-route-path"] == "fast_rule"
            assert reply.headers["x-route-reason"] == preview["reason"] and float(reply.headers["x-decision-ms"]) >= 0
            assert reply.headers["x-switch-triggered"] == str(turn in (4, 7)).lower()
            assert reply.headers["x-handoff-triggered"] == str(turn == 4).lower()
            assert reply.headers["x-masking-triggered"] == str(turn == 7).lower()
            expected = deepcopy(body)
            expected["model"] = "mock-engine"
            if endpoint == CHAT:
                expected["reasoning_effort"] = profile
            else:
                expected["reasoning"] = {"effort": profile}
                expected["prompt_cache_key"] = preview["session_id"]
                expected["truncation"] = "disabled"
            for item in expected["messages" if endpoint == CHAT else "input"]:
                if turn == 4 and item.get("content") == GUESS:
                    item["content"] = HANDOFF
                key = "output" if item.get("type") == "function_call_output" else "content"
                if turn == 7 and item.get(key) == INVENTORY:
                    item[key] = f"[Masked tool output from earlier step: {len(INVENTORY)} chars omitted]"
            assert gateway.upstream.requests[-1][2] == expected
        # The next turn pays for the prefix actually sent after masking.
        forwarded = {**expected, "model": "auto-router"}
        next_turn = (await client.post(DRY, json=forwarded)).json()
        assert next_turn["switch_penalty_details"]["estimated_prefix_tokens"] == next_turn["signals"]["estimated_prompt_tokens"]
        assert next_turn["signals"]["estimated_prompt_tokens"] < preview["signals"]["estimated_prompt_tokens"]
    rows = gateway.records()
    assert len(rows) == 7 and len({r["session_id"] for r in rows}) == 1
    for turn, row in enumerate(rows, start=1):
        assert (row["step_index"], row["prev_profile"], row["profile"]) == (
            turn, chosen[turn - 2] if turn > 1 else None, chosen[turn - 1],
        )
        assert row["switch_triggered"] is (turn in (4, 7))
        assert row["handoff_triggered"] is (turn == 4) and row["masking_triggered"] is (turn == 7)
        assert row["status_code"] == 200 and row["cached_tokens"] == 40


@pytest.mark.parametrize("endpoint", [CHAT, RESPONSES])
async def test_ablations_shared_by_preview_and_dispatch(gateway, endpoint):
    profiles(gateway)
    gateway.config["context_engineering"]["masking"]["keep_recent_tool_outputs"] = 1
    gateway.config["slow_judge"] = {"enabled": True, "protocol": "jev", "base_url": "http://judge.local/classify"}
    gateway.config["cascade"] = {"fast_confidence_threshold": 1}
    gateway.save()
    other = RESPONSES if endpoint == CHAT else CHAT
    async with gateway.run() as client:
        first = await client.post(other, json=transcript(other, 0), headers={"X-Force-Profile": "low"})
        body = transcript(endpoint, 2)
        headers = {"X-Router-Ablation": "No_Slow_Path, NO_CACHE_PENALTY, no_handoff,  No_Masking "}
        preview = (await client.post(DRY, json=body, headers=headers)).json()
        assert first.headers["x-session-id"] == preview["session_id"] and preview["prev_profile"] == "low"
        assert preview["decision_path"] == "fast_rule" and preview["chosen_profile"] == "high"
        assert preview["switch_penalty_details"]["cache_penalty_usd"] == 0
        assert not preview["handoff_triggered"] and not preview["masking_triggered"]
        # With the same session snapshot and a forced real upgrade, each transform
        # can be previewed independently before the fully ablated dispatch.
        for flag, expected in [("no_masking", (True, False)), ("no_handoff", (False, True))]:
            partial = await client.post(DRY, json=body, headers={"X-Force-Profile": "high", "X-Router-Ablation": flag})
            trace = partial.json()
            assert (trace["handoff_triggered"], trace["masking_triggered"]) == expected
        reply = await client.post(endpoint, json=body, headers=headers)
        assert reply.headers["x-route-path"] == "fast_rule" and reply.headers["x-routed-profile"] == "high"
        assert reply.headers["x-handoff-triggered"] == reply.headers["x-masking-triggered"] == "false"
        key = "messages" if endpoint == CHAT else "input"
        assert gateway.upstream.requests[-1][2][key] == body[key]
        assert not gateway.upstream.judge_requests


async def test_healthy_upgrade_after_error_streak_keeps_successful_commentary(gateway):
    profiles(gateway)
    failed = transcript(CHAT, 2)
    healthy = deepcopy(failed)
    healthy["messages"].extend([
        {"role": "assistant", "content": "I suspect this is fixed. Check the result.",
         "tool_calls": [{"id": "verify", "type": "function", "function": {"name": "verify", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "verify", "content": "100 tests passed."},
    ])
    async with gateway.run() as client:
        await client.post(CHAT, json=failed, headers={"X-Force-Profile": "low"})
        reply = await client.post(CHAT, json=healthy, headers={"X-Force-Profile": "high"})
        assert reply.headers["x-switch-triggered"] == "true"
        assert reply.headers["x-handoff-triggered"] == "false"
        assert gateway.upstream.requests[-1][2]["messages"] == healthy["messages"]


@pytest.mark.parametrize(("endpoint", "key"), [(CHAT, "messages"), (RESPONSES, "input")])
async def test_only_completed_switch_commits_batch_masking(gateway, endpoint, key):
    gateway.config["profiles"][-1]["cache_group"] = "independent"
    gateway.config["context_engineering"] = {"masking": {"keep_recent_tool_outputs": 1}}
    gateway.save()
    body = {key: [{"role": "user", "content": "Task"},
                  {"role": "user", "content": "inventory " * 100}, {"role": "user", "content": "ok"}]}
    low = {"X-Session-Id": "batch", "X-Force-Profile": "low"}
    same_group = {**low, "X-Force-Profile": "medium"}
    switch = {**low, "X-Force-Profile": "high"}
    async with gateway.run() as client:
        initial = await client.post(endpoint, json=body, headers=low)
        assert initial.status_code == 200 and initial.headers["x-masking-triggered"] == "false"
        preview = (await client.post(DRY, json=body, headers=switch)).json()
        assert preview["masking_triggered"] and not preview["handoff_triggered"] and preview["masked_until_index"] == 2
        gateway.upstream.failure = "unavailable"
        failed = await client.post(endpoint, json=body, headers=switch)
        assert failed.status_code == 503 and failed.headers["x-masking-triggered"] == "true"
        gateway.upstream.failure = None
        intact = await client.post(endpoint, json=body, headers=same_group)
        assert intact.headers["x-masking-triggered"] == "false"
        assert gateway.upstream.requests[-1][2][key] == body[key]
        completed = await client.post(endpoint, json=body, headers=switch)
        assert completed.status_code == 200 and completed.headers["x-masking-triggered"] == "true"
        frozen = gateway.upstream.requests[-1][2][key]
        assert frozen[0] == body[key][0] and len(frozen[1]["content"]) < len(body[key][1]["content"])
        extended = [*body[key], {"role": "user", "content": "result" * 180}]
        next_turn = await client.post(endpoint, json={key: extended}, headers=switch)
        assert next_turn.headers["x-masking-triggered"] == "true"
        assert gateway.upstream.requests[-1][2][key] == [*frozen, extended[-1]]
        if endpoint == RESPONSES:
            extra = [{"type": "function_call_output", "call_id": "new", "output": "fresh" * 200},
                     {"type": "function_call_output", "call_id": "latest", "output": "ok"}]
            continuation = await client.post(endpoint, json={"previous_response_id": next_turn.json()["id"],
                                                             "input": extra}, headers=switch)
            assert continuation.headers["x-masking-triggered"] == "false"
            assert gateway.upstream.requests[-1][2][key] == extra
    candidates = [r["masked_until_index"] for r in gateway.records()]
    assert candidates == ([0, 2, 0, 2, 2] + ([0] if endpoint == RESPONSES else []))


@pytest.mark.parametrize("completed", [True, False])
async def test_stream_only_commits_frozen_boundary_after_completion(gateway, completed):
    gateway.config["profiles"][-1]["cache_group"] = "independent"
    gateway.config["context_engineering"] = {"masking": {"keep_recent_tool_outputs": 1}}
    gateway.save()
    messages = [{"role": "user", "content": "Task"}, {"role": "user", "content": "trace" * 200},
                {"role": "user", "content": "ok"}]
    if not completed:
        gateway.upstream.chunks = gateway.upstream.chunks[:-1]
    low = {"X-Force-Profile": "low", "X-Session-Id": "stream-freeze"}
    high = {**low, "X-Force-Profile": "high"}
    async with gateway.run() as client:
        await client.post(CHAT, json={"messages": messages}, headers=low)
        stream = await client.post(CHAT, json={"messages": messages, "stream": True}, headers=high)
        assert stream.status_code == 200 and stream.headers["x-masking-triggered"] == "true"
        preview = (await client.post(DRY, json={"messages": messages}, headers=high if completed else low)).json()
        assert preview["masked_until_index"] == (2 if completed else 0)
