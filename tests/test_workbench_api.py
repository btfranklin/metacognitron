"""Run-bound controls use the run the workbench displayed."""

import asyncio
from uuid import uuid4

import httpx
import pytest

from metacognitron.core import ModelReply, Usage
from metacognitron.swarm.api import create_app
from metacognitron.swarm.settings import Settings


@pytest.mark.parametrize(("route", "body"), [
    ("message", {"text": "Correct the first task."}),
    ("control", {"action": "pause"}),
    ("control", {"action": "resume"}),
    ("control", {"action": "cancel"}),
])
async def test_run_actions_reject_missing_or_stale_run_ids(tmp_path, route, body):
    entered, release = asyncio.Event(), asyncio.Event()

    class Provider:
        async def complete(self, request):
            if "Second task" in str(request.input):
                entered.set()
                await release.wait()
            return ModelReply(str(uuid4()), "Done.", [], Usage(10, 5), [], "gpt-6-luna")

    config = Settings(tmp_path / "project", tmp_path / "state")
    app = create_app(config, provider=Provider())
    swarm = app.state.swarm
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver",
    ) as client:
        agent_id = (await client.post("/api/agents", json={"name": "Atlas"})).json()["id"]
        base = f"/api/agents/{agent_id}"
        first = (await client.post(f"{base}/task", json={"text": "First task"})).json()
        await asyncio.wait_for(swarm.jobs[agent_id], 5)
        second = (await client.post(f"{base}/task", json={"text": "Second task"})).json()
        await asyncio.wait_for(entered.wait(), 5)
        if body.get("action") == "resume":
            paused = await client.post(
                f"{base}/control", json={"action": "pause", "expected_run_id": second["run_id"]},
            )
            assert paused.json()["status"] == "paused"

        before = (await client.get("/api/state")).json()
        assert (await client.post(f"{base}/{route}", json=body)).status_code == 422
        for stale_id in (first["run_id"], None):
            rejected = await client.post(
                f"{base}/{route}", json={**body, "expected_run_id": stale_id},
            )
            assert rejected.status_code == 409
            assert "run changed" in rejected.json()["detail"]
        assert (await client.get("/api/state")).json() == before

        current = await client.post(
            f"{base}/{route}", json={**body, "expected_run_id": second["run_id"]},
        )
        assert current.status_code == 200
        assert current.json()["run_id"] == second["run_id"]
        release.set()


async def test_idle_agent_accepts_message_with_explicit_null_run_id(tmp_path):
    config = Settings(tmp_path / "project", tmp_path / "state")
    app = create_app(config, use_configured_provider=False)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver",
    ) as client:
        agent = (await client.post("/api/agents", json={"name": "Atlas"})).json()
        url = f"/api/agents/{agent['id']}/message"
        assert (await client.post(
            url, json={"text": "For later.", "expected_run_id": "earlier-run"},
        )).status_code == 409
        current = await client.post(
            url, json={"text": "For later.", "expected_run_id": None},
        )
        assert current.status_code == 200
        assert current.json()["pending_user_messages"] == ["For later."]
