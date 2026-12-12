import asyncio
import json
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from metacognitron.swarm.api import create_app
from metacognitron.swarm.settings import Settings

SOL = "openai/gpt-6.2-sol"
LUNA = "openai/gpt-6-luna"
GOOGLE = "google/gemini-4-hydrogen"
SOURCE = "https://www.iana.org/help/example-domains"


def function(name, arguments):
    return {
        "type": "function_call",
        "call_id": str(uuid4()),
        "name": name,
        "arguments": json.dumps(arguments),
    }


def model_response(request, output):
    return httpx.Response(
        200,
        json={
            "id": f"resp_{uuid4().hex}",
            "model": request["model"],
            "status": "completed",
            "usage": {"input_tokens": 100, "output_tokens": 15},
            "output": output,
        },
    )


def message(text):
    return {
        "type": "message",
        "role": "assistant",
        "content": [
            {"type": "output_text", "text": text},
        ],
    }


async def connect(app, reply):
    swarm = app.state.swarm
    await swarm.provider.client.aclose()
    swarm.provider.client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def test_hosted_search_retention_and_run_options_survive_restart(tmp_path):
    settings = Settings(
        tmp_path / "project", tmp_path / "state", api_key="key", candidates=(SOL, LUNA)
    )
    app = create_app(settings)
    swarm = app.state.swarm
    requests = []
    result = f"Example domains are reserved for documentation. {SOURCE}"

    def reply(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["model"] == "gpt-6-luna"
        hosted = any(tool["type"] == "web_search" for tool in body["tools"])
        assert hosted == (len(requests) == 2)
        if len(requests) == 1:
            return model_response(
                body, [function("request_web_search", {"query": "IANA example domains"})]
            )
        if len(requests) == 2:
            return model_response(
                body,
                [
                    {
                        "type": "web_search_call",
                        "id": "ws_actual",
                        "status": "completed",
                        "action": {
                            "type": "search",
                            "queries": ["IANA example domains"],
                            "sources": [{"url": SOURCE, "title": "IANA Example Domains"}],
                        },
                    },
                    function("edit_context", {"content": result, "expected_revision": 1}),
                ],
            )
        if len(requests) == 3:
            return model_response(
                body,
                [
                    function("publish_context", {"key": "source", "text": result, "revision": 0}),
                ],
            )
        return model_response(body, [message(result)])

    client = await connect(app, reply)
    try:
        response = await client.post("/api/agents", json={"name": "Researcher"})
        agent_id = response.json()["id"]
        response = await client.post(
            f"/api/agents/{agent_id}/task",
            json={
                "text": "Look up a public source.",
                "model": LUNA,
                "web_search": True,
                "max_calls": 5,
                "max_cost_usd": "1.2",
            },
        )
        assert response.status_code == 200
        assert response.json()["run_options"] == {
            "model": LUNA,
            "web_search": True,
            "max_calls": 5,
            "max_cost_usd": "1.2",
        }
        await asyncio.wait_for(swarm.jobs[agent_id], timeout=5)
        assert swarm.get_agent(agent_id)["status"] == "completed"
        events = (await client.get("/api/state")).json()["events"]
        (search,) = [event for event in events if event["kind"] == "web.search"]
        search_charges = [
            Decimal(row["web_search_fee_usd"]) for row in swarm.ledger.records()
            if "web_search_fee_usd" in row
        ]
        assert search_charges == [Decimal("0.01")]
        assert search["payload"]["sources"][0]["url"] == SOURCE
        assert search["payload"]["queries"] == ["IANA example domains"]
        (edit,) = [event for event in events if event["kind"] == "context.edited"]
        assert (edit["payload"]["source_event_id"], edit["payload"]["source_match"]) == (
            search["id"],
            "url",
        )
        (share,) = [event for event in events if event["kind"] == "shared.write"]
        assert share["payload"]["source_event_id"] == search["id"]
        request = next(e for e in events if e["kind"] == "model.request" and e["id"] > edit["id"])
        assert request["payload"]["source_event_id"] == edit["id"]
        assert result in request["payload"]["excerpt"]
        for _ in range(110):
            swarm.emit("agent.message", agent_id, "Later event")
    finally:
        await client.aclose()
        await swarm.close()

    reopened = create_app(replace(settings, model=SOL))
    swarm = reopened.state.swarm
    client = await connect(reopened, reply)
    try:
        events = (await client.get("/api/state")).json()["events"]
        assert any(event["id"] == search["id"] for event in events)
        response = await client.post(
            f"/api/agents/{agent_id}/message",
            json={"text": "Confirm it.", "expected_run_id": swarm.get_agent(agent_id)["run_id"]},
        )
        assert response.status_code == 200
        await asyncio.wait_for(swarm.jobs[agent_id], timeout=5)
        assert len(requests) == 5
        assert swarm.engines[agent_id].limits.max_calls == 5
        assert str(swarm.engines[agent_id].limits.max_cost_usd) == "1.2"
        assert swarm.get_agent(agent_id)["status"] == "completed"
        events = (await client.get("/api/state")).json()["events"]
        assert [event["id"] for event in events if event["kind"] == "web.search"] == [search["id"]]
        assert len(swarm.ledger.records()) == 5
    finally:
        await client.aclose()
        await swarm.close()


async def test_task_rejects_unavailable_search_and_excess_limits_before_dispatch(tmp_path):
    settings = Settings(
        tmp_path / "project",
        tmp_path / "state",
        api_key="key",
        google_key="test",
        candidates=(SOL, GOOGLE),
    )
    app = create_app(settings)
    swarm = app.state.swarm

    def no_dispatch(_):
        pytest.fail("Invalid task must not contact a provider")

    client = await connect(app, no_dispatch)
    try:
        state = (await client.get("/api/state")).json()
        models = state["task_options"]["models"]
        assert models == [
            {"id": SOL, "route": "openai", "web_search": True},
            {"id": GOOGLE, "route": "google", "web_search": False},
        ]
        agent = (await client.post("/api/agents", json={"name": "Reader"})).json()
        for fields in [
            {"model": GOOGLE, "web_search": True},
            {"model": "unknown"},
            {"max_calls": settings.max_calls + 1},
            {"max_cost_usd": str(settings.agent_budget + 1)},
        ]:
            response = await client.post(
                f"/api/agents/{agent['id']}/task",
                json={
                    "text": "Find a source.",
                    **fields,
                },
            )
            assert response.status_code == 409
        assert swarm.get_agent(agent["id"])["status"] == "idle"
        assert not swarm.jobs
        assert not swarm.ledger.records()
    finally:
        await client.aclose()
        await swarm.close()


async def test_search_delegation_filters_worker_models_and_inherits_options(tmp_path):
    settings = Settings(
        tmp_path / "project",
        tmp_path / "state",
        api_key="key",
        google_key="test",
        candidates=(SOL, GOOGLE),
        model=LUNA,
    )
    app = create_app(settings)
    swarm = app.state.swarm
    calls = []

    def reply(request):
        assert request.url.path.endswith("/responses")
        body = json.loads(request.content)
        calls.append(body)
        assert not any(tool["type"] == "web_search" for tool in body["tools"])
        assert any(tool.get("name") == "request_web_search" for tool in body["tools"])
        if len(calls) == 1:
            return model_response(
                body,
                [function("delegate_task", {"name": "Worker", "task": "Find official evidence."})],
            )
        return model_response(body, [message("Done.")])

    client = await connect(app, reply)
    try:
        parent = (await client.post("/api/agents", json={"name": "Lead"})).json()
        response = await client.post(
            f"/api/agents/{parent['id']}/task",
            json={
                "text": "Delegate a research task.",
                "web_search": True,
                "max_calls": 7,
                "max_cost_usd": "0.20",
            },
        )
        assert response.status_code == 200
        await asyncio.wait_for(swarm.jobs[parent["id"]], timeout=5)
        (worker,) = [agent for agent in swarm.agents.values() if agent["parent"]]
        assert worker["run_options"] == {
            "model": SOL,
            "web_search": True,
            "max_calls": 7,
            "max_cost_usd": "0.20",
        }
        assert worker["status"] == "completed"
        assert any(body["model"] == "gpt-6.2-sol" for body in calls)
        assert not any(event["kind"] == "web.search" for event in swarm.records.events())
    finally:
        await client.aclose()
        await swarm.close()


@pytest.mark.parametrize(
    ("run_limit", "team_limit", "search", "block"),
    [
        ("0.50", "0.50", False, None),
        ("2", "10", True, None),
        ("0.50", "10", True, "run"),
        ("2", "0.50", True, "team"),
    ],
)
async def test_astra_search_reservation_uses_requested_tier(
    tmp_path, monkeypatch, run_limit, team_limit, search, block
):
    # Use the same offline byte count on machines with a tokenizer cache.
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "")
    settings = Settings(
        tmp_path / "project", tmp_path / "state", api_key="key",
        model="openai/gpt-6.3-astra", swarm_budget=Decimal(team_limit),
    )
    app = create_app(settings)
    swarm = app.state.swarm
    requests = []

    def reply(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["service_tier"] == "default"
        hosted = any(tool["type"] == "web_search" for tool in body["tools"])
        assert hosted == (search and len(requests) == 2)
        assert (swarm.reserved_usd > 1) == hosted
        if len(requests) == 1:
            action = function("read_team", {})
            if search:
                action = function("request_web_search", {"query": "team research"})
            result = model_response(body, [action]).json()
            result["usage"] = {
                "input_tokens": 6750,
                "input_tokens_details": {"cache_write_tokens": 6747},
                "output_tokens": 14,
            }
            return httpx.Response(200, json=result)
        return model_response(body, [message("Team checked.")])

    client = await connect(app, reply)
    try:
        atlas = swarm.create_agent("Atlas", "Builder")
        swarm.create_agent("Sage", "Researcher")
        swarm.create_agent("Relay", "Reviewer")
        response = await client.post(
            f"/api/agents/{atlas['id']}/task",
            json={
                "text": "Read the team roster and report which agents can help with research.",
                "web_search": True,
                "max_cost_usd": run_limit,
            },
        )
        assert response.status_code == 200
        await asyncio.wait_for(swarm.jobs[atlas["id"]], timeout=5)
        atlas = swarm.get_agent(atlas["id"])
        rows = swarm.ledger.records()
        assert Decimal(rows[0]["cost_usd"]) == Decimal("0.068054")
        assert "web_search_fee_usd" not in rows[0]
        assert swarm.reserved_usd == 0
        if block:
            assert atlas["status"] == "blocked"
            assert len(rows) == len(requests) == 1
            assert f"{block} cost limit leaves $0.431946" in atlas["error"]
            assert "for possible web search" in atlas["error"]
        else:
            assert atlas["status"] == "completed"
            assert len(rows) == len(requests) == 2
    finally:
        await client.aclose()
        await swarm.close()
