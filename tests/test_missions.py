"""Exercise the workbench through real engine runs and offline providers."""

import asyncio
from uuid import uuid4

import httpx

from metacognitron.core import ModelReply, ToolCall, Usage
from metacognitron.swarm.api import create_app
from metacognitron.swarm.settings import Settings


class Script:
    def __init__(self, *turns):
        self.turns = list(turns)

    async def complete(self, request):
        call = self.turns.pop(0) if self.turns else None
        return ModelReply(
            str(uuid4()), "Done", [call] if call else [], Usage(100, 20), [], request.model
        )


def client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def edit(revision, text):
    return ToolCall(f"edit{revision}", "edit_context", {
        "expected_revision": revision, "content": text,
    })


async def test_history_identifies_runs_across_delegation_reuse_and_restart(tmp_path):
    settings = Settings(tmp_path / "project", tmp_path / "state")
    app = create_app(settings, Script())
    swarm = app.state.swarm
    try:
        lead = swarm.create_agent("Lead", "Coordinator")["id"]
        worker = swarm.create_agent("Worker", "Tester")["id"]
        other = swarm.create_agent("Other", "Editor")["id"]
        swarm.start_task(lead, "Build a game")
        swarm.assign_task(lead, worker, "Check movement")
        swarm.start_task(other, "Check the spelling")
        task = swarm.get_agent(lead)["run_id"]
        prior = swarm.get_agent(worker)["run_id"]
        assert len(swarm.state()["missions"]) == 2
        await asyncio.wait_for(asyncio.gather(*swarm.jobs.values()), timeout=5)
        await swarm.run_task(lead, "Draw a map")
        await swarm.run_task(worker, "Build a rocket")
        assert len(swarm.state()["missions"]) == 3
    finally:
        await swarm.close()

    app = create_app(settings, Script())
    try:
        async with client(app) as api:
            missions = (await api.get("/api/missions")).json()["missions"]
            assert len(missions) == 4
            assert missions[0]["task"] == "Build a rocket"
            original = next(m for m in missions if m["id"] == task)
            assert original["task"] == "Build a game"
            assert original["status"] == "completed"
            assert [a["run_id"] for a in original["agents"]] == [task, prior]
            assert original["agents"][1]["task"] == "Check movement"
            url = f"/api/missions/{task}"
            first = (await api.get(url + "/history?limit=2")).json()
            before = first["next_before"]
            assert before == first["events"][-1]["id"]
            second = (await api.get(url + f"/history?before={before}")).json()
            assert second["next_before"] is None
            events = first["events"] + second["events"]
            ids = [e["id"] for e in events]
            assert ids == sorted(set(ids), reverse=True)
            assert ids[0] == original["last_event_id"]
            assert all(e["payload"]["root_run_id"] == task for e in events)
            assert any(e["kind"] == "team.assigned" for e in events)
            report = next(e["id"] for e in events if e["kind"] == "agent.observation")
            assert (await api.get(url + f"/evidence/{report}")).json()["text"] == "Done"
            result = (await api.get(url + f"/evidence/{ids[0]}")).json()
            assert result["text"] == "Done"
            wrong = missions[0]["last_event_id"]
            assert (await api.get(url + f"/evidence/{wrong}")).status_code == 404
            assert (await api.get(url + "/history?limit=0")).status_code == 422
            assert (await api.get("/api/missions/missing/history")).status_code == 404
    finally:
        await app.state.swarm.close()


async def test_context_trace_excludes_automatic_observations_and_preserves_full_edits(tmp_path):
    settings = Settings(tmp_path / "project", tmp_path / "state", context_tokens=60000)
    fact = "Touching a wall ends the game."
    other = "Added the following test cases.\n" * 25
    first = fact + "\n" + other
    second = first + "Test the west edge."
    third = first + "Test the east edge."
    args = {"path": "rules.txt", "start_line": 1, "line_count": 2}
    app = create_app(settings, Script(
        ToolCall("read", "read_file", args), edit(1, first), edit(2, second),
        edit(3, third), edit(4, first),
    ))
    swarm = app.state.swarm
    try:
        (settings.workspace / "rules.txt").write_text(fact + "\n" + "x" * 2600)
        agent = swarm.create_agent("Vega", "Builder")["id"]
        result = await swarm.run_task(agent, "Check the rules")
        assert result.status == "completed"
        url = f"/api/missions/{result.run_id}"
        await swarm.run_task(agent, "Start an unrelated task")
        async with client(app) as api:
            events = (await api.get(url + "/history")).json()["events"]
            edits = [e for e in reversed(events) if e["kind"] == "context.edited"]
            assert len(edits) == 4
            assert [e["payload"]["change"] for e in edits[1:]] == ["added", "revised", "removed"]
            assert edits[2]["payload"]["added"] == "Test the east edge."
            assert edits[3]["payload"]["removed"] == "Test the east edge."
            assert all(len(e["payload"]["after"]) <= 480 for e in edits)
            assert all("source_event_id" not in e["payload"] for e in edits[1:])

            async def detail(event):
                return (await api.get(url + f"/evidence/{event['id']}")).json()

            retained = await detail(edits[0])
            assert "Tool observation from read" in retained["before"]
            assert retained["after"] == first
            assert retained["source"]["kind"] == "tool.completed"
            source = await detail(retained["source"])
            assert source["record"]["arguments"] == args
            assert source["text"].endswith("x" * 2600)
            (following,) = retained["requests"]
            assert first[:480] in following["payload"]["excerpt"]
            request = await detail(following)
            assert request["source"]["id"] == edits[0]["id"]
            assert any(first in item.get("content", "") for item in request["record"]["input"])
            revised = await detail(edits[2])
            assert revised["before"] == second
            assert revised["after"] == third
            assert not (await detail(edits[3]))["requests"]
    finally:
        await swarm.close()


async def test_partial_records_keep_known_evidence_and_do_not_guess_relationships(tmp_path):
    app = create_app(Settings(tmp_path / "project", tmp_path / "state"), Script())
    swarm = app.state.swarm
    try:
        agent = swarm.create_agent("Agent", "Editor")
        swarm._agent(agent["id"]).current.update(
            run_id="saved", task="Read a note", status="completed"
        )
        swarm.records.event({
            "kind": "agent.message", "time": "2026-01-02", "text": "Unscoped",
            "agent_id": agent["id"], "payload": {},
        })
        event = swarm.records.event({
            "kind": "context.edited", "time": "2026-01-03", "text": "Edited",
            "agent_id": agent["id"], "payload": {"run_id": "saved", "after": "new text"},
        })
        async with client(app) as api:
            response = await api.get("/api/missions/saved/history")
            assert response.json()["events"] == [event]
            response = await api.get(f"/api/missions/saved/evidence/{event['id']}")
            assert response.json()["unavailable"]
            assert response.json()["event"] == event
            assert not (swarm.settings.state_dir / "runs" / "saved").exists()
            await swarm.run_task(agent["id"], "Another task")
            saved = (await api.get("/api/missions")).json()["missions"][-1]
            assert saved["status"] == "unknown" and saved["id"] == "saved"
            assert saved["agents"][0]["task"] == ""
            response = await api.get("/api/missions/saved/history")
            assert response.json()["events"] == [event]
    finally:
        await swarm.close()


async def test_busy_mission_does_not_displace_the_other_missions_last_result(tmp_path):
    app = create_app(Settings(tmp_path / "project", tmp_path / "state"), Script())
    swarm = app.state.swarm
    try:
        atlas = swarm.create_agent("Atlas", "Builder")
        sage = swarm.create_agent("Sage", "Reviewer")
        await swarm.run_task(atlas["id"], "Read a note")
        await swarm.run_task(sage["id"], "Check the glossary")
        for _ in range(110):
            swarm.emit("model.request", sage["id"], "Model request sent")
        latest = next(
            event for event in reversed(swarm.state()["events"])
            if event["agent_id"] == atlas["id"]
        )
        assert latest["kind"] == "agent.finished"
        assert latest["payload"]["result"] == "Done"
    finally:
        await swarm.close()
