import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from metacognitron.core import ModelReply, ToolCall, Usage
from metacognitron.swarm.api import create_app
from metacognitron.swarm.settings import Settings
from metacognitron.swarm.swarm import Swarm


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
    assert swarm.get_agent(agent["id"])["status"] == "completed"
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
@pytest.mark.parametrize(
    ("origin", "expected_status"),
    [
        pytest.param("http://localhost:invalid", 403, id="invalid-port"),
        pytest.param("http://[::1", 403, id="malformed-origin"),
        pytest.param("http://localhost:8000", 201, id="same-port"),
        pytest.param("http://localhost:5173", 201, id="development-port"),
    ],
)
async def test_api_checks_control_request_origin(tmp_path, origin, expected_status):
    app = create_app(settings(tmp_path), ScriptProvider())
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://testserver:8000",
        ) as client:
            response = await client.post(
                "/api/agents", json={"name": "A"}, headers={"origin": origin}
            )

    assert response.status_code == expected_status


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


@pytest.mark.asyncio
async def test_imported_team_can_share_host_evidence_without_workspace_access(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "empty-cache"))
    writes = {"path": "forbidden.py", "content": "x", "expected": ""}
    provider = ScriptProvider(
        [
            [ToolCall("lookup", "recall", {}), ToolCall("forbidden", "write_file", writes)],
            [
                ToolCall(
                    "share", "publish_context", {"key": "note", "text": "Found Ada.", "revision": 0}
                )
            ],
        ]
    )
    calls = []

    class Recall:
        def __init__(self, agent_id):
            self.agent_id = agent_id

        def definitions(self):
            return [
                {
                    "type": "function",
                    "name": "recall",
                    "description": "Find a note.",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "additionalProperties": False,
                        "required": [],
                    },
                    "strict": True,
                }
            ]

        async def execute(self, name, arguments, call_id):
            calls.append((self.agent_id, name, call_id))
            return "Ada"

    config = settings(tmp_path, allow_shell=True)
    swarm = Swarm(config, provider, tools_for_agent=Recall, instructions="Cite the source note.")
    try:
        agent = swarm.create_agent("Reader", "Researcher")
        result = await swarm.run_task(agent["id"], "Find Ada's note and share the result.")
        assert result.status == "completed"
        assert result.output == "Task complete"
        assert calls == [(agent["id"], "recall", "lookup")]
        assert swarm.records.shared()[0]["text"] == "Found Ada."
        assert not config.workspace.exists()
        for request in provider.requests:
            names = {tool["name"] for tool in request.tools}
            assert {"recall", "edit_context", "publish_context", "delegate_task"} <= names
            assert names.isdisjoint({"write_file", "list_files", "run_command"})
            assert "Cite the source note." in request.instructions
            assert "coding agent" not in request.instructions
    finally:
        await swarm.close()


@pytest.mark.asyncio
async def test_workbench_evidence_matches_edit_and_next_request(tmp_path):
    old = "Common prefix " * 60 + "west edge"
    new = old.replace("west edge", "east edge")
    provider = ScriptProvider([
        [ToolCall("list", "list_files", {"glob": ""})],
        [ToolCall("first", "edit_context", {"content": old, "expected_revision": 1})],
        [ToolCall("second", "edit_context", {"content": new, "expected_revision": 2})],
    ])
    swarm = Swarm(settings(tmp_path), provider)
    try:
        agent = swarm.create_agent("Sage", "Researcher")
        result = await swarm.run_task(agent["id"], "Protected instruction: inspect the files.")
        assert result.status == "completed"
        events = swarm.state()["events"]
        edits = [e["payload"] for e in events if e["kind"] == "context.edited"]
        requests = [e["payload"] for e in events if e["kind"] == "model.request"]
        tool = next(e["payload"] for e in events if e["kind"] == "tool.completed")
        assert tool["tool"] == "list_files" and tool["artifact"]
        assert all(p["run_id"] == result.run_id for p in [tool, *edits, *requests])
        assert edits[-1]["before"].endswith("west edge")
        assert edits[-1]["after"].endswith("east edge")
        assert len(edits[-1]["after"]) <= 480
        assert requests[-1]["revision"] == edits[-1]["revision"]
        assert requests[-1]["excerpt"] == edits[-1]["after"]
        assert requests[-1]["excerpt"] in json.dumps(provider.requests[-1].input)
        assert requests[0]["excerpt"] == ""
        assert "Protected instruction" not in json.dumps(requests)
    finally:
        await swarm.close()
