"""Reserve the cost of each provider request against the team and the run."""

import json
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from metacognitron.core import ModelRequest, RunLimitError

from .routing import ModelRoutes

if TYPE_CHECKING:
    from .swarm import Swarm


class BudgetedProvider:
    def __init__(self, swarm: "Swarm", provider: Any, agent_id: str, run_id: str):
        self.swarm, self.provider, self.agent_id, self.run_id = swarm, provider, agent_id, run_id

    def service_tier_for(self, model: str) -> str | None:
        tier_for = getattr(self.provider, "service_tier_for", None)
        return tier_for(model) if tier_for else None

    def search_route(self, model: str) -> str | None:
        return self.swarm._search_route(model)

    def swarm_budget(self) -> Decimal:
        total = self.swarm.ledger.summary()
        if total["unpriced_calls"]:
            raise RunLimitError("A request has unknown cost. Inspect the expense log first.")
        return (
            self.swarm.settings.swarm_budget - Decimal(total["total_usd"]) - self.swarm.reserved_usd
        )

    def available_budget(self) -> Decimal:
        available = self.swarm_budget()
        run = self.swarm.ledger.summary(run_id=self.run_id)
        engine = self.swarm.engines.get(self.agent_id)
        cap = self.swarm.settings.agent_budget
        if engine and engine.run_id == self.run_id:
            cap = min(cap, engine.limits.max_cost_usd)
        return min(available, cap - Decimal(run["total_usd"]))

    @asynccontextmanager
    async def reserve(self, amount: Decimal, search: Decimal = Decimal("0")):
        async with self.swarm.budget_lock:
            remaining = self.available_budget()
            if amount > remaining:
                scope = "team" if remaining == self.swarm_budget() else "run"
                raise RunLimitError.reservation(amount, remaining, search, scope=scope)
            self.swarm.reserved_usd += amount
        try:
            yield
        finally:
            async with self.swarm.budget_lock:
                self.swarm.reserved_usd -= amount

    def reservation(self, request: ModelRequest) -> tuple[Decimal, Decimal]:
        """Return the maximum charge and the part reserved for hosted search."""
        input_bound = (
            len(
                json.dumps(
                    {
                        "instructions": request.instructions,
                        "input": request.input,
                        "tools": request.tools,
                    },
                    ensure_ascii=False,
                ).encode()
            )
            + 512
        )
        ledger = self.swarm.ledger
        if isinstance(self.provider, ModelRoutes):
            reserve = self.provider.quote(
                request.model, ledger, input_bound, request.max_output_tokens
            )
        else:
            tier = self.service_tier_for(request.model)
            quote = ledger.input_reserve(
                request.model, input_bound, request.max_output_tokens,
                service_tier="default" if tier == "default" else "fast",
            )
            if quote is None:
                raise RunLimitError(
                    "This model has no verified price. Add a rate before running it."
                )
            reserve = quote
        search = Decimal("0")
        if request.web_search:
            route = self.search_route(request.model)
            if route is None:
                raise RunLimitError(f"Hosted web search is unavailable for {request.model}.")
            try:
                search = ledger.web_search_reserve(
                    route, request.model, input_bound, request.max_output_tokens
                )
            except ValueError as exc:
                raise RunLimitError(str(exc)) from exc
        return reserve + search, search

    async def complete(self, request: ModelRequest) -> Any:
        amount, search = self.reservation(request)
        ledger = self.swarm.ledger
        async with self.reserve(amount, search):
            if isinstance(self.provider, ModelRoutes):
                reply = await self.provider.dispatch(request, self.run_id, ledger)
            else:
                reply = await self.provider.complete(request)
            engine = self.swarm.engines[self.agent_id]
            ledger.record(
                self.run_id, self.agent_id, reply, request_id=f"{self.run_id}:{engine.calls_used}"
            )
            return reply
