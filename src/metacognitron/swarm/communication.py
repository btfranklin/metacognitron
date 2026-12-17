"""Build team observations and deliver messages to the right assignments."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from metacognitron.core import RunStore

from .assignments import ACTIVE

if TYPE_CHECKING:
    from .swarm import Swarm


def team_snapshot(
    swarm: Swarm, agent_id: str, candidate: dict[str, Any] | None = None
) -> dict[str, Any]:
    members = swarm.agents
    if candidate is not None:
        members[agent_id] = candidate
    agent = members[agent_id]
    peers = []
    for peer in members.values():
        peers.append(
            {
                **{
                    key: peer.get(key)
                    for key in ("id", "name", "role", "status", "parent", "run_id")
                },
                "model": swarm.agent_model(peer),
                "available": swarm._available_to(peer["id"], agent_id, members),
                "task": peer["task"][:600],
                "task_truncated": len(peer["task"]) > 600,
                "result": peer["result"][:600],
                "result_truncated": len(peer["result"]) > 600,
            }
        )
    shared = swarm.records.shared()
    owners = {
        peer["id"]
        for peer in members.values()
        if peer.get("root_run_id") == agent.get("root_run_id")
    }
    shared.sort(key=lambda entry: entry["owner"] not in owners)
    return {
        "self": {
            **{
                key: agent.get(key)
                for key in ("id", "name", "role", "parent", "run_id", "root_run_id")
            },
            "model": swarm.agent_model(agent),
        },
        "agents": peers,
        "shared": [
            {**entry, "text": entry["text"][:600], "truncated": len(entry["text"]) > 600}
            for entry in shared[:8]
        ],
        "shared_count": len(shared),
    }


def send_user_message(swarm: Swarm, agent_id: str, text: str) -> None:
    swarm._validate_message(text)
    owner = swarm._agent(agent_id)
    agent = owner.current
    if agent["status"] in ACTIVE | {"paused", "completed"}:
        swarm._check_workspace(agent)
        agent["run_corrections"].append(text)
    owner.messages.append({"role": "user", "text": text, "time": datetime.now(UTC).isoformat()})
    engine = swarm.engines.get(agent_id)
    # A follow-up can queue a message and wake the engine before its first step.
    # Keep later corrections behind it until execution drains the queue.
    if engine is not None and not engine.done and not agent.get("pending_user_messages"):
        engine.steer(text)
    else:
        agent.setdefault("pending_user_messages", []).append(text)
    swarm.records.save_agent(owner)
    swarm.emit("agent.message", agent_id, "User message received", {"text": text})
    swarm._wake(agent_id)
    for child in swarm.agents.values():
        if (
            child.get("parent") == agent_id
            and child.get("parent_run_id") == agent.get("run_id")
            and child["status"] in ACTIVE | {"paused", "completed"}
        ):
            swarm.send_user_message(child["id"], text)


def send_peer_observation(
    swarm: Swarm, agent_id: str, text: str, *, sender: str, result_excerpt: str | None = None
) -> None:
    swarm._validate_message(text)
    owner = swarm._agent(agent_id)
    agent = owner.current
    source = swarm.get_agent(sender)
    if sender == agent_id:
        raise ValueError("Send a message to another agent.")
    observation = {"sender": sender, "text": text, "root_run_id": source.get("root_run_id")}
    if result_excerpt is not None:
        observation["target_run_id"] = agent["run_id"]
    agent["observations"].append(observation)
    swarm.records.save_agent(owner)
    swarm.emit(
        "agent.observation",
        agent_id,
        f"Message from {source['name']}",
        {
            **observation,
            "run_id": agent.get("run_id"),
            "sender_run_id": source.get("run_id"),
            **({"result_excerpt": result_excerpt} if result_excerpt is not None else {}),
        },
    )
    swarm._wake(agent_id)


def report_to_parent(swarm: Swarm, parent: str, agent: dict[str, Any], store: RunStore) -> None:
    if swarm.get_agent(parent)["run_id"] != agent.get("parent_run_id"):
        # The original mission retains the finished event and the full assignment.
        return
    report = {
        "agent_id": agent["id"],
        "run_id": agent["run_id"],
        "status": agent["status"],
        "task": agent["task"],
        "result": agent["result"],
        "error": agent["error"],
    }
    text = json.dumps(report, ensure_ascii=False)
    excerpt = (agent["result"] or agent["error"] or agent["activity"])[:320]
    if len(text.encode()) > 4000:
        # Keep the notification small. The parent can import the complete report.
        text = json.dumps(
            {
                "agent_id": agent["id"],
                "run_id": agent["run_id"],
                "status": agent["status"],
                "excerpt": excerpt,
                "report_artifact": store.save_artifact(text),
            },
            ensure_ascii=False,
        )
    swarm.send_peer_observation(parent, text, sender=agent["id"], result_excerpt=excerpt)
