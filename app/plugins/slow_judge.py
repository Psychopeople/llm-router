"""Optional HTTP classifier with an event-loop-local circuit breaker."""

import asyncio
import json
import os
from collections.abc import Callable
from itertools import islice
from time import monotonic

import httpx

from ..config import SlowJudgeConfig
from ..schemas import DecisionResult, RoutingContext
from .harness_signals import sampled_text


class CircuitBreaker:
    def __init__(self, fail_threshold: int = 3, cooldown_sec: float = 30.0,
                 *, clock: Callable[[], float] = monotonic) -> None:
        self.fail_threshold = fail_threshold
        self.cooldown_sec = cooldown_sec
        self.clock = clock
        self.state = "CLOSED"
        self.generation = 0
        self.failures = 0
        self.retry_at = 0.0

    def would_allow(self) -> bool:
        return self.state == "CLOSED" or (self.state == "OPEN" and self.clock() >= self.retry_at)

    def allow_request(self) -> bool:
        if not self.would_allow():
            return False
        if self.state == "OPEN":
            self.state = "HALF_OPEN"
        return True  # Reserve the only half-open probe before the next await.

    def record(self, generation: int, *, success: bool) -> None:
        if generation != self.generation:
            return  # A request started before this circuit opened/recovered.
        if success:
            self.failures = 0
            if self.state == "HALF_OPEN":
                self.generation += 1
                self.state = "CLOSED"
        else:
            self.failures += 1
            if self.failures >= self.fail_threshold or self.state == "HALF_OPEN":
                self.generation += 1
                self.state = "OPEN"
                self.retry_at = self.clock() + self.cooldown_sec


def _judge_context(ctx: RoutingContext, config: SlowJudgeConfig) -> str:
    # Only scalar routing features and conversational text go to the judge.
    prefix = ""
    for key in ("consecutive_errors", "tool_loop", "failure", "complexity_hint",
                "step_index", "estimated_prompt_tokens"):
        value = ctx.signals.get(key)
        if type(value) in (bool, int):
            line = f"{prefix} {key}={value}".lstrip()
            if len(line) <= config.max_chars // 2:
                prefix = line
    remaining = config.max_chars - len(prefix)
    turn_limit = min(config.max_turns, max(1, remaining // 10))
    turns = list(islice((m for m in reversed(ctx.request.messages)
                         if m["role"] in {"user", "assistant", "tool"}), turn_limit))
    lines = [prefix] if prefix else []
    for index, turn in enumerate(reversed(turns)):
        remaining -= bool(lines)  # Separator between lines.
        if remaining <= 0:
            break
        width = remaining // (len(turns) - index)
        label = (turn["role"] + ": ")[:width]
        line = label + sampled_text(turn.get("content"), width - len(label))
        lines.append(line)
        remaining -= len(line)
    return "\n".join(lines)


def _unique_keys(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key in judge response")
    return obj


class SlowJudgeClassifier:
    def __init__(self, config: SlowJudgeConfig, client: httpx.AsyncClient) -> None:
        self.config = config
        self.client = client
        self.breaker = CircuitBreaker(config.fail_threshold, config.cooldown_sec)

    async def classify(self, ctx: RoutingContext) -> DecisionResult | None:
        generation = self.breaker.generation
        try:
            async with asyncio.timeout(self.config.timeout_ms / 1000):
                result = await self._classify(ctx)
        except asyncio.CancelledError:
            if self.breaker.state == "HALF_OPEN":
                self.breaker.record(generation, success=False)
            raise
        except (TimeoutError, httpx.HTTPError, ValueError, KeyError, TypeError, IndexError, RecursionError):
            self.breaker.record(generation, success=False)
            return None
        self.breaker.record(generation, success=True)
        return result

    async def _classify(self, ctx: RoutingContext) -> DecisionResult:
        cfg = self.config
        candidates = [{"id": p.id, "tier": p.tier} for p in ctx.candidates]
        context = _judge_context(ctx, cfg)
        if cfg.protocol == "jev":
            body = {"model": cfg.model, "candidates": candidates, "context": context}
        else:
            instruction = ('Select a routing profile. Reply only with {"profile":"id"} '
                           'or {"tier":integer}. Candidates: ' + json.dumps(candidates))
            body = {"model": cfg.model, "messages": [
                {"role": "system", "content": instruction}, {"role": "user", "content": context},
            ]}
        headers = {}
        if cfg.api_key_env:
            key = os.environ.get(cfg.api_key_env)
            if not key:
                raise ValueError("missing judge credential")
            headers["authorization"] = f"Bearer {key}"
        request = self.client.build_request("POST", cfg.endpoint, json=body, headers=headers,
                                            timeout=cfg.timeout_ms / 1000)
        request.headers.pop("cookie", None)
        response = await self.client.send(request, stream=True)
        try:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                if len(data) + len(chunk) > 65536:
                    raise ValueError("oversized judge response")
                data.extend(chunk)
        finally:
            await response.aclose()
        reply = json.loads(data, object_pairs_hook=_unique_keys)
        if cfg.protocol == "openai_chat":
            choice, = reply["choices"]
            reply = json.loads(choice["message"]["content"], object_pairs_hook=_unique_keys)
        if not isinstance(reply, dict) or len(reply) != 1:
            raise ValueError("expected exactly one judge target")
        for profile in ctx.candidates:
            if reply.get("profile") == profile.id or (
                type(reply.get("tier")) is int and reply["tier"] == profile.tier
            ):
                return DecisionResult(
                    chosen_profile=profile.id, confidence=1.0, reason="judge selected profile",
                    decision_path="slow_judge", signals=ctx.signals,
                )
        raise ValueError("judge target is outside the candidate pool")
