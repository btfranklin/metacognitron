"""Resolve the model and credential separately for each work turn."""

from dataclasses import replace
from decimal import Decimal

import httpx

from metacognitron.core import ExpenseLedger, ModelReply, ModelRequest, RunLimitError, Usage
from metacognitron.core.providers.chat import ChatCompletionsProvider
from metacognitron.core.providers.openai import OpenAIProvider

from .settings import Settings

AUTO_CODE = "openrouter/auto-code"


def canonical(model: str) -> str:
    if "/" in model:
        return model
    author = "google" if model.startswith("gemini-") else "openai"
    return f"{author}/{model}"


class ModelRoutes:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.policy = settings.routing_policy
        if self.policy not in {"fixed", "auto-code"}:
            raise ValueError(f"Unknown routing policy: {self.policy}")
        self.keys = {
            "openai": settings.api_key,
            "google": settings.google_key,
            "openrouter": settings.openrouter_key,
        }
        self.catalog = settings.catalog
        self.candidates = tuple(dict.fromkeys(canonical(m) for m in settings.candidates))
        unknown = set(self.candidates).difference(self.catalog)
        if unknown or (self.policy != "fixed" and not self.candidates):
            raise ValueError(
                f"Configure priced, tool-capable worker models: {', '.join(self.catalog)}"
            )
        self.model = AUTO_CODE if self.policy == "auto-code" else canonical(settings.model)
        self.client = httpx.AsyncClient(timeout=120)

    def route(self, model: str) -> str | None:
        native = canonical(model).split("/", 1)[0]
        if self.keys.get(native):
            return native
        return "openrouter" if self.settings.openrouter_key else None

    def service_tier_for(self, model: str) -> str | None:
        if self.route(model) == "openai":
            return OpenAIProvider.service_tier_for(model)
        return None

    def search_route(self, model: str) -> str | None:
        route = self.route(model)
        profile = self.catalog.get(canonical(model))
        if profile is None or route not in profile.search_routes:
            return None
        return route

    def prices(self, model: str, ledger: ExpenseLedger) -> dict[str, float]:
        # The same caps bound the reservation and the price accepted by OpenRouter.
        pool = self.candidates if model == AUTO_CODE else (canonical(model),)
        if not pool:
            raise RunLimitError("Configure at least one candidate model.")
        price = {"prompt": 0.0, "completion": 0.0, "request": 0.0}
        for candidate in pool:
            rates = ledger.model_rates(candidate.split("/", 1)[-1])
            if not rates:
                raise RunLimitError(f"No verified price for {candidate}.")
            price["prompt"] = max(
                price["prompt"], float(rates["input"]), float(rates["cache_write"])
            )
            price["completion"] = max(price["completion"], float(rates["output"]))
        return price

    def quote(self, model: str, ledger: ExpenseLedger, inputs: int, outputs: int) -> Decimal:
        if self.route(model) == "openrouter":
            prices = self.prices(model, ledger)
            return (
                Decimal(str(prices["prompt"])) * inputs
                + Decimal(str(prices["completion"])) * outputs
            ) / 1_000_000
        name = canonical(model).split("/", 1)[1]
        quotes = [
            ledger.estimate(name, Usage(inputs, outputs, cache_write_tokens=w)) for w in (0, inputs)
        ]
        if None in quotes:
            raise RunLimitError(f"No verified price for {model}.")
        return max(q for q in quotes if q is not None)

    async def dispatch(
        self, request: ModelRequest, session: str, ledger: ExpenseLedger
    ) -> ModelReply:
        route = self.route(request.model)
        if route is None:
            raise RunLimitError(f"No key is available to call {request.model}.")
        if request.web_search and self.search_route(request.model) is None:
            raise RunLimitError(f"Hosted web search is unavailable for {request.model} on {route}.")
        model = canonical(request.model)
        native = model.split("/", 1)[1]
        if route == "openai":
            provider = OpenAIProvider(
                self.settings.api_key,
                self.settings.base_url,
                self.settings.organization,
                self.client,
            )
            reply = await provider.complete(replace(request, model=native))
        else:
            chat = ChatCompletionsProvider(route, self.keys[route], self.client)
            reply = await chat.complete(
                replace(
                    request,
                    model=model if route == "openrouter" else native,
                    session_id=session,
                    allowed_models=self.settings.auto_code_models if model == AUTO_CODE else (),
                    max_price=self.prices(model, ledger) if route == "openrouter" else None,
                )
            )
        return replace(
            reply,
            raw_usage={
                **(reply.raw_usage or {}),
                "route": route,
                "requested_model": model,
                "rate_model": native,
            },
        )

    async def close(self) -> None:
        await self.client.aclose()
