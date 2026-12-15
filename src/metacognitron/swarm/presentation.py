"""Build disconnected workbench snapshots."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .evidence import search_sources, source_match
from .missions import context_delta, missions
from .routing import ModelRoutes

if TYPE_CHECKING:
    from .swarm import Swarm


def _agent_summary(swarm: Swarm, agent: dict[str, Any]) -> dict[str, Any]:
    expenses = swarm.ledger.summary(agent_id=agent["id"])
    return {
        **agent,
        "last_reply_model": agent.get("model"),
        "model": swarm.agent_model(agent),
        "cost_usd": expenses["total_usd"],
        "unpriced_calls": expenses["unpriced_calls"],
    }


def _recent_events(swarm: Swarm) -> list[dict[str, Any]]:
    timeline = {event["id"]: event for event in swarm.records.events()}
    evidence = ("tool.completed", "context.edited", "model.request", "web.search")
    recent = {(event["payload"].get("run_id"), event["kind"]) for event in timeline.values()}
    milestones = (
        "agent.task",
        "agent.finished",
        "agent.observation",
        "agent.blocked",
        "team.assigned",
        "team.waiting",
        "shared.write",
        "context.edited",
        "web.search",
        "agent.message",
        "agent.pause",
        "agent.cancel",
        "agent.resume",
        "agent.woken",
        "tool.unknown",
        "workspace.write",
    )
    for agent in swarm.agents.values():
        if run_id := agent["run_id"]:
            # Traffic in a different mission must not empty this run's journal on reload.
            if len(timeline) >= 100 and sum((run_id, kind) in recent for kind in milestones) < 3:
                for event in swarm.records.run_events(run_id, milestones, limit=3):
                    timeline[event["id"]] = event
            for kind in evidence:
                if (run_id, kind) not in recent:
                    timeline.update(
                        (event["id"], event)
                        for event in swarm.records.run_events(run_id, (kind,), limit=1)
                    )
    return [timeline[event_id] for event_id in sorted(timeline)]


def workbench_state(swarm: Swarm) -> dict[str, Any]:
    return {
        "workspace": str(swarm.settings.workspace),
        "model": swarm.settings.model,
        "routing_policy": (
            swarm.provider.policy if isinstance(swarm.provider, ModelRoutes) else "fixed"
        ),
        "provider_ready": swarm.provider is not None,
        "task_options": swarm._task_options(),
        "allow_shell": swarm.tools_for_agent is None and swarm.settings.allow_shell,
        "agents": [_agent_summary(swarm, agent) for agent in swarm.agents.values()],
        "missions": missions(swarm, current_only=True),
        "shared": swarm.records.shared(),
        "expenses": swarm.ledger.summary(),
        "summary_expense_revision": swarm.summary_expense_revision,
        "events": _recent_events(swarm),
        "limits": {
            "max_agents": swarm.settings.max_agents,
            "swarm_budget_usd": str(swarm.settings.swarm_budget),
        },
    }


def source_evidence(swarm: Swarm, run_id: str, text: str) -> dict[str, Any]:
    for event in swarm.records.run_events(run_id, ("web.search", "tool.completed")):
        if match := source_match(event, text):
            return {"source_event_id": event["id"], "source_match": match}
    return {}


def _search_events(swarm: Swarm, agent_id: str, payload: dict[str, Any]) -> None:
    engine = swarm.engines[agent_id]
    if not engine.web_search:
        return
    for item in payload.get("web_search", []):
        action = item.get("action")
        if action not in {"search", "open_page", "find_in_page", "citations", "unknown"}:
            continue
        sources = search_sources(item.get("sources"))
        citations = search_sources(item.get("citations"))
        if action == "citations" and not citations:
            continue
        queries = item.get("queries") or [item.get("query")]
        query_previews = (
            [query[:300] for query in queries[:5] if isinstance(query, str)]
            if isinstance(queries, list)
            else []
        )
        swarm.emit(
            "web.search",
            agent_id,
            {
                "search": "Searched the web",
                "open_page": "Opened a web page",
                "find_in_page": "Searched within a web page",
                "citations": "Received web citations",
                "unknown": "Received a provider web action",
            }[action],
            {
                "run_id": engine.run_id,
                "request_id": payload["request_id"],
                "action": action,
                "status": item.get("status"),
                "sources": sources,
                "citations": citations,
                "queries": query_previews,
            },
        )


def engine_event(
    swarm: Swarm, agent_id: str, run_id: str, kind: str, payload: dict[str, Any]
) -> None:
    engine = swarm.engines.get(agent_id)
    if not engine or engine.run_id != run_id:
        return
    if kind == "budget_wait":
        swarm.set_activity(agent_id, "thinking", "Waiting for pending team charges")
    elif kind == "model_request":
        swarm.set_activity(agent_id, "thinking", "Model is working")
        excerpt = engine.context.working[:480]
        evidence = {}
        for edit in swarm.records.run_events(engine.run_id, ("context.edited",), limit=1):
            if edit["payload"].get("change") in {"removed", "unchanged"}:
                continue
            retained = edit["payload"]["after"]
            if (
                retained
                and retained in engine.context.working
                and any(
                    isinstance(item.get("content"), str) and retained in item["content"]
                    for item in payload["input"]
                )
            ):
                excerpt = retained
                evidence = {"source_event_id": edit["id"], "source_match": "exact_excerpt"}
        swarm.emit(
            "model.request",
            agent_id,
            "Model request sent",
            {
                "model": payload["model"],
                "route": payload["route"],
                "run_id": engine.run_id,
                "request_id": payload["request_id"],
                "revision": engine.context.revision,
                "excerpt": excerpt,
                **evidence,
            },
        )
    elif kind == "tool_action_started":
        tool = payload["name"]
        status = (
            "reading"
            if tool in {"read_file", "search_files", "list_files"}
            else "sharing"
            if "context" in tool or "agent" in tool or tool == "delegate_task"
            else "running"
            if tool == "run_command"
            else "writing"
        )
        swarm.set_activity(agent_id, status, f"Using {tool}")
        evidence = {
            "run_id": run_id,
            "call_id": payload["call_id"],
            "tool": tool,
        }
        path = payload["arguments"].get("path")
        if isinstance(path, str):
            evidence["path"] = path[:300]
        swarm.emit("tool.started", agent_id, f"Using {tool}", evidence)
    elif kind == "model_reply":
        model = payload["model"]
        swarm._agent(agent_id).current["model"] = model
        swarm.records.save_agent(swarm._agent(agent_id))
        swarm.emit(
            "model.reply",
            agent_id,
            f"Response from {model}",
            {
                "model": model,
                "run_id": run_id,
                "request_id": payload["request_id"],
            },
        )
        _search_events(swarm, agent_id, payload)
    elif kind == "context_edit_accepted":
        swarm.set_activity(agent_id, "editing_context", "Updated working context")
        delta = context_delta(payload["previous_working"], payload["working"])
        evidence = source_evidence(swarm, run_id, delta["added"]) if delta["added"] else {}
        swarm.emit(
            "context.edited",
            agent_id,
            "Working context updated",
            {
                "run_id": run_id,
                "estimated_tokens": payload["estimated_tokens"],
                "revision": payload["revision"],
                "before": payload["before"],
                "after": payload["after"],
                **delta,
                **evidence,
            },
        )
    elif kind == "context_edit_rejected":
        swarm.emit("context.rejected", agent_id, payload["reason"])
    elif kind == "completion_deferred":
        swarm.emit("team.waiting", agent_id, payload["reason"])
    elif kind == "tool_action_completed":
        call_id = payload["call_id"]
        path = next(
            (
                event["payload"]["path"]
                for event in swarm.records.run_events(run_id, ("tool.started",), limit=1)
                if event["payload"]["call_id"] == call_id and "path" in event["payload"]
            ),
            None,
        )
        swarm.emit(
            "tool.completed",
            agent_id,
            f"Finished {payload['name']}",
            {
                "run_id": run_id,
                "call_id": call_id,
                "tool": payload["name"],
                "path": path,
                "artifact": payload["artifact"],
                "result": payload["result"][:2000],
            },
        )
    elif kind == "tool_action_unknown":
        swarm.emit("tool.unknown", agent_id, payload["error"])
