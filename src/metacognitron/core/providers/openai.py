"""Use reconstructed input with the OpenAI Responses API."""

import json
from typing import Any
from uuid import uuid4

import httpx

from metacognitron.core import ModelReply, ModelRequest, ToolCall, Usage
from metacognitron.core.provider import ProviderError


class OpenAIProvider:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        organization: str | None = None,
        client: httpx.AsyncClient | None = None,
    ):
        if not api_key:
            raise ValueError("An OpenAI API key is required.")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.organization = organization
        self.client = client or httpx.AsyncClient(timeout=120)
        self.owns_client = client is None

    async def close(self) -> None:
        if self.owns_client:
            await self.client.aclose()

    async def complete(self, request: ModelRequest) -> ModelReply:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if self.organization:
            headers["OpenAI-Organization"] = self.organization
        messages = request.input
        if request.instructions:
            messages = [{"role": "developer", "content": request.instructions}, *messages]
        body = {
            "model": request.model,
            "input": messages,
            "tools": request.tools,
            "max_output_tokens": request.max_output_tokens,
            "store": False,
            "truncation": "disabled",
            "parallel_tool_calls": False,
            "include": ["reasoning.encrypted_content"],
            "service_tier": "default",
        }
        try:
            response = await self.client.post(
                f"{self.base_url}/responses", headers=headers, json=body
            )
        except httpx.HTTPError as exc:
            raise ProviderError(
                "The model request did not return a response. Its billed cost is unknown.",
                str(uuid4()),
            ) from exc
        if not response.is_success:
            # Do not log response bodies. They can contain private request material.
            raise ProviderError(
                f"OpenAI returned HTTP {response.status_code}. Check model access and API credits.",
                str(uuid4()),
            )
        payload: dict[str, Any] = response.json()
        calls: list[ToolCall] = []
        text_parts: list[str] = []
        output = payload.get("output", [])
        for item in output:
            if item.get("type") == "function_call":
                try:
                    arguments = json.loads(item["arguments"])
                    if not isinstance(arguments, dict):
                        raise ValueError("Arguments must be an object.")
                except (ValueError, KeyError) as exc:
                    arguments = {"_invalid_arguments": str(exc)}
                calls.append(ToolCall(item["call_id"], item["name"], arguments))
            elif item.get("type") == "message":
                for part in item.get("content", []):
                    if part.get("type") in {"output_text", "refusal"}:
                        text_parts.append(part.get("text", part.get("refusal", "")))
        usage = payload.get("usage")
        if usage is None:
            # The engine must record this as unpriced. Do not invent zero usage.
            raise ProviderError("The provider response has no usage record.", payload.get("id", ""))
        details = usage.get("input_tokens_details") or {}
        return ModelReply(
            id=payload["id"],
            text="\n".join(text_parts),
            calls=calls,
            usage=Usage(
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                cached_input_tokens=details.get("cached_tokens", 0),
                cache_write_tokens=details.get("cache_write_tokens", 0),
            ),
            output=output,
            model=payload.get("model", request.model),
            service_tier=payload.get("service_tier") or "default",
            status=payload.get("status", "completed"),
            raw_usage=usage,
        )
