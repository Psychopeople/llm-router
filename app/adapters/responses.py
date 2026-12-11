"""Project native Responses items into routing messages and apply content-only edits."""

import hashlib
import json
from dataclasses import replace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..plugins.heuristic import session_id_for
from ..schemas import CanonicalRequest, ModelProfile
from ..state import SessionState, SessionStore


def _history_digest(items: list[dict], previous: SessionState, instructions: str | None) -> tuple[bytes, bool]:
    """对原始项逐条加上边界求摘要，验证已提交历史确实是本轮前缀，无需保留用户内容。"""
    digest = hashlib.sha256(json.dumps(instructions).encode("ascii"))
    matches = False
    for index, item in enumerate(items, 1):
        encoded = json.dumps(item, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
        if index == previous.effort_history_length:
            matches = digest.digest() == previous.effort_history_digest
    return digest.digest(), matches


def decorate_responses(
    payload: dict, profile: ModelProfile, previous: SessionState, session_id: str, *, history: str | list[dict],
) -> tuple[dict, SessionState, str | None]:
    """准备原生请求、待提交的会话快照和实际目标档位；历史索引以未经遮蔽的原生项为准。"""
    payload = {**payload, "truncation": "disabled"}
    payload.setdefault("prompt_cache_key", session_id)
    options = profile.extra_body
    reasoning = payload.get("reasoning", options.get("reasoning", {}))
    default_effort = options.get("reasoning_effort", payload.get("reasoning_effort"))
    target = reasoning.get("effort", default_effort) if isinstance(reasoning, dict) else None
    target = target if isinstance(target, str) else None
    # 父响应和会话引用的索引属于上游，当前 input 只是增量；调用方手写的更新同样应原样透传。
    items = [{"role": "user", "content": history}] if isinstance(history, str) else history
    manual = False
    for item in items:
        if item.get("type") == "configuration_update":
            manual = True
            setting = item.get("reasoning")
            if isinstance(setting, dict) and isinstance(setting.get("effort"), str):
                target = setting["effort"]
    if (not profile.use_configuration_update or target is None or not items or manual
            or payload.get("previous_response_id") or payload.get("conversation")):
        return payload, previous.without_effort_history(), target

    origin = (profile.base_url, profile.api_key_env, profile.upstream_model)
    digest, extends = _history_digest(items, previous, payload.get("instructions"))
    # 显式顶层档位由调用方控制。若它与既有基准不符，本次历史从这个新基准开始。
    explicit = "reasoning" in payload and "effort" in reasoning
    replay = (extends and origin == previous.effort_origin
              and (not explicit or target == previous.baseline_effort))
    baseline = previous.baseline_effort if replay else target
    transitions = previous.effort_transitions if replay else {}
    if replay and target != previous.active_effort:
        index = len(items) - 1
        # 同一份历史可能被重复提交。覆盖该索引原有的更新，并消去回到前档的空跃迁。
        transitions = transitions.copy()
        transitions.pop(index, None)
        preceding = next(reversed(transitions.values()), baseline)
        if target != preceding:
            transitions[index] = target
    payload["reasoning"] = {**reasoning, "effort": baseline}
    if transitions:
        native_items = payload["input"]
        if isinstance(native_items, str):
            native_items = [{"role": "user", "content": native_items}]
        rebuilt = []
        for index, item in enumerate(native_items):
            if index in transitions:
                rebuilt.append({"type": "configuration_update", "reasoning": {"effort": transitions[index]}})
            rebuilt.append(item)
        payload["input"] = rebuilt
    state = replace(previous, baseline_effort=baseline, active_effort=target, effort_transitions=transitions,
                    effort_origin=origin, effort_history_length=len(items), effort_history_digest=digest)
    return payload, state, target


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
