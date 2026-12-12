"""Schedule agents and publish their actual state."""

import asyncio
import json
from collections.abc import Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from importlib.resources import files
from typing import Any
from uuid import uuid4

from metacognitron.core import Engine, ExpenseLedger, Limits, ModelRequest, RunStore, Usage
from metacognitron.core.engine import RunLimitError
from metacognitron.core.provider import ToolSet

from .evidence import search_sources, source_match
from .records import Records
from .routing import AUTO_CODE, WORKER_CONTEXT, ModelRoutes, canonical
from .selection import SelectionRequest, load_profiles, selection_reply_event
from .settings import Settings
from .tools import CodingTools, TeamTools

ACTIVE = {"thinking", "reading", "writing", "running", "editing_context", "sharing"}
AVAILABLE = {"idle", "completed"}


def now() -> str:
    return datetime.now(UTC).isoformat()


class BudgetedProvider:
    def __init__(self, swarm: "Swarm", provider: Any, agent_id: str, run_id: str):
        self.swarm, self.provider, self.agent_id, self.run_id = swarm, provider, agent_id, run_id

    def search_route(self, model: str) -> str | None:
        return self.swarm._search_route(model)

    def swarm_budget(self) -> Decimal:
        total = self.swarm.ledger.summary()
        if total["unpriced_calls"]:
            raise RunLimitError("A request has unknown cost. Inspect the expense log first.")
        return (
            self.swarm.settings.swarm_budget - Decimal(total["total_usd"]) - self.swarm.reserved_usd
        )

    def available_budget(self) -> Decimal:
        available = self.swarm_budget()
        run = self.swarm.ledger.summary(run_id=self.run_id)
        engine = self.swarm.engines.get(self.agent_id)
        cap = self.swarm.settings.agent_budget
        if engine and engine.run_id == self.run_id:
            cap = min(cap, engine.limits.max_cost_usd)
        return min(available, cap - Decimal(run["total_usd"]))

    @asynccontextmanager
    async def reserve(self, amount: Decimal):
        async with self.swarm.budget_lock:
            if amount > self.available_budget():
                raise RunLimitError("The next request could exceed the cost budget.")
            self.swarm.reserved_usd += amount
        try:
            yield
        finally:
            async with self.swarm.budget_lock:
                self.swarm.reserved_usd -= amount

    async def complete(self, request: ModelRequest) -> Any:
        input_bound = (
            len(
                json.dumps(
                    {
                        "instructions": request.instructions,
                        "input": request.input,
                        "tools": request.tools,
                    },
                    ensure_ascii=False,
                ).encode()
            )
            + 512
        )
        ledger = self.swarm.ledger
        if isinstance(self.provider, ModelRoutes):
            reserve = self.provider.quote(
                request.model, ledger, input_bound, request.max_output_tokens
            )
        else:
            quotes = [
                ledger.estimate(
                    request.model,
                    Usage(input_bound, request.max_output_tokens, cache_write_tokens=w),
                )
                for w in (0, input_bound)
            ]
            if None in quotes:
                raise RunLimitError(
                    "This model has no verified price. Add a rate before running it."
                )
            reserve = max(q for q in quotes if q is not None)
        if request.web_search:
            route = self.search_route(request.model)
            if route is None:
                raise RunLimitError(f"Hosted web search is unavailable for {request.model}.")
            try:
                reserve += ledger.web_search_reserve(
                    route, request.model, input_bound, request.max_output_tokens
                )
            except ValueError as exc:
                raise RunLimitError(str(exc)) from exc
        async with self.reserve(reserve):
            if isinstance(self.provider, ModelRoutes):
                reply = await self.provider.dispatch(request, self.run_id, ledger)
            else:
                reply = await self.provider.complete(request)
            engine = self.swarm.engines[self.agent_id]
            ledger.record(
                self.run_id, self.agent_id, reply, request_id=f"{self.run_id}:{engine.calls_used}"
            )
            return reply


class Swarm:
    def __init__(
        self,
        settings: Settings,
        provider: Any,
        *,
        tools_for_agent: Callable[[str], ToolSet] | None = None,
        instructions: str = "",
    ):
        self.tools_for_agent = tools_for_agent
        self.instructions = instructions
        self.settings = settings
        if tools_for_agent is None:
            self.settings.workspace.mkdir(parents=True, exist_ok=True)
        self.records = Records(settings.state_dir / "swarm.sqlite")
        saved_workspace = self.records.setting("workspace")
        if tools_for_agent is None and saved_workspace:
            from pathlib import Path

            self.settings.workspace = Path(saved_workspace)
        saved_shell = self.records.setting("allow_shell")
        if tools_for_agent is None and saved_shell is not None:
            self.settings.allow_shell = saved_shell == "true"
        self.provider = provider
        self.ledger = ExpenseLedger(settings.state_dir / "expenses.jsonl")
        self.agents = {agent["id"]: agent for agent in self.records.agents()}
        self.engines: dict[str, Engine] = {}
        self.jobs: dict[str, asyncio.Task[None]] = {}
        self.pause_signals: dict[str, asyncio.Event] = {}
        self.queues: set[asyncio.Queue[dict[str, Any]]] = set()
        self.workspace_lock = asyncio.Lock()
        self.budget_lock = asyncio.Lock()
        self.delegation_lock = asyncio.Lock()
        self.reserved_usd = Decimal("0")
        self.closing = False
        try:
            self._recover_expenses()
        except Exception:
            self.records.close()
            raise
        for agent in self.agents.values():
            if agent["status"] in ACTIVE:
                agent["status"] = "paused"
                agent["activity"] = "Stopped after service restart. Inspect and resume."
                self.records.save_agent(agent)

    def _recover_expenses(self) -> None:
        """Reconcile every saved run before any new request can spend."""
        self.ledger.records()
        runs = self.settings.state_dir / "runs"
        if not runs.exists():
            return
        for directory in sorted(runs.iterdir()):
            if not directory.is_dir() or directory.is_symlink():
                continue
            store = RunStore(directory)
            try:
                checkpoint = store.load_checkpoint()
            except FileNotFoundError:
                owner = next(
                    (
                        agent["id"]
                        for agent in self.agents.values()
                        if agent.get("run_id") == directory.name
                    ),
                    "unknown",
                )
            else:
                if checkpoint["run_id"] != directory.name:
                    raise ValueError(f"Run identity does not match {directory.name}.")
                owner = checkpoint["agent_id"]
            self.ledger.recover_requests(store, directory.name, owner)

    def emit(
        self, kind: str, agent_id: str | None, text: str, payload: dict[str, Any] | None = None
    ) -> None:
        if kind == "shared.write" and agent_id and payload:
            entry = payload.get("entry") or {}
            if run_id := entry.get("run_id"):
                payload = {
                    **payload,
                    "run_id": run_id,
                    **self.source_evidence(run_id, entry["text"]),
                }
        event = self.records.event(
            {
                "kind": kind,
                "agent_id": agent_id,
                "time": now(),
                "text": text,
                "payload": payload or {},
            }
        )
        for queue in self.queues:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait({"type": "activity", "data": event})
        self.publish()

    def publish(self) -> None:
        if not self.queues:
            return
        state = self.state()
        for queue in self.queues:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait({"type": "state", "data": state})

    def set_activity(self, agent_id: str, status: str, activity: str) -> None:
        agent = self.get_agent(agent_id)
        # A pause takes effect at the next model or tool boundary.
        if agent["status"] != "paused":
            agent["status"] = status
        agent["activity"] = activity
        self.records.save_agent(agent)
        self.publish()

    def get_agent(self, agent_id: str) -> dict[str, Any]:
        if agent_id not in self.agents:
            raise KeyError("Agent was not found.")
        return self.agents[agent_id]

    def _has_task(self, agent_id: str) -> bool:
        agent = self.get_agent(agent_id)
        job = self.jobs.get(agent_id)
        return agent["status"] in ACTIVE | {"paused"} or (job is not None and not job.done())

    def _available_to(self, agent_id: str, requester: str) -> bool:
        agent = self.get_agent(agent_id)
        if agent_id == requester or agent["status"] not in AVAILABLE or self._has_task(agent_id):
            return False
        ancestor = self.get_agent(requester).get("parent")
        while ancestor:
            if ancestor == agent_id:
                return False
            ancestor = self.get_agent(ancestor).get("parent")
        parent = agent.get("parent")
        return not parent or parent == requester or not self._has_task(parent)

    def team(self, agent_id: str) -> dict[str, Any]:
        agent = self.get_agent(agent_id)
        peers = []
        for peer in self.agents.values():
            peers.append(
                {
                    **{
                        key: peer.get(key)
                        for key in ("id", "name", "role", "status", "parent", "run_id")
                    },
                    "model": self.agent_model(peer),
                    "available": self._available_to(peer["id"], agent_id),
                    "task": peer["task"][:600],
                    "task_truncated": len(peer["task"]) > 600,
                    "result": peer["result"][:600],
                    "result_truncated": len(peer["result"]) > 600,
                }
            )
        shared = self.records.shared()
        owners = {
            peer["id"]
            for peer in self.agents.values()
            if peer.get("root_run_id") == agent.get("root_run_id")
        }
        shared.sort(key=lambda entry: entry["owner"] not in owners)
        return {
            "self": {
                **{
                    key: agent.get(key)
                    for key in ("id", "name", "role", "parent", "run_id", "root_run_id")
                },
                "model": self.agent_model(agent),
            },
            "agents": peers,
            "shared": [
                {**entry, "text": entry["text"][:600], "truncated": len(entry["text"]) > 600}
                for entry in shared[:8]
            ],
            "shared_count": len(shared),
        }

    def assign_task(self, sender_id: str, agent_id: str, text: str) -> dict[str, Any]:
        sender = self.get_agent(sender_id)
        if not sender["task"] or not self._has_task(sender_id):
            raise ValueError("Start a user task before assigning work to a peer.")
        if not self._available_to(agent_id, sender_id):
            raise ValueError(
                "This peer is not available. Read the team state before assigning work."
            )
        self.start_task(agent_id, text, parent=sender_id)
        target = self.get_agent(agent_id)
        self.emit(
            "team.assigned",
            sender_id,
            f"Assigned work to {target['name']}",
            {
                "target": agent_id,
                "task": text,
                "run_id": sender.get("run_id"),
                "target_run_id": target.get("run_id"),
            },
        )
        return target

    async def delegate_task(
        self, sender_id: str, name: str, task: str, call_id: str
    ) -> dict[str, Any]:
        if not isinstance(task, str) or not task.strip() or len(task) > 24000:
            raise ValueError("Use task text from 1 to 24000 characters.")
        async with self.delegation_lock:
            sender = self.get_agent(sender_id)
            if not sender["task"] or not self._has_task(sender_id):
                raise ValueError("Start a user task before assigning work to a peer.")
            engine = self.engines[sender_id]
            engine.check_action_instructions()
            delegation_id = f"{engine.run_id}:selection:{call_id}"
            for peer in self.agents.values():
                if peer.get("delegation_id") == delegation_id:
                    return peer
            agent = self._new_agent(name, "Worker")
            if isinstance(self.provider, ModelRoutes):
                try:
                    agent["worker_model"] = await self._select_worker(engine, task, delegation_id)
                except RunLimitError as exc:
                    raise ValueError(str(exc)) from exc
            else:
                agent["worker_model"] = self.settings.model
        await self.pause_signals[sender_id].wait()
        engine.check_action_instructions()
        for peer in self.agents.values():
            if peer.get("delegation_id") == delegation_id:
                return peer
        if self.closing or not self._has_task(sender_id):
            raise ValueError("The parent task stopped before worker creation.")
        if len(self.agents) >= self.settings.max_agents:
            raise ValueError("The swarm has reached its agent limit.")
        agent["delegation_id"] = delegation_id
        self.agents[agent["id"]] = agent
        try:
            return self.assign_task(sender_id, agent["id"], task)
        except Exception:
            if agent["id"] not in self.jobs:
                self.agents.pop(agent["id"])
                self.engines.pop(agent["id"], None)
                self.pause_signals.pop(agent["id"], None)
            raise

    async def _select_worker(self, engine: Engine, task: str, request_id: str) -> str:
        routes = self.provider
        assert isinstance(routes, ModelRoutes)
        store = engine.store
        events = [
            event for event in store.events() if event["payload"].get("request_id") == request_id
        ]
        for event in events:
            if event["kind"] == "worker_model_selected":
                return str(event["payload"]["model"])
        saved = next(
            (event["payload"] for event in events if event["kind"] == "selection_reply"), None
        )
        if saved is None and any(event["kind"] == "selection_request" for event in events):
            raise ValueError("The previous selection outcome is unknown. Inspect the expense log.")

        budget = BudgetedProvider(self, routes, engine.agent_id, engine.run_id)
        prompts = files("metacognitron.swarm").joinpath("prompts")
        preview = replace(
            engine._model_request(),
            input=[
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "task": engine.context.task,
                            "assignment": task,
                            "constraints": engine.context.constraints,
                            "team": self.team(engine.agent_id),
                            "delegation_rules": prompts.joinpath("delegated-agent.md").read_text(),
                        }
                    ),
                }
            ],
        )
        outputs = engine.limits.output_tokens
        inputs = engine.request_token_estimate(preview) - outputs
        profiles = load_profiles(routes)
        quotes = {}
        available = min(engine.limits.max_cost_usd, budget.swarm_budget())
        for model in profiles:
            context_limit = WORKER_CONTEXT.get(model)
            if not context_limit or not routes.route(model):
                continue
            if inputs + outputs > min(context_limit, engine.limits.context_tokens):
                continue
            search_route = routes.search_route(model)
            if engine.web_search and search_route is None:
                continue
            price = routes.quote(model, self.ledger, inputs, outputs)
            if engine.web_search and search_route is not None:
                price += self.ledger.web_search_reserve(search_route, model, inputs, outputs)
            if price <= available:
                quotes[model] = price
        if not quotes:
            if engine.web_search:
                raise ValueError("No worker model meets the hosted search and run limits.")
            raise ValueError("No worker model meets the credential, context, and budget limits.")

        if saved:
            raw = saved["raw_usage"]
        elif len(quotes) == 1:
            raw = {"shortlist": list(quotes), "elapsed_seconds": 0, "error": None}
        else:
            request = SelectionRequest.build(
                routes, task, {model: profiles[model] for model in quotes}
            )
            bound = len(json.dumps(request.body, ensure_ascii=False).encode()) + 512
            reserve = self.ledger.estimate(
                request.rate_model, Usage(bound, request.output_tokens, cache_write_tokens=bound)
            )
            if reserve is None:
                raise ValueError("The selector has no verified price.")
            async with budget.reserve(reserve):
                store.append(
                    "selection_request",
                    {
                        "request_id": request_id,
                        "model": request.rate_model,
                        "kind": "selection",
                        "route": request.route,
                        "eligible": list(quotes),
                    },
                )
                try:
                    reply = await request.complete(routes, request_id)
                except (Exception, asyncio.CancelledError) as exc:
                    self.ledger.record_unknown(
                        engine.run_id,
                        engine.agent_id,
                        request_id,
                        request.rate_model,
                        "Selector request stopped before usage was verified.",
                        request_id,
                        kind="selection",
                        route=request.route,
                    )
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    raise ValueError("Selector request failed. Inspect the expense log.") from exc
                store.append("selection_reply", selection_reply_event(request_id, reply))
                self.ledger.record(engine.run_id, engine.agent_id, reply, request_id)
            raw = reply.raw_usage or {}

        if raw["error"]:
            raise ValueError(raw["error"])
        if not raw["shortlist"]:
            raise ValueError("The selector found no suitable model for this assignment.")
        available = min(engine.limits.max_cost_usd, budget.swarm_budget())
        shortlist = [
            model for model in quotes if model in raw["shortlist"] and quotes[model] <= available
        ]
        if not shortlist:
            raise ValueError("No shortlisted model meets the assignment and remaining budget.")
        model = min(shortlist, key=quotes.__getitem__)
        charge = next(
            (row["cost_usd"] for row in self.ledger.records() if row["request_id"] == request_id),
            "0",
        )
        store.append(
            "worker_model_selected",
            {
                "request_id": request_id,
                "model": model,
                "shortlist": raw["shortlist"],
                "eligible": list(quotes),
                "estimated_input_tokens": inputs,
                "output_allowance": outputs,
                "estimated_costs_usd": {key: str(value) for key, value in quotes.items()},
                "selector_cost_usd": charge,
                "elapsed_seconds": raw["elapsed_seconds"],
            },
        )
        return model

    def _pending_children(self, agent_id: str) -> list[dict[str, Any]]:
        agent = self.get_agent(agent_id)
        return [
            peer
            for peer in self.agents.values()
            if peer.get("parent") == agent_id
            and peer.get("root_run_id") == agent.get("root_run_id")
            and peer["status"] in ACTIVE | {"paused"}
        ]

    def _completion_guard(self, agent_id: str) -> str | None:
        agent = self.get_agent(agent_id)
        pending = self._pending_children(agent_id)
        if pending:
            return "Assigned agents are still working: " + ", ".join(
                f"{peer['name']} ({peer['status']})" for peer in pending
            )
        if agent["observations"]:
            return "New team messages arrived during this request. Read them before finishing."
        return None

    def _new_agent(self, name: str, role: str) -> dict[str, Any]:
        if len(self.agents) >= self.settings.max_agents:
            raise ValueError("The swarm has reached its agent limit.")
        if not isinstance(name, str) or not name.strip() or len(name) > 48 or len(role) > 80:
            raise ValueError("Use a name up to 48 characters and a role up to 80 characters.")
        agent: dict[str, Any] = {
            "id": str(uuid4()),
            "name": name.strip(),
            "role": role.strip() or "Builder",
            "status": "idle",
            "task": "",
            "result": "",
            "error": None,
            "context_tokens": 0,
            "context_limit": self.settings.context_tokens,
            "calls": 0,
            "cost_usd": "0",
            "unpriced_calls": 0,
            "messages": [],
            "activity": "Ready",
            "run_id": None,
            "parent": None,
            "root_run_id": None,
            "observations": [],
        }
        return agent

    def create_agent(self, name: str, role: str) -> dict[str, Any]:
        agent = self._new_agent(name, role)
        self.agents[agent["id"]] = agent
        self.records.save_agent(agent)
        self.emit("agent.created", agent["id"], f"{agent['name']} joined")
        return agent

    def _limits(self, options: dict[str, Any]) -> Limits:
        return Limits(
            context_tokens=self.settings.context_tokens,
            output_tokens=self.settings.output_tokens,
            max_calls=min(
                self.settings.max_calls, options.get("max_calls", self.settings.max_calls)
            ),
            max_cost_usd=min(
                self.settings.agent_budget,
                Decimal(options.get("max_cost_usd", self.settings.agent_budget)),
            ),
        )

    def _default_model(self) -> str:
        return (
            self.provider.model if isinstance(self.provider, ModelRoutes) else self.settings.model
        )

    def _search_route(self, model: str) -> str | None:
        if isinstance(self.provider, ModelRoutes):
            return self.provider.search_route(model)
        if getattr(self.provider, "supports_web_search", False):
            return getattr(self.provider, "backend", None)
        return None

    def _task_options(self) -> dict[str, Any]:
        default = self._default_model()
        models = []
        if isinstance(self.provider, ModelRoutes):
            for model in dict.fromkeys((default, *self.provider.candidates)):
                route = self.provider.route(model)
                if not route:
                    continue
                if model == AUTO_CODE:
                    try:
                        self.provider.prices(model, self.ledger)
                    except RunLimitError:
                        continue
                elif self.ledger.model_rates(model.split("/", 1)[-1]) is None:
                    continue
                models.append(
                    {"id": model, "route": route, "web_search": bool(self._search_route(model))}
                )
        elif self.provider is not None and self.ledger.model_rates(default) is not None:
            models.append(
                {
                    "id": default,
                    "route": getattr(self.provider, "backend", None),
                    "web_search": self._search_route(default) in {"openai", "openrouter"},
                }
            )
        return {
            "default_model": default,
            "models": models,
            "max_calls": self.settings.max_calls,
            "max_cost_usd": str(self.settings.agent_budget),
        }

    def agent_model(self, agent: dict[str, Any]) -> str:
        return str(
            (agent.get("run_options") or {}).get("model")
            or agent.get("worker_model")
            or self._default_model()
        )

    def _engine(self, agent: dict[str, Any], resume: bool = False) -> Engine:
        run_id = agent["run_id"]
        store = RunStore(self.settings.state_dir / "runs" / run_id)
        budgeted = BudgetedProvider(self, self.provider, agent["id"], run_id)
        tools = (
            TeamTools(self, agent["id"], self.tools_for_agent(agent["id"]))
            if self.tools_for_agent is not None
            else CodingTools(self, agent["id"])
        )
        options = agent.get("run_options") or {}
        kwargs = {
            "run_id": run_id,
            "agent_id": agent["id"],
            "task": agent.get("root_task") or agent["task"],
            "provider": budgeted,
            "model_route": self.provider.route if isinstance(self.provider, ModelRoutes) else None,
            "store": store,
            "ledger": self.ledger,
            "tools": tools,
            "limits": self._limits(options),
            "model": self.agent_model(agent),
            "on_event": lambda kind, payload: self._engine_event(agent["id"], kind, payload),
            "request_observations": lambda: json.dumps(self.team(agent["id"])),
            "completion_guard": lambda: self._completion_guard(agent["id"]),
        }
        engine = (
            Engine.resume(**kwargs)
            if resume
            else Engine(**kwargs, web_search=options.get("web_search", False))
        )
        if not resume:
            prompts = files("metacognitron.swarm").joinpath("prompts")
            identity = f"Agent name: {agent['name']}. Role: {agent['role']}."
            if self.tools_for_agent is None:
                engine.add_instructions(prompts.joinpath("coding-agent.md").read_text())
                identity = (
                    f"Workspace: {self.settings.workspace}. Shell permission: "
                    f"{self.settings.allow_shell}. {identity}"
                )
            engine.add_instructions(prompts.joinpath("team-agent.md").read_text())
            engine.add_instructions(self.instructions)
            engine.steer(identity)
        return engine

    def start_task(
        self,
        agent_id: str,
        text: str,
        parent: str | None = None,
        *,
        model: str | None = None,
        web_search: bool = False,
        max_calls: int | None = None,
        max_cost_usd: Decimal | None = None,
    ) -> None:
        agent = self.get_agent(agent_id)
        if agent_id in self.jobs and not self.jobs[agent_id].done():
            raise ValueError("This agent has a task. Send a message to steer it.")
        if agent["status"] == "paused":
            raise ValueError("Resume or cancel the paused task before starting another task.")
        if self._pending_children(agent_id):
            raise ValueError("Finish or cancel assigned agents before starting another task.")
        if not text.strip() or len(text) > 24000:
            raise ValueError("Use task text from 1 to 24000 characters.")
        if self.provider is None:
            raise ValueError("No model key is available. Configure credentials before starting.")
        selected = str(agent.get("worker_model") or self._default_model())
        coordinator = self.get_agent(parent) if parent else None
        if parent:
            parent_engine = self.engines[parent]
            web_search = parent_engine.web_search
            max_calls = parent_engine.limits.max_calls
            max_cost_usd = parent_engine.limits.max_cost_usd
            if web_search and self._search_route(selected) is None:
                selected = parent_engine.model
        if model is not None:
            selected = canonical(model) if isinstance(self.provider, ModelRoutes) else model
            if selected not in {choice["id"] for choice in self._task_options()["models"]}:
                raise ValueError("Choose a priced model available to the configured provider.")
        if web_search and self._search_route(selected) not in {"openai", "openrouter"}:
            raise ValueError(f"Hosted web search is unavailable for {selected}.")
        if max_calls is not None and not 1 <= max_calls <= self.settings.max_calls:
            raise ValueError(f"Use a call limit from 1 to {self.settings.max_calls}.")
        if max_cost_usd is not None and (
            not max_cost_usd.is_finite() or not 0 < max_cost_usd <= self.settings.agent_budget
        ):
            raise ValueError(
                f"Use a cost limit above 0 and at most {self.settings.agent_budget} USD."
            )
        options = {
            "model": selected,
            "web_search": web_search,
            "max_calls": max_calls if max_calls is not None else self.settings.max_calls,
            "max_cost_usd": str(
                max_cost_usd if max_cost_usd is not None else self.settings.agent_budget
            ),
        }
        previous = agent
        agent = {**previous, "messages": list(previous["messages"])}
        if previous["run_id"] is not None:
            agent.pop("pending_user_messages", None)
        run_id = str(uuid4())
        agent.update(
            task=text.strip(),
            result="",
            error=None,
            status="thinking",
            calls=0,
            run_id=run_id,
            parent=parent,
            root_run_id=coordinator["root_run_id"] if coordinator else run_id,
            run_options=options,
            activity="Starting task",
            task_message_start=len(agent["messages"]),
            root_task=(coordinator.get("root_task") or coordinator["task"])
            if coordinator else None,
        )
        agent["messages"].append(
            {"role": "assistant" if parent else "user", "text": text, "time": now()}
        )
        engine = self._engine(agent)
        if coordinator:
            engine.add_instructions(
                files("metacognitron.swarm").joinpath("prompts/delegated-agent.md").read_text()
            )
            engine.context.working = (
                files("metacognitron.swarm")
                .joinpath("prompts/assigned-task.md")
                .read_text()
                .format(parent=parent, task=text)
            )
            for message in coordinator["messages"][coordinator.get("task_message_start", 0) :]:
                if message["role"] == "user" and message["text"] != agent["root_task"]:
                    engine.steer(message["text"])
        engine.save_checkpoint()
        self.records.save_agent(agent)
        previous.pop("pending_user_messages", None)
        previous.update(agent)
        self.engines[agent_id] = engine
        signal = asyncio.Event()
        signal.set()
        self.pause_signals[agent_id] = signal
        self._launch(agent_id)
        self.emit("agent.task", agent_id, f"{agent['name']} started a task")

    async def run_task(
        self,
        agent_id: str,
        text: str,
        *,
        model: str | None = None,
        web_search: bool = False,
        max_calls: int | None = None,
        max_cost_usd: Decimal | None = None,
    ) -> dict[str, Any]:
        """Start a task and return its agent record when the job stops."""
        self.start_task(
            agent_id,
            text,
            model=model,
            web_search=web_search,
            max_calls=max_calls,
            max_cost_usd=max_cost_usd,
        )
        await asyncio.shield(self.jobs[agent_id])
        return deepcopy(self._agent_summary(self.get_agent(agent_id)))

    def _launch(self, agent_id: str) -> None:
        job = asyncio.create_task(self._run(agent_id))
        self.jobs[agent_id] = job
        job.add_done_callback(lambda finished: self._after_task(agent_id, finished))

    def _after_task(self, agent_id: str, job: asyncio.Task[None]) -> None:
        if not self.closing and self.jobs.get(agent_id) is job:
            self._wake(agent_id)

    def _wake(self, agent_id: str) -> None:
        agent = self.get_agent(agent_id)
        if self.closing or agent["status"] != "completed" or self._has_task(agent_id):
            return
        same_task = any(
            item.get("root_run_id") == agent.get("root_run_id")
            and item.get("root_run_id") is not None
            for item in agent["observations"]
        )
        if not same_task and not agent.get("pending_user_messages"):
            return
        try:
            engine = self.engines.get(agent_id) or self._engine(agent, resume=True)
        except ValueError as exc:
            agent.update(status="blocked", error=str(exc), activity="Continuation needs inspection")
            self.records.save_agent(agent)
            self.emit("agent.blocked", agent_id, agent["activity"])
            return
        if engine.stop_reason:
            return
        engine.context.working += "\n\n" + files("metacognitron.swarm").joinpath(
            "prompts/task-continuation.md"
        ).read_text().format(result=engine.result or "")
        engine.context.revision += 1
        engine.done, engine.result = False, None
        self.engines[agent_id] = engine
        agent.update(status="thinking", result="", activity="Continuing assigned task")
        self.pause_signals[agent_id] = asyncio.Event()
        self.pause_signals[agent_id].set()
        self.records.save_agent(agent)
        self._launch(agent_id)
        self.emit("agent.woken", agent_id, f"{agent['name']} continued its task")

    @staticmethod
    def _validate_message(text: str) -> None:
        if not text.strip() or len(text) > 24000:
            raise ValueError("Use message text from 1 to 24000 characters.")

    def send_user_message(self, agent_id: str, text: str) -> None:
        self._validate_message(text)
        agent = self.get_agent(agent_id)
        agent["messages"].append({"role": "user", "text": text, "time": now()})
        engine = self.engines.get(agent_id)
        if engine is not None and not engine.done:
            engine.steer(text)
        else:
            agent.setdefault("pending_user_messages", []).append(text)
        self.records.save_agent(agent)
        self.emit("agent.message", agent_id, "User message received")
        self._wake(agent_id)
        for child in self.agents.values():
            if (
                child.get("parent") == agent_id
                and child.get("root_run_id") == agent.get("root_run_id")
                and child["status"] in ACTIVE | {"paused", "completed"}
            ):
                self.send_user_message(child["id"], text)

    def send_peer_observation(
        self, agent_id: str, text: str, *, sender: str, result_excerpt: str | None = None
    ) -> None:
        self._validate_message(text)
        agent = self.get_agent(agent_id)
        source = self.get_agent(sender)
        if sender == agent_id:
            raise ValueError("Send a message to another agent.")
        observation = {"sender": sender, "text": text, "root_run_id": source.get("root_run_id")}
        agent["observations"].append(observation)
        self.records.save_agent(agent)
        self.emit(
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
        self._wake(agent_id)

    def control(self, agent_id: str, action: str) -> None:
        agent = self.get_agent(agent_id)
        job = self.jobs.get(agent_id)
        if action == "pause":
            if job is None or job.done():
                raise ValueError("This agent has no running task.")
            self.pause_signals[agent_id].clear()
            agent["status"] = "paused"
            agent["activity"] = "Pause requested. Current action will finish."
        elif action == "resume":
            if agent["status"] != "paused":
                raise ValueError("This agent has no paused task.")
            if job is None or job.done():
                engine = self._engine(agent, resume=True)
                if engine.stop_reason or engine.done:
                    raise ValueError(engine.stop_reason or "This saved task has already finished.")
                self.engines[agent_id] = engine
                self.pause_signals[agent_id] = asyncio.Event()
                self._launch(agent_id)
            self.pause_signals[agent_id].set()
            agent["status"] = "thinking"
            agent["activity"] = "Resuming task"
        elif action == "cancel":
            if job and not job.done():
                job.cancel()
            agent["status"] = "cancelled"
            agent["activity"] = "Task cancelled"
            for child in self._pending_children(agent_id):
                self.control(child["id"], "cancel")
        else:
            raise ValueError("Use pause, resume, or cancel.")
        self.records.save_agent(agent)
        self.emit(f"agent.{action}", agent_id, agent["activity"])

    async def _run(self, agent_id: str) -> None:
        agent = self.get_agent(agent_id)
        engine = self.engines[agent_id]
        try:
            await engine.checkpoint()
            while not engine.done:
                await self.pause_signals[agent_id].wait()
                if agent["status"] == "cancelled":
                    break
                for text in agent.pop("pending_user_messages", []):
                    engine.steer(text)
                for observation in agent["observations"]:
                    engine.context.working += "\n\n" + files("metacognitron.swarm").joinpath(
                        "prompts/peer-observation.md"
                    ).read_text().format(observation=json.dumps(observation))
                    engine.context.revision += 1
                agent["observations"] = []
                self.set_activity(agent_id, "thinking", "Requesting model action")
                reply = await engine.step()
                agent["calls"] = engine.calls_used
                agent["context_tokens"] = (
                    engine.request_token_estimate() - engine.limits.output_tokens
                )
                await engine.checkpoint()
                self.records.save_agent(agent)
                self.publish()
                if reply is not None and not reply.calls and not engine.done:
                    self.set_activity(agent_id, "sharing", "Waiting for assigned agents")
                    jobs = [
                        self.jobs[peer["id"]]
                        for peer in self._pending_children(agent_id)
                        if peer["id"] in self.jobs and not self.jobs[peer["id"]].done()
                    ]
                    if jobs:
                        await asyncio.wait(jobs, timeout=20)
                    elif self._pending_children(agent_id):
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
                    agent["messages"].append(
                        {"role": "assistant", "text": agent["result"], "time": now()}
                    )
        except asyncio.CancelledError:
            agent["status"] = "paused" if self.closing else "cancelled"
            agent["activity"] = "Service stopped" if self.closing else "Task cancelled"
            await engine.checkpoint()
        except Exception as exc:
            agent["status"] = "blocked" if isinstance(exc, RunLimitError) else "error"
            agent["error"] = str(exc)
            agent["activity"] = "Task stopped"
            await engine.checkpoint()
        finally:
            agent["calls"] = engine.calls_used
            self.records.save_agent(agent)
            self.emit("agent.finished", agent_id, agent["activity"])
            parent = agent.get("parent")
            if parent and not self.closing:
                self.send_peer_observation(
                    parent,
                    json.dumps(
                        {
                            "agent_id": agent_id,
                            "run_id": agent["run_id"],
                            "status": agent["status"],
                            "task": agent["task"],
                            "result": agent["result"],
                            "error": agent["error"],
                        }
                    ),
                    sender=agent_id,
                    result_excerpt=(agent["result"] or agent["error"] or agent["activity"])[:320],
                )

    def source_evidence(self, run_id: str, text: str) -> dict[str, Any]:
        for event in self.records.run_events(run_id, ("web.search", "tool.completed")):
            if match := source_match(event, text):
                return {"source_event_id": event["id"], "source_match": match}
        return {}

    def _search_events(self, agent_id: str, payload: dict[str, Any]) -> None:
        engine = self.engines[agent_id]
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
                if isinstance(queries, list) else []
            )
            self.emit(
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

    def _engine_event(self, agent_id: str, kind: str, payload: dict[str, Any]) -> None:
        if kind == "model_request":
            self.set_activity(agent_id, "thinking", "Model is working")
            engine = self.engines[agent_id]
            excerpt = engine.context.working[:480]
            evidence = {}
            for edit in self.records.run_events(engine.run_id, ("context.edited",), limit=1):
                retained = edit["payload"]["after"]
                if retained and retained in engine.context.working and any(
                    isinstance(item.get("content"), str) and retained in item["content"]
                    for item in payload["input"]
                ):
                    excerpt = retained
                    evidence = {"source_event_id": edit["id"], "source_match": "exact_excerpt"}
            self.emit(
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
            self.set_activity(agent_id, status, f"Using {tool}")
            evidence = {
                "run_id": self.engines[agent_id].run_id,
                "call_id": payload["call_id"],
                "tool": tool,
            }
            path = payload["arguments"].get("path")
            if isinstance(path, str):
                evidence["path"] = path[:300]
            self.emit("tool.started", agent_id, f"Using {tool}", evidence)
        elif kind == "model_reply":
            model = payload["model"]
            self.get_agent(agent_id)["model"] = model
            self.records.save_agent(self.get_agent(agent_id))
            self.emit(
                "model.reply", agent_id, f"Response from {model}",
                {
                    "model": model,
                    "run_id": self.engines[agent_id].run_id,
                    "request_id": payload["request_id"],
                },
            )
            self._search_events(agent_id, payload)
        elif kind == "context_edit_accepted":
            run_id = self.engines[agent_id].run_id
            self.set_activity(agent_id, "editing_context", "Updated working context")
            evidence = (
                self.source_evidence(run_id, payload["after"])
                if payload["after"] != payload["before"]
                else {}
            )
            self.emit(
                "context.edited",
                agent_id,
                "Working context updated",
                {
                    "run_id": run_id,
                    "estimated_tokens": payload["estimated_tokens"],
                    "revision": payload["revision"],
                    "before": payload["before"],
                    "after": payload["after"],
                    **evidence,
                },
            )
        elif kind == "context_edit_rejected":
            self.emit("context.rejected", agent_id, payload["reason"])
        elif kind == "completion_deferred":
            self.emit("team.waiting", agent_id, payload["reason"])
        elif kind == "tool_action_completed":
            run_id = self.engines[agent_id].run_id
            call_id = payload["call_id"]
            path = next(
                (
                    event["payload"]["path"]
                    for event in self.records.run_events(run_id, ("tool.started",), limit=1)
                    if event["payload"]["call_id"] == call_id and "path" in event["payload"]
                ),
                None,
            )
            self.emit(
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
            self.emit("tool.unknown", agent_id, payload["error"])

    def _agent_summary(self, agent: dict[str, Any]) -> dict[str, Any]:
        expenses = self.ledger.summary(agent_id=agent["id"])
        return {
            **agent,
            "model": self.agent_model(agent),
            "cost_usd": expenses["total_usd"],
            "unpriced_calls": expenses["unpriced_calls"],
        }

    def _recent_events(self) -> list[dict[str, Any]]:
        timeline = {event["id"]: event for event in self.records.events()}
        evidence = ("tool.completed", "context.edited", "model.request", "web.search")
        recent = {
            (event["payload"].get("run_id"), event["kind"]) for event in timeline.values()
        }
        for agent in self.agents.values():
            if run_id := agent["run_id"]:
                for kind in evidence:
                    if (run_id, kind) not in recent:
                        timeline.update(
                            (event["id"], event)
                            for event in self.records.run_events(run_id, (kind,), limit=1)
                        )
        return [timeline[event_id] for event_id in sorted(timeline)]

    def state(self) -> dict[str, Any]:
        return {
            "workspace": str(self.settings.workspace),
            "model": self.settings.model,
            "routing_policy": (
                self.provider.policy if isinstance(self.provider, ModelRoutes) else "fixed"
            ),
            "provider_ready": self.provider is not None,
            "task_options": self._task_options(),
            "allow_shell": self.tools_for_agent is None and self.settings.allow_shell,
            "agents": [self._agent_summary(agent) for agent in self.agents.values()],
            "shared": self.records.shared(),
            "expenses": self.ledger.summary(),
            "events": self._recent_events(),
            "limits": {
                "max_agents": self.settings.max_agents,
                "swarm_budget_usd": str(self.settings.swarm_budget),
            },
        }

    def context(self, agent_id: str) -> dict[str, Any]:
        agent = self.get_agent(agent_id)
        engine = self.engines.get(agent_id)
        if engine:
            context = engine.context
            store = engine.store
        elif agent["run_id"]:
            from metacognitron.core import Context

            store = RunStore(self.settings.state_dir / "runs" / agent["run_id"])
            context = Context.restore(store.load_checkpoint()["context"])
        else:
            return {"protected": "", "working": "", "revision": 0, "artifacts": []}
        artifacts = [
            "artifact:" + path.name for path in store.artifacts_dir.iterdir() if path.is_file()
        ]
        return {
            "protected": context.protected_text,
            "working": context.working,
            "revision": getattr(context, "revision", 0),
            "artifacts": artifacts,
        }

    def workspace(self, path: str, allow_shell: bool) -> None:
        from pathlib import Path

        if any(agent["status"] in ACTIVE | {"paused"} for agent in self.agents.values()):
            raise ValueError("Stop all tasks before changing the workspace or shell permission.")
        target = Path(path).expanduser().resolve()
        if not target.is_dir() or target == Path("/") or target == Path.home():
            raise ValueError("Choose an existing project directory.")
        self.settings.workspace = target
        self.settings.allow_shell = allow_shell
        self.records.setting("workspace", str(target))
        self.records.setting("allow_shell", str(allow_shell).lower())
        self.emit("workspace.changed", None, "Workspace settings updated")

    async def close(self) -> None:
        self.closing = True
        tasks = [task for task in self.jobs.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.records.close()
        if self.provider and hasattr(self.provider, "close"):
            await self.provider.close()
