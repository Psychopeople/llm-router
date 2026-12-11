import pytest


CHAT = "/v1/chat/completions"
DRY = "/debug/dry_run"


def tool_turn(chat, output, *, action_id="call-1", arguments=None):
    messages = chat["messages"].copy()
    if arguments is not None:
        messages.append({"role": "assistant", "content": None, "tool_calls": [{
            "id": action_id, "type": "function",
            "function": {"name": "shell", "arguments": arguments},
        }]})
    messages.append({"role": "tool", "tool_call_id": action_id, "content": output})
    return {**chat, "messages": messages}


async def test_error_streak_escalates_and_healthy_output_resets_it(gateway, chat):
    async with gateway.run() as client:
        first = tool_turn(chat, "KeyError: missing setting")
        assert (await client.post(CHAT, json=first)).status_code == 200
        second = tool_turn(chat, '{"exit_code": 17}')
        trace = (await client.post(DRY, json=second)).json()
        assert trace["signals"]["consecutive_errors"] == 2
        assert trace["confidence"] == 1 and trace["chosen_profile"] == "high"
        assert trace["decision_path"] == "fast_rule"
        assert (await client.post(CHAT, json=second)).headers["X-Routed-Profile"] == "high"
        healthy = tool_turn(chat, "100 tests passed, 0 tests failed.")
        trace = (await client.post(DRY, json=healthy)).json()
        assert trace["signals"]["consecutive_errors"] == 0 and not trace["signals"]["failure"]
        assert trace["switch_penalty_details"]["recommended_profile"] == "low"
        assert trace["switch_penalty_details"]["blocked_by"] == "hysteresis"
        assert (await client.post(CHAT, json=healthy)).headers["X-Routed-Profile"] == "high"
        assert (await client.post(DRY, json=first)).json()["signals"]["consecutive_errors"] == 1


async def test_repeated_tool_signatures_escalate_across_requests_and_in_history(gateway, chat):
    first = tool_turn(chat, "ready", action_id="a", arguments='{"cmd":"list", "path":"."}')
    second = tool_turn(chat, "ok", action_id="b", arguments='{"path":".","cmd":"list"}')
    history = {**first, "messages": first["messages"] + second["messages"][1:]}
    async with gateway.run() as client:
        trace = (await client.post(DRY, json=history)).json()
        assert trace["signals"]["tool_loop"] and trace["chosen_profile"] == "high"
        assert (await client.post(CHAT, json=first)).headers["X-Routed-Profile"] == "low"
        trace = (await client.post(DRY, json=second)).json()
        assert trace["signals"]["tool_loop"] and trace["confidence"] == 1
        assert (await client.post(CHAT, json=second)).headers["X-Routed-Profile"] == "high"
        followup = {**history, "messages": history["messages"] + [{"role": "user", "content": "Thanks."}]}
        trace = (await client.post(DRY, json=followup)).json()
        assert not trace["signals"]["tool_loop"] and trace["switch_penalty_details"]["recommended_profile"] == "low"
        assert trace["chosen_profile"] == "high" and trace["switch_penalty_details"]["blocked_by"] == "cooldown"


async def test_repeated_failing_tool_output_without_calls(gateway, chat):
    failing = tool_turn(chat, "OSError: disk full")
    async with gateway.run() as client:
        assert (await client.post(CHAT, json=failing)).status_code == 200
        trace = (await client.post(DRY, json=failing)).json()
        assert trace["signals"]["tool_loop"]


async def test_parallel_responses_calls_match_chat_by_id_with_reversed_outputs(gateway, chat):
    prior = tool_turn(chat, "ok", arguments="{}")
    calls = [{"id": name, "type": "function", "function": {"name": name, "arguments": "{}"}}
             for name in ("shell", "read")]
    outputs = [{"role": "tool", "tool_call_id": c["id"], "content": "ok"} for c in reversed(calls)]
    native_calls = [{"type": "function_call", "call_id": c["id"], **c["function"]} for c in calls]
    native_outputs = [{"type": "function_call_output", "call_id": o["tool_call_id"], "output": "ok"}
                      for o in outputs]
    chat_calls = [*chat["messages"], {"role": "assistant", "tool_calls": calls}]
    native_calls = [*chat["messages"], *native_calls]
    async with gateway.run() as client:
        for results in (False, True):
            chat_body = {"messages": chat_calls + (outputs if results else [])}
            native_body = {"input": native_calls + (native_outputs if results else [])}
            signals = [(await client.post(DRY, json=body)).json()["signals"] for body in (chat_body, native_body)]
            assert signals[0]["tool_signature"] == signals[1]["tool_signature"]
            assert signals[0]["tool_signature"] and not any(s["tool_loop"] for s in signals)
        assert (await client.post(CHAT, json=prior)).status_code == 200
        for body in (chat_body, native_body):
            trace = (await client.post(DRY, json=body)).json()
            assert trace["signals"]["tool_loop"] and trace["chosen_profile"] == "high"
        # An output from an incomplete provider transcript must not borrow the ID
        # from an earlier, already-completed action batch.
        orphan = {"input": native_body["input"] + [native_calls[-1], native_outputs[-1]]}
        signals = (await client.post(DRY, json=orphan)).json()["signals"]
        assert signals["tool_signature"] is None and not signals["tool_loop"]


async def test_transcript_streak_and_command_only_loop(gateway, chat):
    async with gateway.run() as client:
        first_action = tool_turn(chat, "ValueError: first", arguments="inspect")
        transcript = tool_turn(first_action, "exited with code 3", action_id="retry", arguments="verify")
        signals = (await client.post(DRY, json=transcript)).json()["signals"]
        assert signals["consecutive_errors"] == 2 and not signals["tool_loop"]
        first = tool_turn(chat, "Command: list\nfile1")
        second = tool_turn(chat, "Command: list\nfile2")
        assert (await client.post(CHAT, json=first)).headers["X-Routed-Profile"] == "low"
        trace = (await client.post(DRY, json=second)).json()
        assert trace["signals"]["tool_loop"] and trace["chosen_profile"] == "high"


@pytest.mark.parametrize("native", [False, True], ids=["chat", "responses"])
async def test_parallel_failure_escalation_is_independent_of_output_order(gateway, chat, native):
    calls = [{"id": name, "type": "function", "function": {"name": name, "arguments": "{}"}}
             for name in ("check", "verify")]
    if native:
        key = "input"
        actions = [{"type": "function_call", "call_id": call["id"], **call["function"]} for call in calls]
        results = [{"type": "function_call_output", "call_id": name, "output": output}
                   for name, output in (("check", "exit code 1"), ("verify", "ok"))]
    else:
        key = "messages"
        actions = [{"role": "assistant", "tool_calls": calls}]
        results = [{"role": "tool", "tool_call_id": name, "content": output}
                   for name, output in (("check", "exit code 1"), ("verify", "ok"))]
    async with gateway.run() as client:
        signatures = []
        for batch in (results, results[::-1]):
            body = {key: [*chat["messages"], *actions, *batch]}
            trace = (await client.post(DRY, json=body)).json()
            signals = trace["signals"]
            assert signals["failure"] and signals["consecutive_errors"] == 1
            assert trace["chosen_profile"] == "high" and not signals["tool_loop"]
            signatures.append(signals["tool_signature"])
        assert signatures[0] and signatures[0] == signatures[1]
        text_key = "output" if native else "content"
        both_failed = [{**item, text_key: "exit code 1"} for item in results]
        body = {key: [*chat["messages"], *actions, *both_failed]}
        signals = (await client.post(DRY, json=body)).json()["signals"]
        assert signals["consecutive_errors"] == 1 and not signals["tool_loop"]


async def test_chat_custom_tool_loop_matches_responses_signature(gateway, chat):
    def actions(call_id, text):
        return [
            {"role": "assistant", "tool_calls": [{"type": "custom", "id": call_id,
                "custom": {"name": "edit", "input": text}}]},
            {"role": "tool", "tool_call_id": call_id, "content": "ok"},
        ]

    first = {**chat, "messages": [*chat["messages"], *actions("a", "change field A")]}
    async with gateway.run() as client:
        assert (await client.post(CHAT, json=first)).headers["X-Routed-Profile"] == "low"
        for text, repeated in (("change field B", False), ("change field A", True)):
            chat_body = {"messages": [*chat["messages"], *actions("b", text)]}
            native_body = {"input": [*chat["messages"],
                {"type": "custom_tool_call", "call_id": "b", "name": "edit", "input": text},
                {"type": "custom_tool_call_output", "call_id": "b", "output": "ok"}]}
            traces = [(await client.post(DRY, json=body)).json() for body in (chat_body, native_body)]
            assert traces[0]["signals"]["tool_signature"] == traces[1]["signals"]["tool_signature"]
            for trace in traces:
                assert trace["signals"]["tool_loop"] is repeated
                assert trace["chosen_profile"] == ("high" if repeated else "low")


async def test_header_counts_override_the_message_signals(gateway, chat):
    async with gateway.run() as client:
        headers = {"X-Tool-Error-Count": "2", "X-Agent-Step": "12"}
        trace = (await client.post(DRY, json=chat, headers=headers)).json()
        assert trace["signals"]["step_index"] == 12
        assert trace["signals"]["consecutive_errors"] == 2
        assert trace["chosen_profile"] == "high"
        fail = tool_turn(chat, "ValueError: invalid input")
        trace = (await client.post(DRY, json=fail, headers={"X-Tool-Error-Count": "0"})).json()
        assert trace["signals"]["consecutive_errors"] == 0 and not trace["signals"]["failure"]


@pytest.mark.parametrize("options", [
    {"tool_choice": "auto"},
    {"tools": [{"type": "function", "function": {"name": "inspect"}}]},
])
async def test_tools_pruning_precedes_tier_selection_and_handles_empty_pool(gateway, chat, options):
    profiles = gateway.config["profiles"]
    profiles[0]["supports_tools"] = False
    profiles.insert(1, {**profiles[0], "id": "low-tools", "supports_tools": True})
    gateway.save()
    async with gateway.run() as client:
        payload = {**chat, **options}
        assert (await client.post(CHAT, json=payload)).headers["X-Routed-Profile"] == "low-tools"
        assert (await client.post(CHAT, json=chat)).headers["X-Routed-Profile"] == "low"
        for profile in profiles:
            profile["supports_tools"] = False
        gateway.save()
        assert (await client.post("/admin/reload")).status_code == 200
        assert (await client.post(CHAT, json=payload)).headers["X-Routed-Profile"] == "low"


async def test_system_text_contributes_to_token_estimate_but_not_routing(gateway, chat):
    system = "Traceback (most recent call last): analyze " * 50
    async with gateway.run() as client:
        original = (await client.post(DRY, json=chat)).json()
        expanded = {**chat, "messages": [{"role": "system", "content": system}, *chat["messages"]]}
        trace = (await client.post(DRY, json=expanded)).json()
        assert original["chosen_profile"] == trace["chosen_profile"] == "low"
        assert trace["signals"]["estimated_prompt_tokens"] >= original["signals"]["estimated_prompt_tokens"] + len(system) // 4
        tools = [{"type": "function", "function": {"name": "helper", "description": system}}]
        with_tools = (await client.post(DRY, json={**chat, "tools": tools})).json()
        assert with_tools["chosen_profile"] == "low"
        assert with_tools["signals"]["estimated_prompt_tokens"] >= original["signals"]["estimated_prompt_tokens"] + len(system) // 4


async def test_large_or_deep_tool_arguments_do_not_break_routing(gateway, chat):
    async with gateway.run() as client:
        for arguments in ("x" * 100_000, "[" * 1024 + "]" * 1024):
            payload = tool_turn(chat, "completed", arguments=arguments)
            trace = (await client.post(DRY, json=payload)).json()
            assert trace["chosen_profile"] == "low" and not trace["signals"]["tool_loop"]
