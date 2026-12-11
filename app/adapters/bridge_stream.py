"""逐事件转换 Responses 流，在 Chat 客户端收到输出后沿用网关的审计生命周期。"""

import json
from collections.abc import AsyncIterator, Iterator
from time import time
from uuid import uuid4

import httpx

from .bridge import chat_finish, chat_usage


def _frame(data: dict) -> bytes:
    return b"data: " + json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n\n"


def _fragments(value: str) -> Iterator[str]:
    # 限制转发帧大小，让大段文本和函数参数也能进入有界的 Chat 首词计时器。
    for offset in range(0, len(value), 8192):
        yield value[offset:offset + 8192]


async def _events(upstream: httpx.Response) -> AsyncIterator[tuple[str, dict]]:
    fields = []
    kind = ""
    async for line in upstream.aiter_lines():
        if line:
            field, _, value = line.partition(":")
            if field == "event":
                kind = value.removeprefix(" ")
            elif field == "data":
                fields.append(value.removeprefix(" "))
            continue
        if fields:
            data = "\n".join(fields)
            if data != "[DONE]":
                event = json.loads(data)
                if not isinstance(event, dict):
                    raise ValueError("上游事件格式无效。")
                yield event.get("type", kind), event
        fields.clear()
        kind = ""


class ChatStreamBridge:
    def __init__(self, model: str, include_usage: bool) -> None:
        self.meta = {"id": "chatcmpl-" + uuid4().hex, "object": "chat.completion.chunk",
                     "model": model, "created": int(time())}
        self.include_usage = include_usage
        self.started = False
        self.incomplete = False
        self.premature_eof = False
        self.usage = None
        self.call_indices: dict[int, int] = {}
        self.item_indices: dict[str, int] = {}
        self.sent: dict[tuple, int] = {}

    def _chunk(self, delta: dict, finish: str | None = None) -> bytes:
        chunk = {**self.meta, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        if self.include_usage:
            chunk["usage"] = None
        return _frame(chunk)

    def _fragment(self, key: tuple, value: str, *, whole: bool) -> str:
        # 完成事件重发完整文本。仅记录已送出的长度，避免重复生成或保存整段结果。
        previous = self.sent.get(key, 0)
        fragment = value[previous:] if whole else value
        self.sent[key] = previous + len(fragment)
        return fragment

    def _text(self, index: int, part: int, field: str, value: str, *, whole: bool) -> Iterator[bytes]:
        fragment = self._fragment((index, part, field), value, whole=whole)
        for piece in _fragments(fragment):
            yield self._chunk({field: piece})

    def _arguments(self, index: int, value: str, *, whole: bool) -> Iterator[bytes]:
        if index not in self.call_indices:
            return
        fragment = self._fragment((index, "arguments"), value, whole=whole)
        for piece in _fragments(fragment):
            yield self._chunk({"tool_calls": [{"index": self.call_indices[index],
                                              "function": {"arguments": piece}}]})

    def _item(self, index: int, item: dict) -> Iterator[bytes]:
        if item.get("id"):
            self.item_indices[item["id"]] = index
        if item.get("type") == "function_call":
            if index not in self.call_indices:
                call_index = len(self.call_indices)
                self.call_indices[index] = call_index
                yield self._chunk({"tool_calls": [{"index": call_index, "id": item["call_id"], "type": "function",
                                                  "function": {"name": item["name"], "arguments": ""}}]})
            yield from self._arguments(index, item.get("arguments", ""), whole=True)
        elif item.get("type") == "message":
            for part, content in enumerate(item.get("content", [])):
                if content.get("type") == "output_text":
                    yield from self._text(index, part, "content", content["text"], whole=True)
                elif content.get("type") == "refusal":
                    yield from self._text(index, part, "refusal", content["refusal"], whole=True)

    async def chunks(self, upstream: httpx.Response) -> AsyncIterator[bytes]:
        try:
            async for kind, event in _events(upstream):
                response = event.get("response") or {}
                if kind in ("response.failed", "error") or event.get("error") is not None:
                    error = response.get("error") or event.get("error") or {
                        "type": event.get("code") or "upstream_error",
                        "message": event.get("message") or "上游 Responses 请求失败。",
                    }
                    yield _frame({"error": error})
                    return
                if not self.started:
                    for source, dest in (("id", "id"), ("model", "model"), ("created_at", "created")):
                        if response.get(source) is not None:
                            self.meta[dest] = response[source]
                    self.started = True
                    yield self._chunk({"role": "assistant", "content": ""})
                index = event.get("output_index", self.item_indices.get(event.get("item_id"), 0))
                part = event.get("content_index", 0)
                if kind in ("response.output_text.delta", "response.refusal.delta"):
                    field = "content" if kind == "response.output_text.delta" else "refusal"
                    for chunk in self._text(index, part, field, event["delta"], whole=False):
                        yield chunk
                elif kind in ("response.output_text.done", "response.refusal.done"):
                    field = "content" if kind == "response.output_text.done" else "refusal"
                    value = event["text"] if field == "content" else event["refusal"]
                    for chunk in self._text(index, part, field, value, whole=True):
                        yield chunk
                elif kind in ("response.output_item.added", "response.output_item.done"):
                    for chunk in self._item(index, event["item"]):
                        yield chunk
                elif kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
                    whole = kind.endswith(".done")
                    for chunk in self._arguments(index, event["arguments" if whole else "delta"], whole=whole):
                        yield chunk
                elif kind in ("response.completed", "response.incomplete"):
                    for index, item in enumerate(response.get("output", [])):
                        for chunk in self._item(index, item):
                            yield chunk
                    self.incomplete = kind == "response.incomplete"
                    if self.incomplete:
                        response = {**response, "status": "incomplete"}
                    self.usage = response.get("usage")
                    yield self._chunk({}, chat_finish(response, bool(self.call_indices)))
                    usage = chat_usage(self.usage)
                    if usage is not None and self.include_usage:
                        yield _frame({**self.meta, "choices": [], "usage": usage})
                    yield b"data: [DONE]\n\n"
                    return
            self.premature_eof = True
            yield _frame({"error": {"type": "upstream_error", "message": "上游 Responses 流在完成事件前结束。"}})
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            yield _frame({"error": {"type": "upstream_error", "message": "上游 Responses 流格式无效。"}})
