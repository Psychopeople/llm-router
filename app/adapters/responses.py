"""Project native Responses items into routing messages and apply content-only edits."""

import hashlib
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..plugins.heuristic import session_id_for
from ..schemas import CanonicalRequest
from ..state import SessionStore


def _prefix_part(part: Any) -> Any:
    if isinstance(part, dict):
        if part.get("type") == "input_text":
            return {**part, "type": "text"}
        if part.get("type") == "input_image" and isinstance(part.get("image_url"), str):
            image = {"url": part["image_url"]}
            if part.get("detail") is not None:
                image["detail"] = part["detail"]
            return {"type": "image_url", "image_url": image}
    return part


def _shell_diagnostics(output: list) -> list[dict]:
    # These are signal-only parts, not editable input_text. Preserve structured outputs on the wire.
    parts = []
    failure = None
    for chunk in output:
        if not isinstance(chunk, dict):
            continue
        parts.extend({"text": chunk[k]} for k in ("stdout", "stderr") if isinstance(chunk.get(k), str))
        outcome = chunk.get("outcome")
        if isinstance(outcome, dict) and failure is None:
            code = outcome.get("exit_code")
            if outcome.get("type") == "exit" and type(code) is int and code:
                failure = f"exit code {code}"
            elif outcome.get("type") == "timeout":
                failure = "TimeoutError: shell timed out"
    if failure:
        parts.insert(0, {"text": failure})  # Visible even when lengthy stdout exhausts the sample.
    return parts


def _routing_message(item: dict) -> dict:
    if "role" in item:
        if item["role"] in ("system", "developer", "user") and isinstance(item.get("content"), list):
            return {**item, "content": [_prefix_part(part) for part in item["content"]]}
        return item
    kind = item.get("type")
    call_id = item.get("call_id")
    if kind in ("function_call", "custom_tool_call", "shell_call", "local_shell_call"):
        fn = {"name": item.get("name"), "arguments": item.get("arguments", item.get("input"))}
        if kind in ("shell_call", "local_shell_call"):
            fn = {"name": kind, "arguments": item.get("action")}
            if kind == "local_shell_call":
                call_id = item.get("id", call_id)  # Local shell outputs refer to the item's id.
        return {"role": "assistant", "tool_calls": [
            {"type": "function", "id": call_id, "function": fn},
        ]}
    if kind in ("function_call_output", "custom_tool_call_output"):
        return {"role": "tool", "name": item.get("name"),
                "tool_call_id": call_id, "content": item.get("output")}
    if kind in ("shell_call_output", "local_shell_call_output"):
        output = item.get("output")
        parts = _shell_diagnostics(output) if isinstance(output, list) else [{"text": output}]
        return {"role": "tool", "tool_call_id": call_id or item.get("id"), "content": parts}
    # Opaque native items (e.g. reasoning or item references) keep their wire position.
    return {"role": "item"}


class ResponsesRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str = "auto-router"
    instructions: str | None = None
    input: str | list[dict[str, Any]]
    previous_response_id: str | None = Field(default=None, min_length=1)
    stream: bool = Field(default=False, strict=True)

    def routing_session(self, canonical: CanonicalRequest, explicit: str | None,
                        sessions: SessionStore, *, group: str | None = None) -> tuple[str, str | None]:
        base_url = None
        if self.previous_response_id is not None:
            origin = sessions.response_origin(self.previous_response_id)
            if origin is not None:
                original_session, base_url = origin
                if explicit is None:
                    explicit = original_session
            elif explicit is None:
                parent = self.previous_response_id.encode("utf-8", "surrogatepass")
                explicit = hashlib.sha256(b"previous_response_id\0" + parent).hexdigest()[:32]
        return session_id_for(canonical, explicit, group=group), base_url

    def canonical(self) -> CanonicalRequest:
        messages = []
        if self.instructions is not None:
            messages.append({"role": "system", "content": self.instructions})
        if isinstance(self.input, str):
            messages.append({"role": "user", "content": self.input})
        else:
            messages.extend(_routing_message(item) for item in self.input)
        extras = self.model_extra or {}
        tools = {key: extras[key] for key in ("tools", "tool_choice") if key in extras}
        return CanonicalRequest(model=self.model, stream=self.stream,
                                messages=messages or [{"role": "item"}], **tools)

    def payload(self, canonical: CanonicalRequest, processed: list[dict]) -> dict:
        native = self.model_dump(exclude={"input"}, exclude_unset=True)
        items = self.input
        if isinstance(items, list) and processed is not canonical.messages:
            # The projection is one-to-one after the optional instructions prefix.
            items = items.copy()
            offset = int(self.instructions is not None)
            for i, item in enumerate(self.input):
                new = processed[i + offset]
                if new is canonical.messages[i + offset]:
                    continue
                if item.get("type") in ("function_call_output", "custom_tool_call_output"):
                    items[i] = {**item, "output": new["content"]}
                elif "role" in item:
                    items[i] = {**item, "content": new["content"]}
        return {**native, "input": items}
