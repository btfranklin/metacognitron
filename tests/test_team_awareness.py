"""Team state, delegation, and cross-agent observations."""

import asyncio
import json
from uuid import uuid4

import pytest

from metacognitron.core import ModelReply, ToolCall, Usage
from metacognitron.core.provider import ToolRejectedError
from metacognitron.swarm.settings import Settings
from metacognitron.swarm.swarm import Swarm
from metacognitron.swarm.tools import CodingTools


def reply(calls=(), text=""):
    return ModelReply(str(uuid4()), text, list(calls), Usage(100, 20), [], "gpt-6-luna")


class ScriptProvider:
    def __init__(self, callback):
        self.callback = callback
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return await self.callback(request, len(self.requests))


def make_swarm(tmp_path, provider):
    return Swarm(Settings(workspace=tmp_path / "project", state_dir=tmp_path / "state"), provider)


@pytest.mark.asyncio
async def test_team_tool_reports_bounded_state_and_shared_notes(tmp_path):
    async def complete(request, call):
        return reply(text="done")

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    lead = swarm.create_agent("Lead", "Coordinator")
    peer = swarm.create_agent("Peer", "Reviewer")
    swarm._agent(lead["id"]).current.update(
        task="Review the change", parent=None, run_id="run-lead"
    )
    swarm._agent(peer["id"]).current.update(
        task="Check the parser", parent=lead["id"], run_id="run-peer"
    )
    swarm.records.share("finding", "Parser accepts empty input", peer["id"], 0)

    team = swarm.team(lead["id"])

    assert team["self"]["id"] == lead["id"]
    assert {item["id"] for item in team["agents"]} == {lead["id"], peer["id"]}
    peer_view = next(item for item in team["agents"] if item["id"] == peer["id"])
    assert {
        key: peer_view[key]
        for key in ("id", "name", "role", "status", "available", "task", "parent", "run_id")
    } == {
        "id": peer["id"],
        "name": "Peer",
        "role": "Reviewer",
        "status": "idle",
        "available": True,
        "task": "Check the parser",
        "parent": lead["id"],
        "run_id": "run-peer",
    }
    assert "Parser accepts empty input" in json.dumps(team["shared"])
    assert len(json.dumps(team["shared"])) <= 12000
    await swarm.close()


@pytest.mark.asyncio
async def test_team_snapshot_reaches_requests_and_peer_message_keeps_lower_authority(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()

    async def complete(request, call):
        if call == 1:
            assert "Parser accepts empty input" in json.dumps(request.input)
            entered.set()
            await release.wait()
            return reply([ToolCall("read", "list_files", {"glob": ""})])
        serialized = json.dumps(request.input)
        assert "peer says preserve 46192" in serialized
        assert "Parser now rejects empty input" in serialized
        assert "Parser accepts empty input" not in serialized
        assert "New teammate" in serialized
        return reply(text="done")

    provider = ScriptProvider(complete)
    swarm = make_swarm(tmp_path, provider)
    coordinator = swarm.create_agent("Coordinator", "Builder")
    target = swarm.create_agent("Worker", "Builder")
    swarm.records.share("finding", "Parser accepts empty input", coordinator["id"], 0)
    swarm.start_task(target["id"], "Inspect the project")
    await asyncio.wait_for(entered.wait(), 5)
    engine = swarm.engines[target["id"]]
    swarm.send_peer_observation(target["id"], "peer says preserve 46192", sender=coordinator["id"])
    swarm.send_user_message(target["id"], "User says keep root value 19734.")
    swarm.records.share("finding", "Parser now rejects empty input", coordinator["id"], 1)
    swarm.create_agent("New teammate", "Reviewer")
    release.set()
    await asyncio.wait_for(swarm.jobs[target["id"]], 5)

    assert engine.context.working.count("peer says preserve 46192") == 1
    assert "46192" not in engine.context.protected_text
    assert "19734" in engine.context.protected_text
    assert "Parser now rejects empty input" not in engine.context.working
    assert len(provider.requests) == 2
    await swarm.close()


@pytest.mark.asyncio
async def test_idle_peer_observation_survives_assignment(tmp_path):
    coordinator_entered, finish_coordinator = asyncio.Event(), asyncio.Event()

    async def complete(request, call):
        serialized = json.dumps(request.input)
        if "Agent name: Coordinator." in serialized:
            coordinator_entered.set()
            await finish_coordinator.wait()
        else:
            assert "queued peer note 53716" in serialized
        return reply(text="done")

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    coordinator = swarm.create_agent("Coordinator", "Builder")
    peer = swarm.create_agent("Peer", "Reviewer")
    swarm.send_peer_observation(peer["id"], "queued peer note 53716", sender=coordinator["id"])
    swarm.start_task(coordinator["id"], "Root user task")
    await asyncio.wait_for(coordinator_entered.wait(), 5)
    swarm.assign_task(coordinator["id"], peer["id"], "Inspect one module")
    await asyncio.wait_for(swarm.jobs[peer["id"]], 5)
    assigned = next(event for event in swarm.records.events() if event["kind"] == "team.assigned")
    assert assigned["agent_id"] == coordinator["id"]
    assert assigned["payload"] == {
        "target": peer["id"],
        "task": "Inspect one module",
        "run_id": swarm.get_agent(coordinator["id"])["run_id"],
        "target_run_id": swarm.get_agent(peer["id"])["run_id"],
        "root_run_id": swarm.get_agent(coordinator["id"])["root_run_id"],
    }
    finish_coordinator.set()
    await asyncio.wait_for(swarm.jobs[coordinator["id"]], 5)
    await swarm.close()


@pytest.mark.asyncio
async def test_same_task_message_wakes_completed_peer_in_existing_run(tmp_path):
    coordinator_entered, finish_coordinator = asyncio.Event(), asyncio.Event()
    peer_calls = 0
    peer_woke = asyncio.Event()

    async def complete(request, call):
        nonlocal peer_calls
        serialized = json.dumps(request.input)
        if "Agent name: Coordinator." in serialized:
            coordinator_entered.set()
            await finish_coordinator.wait()
            return reply(text="done")
        peer_calls += 1
        if peer_calls == 1:
            return reply(text="initial result")
        assert "same-task observation 62485" in serialized
        peer_woke.set()
        return reply(text="continued result")

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    coordinator = swarm.create_agent("Coordinator", "Builder")
    peer = swarm.create_agent("Peer", "Reviewer")
    swarm.start_task(coordinator["id"], "Root user task")
    await asyncio.wait_for(coordinator_entered.wait(), 5)
    swarm.assign_task(coordinator["id"], peer["id"], "Inspect one module")
    await asyncio.wait_for(swarm.jobs[peer["id"]], 5)
    old_run_id = swarm.get_agent(peer["id"])["run_id"]
    old_limit = swarm.engines[peer["id"]].limits.max_calls
    assert swarm.get_agent(peer["id"])["status"] == "completed"
    assert swarm.engines[peer["id"]].calls_used == 1

    swarm.send_peer_observation(peer["id"], "same-task observation 62485", sender=coordinator["id"])
    await asyncio.wait_for(peer_woke.wait(), 5)
    await asyncio.wait_for(swarm.jobs[peer["id"]], 5)
    observed = next(
        event for event in swarm.records.events()
        if event["kind"] == "agent.observation"
        and event["payload"]["text"] == "same-task observation 62485"
    )
    assert observed["agent_id"] == peer["id"]
    assert observed["payload"]["sender"] == coordinator["id"]
    assert observed["payload"]["sender_run_id"] == swarm.get_agent(coordinator["id"])["run_id"]
    assert observed["payload"]["run_id"] == old_run_id

    assert swarm.get_agent(peer["id"])["status"] == "completed"
    assert swarm.get_agent(peer["id"])["run_id"] == old_run_id
    assert swarm.engines[peer["id"]].limits.max_calls == old_limit
    assert swarm.engines[peer["id"]].calls_used == 2
    finish_coordinator.set()
    await asyncio.wait_for(swarm.jobs[coordinator["id"]], 5)
    await swarm.close()


@pytest.mark.asyncio
async def test_observations_do_not_wake_idle_paused_or_cancelled_peers(tmp_path):
    coordinator_entered = asyncio.Event()
    paused_entered, cancelled_entered = asyncio.Event(), asyncio.Event()
    release = asyncio.Event()

    async def complete(request, call):
        serialized = json.dumps(request.input)
        if "Agent name: Coordinator." in serialized:
            coordinator_entered.set()
        elif "Agent name: Paused peer." in serialized:
            paused_entered.set()
        else:
            cancelled_entered.set()
        await release.wait()
        return reply([ToolCall("read", "list_files", {"glob": ""})])

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    coordinator = swarm.create_agent("Coordinator", "Builder")
    paused = swarm.create_agent("Paused peer", "Reviewer")
    cancelled = swarm.create_agent("Cancelled peer", "Reviewer")
    idle = swarm.create_agent("Idle peer", "Reviewer")
    swarm.start_task(coordinator["id"], "Root user task")
    await asyncio.wait_for(coordinator_entered.wait(), 5)
    swarm.assign_task(coordinator["id"], paused["id"], "Inspect first module")
    swarm.assign_task(coordinator["id"], cancelled["id"], "Inspect second module")
    await asyncio.wait_for(paused_entered.wait(), 5)
    await asyncio.wait_for(cancelled_entered.wait(), 5)
    paused_job = swarm.jobs[paused["id"]]
    swarm.control(paused["id"], "pause")
    swarm.control(cancelled["id"], "cancel")
    cancelled_job = swarm.jobs[cancelled["id"]]
    await asyncio.wait_for(cancelled_job, 5)

    swarm.send_peer_observation(
        paused["id"], "observation for paused peer", sender=coordinator["id"]
    )
    swarm.send_peer_observation(
        cancelled["id"], "observation for cancelled peer", sender=coordinator["id"]
    )
    swarm.send_peer_observation(idle["id"], "observation for idle peer", sender=coordinator["id"])
    assert (
        swarm.get_agent(paused["id"])["status"] == "paused"
        and swarm.jobs[paused["id"]] is paused_job
    )
    assert not paused_job.done()
    assert (
        swarm.get_agent(cancelled["id"])["status"] == "cancelled"
        and swarm.jobs[cancelled["id"]] is cancelled_job
    )
    assert cancelled_job.done()
    assert swarm.get_agent(idle["id"])["status"] == "idle" and idle["id"] not in swarm.jobs
    assert swarm.engines[paused["id"]].calls_used == 1
    assert swarm.engines[cancelled["id"]].calls_used == 1
    release.set()
    await swarm.close()


@pytest.mark.asyncio
async def test_completed_peer_is_reserved_for_its_active_coordinator(tmp_path):
    parent_a_entered, parent_b_entered = asyncio.Event(), asyncio.Event()
    release_parents = asyncio.Event()

    async def complete(request, call):
        serialized = json.dumps(request.input)
        if "Agent name: Parent A." in serialized:
            parent_a_entered.set()
            await release_parents.wait()
        elif "Agent name: Parent B." in serialized:
            parent_b_entered.set()
            await release_parents.wait()
        return reply(text="done")

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    parent_a = swarm.create_agent("Parent A", "Coordinator")
    parent_b = swarm.create_agent("Parent B", "Coordinator")
    peer = swarm.create_agent("Peer", "Reviewer")
    swarm.start_task(parent_a["id"], "First root task")
    swarm.start_task(parent_b["id"], "Second root task")
    await asyncio.wait_for(parent_a_entered.wait(), 5)
    await asyncio.wait_for(parent_b_entered.wait(), 5)
    swarm.assign_task(parent_a["id"], peer["id"], "Inspect one module")
    await asyncio.wait_for(swarm.jobs[peer["id"]], 5)

    with pytest.raises(ValueError, match="available|assigned"):
        swarm.assign_task(parent_b["id"], peer["id"], "Take over the module")

    release_parents.set()
    await asyncio.wait_for(swarm.jobs[parent_a["id"]], 5)
    await asyncio.wait_for(swarm.jobs[parent_b["id"]], 5)
    await swarm.close()


@pytest.mark.asyncio
async def test_unrelated_coordinator_message_does_not_wake_completed_peer(tmp_path):
    parent_a_entered, parent_b_entered = asyncio.Event(), asyncio.Event()
    release_parents = asyncio.Event()

    async def complete(request, call):
        serialized = json.dumps(request.input)
        if "Agent name: Parent A." in serialized:
            parent_a_entered.set()
            await release_parents.wait()
        elif "Agent name: Parent B." in serialized:
            parent_b_entered.set()
            await release_parents.wait()
        return reply(text="done")

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    parent_a = swarm.create_agent("Parent A", "Coordinator")
    parent_b = swarm.create_agent("Parent B", "Coordinator")
    peer = swarm.create_agent("Peer", "Reviewer")
    swarm.start_task(parent_a["id"], "First root task")
    swarm.start_task(parent_b["id"], "Second root task")
    await asyncio.wait_for(parent_a_entered.wait(), 5)
    await asyncio.wait_for(parent_b_entered.wait(), 5)
    swarm.assign_task(parent_a["id"], peer["id"], "Inspect one module")
    await asyncio.wait_for(swarm.jobs[peer["id"]], 5)
    peer_job = swarm.jobs[peer["id"]]
    peer_run_id = swarm.get_agent(peer["id"])["run_id"]

    swarm.send_peer_observation(peer["id"], "unrelated coordinator note", sender=parent_b["id"])
    assert swarm.get_agent(peer["id"])["status"] == "completed"
    assert swarm.jobs[peer["id"]] is peer_job and peer_job.done()
    assert swarm.get_agent(peer["id"])["run_id"] == peer_run_id
    assert swarm.engines[peer["id"]].calls_used == 1

    release_parents.set()
    await asyncio.wait_for(swarm.jobs[parent_a["id"]], 5)
    await asyncio.wait_for(swarm.jobs[parent_b["id"]], 5)
    await swarm.close()


@pytest.mark.asyncio
async def test_cancelling_coordinator_cancels_running_children(tmp_path):
    parent_entered, child_entered = asyncio.Event(), asyncio.Event()
    release = asyncio.Event()

    async def complete(request, call):
        serialized = json.dumps(request.input)
        if "Agent name: Coordinator." in serialized:
            parent_entered.set()
        else:
            child_entered.set()
        await release.wait()
        return reply(text="done")

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    parent = swarm.create_agent("Coordinator", "Builder")
    child = swarm.create_agent("Child", "Reviewer")
    swarm.start_task(parent["id"], "Root user task")
    await asyncio.wait_for(parent_entered.wait(), 5)
    swarm.assign_task(parent["id"], child["id"], "Inspect one module")
    await asyncio.wait_for(child_entered.wait(), 5)
    child_job = swarm.jobs[child["id"]]

    swarm.control(parent["id"], "cancel")
    await asyncio.wait_for(swarm.jobs[parent["id"]], 5)
    await asyncio.wait_for(child_job, 5)

    assert swarm.get_agent(parent["id"])["status"] == "cancelled"
    assert swarm.get_agent(child["id"])["status"] == "cancelled"
    await swarm.close()


@pytest.mark.asyncio
async def test_assign_task_reuses_idle_peer_and_rejects_self_or_busy_peer(tmp_path):
    coordinator_entered, finish_coordinator = asyncio.Event(), asyncio.Event()
    peer_entered, finish_peer = asyncio.Event(), asyncio.Event()

    async def complete(request, call):
        messages = json.dumps(request.input)
        if "Agent name: Coordinator." in messages:
            coordinator_entered.set()
            await finish_coordinator.wait()
        else:
            peer_entered.set()
            await finish_peer.wait()
        return reply(text="done")

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    coordinator = swarm.create_agent("Coordinator", "Builder")
    peer = swarm.create_agent("Peer", "Reviewer")
    swarm.start_task(coordinator["id"], "Root user task")
    await asyncio.wait_for(coordinator_entered.wait(), 5)
    coder = CodingTools(swarm, coordinator["id"])
    result = json.loads(
        await coder.execute(
            "assign_task",
            {"agent_id": peer["id"], "task": "Inspect one module"},
            "assign-peer",
        )
    )
    assert result["agent_id"] == peer["id"]
    await asyncio.wait_for(peer_entered.wait(), 5)
    assert swarm.get_agent(peer["id"])["parent"] == coordinator["id"]
    assert swarm.get_agent(peer["id"]).get("root_task") == "Root user task"
    with pytest.raises(ToolRejectedError, match="self|another agent|available|task"):
        await coder.execute(
            "assign_task",
            {"agent_id": coordinator["id"], "task": "Delegate to myself"},
            "assign-self",
        )
    with pytest.raises(ToolRejectedError, match="running|available|task|assigned"):
        await coder.execute(
            "assign_task",
            {"agent_id": peer["id"], "task": "Take a second task"},
            "assign-busy",
        )
    finish_peer.set()
    await asyncio.wait_for(swarm.jobs[peer["id"]], 5)
    finish_coordinator.set()
    await asyncio.wait_for(swarm.jobs[coordinator["id"]], 5)
    await swarm.close()


@pytest.mark.asyncio
async def test_coordinator_waits_for_child_then_gets_a_turn_with_child_result(tmp_path):
    child_entered, finish_child = asyncio.Event(), asyncio.Event()
    parent_calls = 0

    async def complete(request, call):
        nonlocal parent_calls
        text = json.dumps(request.input)
        if "Agent name: Coordinator." in text:
            parent_calls += 1
            if parent_calls == 1:
                return reply(
                    [
                        ToolCall(
                            "delegate",
                            "delegate_task",
                            {"name": "Worker", "task": "Inspect the parser"},
                        )
                    ]
                )
            if parent_calls == 2:
                return reply(text="I have no result yet")
            assert "worker found empty input is accepted" in text
            return reply(text="The coordinator used the worker result")
        child_entered.set()
        await finish_child.wait()
        return reply(text="worker found empty input is accepted")

    provider = ScriptProvider(complete)
    swarm = make_swarm(tmp_path, provider)
    parent = swarm.create_agent("Coordinator", "Builder")
    swarm.start_task(parent["id"], "Review the parser")
    await asyncio.wait_for(child_entered.wait(), 5)

    # The coordinator's provisional completion must be held while the child runs.
    await asyncio.sleep(0)
    assert not swarm.jobs[parent["id"]].done()
    finish_child.set()
    await asyncio.wait_for(swarm.jobs[parent["id"]], 5)
    assert swarm.get_agent(parent["id"])["status"] == "completed"
    assert parent_calls >= 3
    assert any(
        event["kind"] == "completion_deferred"
        for event in swarm.engines[parent["id"]].store.events()
    )
    await swarm.close()


@pytest.mark.asyncio
async def test_user_correction_reaches_workers_without_old_task_instructions(tmp_path):
    parent_entered, child_entered = asyncio.Event(), asyncio.Event()
    release_parent, release_child = asyncio.Event(), asyncio.Event()
    child_requests = []

    async def complete(request, call):
        text = json.dumps(request.input)
        if "Agent name: Coordinator." in text:
            if "Old user task 14826" in text:
                return reply(text="old task done")
            parent_entered.set()
            await release_parent.wait()
            return reply(text="current task done")
        child_requests.append(request)
        if len(child_requests) == 1:
            child_entered.set()
            await release_child.wait()
            return reply([ToolCall("files", "list_files", {"glob": ""})])
        return reply(text="worker done")

    swarm = make_swarm(tmp_path, ScriptProvider(complete))
    parent = swarm.create_agent("Coordinator", "Builder")
    worker = swarm.create_agent("Worker", "Reviewer")
    swarm.start_task(parent["id"], "Old user task 14826")
    await asyncio.wait_for(swarm.jobs[parent["id"]], 5)
    swarm.start_task(parent["id"], "Current user task 67281")
    await asyncio.wait_for(parent_entered.wait(), 5)
    swarm.assign_task(parent["id"], worker["id"], "Review the current change")
    await asyncio.wait_for(child_entered.wait(), 5)
    swarm.send_user_message(parent["id"], "User correction: preserve 85319")
    release_child.set()
    await asyncio.wait_for(swarm.jobs[worker["id"]], 5)
    protected = swarm.engines[worker["id"]].context.protected_text
    assert "67281" in protected and "85319" in protected
    assert "14826" not in protected
    assert "85319" in json.dumps(child_requests[-1].input)
    release_parent.set()
    await asyncio.wait_for(swarm.jobs[parent["id"]], 5)
    await swarm.close()


@pytest.mark.asyncio
async def test_completed_worker_continues_after_restart_without_resetting_its_run(tmp_path):
    parent_entered, release_parent = asyncio.Event(), asyncio.Event()

    async def initial(request, call):
        if "Agent name: Coordinator." in json.dumps(request.input):
            parent_entered.set()
            await release_parent.wait()
        return reply(text="initial task result")

    original = make_swarm(tmp_path, ScriptProvider(initial))
    parent = original.create_agent("Coordinator", "Builder")
    worker = original.create_agent("Worker", "Reviewer")
    original.start_task(parent["id"], "Review the current change")
    await asyncio.wait_for(parent_entered.wait(), 5)
    original.assign_task(parent["id"], worker["id"], "Check one function")
    await asyncio.wait_for(original.jobs[worker["id"]], 5)
    release_parent.set()
    await asyncio.wait_for(original.jobs[parent["id"]], 5)
    run_id = original.get_agent(worker["id"])["run_id"]
    initial_calls = original.ledger.summary()["calls"]
    await original.close()

    async def continued(request, call):
        return reply(text="verified follow-up result")

    recovered = make_swarm(tmp_path, ScriptProvider(continued))
    recovered.send_peer_observation(worker["id"], "Recheck value 76314", sender=parent["id"])
    await asyncio.wait_for(recovered.jobs[worker["id"]], 5)
    await asyncio.wait_for(recovered.jobs[parent["id"]], 5)
    restored = recovered.get_agent(worker["id"])
    assert restored["status"] == "completed"
    assert restored["run_id"] == run_id and restored["calls"] == 2
    assert "76314" in recovered.engines[worker["id"]].context.working
    assert recovered.ledger.summary()["calls"] == initial_calls + 2
    await recovered.close()
