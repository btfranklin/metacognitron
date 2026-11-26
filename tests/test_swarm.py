import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from clm import ModelReply, ToolCall, Usage
from clm_swarm.api import create_app
from clm_swarm.settings import Settings
from clm_swarm.swarm import Swarm


class ScriptProvider:
    def __init__(self, actions=None):
        self.actions = list(actions or [])
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        action = self.actions.pop(0) if self.actions else None
        if callable(action):
            action = await action(request)
        return ModelReply(
            str(uuid4()),
            "Task complete" if action is None else "",
            action or [],
            Usage(100, 20),
            [],
            "gpt-6-luna",
        )


def settings(tmp_path: Path, **kwargs):
    return Settings(workspace=tmp_path / "project", state_dir=tmp_path / "state", **kwargs)


async def finish(swarm, agent_id):
    await asyncio.wait_for(swarm.jobs[agent_id], 10)


@pytest.mark.asyncio
async def test_coding_task_flows_through_api_artifacts_and_costs(tmp_path):
    provider = ScriptProvider(
        [
            [
                ToolCall(
                    "write",
                    "write_file",
                    {"path": "answer.py", "content": "answer = 42\n", "expected": ""},
                )
            ],
            [
                ToolCall(
                    "share",
                    "publish_context",
                    {"key": "answer", "text": "answer.py is ready", "revision": 0},
                )
            ],
        ]
    )
    app = create_app(settings(tmp_path), provider)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            agent = (await client.post("/api/agents", json={"name": "Atlas"})).json()
            task = await client.post(
                f"/api/agents/{agent['id']}/task", json={"text": "Create answer"}
            )
            assert task.status_code == 200
            await finish(app.state.swarm, agent["id"])
            state = (await client.get("/api/state")).json()
            assert state["agents"][0]["status"] == "completed"
            assert (tmp_path / "project" / "answer.py").read_text() == "answer = 42\n"
            assert state["shared"][0]["owner"] == agent["id"]
            assert state["expenses"]["calls"] == 3
            context = (await client.get(f"/api/agents/{agent['id']}/context")).json()
            assert "Create answer" in context["protected"]
            assert "write_file" in context["working"]
            assert context["artifacts"]
            saved = (
                await client.get(f"/api/agents/{agent['id']}/artifacts/" + context["artifacts"][0])
            ).json()
            assert saved["text"]
            csv = await client.get("/api/expenses.csv")
            assert "cost_usd" in csv.text and "gpt-6-luna" in csv.text
            assert any(event["kind"] == "workspace.write" for event in state["events"])


@pytest.mark.asyncio
async def test_steering_and_pause_reach_the_next_request(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(request):
        entered.set()
        await release.wait()
        return [ToolCall("read", "list_files", {"glob": ""})]

    provider = ScriptProvider([slow])
    swarm = Swarm(settings(tmp_path), provider)
    agent = swarm.create_agent("Atlas", "Builder")
    swarm.start_task(agent["id"], "Inspect project")
    await asyncio.wait_for(entered.wait(), 5)
    swarm.control(agent["id"], "pause")
    swarm.send_user_message(agent["id"], "Keep the value 73841 exactly.")
    release.set()
    await asyncio.sleep(0.03)
    assert len(provider.requests) == 1
    swarm.control(agent["id"], "resume")
    await finish(swarm, agent["id"])
    assert "73841" in json.dumps(provider.requests[1].input)
    assert agent["status"] == "completed"
    await swarm.close()


@pytest.mark.asyncio
async def test_restart_restores_completed_state_without_replaying(tmp_path):
    config = settings(tmp_path)
    swarm = Swarm(config, ScriptProvider())
    agent = swarm.create_agent("Atlas", "Builder")
    swarm.start_task(agent["id"], "Inspect project")
    await finish(swarm, agent["id"])
    await swarm.close()
    provider = ScriptProvider()
    recovered = Swarm(config, provider)
    assert recovered.get_agent(agent["id"])["status"] == "completed"
    assert recovered.ledger.summary()["calls"] == 1
    assert recovered.context(agent["id"])["protected"]
    assert not provider.requests
    await recovered.close()


@pytest.mark.asyncio
async def test_api_rejects_foreign_origin_and_workspace_change_while_running(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(request):
        entered.set()
        await release.wait()
        return None

    provider = ScriptProvider([slow])
    app = create_app(settings(tmp_path), provider)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            rejected = await client.post(
                "/api/agents", json={"name": "A"}, headers={"origin": "https://outside.example"}
            )
            assert rejected.status_code == 403
            agent = (await client.post("/api/agents", json={"name": "A"})).json()
            await client.post(f"/api/agents/{agent['id']}/task", json={"text": "Inspect"})
            await asyncio.wait_for(entered.wait(), 5)
            rejected = await client.post(
                "/api/workspace", json={"path": str(tmp_path), "allow_shell": False}
            )
            assert rejected.status_code == 409
            release.set()
            await finish(app.state.swarm, agent["id"])
