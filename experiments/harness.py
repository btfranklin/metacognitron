"""Research policies on top of the real engine, scheduler and expense ledger."""

import asyncio
import hashlib
import json
import time
from dataclasses import replace
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import Any

from metacognitron.core import Engine, RunLimitError
from metacognitron.core.evaluation import _ThresholdSummarizer
from metacognitron.swarm.budget import BudgetedProvider
from metacognitron.team import Settings, Swarm

from .runtime_tools import LabTools, variants
from .sandbox import Tree, validate
from .scripted import BoundScript, Script


class TrialProvider(BudgetedProvider):
    swarm: "TrialTeam"

    def check_phase(self, amount=Decimal(0)):
        s = self.swarm
        seconds = s.deadline - time.monotonic()
        available = self.swarm_budget()
        if s.dispatched >= s.call_cap:
            constraint = "calls"
        elif seconds <= 0:
            constraint = "time"
        elif amount > available:
            constraint = "cost"
        else:
            return
        s.note(self.agent_id, "phase_limit", dict(
            constraint=constraint, calls_used=s.dispatched, call_cap=s.call_cap,
            seconds_remaining=round(seconds, 3), available_usd=str(available),
            reserved_usd=str(s.reserved_usd), required_usd=str(amount),
            shortfall_usd=str(max(Decimal(0), amount - available)),
        ))
        raise RunLimitError("Phase allowance reached")

    async def wait_for_budget(self, required: Decimal) -> bool:
        self.check_phase()
        timer = asyncio.timeout(self.swarm.deadline - time.monotonic())
        try:
            async with timer:
                if await super().wait_for_budget(required):
                    return True
        except TimeoutError:
            if not timer.expired():
                raise
        # Record only terminal phase limits. An ordinary wake starts a fresh turn.
        self.check_phase(required)
        return False

    async def complete(self, request):
        s = self.swarm
        amount, _ = self.reservation(request)
        # No await between admission and the underlying provider's reservation.
        if s.fatal:
            raise RunLimitError(s.fatal)
        self.check_phase(amount)
        s.dispatched += 1
        try:
            reply = await super().complete(request)
        except RunLimitError:
            raise
        except BaseException as exc:
            s.fatal = f"Provider interruption: {type(exc).__name__}"
            raise
        if reply.model != request.model or s.ledger.summary()["unpriced_calls"]:
            s.fatal = "Unknown price or unexpected model"
            raise RunLimitError(s.fatal)
        return reply


class TrialEngine(Engine):
    tools: LabTools
    summary: _ThresholdSummarizer | None = None

    def _definitions(self):
        return [
            d
            for d in super()._definitions()
            if (self.tools.structured or d["name"] == "run_command")
            and (self.tools.editable or d["name"] != "edit_context")
        ]

    def _can_edit_context(self):
        # Bash can edit the same notes through the mounted file.
        return self.tools.editable

    async def _run_tool(self, call):
        if call.name not in {spec["name"] for spec in self._tool_definitions}:
            return self._save_action(call, "rejected", "Tool unavailable.")
        return await super()._run_tool(call)

    def _resources(self) -> tuple[int, float]:
        calls, seconds = super()._resources()
        if isinstance(self.provider, TrialProvider):
            team = self.provider.swarm
            calls = min(calls, team.call_cap - team.dispatched)
            seconds = min(seconds, team.deadline - time.monotonic())
        return calls, seconds

    async def _step(self):
        provider = self.provider
        if isinstance(provider, TrialProvider):
            provider.check_phase()
        if self.summary:
            used = self.request_token_estimate() - self.limits.output_tokens
            if used >= (self.limits.context_tokens - self.limits.output_tokens) * 0.75:
                await self._fold_tail()
                try:
                    await self.summary.before_step(self)
                except RunLimitError as exc:
                    if await self._defer_for_budget(exc):
                        return None
                    raise
                if self.done:
                    return None
        return await super()._step()


class TrialTeam(Swarm):
    _engine_type = TrialEngine
    fatal = ""

    def __init__(self, root: Path, trial: dict, image: str, provider: Any):
        self.root, self.trial, self.image = root, trial, image
        self.files: Tree = {}
        self.private: dict[str, Tree] = {}
        self.inbox: dict[str, list] = {}
        self.phase = self.dispatched = self.call_cap = 0
        self.started = self.deadline = time.monotonic()
        self.last: dict[str, str] = {}
        self.event_count = 0
        self.lead = ""
        self.budget = Decimal(str(trial["dollars"]))
        settings = Settings(
            root / "unused",
            root / "state",
            model=trial["model"],
            context_tokens=trial["context"],
            output_tokens=trial["output"],
            max_agents=trial["agents"],
            max_calls=trial["calls"],
            agent_budget=self.budget,
            swarm_budget=self.budget,
            allow_shell=True,
        )
        super().__init__(settings, provider, tools_for_agent=self._task_tools)

    def _agent_prompt_names(self):
        coding = ("coding-agent.md",) if self.trial["workload"] == "economy" else ()
        team = ("team-agent.md",) if self.trial["agents"] > 1 else ()
        return (*coding, *team)

    def _task_tools(self, agent_id):
        return LabTools(self, agent_id)

    def note(self, agent, kind, payload):
        if kind == "model_request":
            engine = self.engines[agent]
            payload = dict(
                payload,
                estimated_input=engine._token_count(
                    {k: payload[k] for k in ("instructions", "tools", "input")}
                ),
            )
        row = dict(
            seconds=round(time.monotonic() - self.started, 3),
            phase=self.phase,
            agent=agent,
            kind=kind,
            payload=payload,
            call=self.dispatched,
        )
        self.event_count += 1
        with (self.root / "timeline.jsonl").open("a") as f:
            print(json.dumps(row), file=f)

    def snapshot(self, agent, *, boundary=False):
        validate(self.files)
        objects = self.root / "objects"
        objects.mkdir(exist_ok=True)
        index = {}
        for name, data in self.files.items():
            key = hashlib.sha256(data).hexdigest()
            path = objects / key
            if not path.exists():
                path.write_bytes(data)
            index[name] = key
        if index == self.last and not boundary:
            return
        changes = sorted(
            k for k in index.keys() | self.last.keys() if index.get(k) != self.last.get(k)
        )
        self.last = index
        key = f"snapshot-{self.event_count:06}.json"
        (self.root / key).write_text(json.dumps(index, sort_keys=True))
        self.note(
            agent,
            "phase.end" if boundary else "snapshot",
            dict(
                file=key,
                changed=changes,
                status=self.get_agent(agent)["status"],
                result=self.get_agent(agent)["result"] if boundary else "",
            ),
        )

    def roster(self, agent):
        return {
            "self": agent,
            "agents": [
                {k: a[k] for k in ("name", "id", "status", "role", "parent")}
                for a in self.agents.values()
            ],
        }

    def emit(self, kind, agent_id, text, payload=None):
        if kind in ("agent.observation", "team.assigned", "shared.write", "agent.finished"):
            self.note(agent_id, kind, payload or {})
        if kind == "agent.observation":
            self.inbox.setdefault(agent_id, []).append(payload)
        return super().emit(kind, agent_id, text, payload)

    def _limits(self, options):
        return replace(super()._limits(options), max_seconds=self.trial["seconds"])

    def _prepare_assignment(self, agent, text, options, coordinator, **kwargs):
        e = super()._prepare_assignment(agent, text, options, coordinator, **kwargs)
        assert isinstance(e, TrialEngine)
        tools = e.tools
        assert isinstance(tools, LabTools)
        if not tools.editable:
            e.add_instructions(
                files("metacognitron.core").joinpath("prompts/evaluation-summary.md").read_text()
            )
            e.summary = _ThresholdSummarizer(1)
        e.add_instructions(tools.prompt())
        if not tools.ops:
            e.request_observations = None
        elif "read_shared_context" not in tools.ops:
            e.request_observations = lambda: json.dumps(self.roster(agent["id"]))
        source = (
            BoundScript(self.provider, self, agent["id"])
            if isinstance(self.provider, Script)
            else self.provider
        )
        e.provider = TrialProvider(self, source, agent["id"], e.run_id)
        e.on_event = lambda kind, payload: self.note(agent["id"], kind, payload)
        return e

    def _completion_guard(self, agent_id):
        if agent_id == self.lead and self.trial["mandatory"] and len(self.agents) < 2:
            return variants()["MANDATORY"]
        return super()._completion_guard(agent_id)

    async def phase_run(self, phase, prompt, update):
        self.phase = phase
        fraction = self.trial["fractions"][phase - 1]
        self.call_cap = int(self.trial["calls"] * fraction)
        self.deadline = self.started + self.trial["seconds"] * fraction
        self.settings.swarm_budget = self.budget * Decimal(str(fraction))
        # New evidence belongs to the host and must replace conflicting prior files.
        for key in list(self.files):
            if any(key.startswith(name + "/") or name.startswith(key + "/") for name in update):
                del self.files[key]
        self.files.update(update)
        self.note(self.lead, "phase.start", dict(prompt=prompt))
        if phase == 1:
            self.start_task(self.lead, prompt)
        else:
            for agent, engine in self.engines.items():
                if engine.stop_reason == "Phase allowance reached":
                    engine.stop_reason = None
                    owner = self._agent(agent)
                    owner.current.update(status="completed", error=None)
            self.send_user_message(self.lead, prompt)
        while True:
            active = [j for j in self.jobs.values() if not j.done()]
            if not active:
                for task in self.jobs.values():
                    if not task.cancelled() and task.exception():
                        raise RuntimeError("Scheduler failure") from task.exception()
                break
            remaining = max(0, self.started + self.trial["seconds"] - time.monotonic())
            _, pending = await asyncio.wait(active, timeout=remaining)
            if pending:
                for job in pending:
                    job.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                self.note(self.lead, "timeout", {})
            await asyncio.sleep(0)
            for job in active:
                if not job.cancelled() and job.exception():
                    raise RuntimeError("Scheduler failure") from job.exception()
            if pending:
                break
        self.snapshot(self.lead, boundary=True)
        if self.fatal or self.ledger.summary()["unpriced_calls"]:
            raise RuntimeError(self.fatal or "Unknown charge")
        if self.get_agent(self.lead)["status"] == "error":
            raise RuntimeError(self.get_agent(self.lead)["error"])
        return (
            self.engines[self.lead].stop_reason in (None, "Phase allowance reached")
            and self.get_agent(self.lead)["status"] != "cancelled"
        )
