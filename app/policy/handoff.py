"""Copy-on-write masking and recovery handoff for canonical message histories."""

import re
from dataclasses import dataclass
from typing import Protocol

from ..config import ContextEngineeringConfig
from ..plugins.harness_signals import has_failure, mini_observation_failed, sampled_text


_TEXT_TYPES = ("text", "input_text", "output_text")
_MASK = "[Masked tool output from earlier step: {} chars omitted]"
_MASKED = re.compile(r"\[Masked tool output from earlier step: [0-9]+ chars omitted\]")
_COMMENTARY = "[Prior weak-model commentary omitted for clean handoff]"
_GUESS = re.compile(r"\b(?:maybe|perhaps|probably|my guess|I (?:guess|think|suspect|assume)|it might be)\b", re.I)
_COMMAND_FENCE = re.compile(r"(^```(?:mswea_bash_command|bash|sh)[ \t]*\r?\n.*?(?:^```[ \t]*\r?$|\Z))", re.M | re.S)


def _masked_user_text(text: str, threshold: int) -> str | None:
    """保留历史观察两端，输出长度控制在遮蔽阈值内以便重复处理。"""
    if len(text) <= max(3, threshold):
        return None
    marker = "\n[Masked user observation]\n"
    if threshold < len(marker) + 2:
        marker = "…"
    edge = max(1, min(160, (threshold - len(marker)) // 2))
    return text[:edge] + marker + text[-edge:]


class HandoffStrategy(Protocol):
    def replacement(self, texts: list[str], max_chars: int) -> str | None:
        """Return replacement prose, or None to retain the assistant's original text."""
        ...


class _RuleBasedHandoff:
    def replacement(self, texts: list[str], max_chars: int) -> str | None:
        if sum(map(len, texts)) > max_chars or any(_GUESS.search(text) for text in texts):
            return _COMMENTARY
        return None


DEFAULT_HANDOFF = _RuleBasedHandoff()


def _handoff_text(text: str, strategy: HandoffStrategy, max_chars: int) -> str | None:
    parts = _COMMAND_FENCE.split(text)
    if len(parts) == 1:
        return strategy.replacement([text], max_chars)
    # 按原样保留实际执行的命令及围栏，只清理命令前后的推测。
    for i in range(0, len(parts), 2):
        prose = parts[i].strip()
        if prose and _GUESS.search(prose):
            replacement = strategy.replacement([prose], max_chars)
            if replacement is not None:
                parts[i] = parts[i].replace(prose, replacement, 1)
    return "".join(parts)


@dataclass(slots=True)
class ProcessedContext:
    messages: list[dict]
    masking_triggered: bool = False
    handoff_triggered: bool = False
    masked_until_index: int = 0


def _text_part(part: object) -> bool:
    # Cited text and its offsets stay together when adjacent prose is rewritten.
    return (isinstance(part, dict) and part.get("type") in _TEXT_TYPES
            and isinstance(part.get("text"), str) and not part.get("annotations"))


def _recovery_start(messages: list[dict], first_user: int) -> int:
    """向前遍历当前失败序列，遇到已成功的动作或用户任务即停止。"""
    start = index = len(messages)
    while index > first_user + 1:
        index -= 1
        role = messages[index]["role"]
        if role == "user":
            content = messages[index].get("content")
            observation_failed = mini_observation_failed(content)
            if observation_failed is None:
                break
            if start < len(messages) and not (observation_failed or has_failure(sampled_text(content).lower())):
                break
            start = index
        elif role == "assistant":
            start = index
        elif role == "tool":
            end = index + 1
            while index and messages[index - 1]["role"] == "tool":
                index -= 1
            # Parallel tool outputs belong to one assistant action. The caller's
            # current error/loop signal can identify the latest batch by itself.
            if start < len(messages) and not any(
                has_failure(sampled_text(messages[i].get("content")).lower()) for i in range(index, end)
            ):
                break
            start = index
    return start


def process_context(
    messages: list[dict], config: ContextEngineeringConfig, *, upgrade: bool, failed: bool,
    ablations: frozenset[str] = frozenset(), strategy: HandoffStrategy = DEFAULT_HANDOFF,
    masked_until_index: int = 0, cache_group_changed: bool = False,
) -> ProcessedContext:
    result = ProcessedContext(messages, masked_until_index=masked_until_index)
    handoff = upgrade and failed and config.handoff.enabled and "no_handoff" not in ablations
    # The incoming model receives all objective evidence during a recovery handoff.
    masking = not handoff and config.masking.enabled and "no_masking" not in ablations
    if not masking and not handoff:
        return result
    first_user = next((i for i, message in enumerate(messages) if message["role"] == "user"), -1)
    start = _recovery_start(messages, first_user) if handoff else len(messages)
    recent_observations = 0
    threshold = config.masking.min_chars_to_mask
    edits: list[tuple[int, str]] = []
    pending_count = pending_chars = 0
    for index in range(len(messages) - 1, first_user, -1):
        message = messages[index]
        role, content = message["role"], message.get("content")
        user_observation = role == "user" and isinstance(content, str)
        if role == "tool" or user_observation:
            recent_observations += 1
            if not masking or recent_observations <= config.masking.keep_recent_tool_outputs:
                continue
        elif role != "assistant" or index < start:
            continue

        if isinstance(content, str):
            texts = [content]
        elif isinstance(content, list):
            texts = [part["text"] for part in content if _text_part(part)]
        else:
            continue
        if not texts:
            continue
        if role == "tool":
            size = sum(map(len, texts))
            if size <= threshold or (_MASKED.fullmatch(texts[0]) and not any(texts[1:])):
                continue
            replacement = _MASK.format(size)
        elif user_observation:
            replacement = _masked_user_text(content, threshold)
        elif isinstance(content, str):
            replacement = _handoff_text(content, strategy, config.handoff.max_assistant_chars)
        else:
            replacement = strategy.replacement(texts, config.handoff.max_assistant_chars)
        if replacement is None or (texts[0] == replacement and not any(texts[1:])):
            continue
        edits.append((index, replacement))
        if masking and index + 1 > masked_until_index:
            pending_count += 1
            pending_chars += sum(map(len, texts))

    if masking and pending_count and (
        pending_count >= config.masking.mask_batch_stride
        or pending_chars >= config.masking.mask_high_water_chars
        or (cache_group_changed and config.masking.mask_on_cache_switch)
    ):
        # 逆序扫描，第一个候选是最近保留窗口以外的最后一处可遮蔽观察。
        result.masked_until_index = edits[0][0] + 1

    for index, replacement in edits:
        if masking and index + 1 > result.masked_until_index:
            continue
        message = messages[index]
        content = message["content"]
        new_content = replacement
        if isinstance(content, list):
            new_content = []
            for part in content:
                if _text_part(part):
                    part = {**part, "text": replacement}
                    replacement = ""  # 只放一个占位符，保留每个分片的类型、标识和顺序。
                new_content.append(part)
        if result.messages is messages:
            result.messages = messages.copy()
        result.messages[index] = {**message, "content": new_content}
        if masking:
            result.masking_triggered = True
        else:
            result.handoff_triggered = True
    return result
