"""Bounded observation of OpenAI Chat Completions and Responses SSE frames."""

import json
import re

from ..schemas import ModelProfile
from ..telemetry import AuditRecord


def json_object(data: bytes | bytearray) -> dict:
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _append_bounded(buffer: bytearray | None, chunk: bytes | bytearray,
                    start: int, end: int, limit: int) -> bytearray | None:
    if buffer is not None and len(buffer) + end - start <= limit:
        buffer.extend(memoryview(chunk)[start:end])
        return buffer
    return None


class _LargeResponseEvent:
    """Observe the envelope type, token presence and usage without retaining generated output."""

    punctuation = re.compile(rb'\\[\s\S]?|["{}\[\],:]')

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.depth = 0
        self.quoted = self.escaped = self.in_response = False
        self.name: str | None = None
        self.string: bytearray | None = None
        self.usage: bytearray | None = None
        self.event: dict = {}

    def feed(self, chunk: bytes | bytearray, start: int, end: int) -> None:
        if start >= end:
            return
        string_start = usage_start = start
        start += self.escaped  # A backslash at the end of the previous chunk escapes one byte.
        self.escaped = False
        for match in self.punctuation.finditer(chunk, start, end):
            token = match[0]
            index = match.start()
            if self.quoted:
                if token != b'"':
                    self.escaped = token == b'\\'
                    continue
                self.quoted = False
                raw = _append_bounded(self.string, chunk, string_start, index + 1, 256)
                value = None
                if raw is not None:
                    try:
                        value = json.loads(raw)
                    except ValueError:
                        pass
                if self.depth == 1 and self.name == "type":
                    self.event["type"] = value
                elif self.depth == 1 and self.name == "delta":
                    self.event["delta"] = raw is None or bool(value)
                elif self.in_response and self.depth == 2 and self.name == "id":
                    self.event.setdefault("response", {})["id"] = value
                self.name, self.string = value, None
            elif token == b'"':
                self.quoted = True
                string_start = index
                if self.depth <= 2:
                    self.string = bytearray()
            elif token in (b"{", b"["):
                if self.depth == 1:
                    self.in_response = self.name == "response" and token == b"{"
                if self.depth == 2 and self.in_response and self.name == "usage" and token == b"{":
                    self.usage, usage_start = bytearray(), index
                self.depth += 1
                self.name = None
            elif token in (b"}", b"]"):
                if self.depth == 3 and self.usage is not None:
                    raw = _append_bounded(self.usage, chunk, usage_start, index + 1, self.limit)
                    self.event.setdefault("response", {})["usage"] = json_object(raw) if raw is not None else {}
                    self.usage = None
                self.depth -= 1
                self.name = None
            elif token == b",":
                self.name = None
        self.string = _append_bounded(self.string, chunk, string_start, end, 256)
        self.usage = _append_bounded(self.usage, chunk, usage_start, end, self.limit)


class SSEObserver:
    """Read SSE lines across arbitrary transport chunks with bounded buffers."""

    limit = 64 * 1024
    newline = re.compile(rb"\r\n?|\n")

    def __init__(self, audit: AuditRecord, profile: ModelProfile, choices: int, responses: bool) -> None:
        self.audit = audit
        self.profile = profile
        self.line = bytearray()
        self.data = bytearray()
        self.skip_event = False
        self.large: _LargeResponseEvent | None = None
        self.trailing_cr = False
        self.done = False
        self.event_type = ""
        self.error_seen = False
        self.incomplete = False
        self.responses = responses
        self.response_id: str | None = None
        # Track unique finished choices without letting an arbitrary n grow memory unboundedly.
        self.finished = bytearray(choices if 0 < choices <= self.limit else 0)

    def feed(self, chunk: bytes, received: float) -> None:
        if not chunk:
            return
        start = int(self.trailing_cr and chunk.startswith(b"\n"))
        self.trailing_cr = chunk.endswith(b"\r")
        for delimiter in self.newline.finditer(chunk, start):
            self._extend_line(chunk, start, delimiter.start())
            line = self.line
            if not line:
                if self.data or self.skip_event:
                    self._observe_event(received)
                self.data.clear()
                self.skip_event = False
                self.large = None
                self.event_type = ""
            elif line.startswith(b"event:"):
                self.event_type = line[6:134].strip().decode("ascii", errors="replace")
            elif line.startswith(b"data:"):
                if self.large is not None:
                    self.large.feed(b"\n", 0, 1)
                if self.skip_event or len(line) + len(self.data) > self.limit:
                    self.skip_event = True
                else:
                    self.data.extend(line[6:] if line.startswith(b"data: ") else line[5:])
                    self.data.append(10)
            self.line.clear()
            start = delimiter.end()
        self._extend_line(chunk, start, len(chunk))

    def _extend_line(self, chunk: bytes, start: int, end: int) -> None:
        # Keep one extra byte to recognize an oversized line across chunk boundaries.
        previous = len(self.line)
        buffered = min(end, start + self.limit + 1 - previous)
        self.line.extend(chunk[start:buffered])
        if self.responses and self.line.startswith(b"data:"):
            if self.large is not None:
                self.large.feed(chunk, start + max(0, 5 - previous), end)
            elif len(self.data) + len(self.line) > self.limit:
                self.large = _LargeResponseEvent(self.limit)
                self.large.feed(self.data, 0, len(self.data))
                self.large.feed(self.line, 5, len(self.line))
                self.large.feed(chunk, buffered, end)

    def _observe_event(self, received: float) -> None:
        if self.event_type == "error":
            self.error_seen = True
        if not self.skip_event and self.data == b"[DONE]\n":
            if not self.responses:
                self.done = True
            return
        if self.large is not None:
            event = self.large.event
        else:
            event = {} if self.skip_event else json_object(self.data)
        if event.get("error") is not None or event.get("type") == "error":
            self.error_seen = True
        if self.responses:
            kind = event.get("type", self.event_type)
            if kind == "response.completed":
                self.done = True
            elif kind == "response.failed":
                self.error_seen = True
            elif kind == "response.incomplete":
                self.incomplete = True
            response = event.get("response")
            if isinstance(response, dict):
                identifier = response.get("id")
                if kind in ("response.created", "response.completed") and isinstance(identifier, str) and identifier:
                    self.response_id = identifier
                self.audit.capture_usage(response.get("usage"), self.profile, responses=True)
            if (self.audit.ttft_ms is None and isinstance(kind, str) and kind.startswith("response.")
                    and kind.endswith(".delta") and event.get("delta")):
                self.audit.ttft_ms = (received - self.audit.started) * 1000
            return
        self.audit.capture_usage(event.get("usage"), self.profile)
        choices = event.get("choices")
        if not isinstance(choices, list):
            return
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            index = choice.get("index", 0 if len(self.finished) == 1 else None)
            if type(index) is int and 0 <= index < len(self.finished) and choice.get("finish_reason"):
                self.finished[index] = 1
            delta = choice.get("delta")
            if self.audit.ttft_ms is None and isinstance(delta, dict):
                if any(delta.get(k) for k in (
                    "content", "tool_calls", "function_call", "refusal", "reasoning_content",
                )):
                    self.audit.ttft_ms = (received - self.audit.started) * 1000
