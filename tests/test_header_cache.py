"""Direct caching controls and the cost probe, with no live requests."""

import json
from dataclasses import replace
from decimal import Decimal

import httpx
import pytest

from experiments import cache_probe
from metacognitron import ExpenseLedger, ModelRequest, OpenAIProvider
from metacognitron.team import ModelRoutes, Settings


def responder(bodies):
    def respond(request):
        body = json.loads(request.content)
        bodies.append(body)
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "id": f"response_{len(bodies)}",
                "usage": {
                    "input_tokens": 1300,
                    "output_tokens": 6,
                    "input_tokens_details": {"cache_write_tokens": 1100, "cached_tokens": 0},
                },
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": "613724"}]}
                ],
            },
        )

    return httpx.MockTransport(respond)


async def test_cache_policy_is_opt_in_and_never_marks_the_changing_input(tmp_path, monkeypatch):
    monkeypatch.delenv("METACOGNITRON_ENV_FILE", raising=False)
    monkeypatch.delenv("METACOGNITRON_OPENAI_CACHE_HEADER_ONLY", raising=False)
    assert not Settings.load(tmp_path).openai_cache_header_only
    monkeypatch.setenv("METACOGNITRON_OPENAI_CACHE_HEADER_ONLY", "true")
    settings = replace(Settings.load(tmp_path), api_key="test", routing_policy="fixed")
    routes = ModelRoutes(settings)
    await routes.client.aclose()
    seen = []
    request = ModelRequest(
        "Static",
        [
            {"role": "user", "content": "Task"},
            {"role": "developer", "content": "Receipts change"},
        ],
        [],
        256,
        cache_probe.MODEL,
        web_search=True,
    )
    async with httpx.AsyncClient(transport=responder(seen)) as client:
        routes.client = client
        await routes.dispatch(request, "session", ExpenseLedger(tmp_path / "ledger.jsonl"))
        plain = OpenAIProvider("test", client=client)
        await plain.complete(request)
        await OpenAIProvider("test", client=client, cache_header_only=True).complete(
            replace(request, instructions="")
        )
    explicit, default, empty = seen
    assert explicit["prompt_cache_options"] == empty["prompt_cache_options"] == {"mode": "explicit"}
    assert explicit["input"][0] == {
        "role": "developer",
        "content": [
            {
                "type": "input_text",
                "text": "Static",
                "prompt_cache_breakpoint": {"mode": "explicit"},
            }
        ],
    }
    assert explicit["input"][1:] == default["input"][1:] == empty["input"] == request.input
    assert "prompt_cache_options" not in default
    assert "prompt_cache_breakpoint" not in json.dumps(empty)
    assert explicit["tools"] == default["tools"] and explicit["max_tool_calls"] == 1


async def test_header_probe_pairs_match_and_charge_a_single_budget(tmp_path):
    seen = []
    async with httpx.AsyncClient(transport=responder(seen)) as client:
        await cache_probe.compare(tmp_path, OpenAIProvider("test", client=client), headers=True)
    rows = list(map(json.loads, (tmp_path / "comparison.jsonl").read_text().splitlines()))
    assert len(rows) == len(seen) == 24
    assert {r["profile"] for r in rows} == {"economy", "archive", "team"}
    assert sum(Decimal(r["cost"]) for r in rows) < cache_probe.CAP
    for i in range(0, 24, 2):
        a, b = seen[i : i + 2]
        assert a["tools"] == b["tools"]
        assert a["input"][1:] == b["input"][1:]
        assert a["input"][-1]["type"] == "function_call_output"
        assert len(a["tools"]) == (16 if rows[i]["profile"] == "team" else 9)
        assert {rows[i]["policy"], rows[i + 1]["policy"]} == {"automatic", "header"}
        for j in (i, i + 1):
            assert ("prompt_cache_options" in seen[j]) == (rows[j]["policy"] == "header")
            assert rows[j]["writes"] == 1100
        records = a["input"][3]["content"].split("\n\n", 1)[1]
        assert records == json.dumps(json.loads(records), separators=(",", ":"))
        assert len(json.loads(records)) == rows[i]["step"] + 1
        assert json.loads(records)[-1]["outcome"] == "tool_action_completed"


async def test_shared_cap_stops_before_next_request(tmp_path, monkeypatch):
    seen = []
    async with httpx.AsyncClient(transport=responder(seen)) as client:
        cases = cache_probe.header_cases(tmp_path, ExpenseLedger(tmp_path / "dry.jsonl"))
        _, req, _, _ = await anext(cases)
        await cases.aclose()
        first = cache_probe.reserve(ExpenseLedger(tmp_path / "dry.jsonl"), req, Decimal(0))
        monkeypatch.setattr(cache_probe, "CAP", first + Decimal("0.001"))
        with pytest.raises(ValueError, match="reserve"):
            await cache_probe.compare(tmp_path, OpenAIProvider("test", client=client), headers=True)
    assert len(seen) == 1
