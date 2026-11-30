import httpx
import pytest

from metacognitron.core import ModelRequest, ProviderError
from metacognitron.core.providers.openai import OpenAIProvider


@pytest.mark.asyncio
async def test_provider_reconstructs_history_without_hidden_conversation():
    seen = []

    def handle(request):
        import json

        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "response",
                "status": "completed",
                "model": "gpt-6-luna",
                "output": [
                    {"type": "reasoning", "id": "reason", "encrypted_content": "opaque"},
                    {
                        "type": "function_call",
                        "call_id": "call",
                        "name": "read_file",
                        "arguments": '{"path":"a.py"}',
                    },
                ],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "input_tokens_details": {"cached_tokens": 80},
                },
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    provider = OpenAIProvider("test-key", client=client)
    reply = await provider.complete(
        ModelRequest("protected", [{"role": "user", "content": "edited"}], [], 200, "gpt-6-luna")
    )
    assert seen[0]["input"] == [
        {"role": "developer", "content": "protected"},
        {"role": "user", "content": "edited"},
    ]
    assert seen[0]["store"] is False and seen[0]["truncation"] == "disabled"
    assert "previous_response_id" not in seen[0] and "conversation" not in seen[0]
    assert reply.usage.cached_input_tokens == 80
    assert reply.raw_usage["input_tokens_details"]["cached_tokens"] == 80
    assert reply.calls[0].arguments == {"path": "a.py"}
    assert reply.output[0]["encrypted_content"] == "opaque"
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_missing_usage_is_unknown():
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200, json={"id": "response", "output": [], "status": "completed"}
            )
        )
    )
    provider = OpenAIProvider("test-key", client=client)
    with pytest.raises(ProviderError, match="no usage"):
        await provider.complete(ModelRequest("", [], [], 200, "gpt-6-luna"))
    await client.aclose()
