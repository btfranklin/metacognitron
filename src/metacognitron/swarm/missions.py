"""Read mission assignments and evidence from the existing team and run records."""

import asyncio
import json
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacognitron.core import RunStore
from metacognitron.core.jsonl import LogCorruptionError

if TYPE_CHECKING:
    from .swarm import Swarm


def participant(agent: dict[str, Any], model: str) -> dict[str, Any]:
    """Record identity and assignment at the start of a run, before agent reuse."""
    return {
        **{k: agent.get(k) for k in ("id", "name", "role", "task", "run_id", "status", "parent")},
        "model": model,
    }


def _status(agents: list[dict[str, Any]]) -> str:
    states = {agent["status"] for agent in agents}
    if states - {"error", "blocked", "paused", "cancelled", "unknown", "completed"}:
        states.add("active")
    return next(s for s in (
        "error", "blocked", "active", "paused", "cancelled", "unknown", "completed"
    ) if s in states)


def missions(
    swarm: Swarm, *, current_only: bool = False, root_id: str | None = None
) -> list[dict[str, Any]]:
    # A worker may accept more than one assignment. A run ID identifies exactly one.
    groups: dict[str, dict[str, dict[str, Any]]] = {}
    titles: dict[str, str] = {}
    if not current_only:
        for event in swarm.records.assignments(root_id):
            data = event["payload"]
            root = data["root_run_id"]
            run = data["run_id"]
            if event["kind"] == "agent.task":
                groups.setdefault(root, {})[run] = {**data, "status": "unknown"}
                if run == root:
                    titles[root] = data["task"]
            elif run in groups.get(root, {}):
                groups[root][run]["status"] = data["status"]
    for agent in swarm.agents.values():
        run = agent.get("run_id")
        root = agent.get("root_run_id") or run
        if not run or not root or (root_id is not None and root_id != root):
            continue
        groups.setdefault(root, {})[run] = participant(agent, swarm.agent_model(agent))
        if agent.get("root_task") or run == root:
            titles[root] = agent.get("root_task") or agent["task"]

    if not current_only:
        # A saved run may be the only recoverable unit. Do not use today's assignment.
        known = {a.get("run_id") for a in swarm.agents.values()}
        known.update(run for runs in groups.values() for run in runs)
        for run, owner in swarm.records.unscoped_runs(root_id):
            if run in known or run in groups:
                continue
            agent = swarm.agents.get(owner, {})
            groups[run] = {run: {
                "id": owner, "run_id": run, "name": agent.get("name", "Agent"),
                "role": agent.get("role", ""), "parent": None, "model": "",
                "task": "", "status": "unknown",
            }}
            titles[run] = f"Saved run · {run[:8]}"

    summaries = []
    for root, runs in groups.items():
        latest = swarm.records.mission_events(root, list(runs), limit=1)
        members = list(runs.values())
        summaries.append({
            "id": root,
            "task": titles.get(root) or "Saved assignment",
            "agents": members,
            "status": _status(members),
            "updated_at": latest[0]["time"] if latest else "",
            "last_event_id": latest[0]["id"] if latest else 0,
        })
    return sorted(summaries, key=lambda item: item["last_event_id"], reverse=True)


def mission(swarm: Swarm, mission_id: str) -> dict[str, Any]:
    matches = missions(swarm, root_id=mission_id)
    if not matches:
        raise KeyError("Mission was not found.")
    return matches[0]


def history(
    swarm: Swarm, mission_id: str, *, before: int | None = None, limit: int = 50
) -> dict[str, Any]:
    runs = [agent["run_id"] for agent in mission(swarm, mission_id)["agents"]]
    events = swarm.records.mission_events(mission_id, runs, before=before, limit=limit + 1)
    return {
        "events": events[:limit],
        "next_before": events[limit - 1]["id"] if len(events) > limit else None,
    }


def context_delta(old: str, new: str) -> dict[str, str]:
    """Use complete changed lines for the preview. Keep full text in the run log."""
    before, after = old.splitlines(), new.splitlines()
    removed: list[str] = []
    added: list[str] = []
    for tag, i, j, k, m in SequenceMatcher(None, before, after).get_opcodes():
        if tag != "equal":
            removed.extend(before[i:j])
            added.extend(after[k:m])
    if added and removed:
        change = "revised"
    elif added:
        change = "added"
    elif removed:
        change = "removed"
    else:
        change = "unchanged"
    return {
        "change": change,
        "added": "\n".join(added)[:480],
        "removed": "\n".join(removed)[:480],
    }


def _saved_run(root: Path, run: str, owner: str) -> RunStore:
    if not run or Path(run).name != run or run == "..":
        raise ValueError("Invalid run.")
    folder = root / run
    if folder.is_symlink() or not (folder / "events.jsonl").is_file():
        raise FileNotFoundError
    store = RunStore(folder)
    checkpoint = store.load_checkpoint()
    if checkpoint["agent_id"] != owner or checkpoint["run_id"] != run:
        raise ValueError("Run identity mismatch.")
    return store


def _details(root: Path, event: dict[str, Any]) -> dict[str, Any]:
    """Read large payloads only when a user requests one specific event."""
    data = event["payload"]
    kind = event["kind"]
    targets = {
        "tool.completed": ("tool_action_started", "call_id"),
        "tool.started": ("tool_action_started", "call_id"),
        "context.edited": ("context_edit_accepted", "revision"),
        "model.request": ("model_request", "request_id"),
        "model.reply": ("model_reply", "request_id"),
        "web.search": ("model_reply", "request_id"),
        "agent.finished": ("model_reply", "request_id"),
    }
    if kind == "agent.observation" and "result_excerpt" in data:
        report = json.loads(data["text"])
        if "report_artifact" in report:
            store = _saved_run(root, data["sender_run_id"], data["sender"])
            report = json.loads(store.read_artifact(report["report_artifact"], limit=None))
        if report["agent_id"] != data["sender"] or report["run_id"] != data["sender_run_id"]:
            raise ValueError("Worker report does not match the sender.")
        return {"text": report["result"] or report["error"]}
    if kind not in targets:
        return {}
    if kind == "agent.finished" and data.get("status") != "completed":
        return {"text": data.get("error") or event["text"]}
    store = _saved_run(root, data["run_id"], event["agent_id"])
    target, key = targets[kind]
    details: dict[str, Any] = {}
    if kind == "tool.completed":
        details["text"] = store.read_artifact(data["artifact"], limit=None)
    for item in reversed(store.events()):
        if item["kind"] != target or key not in data or item["payload"].get(key) != data[key]:
            continue
        payload = item["payload"]
        if kind == "context.edited":
            details["after"] = payload["working"]
            if "previous_working" in payload:
                details["before"] = payload["previous_working"]
            else:
                details["unavailable"] = "Only an excerpt of the previous context was saved."
        elif kind == "agent.finished":
            details["text"] = payload["text"]
        else:
            details["record"] = payload
        return details
    details["unavailable"] = "The complete record is unavailable."
    return details


async def evidence(swarm: Swarm, mission_id: str, event_id: int) -> dict[str, Any]:
    runs = [agent["run_id"] for agent in mission(swarm, mission_id)["agents"]]

    def lookup(identifier: int) -> dict[str, Any] | None:
        rows = swarm.records.mission_events(mission_id, runs, event_id=identifier, limit=1)
        return rows[0] if rows else None

    event = lookup(event_id)
    if not event:
        raise KeyError("No such event in this mission.")
    result: dict[str, Any] = {"event": event}
    if source_id := event["payload"].get("source_event_id"):
        if source := lookup(source_id):
            result["source"] = source
    if event["kind"] == "context.edited":
        result["requests"] = swarm.records.run_references(event["payload"]["run_id"], event_id)
    try:
        result.update(await asyncio.to_thread(_details, swarm.settings.state_dir / "runs", event))
    except (KeyError, TypeError, ValueError, OSError, LogCorruptionError):
        result["unavailable"] = "The complete record is unavailable. Inspect the saved run."
    return result
