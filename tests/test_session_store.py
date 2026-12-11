import asyncio

import pytest

from app.state import SessionState, SessionStore


def advance(previous, signature=None):
    return previous.advance(
        step_index=previous.step_index + 1, profile_id="medium", consecutive_errors=1,
        tool_signature=signature, estimated_prompt_tokens=123,
    )


def test_state_snapshots_and_bounded_signature_history():
    initial = SessionState()
    state = initial
    for i in range(12):
        state = advance(state, str(i))
    assert state.recent_tool_signatures == tuple(str(i) for i in range(4, 12))
    assert advance(state).recent_tool_signatures == state.recent_tool_signatures
    assert state.step_index == 12 and state.prev_profile_id == "medium"
    assert state.estimated_prefix_tokens == 123 and state.consecutive_errors == 1
    assert state.cooldown_remaining == 0
    assert initial == SessionState()


async def test_peek_does_not_create_refresh_or_reorder_sessions():
    now = 0
    store = SessionStore(max_sessions=2, ttl_seconds=10, clock=lambda: now)
    for key in ("first", "second"):
        async with store.turn(key) as previous:
            store.commit(key, advance(previous))
        now += 1
    assert store.peek("first").step_index == 1 and store.peek("unknown").step_index == 0
    async with store.turn("third") as previous:
        store.commit("third", advance(previous))
    assert store.peek("first").step_index == 0
    now = 10
    assert store.peek("second").step_index == 1
    now = 11
    assert store.peek("second") == SessionState()
    assert store.peek("third").step_index == 1


async def test_concurrent_turns_survive_eviction_and_expiry_while_waiting():
    now = 0
    store = SessionStore(max_sessions=1, ttl_seconds=2, clock=lambda: now)
    async with store.turn("a") as previous:
        store.commit("a", advance(previous))
    waiting = asyncio.Event()

    async def next_turn():
        waiting.set()
        async with store.turn("a") as previous:
            assert previous.step_index == 2
            store.commit("a", advance(previous))

    async with asyncio.timeout(2):
        async with store.turn("a") as previous:
            waiter = asyncio.create_task(next_turn())
            await waiting.wait()
            now = 3
            async with store.turn("b") as other:
                store.commit("b", advance(other))
            assert store.peek("a").step_index == previous.step_index == 1
            store.commit("a", advance(previous))
        await waiter
    assert store.peek("a").step_index == 3
    assert store.peek("b") == SessionState()


async def test_cancelled_waiter_leaves_no_session_pinned():
    now = 0
    store = SessionStore(ttl_seconds=1, clock=lambda: now)
    waiting = asyncio.Event()

    async def cancelled_turn():
        waiting.set()
        async with store.turn("a"):
            pytest.fail("Cancelled waiter entered a locked turn")

    async with store.turn("a") as previous:
        waiter = asyncio.create_task(cancelled_turn())
        await waiting.wait()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        store.commit("a", advance(previous))
    now = 1
    assert store.peek("a") == SessionState()
