import json
from dataclasses import replace

import httpx
import pytest

from metacognitron.core.models import ModelRequest, ToolCall, Usage
from metacognitron.core.provider import ProviderError
from metacognitron.core.providers.chat import ChatCompletionsProvider


async def test_gemini_replays_tool_thought_signature_with_tool_result():
    requests = []
    calls = [
        {
            "id": "call",
            "type": "function",
            "function": {"name": "modify", "arguments": '{"text": null}'},
            "extra_content": {"google": {"thought_signature": "opaque"}},
        }
    ]
    usage = {
        "prompt_tokens": 100,
        "completion_tokens": 3,
        "total_tokens": 120,
        "prompt_tokens_details": {"cached_tokens": 20},
    }

    def respond(request):
        requests.append(request)
        message = (
            {"role": "assistant", "tool_calls": calls}
            if len(requests) == 1
            else {"role": "assistant", "content": "Done."}
        )
        finish = "tool_calls" if len(requests) == 1 else "stop"
        return httpx.Response(
            200,
            json={
                "model": "gemini-4-hydrogen",
                "usage": usage,
                "choices": [{"finish_reason": finish, "message": message}],
            },
        )

    request = ModelRequest(
        "Protected instructions",
        [{"role": "user", "content": "Task"}, {"role": "developer", "content": "Host records"}],
        [
            {
                "type": "function",
                "name": "modify",
                "strict": True,
                "parameters": {
                    "type": "object",
                    "properties": {"text": {"type": ["string", "null"]}},
                    "required": ["text"],
                    "additionalProperties": False,
                },
            }
        ],
        500,
        "gemini-4-hydrogen",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = ChatCompletionsProvider("google", "key", client)
        reply = await provider.complete(request)
        tail = [*reply.output, {"type": "function_call_output", "call_id": "call", "output": "OK"}]
        follow_up = await provider.complete(replace(request, input=[*request.input, *tail]))

    assert requests[0].url.path == "/v1beta/openai/chat/completions"
    initial = json.loads(requests[0].content)
    assert initial["max_tokens"] == 500
    assert initial["messages"][0] == {
        "role": "system",
        "content": "Protected instructions\n\nHost records",
    }
    function = initial["tools"][0]["function"]
    assert "strict" not in function
    assert function["parameters"]["properties"] == {"text": {"type": "string", "nullable": True}}
    assert reply.calls == [ToolCall("call", "modify", {"text": None})]
    assert reply.usage == Usage(100, 20, 20)
    resumed = json.loads(requests[1].content)
    assert resumed["messages"][-2]["tool_calls"] == calls
    assert resumed["messages"][-1] == {"role": "tool", "tool_call_id": "call", "content": "OK"}
    assert follow_up.status == "completed"
    assert follow_up.text == "Done."


@pytest.mark.parametrize(
    ("served_model", "status"),
    [("openai/gpt-6.2-sol", "completed"), ("unexpected/model", "unexpected_model")],
)
async def test_openrouter_sends_limits_and_keeps_served_model_and_cost(served_model, status):
    allowed = ("openai/gpt-6.2-sol", "google/gemini-4-hydrogen")
    prices = {"prompt": 1.75, "completion": 14.0}
    metadata = {"pipeline": [{"type": "jev-router"}]}

    def respond(request):
        assert request.url.path == "/api/v1/chat/completions"
        assert request.headers["X-OpenRouter-Metadata"] == "enabled"
        body = json.loads(request.content)
        assert body["session_id"] == "run:agent"
        assert body["plugins"] == [{"id": "auto-router", "allowed_models": list(allowed)}]
        assert body["provider"] == {"max_price": prices, "require_parameters": True}
        assert body["max_completion_tokens"] == 100
        return httpx.Response(
            200,
            json={
                "id": "gen-1",
                "model": served_model,
                "provider": "Upstream",
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "cost": 0.001,
                    "prompt_tokens_details": {"cached_tokens": 5, "cache_write_tokens": 8},
                },
                "choices": [{"finish_reason": "stop", "message": {"content": "Done."}}],
                "openrouter_metadata": metadata,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = ChatCompletionsProvider("openrouter", "key", client)
        reply = await provider.complete(
            ModelRequest(
                "",
                [{"role": "user", "content": "Task"}],
                [],
                100,
                "openrouter/auto-code",
                session_id="run:agent",
                allowed_models=allowed,
                max_price=prices,
            )
        )
    assert (reply.id, reply.model, reply.status) == ("gen-1", served_model, status)
    assert reply.usage == Usage(100, 20, 5, 8)
    assert reply.raw_usage["cost"] == 0.001
    assert reply.raw_usage["provider"] == "Upstream"
    assert reply.raw_usage["openrouter_metadata"] == metadata


async def test_transport_does_not_expose_error_response_body():
    def respond(request):
        return httpx.Response(400, json={"error": {"message": "private prompt material"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = ChatCompletionsProvider("google", "key", client)
        with pytest.raises(ProviderError, match=r"^The model provider returned HTTP 400\.$"):
            await provider.complete(ModelRequest("", [], [], 100, "gemini-4-hydrogen"))
