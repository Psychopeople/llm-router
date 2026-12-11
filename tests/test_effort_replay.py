import json

import pytest

from app.adapters.responses import decorate_responses
from app.schemas import ModelProfile
from app.state import SessionState


def enable_updates(gateway):
    for profile in gateway.config["profiles"]:
        profile["use_configuration_update"] = True
        profile["base_url"] = gateway.config["base_url"]
    gateway.save()


def message(role, text):
    return {"role": role, "content": text}


def update(effort):
    return {"type": "configuration_update", "reasoning": {"effort": effort}}


def wire_bytes(items):
    return json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@pytest.mark.parametrize("stream", [False, True])
async def test_four_turns_replay_byte_identical_history(gateway, stream):
    enable_updates(gateway)
    history = [message("system", "按要求解题。"), message("user", "第一问")]
    past = []
    efforts = ["low", "high", "high", "low"]
    async with gateway.run() as client:
        for turn, effort in enumerate(efforts):
            if turn:
                history.extend([message("assistant", f"回答 {turn}"), message("user", f"问题 {turn + 1}")])
            reply = await client.post("/v1/responses", json={
                "stream": stream, "input": history, "reasoning": {"summary": "auto"},
            }, headers={"X-Session-Id": "same-session", "X-Force-Profile": effort})
            assert reply.status_code == 200
            sent = gateway.upstream.requests[-1][2]
            assert sent["prompt_cache_key"] == "same-session" and sent["truncation"] == "disabled"
            assert sent["reasoning"] == {"summary": "auto", "effort": "low"}
            assert wire_bytes(sent["input"][:len(past)]) == wire_bytes(past)
            expected = history[:]
            if turn >= 3:
                expected.insert(7, update("low"))
            if turn >= 1:
                expected.insert(3, update("high"))
            assert sent["input"] == expected
            past = sent["input"]
    assert [row["target_effort"] for row in gateway.records()] == efforts


async def test_failed_and_dry_turns_leave_no_transition(gateway):
    enable_updates(gateway)
    history = [message("user", "开始")]
    async with gateway.run() as client:
        headers = {"X-Session-Id": "retry", "X-Force-Profile": "low"}
        await client.post("/v1/responses", headers=headers, json={"input": history})
        history.extend([message("assistant", "答复"), message("user", "继续")])
        headers["X-Force-Profile"] = "high"
        await client.post("/debug/dry_run", headers=headers, json={"input": history})
        gateway.upstream.failure = "unavailable"
        reply = await client.post("/v1/responses", headers=headers, json={"input": history})
        assert reply.status_code == 503
        gateway.upstream.failure = None
        headers["X-Force-Profile"] = "medium"
        history.extend([message("assistant", "新分支"), message("user", "继续")])
        await client.post("/v1/responses", headers=headers, json={"input": history})
        assert gateway.upstream.requests[-1][2]["input"] == [*history[:-1], update("medium"), history[-1]]


def build(previous, effort, history, *, endpoint="http://mock.local/v1", model="mock", edited=None, **fields):
    profile = ModelProfile(id=effort, tier=1, base_url=endpoint, upstream_model=model, cache_group="shared",
                           use_configuration_update=True, extra_body={"reasoning_effort": effort})
    return decorate_responses({"input": history if edited is None else edited, **fields},
                              profile, previous, "unit", history=history)


def test_duplicate_turns_collapse_transitions_without_mutating_committed_state():
    first = [message("user", "开始")]
    history = [*first, message("assistant", "开始工作"), message("user", "继续")]
    _, low, _ = build(SessionState(), "low", first)
    _, high, _ = build(low, "high", history)
    sent, medium, _ = build(high, "medium", history)
    assert sent["input"] == [*history[:-1], update("medium"), history[-1]]
    sent, again, _ = build(medium, "low", history)
    assert sent["input"] == history and again.effort_transitions == {}
    assert high.effort_transitions == {2: "high"} and medium.effort_transitions == {2: "medium"}


def test_changed_wire_masking_keeps_original_message_indices():
    first = [message("user", "任务"), message("assistant", "已执行"), message("user", "原始输出")]
    _, low, _ = build(SessionState(), "low", first)
    edited = [*first[:2], message("user", "[已遮蔽]")]
    raw = [*first, message("assistant", "失败"), message("user", "重试")]
    sent, _, _ = build(low, "high", raw, edited=[*edited, *raw[3:]])
    assert sent["reasoning"]["effort"] == "low" and sent["input"] == [*edited, raw[3], update("high"), raw[4]]


@pytest.mark.parametrize("change", ["shorter", "rewrite", "model", "origin"])
def test_forks_and_model_changes_use_fresh_indices(change):
    history = [message("user", "开始")]
    _, state, _ = build(SessionState(), "low", history)
    history.extend([message("assistant", "答复"), message("user", "继续")])
    _, state, _ = build(state, "high", history)
    options = {}
    if change == "shorter":
        history = history[:1]
    elif change == "rewrite":
        history[0] = message("user", "独立的问题")
    elif change == "model":
        options["model"] = "another-model"
    else:
        options["endpoint"] = "http://other.local/v1"
    sent, next_state, _ = build(state, "medium", history, **options)
    assert sent["input"] == history and sent["reasoning"]["effort"] == "medium"
    assert next_state.effort_transitions == {}


def test_explicit_client_options_and_reference_chains_are_preserved():
    history = [message("user", "开始")]
    _, state, _ = build(SessionState(), "low", history)
    history.append(message("user", "继续"))
    sent, state, target = build(state, "high", history, reasoning={"effort": "medium", "summary": "auto"},
                                prompt_cache_key="client-key", truncation="auto")
    assert sent == {"input": history, "reasoning": {"effort": "medium", "summary": "auto"},
                    "prompt_cache_key": "client-key", "truncation": "disabled"}
    assert target == state.baseline_effort == state.active_effort == "medium"
    for extra in [{"previous_response_id": "parent"}, {"conversation": "conv_1"}]:
        sent, detached, target = build(state, "high", history, **extra)
        assert sent["input"] == history and detached.baseline_effort is None and target == "high"
    manual = [*history, update("high"), message("user", "再问")]
    sent, detached, target = build(state, "low", manual)
    assert sent["input"] == manual and not detached.effort_transitions and target == "high"
