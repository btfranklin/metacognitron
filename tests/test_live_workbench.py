import asyncio
import json
from dataclasses import replace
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
        assert any(tool["type"] == "web_search" for tool in body["tools"])
        if len(requests) == 1:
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
        if len(requests) == 2:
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
            f"/api/agents/{agent_id}/message", json={"text": "Confirm it."}
        )
        assert response.status_code == 200
        await asyncio.wait_for(swarm.jobs[agent_id], timeout=5)
        assert len(requests) == 4
        assert swarm.engines[agent_id].limits.max_calls == 5
        assert str(swarm.engines[agent_id].limits.max_cost_usd) == "1.2"
        assert swarm.get_agent(agent_id)["status"] == "completed"
        events = (await client.get("/api/state")).json()["events"]
        assert [event["id"] for event in events if event["kind"] == "web.search"] == [search["id"]]
        assert len(swarm.ledger.records()) == 4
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
        assert any(tool["type"] == "web_search" for tool in body["tools"])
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
                "max_cost_usd": "1.5",
            },
        )
        assert response.status_code == 200
        await asyncio.wait_for(swarm.jobs[parent["id"]], timeout=5)
        (worker,) = [agent for agent in swarm.agents.values() if agent["parent"]]
        assert worker["run_options"] == {
            "model": SOL,
            "web_search": True,
            "max_calls": 7,
            "max_cost_usd": "1.5",
        }
        assert worker["status"] == "completed"
        assert any(body["model"] == "gpt-6.2-sol" for body in calls)
        assert not any(event["kind"] == "web.search" for event in swarm.records.events())
    finally:
        await client.aclose()
        await swarm.close()
