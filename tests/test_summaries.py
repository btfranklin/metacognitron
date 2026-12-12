"""Exercise observer summaries through the local workbench with an offline transport."""

import asyncio
import json
from contextlib import asynccontextmanager
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from metacognitron.swarm import summaries
from metacognitron.swarm.api import create_app
from metacognitron.swarm.settings import Settings

LUNA = "openai/gpt-6-luna"
ENABLE = {"enabled": True, "model": LUNA, "max_cost_usd": "0.10"}


def response(text):
    return httpx.Response(
        200,
        json={
            "id": str(uuid4()),
            "status": "completed",
            "usage": {"input_tokens": 100, "output_tokens": 10},
            "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
        },
    )


def report(data):
    event = data["events"][0]
    return {
        "text": "Atlas completed the task.",
        "event_ids": [event["id"]],
        "agent_updates": [{
            "agent_id": event["agent_id"], "text": "Answered.", "event_ids": [event["id"]],
        }],
    }


@asynccontextmanager
async def workbench(tmp_path, summarize):
    config = Settings(tmp_path / "workspace", tmp_path / "state", api_key="local-test-key")
    app = create_app(config)
    swarm = app.state.swarm
    sent = []

    async def handle(request):
        body = json.loads(request.content)
        if body["tools"]:
            return response("Finished.")
        sent.append(body)
        data = json.loads(body["input"][-1]["content"])
        return await summarize(data)

    await swarm.provider.client.aclose()
    swarm.provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            yield swarm, client, sent
    finally:
        await swarm.close()


async def task(swarm, text="Answer the question"):
    agent = swarm.create_agent("Atlas", "Reader")
    result = await swarm.run_task(agent["id"], text)
    assert result.status == "completed"
    return swarm.get_agent(agent["id"]), f"/api/missions/{result.run_id}/summary"


async def valid(data):
    return response(json.dumps(report(data)))


async def test_summary_opt_in_scoped_evidence_and_separate_charges(tmp_path):
    async with workbench(tmp_path, valid) as (swarm, client, sent):
        await task(swarm, "another mission")
        agent, url = await task(swarm, "Read the file. Password: do-not-forward")
        swarm.emit("context.edited", agent["id"], "Updated", {
            "run_id": agent["run_id"], "change": "added", "added": "local-test-key",
            "working": "full working document", "removed": "authorization: hidden-token",
        })
        swarm.emit("tool.completed", agent["id"], "Read file", {
            "run_id": agent["run_id"], "tool": "read_file", "result": "full file text",
        })
        previous = swarm.ledger.records()
        assert not (await client.post(url, json={})).json()["enabled"]
        for invalid in (
            {"enabled": True},
            {**ENABLE, "model": "openrouter/auto-code"},
            {**ENABLE, "model": "unknown"},
        ):
            assert (await client.put(url, json=invalid)).status_code == 409
        assert (await client.put(url, json=ENABLE)).json()["enabled"]
        assert not sent
        view = (await client.post(url, json={})).json()
        assert view["summary"]["agent_updates"][0]["agent_id"] == agent["id"]
        assert view["summary"]["event_id"] == view["summary"]["event_ids"][0]
        assert Decimal(view["spent_usd"]) > 0
        assert swarm.ledger.records() == previous
        expenses = (await client.get("/api/summary-expenses")).json()
        assert expenses["records"][0]["kind"] == "summary"
        all_expenses = (await client.get("/api/expenses")).json()
        assert all_expenses["summary"] == swarm.ledger.summary()
        assert all_expenses["records"] == previous
        assert all_expenses["summary_expenses"] == {
            "summary": expenses["summary"], "records": expenses["records"],
        }
        assert all_expenses["combined_usd"] == expenses["combined_usd"]
        recent = (await client.get("/api/expenses?limit=1")).json()
        assert recent == {**all_expenses, "records": previous[-1:]}
        totals_only = (await client.get("/api/expenses?limit=0")).json()
        assert totals_only == {
            **all_expenses, "records": [],
            "summary_expenses": {"summary": expenses["summary"], "records": []},
        }
        assert (await client.get("/api/expenses?limit=201")).status_code == 422
        assert Decimal(expenses["combined_usd"]) == (
            Decimal(swarm.ledger.summary()["total_usd"]) + Decimal(view["spent_usd"])
        )
        assert len(sent) == 1 and sent[0]["model"] == "gpt-6-luna"
        assert sent[0]["tools"] == []
        for private in (
            "another mission", "do-not-forward", "full working document",
            "full file text", "local-test-key", "hidden-token",
        ):
            assert private not in json.dumps(sent)

    async with workbench(tmp_path, valid) as (swarm, client, sent):
        assert (await client.get(url)).json() == view
        assert (await client.post(url, json={})).json() == view
        disabled = (await client.put(url, json={"enabled": False})).json()
        assert not disabled["enabled"] and not disabled["summary"]
        assert disabled["spent_usd"] == view["spent_usd"]
        assert not sent


async def test_two_tabs_stale_response_and_significance(tmp_path, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    now = 100.0
    monkeypatch.setattr(summaries, "time", lambda: now)

    async def slow(data):
        started.set()
        await release.wait()
        return await valid(data)

    async with workbench(tmp_path, slow) as (swarm, client, sent):
        agent, url = await task(swarm)
        await client.put(url, json=ENABLE)
        updates: asyncio.Queue = asyncio.Queue()
        swarm.queues.add(updates)
        refresh = asyncio.create_task(client.post(url, json={}))
        await asyncio.wait_for(started.wait(), timeout=3)
        pending_event = updates.get_nowait()
        assert pending_event["type"] == "state"
        assert pending_event["data"]["summary_expense_revision"] == 1
        pending = (await client.get("/api/expenses")).json()
        assert pending["combined_usd"] is None
        assert pending["summary_expenses"]["summary"]["calls"] == 0
        assert (await client.post(url, json={})).json()["summary"] is None
        swarm.emit("agent.woken", agent["id"], "Continued", {"run_id": agent["run_id"]})
        assert updates.get_nowait()["type"] == "activity"
        assert updates.get_nowait()["type"] == "state"
        release.set()
        assert (await refresh).json()["summary"] is None
        completed_event = updates.get_nowait()
        assert completed_event["type"] == "state"
        assert completed_event["data"]["summary_expense_revision"] == 2
        completed = (await client.get("/api/expenses")).json()
        assert completed["combined_usd"] is not None
        assert completed["summary_expenses"]["summary"]["calls"] == 1
        swarm.queues.discard(updates)
        now += 29
        assert (await client.post(url, json={})).json()["summary"] is None
        assert len(sent) == 1
        now += 1
        view = (await client.post(url, json={})).json()
        assert view["summary"]["text"] and len(sent) == 2
        all_charges = (await client.get("/api/expenses")).json()
        recent_charges = (await client.get("/api/expenses?limit=1")).json()
        assert all_charges["combined_usd"] == recent_charges["combined_usd"]
        recent_summaries = recent_charges["summary_expenses"]
        assert recent_summaries["summary"]["calls"] == 2
        assert recent_summaries["records"] == all_charges["summary_expenses"]["records"][-1:]
        now += 60
        swarm.emit("model.reply", agent["id"], "New reply", {"run_id": agent["run_id"]})
        assert (await client.post(url, json={})).json() == view
        assert len(sent) == 2


@pytest.mark.parametrize("invalid", ["wrong_event", "wrong_agent", "unavailable"])
async def test_summary_fails_closed_without_stopping_agent_work(tmp_path, invalid):
    async def bad(data):
        result = report(data)
        if invalid == "unavailable":
            return httpx.Response(503)
        if invalid == "wrong_event":
            result["event_ids"] = [-1]
        else:
            result["agent_updates"][0]["agent_id"] = str(uuid4())
        return response(json.dumps(result))

    async with workbench(tmp_path, bad) as (swarm, client, sent):
        agent, url = await task(swarm)
        await client.put(url, json={**ENABLE, "max_cost_usd": "0.00001"})
        limited = (await client.post(url, json={})).json()
        assert "budget" in limited["notice"] and not sent
        await client.put(url, json=ENABLE)
        view = (await client.post(url, json={})).json()
        assert not view["summary"] and view["notice"]
        assert view["unpriced_calls"] == int(invalid == "unavailable")
        assert len(sent) == 1
        if invalid == "unavailable":
            assert (await client.get("/api/summary-expenses")).json()["combined_usd"] is None
            charges = (await client.get("/api/expenses")).json()
            assert charges["combined_usd"] is None
            assert charges["summary_expenses"]["records"][0]["cost_usd"] is None
        again = await swarm.run_task(agent["id"], "Continue")
        assert again.status == "completed"


async def test_interruption_blocks_only_this_summary_budget(tmp_path):
    async with workbench(tmp_path, valid) as (swarm, client, sent):
        agent, url = await task(swarm)
        await client.put(url, json=ENABLE)
        key = "summary:" + agent["run_id"]
        state = json.loads(swarm.records.setting(key))
        swarm.records.setting(key, json.dumps({**state, "pending": "lost-receipt"}))

    async with workbench(tmp_path, valid) as (swarm, client, sent):
        expenses = (await client.get("/api/summary-expenses")).json()
        assert expenses["summary"]["unpriced_calls"] == 1
        assert expenses["combined_usd"] is None
        stopped = (await client.post(url, json={})).json()
        assert "unknown" in stopped["notice"] and not sent
        _, other = await task(swarm)
        await client.put(other, json=ENABLE)
        assert (await client.post(other, json={})).json()["summary"]
        assert len(sent) == 1


async def test_change_of_provider_requires_new_opt_in(tmp_path):
    async with workbench(tmp_path, valid) as (swarm, client, sent):
        _, url = await task(swarm)
        await client.put(url, json=ENABLE)
        swarm.provider.settings.openrouter_key = "other-provider"
        swarm.provider.keys["openai"] = ""
        result = (await client.post(url, json={})).json()
        assert not sent and "route changed" in result["notice"]


async def test_disable_while_request_is_in_flight(tmp_path):
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(data):
        started.set()
        await release.wait()
        return await valid(data)

    async with workbench(tmp_path, slow) as (swarm, client, sent):
        _, url = await task(swarm)
        await client.put(url, json=ENABLE)
        refresh = asyncio.create_task(client.post(url, json={}))
        await asyncio.wait_for(started.wait(), timeout=3)
        await client.put(url, json={"enabled": False})
        release.set()
        result = (await refresh).json()
        assert not result["enabled"] and not result["summary"]
        assert Decimal(result["spent_usd"]) > 0
        assert len(sent) == 1
