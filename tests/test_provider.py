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
    assert reply.raw_usage["route"] == "openai"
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


async def test_openai_hosted_search_is_bounded_and_exposes_only_provider_evidence():
    import json

    citation = {
        "type": "url_citation",
        "title": "Sample",
        "url": "https://example.org/source",
        "start_index": 0,
        "end_index": 6,
    }
    action = {
        "type": "search",
        "queries": ["sample"],
        "sources": [
            {"type": "url", "url": citation["url"]},
        ],
    }
    outputs = [
        [
            {"type": "web_search_call", "status": "completed", "id": "ws1", "action": action},
            {
                "type": "message",
                "content": [
                    {"type": "output_text", "text": "Earlier."},
                    {"type": "output_text", "text": "Source.", "annotations": [citation]},
                ],
            },
        ],
        [{"type": "message", "content": [{"type": "output_text", "text": "No search needed."}]}],
        [{"type": "web_search_call", "id": "ws2", "status": "incomplete"}],
    ]
    host_tool = {"type": "function", "name": "lookup"}

    def respond(request):
        body = json.loads(request.content)
        assert body["model"] == "gpt-6.3-astra"
        assert body["tools"] == [host_tool, {"type": "web_search", "search_context_size": "low"}]
        assert body["max_tool_calls"] == 1
        assert "web_search_call.action.sources" in body["include"]
        return httpx.Response(
            200,
            json={
                "id": "resp",
                "output": outputs.pop(0),
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = OpenAIProvider("test", client=client)
        request = ModelRequest("", [], [host_tool], 100, "gpt-6.3-astra", web_search=True)
        reply = await provider.complete(request)
        unused = await provider.complete(request)
        incomplete = await provider.complete(request)

    assert reply.calls == []
    assert reply.raw_usage["route"] == "openai"
    assert reply.raw_usage["web_search_calls"] == 1
    assert reply.web_search[0]["sources"] == action["sources"]
    normalized = reply.web_search[0]["citations"][0]
    assert reply.text[normalized["start_index"] : normalized["end_index"]] == "Source"
    assert normalized["url"] == citation["url"]
    assert reply.output[1]["content"][1]["annotations"] == [citation]
    assert unused.web_search == [] and unused.raw_usage["web_search_calls"] == 0
    assert incomplete.raw_usage["web_search_calls"] is None


@pytest.mark.parametrize("model", ["openai/gpt-6.2-sol", "unknown/unknown"])
async def test_direct_openrouter_checks_cost_before_sending(tmp_path, model):
    from decimal import Decimal

    from metacognitron import (
        ChatCompletionsProvider,
        Engine,
        ExpenseLedger,
        Limits,
        RunLimitError,
        RunStore,
    )

    requests = []

    def unexpected(request):
        requests.append(request)
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(unexpected)) as client:
        engine = Engine(
            "run", "worker", "Answer.", ChatCompletionsProvider("openrouter", "test", client),
            RunStore(tmp_path / "run"), ExpenseLedger(tmp_path / "expenses"), model=model,
            limits=Limits(max_cost_usd=Decimal("0.000001")),
        )
        with pytest.raises(RunLimitError, match="cost limit|verified price"):
            await engine.run()
        assert not requests
        assert not engine.ledger.records()


async def test_direct_openai_refusal_stops_without_success(tmp_path):
    from metacognitron import Engine, ExpenseLedger, RunStoppedError, RunStore

    def refuse(request):
        return httpx.Response(200, json={
            "id": "reply", "status": "completed",
            "usage": {"input_tokens": 5, "output_tokens": 10},
            "output": [{"type": "message", "content": [
                {"type": "refusal", "refusal": "Cannot complete this."},
            ]}],
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
        engine = Engine(
            "run", "worker", "Answer.", OpenAIProvider("test", client=client),
            RunStore(tmp_path / "run"), ExpenseLedger(tmp_path / "expenses"),
        )
        with pytest.raises(RunStoppedError, match="refused"):
            await engine.run()
        assert engine.result is None
        assert engine.ledger.records()[0]["status"] == "refused"
        assert all(e["kind"] != "run_completed" for e in engine.store.events())
