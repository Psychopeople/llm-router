"""Gateway request, profile, and routing contracts."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, field_validator

from .policy.progress import EffortMemory
from .state import SessionState


def chat_url(base_url: str) -> httpx.URL:
    return httpx.URL(base_url.rstrip("/") + "/chat/completions")


def _http_base(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
        raise ValueError("expected an HTTP(S) base URL without credentials")
    if any(char in value for char in ("?", "#", "\\")) or any(char.isspace() for char in value):
        raise ValueError("invalid upstream base URL")
    if parts.port == 0:  # Access also validates the port range and syntax.
        raise ValueError("invalid upstream port")
    try:
        endpoint = chat_url(value)
        if not endpoint.is_absolute_url or not endpoint.host:
            raise ValueError("missing upstream host")
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise ValueError("invalid upstream chat URL") from exc
    return value.rstrip("/")


BaseURL = Annotated[str, AfterValidator(_http_base)]


class ModelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9_./-]*$")
    tier: int = Field(strict=True)
    base_url: BaseURL
    api_key_env: str = Field(default="OPENAI_API_KEY", pattern=r"^([A-Za-z_][A-Za-z0-9_]*)?$")
    upstream_model: str = Field(min_length=1)
    upstream_api: Literal["chat", "responses"] = "chat"
    supports_tools: bool = True
    use_configuration_update: bool = False
    extra_body: dict[str, JsonValue] = Field(default_factory=dict)
    cache_group: str = Field(min_length=1)
    cost_in_per_1m: float = Field(default=0.0, ge=0)
    cost_out_per_1m: float = Field(default=0.0, ge=0)
    expected_output_tokens: int = Field(default=0, ge=0)
    cache_discount: float = Field(default=0.25, ge=0, le=1)
    # Optional inclusive write prices, for providers reporting cache writes inside input tokens.
    cache_write_per_1m: float | None = Field(default=None, ge=0)
    cache_write_12h_per_1m: float | None = Field(default=None, ge=0)

    @field_validator("id")
    @classmethod
    def distinct_from_virtual_model(cls, value: str) -> str:
        if value == "auto-router":
            raise ValueError("reserved virtual model ID")
        return value

    @field_validator("extra_body")
    @classmethod
    def keep_routing_fields(cls, value: dict) -> dict:
        if {"model", "messages", "stream", "instructions", "input"}.intersection(value):
            raise ValueError("extra_body overrides a routing field")
        if value.get("stream_options") is not None and not isinstance(value["stream_options"], dict):
            raise ValueError("stream_options must be an object")
        return value


class CanonicalRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = "auto-router"
    messages: list[dict[str, Any]] = Field(min_length=1)
    stream: bool = Field(default=False, strict=True)
    stream_options: dict[str, Any] | None = None

    @field_validator("messages")
    @classmethod
    def require_roles(cls, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if any(not isinstance(m.get("role"), str) or not m["role"] for m in messages):
            raise ValueError("every message must have a role")
        return messages


@dataclass(slots=True)
class RoutingContext:
    request: CanonicalRequest
    candidates: tuple[ModelProfile, ...]
    signals: dict[str, Any] = field(default_factory=dict)
    state: SessionState = field(default_factory=SessionState)
    headers: Mapping[str, str] = field(default_factory=dict)


class DecisionResult(BaseModel):
    progress_memory: EffortMemory | None = Field(default=None, exclude=True)
    shadow_memory: EffortMemory | None = Field(default=None, exclude=True)
    chosen_profile: str
    ablations: list[str] = Field(default_factory=list)
    confidence: float
    decision_path: str
    reason: str
    signals: dict[str, Any]
    decision_ms: float = 0.0
    switch_penalty_details: dict[str, Any] = Field(
        default_factory=lambda: {"applied": False, "penalty_usd": 0.0}
    )
