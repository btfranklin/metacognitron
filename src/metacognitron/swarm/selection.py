"""Select a shortlist and record its provider usage."""

import asyncio
import json
from dataclasses import asdict, dataclass, replace
from importlib.resources import files
from time import monotonic
from typing import Any

from metacognitron.core import Engine, ModelReply, Usage

from .budget import BudgetedProvider
from .routing import ModelRoutes


@dataclass
class SelectionRequest:
    route: str
    rate_model: str
    url: str
    headers: dict[str, str]
    body: dict[str, Any]
    questions: dict[str, str]
    output_tokens: int

    @classmethod
    def build(cls, routes: ModelRoutes, task: str, profiles: dict[str, str]) -> "SelectionRequest":
        prompts = files("metacognitron.swarm").joinpath("prompts")
        instructions = prompts.joinpath("worker-selection.md").read_text()
        template = prompts.joinpath("worker-suitability.md").read_text()
        questions = {f"model_{i}": model for i, model in enumerate(profiles)}
        data = {"assignment": task, "profiles": profiles}
        settings = routes.settings
        body: dict[str, Any]
        if settings.api_key:
            headers = {"Authorization": f"Bearer {settings.api_key}"}
            if settings.organization:
                headers["OpenAI-Organization"] = settings.organization
            body = {
                "model": "gpt-6-luna",
                "input": json.dumps({"instructions": instructions, **data}),
                "questions": [
                    {"name": key, "type": "predicate", "instructions": template.format(model=model)}
                    for key, model in questions.items()
                ],
            }
            return cls(
                "openai",
                "decisions/gpt-6-luna",
                f"{settings.base_url}/decisions",
                headers,
                body,
                questions,
                0,
            )
        if settings.openrouter_key:
            body = {
                "model": "typesafe/jev-1.14",
                "state": {"instructions": instructions, **data},
                "questions": {
                    key: {"type": "noul", "instructions": template.format(model=model)}
                    for key, model in questions.items()
                },
            }
            return cls(
                "openrouter",
                "decisions/jev",
                "https://openrouter.ai/api/alpha/decisions",
                {"Authorization": f"Bearer {settings.openrouter_key}"},
                body,
                questions,
                0,
            )
        model = settings.google_selector_model
        if not settings.google_key:
            raise ValueError("No selector key is available.")
        body = {
            "systemInstruction": {"parts": [{"text": instructions}]},
            "contents": [{"parts": [{"text": json.dumps(data)}]}],
            "generationConfig": {
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
                "responseJsonSchema": {
                    "type": "object",
                    "properties": {
                        "models": {
                            "type": "array",
                            "items": {"type": "string", "enum": list(profiles)},
                        }
                    },
                    "required": ["models"],
                    "additionalProperties": False,
                },
            },
        }
        return cls(
            "google",
            model,
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            {"x-goog-api-key": settings.google_key},
            body,
            questions,
            1024,
        )

    def shortlist(self, data: dict[str, Any]) -> list[str]:
        if self.route == "google":
            (candidate,) = data["candidates"]
            if candidate["finishReason"] != "STOP":
                raise ValueError("Incomplete Gemini selection.")
            parts = candidate["content"]["parts"]
            result = json.loads("".join(part["text"] for part in parts if not part.get("thought")))
            if not isinstance(result, dict) or set(result) != {"models"}:
                raise ValueError("Invalid Gemini selection.")
            models = result["models"]
            if (
                not isinstance(models, list)
                or any(
                    not isinstance(model, str) or model not in self.questions.values()
                    for model in models
                )
                or len(set(models)) != len(models)
            ):
                raise ValueError("Invalid Gemini shortlist.")
            return models

        answers = data["answers"]
        if self.route == "openai":
            names = [answer["name"] for answer in answers]
            if len(names) != len(set(names)):
                raise ValueError("Duplicate decision answers.")
            answers = dict(zip(names, answers, strict=True))
            kind, field = "predicate", "probability"
        else:
            kind, field = "noul", "noul"
        if set(answers) != set(self.questions):
            raise ValueError("Incomplete decision answers.")
        shortlist = []
        for key, model in self.questions.items():
            answer = answers[key]
            probability = answer[field]
            if (
                answer["type"] != kind
                or type(probability) not in (int, float)
                or not 0 <= probability <= 1
            ):
                raise ValueError("Invalid decision answer.")
            if probability > 0.5:
                shortlist.append(model)
        return shortlist

    async def complete(self, routes: ModelRoutes, request_id: str) -> ModelReply:
        start = monotonic()
        response = await routes.client.post(self.url, headers=self.headers, json=self.body)
        response.raise_for_status()
        data = response.json()
        if self.route == "google":
            metadata = data["usageMetadata"]
            inputs = metadata["promptTokenCount"]
            cached = metadata.get("cachedContentTokenCount", 0)
            outputs = metadata.get("candidatesTokenCount", 0) + metadata.get(
                "thoughtsTokenCount", 0
            )
            writes = 0
            cost = None
        else:
            metadata = data["usage"]
            inputs = metadata["input_tokens"]
            detail = metadata.get("input_tokens_details") or {}
            cached = detail.get("cached_tokens", 0)
            writes = detail.get("cache_write_tokens", 0)
            outputs = metadata.get("output_tokens", 0)
            cost = metadata.get("cost")
        if any(type(n) is not int or n < 0 for n in (inputs, outputs, cached, writes)):
            raise ValueError("Invalid selection usage.")
        if cached + writes > inputs:
            raise ValueError("Invalid selection cache usage.")
        try:
            shortlist = self.shortlist(data)
            error = None
        except KeyError, TypeError, ValueError, AttributeError:
            shortlist = []
            error = "Selector returned an invalid or incomplete response."
        return ModelReply(
            id=f"{request_id}:reply",
            text="",
            calls=[],
            output=[],
            model=data.get("model") or data.get("modelVersion") or self.rate_model,
            usage=Usage(
                input_tokens=inputs,
                output_tokens=outputs,
                cached_input_tokens=cached,
                cache_write_tokens=writes,
            ),
            raw_usage={
                "kind": "selection",
                "route": self.route,
                "rate_model": self.rate_model,
                "cost": cost,
                "shortlist": shortlist,
                "error": error,
                "elapsed_seconds": monotonic() - start,
            },
        )


def selection_reply_event(request_id: str, reply: ModelReply) -> dict[str, Any]:
    return {
        "request_id": request_id,
        "response_id": reply.id,
        "text": reply.text,
        "output": reply.output,
        "usage": asdict(reply.usage),
        "model": reply.model,
        "status": reply.status,
        "service_tier": reply.service_tier,
        "raw_usage": reply.raw_usage,
    }


async def select_worker(
    routes: ModelRoutes, engine: Engine, task: str, request_id: str, team: dict[str, Any]
) -> str:
    """Select once for this delegation and charge the coordinator for selection."""
    store = engine.store
    events = [
        event for event in store.events() if event["payload"].get("request_id") == request_id
    ]
    for event in events:
        if event["kind"] == "worker_model_selected":
            return str(event["payload"]["model"])
    saved = next(
        (event["payload"] for event in events if event["kind"] == "selection_reply"), None
    )
    if saved is None and any(event["kind"] == "selection_request" for event in events):
        raise ValueError("The previous selection outcome is unknown. Inspect the expense log.")

    budget = engine.provider
    if not isinstance(budget, BudgetedProvider):
        raise ValueError("Worker selection requires a team budget.")
    prompts = files("metacognitron.swarm").joinpath("prompts")
    preview = replace(
        engine._model_request(),
        input=[
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "task": engine.context.task,
                        "assignment": task,
                        "constraints": engine.context.constraints,
                        "team": team,
                        "delegation_rules": prompts.joinpath("delegated-agent.md").read_text(),
                    }
                ),
            }
        ],
    )
    outputs = engine.limits.output_tokens
    inputs = engine.request_token_estimate(preview) - outputs
    quotes = {}
    available = min(engine.limits.max_cost_usd, budget.swarm_budget())
    for model in routes.candidates:
        context_limit = routes.catalog[model].context_tokens
        if not routes.route(model):
            continue
        if inputs + outputs > min(context_limit, engine.limits.context_tokens):
            continue
        search_route = routes.search_route(model)
        if engine.web_search and search_route is None:
            continue
        price = routes.quote(model, engine.ledger, inputs, outputs)
        if engine.web_search and engine.limits.max_calls == 1 and search_route is not None:
            price += engine.ledger.web_search_reserve(search_route, model, inputs, outputs)
        if price <= available:
            quotes[model] = price
    if not quotes:
        if engine.web_search:
            raise ValueError("No worker model meets the hosted search and run limits.")
        raise ValueError("No worker model meets the credential, context, and budget limits.")

    if saved:
        raw = saved["raw_usage"]
    elif len(quotes) == 1:
        raw = {"shortlist": list(quotes), "elapsed_seconds": 0, "error": None}
    else:
        request = SelectionRequest.build(
            routes, task, {model: routes.catalog[model].use_when for model in quotes}
        )
        bound = len(json.dumps(request.body, ensure_ascii=False).encode()) + 512
        reserve = engine.ledger.estimate(
            request.rate_model, Usage(bound, request.output_tokens, cache_write_tokens=bound)
        )
        if reserve is None:
            raise ValueError("The selector has no verified price.")
        async with budget.reserve(reserve):
            store.append(
                "selection_request",
                {
                    "request_id": request_id,
                    "model": request.rate_model,
                    "kind": "selection",
                    "route": request.route,
                    "eligible": list(quotes),
                },
            )
            try:
                reply = await request.complete(routes, request_id)
            except (Exception, asyncio.CancelledError) as exc:
                engine.ledger.record_unknown(
                    engine.run_id,
                    engine.agent_id,
                    request_id,
                    request.rate_model,
                    "Selector request stopped before usage was verified.",
                    request_id,
                    kind="selection",
                    route=request.route,
                )
                if isinstance(exc, asyncio.CancelledError):
                    raise
                raise ValueError("Selector request failed. Inspect the expense log.") from exc
            store.append("selection_reply", selection_reply_event(request_id, reply))
            engine.ledger.record(engine.run_id, engine.agent_id, reply, request_id)
        raw = reply.raw_usage or {}

    if raw["error"]:
        raise ValueError(raw["error"])
    if not raw["shortlist"]:
        raise ValueError("The selector found no suitable model for this assignment.")
    available = min(engine.limits.max_cost_usd, budget.swarm_budget())
    shortlist = [
        model for model in quotes if model in raw["shortlist"] and quotes[model] <= available
    ]
    if not shortlist:
        raise ValueError("No shortlisted model meets the assignment and remaining budget.")
    model = min(shortlist, key=quotes.__getitem__)
    charge = next(
        (row["cost_usd"] for row in engine.ledger.records() if row["request_id"] == request_id),
        "0",
    )
    store.append(
        "worker_model_selected",
        {
            "request_id": request_id,
            "model": model,
            "shortlist": raw["shortlist"],
            "eligible": list(quotes),
            "estimated_input_tokens": inputs,
            "output_allowance": outputs,
            "estimated_costs_usd": {key: str(value) for key, value in quotes.items()},
            "selector_cost_usd": charge,
            "elapsed_seconds": raw["elapsed_seconds"],
        },
    )
    return model
