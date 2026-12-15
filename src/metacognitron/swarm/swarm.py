"""Schedule agents and publish their actual state."""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from metacognitron.core import Engine, ExpenseLedger, Limits, ModelRequest, RunStore
from metacognitron.core.engine import RunLimitError
from metacognitron.core.provider import ToolSet

from .assignments import ACTIVE, AVAILABLE, Agent, RunResult
from .budget import BudgetedProvider
from .communication import send_peer_observation, send_user_message, team_snapshot
from .execution import execute_assignment
from .missions import participant
from .presentation import engine_event, source_evidence, workbench_state
from .records import Records
from .routing import AUTO_CODE, ModelRoutes, canonical
from .selection import select_worker
from .settings import Settings
from .tools import CodingTools, TeamTools


def now() -> str:
    return datetime.now(UTC).isoformat()


class Swarm:
    _engine_type = Engine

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
            self.settings.workspace = Path(saved_workspace)
        saved_shell = self.records.setting("allow_shell")
        if tools_for_agent is None and saved_shell is not None:
            self.settings.allow_shell = saved_shell == "true"
        self.provider = provider
        self.ledger = ExpenseLedger(settings.state_dir / "expenses.jsonl")
        self.summary_expense_revision = 0
        try:
            self._agents = {agent.id: agent for agent in self.records.agents()}
        except Exception:
            self.records.close()
            raise
        self.engines: dict[str, Engine] = {}
        self.jobs: dict[str, asyncio.Task[RunResult]] = {}
        self.pause_signals: dict[str, asyncio.Event] = {}
        self.queues: set[asyncio.Queue[dict[str, Any]]] = set()
        self.workspace_lock = asyncio.Lock()
        self.budget_lock = asyncio.Lock()
        self.budget_waiters: dict[str, asyncio.Event] = {}
        self.delegation_lock = asyncio.Lock()
        self.reserved_usd = Decimal("0")
        self.closing = False
        try:
            self._recover_expenses()
        except Exception:
            self.records.close()
            raise
        for owner in self._agents.values():
            agent = owner.current
            if agent["status"] in ACTIVE:
                agent["status"] = "paused"
                agent["activity"] = "Stopped after service restart. Inspect and resume."
                self.records.save_agent(owner)

    def _recover_expenses(self) -> None:
        """Reconcile every saved run before any new request can spend."""
        self.ledger.summary()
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
                    **source_evidence(self, run_id, entry["text"]),
                }
        agent = self._agents[agent_id].current if agent_id in self._agents else None
        if agent and agent.get("run_id"):
            payload = {
                "run_id": agent["run_id"],
                "root_run_id": agent.get("root_run_id") or agent["run_id"],
                **(payload or {}),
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

    def publish_summary_expenses(self) -> None:
        self.summary_expense_revision += 1
        self.publish()

    def set_activity(self, agent_id: str, status: str, activity: str) -> None:
        owner = self._agent(agent_id)
        agent = owner.current
        # A pause takes effect at the next model or tool boundary.
        if agent["status"] != "paused":
            agent["status"] = status
        agent["activity"] = activity
        self.records.save_agent(owner)
        self.publish()

    @property
    def agents(self) -> dict[str, dict[str, Any]]:
        return {key: owner.snapshot() for key, owner in self._agents.items()}

    def _agent(self, agent_id: str) -> Agent:
        if agent_id not in self._agents:
            raise KeyError("Agent was not found.")
        return self._agents[agent_id]

    def get_agent(self, agent_id: str) -> dict[str, Any]:
        return self._agent(agent_id).snapshot()

    def _has_task(self, agent_id: str) -> bool:
        agent = self._agent(agent_id).current
        job = self.jobs.get(agent_id)
        return agent["status"] in ACTIVE | {"paused"} or (job is not None and not job.done())

    def _available_to(
        self, agent_id: str, requester: str, members: dict[str, dict[str, Any]] | None = None
    ) -> bool:
        members = members if members is not None else self.agents
        agent = members[agent_id]
        if agent_id == requester or agent["status"] not in AVAILABLE or self._has_task(agent_id):
            return False
        link = members[requester]
        while parent := link.get("parent"):
            if members[parent]["run_id"] != link.get("parent_run_id"):
                break
            if parent == agent_id:
                return False
            link = members[parent]
        parent = agent.get("parent")
        return (
            not parent
            or parent == requester
            or members[parent]["run_id"] != agent.get("parent_run_id")
            or not self._has_task(parent)
        )

    def team(self, agent_id: str) -> dict[str, Any]:
        return team_snapshot(self, agent_id)

    def assign_task(self, sender_id: str, agent_id: str, text: str) -> dict[str, Any]:
        sender = self.get_agent(sender_id)
        if not sender["task"] or not self._has_task(sender_id):
            raise ValueError("Start a user task before assigning work to a peer.")
        if not self._available_to(agent_id, sender_id):
            raise ValueError(
                "This peer is not available. Read the team state before assigning work."
            )
        self.start_task(agent_id, text, parent=sender_id)
        return self._announce_assignment(sender, agent_id, text)

    def _announce_assignment(
        self, sender: dict[str, Any], agent_id: str, text: str
    ) -> dict[str, Any]:
        sender_id = sender["id"]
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
        agent["delegation_id"] = delegation_id
        options = {
            "model": self._default_model(),
            "web_search": engine.web_search,
            "max_calls": engine.limits.max_calls,
            "max_cost_usd": str(engine.limits.max_cost_usd),
        }
        # Stage the real first turn, including the host's tools and user corrections.
        # A rejected proposal must not leave a worker or a run in the project.
        with TemporaryDirectory(dir=self.settings.state_dir) as staging:
            worker = self._prepare_assignment(
                agent, task, options, sender, store=RunStore(Path(staging) / "run")
            )

            def first_request(model: str) -> ModelRequest:
                options["model"] = model
                worker.model = model
                worker.limits = self._limits(options)
                agent["context_limit"] = worker.limits.context_tokens
                return worker._request(dispatch=True)

            try:
                async with self.delegation_lock:
                    engine.check_action_instructions()
                    model = self._default_model()
                    if isinstance(self.provider, ModelRoutes):
                        model = await select_worker(
                            self.provider, engine, task, delegation_id, first_request
                        )
                await engine.wait_while_paused(self.pause_signals[sender_id])
                engine.check_action_instructions()
                for peer in self.agents.values():
                    if peer.get("delegation_id") == delegation_id:
                        return peer
                if (
                    self.closing
                    or self.engines.get(sender_id) is not engine
                    or not self._has_task(sender_id)
                ):
                    raise ValueError("The parent task stopped before worker creation.")
                if len(self._agents) >= self.settings.max_agents:
                    raise ValueError("The swarm has reached its agent limit.")
                agent["worker_model"] = model
                request = first_request(model)
                assert isinstance(worker.provider, BudgetedProvider)
                amount, search = worker.provider.reservation(request)
                available = min(worker.limits.max_cost_usd, worker.provider.swarm_budget())
                if amount > available:
                    raise RunLimitError.reservation(amount, available, search, scope="worker")
            except RunLimitError as exc:
                raise ValueError(str(exc)) from exc
            destination = self.settings.state_dir / "runs" / worker.run_id
            worker.store.root.rename(destination)
            worker.store = RunStore(destination)
            self._start_assignment(agent, worker)
            return self._announce_assignment(sender, agent["id"], task)

    def _pending_children(self, agent_id: str) -> list[dict[str, Any]]:
        agent = self.get_agent(agent_id)
        return [
            peer
            for peer in self.agents.values()
            if peer.get("parent") == agent_id
            and peer.get("parent_run_id") == agent.get("run_id")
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
        if len(self._agents) >= self.settings.max_agents:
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
        self._agents[agent["id"]] = Agent.from_snapshot(agent)
        self.records.save_agent(self._agents[agent["id"]])
        self.emit("agent.created", agent["id"], f"{agent['name']} joined")
        return self.get_agent(agent["id"])

    def _limits(self, options: dict[str, Any]) -> Limits:
        model = canonical(options.get("model") or self._default_model())
        pool = self.settings.candidates if model == AUTO_CODE else (model,)
        caps = [
            self.settings.catalog[key].context_tokens
            for key in pool
            if key in self.settings.catalog
        ]
        return Limits(
            context_tokens=min([self.settings.context_tokens, *caps]),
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
        elif (
            self.provider is not None
            and self.ledger.model_rates(default.split("/", 1)[-1]) is not None
        ):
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

    def _workspace_scope(self) -> dict[str, Any] | None:
        if self.tools_for_agent is not None:
            return None
        return {
            "path": str(self.settings.workspace.resolve()),
            "allow_shell": self.settings.allow_shell,
        }

    def _check_workspace(self, agent: dict[str, Any]) -> None:
        if "run_workspace" not in agent:
            raise ValueError("This run has no saved workspace settings. Start a new task.")
        if agent["run_workspace"] != self._workspace_scope():
            raise ValueError(
                "The workspace or shell permission differs from this run. "
                "Restore the original settings or start a new task."
            )

    def _task_tools(self, agent_id: str) -> ToolSet:
        if self.tools_for_agent is None:
            return CodingTools(self, agent_id)
        return TeamTools(self, agent_id, self.tools_for_agent(agent_id))

    def _agent_prompt_names(self) -> tuple[str, ...]:
        coding = ("coding-agent.md",) if self.tools_for_agent is None else ()
        return (*coding, "team-agent.md")

    def _engine(
        self, agent: dict[str, Any], resume: bool = False, *, store: RunStore | None = None
    ) -> Engine:
        if resume:
            self._check_workspace(agent)
        else:
            agent["run_workspace"] = self._workspace_scope()
        run_id = agent["run_id"]
        store = store or RunStore(self.settings.state_dir / "runs" / run_id)
        budgeted = BudgetedProvider(self, self.provider, agent["id"], run_id)
        tools = self._task_tools(agent["id"])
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
            "on_event": lambda kind, payload: engine_event(
                self, agent["id"], run_id, kind, payload
            ),
            "request_observations": lambda: json.dumps(
                team_snapshot(
                    self, agent["id"], agent if agent["id"] not in self._agents else None
                ),
                ensure_ascii=False,
            ),
            "completion_guard": lambda: self._completion_guard(agent["id"]),
        }
        engine = (
            self._engine_type.resume(**kwargs)
            if resume
            else self._engine_type(**kwargs, web_search=options.get("web_search", False))
        )
        agent["context_limit"] = engine.limits.context_tokens
        if resume:
            self._agent(agent["id"]).current["context_limit"] = engine.limits.context_tokens
        else:
            prompts = files("metacognitron.swarm").joinpath("prompts")
            identity = f"Agent name: {agent['name']}. Role: {agent['role']}."
            if self.tools_for_agent is None:
                identity = (
                    f"Workspace: {self.settings.workspace}. Shell permission: "
                    f"{self.settings.allow_shell}. {identity}"
                )
            for name in self._agent_prompt_names():
                engine.add_instructions(prompts.joinpath(name).read_text())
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
        engine = self._prepare_assignment(agent, text, options, coordinator)
        self._start_assignment(agent, engine)

    def _prepare_assignment(
        self,
        agent: dict[str, Any],
        text: str,
        options: dict[str, Any],
        coordinator: dict[str, Any] | None,
        *,
        store: RunStore | None = None,
    ) -> Engine:
        parent = coordinator["id"] if coordinator else None
        pending = agent.pop("pending_user_messages", [])
        if agent["run_id"]:
            pending = []
        run_id = str(uuid4())
        agent.update(
            task=text.strip(),
            result="",
            error=None,
            status="thinking",
            calls=0,
            run_id=run_id,
            parent=parent,
            parent_run_id=coordinator["run_id"] if coordinator else None,
            observations=[item for item in agent["observations"] if not item.get("target_run_id")],
            context_tokens=0,
            root_run_id=coordinator["root_run_id"] if coordinator else run_id,
            run_options=options,
            model=None,
            activity="Starting task",
            run_corrections=[
                *(coordinator["run_corrections"] if coordinator else []),
                *pending,
            ],
            root_task=(coordinator.get("root_task") or coordinator["task"])
            if coordinator
            else None,
        )
        agent["messages"].append(
            {"role": "assistant" if parent else "user", "text": text, "time": now()}
        )
        engine = self._engine(agent, store=store)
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
        for correction in agent["run_corrections"]:
            engine.steer(correction)
        return engine

    def _start_assignment(self, agent: dict[str, Any], engine: Engine) -> None:
        agent_id = agent["id"]
        engine.save_checkpoint()
        owner = Agent.from_snapshot(agent)
        self.records.save_agent(owner)
        self._agents[agent_id] = owner
        self.engines[agent_id] = engine
        signal = asyncio.Event()
        signal.set()
        self.pause_signals[agent_id] = signal
        self._launch(agent_id)
        self.emit(
            "agent.task",
            agent_id,
            f"{agent['name']} started a task",
            participant(agent, self.agent_model(agent)),
        )

    async def run_task(
        self,
        agent_id: str,
        text: str,
        *,
        model: str | None = None,
        web_search: bool = False,
        max_calls: int | None = None,
        max_cost_usd: Decimal | None = None,
    ) -> RunResult:
        """Return the outcome of this assignment, even if the agent accepts another one."""
        self.start_task(
            agent_id,
            text,
            model=model,
            web_search=web_search,
            max_calls=max_calls,
            max_cost_usd=max_cost_usd,
        )
        return await asyncio.shield(self.jobs[agent_id])

    def _launch(self, agent_id: str) -> None:
        job = asyncio.create_task(
            execute_assignment(self, self._agent(agent_id), self.engines[agent_id])
        )
        self.jobs[agent_id] = job
        job.add_done_callback(lambda finished: self._after_task(agent_id, finished))

    def _after_task(self, agent_id: str, job: asyncio.Task[RunResult]) -> None:
        if not self.closing and self.jobs.get(agent_id) is job:
            self._wake(agent_id)

    def _wake(self, agent_id: str) -> None:
        owner = self._agent(agent_id)
        agent = owner.current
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
            self._check_workspace(agent)
            engine = self.engines.get(agent_id) or self._engine(
                self.get_agent(agent_id), resume=True
            )
        except ValueError as exc:
            agent.update(status="blocked", error=str(exc), activity="Continuation needs inspection")
            self.records.save_agent(self._agent(agent_id))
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
        self.records.save_agent(owner)
        self._launch(agent_id)
        self.emit("agent.woken", agent_id, f"{owner.name} continued its task")

    @staticmethod
    def _validate_message(text: str) -> None:
        if not text.strip() or len(text) > 24000:
            raise ValueError("Use message text from 1 to 24000 characters.")

    def send_user_message(self, agent_id: str, text: str) -> None:
        send_user_message(self, agent_id, text)

    def send_peer_observation(
        self, agent_id: str, text: str, *, sender: str, result_excerpt: str | None = None
    ) -> None:
        send_peer_observation(self, agent_id, text, sender=sender, result_excerpt=result_excerpt)

    def control(self, agent_id: str, action: str) -> None:
        agent = self._agent(agent_id).current
        job = self.jobs.get(agent_id)
        if action == "pause":
            if job is None or job.done():
                raise ValueError("This agent has no running task.")
            self.pause_signals[agent_id].clear()
            if waiting := self.budget_waiters.get(agent["run_id"]):
                waiting.set()
            agent["status"] = "paused"
            agent["activity"] = "Pause requested. Current action will finish."
        elif action == "resume":
            if agent["status"] != "paused":
                raise ValueError("This agent has no paused task.")
            if job is None or job.done():
                engine = self._engine(self.get_agent(agent_id), resume=True)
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
        self.records.save_agent(self._agent(agent_id))
        self.emit(f"agent.{action}", agent_id, agent["activity"], {"status": agent["status"]})

    def state(self) -> dict[str, Any]:
        return workbench_state(self)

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
        if any(self._has_task(agent_id) for agent_id in self._agents):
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
