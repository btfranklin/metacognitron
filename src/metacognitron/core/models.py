"""Small provider-neutral records used by the agent core."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0

    def __post_init__(self) -> None:
        if (
            min(
                self.input_tokens,
                self.output_tokens,
                self.cached_input_tokens,
                self.cache_write_tokens,
            )
            < 0
        ):
            raise ValueError("Token counts must be zero or greater.")
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError("Cached input tokens cannot exceed input tokens.")


@dataclass(frozen=True, slots=True)
class ModelRequest:
    instructions: str
    input: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    max_output_tokens: int
    model: str
    session_id: str | None = None
    allowed_models: tuple[str, ...] = ()
    max_price: dict[str, float] | None = None
    web_search: bool = False


@dataclass(frozen=True, slots=True)
class ModelReply:
    id: str
    text: str
    calls: list[ToolCall]
    usage: Usage
    output: list[dict[str, Any]]
    model: str
    service_tier: str = "default"
    status: str = "completed"
    raw_usage: dict[str, Any] | None = None
    web_search: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Limits:
    context_tokens: int = 24000
    output_tokens: int = 4096
    max_calls: int = 80
    max_seconds: float = 1800
    max_cost_usd: Decimal = Decimal("2")
    max_invalid_edits: int = 5

    def __post_init__(self) -> None:
        if min(self.context_tokens, self.output_tokens, self.max_calls, self.max_invalid_edits) < 1:
            raise ValueError("Token, call, and invalid-edit limits must be positive.")
        if self.max_seconds <= 0 or self.max_cost_usd < 0:
            raise ValueError("Time and cost limits must be zero or greater.")

    def snapshot(self) -> dict[str, Any]:
        return {**asdict(self), "max_cost_usd": str(self.max_cost_usd)}

    @classmethod
    def restore(cls, saved: dict[str, Any], ceiling: Limits | None) -> Limits:
        values = {**saved, "max_cost_usd": Decimal(saved["max_cost_usd"])}
        if ceiling is not None:
            for name, maximum in asdict(ceiling).items():
                values[name] = min(values[name], maximum)
        return cls(**values)
