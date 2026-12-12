"""Extract bounded routing signals from an OpenAI-compatible agent transcript."""

import hashlib
import json
import re
from collections.abc import Iterable
from itertools import chain
from typing import Any

from ..schemas import RoutingContext


SAMPLE_LIMIT = 4096
FAILURE = re.compile(
    r"traceback \(most recent call last\)|\bassertionerror\b|\b(?:[a-z_][a-z_0-9]*)?(?:error|exception):|"
    r"\b(?:(?P<before>[0-9]+|zero|no)[ \t]+)?tests?[ \t]+(?:failed|failures?)\b"
    r"(?:[ \t]*[:=][ \t]*(?P<after>[0-9]+)\b)?|"
    r"\b[1-9][0-9]* failed\b|(?:^|\n)failed [^\n]+::|\b(?:exit(?:ed with)?[ _](?:code|status)|return[ _]?code)[\"']?[: =]+-?[1-9]\d*\b"
)
COMPLEXITY = re.compile(
    r"\b(?:analy[sz]e|architect(?:ure)?|debug|design|diagnose|implement|investigate|refactor|trade-?offs?)\b"
)
COMMAND = re.compile(r"^(?:command:\s*|cmd:\s*|\$ )([^\r\n]+)", re.IGNORECASE | re.MULTILINE)
MINI_RETURNCODE = re.compile(r"\s*(?:<exception>.*?</exception>\s*)?<returncode>\s*(-?[0-9]+)\s*</returncode>", re.S)


def mini_observation_failed(content: Any) -> bool | None:
    """识别 mini-SWE-agent 文本观察的返回码，普通用户消息返回空值。"""
    if not isinstance(content, str):
        return None
    match = MINI_RETURNCODE.match(content, 0, SAMPLE_LIMIT)
    return bool(match[1].lstrip("-0")) if match else None


def _clip(text: str, size: int) -> str:
    if len(text) <= size:
        return text
    # Agent logs often put the failing assertion or test summary at the end.
    tail = size - size // 2 - 1
    return text[: size // 2] + "\n" + text[len(text) - tail:]


def _edge(parts: list, budget: int, *, tail: bool) -> str:
    pieces = []
    for part in reversed(parts) if tail else parts:
        if not isinstance(part, dict) or not isinstance(text := part.get("text"), str):
            continue
        piece = text[max(0, len(text) - budget):] if tail else text[:budget]
        pieces.append(piece)
        budget -= len(piece) + 1  # include the separator between parts
        if budget < 0:
            break
    return "\n".join(reversed(pieces) if tail else pieces)


def sampled_text(content: Any, limit: int = SAMPLE_LIMIT) -> str:
    if limit <= 0:
        return ""
    if isinstance(content, str):
        return content[:limit] if limit < 3 else _clip(content, limit)
    if not isinstance(content, list):
        return ""
    head = _edge(content, limit + 1, tail=False)
    if limit < 3 or len(head) <= limit:
        return head[:limit]
    half = limit // 2
    return head[:half] + "\n" + _edge(content, limit - half - 1, tail=True)


def has_failure(text: str) -> bool:
    """Recognize a failure in an already lowercased text sample."""
    if not any(word in text for word in ("fail", "error", "exception", "traceback", "exit", "return")):
        return False
    for marker in FAILURE.finditer(text):
        count = marker["before"] or marker["after"]
        if count is None or (count not in {"no", "zero"} and count.strip("0")):
            return True
    return False


def _json_chars(value: Any) -> tuple[int, bool]:
    """Estimate nested JSON size without serializing; cap work on large tool schemas."""
    end = object()
    levels = [iter((value,))]
    chars = 0
    for _ in range(1024):
        item = next(levels[-1], end)
        if item is end:
            levels.pop()
            if not levels:
                return chars, True
        elif isinstance(item, (dict, list)):
            chars += 2 + len(item)  # approximate punctuation
            levels.append(chain.from_iterable(item.items()) if isinstance(item, dict) else iter(item))
        else:
            chars += len(item) + 2 if isinstance(item, str) else 4
    return chars, False


def estimate_prompt_tokens(messages: list[dict], tools: Any) -> int:
    # Plain text and tool arguments dominate agent traces; len(str) doesn't scan the text.
    chars = _json_chars(tools)[0] if tools else 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            chars += sum(len(part["text"]) for part in content
                         if isinstance(part, dict) and isinstance(part.get("text"), str))
        for fn in _functions(message):
            if isinstance(fn.get("arguments"), str):
                chars += len(fn["arguments"])
    return 4 * len(messages) + (chars + 3) // 4


def _functions(message: dict, call_id: str | None = None):
    calls = message.get("tool_calls")
    if isinstance(calls, list):
        for call in calls:
            if isinstance(call, dict) and (call_id is None or call_id == call.get("id")):
                if isinstance(fn := call.get("function"), dict):
                    yield fn
                elif isinstance(custom := call.get("custom"), dict):
                    yield {"name": custom.get("name"), "arguments": custom.get("input")}


def _digest(*parts: str) -> str:
    digest = hashlib.blake2s(digest_size=16)
    for part in parts:
        data = part.encode("utf-8", "surrogatepass")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def _call_keys(messages: Iterable[dict], call_id: str | None = None) -> set[str]:
    keys = set()
    for fn in chain.from_iterable(_functions(msg, call_id) for msg in messages):
        name, args = fn.get("name"), fn.get("arguments")
        if not isinstance(name, str) or not name or len(name) > SAMPLE_LIMIT:
            continue
        if isinstance(args, str):
            if len(args) > 65536:
                continue  # Avoid guessing identity from fragments of an oversized call.
            if len(args) <= SAMPLE_LIMIT:
                try:
                    args = json.loads(args)
                except (ValueError, RecursionError):
                    pass  # Some command tools supply plain text.
        else:
            chars, complete = _json_chars(args)
            if not complete or chars > 65536:
                continue
        try:
            arg_text = args if isinstance(args, str) else json.dumps(args, sort_keys=True, separators=(",", ":"))
        except (ValueError, RecursionError):
            continue
        keys.add("c" + _digest(name, arg_text))
        if len(keys) == 8:  # Bound the stored signature for parallel call batches.
            break
    return keys


def _command(message: dict, text: str) -> str | None:
    command = message.get("command") or message.get("cmd")
    if isinstance(command, str) and command:
        return command
    match = COMMAND.search(text)
    return match[1] if match else None


def _call_batch(messages: list[dict], end: int) -> range:
    """Find the current assistant turn, including separate native Responses call items."""
    lower = max(0, end - 15)
    i = end
    while i >= lower and messages[i]["role"] in ("tool", "item"):
        i -= 1
    stop = i + 1
    while i >= lower and messages[i]["role"] in ("assistant", "item"):
        i -= 1
    return range(i + 1, stop)


def _action(ctx: RoutingContext, latest: int, text: str, failure: bool, results: range) -> tuple[str | None, bool]:
    messages = ctx.request.messages
    active = messages[-1]
    batch = range(0)
    command = None
    keys = set()
    if active["role"] == "assistant" and active.get("tool_calls"):
        batch = _call_batch(messages, len(messages) - 1)
        keys = _call_keys(messages[i] for i in batch)
    elif latest >= 0 and messages[latest]["role"] == "tool":
        result = messages[latest]
        command = _command(result, text)
        if command:
            keys.add("s" + _digest(command))
        if failure and text:
            keys.add("e" + _digest(text))
        batch = _call_batch(messages, results.start - 1)
        owners = [messages[i] for i in batch if isinstance(messages[i].get("tool_calls"), list)]
        call_id = result.get("tool_call_id")
        if call_id is not None or (len(owners) == 1 and len(owners[0]["tool_calls"]) == 1):
            keys.update(_call_keys(owners, call_id))
    if not keys:
        return None, False
    signature = " ".join(sorted(keys))
    if any(keys.intersection(old.split()) for old in ctx.state.recent_tool_signatures):
        return signature, True
    # A full transcript can show a loop even on the first request to the gateway.
    for i in range(len(messages) - 1, max(-1, len(messages) - 17), -1):
        message = messages[i]
        if message["role"] == "user":
            break
        if i in batch or i in results:
            continue
        if message["role"] == "assistant" and keys.intersection(_call_keys([message])):
            return signature, True
        if message["role"] == "tool" and (failure or command):
            old_output = sampled_text(message.get("content"))
            if (failure and text == old_output) or (command and command == _command(message, old_output)):
                return signature, True
    return signature, False


def _count(value: str | None, default: int) -> int:
    if value and len(value) <= 10 and value.isascii() and value.isdigit():
        return int(value)
    return default


def _sample_batch(messages: list[dict], end: int, lower: int = 0) -> tuple[range, int, str, bool]:
    """Use a failing sibling's sample when a parallel action has mixed results."""
    if end < 0:
        return range(0), end, "", False
    start = end
    if messages[end]["role"] == "tool":
        while start > lower and messages[start - 1]["role"] == "tool":
            start -= 1
    batch = range(start, end + 1)
    for index in batch:
        message = messages[index]
        content = message.get("content")
        raw = sampled_text(content)
        if has_failure(raw.lower()):
            return batch, index, raw, True
        if message["role"] == "user" and mini_observation_failed(content) and any(
            messages[i]["role"] == "user" for i in range(index)
        ):
            return batch, index, raw, True
    return batch, end, raw, False


class HarnessSignals:
    def extract(self, ctx: RoutingContext) -> None:
        if ctx.state.progress is not None:
            # For observability only. Do not modify legacy failure, loop or complexity signals.
            ctx.signals["progress"] = ctx.state.progress.model_dump()
        messages = ctx.request.messages
        latest = next((i for i in range(len(messages) - 1, -1, -1)
                       if messages[i]["role"] in ("user", "tool")), -1)
        results, selected, raw, failure = _sample_batch(messages, latest)
        message = messages[selected] if selected >= 0 else {}
        text = raw.lower()
        streak = ctx.state.consecutive_errors + 1 if failure else 0
        # A cold session can start mid-loop. Count failed actions, once per batch.
        if streak and ctx.state.prev_profile_id is None and message.get("role") == "tool":
            lower = max(0, latest - 16)
            prior = results.start - 1
            while prior >= lower and messages[prior]["role"] != "user":
                if messages[prior]["role"] == "tool":
                    earlier, _, _, failed = _sample_batch(messages, prior, lower)
                    if not failed:
                        break
                    streak += 1
                    prior = earlier.start
                prior -= 1
        streak = _count(ctx.headers.get("x-tool-error-count"), streak)
        signature, loop = _action(ctx, selected, raw, streak > 0, results)
        extras = ctx.request.model_extra or {}
        if extras.get("tools") is not None or extras.get("tool_choice") is not None:
            capable = tuple(p for p in ctx.candidates if p.supports_tools)
            ctx.candidates = capable or ctx.candidates
        ctx.signals.update(
            latest_role=message.get("role"), sampled_chars=len(text), failure=streak > 0,
            complexity_hint=bool(COMPLEXITY.search(text)), consecutive_errors=streak,
            tool_signature=signature, tool_loop=loop,
            estimated_prompt_tokens=estimate_prompt_tokens(messages, extras.get("tools")),
            step_index=_count(ctx.headers.get("x-agent-step"), ctx.state.step_index + 1),
        )
