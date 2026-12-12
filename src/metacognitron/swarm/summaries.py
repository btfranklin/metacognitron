"""Optional, observer-only summaries. This service never enters the agent loop."""

import asyncio
import json
import re
from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from importlib.resources import files
from time import time
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from metacognitron.core import ExpenseLedger, ModelRequest

from .missions import mission
from .routing import AUTO_CODE, ModelRoutes
from .swarm import Swarm


class SummaryOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)
    model: str | None = Field(default=None, max_length=200)
    max_cost_usd: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)


class Statement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=160)
    event_ids: list[int] = Field(min_length=1, max_length=4)


class AgentUpdate(Statement):
    agent_id: str
    text: str = Field(min_length=1, max_length=90)


class Report(Statement):
    agent_updates: list[AgentUpdate] = Field(max_length=4)


def _validate(text: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    report = Report.model_validate_json(text)
    authors = {event["id"]: event["agent_id"] for event in events}
    if not set(report.event_ids) <= authors.keys():
        raise ValueError("Unknown event ID.")
    seen = set()
    for update in report.agent_updates:
        if update.agent_id in seen or any(
            authors.get(key) != update.agent_id for key in update.event_ids
        ):
            raise ValueError("Invalid agent reference.")
        seen.add(update.agent_id)
    return {**report.model_dump(), "event_id": events[0]["id"]}


# Send only these event fields. Never forward entire records or tool results.
_FIELDS = {
    "agent.task": ("task",),
    "agent.finished": ("status", "result"),
    "agent.blocked": (),
    "agent.message": (),
    "agent.pause": (),
    "agent.resume": (),
    "agent.cancel": (),
    "agent.woken": (),
    "agent.observation": ("result_excerpt",),
    "team.assigned": ("task",),
    "team.waiting": (),
    "context.edited": ("change", "added", "removed"),
    "web.search": ("action", "status"),
    "tool.completed": ("tool",),
    "tool.unknown": (),
    "shared.write": (),
}
_SENSITIVE = re.compile(
    r"password|secret|api[_ -]?key|access[_ -]?token|authorization|bearer\s|private key"
    r"|sk-[\w-]{8}|gh[pousr]_|AIza[\w-]{8}|://\S+:\S+@|-----BEGIN",
    re.IGNORECASE,
)


def _excerpt(value: str, swarm: Swarm) -> str:
    settings = swarm.settings
    keys = (settings.api_key, settings.google_key, settings.openrouter_key)
    if _SENSITIVE.search(value) or any(key and key in value for key in keys):
        return "[omitted]"
    return " ".join(value.split())[:180]


def _events(swarm: Swarm, item: dict[str, Any]) -> list[dict[str, Any]]:
    agents = {agent["id"]: agent for agent in item["agents"]}
    runs = {agent["run_id"]: agent for agent in item["agents"]}
    selected: list[dict[str, Any]] = []
    for event in swarm.records.mission_events(item["id"], list(runs), limit=100):
        kind, payload = event["kind"], event["payload"]
        if kind not in _FIELDS:
            continue
        author = agents.get(event["agent_id"])
        if not author or author["run_id"] != payload.get("run_id"):
            continue
        if kind == "tool.completed" and payload.get("tool") not in {
            "write_file", "replace_text", "apply_patch", "run_command"
        }:
            continue
        if kind == "context.edited" and payload.get("change") == "unchanged":
            continue
        facts = {
            field: _excerpt(payload[field], swarm)
            for field in _FIELDS[kind] if isinstance(payload.get(field), str)
        }
        if kind == "agent.observation":
            # The record belongs to the recipient, but the sender wrote the report.
            sender = agents.get(payload.get("sender"))
            if not sender or sender["run_id"] != payload.get("sender_run_id"):
                continue
            facts["recipient"] = _excerpt(author["name"], swarm)
            author = sender
        elif kind == "team.assigned" and payload.get("target_run_id") in runs:
            facts["recipient"] = _excerpt(runs[payload["target_run_id"]]["name"], swarm)
        selected.append({
            "id": event["id"],
            "agent_id": author["id"],
            "name": _excerpt(author["name"], swarm),
            "kind": kind,
            **facts,
        })
        if len(selected) == 10:
            break
    return selected


def install_summaries(
    app: FastAPI, swarm: Swarm
) -> Callable[[dict[str, Any], int | None], dict[str, Any]]:
    ledger = ExpenseLedger(swarm.settings.state_dir / "summary-expenses.jsonl")
    busy: set[str] = set()
    path = "/api/missions/{mission_id}/summary"

    def save(mid: str, state: dict[str, Any]) -> None:
        swarm.records.setting(f"summary:{mid}", json.dumps(state))

    def load(mid: str) -> dict[str, Any]:
        state = json.loads(swarm.records.setting(f"summary:{mid}") or "{}")
        # A restart can leave a reservation without a receipt. Do not retry it.
        pending = state.get("pending")
        if pending and mid not in busy:
            recovered = ledger.record_for_request(mid, pending) is None
            if recovered:
                ledger.record_unknown(
                    mid, "workbench", pending, state["model"], "Interrupted summary",
                    pending, kind="summary", route=state["route"],
                )
            del state["pending"]
            save(mid, state)
            if recovered:
                swarm.publish_summary_expenses()
        return state

    def view(mid: str, state: dict[str, Any], latest: int, notice: str | None = None):
        usage = ledger.summary(run_id=mid)
        enabled = state.get("enabled", False)
        current = state.get("event_id") == latest
        if usage["unpriced_calls"]:
            notice = "Summary cost is unknown. Further summaries have stopped."
        return {
            "enabled": enabled,
            "model": state.get("model"),
            "max_cost_usd": state.get("max_cost_usd", "0.10"),
            "spent_usd": usage["total_usd"],
            "unpriced_calls": usage["unpriced_calls"],
            "summary": state.get("report") if enabled and current and not notice else None,
            "notice": notice or (state.get("notice") if current and enabled else None),
        }

    def route(model: str | None) -> str | None:
        if not isinstance(swarm.provider, ModelRoutes) or model == AUTO_CODE:
            return None
        for option in swarm._task_options()["models"]:
            if option["id"] == model:
                return option["route"]
        return None

    @app.get(path)
    async def get(mission_id: str):
        item = mission(swarm, mission_id)
        state = load(mission_id)
        events = _events(swarm, item) if state.get("enabled") else []
        return view(mission_id, state, events[0]["id"] if events else 0)

    @app.put(path)
    async def configure(mission_id: str, body: SummaryOptions):
        mission(swarm, mission_id)
        state = load(mission_id)
        if body.enabled:
            selected = route(body.model)
            if not selected or body.max_cost_usd is None:
                raise ValueError("Select an available fixed model and a summary budget.")
            if mission_id in busy:
                raise ValueError("Wait for the current summary before changing the settings.")
            if (body.model, selected) != (state.get("model"), state.get("route")):
                state.pop("event_id", None)
                state.pop("report", None)
            state.update(model=body.model, route=selected, max_cost_usd=str(body.max_cost_usd))
        state["enabled"] = body.enabled
        save(mission_id, state)
        return await get(mission_id)

    @app.post(path)
    async def refresh(mission_id: str):
        mid = mission_id
        item = mission(swarm, mid)
        state = load(mid)
        if not state.get("enabled"):
            return view(mid, state, 0)
        events = _events(swarm, item)
        latest = events[0]["id"] if events else 0
        usage = ledger.summary(run_id=mid)
        if (
            not latest or usage["unpriced_calls"] or mid in busy
            or latest == state.get("event_id") or time() - state.get("started", 0) < 30
        ):
            return view(mid, state, latest)
        model = state["model"]
        if route(model) != state["route"]:
            return view(mid, state, latest, "The model route changed. Check summary settings.")
        instructions = files("metacognitron.swarm").joinpath("prompts/mission-summary.md")
        data = {"assignment": _excerpt(item["task"], swarm), "events": events}
        request = ModelRequest(
            instructions.read_text(encoding="utf-8"),
            [{"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
            [], 512, model,
        )
        bound = len(request.instructions.encode()) + len(json.dumps(request.input).encode()) + 512
        provider = swarm.provider
        profile = provider.catalog.get(model)
        if profile and bound + request.max_output_tokens > profile.context_tokens:
            return view(mid, state, latest, "The summary exceeds this model's context limit.")
        quote = provider.quote(model, ledger, bound, request.max_output_tokens)
        if Decimal(usage["total_usd"]) + quote > Decimal(state["max_cost_usd"]):
            return view(mid, state, latest, "The remaining summary budget is too small.")
        # Reserve one call per mission before the first await. Save across tab and server restarts.
        attempt = str(uuid4())
        state.update(started=time(), pending=attempt, report=None, notice=None, event_id=latest)
        save(mid, state)
        busy.add(mid)
        recorded = False
        try:
            swarm.publish_summary_expenses()
            async with asyncio.timeout(25):
                reply = await provider.dispatch(request, attempt, ledger)
            reply = replace(reply, raw_usage={**(reply.raw_usage or {}), "kind": "summary"})
            receipt = ledger.record(mid, "workbench", reply, attempt)
            if receipt["request_id"] != attempt:
                raise ValueError("The summary provider reused a receipt.")
            recorded = True
        except (Exception, asyncio.CancelledError) as exc:
            ledger.record_unknown(
                mid, "workbench", attempt, model, "Summary cost could not be verified.",
                attempt, kind="summary", route=state["route"],
            )
            recorded = True
            if isinstance(exc, asyncio.CancelledError):
                raise
        else:
            try:
                if reply.status != "completed" or reply.calls:
                    raise ValueError("Incomplete summary.")
                state["report"] = _validate(reply.text, events)
            except ValueError:
                state["notice"] = "Could not verify the summary. Showing recorded activity."
        finally:
            try:
                if recorded:
                    # The user may have disabled summaries while the request was in flight.
                    state["enabled"] = load(mid)["enabled"]
                    state.pop("pending")
                    save(mid, state)
            finally:
                busy.discard(mid)
                swarm.publish_summary_expenses()
        return await get(mid)

    def summary_expenses(agents: dict[str, Any], limit: int | None) -> dict[str, Any]:
        # Include interrupted requests even if the user opens Expenses first.
        for key in swarm.records.setting_keys("summary:"):
            load(key.removeprefix("summary:"))
        summary = ledger.summary()
        combined = None
        if not (busy or summary["unpriced_calls"] or agents["unpriced_calls"]):
            combined = str(Decimal(summary["total_usd"]) + Decimal(agents["total_usd"]))
        records = ledger.records() if limit is None else ledger.recent_records(limit)
        return {"summary": summary, "records": records, "combined_usd": combined}

    @app.get("/api/summary-expenses")
    async def expenses():
        return summary_expenses(swarm.ledger.summary(), None)

    return summary_expenses
