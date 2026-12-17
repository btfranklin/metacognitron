"""Use reconstructed input with the OpenAI Responses API."""

import json
from typing import Any
from uuid import uuid4

import httpx

from metacognitron.core import ModelReply, ModelRequest, ToolCall, Usage
from metacognitron.core.provider import ProviderError


class OpenAIProvider:
    backend = "openai"
    supports_web_search = True

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        organization: str | None = None,
        client: httpx.AsyncClient | None = None,
        *,
        cache_header_only: bool = False,
    ):
        if not api_key:
            raise ValueError("An OpenAI API key is required.")
        self.cache_header_only = cache_header_only
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.organization = organization
        self.client = client or httpx.AsyncClient(timeout=120)
        self.owns_client = client is None

    async def close(self) -> None:
        if self.owns_client:
            await self.client.aclose()

    @staticmethod
    def service_tier_for(model: str) -> str:
        return "default"

    async def complete(self, request: ModelRequest) -> ModelReply:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if self.organization:
            headers["OpenAI-Organization"] = self.organization
        messages = request.input
        if request.instructions:
            content: str | list[dict[str, Any]] = request.instructions
            if self.cache_header_only:
                content = [
                    {
                        "type": "input_text",
                        "text": request.instructions,
                        "prompt_cache_breakpoint": {"mode": "explicit"},
                    }
                ]
            messages = [{"role": "developer", "content": content}, *messages]
        body: dict[str, Any] = {
            "model": request.model,
            "input": messages,
            "tools": request.tools,
            "max_output_tokens": request.max_output_tokens,
            "store": False,
            "truncation": "disabled",
            "parallel_tool_calls": False,
            "include": ["reasoning.encrypted_content"],
            "service_tier": self.service_tier_for(request.model),
        }
        if self.cache_header_only:
            # Only the initial developer message may trigger a write. With no
            # instructions there is no breakpoint and the entire input is ordinary.
            body["prompt_cache_options"] = {"mode": "explicit"}
        if request.web_search:
            body["tools"] = [*request.tools, {"type": "web_search", "search_context_size": "low"}]
            body["max_tool_calls"] = 1
            body["include"].append("web_search_call.action.sources")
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
        text_offset = 0
        searches: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        status = payload.get("status", "completed")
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
            elif item.get("type") == "web_search_call":
                action = item.get("action") or {}
                searches.append(
                    {
                        **action,
                        "action": action.get("type", "unknown"),
                        "id": item.get("id"),
                        "status": item.get("status"),
                    }
                )
            elif item.get("type") == "message":
                for part in item.get("content", []):
                    if part.get("type") == "refusal":
                        status = "refused"
                    if part.get("type") in {"output_text", "refusal"}:
                        # Convert offsets within this part to offsets within reply.text.
                        for annotation in part.get("annotations") or []:
                            if annotation.get("type") == "url_citation" and annotation.get("url"):
                                citation = dict(annotation)
                                for field in ("start_index", "end_index"):
                                    if isinstance(citation.get(field), int):
                                        citation[field] += text_offset
                                citations.append(citation)
                        part_text = part.get("text", part.get("refusal", ""))
                        text_parts.append(part_text)
                        text_offset += len(part_text) + 1
        usage = payload.get("usage")
        if usage is None:
            # The engine must record this as unpriced. Do not invent zero usage.
            raise ProviderError("The provider response has no usage record.", payload.get("id", ""))
        usage["route"] = self.backend
        if request.web_search or searches:
            usage["rate_model"] = request.model
            known_actions = {"search", "open_page", "find_in_page"}
            usage["web_search_calls"] = (
                sum(record["action"] == "search" for record in searches)
                if not (citations and not searches)
                and all(record["action"] in known_actions for record in searches)
                else None
            )
        if citations:
            if len(searches) == 1:
                searches[0]["citations"] = citations
            else:
                # The provider attaches citations to a message, independent of any one search.
                searches.append({"action": "citations", "citations": citations})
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
            status=status,
            raw_usage=usage,
            web_search=searches,
        )
