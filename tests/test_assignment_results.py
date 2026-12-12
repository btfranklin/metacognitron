"""Verify assignment ownership and immutable results across agent reuse."""

import asyncio
import json
import sqlite3
from dataclasses import FrozenInstanceError
from decimal import Decimal
from uuid import uuid4

import pytest

from metacognitron.core import ModelReply, Usage
from metacognitron.team import Settings, Swarm


class Provider:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return ModelReply(
            str(uuid4()), f"reply {len(self.requests)}", [], Usage(100, 20), [], request.model
        )


async def test_result_belongs_to_original_job(tmp_path):
    swarm = Swarm(Settings(tmp_path, tmp_path / "state"), Provider())
    try:
        lead = swarm.create_agent("Lead", "Coordinator")["id"]
        first = asyncio.create_task(swarm.run_task(lead, "first"))
        await asyncio.sleep(0)
        while swarm.get_agent(lead)["status"] == "thinking":
            await asyncio.sleep(0)
        original = swarm.get_agent(lead)["run_id"]
        swarm.start_task(lead, "second")
        result = await first
        await swarm.jobs[lead]
        assert result.run_id == original
        assert result.output == "reply 1"
        assert result.usage.calls == 1
        assert result.usage == result.mission_usage
        assert result.usage.cost_usd == Decimal(swarm.ledger.summary(run_id=original)["total_usd"])
        with pytest.raises(FrozenInstanceError):
            result.output = "changed"
        assert swarm.get_agent(lead)["result"] == "reply 2"
    finally:
        await swarm.close()


async def test_worker_report_and_usage_stay_with_original_mission(tmp_path):
    settings = Settings(tmp_path, tmp_path / "state")
    swarm = Swarm(settings, Provider())
    try:
        lead = swarm.create_agent("Lead", "Coordinator")["id"]
        worker = swarm.create_agent("Reader", "Worker")["id"]
        first = asyncio.create_task(swarm.run_task(lead, "first"))
        await asyncio.sleep(0)
        swarm.assign_task(lead, worker, "private old assignment")
        result = await first
        assert result.mission_usage.calls == result.usage.calls + 1
        assert result.mission_usage.input_tokens == result.usage.input_tokens + 100
        assert result.mission_usage.cost_usd == Decimal(swarm.ledger.summary()["total_usd"])
        second = await swarm.run_task(lead, "second")
        assert second.usage == second.mission_usage
        assert second.usage.calls == 1
    finally:
        await swarm.close()

    swarm = Swarm(settings, Provider())
    try:
        swarm.send_user_message(worker, "check again")
        await swarm.jobs[worker]
        assert not swarm.get_agent(lead)["observations"]
        await swarm.run_task(lead, "third")
        assert "private old assignment" not in json.dumps(swarm.provider.requests[-1].input[1])
        assert swarm.records.assignment(result.run_id)["result"] == result.output
    finally:
        await swarm.close()


async def test_agent_snapshots_do_not_mutate_internal_state(tmp_path):
    swarm = Swarm(Settings(tmp_path, tmp_path / "state"), Provider())
    try:
        agent = swarm.create_agent("Lead", "Coordinator")
        key = agent["id"]
        agent["messages"].append({"text": "injected"})
        assert not swarm.get_agent(key)["messages"]
        await swarm.run_task(key, "first")
        for snapshot in [swarm.get_agent(key), swarm.agents[key], swarm.state()["agents"][0]]:
            snapshot["messages"].clear()
            snapshot["run_options"]["max_calls"] = 0
            assert swarm.get_agent(key)["messages"]
            assert swarm.get_agent(key)["run_options"]["max_calls"] > 0
    finally:
        await swarm.close()


async def test_saved_flat_record_is_split_once(tmp_path):
    settings = Settings(tmp_path, tmp_path / "state")
    swarm = Swarm(settings, Provider())
    key = swarm.create_agent("Lead", "Coordinator")["id"]
    await swarm.run_task(key, "first")
    saved = swarm.get_agent(key)
    await swarm.close()
    with sqlite3.connect(settings.state_dir / "swarm.sqlite") as db:
        db.execute("DROP TABLE IF EXISTS assignments")
        db.execute("UPDATE agents SET data = ? WHERE id = ?", (json.dumps(saved), key))
    for _ in range(2):
        swarm = Swarm(settings, Provider())
        try:
            assert swarm.get_agent(key)["result"] == "reply 1"
            assert swarm.get_agent(key)["messages"] == saved["messages"]
            assert swarm.records.assignment(saved["run_id"])["task"] == "first"
            (row,) = swarm.records.db.execute("SELECT data FROM agents").fetchone()
            assert "task" not in json.loads(row)
        finally:
            await swarm.close()


async def test_saved_worker_link_requires_unique_assignment(tmp_path):
    settings = Settings(tmp_path, tmp_path / "state")
    swarm = Swarm(settings, Provider())
    lead = swarm.create_agent("Lead", "Coordinator")["id"]
    worker = swarm.create_agent("Reader", "Worker")["id"]
    swarm.start_task(lead, "first")
    swarm.assign_task(lead, worker, "review")
    await swarm.jobs[lead]
    saved = swarm.agents
    await swarm.close()
    path = settings.state_dir / "swarm.sqlite"
    saved[worker].pop("parent_run_id")
    db = sqlite3.connect(path)
    with db:
        db.execute("DROP TABLE assignments")
        for key, agent in saved.items():
            db.execute("UPDATE agents SET data=? WHERE id=?", (json.dumps(agent), key))
        event = db.execute(
            "SELECT data FROM events WHERE json_extract(data, '$.kind')='team.assigned'"
        ).fetchone()[0]
        db.execute("DELETE FROM events WHERE data=?", (event,))
    with pytest.raises(ValueError, match="parent assignment"):
        Swarm(settings, Provider())
    assert all(
        "current_run_id" not in json.loads(row[0]) for row in db.execute("SELECT data FROM agents")
    )
    with db:
        db.execute("INSERT INTO events(data) VALUES (?)", (event,))
    db.close()
    swarm = Swarm(settings, Provider())
    try:
        assert swarm.get_agent(worker)["parent_run_id"] == saved[lead]["run_id"]
    finally:
        await swarm.close()


async def test_unchanged_state_does_not_read_ledger_again(tmp_path, monkeypatch):
    from metacognitron.core import ledger

    swarm = Swarm(Settings(tmp_path, tmp_path / "state"), Provider())
    try:
        ids = [swarm.create_agent(str(i), "Worker")["id"] for i in range(8)]
        await swarm.run_task(ids[0], "first")
        assert swarm.state()["expenses"]["calls"] == 1

        def fail(path):
            pytest.fail("Unchanged state must use the saved totals.")

        monkeypatch.setattr(ledger, "read_records", fail)
        for _ in range(3):
            assert swarm.state()["expenses"]["calls"] == 1
        await swarm.run_task(ids[1], "second")
        assert swarm.state()["expenses"]["calls"] == 2
    finally:
        await swarm.close()


async def test_concurrent_assignments_cannot_spend_reserved_funds(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()

    class Waiting(Provider):
        async def complete(self, request):
            entered.set()
            await release.wait()
            return await super().complete(request)

    settings = Settings(tmp_path, tmp_path / "state")
    swarm = Swarm(settings, Waiting())
    try:
        lead, second = [swarm.create_agent(name, "Reader")["id"] for name in ("A", "B")]
        swarm.start_task(lead, "read")
        await asyncio.wait_for(entered.wait(), 5)
        assert swarm.reserved_usd > 0
        settings.swarm_budget = swarm.reserved_usd
        result = await asyncio.wait_for(swarm.run_task(second, "read"), 5)
        assert result.status == "blocked" and "team cost limit" in result.error
        assert result.usage.calls == 0
        release.set()
        assert (await swarm.jobs[lead]).status == "completed"
        assert swarm.reserved_usd == 0
    finally:
        release.set()
        await swarm.close()


async def test_host_provider_with_unspecified_tier_uses_upper_rate(tmp_path):
    from metacognitron.core import ModelRequest
    from metacognitron.swarm.budget import BudgetedProvider

    swarm = Swarm(Settings(tmp_path, tmp_path / "state"), Provider())
    try:
        provider = BudgetedProvider(swarm, swarm.provider, "a", "r")
        request = ModelRequest("", [], [], 100, "gpt-6-luna")
        amount, search = provider.reservation(request)
        assert not search
        bound = len(json.dumps({"instructions": "", "input": [], "tools": []}).encode()) + 512
        high = swarm.ledger.estimate(
            "gpt-6-luna", Usage(bound, 100, cache_write_tokens=bound), service_tier="fast"
        )
        assert amount == high
    finally:
        await swarm.close()
