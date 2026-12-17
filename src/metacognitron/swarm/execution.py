"""Run one assignment and freeze its outcome before the agent can be reused."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from importlib.resources import files
from typing import TYPE_CHECKING

from metacognitron.core import Engine
from metacognitron.core.engine import RunLimitError

from .assignments import Agent, RunResult, UsageSummary
from .communication import report_to_parent

if TYPE_CHECKING:
    from .swarm import Swarm


async def execute_assignment(swarm: Swarm, owner: Agent, engine: Engine) -> RunResult:
    agent_id = owner.id
    agent = owner.current
    try:
        await engine.checkpoint()
        while not engine.done:
            await engine.wait_while_paused(swarm.pause_signals[agent_id])
            if agent["status"] == "cancelled":
                break
            for text in agent.pop("pending_user_messages", []):
                engine.steer(text)
            for observation in agent["observations"]:
                engine.context.working += "\n\n" + files("metacognitron.swarm").joinpath(
                    "prompts/peer-observation.md"
                ).read_text().format(observation=json.dumps(observation, ensure_ascii=False))
                engine.context.revision += 1
            agent["observations"] = []
            swarm.set_activity(agent_id, "thinking", "Requesting model action")
            reply = await engine.step()
            agent["calls"] = engine.calls_used
            agent["context_tokens"] = engine.request_token_estimate() - engine.limits.output_tokens
            await engine.checkpoint()
            swarm.records.save_agent(owner)
            swarm.publish()
            # Give woken assignments a chance to reserve before this agent starts again.
            if swarm.budget_waiters and not engine.done:
                await asyncio.sleep(0)
            if reply is not None and not reply.calls and not engine.done:
                swarm.set_activity(agent_id, "sharing", "Waiting for assigned agents")
                jobs = [
                    swarm.jobs[peer["id"]]
                    for peer in swarm._pending_children(agent_id)
                    if peer["id"] in swarm.jobs and not swarm.jobs[peer["id"]].done()
                ]
                if jobs:
                    await asyncio.wait(jobs, timeout=20)
                elif swarm._pending_children(agent_id):
                    await asyncio.sleep(20)
        if agent["status"] != "cancelled":
            if engine.stop_reason:
                agent["status"] = "blocked"
                agent["error"] = engine.stop_reason
                agent["activity"] = "Task needs inspection"
            else:
                agent["status"] = "completed"
                agent["result"] = engine.result or ""
                agent["activity"] = "Task complete"
                owner.messages.append(
                    {
                        "role": "assistant",
                        "text": agent["result"],
                        "time": datetime.now(UTC).isoformat(),
                    }
                )
    except asyncio.CancelledError:
        agent["status"] = "paused" if swarm.closing else "cancelled"
        agent["activity"] = "Service stopped" if swarm.closing else "Task cancelled"
        await engine.checkpoint()
    except Exception as exc:
        agent["status"] = "blocked" if isinstance(exc, RunLimitError) else "error"
        agent["error"] = str(exc)
        agent["activity"] = "Task stopped"
        await engine.checkpoint()
    finally:
        agent["calls"] = engine.calls_used
        swarm.records.save_agent(owner)
        swarm.emit(
            "agent.finished",
            agent_id,
            agent["activity"],
            {
                "status": agent["status"],
                "request_id": f"{engine.run_id}:{engine.calls_used}",
                "result": agent["result"][:480],
                "error": (agent["error"] or "")[:480],
            },
        )
        parent = agent.get("parent")
        if parent and not swarm.closing:
            report_to_parent(swarm, parent, owner.snapshot(), engine.store)

    return result_for(swarm, owner, engine)


def result_for(swarm: Swarm, owner: Agent, engine: Engine) -> RunResult:
    run = owner.current
    root = run["root_run_id"]
    return RunResult(
        agent_id=owner.id,
        run_id=engine.run_id,
        root_run_id=root,
        model=engine.model,
        status=run["status"],
        output=run["result"],
        error=run["error"],
        usage=UsageSummary.for_runs(swarm.ledger, {engine.run_id}),
        mission_usage=UsageSummary.for_runs(swarm.ledger, swarm.records.mission_runs(root)),
    )
