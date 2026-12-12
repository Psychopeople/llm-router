"""Process-local snapshots for session routing decisions."""

import asyncio
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace

from .progress import ProgressDelta
from .policy.progress import EffortMemory


@dataclass(frozen=True, slots=True)
class SessionState:
    step_index: int = 0
    prev_profile_id: str | None = None
    consecutive_errors: int = 0
    recent_tool_signatures: tuple[str, ...] = ()
    estimated_prefix_tokens: int = 0
    cooldown_remaining: int = 0
    prev_cache_group: str | None = None
    # 消息位置从 1 开始，0 表示尚未冻结任何观察。
    masked_until_index: int = 0
    baseline_effort: str | None = None
    active_effort: str | None = None
    effort_transitions: dict[int, str] = field(default_factory=dict)
    effort_origin: tuple[str, str, str] | None = None
    effort_history_length: int = 0
    effort_history_digest: bytes = b""
    last_attempt_id: str | None = None
    last_attempt_index: int | None = None
    progress: ProgressDelta | None = None
    progress_memory: EffortMemory = EffortMemory()
    shadow_memory: EffortMemory = EffortMemory()

    def without_effort_history(self) -> "SessionState":
        """离开可重放的显式历史时，清除旧模型的档位和索引。"""
        if self.baseline_effort is None:
            return self
        return replace(self, baseline_effort=None, active_effort=None, effort_transitions={},
                       effort_origin=None, effort_history_length=0, effort_history_digest=b"")

    def would_switch_to(self, profile_id: str) -> bool:
        return self.prev_profile_id is not None and self.prev_profile_id != profile_id

    def advance(
        self, *, step_index: int, profile_id: str, consecutive_errors: int,
        tool_signature: str | None, estimated_prompt_tokens: int, cooldown_remaining: int | None = None,
        cache_group: str | None = None, masked_until_index: int = 0,
        progress_memory: EffortMemory | None = None, shadow_memory: EffortMemory | None = None,
    ) -> "SessionState":
        signatures = self.recent_tool_signatures
        if tool_signature is not None:
            signatures = (*signatures[-7:], tool_signature)
        return replace(
            self, step_index=step_index, prev_profile_id=profile_id, prev_cache_group=cache_group,
            consecutive_errors=consecutive_errors, recent_tool_signatures=signatures,
            estimated_prefix_tokens=estimated_prompt_tokens,
            masked_until_index=max(self.masked_until_index, masked_until_index),
            progress_memory=progress_memory or EffortMemory(used=self.progress_memory.used),
            shadow_memory=shadow_memory or EffortMemory(used=self.shadow_memory.used),
            cooldown_remaining=self.cooldown_remaining if cooldown_remaining is None else cooldown_remaining,
        )


@dataclass(slots=True)
class _ActiveTurn:
    state: SessionState
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


class SessionStore:
    def __init__(
        self, max_sessions: int = 4096, ttl_seconds: float = 1800,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_sessions < 1 or not ttl_seconds > 0:
            raise ValueError("Session capacity and TTL must be positive")
        self._capacity = max_sessions
        self._ttl = ttl_seconds
        self._clock = clock
        self._entries: OrderedDict[str, tuple[float, SessionState]] = OrderedDict()
        self._active: dict[str, _ActiveTurn] = {}
        self._responses: OrderedDict[str, tuple[str, str]] = OrderedDict()

    def remember_response(self, response_id: str, session_id: str, base_url: str) -> None:
        self._responses[response_id] = (session_id, base_url)
        self._responses.move_to_end(response_id)
        if len(self._responses) > self._capacity:
            self._responses.popitem(last=False)

    def response_origin(self, response_id: str) -> tuple[str, str] | None:
        return self._responses.get(response_id)

    def peek(self, session_id: str) -> SessionState:
        """Read the latest committed snapshot without touching the eviction order or TTL."""
        active = self._active.get(session_id)
        if active is not None:
            return active.state
        entry = self._entries.get(session_id)
        if entry is not None and entry[0] > self._clock():
            return entry[1]
        return SessionState()

    @asynccontextmanager
    async def turn(self, session_id: str) -> AsyncIterator[SessionState]:
        """Serialize only this session, retaining its snapshot while any caller waits."""
        active = self._active.get(session_id)
        if active is None:
            active = self._active[session_id] = _ActiveTurn(self.peek(session_id))
        active.users += 1
        try:
            async with active.lock:
                yield active.state
        finally:
            active.users -= 1
            if not active.users:
                del self._active[session_id]

    def commit(self, session_id: str, state: SessionState) -> None:
        """Publish a real decision inside its turn. All mutations run before the next await."""
        self._active[session_id].state = state
        now = self._clock()
        self._entries[session_id] = (now + self._ttl, state)
        self._entries.move_to_end(session_id)
        while self._entries:
            oldest_expiry, _ = next(iter(self._entries.values()))
            if oldest_expiry > now and len(self._entries) <= self._capacity:
                break
            self._entries.popitem(last=False)
