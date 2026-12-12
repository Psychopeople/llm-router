"""Read and validate an entire configuration snapshot before activating it."""

from functools import cached_property
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Mapping

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from .schemas import BaseURL, ModelProfile, chat_url


DEFAULT_BASE_URL = "https://api.openai.com/v1"


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class PolicyConfig(_Settings):
    lambda_up: float = Field(default=0.2, ge=0)
    lambda_down: float = Field(default=0.8, ge=0)
    downgrade_cooldown_steps: int = Field(default=2, ge=0)
    hysteresis_margin: float = Field(default=0.0005, ge=0)


class UsagePrices(_Settings):
    """Optional shared tariff for reporting only. The switch policy keeps its own forecasts."""

    cost_in_per_1m: float = Field(ge=0)
    cache_discount: float = Field(ge=0, le=1)
    cache_write_per_1m: float = Field(ge=0)
    cache_write_12h_per_1m: float = Field(ge=0)
    cost_out_per_1m: float = Field(ge=0)


class MaskingConfig(_Settings):
    enabled: bool = True
    keep_recent_tool_outputs: int = Field(default=3, ge=0)
    min_chars_to_mask: int = Field(default=800, ge=0)
    mask_batch_stride: int = Field(default=6, ge=1)
    mask_high_water_chars: int = Field(default=12000, ge=1)
    mask_on_cache_switch: bool = True


class HandoffConfig(_Settings):
    enabled: bool = True
    max_assistant_chars: int = Field(default=240, ge=0)


class ContextEngineeringConfig(_Settings):
    masking: MaskingConfig = Field(default_factory=MaskingConfig)
    handoff: HandoffConfig = Field(default_factory=HandoffConfig)


class CascadeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    fast_confidence_threshold: float = Field(default=0.8, ge=0, le=1)


class SlowJudgeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    enabled: bool = False
    protocol: Literal["jev", "openai_chat"] = "jev"
    base_url: str = ""
    api_key_env: str = Field(default="", pattern=r"^([A-Za-z_][A-Za-z0-9_]*)?$")
    model: str = ""
    timeout_ms: int = Field(default=800, gt=0)
    max_turns: int = Field(default=3, gt=0)
    max_chars: int = Field(default=8000, gt=0)
    fail_threshold: int = Field(default=3, gt=0)
    cooldown_sec: float = Field(default=30.0, ge=0)

    @cached_property
    def endpoint(self) -> httpx.URL:
        base = TypeAdapter(BaseURL).validate_python(self.base_url)
        return chat_url(base) if self.protocol == "openai_chat" else httpx.URL(self.base_url)

    @model_validator(mode="after")
    def validate_enabled_endpoint(self) -> "SlowJudgeConfig":
        if self.enabled:
            self.endpoint  # Resolve the URL before activating the config snapshot.
            if self.protocol == "openai_chat" and not self.model.strip():
                raise ValueError("openai_chat requires a judge model")
        return self


class RouterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: BaseURL = DEFAULT_BASE_URL
    include_stream_usage: bool = True
    cascade: CascadeConfig = Field(default_factory=CascadeConfig)
    slow_judge: SlowJudgeConfig = Field(default_factory=SlowJudgeConfig)
    policy: PolicyConfig = Field(default_factory=PolicyConfig)
    usage_prices: UsagePrices | None = None
    collect_progress: bool = Field(default=False, strict=True)
    context_engineering: ContextEngineeringConfig = Field(default_factory=ContextEngineeringConfig)
    profiles: tuple[ModelProfile, ...] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def inherit_base_url(cls, data: Any) -> Any:
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), (list, tuple)):
            return data
        base = data.get("base_url", DEFAULT_BASE_URL)
        profiles = [
            {"base_url": base, **profile} if isinstance(profile, dict) else profile
            for profile in data["profiles"]
        ]
        return {**data, "profiles": profiles}

    @model_validator(mode="after")
    def unique_ids(self) -> "RouterConfig":
        if len(self.by_id) != len(self.profiles):
            raise ValueError("duplicate profile IDs")
        return self

    @cached_property
    def by_id(self) -> Mapping[str, ModelProfile]:
        return MappingProxyType({profile.id: profile for profile in self.profiles})

    @cached_property
    def metered_profiles(self) -> Mapping[str, ModelProfile]:
        if self.usage_prices is None:
            return self.by_id
        rates = self.usage_prices.model_dump()
        return MappingProxyType({p.id: p.model_copy(update=rates) for p in self.profiles})


def load_config(path: Path) -> RouterConfig:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return RouterConfig.model_validate(data)
    except (OSError, UnicodeError) as exc:
        raise ValueError("Cannot read UTF-8 profile configuration") from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark else ""
        raise ValueError(f"Invalid profile YAML{where}") from exc
    except ValidationError as exc:
        # Validation errors can include YAML excerpts with provider credentials.
        error = exc.errors(include_input=False, include_url=False, include_context=False)[0]
        models = (RouterConfig, ModelProfile, SlowJudgeConfig, CascadeConfig, UsagePrices,
                  PolicyConfig, ContextEngineeringConfig, MaskingConfig, HandoffConfig)
        fields = {name for model in models for name in model.model_fields}
        loc = ".".join(str(k) if isinstance(k, int) or k in fields else "field" for k in error["loc"])
        detail = f" at {loc}" if loc else " (check profile IDs and root settings)"
        raise ValueError(f"Invalid profile configuration{detail}") from exc
