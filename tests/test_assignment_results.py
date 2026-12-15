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


class HeldCharge(Provider):
    """Hold the first request so other assignments compete for its reservation."""

    def __init__(self, outcome="cheap"):
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.outcome = outcome
        self.inflight = 0
        self.peak = 0

    async def complete(self, request):
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            if not self.started.is_set():
                self.started.set()
                await self.release.wait()
                if self.outcome == "unknown":
                    raise OSError("connection lost")
                if self.outcome == "expensive":
                    return ModelReply(
                        str(uuid4()), "done", [], Usage(1000, 1000), [], request.model
                    )
            await asyncio.sleep(0)
            return await super().complete(request)
        finally:
            self.inflight -= 1


async def wait_for_waiters(swarm, count):
    async with asyncio.timeout(5):
        while len(swarm.budget_waiters) != count:
            await asyncio.sleep(0)


@pytest.mark.parametrize("outcome", ["cheap", "expensive", "unknown"])
async def test_wait_for_actual_charge_before_admission(tmp_path, outcome):
    provider = HeldCharge(outcome)
    settings = Settings(tmp_path, tmp_path / "state", model="gpt-6.2-sol")
    if outcome == "expensive":
        # Already at the minimum reply size, so the next turn cannot shrink to fit.
        settings.output_tokens = 1024
    swarm = Swarm(settings, provider)
    try:
        first, second = [swarm.create_agent(name, "Reader")["id"] for name in ("A", "B")]
        swarm.start_task(first, "read")
        await asyncio.wait_for(provider.started.wait(), 5)
        settings.swarm_budget = swarm.reserved_usd
        swarm.start_task(second, "read", max_calls=1)
        await wait_for_waiters(swarm, 1)
        pending = swarm.engines[second]
        assert pending.calls_used == 0 and provider.inflight == 1
        assert not any(e["kind"] == "model_request" for e in pending.store.events())
        swarm.send_user_message(second, "Check the amended edition.")
        provider.release.set()
        result = await asyncio.wait_for(swarm.jobs[second], 5)
        await swarm.jobs[first]
        assert not swarm.budget_waiters and not swarm.reserved_usd
        assert provider.peak == 1
        if outcome == "cheap":
            assert result.status == "completed" and result.usage.calls == 1
            assert len(provider.requests) == 2
            assert "amended edition" in str(provider.requests[-1].input)
            assert sum(e["kind"] == "budget_wait" for e in pending.store.events()) == 1
        else:
            assert result.status == "blocked" and result.usage.calls == 0
            assert ("unknown cost" if outcome == "unknown" else "team cost limit") in result.error
        assert swarm.ledger.summary()["unpriced_calls"] == int(outcome == "unknown")
        assert Decimal(swarm.ledger.summary()["total_usd"]) <= settings.swarm_budget
    finally:
        provider.release.set()
        await swarm.close()


async def test_two_waiters_recheck_under_contention(tmp_path):
    provider = HeldCharge()
    swarm = Swarm(Settings(tmp_path, tmp_path / "state"), provider)
    try:
        first, *others = [swarm.create_agent(n, "Reader")["id"] for n in ("A", "B", "C")]
        swarm.start_task(first, "read")
        await asyncio.wait_for(provider.started.wait(), 5)
        swarm.settings.swarm_budget = swarm.reserved_usd
        for agent in others:
            swarm.start_task(agent, "read", max_calls=1)
        await wait_for_waiters(swarm, 2)
        provider.release.set()
        results = await asyncio.wait_for(asyncio.gather(*swarm.jobs.values()), 5)
        assert all(r.status == "completed" and r.usage.calls == 1 for r in results)
        assert provider.peak == 1 and len(provider.requests) == 3
        assert not swarm.budget_waiters and not swarm.reserved_usd
    finally:
        provider.release.set()
        await swarm.close()


@pytest.mark.parametrize("control", ["pause", "cancel", "timeout", "run-limit"])
async def test_wait_respects_run_and_operator_limits(tmp_path, control):
    from dataclasses import replace

    provider = HeldCharge()
    swarm = Swarm(Settings(tmp_path, tmp_path / "state"), provider)
    try:
        first, second = [swarm.create_agent(n, "Reader")["id"] for n in ("A", "B")]
        swarm.start_task(first, "read")
        await asyncio.wait_for(provider.started.wait(), 5)
        swarm.settings.swarm_budget = swarm.reserved_usd
        cap = Decimal("0.001") if control == "run-limit" else None
        swarm.start_task(second, "read", max_cost_usd=cap)
        engine = swarm.engines[second]
        if control == "timeout":
            engine.limits = replace(engine.limits, max_seconds=0.15)
        if control != "run-limit":
            await wait_for_waiters(swarm, 1)
        if control == "cancel":
            swarm.control(second, "cancel")
        if control == "pause":
            swarm.control(second, "pause")
            await wait_for_waiters(swarm, 0)
            provider.release.set()
            await swarm.jobs[first]
            assert engine.calls_used == 0 and swarm.get_agent(second)["status"] == "paused"
            swarm.control(second, "resume")
        result = await asyncio.wait_for(swarm.jobs[second], 5)
        assert not swarm.budget_waiters
        assert result.usage.calls == int(control == "pause")
        assert swarm.ledger.summary()["unpriced_calls"] == 0
        if control == "pause":
            assert result.status == "completed"
        elif control == "cancel":
            assert result.status == "cancelled"
        else:
            assert result.status == "blocked"
            assert ("time limit" if control == "timeout" else "cost limit") in result.error
    finally:
        provider.release.set()
        await swarm.jobs[first]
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
