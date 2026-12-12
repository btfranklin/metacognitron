"""Keep persistent identity separate from the work assigned to an agent."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from metacognitron.core import ExpenseLedger

ACTIVE = {"thinking", "reading", "writing", "running", "editing_context", "sharing"}
AVAILABLE = {"idle", "completed"}


@dataclass(frozen=True, slots=True)
class UsageSummary:
    calls: int
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    cache_write_tokens: int
    known_cost_usd: Decimal
    unpriced_calls: int

    @property
    def cost_usd(self) -> Decimal | None:
        return None if self.unpriced_calls else self.known_cost_usd

    @classmethod
    def for_runs(cls, ledger: ExpenseLedger, run_ids: set[str]) -> UsageSummary:
        rows = [ledger.summary(run_id=run_id) for run_id in run_ids]
        return cls(
            calls=sum(row["calls"] for row in rows),
            input_tokens=sum(row["input_tokens"] for row in rows),
            output_tokens=sum(row["output_tokens"] for row in rows),
            cached_input_tokens=sum(row["cached_input_tokens"] for row in rows),
            cache_write_tokens=sum(row["cache_write_tokens"] for row in rows),
            known_cost_usd=sum((Decimal(row["total_usd"]) for row in rows), Decimal(0)),
            unpriced_calls=sum(row["unpriced_calls"] for row in rows),
        )


@dataclass(frozen=True, slots=True)
class RunResult:
    agent_id: str
    run_id: str
    root_run_id: str
    model: str
    status: str
    output: str
    error: str | None
    usage: UsageSummary
    mission_usage: UsageSummary


@dataclass(slots=True)
class Agent:
    id: str
    name: str
    role: str
    current: dict[str, Any]
    messages: list[dict[str, str]] = field(default_factory=list)
    worker_model: str | None = None
    delegation_id: str | None = None

    def identity(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "role": self.role,
            "messages": self.messages,
            "worker_model": self.worker_model,
            "delegation_id": self.delegation_id,
        }

    def snapshot(self) -> dict[str, Any]:
        return deepcopy({**self.identity(), **self.current})

    @classmethod
    def from_snapshot(cls, data: dict[str, Any]) -> Agent:
        identity_keys = ("id", "name", "role", "messages", "worker_model", "delegation_id")
        current = {key: value for key, value in data.items() if key not in identity_keys}
        return cls(
            id=data["id"],
            name=data["name"],
            role=data["role"],
            messages=data.get("messages", []),
            worker_model=data.get("worker_model"),
            delegation_id=data.get("delegation_id"),
            current=current,
        )
