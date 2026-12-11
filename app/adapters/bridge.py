"""在 Chat 客户端与 Responses 上游之间转换请求、输出和计量字段。"""

from typing import Any


def _content(content: Any) -> str | list:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        raise ValueError("预期 Chat 文本或分段内容。")
    parts = []
    for part in content:
        if not isinstance(part, dict):
            raise ValueError("Chat 内容分段格式无效。")
        if part.get("type") == "text":
            parts.append({"type": "input_text", "text": part["text"]})
        elif part.get("type") == "refusal":
            parts.append({"type": "input_text", "text": part["refusal"]})
        elif part.get("type") == "image_url" and isinstance(part.get("image_url"), dict):
            image = part["image_url"]
            parts.append({"type": "input_image", "image_url": image["url"],
                          **({"detail": image["detail"]} if "detail" in image else {})})
        elif part.get("type") == "file" and isinstance(part.get("file"), dict):
            parts.append({**part["file"], "type": "input_file"})
        else:
            raise ValueError("当前 Responses 上游无法表示该 Chat 内容分段。")
    return parts


def chat_input(messages: list[dict]) -> list[dict]:
    """按原消息顺序拆出函数调用与对应结果，供转换和历史重放共同使用。"""
    items = []
    try:
        for message in messages:
            role = message["role"]
            content = message.get("content")
            if role == "tool":
                items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                              "output": _content(content)})
                continue
            if role not in ("system", "developer", "user", "assistant"):
                raise ValueError("当前 Responses 上游无法表示该 Chat 消息角色。")
            calls = message.get("tool_calls") or []
            if role == "assistant" and message.get("refusal"):
                # Chat 历史没有原生输出项 ID，使用 assistant 文本重放已展示的拒绝内容。
                if isinstance(content, list):
                    content = [*content, {"type": "text", "text": message["refusal"]}]
                else:
                    content = (content or "") + message["refusal"]
            if content is not None or not calls:
                items.append({"role": role, "content": _content(content if content is not None else "")})
            for call in calls:
                if role != "assistant" or call.get("type") != "function":
                    raise ValueError("仅支持 assistant 消息中的函数工具调用。")
                function = call["function"]
                items.append({"type": "function_call", "call_id": call["id"], "name": function["name"],
                              "arguments": function["arguments"]})
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Chat 消息缺少内容或函数调用字段。") from exc
    return items


def chat_payload(payload: dict) -> dict:
    """保留通用上游选项，并转换两种协议中结构不同的字段。"""
    body = dict(payload)
    body["input"] = chat_input(body.pop("messages"))
    if body.pop("n", 1) not in (1, None):
        raise ValueError("Responses 上游仅支持单个 Chat 候选。")
    defaults = {"stop": [], "frequency_penalty": 0, "presence_penalty": 0, "logit_bias": {},
                "logprobs": False, "top_logprobs": 0, "modalities": ["text"]}
    for key in (*defaults, "seed", "functions", "function_call", "audio", "prediction", "web_search_options"):
        value = body.pop(key, None)
        if value is not None and value != defaults.get(key):
            raise ValueError(f"Responses 上游无法表示 Chat 参数 {key}。")
    maximum = body.pop("max_completion_tokens", None)
    legacy_maximum = body.pop("max_tokens", None)
    if maximum is not None or legacy_maximum is not None:
        body["max_output_tokens"] = maximum if maximum is not None else legacy_maximum
    try:
        if body.get("tools") is not None:
            body["tools"] = [
                {**tool["function"], "type": "function"} if tool.get("type") == "function" else tool
                for tool in body["tools"]
            ]
        choice = body.get("tool_choice")
        if isinstance(choice, dict) and choice.get("type") == "function":
            body["tool_choice"] = {"type": "function", "name": choice["function"]["name"]}
        fmt = body.pop("response_format", None)
        if fmt is not None:
            fmt = {**fmt["json_schema"], "type": "json_schema"} if fmt.get("type") == "json_schema" else fmt
            body["text"] = {**(body.get("text") or {}), "format": fmt}
        verbosity = body.pop("verbosity", None)
        if verbosity is not None:
            body["text"] = {**(body.get("text") or {}), "verbosity": verbosity}
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Chat 工具或输出格式无效。") from exc
    return body


def chat_usage(usage: dict | None) -> dict | None:
    if not isinstance(usage, dict):
        return None
    names = {
        "input_tokens": "prompt_tokens", "input_tokens_details": "prompt_tokens_details",
        "output_tokens": "completion_tokens", "output_tokens_details": "completion_tokens_details",
    }
    return {names.get(key, key): value for key, value in usage.items()}


def chat_finish(response: dict, has_calls: bool) -> str:
    if response.get("status") == "incomplete":
        details = response.get("incomplete_details") or {}
        return "content_filter" if details.get("reason") == "content_filter" else "length"
    return "tool_calls" if has_calls else "stop"


def chat_completion(response: dict, model: str) -> dict:
    """合并 assistant 文本，保留多个函数的顺序、标识与原始参数字符串。"""
    if not isinstance(response.get("output"), list):
        raise ValueError("上游 Responses 响应缺少 output 数组。")
    texts, refusals, calls = [], [], []
    for item in response["output"]:
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") == "output_text":
                    texts.append(part["text"])
                elif part.get("type") == "refusal":
                    refusals.append(part["refusal"])
        elif item.get("type") == "function_call":
            calls.append({"id": item["call_id"], "type": "function",
                          "function": {"name": item["name"], "arguments": item["arguments"]}})
    message = {"role": "assistant", "content": "".join(texts) if texts else None}
    if calls:
        message["tool_calls"] = calls
    if refusals:
        message["refusal"] = "".join(refusals)
    result = {
        "id": response["id"], "object": "chat.completion", "created": response.get("created_at", 0),
        "model": response.get("model") or model,
        "choices": [{"index": 0, "message": message, "finish_reason": chat_finish(response, bool(calls))}],
    }
    usage = chat_usage(response.get("usage"))
    if usage is not None:
        result["usage"] = usage
    return result
