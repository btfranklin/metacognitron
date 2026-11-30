"""Task authority, startup expenses, and evidence across agent reuse."""

import asyncio
import json
import sqlite3
from uuid import uuid4

import pytest

from metacognitron.core import Engine, ModelReply, RunStore, ToolCall, Usage
from metacognitron.core.provider import ToolRejectedError
from metacognitron.swarm.settings import Settings
from metacognitron.swarm.swarm import Swarm
from metacognitron.swarm.tools import CodingTools


class Provider:
    def __init__(self, first_calls=()):
        self.first_calls = list(first_calls)
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        calls = self.first_calls if len(self.requests) == 1 else []
        return ModelReply(str(uuid4()), "done", calls, Usage(100, 20), [], request.model)


def settings(tmp_path, **values):
    return Settings(workspace=tmp_path / "project", state_dir=tmp_path / "state", **values)


async def finish(swarm, agent_id):
    await asyncio.wait_for(swarm.jobs[agent_id], 5)


@pytest.mark.parametrize("status", ["blocked", "cancelled"])
@pytest.mark.asyncio
async def test_new_task_does_not_inherit_stopped_task_corrections(tmp_path, status):
    provider = Provider([ToolCall("read", "list_files", {"glob": ""})])
    swarm = Swarm(settings(tmp_path, max_calls=1), provider)
    agent = swarm.create_agent("Agent", "Builder")
    swarm.start_task(agent["id"], "Task A")
    await finish(swarm, agent["id"])
    assert agent["status"] == "blocked"
    if status == "cancelled":
        swarm.control(agent["id"], "cancel")
    correction = "For Task A use only red files."
    swarm.send_user_message(agent["id"], correction)
    swarm.start_task(agent["id"], "Task B is unrelated")
    await finish(swarm, agent["id"])
    assert correction not in json.dumps(provider.requests[-1].input)
    assert any(message["text"] == correction for message in agent["messages"])
    await swarm.close()


@pytest.mark.asyncio
async def test_idle_correction_reaches_first_assignment(tmp_path):
    provider = Provider()
    swarm = Swarm(settings(tmp_path), provider)
    agent = swarm.create_agent("Agent", "Builder")
    swarm.send_user_message(agent["id"], "Keep exact value 71529.")
    swarm.start_task(agent["id"], "First task")
    await finish(swarm, agent["id"])
    assert "71529" in swarm.engines[agent["id"]].context.protected_text
    assert "71529" in json.dumps(provider.requests[0].input)
    await swarm.close()


@pytest.mark.asyncio
async def test_completed_task_continuation_keeps_its_run_and_new_correction(tmp_path):
    provider = Provider()
    swarm = Swarm(settings(tmp_path), provider)
    agent = swarm.create_agent("Agent", "Builder")
    swarm.start_task(agent["id"], "First task")
    await finish(swarm, agent["id"])
    run_id = agent["run_id"]
    swarm.send_user_message(agent["id"], "Also check exact value 78231.")
    await finish(swarm, agent["id"])
    assert agent["run_id"] == run_id
    assert agent["calls"] == 2
    assert "78231" in json.dumps(provider.requests[-1].input)
    await swarm.close()


@pytest.mark.parametrize("boundary", ["pause", "workspace_lock"])
@pytest.mark.asyncio
async def test_correction_while_tool_waits_prevents_the_write(tmp_path, boundary):
    provider = Provider(
        [
            ToolCall(
                "write", "write_file", {"path": "forbidden.txt", "content": "old", "expected": ""}
            )
        ]
    )
    swarm = Swarm(settings(tmp_path), provider)
    agent = swarm.create_agent("Agent", "Builder")
    if boundary == "workspace_lock":
        await swarm.workspace_lock.acquire()
    swarm.start_task(agent["id"], "Write forbidden.txt")
    engine = swarm.engines[agent["id"]]
    started = asyncio.Event()
    callback = engine.on_event

    def on_event(kind, payload):
        callback(kind, payload)
        if kind == "tool_action_started":
            if boundary == "pause":
                swarm.control(agent["id"], "pause")
            started.set()

    engine.on_event = on_event
    await asyncio.wait_for(started.wait(), 5)
    swarm.send_user_message(agent["id"], "Do not write forbidden.txt.")
    if boundary == "pause":
        swarm.control(agent["id"], "resume")
    else:
        swarm.workspace_lock.release()
    await finish(swarm, agent["id"])
    assert not (swarm.settings.workspace / "forbidden.txt").exists()
    assert agent["status"] == "completed"
    assert "Do not write forbidden.txt." in json.dumps(provider.requests[-1].input)
    assert any(event["kind"] == "tool_action_rejected" for event in engine.store.events())
    await swarm.close()


@pytest.mark.parametrize("usage_saved", [False, True])
@pytest.mark.asyncio
async def test_startup_reconciles_old_run_before_another_agent_spends(tmp_path, usage_saved):
    config = settings(tmp_path)
    original = Swarm(config, Provider())
    owner = original.create_agent("Owner", "Builder")
    run_id = str(uuid4())
    store = RunStore(config.state_dir / "runs" / run_id)
    engine = Engine(run_id, owner["id"], "Old task", Provider(), store, original.ledger, None)
    await engine.checkpoint()
    store.append("model_request", {"request_id": f"{run_id}:1", "model": config.model})
    if usage_saved:
        original.ledger.record(
            run_id,
            owner["id"],
            ModelReply("saved", "done", [], Usage(100, 20), [], config.model),
            request_id=f"{run_id}:1",
        )
    # The old run is no longer the agent's current run. Startup must still find it.
    await original.close()
    provider = Provider()
    recovered = Swarm(config, provider)
    assert recovered.ledger.summary()["unpriced_calls"] == (0 if usage_saved else 1)
    agent = recovered.create_agent("New", "Builder")
    recovered.start_task(agent["id"], "New task")
    await finish(recovered, agent["id"])
    assert len(provider.requests) == (1 if usage_saved else 0)
    assert agent["status"] == ("completed" if usage_saved else "blocked")
    await recovered.close()


@pytest.mark.asyncio
async def test_shared_evidence_remains_readable_after_author_reuse(tmp_path):
    config = settings(tmp_path)
    swarm = Swarm(config, Provider())
    author = swarm.create_agent("Author", "Builder")
    reader = swarm.create_agent("Reader", "Reviewer")
    for agent in (author, reader):
        swarm.start_task(agent["id"], "First task")
        await finish(swarm, agent["id"])
    old_run = author["run_id"]
    reference = swarm.engines[author["id"]].store.save_artifact("Evidence 81642")
    entry = json.loads(
        await CodingTools(swarm, author["id"]).execute(
            "publish_context", {"key": "evidence", "text": reference, "revision": 0}, "publish"
        )
    )
    assert entry["run_id"] == old_run
    swarm.start_task(author["id"], "Second unrelated task")
    await finish(swarm, author["id"])
    assert author["run_id"] != old_run
    arguments = {
        "agent_id": author["id"],
        "run_id": entry["run_id"],
        "reference": reference,
        "offset": 0,
        "limit": 12000,
    }
    tools = CodingTools(swarm, reader["id"])
    result = await tools.execute("read_agent_artifact", arguments, "import")
    assert "81642" in result
    assert swarm.engines[reader["id"]].store.read_artifact(reference) == "Evidence 81642"
    with pytest.raises(ToolRejectedError, match="different agent"):
        await tools.execute("read_agent_artifact", {**arguments, "agent_id": reader["id"]}, "wrong")
    with pytest.raises(ToolRejectedError, match="saved run ID"):
        await tools.execute("read_agent_artifact", {**arguments, "run_id": "../outside"}, "outside")
    await swarm.close()


def test_existing_shared_notes_keep_unknown_source_run(tmp_path):
    from metacognitron.swarm.records import Records

    path = tmp_path / "swarm.sqlite"
    with sqlite3.connect(path) as database:
        database.execute(
            "CREATE TABLE shared (key TEXT PRIMARY KEY, text TEXT NOT NULL, "
            "owner TEXT NOT NULL, revision INTEGER)"
        )
        database.execute("INSERT INTO shared VALUES (?,?,?,?)", ("proof", "original", "a", 3))
    records = Records(path)
    try:
        assert records.shared() == [
            {"key": "proof", "text": "original", "owner": "a", "revision": 3, "run_id": None}
        ]
        records.share("proof", "current", "a", 3, run_id="new-run")
        assert records.shared()[0]["run_id"] == "new-run"
    finally:
        records.close()
