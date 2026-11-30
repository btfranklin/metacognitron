"""Select a shortlist and record its provider usage."""

import json
from dataclasses import asdict, dataclass
from importlib.resources import files
from time import monotonic
from typing import Any

import yaml

from metacognitron.core import ModelReply, Usage

from .routing import ModelRoutes


def load_profiles(routes: ModelRoutes) -> dict[str, str]:
    path = routes.settings.model_catalog or files("metacognitron.swarm").joinpath(
        "model-catalog.yaml"
    )
    catalog = yaml.safe_load(path.read_text(encoding="utf-8"))
    profiles = {}
    for model in routes.candidates:
        provider, name = model.split("/", 1)
        try:
            entry = catalog[provider][name]
            description = entry["use_when"]
            evidence = entry["evidence"]
            reviewed = entry["reviewed_on"]
            if not (
                isinstance(description, str)
                and description.strip()
                and isinstance(evidence, list)
                and evidence
                and all(isinstance(url, str) and url.startswith("https://") for url in evidence)
                and isinstance(reviewed, str)
                and reviewed.strip()
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Add a valid catalog profile for {model}.") from exc
        profiles[model] = description
    return profiles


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
