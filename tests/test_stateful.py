"""Exercise real engine, team and ledger transitions with no remote services."""

import asyncio
import socket
import tempfile
from decimal import Decimal
from pathlib import Path

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

from metacognitron.core import (
    Engine,
    ExpenseLedger,
    Limits,
    ModelReply,
    RunLimitError,
    RunStore,
    ToolCall,
    Usage,
)
from metacognitron.swarm.budget import BudgetedProvider
from metacognitron.team import Settings, Swarm


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def reject(*args, **kwargs):
        pytest.fail("A stateful test attempted to use the network")

    monkeypatch.setattr(socket.socket, "connect", reject)
    monkeypatch.setattr(socket.socket, "connect_ex", reject)
    monkeypatch.setattr(socket, "getaddrinfo", reject)


class LocalMachine(RuleBasedStateMachine):
    """One isolated filesystem and one event loop per generated example."""

    def __init__(self):
        super().__init__()
        self.temp = tempfile.TemporaryDirectory(prefix="metacognitron-state-")
        self.root = Path(self.temp.name)
        self.loop = asyncio.Runner()

    def teardown(self):
        try:
            self.loop.close()
        finally:
            self.temp.cleanup()


class Script:
    def __init__(self):
        self.next_call = None
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        calls = [self.next_call] if self.next_call else []
        return ModelReply(
            f"reply-{len(self.requests)}", "done", calls, Usage(100, 20), [], request.model
        )


class Effects:
    def __init__(self):
        self.executed = []

    def definitions(self):
        return [{"type": "function", "name": "apply_change", "parameters": {"type": "object"}}]

    async def execute(self, name, arguments, call_id):
        self.executed.append(call_id)
        if arguments.get("interrupt"):
            raise TimeoutError("Lost confirmation after dispatch")
        return arguments["value"]


short_text = st.text(alphabet="a1 é中🐍\n", min_size=1, max_size=24)


class EngineHistory(LocalMachine):
    def __init__(self):
        super().__init__()
        self.script = Script()
        self.tools = Effects()
        self.engine = Engine(**self.options())
        self.corrections = []
        self.results = {}
        self.steps = self.revision = self.rejected = 0
        self.interrupted = False

    def options(self):
        return dict(
            run_id="run",
            agent_id="owner",
            task="Original job",
            provider=self.script,
            store=RunStore(self.root / "run"),
            ledger=ExpenseLedger(self.root / "cost.jsonl"),
            tools=self.tools,
            limits=Limits(context_tokens=64000, max_invalid_edits=30),
            token_counter=len,
        )

    def step(self, call):
        self.script.next_call = call
        self.loop.run(self.engine.step())
        self.steps += 1
        assert self.script.requests[-1].input[0]["content"] == self.engine.context.protected_text

    @precondition(lambda self: not self.interrupted)
    @rule(text=short_text)
    def steer(self, text):
        self.engine.steer("Change " + text)
        self.corrections.append(("Change " + text).strip())
        self.revision += 1

    @precondition(lambda self: not self.interrupted)
    @rule(text=short_text, stale=st.booleans())
    def replace_notes(self, text, stale):
        before = self.engine.context.working
        note = "Evidence " + text + "."
        self.step(
            ToolCall(
                str(self.steps),
                "edit_context",
                {
                    "content": note,
                    "expected_revision": self.revision + int(stale),
                },
            )
        )
        if stale:
            assert "Edit rejected" in self.engine.tail[-1]["output"]
            self.rejected += 1
            assert self.engine.context.working.startswith(before)
        else:
            self.revision += 1
            assert self.engine.context.working == note

    @precondition(lambda self: not self.interrupted)
    @rule(text=short_text)
    def perform_effect(self, text):
        key = str(self.steps)
        self.step(ToolCall(key, "apply_change", {"value": text}))
        self.results[key] = text

    @precondition(lambda self: bool(self.results) and not self.interrupted)
    @rule(data=st.data())
    def repeat_completed_effect(self, data):
        key = data.draw(st.sampled_from(list(self.results)))
        text = self.results[key]
        self.step(ToolCall(key, "apply_change", {"value": text}))
        assert self.engine.tail[-1]["output"].endswith("\n" + text)

    @precondition(lambda self: bool(self.results) and not self.interrupted)
    @rule()
    def lose_confirmation(self):
        self.step(ToolCall("uncertain", "apply_change", {"interrupt": True}))
        self.interrupted = True

    @precondition(lambda self: self.interrupted)
    @rule()
    def cannot_retry_unknown(self):
        assert self.loop.run(self.engine.step()) is None

    @rule()
    def restart(self):
        before = self.engine.context.snapshot()
        self.engine.save_checkpoint()
        self.engine = Engine.resume(**self.options())
        assert self.engine.context.snapshot() == before

    @invariant()
    def preserved_authority_and_effects(self):
        assert self.engine.context.task == "Original job"
        assert self.engine.context.constraints == self.corrections
        assert self.engine.context.revision == self.revision
        assert self.engine.invalid_edits == self.rejected
        assert self.engine.done == self.interrupted
        assert len(self.script.requests) == self.engine.calls_used == self.steps
        assert self.engine.ledger.summary()["calls"] == self.steps
        expected = list(self.results) + (["uncertain"] if self.interrupted else [])
        assert self.tools.executed == expected
        records = self.engine.store.action_records()
        assert [row["call_id"] for row in records] == expected
        for row in records:
            if row["call_id"] == "uncertain":
                assert row["outcome"] == "tool_action_unknown"
            else:
                assert (
                    self.engine.store.read_artifact(row["artifact"]) == self.results[row["call_id"]]
                )


TestEngineHistory = EngineHistory.TestCase
TestEngineHistory.settings = settings(max_examples=30, stateful_step_count=14, deadline=None)


CENT = Decimal("0.01")


class SharedBudget(LocalMachine):
    """Interleave up to three independent in-flight runs. Model money in integer cents."""

    def __init__(self):
        super().__init__()
        self.swarm = Swarm(
            Settings(
                self.root / "work",
                self.root / "state",
                agent_budget=7 * CENT,
                swarm_budget=10 * CENT,
            ),
            None,
        )
        self.providers = {run: BudgetedProvider(self.swarm, None, run, run) for run in "abc"}
        self.holds = {}
        self.spent = dict.fromkeys(self.providers, 0)
        self.receipts = []
        self.unknown = 0

    @precondition(lambda self: len(self.holds) < len(self.providers))
    @rule(data=st.data(), cents=st.integers(1, 9))
    def reserve(self, data, cents):
        run = data.draw(st.sampled_from([r for r in self.providers if r not in self.holds]))
        reserved = sum(value for _, value in self.holds.values())
        available = min(7 - self.spent[run], 10 - sum(self.spent.values()) - reserved)
        hold = self.providers[run].reserve(cents * CENT)
        if self.unknown or cents > available:
            with pytest.raises(RunLimitError):
                self.loop.run(hold.__aenter__())
        else:
            self.loop.run(hold.__aenter__())
            self.holds[run] = hold, cents

    def record(self, run, key, cents):
        if cents is None:
            self.swarm.ledger.record_unknown(run, run, key, "offline", "no reply", key)
        else:
            reply = ModelReply(
                key,
                "ok",
                [],
                Usage(10, 1),
                [],
                "offline",
                raw_usage={"route": "openrouter", "cost": str(cents * CENT)},
            )
            self.swarm.ledger.record(run, run, reply, key)

    @precondition(lambda self: bool(self.holds))
    @rule(data=st.data(), outcome=st.sampled_from(["paid", "paid", "cancelled", "unknown"]))
    def settle(self, data, outcome):
        run = data.draw(st.sampled_from(sorted(self.holds)))
        hold, maximum = self.holds.pop(run)
        if outcome != "cancelled":
            amount = None if outcome == "unknown" else data.draw(st.integers(0, maximum))
            receipt = (run, str(len(self.receipts)), amount)
            self.record(*receipt)
            self.receipts.append(receipt)
            self.spent[run] += amount or 0
            self.unknown += amount is None
        self.loop.run(hold.__aexit__(None, None, None))

    @precondition(lambda self: bool(self.receipts))
    @rule(data=st.data())
    def duplicate_receipt(self, data):
        self.record(*data.draw(st.sampled_from(self.receipts)))

    @rule()
    def reopen_ledger(self):
        self.swarm.ledger = ExpenseLedger(self.swarm.ledger.path)

    @invariant()
    def exact_funds(self):
        reserved = sum(value for _, value in self.holds.values())
        paid = sum(self.spent.values())
        assert self.swarm.reserved_usd == reserved * CENT
        assert reserved + paid <= 10
        summary = self.swarm.ledger.summary()
        assert summary["calls"] == len(self.receipts)
        assert summary["unpriced_calls"] == self.unknown
        assert Decimal(summary["total_usd"]) == paid * CENT
        assert (summary["complete_cost_usd"] is None) == bool(self.unknown)
        for run, cost in self.spent.items():
            assert cost <= 7
            assert Decimal(self.swarm.ledger.summary(run_id=run)["total_usd"]) == cost * CENT

    def teardown(self):
        try:
            for hold, _ in self.holds.values():
                self.loop.run(hold.__aexit__(None, None, None))
            self.loop.run(self.swarm.close())
        finally:
            super().teardown()


TestSharedBudget = SharedBudget.TestCase
TestSharedBudget.settings = settings(max_examples=40, stateful_step_count=24, deadline=None)


class TeamHistory(LocalMachine):
    """Keep jobs paused between steps, so transitions never depend on scheduler timing."""

    def __init__(self):
        super().__init__()
        self.config = Settings(self.root / "workspace", self.root / "state")
        self.script = Script()
        self.team = Swarm(self.config, self.script)
        self.lead = self.team.create_agent("Lead", "Coordinator")["id"]
        self.worker = self.team.create_agent("Checker", "Worker")["id"]
        self.status = "idle"
        self.worker_pending = False
        self.worker_cancelled = False
        self.worker_run = None
        self.dispatched = 0
        self.missions = {}

    @initialize()
    def begin(self):
        self._start_mission()

    @precondition(lambda self: self.status != "paused")
    @rule()
    def start_mission(self):
        self._start_mission()

    def _start_mission(self):
        self.prior_calls = self.dispatched
        self.corrections = []
        self.worker_run = None
        self.status = "paused"

        async def start():
            self.team.start_task(self.lead, f"Job {len(self.missions)}")
            self.team.control(self.lead, "pause")

        self.loop.run(start())
        self.run = self.team.get_agent(self.lead)["run_id"]
        assert self.run not in self.missions
        self.missions[self.run] = {self.run}

    @precondition(lambda self: self.status == "paused" and not self.worker_run)
    @rule()
    def delegate(self):
        if self.worker_cancelled:
            with pytest.raises(ValueError, match="not available"):
                self.team.assign_task(self.lead, self.worker, "Check the result")
            return

        async def assign():
            self.team.control(self.lead, "resume")
            self.team.assign_task(self.lead, self.worker, "Check the result")
            self.team.control(self.worker, "pause")
            self.team.control(self.lead, "pause")

        self.loop.run(assign())
        self.worker_run = self.team.get_agent(self.worker)["run_id"]
        self.missions[self.run].add(self.worker_run)
        self.worker_pending = True

    @precondition(lambda self: self.status == "paused")
    @rule()
    def resume_then_pause(self):
        async def toggle():
            self.team.control(self.lead, "resume")
            self.team.control(self.lead, "pause")

        self.loop.run(toggle())

    async def finish(self, agent):
        if self.team.get_agent(agent)["status"] == "paused":
            self.team.control(agent, "resume")
        result = await asyncio.wait_for(self.team.jobs[agent], 3)
        assert result.status == "completed"
        assert result.root_run_id == self.run
        self.dispatched += 1
        assert self.team.engines[agent].context.constraints[1:] == self.corrections
        if agent == self.lead:
            assert result.mission_usage.calls == len(self.script.requests) - self.prior_calls

    @precondition(lambda self: self.worker_pending)
    @rule()
    def deliver_worker_result(self):
        self.loop.run(self.finish(self.worker))
        self.worker_pending = False
        reports = self.team.get_agent(self.lead)["observations"]
        assert any(
            r.get("target_run_id") == self.run and r["sender"] == self.worker for r in reports
        )

    @precondition(lambda self: self.status == "paused" and not self.worker_pending)
    @rule()
    def deliver(self):
        self.loop.run(self.finish(self.lead))
        self.status = "completed"

    @precondition(
        lambda self: self.status != "cancelled" and (self.worker_pending or not self.worker_run)
    )
    @rule(batch=st.integers(1, 3))
    def corrections_arrive(self, batch):
        async def send():
            for _ in range(batch):
                note = f"Use edition {len(self.corrections)}"
                self.corrections.append(note)
                self.team.send_user_message(self.lead, note)
            if self.status == "completed":
                await self.finish(self.lead)

        self.loop.run(send())

    @precondition(lambda self: self.status == "paused")
    @rule()
    def cancel(self):
        async def stop():
            self.team.control(self.lead, "cancel")
            await asyncio.gather(*self.team.jobs.values())

        self.loop.run(stop())
        self.status = "cancelled"
        if self.worker_pending:
            self.worker_cancelled = True
            self.worker_pending = False

    @rule()
    def restart(self):
        self.loop.run(self.team.close())
        self.team = Swarm(self.config, self.script)

    @invariant()
    def run_ownership_and_accounting(self):
        assert len(self.script.requests) == self.dispatched
        assert self.team.ledger.summary()["calls"] == self.dispatched
        assert self.team.reserved_usd == 0
        if not self.missions:
            return
        lead = self.team.get_agent(self.lead)
        assert lead["run_id"] == self.run and lead["status"] == self.status
        assert lead["run_corrections"] == self.corrections
        for root, runs in self.missions.items():
            assert self.team.records.mission_runs(root) == runs
        if self.worker_cancelled:
            assert self.team.get_agent(self.worker)["status"] == "cancelled"
        if self.worker_pending:
            worker = self.team.get_agent(self.worker)
            assert worker["status"] == "paused"
            assert worker["parent_run_id"] == worker["root_run_id"] == self.run
            assert worker["run_corrections"] == self.corrections

    def teardown(self):
        try:
            self.loop.run(self.team.close())
        finally:
            super().teardown()


TestTeamHistory = TeamHistory.TestCase
TestTeamHistory.settings = settings(max_examples=24, stateful_step_count=10, deadline=None)
