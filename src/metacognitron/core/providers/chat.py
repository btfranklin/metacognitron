"""Use reconstructed input with Chat Completions providers."""

import json
import re
from typing import Any
from uuid import uuid4

import httpx

from metacognitron.core.models import ModelReply, ModelRequest, ToolCall, Usage
from metacognitron.core.provider import (
    OPENROUTER_SEARCH_MAX_CHARACTERS,
    OPENROUTER_SEARCH_MAX_RESULTS,
    ProviderError,
)

_URLS = {
    "google": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
}
_ASSISTANT_STATE = ("extra_content", "reasoning_details")


async def post_json(
    client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any]
) -> tuple[dict[str, Any], str]:
    attempt_id = str(uuid4())
    try:
        response = await client.post(url, headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise ProviderError(
            "The model request did not return a response. Its billed cost is unknown.", attempt_id
        ) from exc
    if not response.is_success:
        raise ProviderError(f"The model provider returned HTTP {response.status_code}.", attempt_id)
    try:
        payload = response.json()
    except ValueError as exc:
        raise ProviderError("The model provider returned invalid JSON.", attempt_id) from exc
    if not isinstance(payload, dict) or payload.get("error"):
        raise ProviderError("The model provider returned an error.", attempt_id)
    return payload, payload.get("id") or attempt_id


class ChatCompletionsProvider:
    def __init__(self, backend: str, api_key: str, client: httpx.AsyncClient):
        if backend not in _URLS:
            raise ValueError("Unknown Chat Completions provider.")
        if not api_key:
            raise ValueError(f"An API key is required for {backend}.")
        self.backend = backend
        self.api_key = api_key
        self.client = client

    @property
    def supports_web_search(self) -> bool:
        return self.backend == "openrouter"

    async def complete(self, request: ModelRequest) -> ModelReply:
        if request.web_search and not self.supports_web_search:
            raise ValueError("The direct Google chat route does not support hosted web search.")
        headers = {"Authorization": f"Bearer {self.api_key}"}
        body: dict[str, Any] = {
            "model": request.model,
            "messages": _messages(request),
            "max_completion_tokens": request.max_output_tokens,
        }
        if request.tools:
            body["tools"] = [_tool(tool, self.backend) for tool in request.tools]
        if self.backend == "openrouter":
            if request.web_search:
                body.setdefault("tools", []).append(
                    {
                        "type": "openrouter:web_search",
                        "parameters": {
                            "engine": "exa",
                            "mode": "fast",
                            "max_uses": 1,
                            "max_results": OPENROUTER_SEARCH_MAX_RESULTS,
                            "max_characters": OPENROUTER_SEARCH_MAX_CHARACTERS,
                        },
                    }
                )
                body["max_tool_calls"] = 1
            headers["X-OpenRouter-Metadata"] = "enabled"
            if request.session_id:
                body["session_id"] = request.session_id
            if request.allowed_models:
                body["plugins"] = [
                    {"id": "auto-router", "allowed_models": list(request.allowed_models)}
                ]
            if request.max_price is not None:
                body["provider"] = {"max_price": request.max_price, "require_parameters": True}
        else:
            body["max_tokens"] = body.pop("max_completion_tokens")
            body["reasoning_effort"] = "low"
        payload, attempt_id = await post_json(self.client, _URLS[self.backend], headers, body)
        return self._reply(request, payload, attempt_id)

    def _reply(self, request: ModelRequest, payload: dict[str, Any], attempt_id: str) -> ModelReply:
        try:
            raw_usage = dict(payload["usage"])
            details = raw_usage.get("prompt_tokens_details") or {}
            input_tokens = raw_usage["prompt_tokens"]
            output_tokens = raw_usage["completion_tokens"]
            if self.backend == "google" and raw_usage.get("total_tokens") is not None:
                # Google can count thinking tokens only in the total.
                output_tokens = max(output_tokens, raw_usage["total_tokens"] - input_tokens)
            usage = Usage(
                input_tokens,
                output_tokens,
                details.get("cached_tokens") or 0,
                details.get("cache_write_tokens") or 0,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(
                "The provider response has no valid usage record.", attempt_id
            ) from exc

        choices = payload.get("choices") or []
        choice = choices[0] if choices else {}
        message = choice.get("message") or {}
        finish = choice.get("finish_reason")
        status = "completed" if finish in {"stop", "tool_calls"} else (finish or "invalid")
        text = message.get("content") or message.get("refusal") or ""
        if message.get("refusal"):
            status = "refused"
        model = payload.get("model") or request.model
        if request.allowed_models and not any(
            model == allowed or re.fullmatch(re.escape(allowed) + r"-\d{8}", model)
            for allowed in request.allowed_models
        ):
            status = "unexpected_model"
        if "openrouter_metadata" in payload:
            raw_usage["openrouter_metadata"] = payload["openrouter_metadata"]
        if "provider" in payload:
            raw_usage["provider"] = payload["provider"]

        searches: list[dict[str, Any]] = []
        annotations = message.get("annotations") or []
        if self.backend == "openrouter":
            raw_usage["route"] = self.backend
            citations = [
                item["url_citation"]
                for item in annotations
                if item.get("type") == "url_citation"
                and (item.get("url_citation") or {}).get("url")
            ]
            server_use = (
                raw_usage.get("server_tool_use") or raw_usage.get("server_tool_use_details") or {}
            )
            count = server_use.get("web_search_requests", 0)
            if isinstance(count, int) and count > 0:
                searches.append({"action": "search", "count": count, "citations": citations})
            elif citations:
                searches.append({"action": "citations", "citations": citations})

        calls = []
        output = [
            {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text}] if text else [],
                **({"annotations": annotations} if annotations else {}),
                **{field: message[field] for field in _ASSISTANT_STATE if field in message},
            }
        ]
        for item in message.get("tool_calls") or []:
            try:
                call_id, function = item["id"], item["function"]
                name, raw_arguments = function["name"], function["arguments"]
                if not call_id or not name or item.get("type") != "function":
                    raise ValueError
            except KeyError, TypeError, ValueError:
                status = "invalid_tool_call"
                break
            try:
                arguments = json.loads(raw_arguments)
                if not isinstance(arguments, dict):
                    raise ValueError
            except ValueError, TypeError:
                status = "invalid_tool_call"
                break
            calls.append(ToolCall(call_id, name, arguments))
            call = {
                "type": "function_call",
                "call_id": call_id,
                "name": name,
                "arguments": raw_arguments,
            }
            if "extra_content" in item:
                call["extra_content"] = item["extra_content"]
            output.append(call)
        return ModelReply(
            id=attempt_id,
            text=text,
            calls=calls,
            usage=usage,
            output=output,
            model=model,
            service_tier=payload.get("service_tier") or "default",
            status=status,
            raw_usage=raw_usage,
            web_search=searches,
        )


def _tool(tool: dict[str, Any], backend: str) -> dict[str, Any]:
    function: dict[str, Any] = {
        key: tool[key] for key in ("name", "description", "parameters") if key in tool
    }
    if backend == "google" and "parameters" in function:
        function["parameters"] = _gemini_schema(function["parameters"])
    elif "strict" in tool:
        function["strict"] = tool["strict"]
    return {"type": "function", "function": function}


def _gemini_schema(schema: Any) -> Any:
    # Gemini tool parameters use OpenAPI's nullable field for nullable scalar types.
    if isinstance(schema, list):
        return [_gemini_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result = {key: _gemini_schema(value) for key, value in schema.items()}
    types = result.get("type")
    if isinstance(types, list) and len(types) == 2 and "null" in types:
        result["type"] = next(kind for kind in types if kind != "null")
        result["nullable"] = True
    return result


def _messages(request: ModelRequest) -> list[dict[str, Any]]:
    system = [request.instructions] if request.instructions else []
    messages: list[dict[str, Any]] = []
    for item in request.input:
        role = item.get("role")
        kind = item.get("type")
        if role in {"developer", "system"}:
            system.append(item["content"])
        elif kind == "function_call":
            if not messages or messages[-1]["role"] != "assistant":
                messages.append({"role": "assistant", "content": None})
            call = {
                "id": item["call_id"],
                "type": "function",
                "function": {"name": item["name"], "arguments": item["arguments"]},
            }
            if "extra_content" in item:
                call["extra_content"] = item["extra_content"]
            messages[-1].setdefault("tool_calls", []).append(call)
        elif kind == "function_call_output":
            messages.append(
                {"role": "tool", "tool_call_id": item["call_id"], "content": item["output"]}
            )
        elif role == "assistant":
            content = item.get("content") or ""
            if isinstance(content, list):
                content = "\n".join(part.get("text", "") for part in content)
            messages.append(
                {
                    "role": role,
                    "content": content or None,
                    **{field: item[field] for field in _ASSISTANT_STATE if field in item},
                }
            )
        elif role == "user":
            messages.append({"role": role, "content": item["content"]})
    if system:
        messages.insert(0, {"role": "system", "content": "\n\n".join(system)})
    return messages
