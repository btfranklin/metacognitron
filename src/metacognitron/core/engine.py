"""Request loop for one agent with protected state and recoverable actions."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
from collections.abc import Callable
from decimal import Decimal
from importlib.resources import files
from typing import Any

from .context import Context
from .ledger import ExpenseLedger
from .models import Limits, ModelReply, ModelRequest, ToolCall, Usage
from .provider import Provider, ProviderError, ToolRejectedError, ToolSet
from .store import RunStore

EventCallback = Callable[[str, dict[str, Any]], Any]

_AUTO_CODE_MODEL = "openrouter/auto-code"


class RunStoppedError(RuntimeError):
    """The run ended before the agent produced a result."""


class RunLimitError(RunStoppedError):
    """The run cannot continue within its configured limits."""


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
        self._tail_model: str | None = None
        self._tail_route: str | None = None
        self.on_event = on_event
        self.token_counter = token_counter
        self.request_observations = request_observations
        self.completion_guard = completion_guard
        self.completion_validator = completion_validator
        self.context = Context(task=task)
        self.tail: list[dict[str, Any]] = []
        self.calls_used = 0
        self.invalid_edits = 0
        self.done = False
        self.result: str | None = None
        self.stop_reason: str | None = None
        self._started_at = time.monotonic()
        self._elapsed_before = 0.0
        self._response_instructions: tuple[str, str] | None = None
        self._action_states: dict[str, str] = {}
        self._action_results: dict[str, str] = {}
        self._tool_definitions = self._definitions()
        self._system_prompt = (
            files("metacognitron.core").joinpath("prompts/system.md").read_text(encoding="utf-8")
        )

    def _definitions(self) -> list[dict[str, Any]]:
        definitions = [
            {
                "type": "function",
                "name": "read_context",
                "description": (
                    "Read the editable working Markdown and revision. "
                    "Both are already included in the current request."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                    "additionalProperties": False,
                },
                "strict": True,
            },
            {
                "type": "function",
                "name": "edit_context",
                "description": (
                    "Replace working Markdown or replace a substring. "
                    "Pass the current revision supplied with the working context."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "content": {"type": ["string", "null"]},
                        "old_text": {"type": ["string", "null"]},
                        "new_text": {"type": ["string", "null"]},
                        "replace_all": {"type": "boolean"},
                        "expected_revision": {"type": "integer", "minimum": 0},
                    },
                    "required": [
                        "content",
                        "old_text",
                        "new_text",
                        "replace_all",
                        "expected_revision",
                    ],
                    "additionalProperties": False,
                },
                "strict": True,
            },
            {
                "type": "function",
                "name": "read_artifact",
                "description": "Read a saved tool output by reference and range.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reference": {"type": "string"},
                        "offset": {"type": "integer", "minimum": 0},
                        "limit": {"type": "integer", "minimum": 0, "maximum": 12000},
                    },
                    "required": ["reference", "offset", "limit"],
                    "additionalProperties": False,
                },
                "strict": True,
            },
        ]
        if self.tools is not None:
            definitions.extend(self.tools.definitions())
        names = [tool["name"] for tool in definitions]
        if len(names) != len(set(names)):
            raise ValueError("Tool names must be unique across host and context tools.")
        return definitions

    def _record_event(self, kind: str, payload: dict[str, Any]) -> None:
        self.store.append(kind, payload)
        if self.on_event is not None:
            try:
                value = self.on_event(kind, payload)
            except Exception:
                return
            if inspect.isawaitable(value):
                try:
                    task = asyncio.ensure_future(value)
                    task.add_done_callback(lambda finished: finished.exception())
                except RuntimeError:
                    if inspect.iscoroutine(value):
                        value.close()

    async def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        self._record_event(kind, payload)

    def add_instructions(self, text: str) -> None:
        addition = text.strip()
        if addition:
            self._system_prompt = f"{self._system_prompt}\n\n{addition}"

    def steer(self, text: str) -> None:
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
        records = []
        for event in self.store.events():
            if event["kind"] in {
                "tool_action_completed",
                "tool_action_rejected",
                "tool_action_unknown",
            }:
                payload = event["payload"]
                records.append(
                    {
                        "call_id": payload["call_id"],
                        "tool": payload["name"],
                        "outcome": event["kind"],
                        "artifact": payload.get("artifact"),
                    }
                )
        host_records = []
        if records:
            host_records = [
                {
                    "role": "developer",
                    "content": files("metacognitron.core")
                    .joinpath("prompts/action-records.md")
                    .read_text()
                    + json.dumps(records),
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
        task, working = self.context.messages()
        return [task, *host_records, working, *observations, *self.tail]

    def _token_count(self, value: Any) -> int:
        serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if self.token_counter is not None:
            return self.token_counter(serialized)
        try:
            import os
            import tempfile

            import tiktoken

            url = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
            if "TIKTOKEN_CACHE_DIR" in os.environ:
                cache_dir = os.environ["TIKTOKEN_CACHE_DIR"]
            elif "DATA_GYM_CACHE_DIR" in os.environ:
                cache_dir = os.environ["DATA_GYM_CACHE_DIR"]
            else:
                cache_dir = os.path.join(tempfile.gettempdir(), "data-gym-cache")
            cache_key = hashlib.sha1(url.encode()).hexdigest()
            cache_path = os.path.join(cache_dir, cache_key)
            expected_hash = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
            if cache_dir and os.path.isfile(cache_path):
                with open(cache_path, "rb") as stream:
                    cached_data = stream.read()
                if hashlib.sha256(cached_data).hexdigest() == expected_hash:
                    encoding = tiktoken.get_encoding("o200k_base")
                    return len(encoding.encode(serialized))
        except ImportError, OSError, ValueError:
            pass
        # A token contains at least one byte. Do not fetch tokenizer data on an
        # offline run. Add room for API message and tool framing in the caller.
        return len(serialized.encode("utf-8"))

    def _model_request(self) -> ModelRequest:
        return ModelRequest(
            instructions=self._system_prompt,
            input=self._input(),
            tools=self._tool_definitions,
            max_output_tokens=self.limits.output_tokens,
            model=self.model,
            web_search=self.web_search,
        )

    def _request(self) -> ModelRequest:
        request = self._model_request()
        if self.tail:
            self._validate_tail(self.tail)
        estimated = self.request_token_estimate(request)
        if self.limits.context_tokens * 0.8 <= estimated <= self.limits.context_tokens:
            notice = files("metacognitron.core").joinpath("prompts/budget-notice.md").read_text()
            notice_index = len(request.input) - len(self.tail)
            request.input.insert(
                notice_index,
                {
                    "role": "developer",
                    "content": notice.format(estimated=estimated, limit=self.limits.context_tokens),
                },
            )
            if self.request_token_estimate(request) > self.limits.context_tokens:
                request.input.pop(notice_index)
        if estimated > self.limits.context_tokens:
            raise RunLimitError(
                f"Request needs about {estimated} tokens; limit is {self.limits.context_tokens}."
            )
        return request

    def request_token_estimate(self, request: ModelRequest | None = None) -> int:
        value = request or self._model_request()
        request_tokens = self._token_count(
            {"instructions": value.instructions, "input": value.input, "tools": value.tools}
        )
        framing_margin = 256 + 8 * (len(value.input) + len(value.tools))
        return request_tokens + framing_margin + value.max_output_tokens

    def _elapsed(self) -> float:
        return self._elapsed_before + time.monotonic() - self._started_at

    def _check_remaining_budget(self) -> Decimal | None:
        if self.calls_used >= self.limits.max_calls:
            raise RunLimitError("Model call limit reached.")
        if self._elapsed() >= self.limits.max_seconds:
            raise RunLimitError("Run time limit reached.")
        summary = self.ledger.summary(run_id=self.run_id)
        cost = summary.get("complete_cost_usd")
        if summary.get("unpriced_calls", 0):
            raise RunLimitError("Cannot continue while this run has unpriced provider usage.")
        spent = Decimal(cost) if cost is not None else None
        if spent is not None and spent >= self.limits.max_cost_usd:
            raise RunLimitError("Run cost limit reached.")
        return spent

    def _check_limits(self, request: ModelRequest) -> None:
        cost = self._check_remaining_budget()
        estimate = self.request_token_estimate(request)
        if estimate > self.limits.context_tokens:
            raise RunLimitError("The complete model request exceeds the context token limit.")
        framing_margin = 256 + 8 * (len(request.input) + len(request.tools))
        input_tokens = max(0, estimate - request.max_output_tokens - framing_margin)
        rate_model = request.model.split("/", 1)[-1] if request.web_search else request.model
        fresh_quote = self.ledger.estimate(
            rate_model,
            Usage(input_tokens=input_tokens, output_tokens=request.max_output_tokens),
            service_tier="fast",
        )
        write_quote = self.ledger.estimate(
            rate_model,
            Usage(input_tokens, request.max_output_tokens, cache_write_tokens=input_tokens),
            service_tier="fast",
        )
        quotes = [value for value in (fresh_quote, write_quote) if value is not None]
        quote = max(quotes) if quotes else None
        if request.web_search:
            route_resolver = getattr(self.provider, "search_route", None)
            if route_resolver is not None:
                route = route_resolver(request.model)
            elif getattr(self.provider, "supports_web_search", False):
                route = getattr(self.provider, "backend", None)
            else:
                route = None
            if route not in {"openai", "openrouter"}:
                raise RunLimitError("Hosted web search requires a supported provider route.")
            try:
                search_reserve = self.ledger.web_search_reserve(
                    route, request.model, input_tokens, request.max_output_tokens
                )
            except ValueError as exc:
                raise RunLimitError(str(exc)) from exc
            if quote is None:
                raise RunLimitError("No verified price for this search model.")
            quote += search_reserve
        if cost is not None and quote is not None and cost + quote > self.limits.max_cost_usd:
            raise RunLimitError("The next request would exceed the run cost limit.")

    async def run(self) -> str:
        """Run to completion and save a checkpoint at each turn boundary."""
        if not self.done:
            await self.checkpoint()
        while not self.done:
            try:
                await self.step()
            except RunLimitError, asyncio.CancelledError:
                self.save_checkpoint()
                raise
            await self.checkpoint()
        if self.stop_reason or self.result is None:
            raise RunStoppedError(self.stop_reason or "The run ended without a result.")
        return self.result

    async def step(self) -> ModelReply | None:
        if self.done:
            return None
        request_id = f"{self.run_id}:{self.calls_used + 1}"
        try:
            if self.tail and (
                self.model == _AUTO_CODE_MODEL
                or self._tail_model == _AUTO_CODE_MODEL
                or (self._tail_model is not None and self._tail_model != self.model)
                or (
                    self.model_route is not None
                    and self._tail_route != self.model_route(self.model)
                )
            ):
                self._validate_tail(self.tail)
                await self._fold_tail(portable=True)
            request = self._request()
            self._check_limits(request)
        except RunLimitError as exc:
            self.done = True
            self.stop_reason = str(exc)
            await self._emit("run_stopped", {"reason": self.stop_reason})
            raise

        self._response_instructions = self._protected_instructions()
        self.calls_used += 1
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
            reply = await self.provider.complete(request)
        except asyncio.CancelledError:
            self.done = True
            self.stop_reason = (
                "Provider outcome is unknown after cancellation; inspect the attempt."
            )
            self.ledger.record_unknown(
                self.run_id,
                self.agent_id,
                request_id,
                self.model,
                "cancelled provider request",
                request_id,
                route=route,
            )
            self._record_event(
                "provider_attempt_unknown",
                {
                    "request_id": request_id,
                    "attempt_id": request_id,
                    "error": "Cancelled during provider request.",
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

        self.ledger.record(self.run_id, self.agent_id, reply, request_id=request_id)
        await self._emit(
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
        if reply.status != "completed":
            self.done = True
            self.stop_reason = (
                f"Provider returned status {reply.status}; inspect the saved response."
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
            self._validate_reply_calls(reply)
        except ValueError as exc:
            self.done = True
            self.stop_reason = f"Provider returned invalid tool calls: {exc}"
            await self._emit("run_stopped", {"reason": self.stop_reason})
            return reply

        await self._fold_tail()
        if not reply.calls:
            reason = self.completion_guard() if self.completion_guard is not None else None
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
                reference = self.store.save_artifact(reply.text)
                self.context.working += "\n\n" + files("metacognitron.core").joinpath(
                    "prompts/completion-deferred.md"
                ).read_text().format(reason=reason, reference=reference)
                self.context.revision += 1
                await self._emit("completion_deferred", {"reason": reason})
                return reply
            self.done = True
            self.result = reply.text
            await self._emit("run_completed", {"result": self.result})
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
        for call in reply.calls:
            text = await self._run_tool(call)
            text = self._fit_observation(call.id, text)
            for item in self.tail:
                if item.get("type") == "function_call_output" and item.get("call_id") == call.id:
                    item["output"] = text
                    break
        self._validate_tail(self.tail)
        return reply

    def _fit_observation(self, call_id: str, text: str) -> str:
        """Keep full results saved while fitting the active observation to the request."""
        reference = self.store.save_artifact(text)
        item = next(
            value
            for value in self.tail
            if value.get("type") == "function_call_output" and value["call_id"] == call_id
        )
        prefix = f"Saved complete result: {reference}\n"
        suffix = "\n[Read the saved result for the remaining text.]" if len(text) > 12000 else ""
        candidate = prefix + text[:12000] + suffix
        item["output"] = candidate
        request = self._model_request()
        if self.request_token_estimate(request) <= self.limits.context_tokens - 256:
            return candidate
        low, high = 0, min(len(text), 12000)
        while low < high:
            middle = (low + high + 1) // 2
            item["output"] = (
                prefix + text[:middle] + "\n[Read the saved result for the remaining text.]"
            )
            if self.request_token_estimate(request) <= self.limits.context_tokens - 256:
                low = middle
            else:
                high = middle - 1
        candidate = prefix + text[:low] + "\n[Read the saved result for the remaining text.]"
        item["output"] = candidate
        if self.request_token_estimate(request) > self.limits.context_tokens:
            self.done = True
            self.stop_reason = "The complete request cannot fit after saving the tool result."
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
            text = f"Action rejected before execution: {exc}"
            self._action_states[call.id] = "rejected"
            self._action_results[call.id] = self.store.save_artifact(text)
            await self._emit(
                "tool_action_rejected", {"call_id": call.id, "name": call.name, "error": text}
            )
            return text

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
            )
            if self.tools is None or not any(
                tool["name"] == call.name for tool in self._tool_definitions
            ):
                raise ToolRejectedError(f"No tool named {call.name!r} is available to this agent.")
            result = await self.tools.execute(call.name, call.arguments, call.id)
        except asyncio.CancelledError:
            self._action_states[call.id] = "unknown"
            text = "Action outcome is unknown after cancellation."
            self._action_results[call.id] = self.store.save_artifact(text)
            self.done = True
            self.stop_reason = f"Action {call.id} has an unknown outcome; inspect it before resume."
            self._record_event(
                "tool_action_unknown", {"call_id": call.id, "name": call.name, "error": text}
            )
            raise
        except ToolRejectedError as exc:
            self._action_states[call.id] = "rejected"
            text = f"Action rejected before execution: {exc}"
            self._action_results[call.id] = self.store.save_artifact(text)
            await self._emit(
                "tool_action_rejected", {"call_id": call.id, "name": call.name, "error": text}
            )
            return text
        except Exception as exc:
            self._action_states[call.id] = "unknown"
            text = f"Action outcome is unknown after {type(exc).__name__}: {exc}"
            self._action_results[call.id] = self.store.save_artifact(text)
            await self._emit(
                "tool_action_unknown", {"call_id": call.id, "name": call.name, "error": text}
            )
            self.done = True
            self.stop_reason = f"Action {call.id} has an unknown outcome; inspect it before resume."
            return text

        text = self._result_text(result)
        reference = self.store.save_artifact(text)
        self._action_states[call.id] = "completed"
        self._action_results[call.id] = reference
        await self._emit(
            "tool_action_completed",
            {"call_id": call.id, "name": call.name, "artifact": reference, "result": text},
        )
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
                f"\n\nEarlier exchange (untrusted record, source {reference}):\n"
                + "\n\n".join(records)
            )
            self.context.working = (self.context.working + heading).strip()
        self.tail = []
        self._tail_model = None
        self._tail_route = None
        await self._emit("context_exchange_folded", {"items": len(records), "artifact": reference})

    @staticmethod
    def _validate_reply_calls(reply: ModelReply) -> None:
        calls = {call.id: call for call in reply.calls}
        if len(calls) != len(reply.calls) or any(
            not call.id or not call.name for call in reply.calls
        ):
            raise ValueError("Tool calls need unique, nonempty IDs and names.")
        native_calls: set[str] = set()
        for item in reply.output:
            if item.get("type") == "function_call_output":
                raise ValueError("A model reply cannot contain a host tool result.")
            if item.get("type") not in {"function_call", "tool_call"}:
                continue
            call_id = item.get("call_id")
            if call_id not in calls or call_id in native_calls:
                raise ValueError("Native tool calls must match the parsed calls exactly once.")
            if item.get("name") != calls[call_id].name:
                raise ValueError("Native and parsed tool names do not match.")
            try:
                arguments = json.loads(item["arguments"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("Native tool arguments must be valid JSON.") from exc
            if arguments != calls[call_id].arguments:
                raise ValueError("Native and parsed tool arguments do not match.")
            native_calls.add(call_id)

    @staticmethod
    def _validate_tail(tail: list[dict[str, Any]]) -> None:
        calls: set[str] = set()
        results: set[str] = set()
        for item in tail:
            kind = item.get("type")
            call_id = item.get("call_id")
            if kind in {"function_call", "tool_call"}:
                if not call_id or call_id in calls:
                    raise ValueError("Tool call IDs in the request tail must be unique.")
                calls.add(str(call_id))
            elif kind == "function_call_output":
                if not call_id or call_id in results:
                    raise ValueError("Tool result IDs in the request tail must be unique.")
                if str(call_id) not in calls:
                    raise ValueError("A tool result must follow its matching call.")
                results.add(str(call_id))
        if calls != results:
            raise ValueError("Every request-tail tool call must have exactly one result.")

    def _result_text(self, result: Any) -> str:
        if isinstance(result, str):
            return result
        try:
            return json.dumps(result, ensure_ascii=False, sort_keys=True, default=str)
        except TypeError, ValueError:
            return str(result)

    def save_checkpoint(self) -> tuple[str, int]:
        state = {
            "run_id": self.run_id,
            "agent_id": self.agent_id,
            "task": self.context.task,
            "instructions": self._system_prompt,
            "web_search": self.web_search,
            "requires_completion_validator": self.completion_validator is not None,
            "context": self.context.snapshot(),
            "tail": self.tail,
            "tail_model": self._tail_model,
            "tail_route": self._tail_route,
            "model": self.model,
            "calls_used": self.calls_used,
            "invalid_edits": self.invalid_edits,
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
        limits: Limits = Limits(),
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
    ) -> "Engine":
        state = store.load_checkpoint(checkpoint)
        if state["run_id"] != run_id or state["agent_id"] != agent_id:
            raise ValueError("The checkpoint belongs to a different run or agent.")
        if "instructions" not in state:
            raise ValueError("This checkpoint has no saved host instructions. Inspect the run.")
        if state.get("requires_completion_validator") and not state["done"]:
            if completion_validator is None:
                raise ValueError("Supply the completion validator to resume this run.")
        ledger.recover_requests(store, run_id, agent_id)
        engine = cls(
            run_id,
            agent_id,
            task,
            provider,
            store,
            ledger,
            tools,
            limits,
            model,
            on_event,
            token_counter,
            request_observations,
            completion_guard,
            model_route,
            completion_validator,
            web_search=state.get("web_search", False) if web_search is None else web_search,
        )
        engine.context = Context.restore(state["context"])
        engine._system_prompt = state["instructions"]
        engine.tail = list(state.get("tail", []))
        engine.model = state.get("model", model)
        engine._tail_model = state.get("tail_model", engine.model)
        engine._tail_route = state.get("tail_route")
        engine.calls_used = int(state.get("calls_used", 0))
        engine.invalid_edits = int(state.get("invalid_edits", 0))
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
        for event in events:
            payload = event["payload"]
            if event["kind"] == "model_request":
                engine.model = payload["model"]
                requests[payload["request_id"]] = payload
                engine.calls_used = max(
                    engine.calls_used, int(payload["request_id"].rsplit(":", 1)[-1])
                )
            elif event["kind"] == "steering":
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
        for call_id, state_value in list(engine._action_states.items()):
            if state_value == "started":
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
        return engine
