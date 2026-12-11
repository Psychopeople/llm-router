import json
from copy import deepcopy

import pytest

from app.config import ContextEngineeringConfig
from app.policy.handoff import process_context


VERBOSE = "a reproducible observation. " * 45
GUESS = "Perhaps the old cache is corrupt."
ERROR = "Traceback (most recent call last):\n" + VERBOSE


def tool(result, call_id):
    return {"role": "tool", "name": "run", "tool_call_id": call_id, "content": result}


def assistant(text, call_id):
    return {"role": "assistant", "content": text, "tool_calls": [{
        "type": "function", "id": call_id, "function": {"name": "run", "arguments": "{}"},
    }]}


def test_masking_boundary_prefix_recent_outputs_and_copy_on_write():
    messages = [{"role": "system", "content": VERBOSE}, {"role": "user", "content": VERBOSE},
                tool("a" * 800, "boundary"), tool(VERBOSE, "old"),
                *[tool(VERBOSE, f"recent-{i}") for i in range(3)]]
    original = deepcopy(messages)
    cfg = ContextEngineeringConfig.model_validate({"masking": {"mask_batch_stride": 1}})
    result = process_context(messages, cfg, upgrade=False, failed=False)
    assert result.masking_triggered and not result.handoff_triggered
    assert messages == original
    expected = f"[Masked tool output from earlier step: {len(VERBOSE)} chars omitted]"
    assert result.messages[3] == {**messages[3], "content": expected}
    for i in (0, 1, 2, 4, 5, 6):
        assert result.messages[i] is messages[i]


def test_example_tool_history_inside_the_static_prefix_is_untouched():
    messages = [{"role": "system", "content": "Follow this example."}, assistant(GUESS, "example"),
                tool(VERBOSE, "example"), {"role": "user", "content": "Actual task."},
                tool(VERBOSE, "old"), tool(VERBOSE, "latest")]
    cfg = ContextEngineeringConfig.model_validate({"masking": {"keep_recent_tool_outputs": 1, "mask_batch_stride": 1}})
    result = process_context(messages, cfg, upgrade=False, failed=False)
    assert result.masking_triggered and all(result.messages[i] is messages[i] for i in (0, 1, 2, 3, 5))
    assert result.messages[4]["content"] == f"[Masked tool output from earlier step: {len(VERBOSE)} chars omitted]"


def test_recovery_handoff_preserves_tool_calls_objective_evidence_and_constraints():
    cfg = ContextEngineeringConfig.model_validate({"masking": {"keep_recent_tool_outputs": 0}})
    messages = [{"role": "system", "content": "Constraints"}, {"role": "user", "content": "Goal"},
                assistant(VERBOSE, "good"), tool(VERBOSE, "good"),
                assistant(None, "diagnostic"), tool(VERBOSE * 4 + ERROR + VERBOSE * 4, "diagnostic"),
                {"role": "user", "content": "Keep the original format."},
                {"role": "assistant", "content": GUESS}, assistant(None, "failed"),
                tool(ERROR, "failed"), assistant(VERBOSE, "retry"), tool(ERROR, "retry")]
    original = deepcopy(messages)
    result = process_context(messages, cfg, upgrade=True, failed=True)
    assert result.handoff_triggered and not result.masking_triggered
    assert messages == original and len(result.messages) == len(messages)
    for i in (0, 1, 2, 3, 4, 5, 6, 8, 9, 11):
        assert result.messages[i] is messages[i]
    marker = "[Prior weak-model commentary omitted for clean handoff]"
    assert result.messages[7]["content"] == result.messages[10]["content"] == marker
    assert result.messages[10]["tool_calls"] is messages[10]["tool_calls"]


def test_latest_user_task_is_a_hard_handoff_boundary():
    verified = {"role": "assistant", "content": "Verified against the original files. " + VERBOSE}
    history = [{"role": "user", "content": "Verify the inventory."}, verified,
               {"role": "user", "content": "New task: diagnose this ValueError: unknown field."}]
    cfg = ContextEngineeringConfig()
    fresh = process_context(history, cfg, upgrade=True, failed=True)
    assert fresh.messages is history and not fresh.handoff_triggered

    retry = history + [assistant(GUESS, "retry"), tool(ERROR, "retry")]
    active = process_context(retry, cfg, upgrade=True, failed=True)
    assert active.handoff_triggered and active.messages[1] is verified
    assert active.messages[3]["content"] == "[Prior weak-model commentary omitted for clean handoff]"
    assert active.messages[3]["tool_calls"] is retry[3]["tool_calls"] and active.messages[4] is retry[4]


@pytest.mark.parametrize("upgrade,failed,flags", [
    (False, True, frozenset()), (True, False, frozenset()), (True, True, frozenset({"no_handoff"})),
])
def test_handoff_guards_return_the_original_messages(upgrade, failed, flags):
    messages = [assistant(GUESS, "f"), tool(ERROR, "f")]
    result = process_context(messages, ContextEngineeringConfig(), upgrade=upgrade, failed=failed, ablations=flags)
    assert result.messages is messages and not result.handoff_triggered and not result.masking_triggered


def test_no_masking_does_not_disable_handoff_and_no_handoff_allows_masking():
    cfg = ContextEngineeringConfig.model_validate({"masking": {"keep_recent_tool_outputs": 0, "mask_batch_stride": 1}})
    messages = [assistant(GUESS, "old"), tool(VERBOSE, "old"), assistant(GUESS, "f"), tool(ERROR, "f")]
    clean = process_context(messages, cfg, upgrade=True, failed=True, ablations=frozenset({"no_masking"}))
    assert clean.handoff_triggered and not clean.masking_triggered
    assert clean.messages[1] is messages[1] and clean.messages[3] is messages[3]
    masked = process_context(messages, cfg, upgrade=True, failed=True, ablations=frozenset({"no_handoff"}))
    assert masked.masking_triggered and not masked.handoff_triggered
    assert masked.messages[2] is messages[2]
    assert masked.messages[3]["content"].startswith("[Masked tool output")


def test_masking_structured_tool_output_preserves_nontext_parts():
    cfg = ContextEngineeringConfig.model_validate({
        "masking": {"keep_recent_tool_outputs": 0, "min_chars_to_mask": 2, "mask_batch_stride": 1},
    })
    image = {"type": "input_image", "image_url": "https://images.invalid/graph.png"}
    messages = [tool([{"type": "input_text", "text": "old"}, image, {"type": "text", "text": " data"}], "old")]
    result = process_context(messages, cfg, upgrade=False, failed=False)
    assert result.masking_triggered and not result.handoff_triggered
    assert result.messages[0]["content"][0]["text"] == "[Masked tool output from earlier step: 8 chars omitted]"
    assert result.messages[0]["content"][1] is image and result.messages[0]["content"][2]["text"] == ""


def test_handoff_strategy_preserves_ids_citations_and_nontext_parts():
    cfg = ContextEngineeringConfig()
    citation = {"type": "url_citation", "start_index": 0, "end_index": 4, "url": "https://example.invalid"}
    cited = {"type": "output_text", "text": "Fact.", "annotations": [citation]}
    refusal = {"type": "refusal", "refusal": "Earlier refusal"}
    messages = [assistant([{"type": "output_text", "text": "think", "id": "t1"}, cited, refusal], "a"),
                tool(ERROR, "a")]

    class LocalSummary:
        def replacement(self, texts, max_chars):
            assert texts == ["think"] and max_chars == 240
            return "Prior attempt failed."

    result = process_context(messages, cfg, upgrade=True, failed=True, strategy=LocalSummary())
    rewritten, same_citation, same_refusal = result.messages[0]["content"]
    assert rewritten == {"type": "output_text", "text": "Prior attempt failed.", "id": "t1"}
    assert same_citation is cited and same_refusal is refusal
    assert result.messages[0]["tool_calls"] is messages[0]["tool_calls"]
    assert result.messages[1] is messages[1] and messages[0]["content"][0]["text"] == "think"


def test_default_batch_freezes_once_and_replays_identical_prefix_bytes():
    cfg = ContextEngineeringConfig()
    prefix = [{"role": "system", "content": VERBOSE}, {"role": "user", "content": VERBOSE}]
    history = prefix + [tool(VERBOSE + str(i), str(i)) for i in range(8)]
    early = process_context(history, cfg, upgrade=False, failed=False)
    assert early.masked_until_index == 0 and early.messages is history

    history.append(tool(VERBOSE, "ninth"))
    batch = process_context(history, cfg, upgrade=False, failed=False)
    assert batch.masked_until_index == len(prefix) + 6
    assert all(x["content"].startswith("[Masked tool output") for x in batch.messages[2:8])
    assert batch.messages[:2] == prefix and batch.messages[8:] == history[8:]
    frozen = json.dumps(batch.messages, ensure_ascii=False).encode()
    suffix = [{"role": "user", "content": VERBOSE}] * 5
    for n in range(1, len(suffix) + 1):
        longer = [*history, *suffix[:n]]
        replay = process_context(longer, cfg, upgrade=False, failed=False, masked_until_index=batch.masked_until_index)
        assert replay.masked_until_index == batch.masked_until_index
        assert json.dumps(replay.messages[:len(history)], ensure_ascii=False).encode() == frozen
        assert replay.messages[len(history):] == suffix[:n]


def test_high_water_uses_only_editable_text_outside_the_recent_window():
    cfg = ContextEngineeringConfig.model_validate({"masking": {"keep_recent_tool_outputs": 1}})
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "x" * 12000}}
    parts = [{"type": "text", "text": "中" * 5000}, image]
    history = [{"role": "user", "content": "Task"}, tool(parts, "one"),
               {"role": "user", "content": "文" * 6999}, tool(VERBOSE * 12, "recent")]
    early = process_context(history, cfg, upgrade=False, failed=False)
    assert early.messages is history
    history[2]["content"] += "。"
    reached = process_context(history, cfg, upgrade=False, failed=False)
    assert reached.masked_until_index == 3 and reached.masking_triggered
    assert reached.messages[1]["content"][1] is image
    assert reached.messages[2]["content"].count("文") < 6999 and reached.messages[-1] is history[-1]


@pytest.mark.parametrize("on_switch", [True, False])
def test_group_switch_and_ablations_preserve_the_committed_boundary(on_switch):
    cfg = ContextEngineeringConfig.model_validate({
        "masking": {"keep_recent_tool_outputs": 1, "mask_on_cache_switch": on_switch},
    })
    history = [{"role": "user", "content": "Task"}, tool(VERBOSE, "old"), tool(VERBOSE, "pending"),
               assistant(GUESS, "last"), tool(ERROR, "last")]
    options = {"masked_until_index": 2, "cache_group_changed": True}
    recovery = process_context(history, cfg, upgrade=True, failed=True, **options)
    assert recovery.handoff_triggered and recovery.messages[1] is history[1] and recovery.masked_until_index == 2
    ablated = process_context(history, cfg, upgrade=False, failed=False, ablations=frozenset({"no_masking"}), **options)
    assert ablated.messages is history and ablated.masked_until_index == 2
    ordinary = process_context(history, cfg, upgrade=True, failed=True, ablations=frozenset({"no_handoff"}), **options)
    assert ordinary.masked_until_index == (3 if on_switch else 2)
    assert ordinary.messages[1]["content"].startswith("[Masked tool output")
    assert ordinary.messages[2]["content"].startswith("[Masked tool output") is on_switch
    assert ordinary.messages[-1] is history[-1]

    shorter = process_context(history[:2], cfg, upgrade=False, failed=False,
                              masked_until_index=ordinary.masked_until_index)
    assert shorter.masked_until_index == ordinary.masked_until_index
    assert shorter.messages[-1] is history[1]
