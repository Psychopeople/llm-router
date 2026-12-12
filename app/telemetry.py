"""Per-request usage accounting and an asynchronous JSONL writer."""

import asyncio
import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from .schemas import ModelProfile


@dataclass(slots=True)
class AuditRecord:
    started: float = field(default_factory=perf_counter)
    calibration_id: str | None = None
    session_id: str | None = None
    experiment_tag: str | None = None
    step_index: int | None = None
    attempt_index: int | None = None
    progress_status: str | None = None
    progress_from: str | None = None
    progress_digest: str | None = None
    progress_policy: dict | None = None
    progress_ms: float | None = None
    stream: bool = False
    http_status_code: int | None = None
    stream_outcome: str | None = None
    profile: str | None = None
    prev_profile: str | None = None
    recommended_profile: str | None = None
    recommendation_reason: str | None = None
    switch_blocked_by: str | None = None
    cooldown_remaining: int | None = None
    ablations: tuple[str, ...] = ()
    upstream_model: str | None = None
    target_effort: str | None = None
    decision_path: str | None = None
    reason: str | None = None
    decision_ms: float | None = None
    session_wait_ms: float | None = None
    context_ms: float | None = None
    request_build_ms: float | None = None
    pre_send_ms: float | None = None
    switch_triggered: bool = False
    handoff_triggered: bool = False
    masking_triggered: bool = False
    # 本次转发采用的候选边界。请求失败时会话不会提交该位置。
    masked_until_index: int | None = None
    ttft_ms: float | None = None
    prompt_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None
    cache_write_12h_tokens: int | None = None
    uncached_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_tokens: int | None = None
    estimated_cost_usd: float | None = None

    def capture_usage(self, usage: object, profile: ModelProfile, *, responses: bool = False) -> None:
        if not isinstance(usage, dict):
            return

        def tokens(source: object, key: str) -> int | None:
            value = source.get(key) if isinstance(source, dict) else None
            return value if type(value) is int and 0 <= value < 2**63 else None

        input_key, output_key = ("input_tokens", "output_tokens") if responses else ("prompt_tokens", "completion_tokens")
        self.prompt_tokens = tokens(usage, input_key)
        self.completion_tokens = tokens(usage, output_key)
        details = usage.get(input_key + "_details")
        self.cached_tokens = tokens(details, "cached_tokens")
        self.cache_write_tokens = tokens(details, "cache_write_tokens")
        created = tokens(details, "cache_creation_tokens")
        if self.cache_write_tokens is None:
            self.cache_write_tokens = created
        split = details.get("cache_write_tokens_details") if isinstance(details, dict) else None
        self.cache_write_12h_tokens = tokens(split, "ttl_12h_tokens")
        short = tokens(split, "ttl_30m_tokens")
        self.reasoning_tokens = tokens(usage.get(output_key + "_details"), "reasoning_tokens")
        self.estimated_cost_usd = self.uncached_tokens = None
        if self.prompt_tokens is None or self.completion_tokens is None:
            return
        # A malformed non-null counter must not quietly turn into a zero, even
        # when a second alias or the arithmetic sum looks plausible.
        if profile.cache_write_per_1m is not None or profile.cache_write_12h_per_1m is not None:
            for source, fields in (
                (details, ("cached_tokens", "cache_write_tokens", "cache_creation_tokens")),
                (split, ("ttl_30m_tokens", "ttl_12h_tokens")),
                (usage.get(output_key + "_details"), ("reasoning_tokens",)),
            ):
                if source is not None and (not isinstance(source, dict) or any(
                    source.get(key) is not None and tokens(source, key) is None for key in fields
                )):
                    return
            if (self.reasoning_tokens or 0) > self.completion_tokens:
                return
        cached, writes = self.cached_tokens or 0, self.cache_write_tokens or 0
        long = self.cache_write_12h_tokens or 0
        if (cached + writes > self.prompt_tokens or long > writes
                or (created is not None and created != writes)
                or (short is not None and short + long != writes)):
            return
        # The default tariff bills all non-read input alike. A split tariff requires
        # explicit counters. Never charge aliases, TTL subsets or reasoning twice.
        write_rate = profile.cache_write_per_1m
        long_rate = profile.cache_write_12h_per_1m
        if (write_rate is not None or long_rate is not None) and (
            self.cached_tokens is None or self.cache_write_tokens is None
            or (writes and long_rate is not None and self.cache_write_12h_tokens is None)
        ):
            return
        if write_rate is None:
            write_rate = profile.cost_in_per_1m
        if long_rate is None:
            long_rate = write_rate
        self.uncached_tokens = self.prompt_tokens - cached - writes
        input_cost = ((self.uncached_tokens + cached * profile.cache_discount) * profile.cost_in_per_1m
                      + (writes - long) * write_rate + long * long_rate)
        self.estimated_cost_usd = (input_cost + self.completion_tokens * profile.cost_out_per_1m) / 1_000_000


class AuditLogger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._queue: asyncio.Queue[dict | None] = asyncio.Queue(maxsize=4096)
        self._pending_puts: set[asyncio.Task] = set()
        self._worker: asyncio.Task | None = None

    async def start(self) -> None:
        await asyncio.to_thread(self.path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(self.path.touch, exist_ok=True)
        self._worker = asyncio.create_task(self._run())

    async def record(self, audit: AuditRecord, status_code: int) -> None:
        row = asdict(audit)
        row["total_ms"] = (perf_counter() - row.pop("started")) * 1000
        row["ts"] = datetime.now(timezone.utc).isoformat()
        row["status_code"] = status_code
        try:
            self._queue.put_nowait(row)
        except asyncio.QueueFull:
            # An interrupted client must not cancel a record waiting for space.
            put = asyncio.create_task(self._queue.put(row))
            self._pending_puts.add(put)
            put.add_done_callback(self._pending_puts.discard)
            await asyncio.shield(put)

    async def flush(self) -> None:
        if self._pending_puts:
            await asyncio.gather(*self._pending_puts)
        await self._queue.join()

    async def close(self) -> None:
        if self._worker is not None:
            await self.flush()
            await self._queue.put(None)
            await self._worker
            self._worker = None

    async def _run(self) -> None:
        while True:
            batch = [await self._queue.get()]
            while batch[-1] is not None and len(batch) < 128 and not self._queue.empty():
                batch.append(self._queue.get_nowait())
            try:
                rows = [row for row in batch if row is not None]
                if rows:
                    await asyncio.to_thread(self._append, rows)
            except OSError:
                logging.getLogger(__name__).exception("Could not append routing telemetry")
            finally:
                for _ in batch:
                    self._queue.task_done()
            if batch[-1] is None:
                return

    def _append(self, rows: list[dict]) -> None:
        with self.path.open("a", encoding="utf-8", errors="backslashreplace", newline="\n") as file:
            for row in rows:
                file.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
