"""Request loop for one agent with protected state and recoverable actions."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, replace
from decimal import Decimal
from importlib.resources import files
from typing import Any

from .context import EXCHANGE_PREFIX, Context, split_notes
from .ledger import ExpenseLedger
from .models import Limits, ModelReply, ModelRequest, ToolCall
from .observations import fit_preview
from .progress import ProgressWatch
from .provider import Provider, ProviderError, ToolRejectedError, ToolSet
from .store import RunStore
from .tokenizer import tokenizer_cached
from .tool_calls import tool_definitions, validate_reply_calls, validate_tail

EventCallback = Callable[[str, dict[str, Any]], Any]

_AUTO_CODE_MODEL = "openrouter/auto-code"


class RunStoppedError(RuntimeError):
    """The run ended before the agent produced a result."""


class RunLimitError(RunStoppedError):
    """The run cannot continue within its configured limits."""

    scope: str | None = None
    required_usd: Decimal | None = None

    @classmethod
    def reservation(
        cls, amount: Decimal, remaining: Decimal, search: Decimal, *, scope: str
    ) -> RunLimitError:
        detail = f" including ${search:.6f} for possible web search" if search else ""
        error = cls(
            f"The {scope} cost limit leaves ${remaining:.6f}. "
            f"The next request needs a reserve of ${amount:.6f}{detail}."
        )
        error.scope = scope
        error.required_usd = amount
        return error


class _ContextOverflow(RunLimitError):
    """The normal tool set leaves no room for a minimum reply."""


# Keep enough output for a useful reply. Respect smaller caller-selected maxima.
_MIN_REPLY = 1024


class Engine:
    def __init__(
        self,
        run_id: str,
        agent_id: str,
        task: str,
        provider: Provider,
        store: RunStore,
        ledger: ExpenseLedger,
        tools: ToolSet | None = None,
        limits: Limits = Limits(),
        model: str = "gpt-6-luna",
        on_event: EventCallback | None = None,
        token_counter: Callable[[str], int] | None = None,
        request_observations: Callable[[], str] | None = None,
        completion_guard: Callable[[], str | None] | None = None,
        model_route: Callable[[str], str | None] | None = None,
        completion_validator: Callable[[str], str | None] | None = None,
        *,
        web_search: bool = False,
        split_exchanges: bool = False,
    ):
        self.run_id = run_id
        self.agent_id = agent_id
        self.provider = provider
        self.store = store
        self.ledger = ledger
        self.tools = tools
        self.limits = limits
        self.model = model
        self.model_route = model_route
        self.web_search = web_search
        self.split_exchanges = split_exchanges
        self._search_requested = False
        self._tail_model: str | None = None
        self._tail_route: str | None = None
        self.on_event = on_event
        self.token_counter = token_counter
        self.request_observations = request_observations
        self.completion_guard = completion_guard
        self.completion_validator = completion_validator
        self.context = Context(task=task)
        # A transient layout hint only. Restoration starts with a single notes message.
        self._note_parts: tuple[str, ...] = ()
        self.tail: list[dict[str, Any]] = []
        self._executing = asyncio.Lock()
        self.calls_used = 0
        self.invalid_edits = 0
        self._progress = ProgressWatch()
        self.done = False
        self.result: str | None = None
        self.stop_reason: str | None = None
        self._started_at: float | None = None
        self._turn_timeout: asyncio.Timeout | None = None
        self._elapsed_before = 0.0
        self._response_instructions: tuple[str, str] | None = None
        self._action_states: dict[str, str] = {}
        self._action_results: dict[str, str] = {}
        self._tool_definitions = self._definitions()
        prompts = files("metacognitron.core").joinpath("prompts")
        self._system_prompt = prompts.joinpath("system.md").read_text().strip()
        if self._can_edit_context():
            self.add_instructions(prompts.joinpath("manage-context.md").read_text())

    def _can_edit_context(self) -> bool:
        return any(tool["name"] == "edit_context" for tool in self._tool_definitions)

    def _definitions(self) -> list[dict[str, Any]]:
        return tool_definitions(self.tools, request_search=self.web_search)

    def _record_event(self, kind: str, payload: dict[str, Any]) -> asyncio.Future[Any] | None:
        self.store.append(kind, payload)
        return self._notify_event(kind, payload)

    def _notify_event(self, kind: str, payload: dict[str, Any]) -> asyncio.Future[Any] | None:
        if self.on_event is not None:
            try:
                value = self.on_event(kind, payload)
            except Exception:
                return None
            if inspect.isawaitable(value):
                try:
                    task = asyncio.ensure_future(value)
                    task.add_done_callback(
                        lambda finished: None if finished.cancelled() else finished.exception()
                    )
                    return task
                except RuntimeError:
                    if inspect.iscoroutine(value):
                        value.close()
        return None

    async def _emit(
        self, kind: str, payload: dict[str, Any], *, wait_for_callback: bool = False
    ) -> None:
        task = self._record_event(kind, payload)
        if wait_for_callback and task is not None:
            with suppress(Exception):
                await task

    def add_instructions(self, text: str) -> None:
        addition = text.strip()
        if addition:
            self._system_prompt = f"{self._system_prompt}\n\n{addition}"

    def steer(self, text: str) -> None:
        self._search_requested = False
        self._progress.reset()
        self.context.add_constraint(text)
        self.context.revision += 1
        self._record_event("steering", {"text": text, "revision": self.context.revision})

    def _protected_instructions(self) -> tuple[str, str]:
        return self._system_prompt, self.context.protected_text

    def check_action_instructions(self) -> None:
        """Reject a pending action if its protected instructions have changed."""
        if (
            self._response_instructions is not None
            and self._response_instructions != self._protected_instructions()
        ):
            raise ToolRejectedError("User instructions changed. Request a new decision.")

    def _input(self) -> list[dict[str, Any]]:
        records = self.store.action_records()
        host_records = []
        if records:
            host_records = [
                {
                    "role": "developer",
                    "content": files("metacognitron.core")
                    .joinpath("prompts/action-records.md")
                    .read_text()
                    + json.dumps(records, separators=(",", ":")),
                }
            ]
        observations = []
        if self.request_observations is not None:
            observations = [
                {
                    "role": "user",
                    "content": files("metacognitron.core")
                    .joinpath("prompts/runtime-observations.md")
                    .read_text()
                    .format(observations=self.request_observations()),
                }
            ]
        task, working = self.context.messages(editable=self._can_edit_context())
        return [task, working, *host_records, *observations, *self.tail]

    def _token_count(self, value: Any) -> int:
        serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if self.token_counter is not None:
            return self.token_counter(serialized)
        try:
            import tiktoken

            if tokenizer_cached():
                return len(tiktoken.get_encoding("o200k_base").encode_ordinary(serialized))
        except ImportError, OSError, ValueError:
            pass
        # A token contains at least one byte. Do not fetch tokenizer data on an
        # offline run. Add room for API message and tool framing in the caller.
        return len(serialized.encode("utf-8"))

    def _model_request(self) -> ModelRequest:
        # A single-call run has no separate turn to request hosted search.
        search = self.web_search and (self.limits.max_calls == 1 or self._search_requested)
        tools = self._tool_definitions
        if self.web_search and (search or self.calls_used + 1 >= self.limits.max_calls):
            tools = [tool for tool in tools if tool["name"] != "request_web_search"]
        return ModelRequest(
            instructions=self._system_prompt,
            input=self._input(),
            tools=tools,
            max_output_tokens=self.limits.output_tokens,
            model=self.model,
            web_search=search,
        )

    def _request(self, *, dispatch: bool = False) -> ModelRequest:
        if dispatch:
            return self._prepare_dispatch()[0]
        # An accepted edit must fit with the normal tools restored.
        request = self._model_request()
        if self.tail:
            validate_tail(self.tail)
        return self._fit_context(request, self.request_token_estimate(request))

    def _recovery_request(self, request: ModelRequest) -> ModelRequest | None:
        """Keep the entire input. Reclaim space only from optional capabilities."""
        editors = [tool for tool in request.tools if tool["name"] == "edit_context"]
        if not editors or not self.context.working or request.web_search:
            return None
        notice = files("metacognitron.core").joinpath("prompts/context-recovery.md").read_text()
        reduced = replace(
            request, tools=editors, instructions=request.instructions + "\n\n" + notice.strip()
        )
        try:
            self._fit_context(reduced, self.request_token_estimate(reduced))
        except _ContextOverflow:
            return None
        return reduced

    def _prepare_dispatch(self) -> tuple[ModelRequest, bool, tuple[str, ...]]:
        request = self._model_request()
        if self.tail:
            validate_tail(self.tail)
        recovering = False
        try:
            fitted = self._check_limits(request, inform=True)
        except _ContextOverflow:
            recovery = self._recovery_request(request)
            if recovery is None:
                raise
            fitted = self._check_limits(recovery, inform=True)
            recovering = True

        # Fit the ordinary request first. Optional boundaries must never displace
        # evidence, a notice, a capability or a single token of the fitted reply.
        notes = fitted.input[1]["content"]
        if not self.split_exchanges:
            return fitted, recovering, (notes,)
        parts = split_notes(notes, self._note_parts)
        if len(parts) > 1:
            items = fitted.input.copy()
            items[1:2] = [{"role": "user", "content": part} for part in parts]
            candidate = replace(fitted, input=items)
            estimate = self.request_token_estimate(candidate)
            if estimate <= self.limits.context_tokens:
                remaining, _ = self._remaining_funds()
                quote, _ = self._reservation(candidate, estimate - candidate.max_output_tokens)
                if quote <= remaining:
                    return candidate, recovering, parts
        return fitted, recovering, (notes,)

    def _fit_context(self, request: ModelRequest, estimated: int) -> ModelRequest:
        excess = estimated - self.limits.context_tokens
        if excess <= 0:
            return request
        if request.max_output_tokens - excess < _MIN_REPLY:
            raise _ContextOverflow(
                f"Request needs about {estimated} tokens with the full output reserve. "
                f"The minimum reply needs {min(request.max_output_tokens, _MIN_REPLY)} tokens. "
                f"Context limit is {self.limits.context_tokens}."
            )
        return replace(request, max_output_tokens=request.max_output_tokens - excess)

    def _resources(self) -> tuple[int, float]:
        return self.limits.max_calls - self.calls_used, self.limits.max_seconds - self._elapsed()

    def _with_resources(
        self, request: ModelRequest, estimated: int, remaining: Decimal
    ) -> ModelRequest:
        """Keep volatile status after working notes and before the intact tool tail."""
        calls, seconds = self._resources()
        prompts = files("metacognitron.core").joinpath("prompts")
        text = prompts.joinpath("resources.md").read_text().format(
            calls=calls, seconds=max(0, int(seconds)), remaining=remaining,
            output=request.max_output_tokens,
        )
        if estimated >= self.limits.context_tokens * 0.8:
            text += prompts.joinpath("budget-notice.md").read_text().format(
                estimated=estimated, limit=self.limits.context_tokens
            )
            if self._can_edit_context():
                text += prompts.joinpath("budget-edit.md").read_text()
        if self._progress.pending:
            text = self._warning_text() + text
        items = request.input.copy()
        items.insert(len(items) - len(self.tail), {"role": "developer", "content": text})
        return replace(request, input=items)

    def _warning_text(self) -> str:
        name = (
            "rejected_edits" if self._progress.pending == "rejected_edits"
            else "repeated_inspection"
        )
        return files("metacognitron.core").joinpath(f"prompts/{name}.md").read_text()

    def _consume_warning(self, request: ModelRequest) -> str | None:
        """Only count warnings that survived context and price checks."""
        reason = self._progress.pending
        if reason:
            notice = request.input[len(request.input) - len(self.tail) - 1]
            delivered = notice.get("role") == "developer" and notice["content"].startswith(
                self._warning_text()
            )
            self._progress.pending = None
            if delivered:
                self._progress.warned = True
                return reason
        return None

    def request_token_estimate(self, request: ModelRequest | None = None) -> int:
        value = request or self._model_request()
        request_tokens = self._token_count(
            {"instructions": value.instructions, "input": value.input, "tools": value.tools}
        )
        framing_margin = 256 + 8 * (len(value.input) + len(value.tools))
        return request_tokens + framing_margin + value.max_output_tokens

    def _elapsed(self) -> float:
        if self._started_at is None:
            return self._elapsed_before
        return self._elapsed_before + (time.monotonic() - self._started_at)

    def _start_turn_clock(self, timeout: asyncio.Timeout) -> None:
        self._started_at = time.monotonic()
        remaining = self.limits.max_seconds - self._elapsed_before
        timeout.reschedule(asyncio.get_running_loop().time() + remaining)

    def _stop_turn_clock(self) -> None:
        self._elapsed_before = self._elapsed()
        self._started_at = None

    def _time_limit_reached(self) -> bool:
        return self._elapsed() >= self.limits.max_seconds or (
            self._turn_timeout is not None and self._turn_timeout.expired()
        )

    def _check_time_limit(self) -> None:
        if self._time_limit_reached():
            raise RunLimitError("Run time limit reached.")

    def _interruption_reason(self) -> str:
        if self._turn_timeout is not None and self._turn_timeout.expired():
            return "the time limit"
        return "cancellation"

    async def wait_while_paused(self, signal: asyncio.Event) -> None:
        """Wait for an explicit pause to end without using the active run time."""
        timeout = self._turn_timeout
        if timeout is not None and self._time_limit_reached():
            raise ToolRejectedError("Run time limit reached before dispatch.")
        if signal.is_set():
            return
        if timeout is not None:
            self._stop_turn_clock()
            timeout.reschedule(None)
        try:
            # A resume can wake this waiter and be revoked before it runs.
            while not signal.is_set():
                await signal.wait()
        finally:
            if timeout is not None:
                self._start_turn_clock(timeout)

    def _check_remaining_budget(self) -> Decimal | None:
        if self.calls_used >= self.limits.max_calls:
            raise RunLimitError("Model call limit reached.")
        self._check_time_limit()
        summary = self.ledger.summary(run_id=self.run_id)
        cost = summary.get("complete_cost_usd")
        if summary.get("unpriced_calls", 0):
            raise RunLimitError("Cannot continue while this run has unpriced provider usage.")
        spent = Decimal(cost) if cost is not None else None
        if spent is not None and spent >= self.limits.max_cost_usd:
            raise RunLimitError("Run cost limit reached.")
        return spent

    def _remaining_funds(self) -> tuple[Decimal, str]:
        cost = self._check_remaining_budget()
        remaining = self.limits.max_cost_usd - (cost or Decimal(0))
        team_budget = getattr(self.provider, "swarm_budget", None)
        if team_budget is not None:
            shared = team_budget()
            if shared < remaining:
                return shared, "team"
        return remaining, "run"

    def _check_limits(self, request: ModelRequest, *, inform: bool = False) -> ModelRequest:
        remaining, scope = self._remaining_funds()
        estimate = self.request_token_estimate(request)
        if inform:
            # Size the notice with the full ceiling first. If it shrinks, reprice the
            # exact text with that smaller ceiling before sending it to the model.
            candidate = request
            for _ in range(2):
                annotated = self._with_resources(candidate, estimate, remaining)
                try:
                    fitted = self._fit_request(
                        annotated, self.request_token_estimate(annotated), remaining, scope
                    )
                except RunLimitError:
                    break
                if fitted.max_output_tokens == candidate.max_output_tokens:
                    return fitted
                candidate = replace(request, max_output_tokens=fitted.max_output_tokens)
        # Omit optional guidance if it cannot fit or would advertise the wrong cap.
        return self._fit_request(request, estimate, remaining, scope)

    def _fit_request(
        self, request: ModelRequest, estimate: int, remaining: Decimal, scope: str
    ) -> ModelRequest:
        """Find the largest affordable reply without changing the configured ceiling."""
        inputs = estimate - request.max_output_tokens
        request = self._fit_context(request, estimate)

        def quote(tokens: int) -> tuple[Decimal, Decimal]:
            candidate = replace(request, max_output_tokens=tokens)
            return self._reservation(candidate, inputs)

        high = request.max_output_tokens
        amount, _ = quote(high)
        if amount <= remaining:
            return request
        low = min(_MIN_REPLY, high)
        amount, search = quote(low)
        if amount > remaining:
            raise RunLimitError.reservation(amount, remaining, search, scope=scope)
        # Requote the actual route. Search fees and model rates need not scale linearly.
        while low < high:
            mid = (low + high + 1) // 2
            if quote(mid)[0] <= remaining:
                low = mid
            else:
                high = mid - 1
        return replace(request, max_output_tokens=low)

    def _reservation(self, request: ModelRequest, inputs: int) -> tuple[Decimal, Decimal]:
        reservation = getattr(self.provider, "reservation", None)
        if reservation is not None:
            return reservation(request)
        framing_margin = 256 + 8 * (len(request.input) + len(request.tools))
        input_tokens = max(0, inputs - framing_margin)
        rate_model = request.model.split("/", 1)[-1]
        # Keep the higher rate when the provider does not specify a tier.
        tier_for = getattr(self.provider, "service_tier_for", None)
        tier = "default" if tier_for and tier_for(request.model) == "default" else "fast"
        quote = self.ledger.input_reserve(
            rate_model, input_tokens, request.max_output_tokens, service_tier=tier
        )
        if quote is None and getattr(self.provider, "backend", None) == "openrouter":
            raise RunLimitError("No verified price for this OpenRouter model.")
        search_reserve = Decimal("0")
        if self.web_search:
            route_resolver = getattr(self.provider, "search_route", None)
            if route_resolver is not None:
                route = route_resolver(request.model)
            elif getattr(self.provider, "supports_web_search", False):
                route = getattr(self.provider, "backend", None)
            else:
                route = None
            if route not in {"openai", "openrouter"}:
                raise RunLimitError("Hosted web search requires a supported provider route.")
            if quote is None:
                raise RunLimitError("No verified price for this search model.")
            if request.web_search:
                try:
                    search_reserve = self.ledger.web_search_reserve(
                        route, request.model, input_tokens, request.max_output_tokens
                    )
                except ValueError as exc:
                    raise RunLimitError(str(exc)) from exc
                quote += search_reserve
        return quote or Decimal(0), search_reserve

    async def run(self) -> str:
        """Run to completion and save a checkpoint at each turn boundary."""
        self._check_idle()
        async with self._executing:
            return await self._run()

    def _check_idle(self) -> None:
        if self._executing.locked():
            raise RuntimeError("This engine is already running a turn.")

    async def _run(self) -> str:
        if not self.done:
            await self.checkpoint()
        while not self.done:
            try:
                await self._execute_step()
            except RunLimitError:
                self.save_checkpoint()
                raise
            except asyncio.CancelledError:
                with suppress(Exception):
                    self.save_checkpoint()
                raise
            await self.checkpoint()
        if self.stop_reason or self.result is None:
            raise RunStoppedError(self.stop_reason or "The run ended without a result.")
        return self.result

    async def step(self) -> ModelReply | None:
        self._check_idle()
        async with self._executing:
            return await self._execute_step()

    async def _execute_step(self) -> ModelReply | None:
        if self.done:
            return None
        timeout = asyncio.timeout(None)
        self._turn_timeout = timeout
        try:
            async with timeout:
                self._start_turn_clock(timeout)
                return await self._step()
        except TimeoutError as exc:
            if not timeout.expired():
                raise
            error = RunLimitError("Run time limit reached.")
            self._stop_for_limit(error)
            raise error from exc
        except RunLimitError as exc:
            self._stop_for_limit(exc)
            raise
        finally:
            self._stop_turn_clock()
            self._turn_timeout = None

    def _stop_for_limit(self, error: RunLimitError) -> None:
        self.done = True
        if self.stop_reason:
            self.stop_reason = f"{error} {self.stop_reason}"
        else:
            self.stop_reason = str(error)
        self._record_event("run_stopped", {"reason": self.stop_reason})

    async def _defer_for_budget(self, error: RunLimitError) -> bool:
        """Only a failed preflight can wait. No provider request has been recorded."""
        if error.scope != "team" or error.required_usd is None:
            return False
        wait = getattr(self.provider, "wait_for_budget", None)
        return bool(wait and await wait(error.required_usd))

    async def _step(self) -> ModelReply | None:
        request_id = f"{self.run_id}:{self.calls_used + 1}"
        if self.tail and (
            self.model == _AUTO_CODE_MODEL
            or self._tail_model == _AUTO_CODE_MODEL
            or (self._tail_model is not None and self._tail_model != self.model)
            or (self.model_route is not None and self._tail_route != self.model_route(self.model))
        ):
            validate_tail(self.tail)
            await self._fold_tail(portable=True)
        try:
            request, recovering, note_parts = self._prepare_dispatch()
        except RunLimitError as exc:
            if await self._defer_for_budget(exc):
                # Return to the scheduler to apply pauses, messages and new instructions.
                return None
            raise
        self._check_time_limit()

        self._response_instructions = self._protected_instructions()
        self._search_requested = False
        self.calls_used += 1
        if recovering:
            self._record_event("context_recovery", {"request_id": request_id})
        if warning := self._consume_warning(request):
            self._record_event("loop_warning", {"request_id": request_id, "reason": warning})
        route = self.model_route(request.model) if self.model_route else None
        self._record_event(
            "model_request",
            {
                "request_id": request_id,
                "model": request.model,
                "route": route,
                "input": request.input,
                "instructions": request.instructions,
                "tools": request.tools,
                "web_search": request.web_search,
                "max_output_tokens": request.max_output_tokens,
            },
        )
        try:
            self._check_time_limit()
        except RunLimitError as exc:
            self._record_event(
                "model_request_rejected", {"request_id": request_id, "reason": str(exc)}
            )
            raise
        try:
            reply = await self.provider.complete(request)
            if self.split_exchanges:
                self._note_parts = note_parts
        except asyncio.CancelledError:
            self.done = True
            interrupted = self._interruption_reason()
            self.stop_reason = (
                f"Provider outcome is unknown after {interrupted}; inspect the attempt."
            )
            with suppress(Exception):
                self.ledger.record_unknown(
                    self.run_id,
                    self.agent_id,
                    request_id,
                    self.model,
                    self.stop_reason,
                    request_id,
                    route=route,
                )
            with suppress(Exception):
                self._record_event(
                    "provider_attempt_unknown",
                    {
                        "request_id": request_id,
                        "attempt_id": request_id,
                        "error": self.stop_reason,
                    },
                )
            raise
        except RunLimitError as exc:
            self.done = True
            self.stop_reason = str(exc)
            await self._emit(
                "model_request_rejected", {"request_id": request_id, "reason": str(exc)}
            )
            return None
        except ProviderError as exc:
            self.done = True
            self.stop_reason = "Provider outcome is unknown; inspect the attempt before continuing."
            self.ledger.record_unknown(
                self.run_id,
                self.agent_id,
                exc.attempt_id,
                self.model,
                str(exc),
                request_id,
                route=route,
            )
            await self._emit(
                "provider_attempt_unknown",
                {"request_id": request_id, "attempt_id": exc.attempt_id, "error": str(exc)},
            )
            return None
        except Exception as exc:
            self.done = True
            self.stop_reason = "Provider outcome is unknown; inspect the attempt before continuing."
            self.ledger.record_unknown(
                self.run_id,
                self.agent_id,
                request_id,
                self.model,
                f"{type(exc).__name__}: {exc}",
                request_id,
                route=route,
            )
            await self._emit(
                "provider_attempt_unknown",
                {
                    "request_id": request_id,
                    "attempt_id": request_id,
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
            return None

        try:
            self._record_reply(request_id, reply)
        except Exception as exc:
            self.done = True
            self.stop_reason = "Cannot save the provider reply; inspect the attempt before resume."
            raise RunStoppedError(self.stop_reason) from exc
        self._check_time_limit()
        if reply.status != "completed":
            self.done = True
            if (
                reply.status == "incomplete"
                and reply.usage.output_tokens >= request.max_output_tokens
            ):
                self.stop_reason = (
                    f"The reply reached the {request.max_output_tokens:,}-token output limit. "
                    "No local tools ran from this reply. Inspect the saved response."
                )
            else:
                self.stop_reason = (
                    f"Provider returned status {reply.status}. Inspect the saved response."
                )
            await self._emit("run_stopped", {"reason": self.stop_reason})
            return reply

        if self._response_instructions != self._protected_instructions():
            await self._emit(
                "model_reply_superseded",
                {
                    "request_id": request_id,
                    "response_id": reply.id,
                    "reason": "Protected instructions changed while the request was in flight.",
                },
            )
            return reply

        try:
            validate_reply_calls(reply)
            if recovering and reply.calls and (
                len(reply.calls) != 1 or reply.calls[0].name != "edit_context"
            ):
                raise ValueError("Only a single context edit is available during recovery.")
            for call in reply.calls:
                if self.web_search and call.name == "request_web_search" and not any(
                    tool["name"] == call.name for tool in request.tools
                ):
                    raise ValueError("This turn cannot request another hosted search.")
                if call.id in self._action_states and not self.store.matches_action(
                    call.id, call.name, call.arguments
                ):
                    raise ValueError("A previous call ID was used for a different action.")
        except ValueError as exc:
            self.done = True
            self.stop_reason = f"Provider returned invalid tool calls: {exc}"
            await self._emit("run_stopped", {"reason": self.stop_reason})
            return reply

        try:
            await self._fold_tail()
        except Exception as exc:
            self.done = True
            self.stop_reason = "Cannot save the previous exchange; inspect the run."
            raise RunStoppedError(self.stop_reason) from exc
        self._check_time_limit()
        if not reply.calls:
            self._progress.reset()
            reason = self.completion_guard() if self.completion_guard is not None else None
            self._check_time_limit()
            if not reason and self.completion_validator is not None:
                try:
                    reason = self.completion_validator(reply.text)
                    if reason is not None and not isinstance(reason, str):
                        raise TypeError("Expected a string or None.")
                    if reason == "":
                        reason = "The completion validator rejected the answer."
                except Exception as exc:
                    self.done = True
                    self.stop_reason = f"Completion validator failed: {type(exc).__name__}."
                    await self._emit("run_stopped", {"reason": self.stop_reason})
                    return reply
            self._check_time_limit()
            if self._response_instructions != self._protected_instructions():
                await self._emit(
                    "model_reply_superseded",
                    {
                        "request_id": request_id,
                        "response_id": reply.id,
                        "reason": "Protected instructions changed before completion.",
                    },
                )
                return reply
            if reason:
                try:
                    reference = self.store.save_artifact(reply.text)
                except Exception as exc:
                    self.done = True
                    self.stop_reason = "Cannot save the deferred reply; inspect the run."
                    raise RunStoppedError(self.stop_reason) from exc
                self.context.working += "\n\n" + files("metacognitron.core").joinpath(
                    "prompts/completion-deferred.md"
                ).read_text().format(reason=reason, reference=reference)
                self.context.revision += 1
                await self._emit("completion_deferred", {"reason": reason})
                return reply
            self.done = True
            try:
                self.store.append("run_completed", {"result": reply.text})
            except Exception as exc:
                self.stop_reason = "Cannot save the completion record; inspect the run."
                raise RunStoppedError(self.stop_reason) from exc
            self.result = reply.text
            self._stop_turn_clock()
            self._notify_event("run_completed", {"result": self.result})
            return reply

        output_items = list(reply.output)
        seen = {
            str(item.get("call_id", item.get("id", "")))
            for item in output_items
            if item.get("type") in {"function_call", "tool_call"}
        }
        for call in reply.calls:
            if call.id not in seen:
                output_items.append(
                    {
                        "type": "function_call",
                        "call_id": call.id,
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    }
                )
        tail = output_items
        # Reserve space for a saved reference until each actual result is available.
        pending = (
            "Saved complete result: artifact:" + "0" * 64
            + "\n[Read the saved result for the remaining text.]"
        )
        for call in reply.calls:
            tail.append({"type": "function_call_output", "call_id": call.id, "output": pending})
        self.tail = tail
        self._tail_model = request.model
        self._tail_route = (reply.raw_usage or {}).get("route")
        try:
            for index, call in enumerate(reply.calls):
                self._check_time_limit()
                try:
                    revision = self.context.revision
                    text = await self._run_tool(call)
                    self._check_time_limit()
                    self._fit_observation(call.id, text)
                    if recovering and not self.done and self.context.revision == revision:
                        self._stop_for_limit(RunLimitError("Context recovery edit was rejected."))
                    if len(reply.calls) == 1:
                        self._progress.observe(call, text)
                    else:
                        self._progress.reset()
                except RunStoppedError:
                    raise
                except Exception as exc:
                    self.done = True
                    self.stop_reason = f"Cannot prepare the saved result of action {call.id}."
                    raise RunStoppedError(self.stop_reason) from exc
                self._check_time_limit()
                if self.done and index + 1 < len(reply.calls):
                    self._clear_tail()
                    return reply
            validate_tail(self.tail)
        except (Exception, asyncio.CancelledError):
            self._clear_tail()
            raise
        return reply

    def _record_reply(self, request_id: str, reply: ModelReply) -> None:
        self.ledger.record(self.run_id, self.agent_id, reply, request_id=request_id)
        self._record_event(
            "model_reply",
            {
                "request_id": request_id,
                "response_id": reply.id,
                "model": reply.model,
                "status": reply.status,
                "text": reply.text,
                "output": reply.output,
                "web_search": reply.web_search,
                "calls": [
                    {"id": call.id, "name": call.name, "arguments": call.arguments}
                    for call in reply.calls
                ],
                "usage": {
                    "input_tokens": reply.usage.input_tokens,
                    "output_tokens": reply.usage.output_tokens,
                    "cached_input_tokens": reply.usage.cached_input_tokens,
                    "cache_write_tokens": reply.usage.cache_write_tokens,
                },
                "service_tier": reply.service_tier,
                "raw_usage": reply.raw_usage,
            },
        )

    def _fit_observation(self, call_id: str, text: str) -> str:
        """Keep full results saved while fitting the active observation to the request."""
        reference = self._action_results.get(call_id) or self.store.save_artifact(text)
        item = next(
            value
            for value in self.tail
            if value.get("type") == "function_call_output" and value["call_id"] == call_id
        )
        request = self._model_request()
        minimum = min(_MIN_REPLY, request.max_output_tokens)

        def remaining(output: str) -> int:
            item["output"] = output
            inputs = self.request_token_estimate(request) - request.max_output_tokens
            return self.limits.context_tokens - inputs

        candidate = fit_preview(text, reference, remaining, request.max_output_tokens, minimum)
        item["output"] = candidate
        estimated = self.request_token_estimate(request)
        required = estimated - request.max_output_tokens + minimum
        if required > self.limits.context_tokens and not self.done:
            # Recheck the actual request at dispatch after any intervening messages.
            outputs = sum(i.get("type") == "function_call_output" for i in self.tail)
            if outputs == 1 and self._recovery_request(request) is not None:
                return candidate
            self.done = True
            self.stop_reason = (
                f"Tool result saved. The next request needs about {estimated:,} tokens "
                f"including {request.max_output_tokens:,} for output. "
                f"Even with {minimum:,} for output, it needs {required:,} tokens. "
                f"The context limit is {self.limits.context_tokens:,}."
            )
            self.store.append("run_stopped", {"reason": self.stop_reason})
        return candidate

    async def _run_tool(self, call: ToolCall) -> str:
        if self.done:
            return "Action not run because this run has stopped."
        if call.id in self._action_states:
            state = self._action_states[call.id]
            if state in {"completed", "rejected"}:
                return self.store.read_artifact(self._action_results[call.id], limit=None)
            return "Action outcome is unknown. Inspect the recorded action. It was not run again."

        try:
            self.check_action_instructions()
        except ToolRejectedError as exc:
            return self._save_action(call, "rejected", f"Action rejected before execution: {exc}")

        if self.web_search and call.name == "request_web_search":
            query = call.arguments.get("query")
            if not isinstance(query, str) or not query.strip() or len(call.arguments) != 1:
                return "Search request rejected. Supply a nonempty query."
            self._search_requested = True
            return "Hosted search requested for the next call. No search has run yet."

        if call.name == "read_context":
            return json.dumps({"revision": self.context.revision, "working": self.context.working})
        if call.name == "edit_context":
            return await self._edit_context(call.arguments, call.id)
        if call.name == "read_artifact":
            try:
                return self.store.read_artifact(
                    str(call.arguments["reference"]),
                    int(call.arguments.get("offset", 0)),
                    int(call.arguments.get("limit", 12000)),
                )
            except (KeyError, TypeError, ValueError, OSError) as exc:
                return f"Artifact read failed: {exc}"

        self._action_states[call.id] = "started"
        try:
            await self._emit(
                "tool_action_started",
                {"call_id": call.id, "name": call.name, "arguments": call.arguments},
                wait_for_callback=True,
            )
            self._check_time_limit()
            self.check_action_instructions()
            if self.tools is None or not any(
                tool["name"] == call.name for tool in self._tool_definitions
            ):
                raise ToolRejectedError(f"No tool named {call.name!r} is available to this agent.")
        except ToolRejectedError as exc:
            return self._save_action(call, "rejected", f"Action rejected before execution: {exc}")
        except RunLimitError:
            self._save_action(call, "rejected", "Run time limit reached before dispatch.")
            raise
        except asyncio.CancelledError:
            with suppress(RunStoppedError):
                self._save_action(call, "rejected", "Execution was interrupted before dispatch.")
            raise

        try:
            result = await self.tools.execute(call.name, call.arguments, call.id)
        except asyncio.CancelledError:
            interrupted = self._interruption_reason()
            with suppress(RunStoppedError):
                self._save_action(
                    call, "unknown", f"Action outcome is unknown after {interrupted}."
                )
            raise
        except ToolRejectedError as exc:
            return self._save_action(call, "rejected", f"Action rejected before execution: {exc}")
        except Exception as exc:
            return self._save_action(
                call, "unknown", f"Action outcome is unknown after {type(exc).__name__}: {exc}"
            )
        return self._save_action(call, "completed", result)

    def _save_action(self, call: ToolCall, state: str, result: Any) -> str:
        if state == "unknown":
            self.done = True
            self.stop_reason = f"Action {call.id} has an unknown outcome; inspect it before resume."
        try:
            text = self._result_text(result)
            reference = self.store.save_artifact(text)
            kind = f"tool_action_{state}"
            payload: dict[str, Any] = {
                "call_id": call.id, "name": call.name, "artifact": reference
            }
            if state == "completed":
                payload["result"] = text
            else:
                payload["error"] = text
            if state == "rejected":
                payload["arguments"] = call.arguments
            self.store.append(kind, payload)
        except Exception as exc:
            self.done = True
            self.stop_reason = (
                f"Cannot save the result of action {call.id}. Inspect it before you resume."
            )
            raise RunStoppedError(self.stop_reason) from exc
        self._action_states[call.id] = state
        self._action_results[call.id] = reference
        self._notify_event(kind, payload)
        return text

    async def _edit_context(self, arguments: dict[str, Any], call_id: str) -> str:
        try:
            if type(arguments["expected_revision"]) is not int:
                raise ValueError("expected_revision must be an integer.")
            if arguments["expected_revision"] != self.context.revision:
                raise ValueError(
                    f"Revision conflict: expected {arguments['expected_revision']}, "
                    f"current revision is {self.context.revision}."
                )
            candidate = self._candidate(arguments)
            self._validate_artifact_references(candidate)
            old = self.context.working
            old_revision = self.context.revision
            self.context.working = candidate
            self.context.revision += 1
            receipt = (
                f"Edit accepted at revision {self.context.revision}. "
                f"Working context: about {self._token_count(candidate)} tokens."
            )
            output = next(
                item
                for item in self.tail
                if item.get("type") == "function_call_output" and item["call_id"] == call_id
            )
            previous_output = output["output"]
            # Reserve the exact receipt length, including its artifact reference.
            digest = hashlib.sha256(receipt.encode("utf-8")).hexdigest()
            output["output"] = f"Saved complete result: artifact:{digest}\n{receipt}"
            try:
                self._request()
            except RunLimitError, ValueError:
                self.context.working = old
                self.context.revision = old_revision
                output["output"] = previous_output
                raise ValueError("The full next request would exceed the context token limit.")
        except (ValueError, TypeError, KeyError) as exc:
            self.invalid_edits += 1
            receipt = f"Edit rejected: {exc}. Current working context was kept."
            await self._emit(
                "context_edit_rejected", {"reason": str(exc), "invalid_edits": self.invalid_edits}
            )
            if self.invalid_edits >= self.limits.max_invalid_edits:
                self.done = True
                self.stop_reason = "Invalid context edit limit reached."
            return receipt
        first_change = next(
            (i for i, (left, right) in enumerate(zip(old, candidate)) if left != right),
            min(len(old), len(candidate)),
        )
        start = max(0, first_change - 80)
        await self._emit(
            "context_edit_accepted",
            {
                "revision": self.context.revision,
                "working": candidate,
                "previous_working": old,
                "before": old[start:start + 480],
                "after": candidate[start:start + 480],
                "estimated_tokens": self._token_count(candidate),
            },
        )
        return receipt

    def _candidate(self, arguments: dict[str, Any]) -> str:
        if (
            isinstance(arguments.get("content"), str)
            and arguments.get("old_text") is None
            and arguments.get("new_text") is None
        ):
            return arguments["content"]
        if (
            isinstance(arguments.get("old_text"), str)
            and isinstance(arguments.get("new_text"), str)
            and arguments.get("content") is None
        ):
            old_text = arguments["old_text"]
            new_text = arguments["new_text"]
            if not isinstance(old_text, str) or not isinstance(new_text, str) or not old_text:
                raise ValueError("old_text and new_text must be strings; old_text cannot be empty.")
            occurrences = self.context.working.count(old_text)
            if occurrences == 0:
                raise ValueError("old_text does not occur in the current context.")
            if occurrences > 1 and not bool(arguments.get("replace_all", False)):
                raise ValueError("old_text occurs more than once; set replace_all to true.")
            return self.context.working.replace(
                old_text, new_text, -1 if bool(arguments.get("replace_all", False)) else 1
            )
        raise ValueError("Use content or the old_text and new_text pair.")

    def _validate_artifact_references(self, candidate: str) -> None:
        import re

        references = re.findall(r"artifact:([A-Za-z0-9_-]+)", candidate)
        if candidate.count("artifact:") != len(references):
            raise ValueError("Artifact reference is malformed.")
        for digest in references:
            reference = "artifact:" + digest
            if not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError(f"Artifact reference is malformed: {reference}")
            try:
                self.store.read_artifact(reference, 0, 0)
            except OSError as exc:
                raise ValueError(
                    f"Artifact reference does not exist or is unreadable: {reference}"
                ) from exc

    async def _fold_tail(self, *, portable: bool = False) -> None:
        if not self.tail:
            return
        context_calls = {
            item["call_id"]
            for item in self.tail
            if item.get("type") in {"function_call", "tool_call"}
            and item.get("name") in {"read_context", "edit_context"}
        }
        records = []
        for item in self.tail:
            if item.get("call_id") in context_calls:
                if portable and item.get("type") == "function_call_output":
                    records.append(
                        f"Tool observation from {item['call_id']}:\n{item['output'][:512]}"
                    )
                continue
            if item.get("type") == "function_call_output":
                records.append(f"Tool observation from {item['call_id']}:\n{item['output']}")
            elif item.get("type") in {"function_call", "tool_call"}:
                records.append(
                    f"Model action {item['call_id']}: {item['name']}\n"
                    + item.get("arguments", "")[:2048]
                )
            elif item.get("type") == "message" and item.get("role") == "assistant":
                content = item.get("content")
                text = (
                    content
                    if isinstance(content, str)
                    else "\n".join(
                        part["text"]
                        for part in (content if isinstance(content, list) else [])
                        if isinstance(part, dict)
                        and part.get("type") == "output_text"
                        and isinstance(part.get("text"), str)
                    )
                )
                if text:
                    records.append(f"Model observation:\n{text}")
        reference = self.store.save_artifact(json.dumps(records, ensure_ascii=False))
        if records:
            heading = (
                f"\n\n{EXCHANGE_PREFIX}{reference}):\n"
                + "\n\n".join(records)
            )
            self.context.working = (self.context.working + heading).strip()
        self._clear_tail()
        await self._emit("context_exchange_folded", {"items": len(records), "artifact": reference})

    def _clear_tail(self) -> None:
        self.tail = []
        self._tail_model = None
        self._tail_route = None

    def _result_text(self, result: Any) -> str:
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, sort_keys=True, default=str)

    def save_checkpoint(self) -> tuple[str, int]:
        state = {
            "run_id": self.run_id,
            "agent_id": self.agent_id,
            "task": self.context.task,
            "instructions": self._system_prompt,
            "web_search": self.web_search,
            "split_exchanges": self.split_exchanges,
            "search_requested": self._search_requested,
            "requires_completion_guard": self.completion_guard is not None,
            "requires_completion_validator": self.completion_validator is not None,
            "context": self.context.snapshot(),
            "tail": self.tail,
            "tail_model": self._tail_model,
            "tail_route": self._tail_route,
            "model": self.model,
            "limits": self.limits.snapshot(),
            "calls_used": self.calls_used,
            "invalid_edits": self.invalid_edits,
            "progress": asdict(self._progress),
            "done": self.done,
            "result": self.result,
            "stop_reason": self.stop_reason,
            "elapsed_seconds": self._elapsed(),
            "actions": self._action_states,
            "action_results": self._action_results,
            "event_position": self.store.event_count,
        }
        path = self.store.save_checkpoint(state)
        return str(path), self.store.event_count

    async def checkpoint(self) -> str:
        path, position = self.save_checkpoint()
        await self._emit("checkpoint_saved", {"path": path, "event_position": position})
        return path

    @classmethod
    def resume(
        cls,
        run_id: str,
        agent_id: str,
        task: str,
        provider: Provider,
        store: RunStore,
        ledger: ExpenseLedger,
        tools: ToolSet | None = None,
        limits: Limits | None = None,
        model: str = "gpt-6-luna",
        on_event: EventCallback | None = None,
        checkpoint: str | None = None,
        token_counter: Callable[[str], int] | None = None,
        request_observations: Callable[[], str] | None = None,
        completion_guard: Callable[[], str | None] | None = None,
        model_route: Callable[[str], str | None] | None = None,
        completion_validator: Callable[[str], str | None] | None = None,
        *,
        web_search: bool | None = None,
        split_exchanges: bool | None = None,
    ) -> "Engine":
        state = store.load_checkpoint(checkpoint)
        if state["run_id"] != run_id or state["agent_id"] != agent_id:
            raise ValueError("The checkpoint belongs to a different run or agent.")
        if "instructions" not in state:
            raise ValueError("This checkpoint has no saved host instructions. Inspect the run.")
        if not state["done"]:
            if state.get("requires_completion_validator") and completion_validator is None:
                raise ValueError("Supply the completion validator to resume this run.")
            if state.get("requires_completion_guard") and completion_guard is None:
                raise ValueError("Supply the completion guard to resume this run.")
        if "limits" in state:
            limits = Limits.restore(state["limits"], limits)
        elif limits is None and not state["done"]:
            raise ValueError("Supply the original limits for this unfinished checkpoint.")
        ledger.recover_requests(store, run_id, agent_id)
        engine = cls(
            run_id,
            agent_id,
            task,
            provider,
            store,
            ledger,
            tools,
            limits or Limits(),
            model,
            on_event,
            token_counter,
            request_observations,
            completion_guard,
            model_route,
            completion_validator,
            web_search=state.get("web_search", False) if web_search is None else web_search,
            split_exchanges=(
                state.get("split_exchanges", False) if split_exchanges is None else split_exchanges
            ),
        )
        engine._search_requested = engine.web_search and state.get("search_requested", False)
        engine.context = Context.restore(state["context"])
        engine._system_prompt = state["instructions"]
        engine.tail = list(state.get("tail", []))
        engine.model = state.get("model", model)
        engine._tail_model = state.get("tail_model", engine.model)
        engine._tail_route = state.get("tail_route")
        engine.calls_used = int(state.get("calls_used", 0))
        engine.invalid_edits = int(state.get("invalid_edits", 0))
        engine._progress = ProgressWatch.restore(state.get("progress", {}))
        engine.done = bool(state.get("done", False))
        engine.result = state.get("result")
        engine.stop_reason = state.get("stop_reason")
        engine._elapsed_before = float(state.get("elapsed_seconds", 0))
        engine._action_states = dict(state.get("actions", {}))
        engine._action_results = dict(state.get("action_results", {}))
        events = store.events(start=int(state.get("event_position", 0)))
        started: dict[str, str] = {}
        terminal: set[str] = set()
        for event in events:
            payload = event["payload"]
            if event["kind"] == "tool_action_started":
                started[payload["call_id"]] = payload["name"]
            if event["kind"] in {
                "tool_action_completed",
                "tool_action_unknown",
                "tool_action_rejected",
            }:
                terminal.add(payload["call_id"])
        requests: dict[str, dict[str, Any]] = {}
        responses: set[str] = set()
        provider_unknown: list[dict[str, Any]] = []
        provider_rejected: list[dict[str, Any]] = []
        state_advanced = False
        saved_stop_reason = None
        for event in events:
            payload = event["payload"]
            if event["kind"] == "model_request":
                engine.model = payload["model"]
                requests[payload["request_id"]] = payload
                engine.calls_used = max(
                    engine.calls_used, int(payload["request_id"].rsplit(":", 1)[-1])
                )
            elif event["kind"] == "run_stopped":
                saved_stop_reason = payload["reason"]
            elif event["kind"] == "steering":
                engine._search_requested = False
                engine._progress.reset()
                engine.context.add_constraint(payload["text"])
                engine.context.revision = int(payload["revision"])
            elif event["kind"] in {
                "model_reply",
                "provider_attempt_unknown",
                "model_request_rejected",
            }:
                responses.add(payload["request_id"])
                if event["kind"] == "provider_attempt_unknown":
                    provider_unknown.append(payload)
                if event["kind"] == "model_request_rejected":
                    provider_rejected.append(payload)
                if event["kind"] == "model_reply":
                    state_advanced = True
            elif event["kind"] in {
                "tool_action_completed",
                "tool_action_unknown",
                "tool_action_rejected",
            }:
                state_advanced = True
        recovered_unknown_action = False
        for call_id, name in started.items():
            if call_id not in terminal:
                recovered_unknown_action = True
                engine._action_states[call_id] = "unknown"
                engine._action_results[call_id] = store.save_artifact(
                    "Action outcome is unknown after interruption."
                )
                engine._record_event(
                    "tool_action_unknown",
                    {
                        "call_id": call_id,
                        "name": name,
                        "error": "Process stopped after action start.",
                    },
                )
        checkpoint_started = [
            call_id for call_id, value in engine._action_states.items() if value == "started"
        ]
        if checkpoint_started:
            receipts = {record["call_id"]: record for record in store.action_records()}
            for call_id in checkpoint_started:
                if (receipt := receipts.get(call_id)) is not None:
                    state_advanced = True
                    engine._action_states[call_id] = receipt["outcome"].removeprefix("tool_action_")
                    if receipt["artifact"] is not None:
                        engine._action_results[call_id] = receipt["artifact"]
                    continue
                recovered_unknown_action = True
                engine._action_states[call_id] = "unknown"
                engine._action_results[call_id] = store.save_artifact(
                    "Action outcome is unknown after interruption."
                )
                engine._record_event(
                    "tool_action_unknown",
                    {
                        "call_id": call_id,
                        "name": "unknown",
                        "error": "Action was started at checkpoint.",
                    },
                )
        if recovered_unknown_action or any(
            value == "unknown" for value in engine._action_states.values()
        ):
            engine.done = True
            engine.stop_reason = "An action outcome is unknown; inspect it before continuing."
        if provider_rejected:
            engine.done = True
            engine.stop_reason = provider_rejected[-1]["reason"]
        if state_advanced:
            engine.done = True
            engine.stop_reason = (
                "Run state advanced after this checkpoint; inspect the event log before continuing."
            )
        pending = [request_id for request_id in requests if request_id not in responses]
        if provider_unknown:
            engine.done = True
            engine.stop_reason = (
                "Provider outcome is unknown; inspect the attempt before continuing."
            )
        if pending:
            request_id = pending[-1]
            engine.done = True
            engine.stop_reason = (
                "Provider outcome is unknown; inspect the attempt before continuing."
            )
            engine._record_event(
                "provider_attempt_unknown",
                {
                    "request_id": request_id,
                    "attempt_id": request_id,
                    "error": "Process stopped before a provider response was saved.",
                },
            )
        if saved_stop_reason is not None:
            engine.done = True
            engine.stop_reason = saved_stop_reason
        return engine
