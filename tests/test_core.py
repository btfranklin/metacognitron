from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from metacognitron import RunStoppedError
from metacognitron.core import (
    Engine,
    ExpenseLedger,
    Limits,
    ModelReply,
    ModelRequest,
    RunLimitError,
    RunStore,
    ToolCall,
    ToolRejectedError,
    Usage,
)


class FakeProvider:
    def __init__(self, replies: list[ModelReply]):
        self.replies = replies
        self.requests: list[ModelRequest] = []

    async def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        return self.replies.pop(0)


class FakeTools:
    def __init__(self, result: Any = "done", fail: bool = False):
        self.result = result
        self.fail = fail
        self.calls = 0

    def definitions(self) -> list[dict[str, Any]]:
        return [{"type": "function", "name": "mutate", "parameters": {"type": "object"}}]

    async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> Any:
        self.calls += 1
        if self.fail:
            raise TimeoutError("connection ended after dispatch")
        return self.result


class WaitingProvider:
    def __init__(self):
        self.started = asyncio.Event()

    async def complete(self, request: ModelRequest) -> ModelReply:
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class WaitingTools(FakeTools):
    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()

    async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> Any:
        self.calls += 1
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class RejectingProvider:
    async def complete(self, request: ModelRequest) -> ModelReply:
        raise RunLimitError("provider preflight budget limit")


class RejectingTools(FakeTools):
    async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> Any:
        self.calls += 1
        raise ToolRejectedError("workspace path is outside the selected root")


def reply(
    response_id: str,
    calls: list[ToolCall] | None = None,
    text: str = "",
    output: list[dict[str, Any]] | None = None,
) -> ModelReply:
    return ModelReply(
        id=response_id,
        text=text,
        calls=calls or [],
        usage=Usage(input_tokens=10, output_tokens=3),
        output=output or [],
        model="gpt-6-luna",
    )


def setup(
    tmp_path: Path,
    provider: FakeProvider,
    tools: FakeTools | None = None,
    limits: Limits | None = None,
) -> Engine:
    root = tmp_path / "run"
    return Engine(
        run_id="run-1",
        agent_id="agent-1",
        task="Keep this task protected.",
        provider=provider,
        store=RunStore(root),
        ledger=ExpenseLedger(tmp_path / "expenses.jsonl"),
        tools=tools,
        limits=limits or Limits(),
        token_counter=lambda text: (len(text) + 3) // 4,
    )


@pytest.mark.asyncio
async def test_runtime_observations_count_against_the_full_request_budget(tmp_path: Path) -> None:
    provider = FakeProvider([reply("unused", text="done")])
    engine = setup(tmp_path, provider, limits=Limits(context_tokens=5000, output_tokens=256))
    engine.request_observations = lambda: "runtime observation " * 5000
    with pytest.raises(RunLimitError, match="tokens"):
        await engine.step()
    assert provider.requests == []
    assert engine.context.working == ""


@pytest.mark.asyncio
async def test_accepted_edit_changes_the_next_provider_request(tmp_path: Path) -> None:
    edit = ToolCall(
        "edit-1",
        "edit_context",
        {
            "content": "Use the verified value: 42.",
            "old_text": None,
            "new_text": None,
            "replace_all": False,
            "expected_revision": 0,
        },
    )
    provider = FakeProvider([reply("r1", [edit]), reply("r2", text="Done.")])
    engine = setup(tmp_path, provider)

    await engine.step()
    await engine.step()

    second = provider.requests[1]
    assert any("Use the verified value: 42." in json.dumps(item) for item in second.input)
    assert second.input[-2]["type"] == "function_call"
    assert second.input[-1]["type"] == "function_call_output"
    assert second.input[-2]["call_id"] == second.input[-1]["call_id"] == "edit-1"
    assert engine.context.revision == 1


@pytest.mark.asyncio
async def test_protected_correction_survives_working_context_edit(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            reply(
                "r1",
                [
                    ToolCall(
                        "edit-1",
                        "edit_context",
                        {
                            "content": "Replace all notes.",
                            "old_text": None,
                            "new_text": None,
                            "replace_all": False,
                            "expected_revision": 1,
                        },
                    )
                ],
            ),
            reply("r2", text="Done."),
        ]
    )
    engine = setup(tmp_path, provider)
    engine.steer("Keep the exact file name source.csv.")

    await engine.step()
    await engine.step()

    protected = json.dumps(provider.requests[1].input[0])
    assert "Keep this task protected." in protected
    assert "exact file name source.csv" in protected
    assert "Replace all notes." in json.dumps(provider.requests[1].input)


@pytest.mark.asyncio
async def test_stale_revision_rejects_edit_without_changing_context(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            reply(
                "r1",
                [
                    ToolCall(
                        "edit-1",
                        "edit_context",
                        {
                            "content": "Stale overwrite.",
                            "old_text": None,
                            "new_text": None,
                            "replace_all": False,
                            "expected_revision": 0,
                        },
                    )
                ],
            )
        ]
    )
    engine = setup(tmp_path, provider)
    engine.context.working = "Current state."
    engine.steer("Keep the correction.")

    await engine.step()

    assert engine.context.working == "Current state."
    assert engine.context.revision == 1
    assert "Revision conflict" in engine.tail[-1]["output"]


@pytest.mark.asyncio
async def test_missing_artifact_reference_rejects_edit(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            reply(
                "r1",
                [
                    ToolCall(
                        "edit-1",
                        "edit_context",
                        {
                            "content": (
                                "See artifact:"
                                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
                            ),
                            "old_text": None,
                            "new_text": None,
                            "replace_all": False,
                            "expected_revision": 0,
                        },
                    )
                ],
            )
        ]
    )
    engine = setup(tmp_path, provider)

    await engine.step()

    assert engine.context.working == ""
    assert "does not exist" in engine.tail[-1]["output"]


@pytest.mark.asyncio
async def test_original_tool_result_is_saved_and_retrievable(tmp_path: Path) -> None:
    tools = FakeTools(result={"stdout": "original output", "exit_code": 0})
    provider = FakeProvider([reply("r1", [ToolCall("tool-1", "mutate", {})])])
    engine = setup(tmp_path, provider, tools)

    await engine.step()

    events = engine.store.events()
    completed = next(event for event in events if event["kind"] == "tool_action_completed")
    assert json.loads(engine.store.read_artifact(completed["payload"]["artifact"])) == {
        "exit_code": 0,
        "stdout": "original output",
    }
    assert engine.tail[-1]["type"] == "function_call_output"
    assert engine.tail[-1]["call_id"] == "tool-1"


@pytest.mark.asyncio
async def test_invalid_edit_keeps_last_valid_context(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            reply(
                "r1",
                [
                    ToolCall(
                        "edit-1",
                        "edit_context",
                        {
                            "content": None,
                            "old_text": "missing",
                            "new_text": "bad",
                            "replace_all": False,
                            "expected_revision": 0,
                        },
                    )
                ],
            )
        ]
    )
    engine = setup(tmp_path, provider)
    engine.context.working = "Known good."

    await engine.step()

    assert engine.context.working == "Known good."
    assert engine.invalid_edits == 1
    assert "Edit rejected" in engine.tail[-1]["output"]


@pytest.mark.asyncio
async def test_call_limit_counts_context_edit_calls(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            reply(
                "r1",
                [
                    ToolCall(
                        "edit-1",
                        "edit_context",
                        {
                            "content": "x",
                            "old_text": None,
                            "new_text": None,
                            "replace_all": False,
                            "expected_revision": 0,
                        },
                    )
                ],
            )
        ]
    )
    engine = setup(tmp_path, provider, limits=Limits(max_calls=1))

    await engine.step()
    with pytest.raises(RunLimitError, match="call limit"):
        await engine.step()
    assert engine.calls_used == 1
    assert engine.done


@pytest.mark.asyncio
async def test_resume_uses_saved_action_result_without_repeating_effect(tmp_path: Path) -> None:
    action = ToolCall("effect-1", "mutate", {"path": "file.txt"})
    tools = FakeTools(result="written once")
    provider = FakeProvider([reply("r1", [action]), reply("r2", [action])])
    engine = setup(tmp_path, provider, tools)
    await engine.step()
    checkpoint = await engine.checkpoint()

    resumed = Engine.resume(
        run_id="run-1",
        agent_id="agent-1",
        task="Keep this task protected.",
        provider=provider,
        store=engine.store,
        ledger=engine.ledger,
        tools=tools,
        checkpoint=checkpoint,
        token_counter=lambda text: (len(text) + 3) // 4,
    )
    await resumed.step()

    assert tools.calls == 1
    assert resumed.tail[-1]["output"].endswith("written once")
    reference = resumed.tail[-1]["output"].splitlines()[0].removeprefix("Saved complete result: ")
    assert resumed.store.read_artifact(reference) == "written once"
    assert resumed.calls_used == 2


@pytest.mark.asyncio
async def test_resume_stops_after_unresolved_action_start(tmp_path: Path) -> None:
    provider = FakeProvider([reply("r1", [ToolCall("effect-1", "mutate", {})])])
    tools = FakeTools(fail=True)
    engine = setup(tmp_path, provider, tools)
    await engine.step()
    assert engine.done
    checkpoint = await engine.checkpoint()
    # Model a process stop after a durable start record but before a terminal record.
    engine.store.append(
        "tool_action_started", {"call_id": "interrupted", "name": "mutate", "arguments": {}}
    )

    resumed = Engine.resume(
        run_id="run-1",
        agent_id="agent-1",
        task="Keep this task protected.",
        provider=provider,
        store=engine.store,
        ledger=engine.ledger,
        tools=tools,
        checkpoint=checkpoint,
        token_counter=lambda text: (len(text) + 3) // 4,
    )

    assert resumed.done
    assert "unknown" in (resumed.stop_reason or "")
    assert tools.calls == 1


@pytest.mark.asyncio
async def test_provider_cancellation_is_recorded_as_unknown_and_does_not_resume(
    tmp_path: Path,
) -> None:
    provider = WaitingProvider()
    engine = setup(tmp_path, provider)
    task = asyncio.create_task(engine.step())
    await provider.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    checkpoint = await engine.checkpoint()

    resumed = Engine.resume(
        run_id="run-1",
        agent_id="agent-1",
        task="Keep this task protected.",
        provider=provider,
        store=engine.store,
        ledger=engine.ledger,
        tools=None,
        checkpoint=checkpoint,
        token_counter=lambda text: (len(text) + 3) // 4,
    )

    assert resumed.done
    assert await resumed.step() is None
    assert engine.ledger.summary(run_id="run-1")["unpriced_calls"] == 1
    assert engine.store.events()[-2]["kind"] == "provider_attempt_unknown"


@pytest.mark.asyncio
async def test_tool_cancellation_is_journaled_and_not_replayed(tmp_path: Path) -> None:
    provider = FakeProvider([reply("r1", [ToolCall("effect-1", "mutate", {})])])
    tools = WaitingTools()
    engine = setup(tmp_path, provider, tools)
    task = asyncio.create_task(engine.step())
    await tools.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    checkpoint = await engine.checkpoint()

    resumed = Engine.resume(
        run_id="run-1",
        agent_id="agent-1",
        task="Keep this task protected.",
        provider=provider,
        store=engine.store,
        ledger=engine.ledger,
        tools=tools,
        checkpoint=checkpoint,
        token_counter=lambda text: (len(text) + 3) // 4,
    )
    assert resumed.done
    assert await resumed.step() is None
    assert tools.calls == 1
    assert any(event["kind"] == "tool_action_unknown" for event in engine.store.events())


@pytest.mark.asyncio
async def test_provider_preflight_rejection_is_not_unknown_billing(tmp_path: Path) -> None:
    engine = setup(tmp_path, RejectingProvider())

    await engine.step()

    assert engine.done
    assert engine.ledger.records() == []
    assert engine.store.events()[-1]["kind"] == "model_request_rejected"


@pytest.mark.asyncio
async def test_tool_rejection_is_known_and_does_not_stop_the_run(tmp_path: Path) -> None:
    provider = FakeProvider([reply("r1", [ToolCall("tool-1", "mutate", {})])])
    tools = RejectingTools()
    engine = setup(tmp_path, provider, tools)

    await engine.step()

    assert not engine.done
    assert tools.calls == 1
    assert engine.store.events()[-1]["kind"] == "tool_action_rejected"
    assert "Action rejected before execution" in engine.tail[-1]["output"]


@pytest.mark.asyncio
async def test_incomplete_reply_usage_is_recorded_before_engine_stops(tmp_path: Path) -> None:
    incomplete = ModelReply(
        id="resp-incomplete",
        text="partial",
        calls=[],
        usage=Usage(input_tokens=20, output_tokens=7),
        output=[{"type": "reasoning", "opaque": "kept"}],
        model="gpt-6-luna",
        status="incomplete",
    )
    engine = setup(tmp_path, FakeProvider([incomplete]))

    await engine.step()

    assert engine.done
    assert engine.ledger.records()[0]["output_tokens"] == 7
    assert engine.store.events()[-2]["payload"]["output"] == [
        {"type": "reasoning", "opaque": "kept"}
    ]


@pytest.mark.asyncio
async def test_incomplete_tool_call_at_output_limit_does_not_run(tmp_path: Path) -> None:
    incomplete = ModelReply(
        id="cut-off",
        text="",
        calls=[ToolCall("write", "mutate", {})],
        usage=Usage(input_tokens=20, output_tokens=4096),
        output=[],
        model="gpt-6-luna",
        status="incomplete",
    )
    tools = FakeTools()
    engine = setup(tmp_path, FakeProvider([incomplete]), tools)
    await engine.step()
    assert tools.calls == 0
    assert engine.done and "4,096-token output limit" in (engine.stop_reason or "")
    assert engine.ledger.records()[0]["output_tokens"] == 4096


@pytest.mark.asyncio
async def test_context_stop_reports_total_and_preserves_tool_result(tmp_path: Path) -> None:
    call = ToolCall("write", "mutate", {"data": "x" * 24000})
    engine = setup(
        tmp_path, FakeProvider([reply("r1", [call])]), FakeTools("saved once"),
        Limits(context_tokens=5000, output_tokens=256),
    )
    await engine.step()
    assert engine.done
    reason = engine.stop_reason or ""
    assert f"{engine.request_token_estimate():,} tokens" in reason
    assert "256 for output" in reason and "limit is 5,000" in reason
    assert engine.store.read_artifact(engine.store.action_records()[0]["artifact"]) == "saved once"


@pytest.mark.asyncio
async def test_cost_limit_reserves_full_request_before_provider_call(tmp_path: Path) -> None:
    provider = FakeProvider([reply("should-not-run", text="No call")])
    engine = setup(tmp_path, provider, limits=Limits(max_cost_usd=Decimal("0.0001")))

    with pytest.raises(RunLimitError, match="cost limit"):
        await engine.step()

    assert provider.requests == []
    assert engine.calls_used == 0
    assert engine.ledger.records() == []


@pytest.mark.asyncio
async def test_unspecified_tier_still_reserves_the_higher_rate(tmp_path: Path) -> None:
    provider = FakeProvider([reply("fits", text="Done")])
    engine = setup(tmp_path, provider, limits=Limits(max_cost_usd=Decimal("0.003")))
    engine.token_counter = lambda _: 1000
    await engine.step()
    assert provider.requests[0].max_output_tokens == 2750
    assert engine.limits.output_tokens == 4096
    assert engine.calls_used == 1
    logged = next(e for e in engine.store.events() if e["kind"] == "model_request")
    assert logged["payload"]["max_output_tokens"] == 2750


@pytest.mark.asyncio
async def test_context_shrinks_after_tool_result_and_recovers(tmp_path):
    call = ToolCall("write", "mutate", {"data": "x" * 6400})
    provider = FakeProvider([reply("first", [call]), reply("last", text="Delivered")])
    tools = FakeTools("saved once")
    engine = setup(tmp_path, provider, tools, Limits(context_tokens=6000, output_tokens=4096))
    assert await engine.run() == "Delivered"
    assert tools.calls == 1 and engine.calls_used == 2
    assert provider.requests[0].max_output_tokens == 4096
    request = provider.requests[1]
    assert 1024 <= request.max_output_tokens < 4096
    assert engine.request_token_estimate(request) == engine.limits.context_tokens
    assert request.input[-1]["type"] == "function_call_output"
    assert engine.store.read_artifact(engine.store.action_records()[0]["artifact"]) == "saved once"
    assert "shorten your notes" in str(request.input)
    assert f"limited to {request.max_output_tokens} tokens" in str(request.input)
    assert "limited to 4096 tokens" in str(provider.requests[0].input)
    assert engine.limits.output_tokens == 4096


@pytest.mark.asyncio
async def test_floor_and_optional_notice_with_protected_context(tmp_path):
    engine = setup(tmp_path, FakeProvider([]), limits=Limits(context_tokens=6000))
    request = engine._model_request()
    margin = 256 + 8 * (len(request.input) + len(request.tools))
    engine.token_counter = lambda _: 6000 - margin - 1024
    fitted = engine._request(dispatch=True)
    assert fitted.input == request.input
    assert fitted.max_output_tokens == 1024
    engine.token_counter = lambda _: 6000 - margin - 1023
    with pytest.raises(RunLimitError, match="minimum reply"):
        await engine.step()
    assert engine.calls_used == 0


@pytest.mark.asyncio
async def test_reduced_budget_keeps_hosted_search_fee_and_team_limit(tmp_path):
    class Quoted(FakeProvider):
        def swarm_budget(self):
            return Decimal("0.2512")

        def reservation(self, request):
            assert request.web_search
            return Decimal("0.10") + Decimal(request.max_output_tokens) / 10000, Decimal("0.10")

    provider = Quoted([reply("ok", text="Done")])
    engine = setup(tmp_path, provider, limits=Limits(max_calls=1))
    engine.web_search = True
    await engine.step()
    request = provider.requests[0]
    assert request.max_output_tokens == 1512
    assert "limited to 1512 tokens" in str(request.input)
    assert "calls left 1" in str(request.input) and "USD 0.251200" in str(request.input)
    assert engine.limits.output_tokens == 4096


@pytest.mark.asyncio
@pytest.mark.parametrize("with_tool", [False, True])
async def test_response_waits_for_new_decision_after_user_correction(
    tmp_path: Path, with_tool: bool
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    old_reply = reply(
        "old", [ToolCall("effect", "mutate", {})] if with_tool else [], text="Old answer."
    )

    class HeldProvider(FakeProvider):
        async def complete(self, request: ModelRequest) -> ModelReply:
            self.requests.append(request)
            if len(self.requests) == 1:
                started.set()
                await release.wait()
            return self.replies.pop(0)

    provider = HeldProvider([old_reply, reply("new", text="Current answer.")])
    tools = FakeTools()
    engine = setup(tmp_path, provider, tools)
    pending = asyncio.create_task(engine.step())
    await started.wait()
    engine.steer("Stop file edits. Use the corrected task.")
    release.set()
    await pending

    assert tools.calls == 0
    assert not engine.done
    assert engine.result is None
    assert engine.ledger.summary()["calls"] == 1
    saved = next(event for event in engine.store.events() if event["kind"] == "model_reply")
    assert saved["payload"]["text"] == "Old answer."
    assert saved["payload"]["response_id"] == "old"
    assert engine.store.events()[-1]["kind"] == "model_reply_superseded"

    await engine.step()

    assert engine.done
    assert engine.result == "Current answer."
    assert "Stop file edits" in json.dumps(provider.requests[1].input)
    assert engine.ledger.summary()["calls"] == 2


@pytest.mark.asyncio
async def test_correction_during_first_tool_rejects_remaining_response_actions(
    tmp_path: Path,
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    class HeldTools(FakeTools):
        async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> str:
            self.calls += 1
            started.set()
            await release.wait()
            return "First action completed."

    tools = HeldTools()
    provider = FakeProvider(
        [
            reply("r1", [ToolCall("first", "mutate", {}), ToolCall("second", "mutate", {})]),
            reply("r2", text="Correction followed."),
        ]
    )
    engine = setup(tmp_path, provider, tools)
    pending = asyncio.create_task(engine.step())
    await started.wait()
    engine.steer("Do not perform the second action.")
    release.set()
    await pending
    await engine.step()

    assert tools.calls == 1
    events = engine.store.events()
    assert any(event["kind"] == "tool_action_completed" for event in events)
    rejected = next(event for event in events if event["kind"] == "tool_action_rejected")
    assert rejected["payload"]["call_id"] == "second"
    assert "Do not perform the second action" in json.dumps(provider.requests[1].input)
    assert engine.result == "Correction followed."


@pytest.mark.asyncio
async def test_valid_reducing_edit_fits_with_its_actual_receipt(tmp_path: Path) -> None:
    edit = ToolCall(
        "edit",
        "edit_context",
        {
            "content": "c" * 3000,
            "old_text": None,
            "new_text": None,
            "replace_all": False,
            "expected_revision": 0,
        },
    )
    provider = FakeProvider([reply("r1", [edit]), reply("r2", text="Done.")])
    engine = setup(tmp_path, provider, limits=Limits(context_tokens=5000, output_tokens=256))
    engine.context.working = "x" * 10500
    assert engine.request_token_estimate() <= 5000

    await engine.step()

    assert engine.context.working == "c" * 3000
    assert engine.context.revision == 1
    assert engine.invalid_edits == 0
    assert "Edit accepted" in engine.tail[-1]["output"]
    assert engine.request_token_estimate() <= 5000
    await engine.step()
    assert engine.result == "Done."


@pytest.mark.asyncio
async def test_oversized_edit_keeps_the_last_valid_context(tmp_path: Path) -> None:
    edit = ToolCall(
        "edit",
        "edit_context",
        {
            "content": "x" * 20000,
            "old_text": None,
            "new_text": None,
            "replace_all": False,
            "expected_revision": 0,
        },
    )
    engine = setup(
        tmp_path,
        FakeProvider([reply("r1", [edit])]),
        limits=Limits(context_tokens=5000, output_tokens=256),
    )
    engine.context.working = "Keep the valid context."

    await engine.step()

    assert engine.context.working == "Keep the valid context."
    assert engine.context.revision == 0
    assert engine.invalid_edits == 1
    reference = engine.tail[-1]["output"].splitlines()[0].removeprefix("Saved complete result: ")
    assert "full next request" in engine.store.read_artifact(reference)


@pytest.mark.asyncio
@pytest.mark.parametrize("usage_saved", [False, True])
async def test_resume_reconciles_interrupted_request_cost(
    tmp_path: Path, usage_saved: bool
) -> None:
    provider = FakeProvider([])
    engine = setup(tmp_path, provider)
    checkpoint = await engine.checkpoint()
    engine.store.append("model_request", {"request_id": "run-1:1", "model": "gpt-6-luna"})
    if usage_saved:
        engine.ledger.record("run-1", "agent-1", reply("saved"), "run-1:1")

    resumed = Engine.resume(
        "run-1",
        "agent-1",
        "Keep this task protected.",
        provider,
        engine.store,
        engine.ledger,
        None,
        checkpoint=checkpoint,
    )

    assert resumed.done
    assert await resumed.step() is None
    assert provider.requests == []
    summary = engine.ledger.summary()
    assert summary["calls"] == 1
    assert summary["unpriced_calls"] == (0 if usage_saved else 1)
    assert (summary["complete_cost_usd"] is not None) == usage_saved
    # Repeated startup must not add another expense entry.
    engine.ledger.recover_requests(engine.store, "run-1", "agent-1")
    assert engine.ledger.summary()["calls"] == 1


def test_fitting_one_result_uses_the_action_index(tmp_path: Path, monkeypatch: Any) -> None:
    engine = setup(
        tmp_path, FakeProvider([]), limits=Limits(context_tokens=16000, output_tokens=256)
    )
    for number in range(300):
        engine.store.append(
            "tool_action_completed",
            {
                "call_id": str(number),
                "name": "mutate",
                "artifact": "artifact:" + "a" * 64,
            },
        )
    engine.tail = [
        {"type": "function_call", "call_id": "read", "name": "read_artifact", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "read", "output": ""},
    ]
    original_events = engine.store.events
    reads = 0

    def counted_events(start: int = 0) -> list[dict[str, Any]]:
        nonlocal reads
        reads += 1
        return original_events(start)

    monkeypatch.setattr(engine.store, "events", counted_events)

    result = engine._fit_observation("read", "z" * 48000)

    assert reads == 0
    assert len(result) < 12000
    reference = result.splitlines()[0].removeprefix("Saved complete result: ")
    assert engine.store.read_artifact(reference, limit=None) == "z" * 48000


@pytest.mark.asyncio
async def test_correction_when_prior_exchange_folds_prevents_stale_completion(
    tmp_path: Path,
) -> None:
    provider = FakeProvider(
        [
            reply("first", [ToolCall("read", "read_context", {})]),
            reply("stale", text="Old final answer."),
            reply("current", text="Corrected final answer."),
        ]
    )
    engine = setup(tmp_path, provider)
    await engine.step()

    def correct_after_fold(kind: str, payload: dict[str, Any]) -> None:
        if kind == "context_exchange_folded":
            engine.steer("Check the revised acceptance rule before finishing.")

    engine.on_event = correct_after_fold
    await engine.step()

    assert not engine.done
    assert engine.result is None
    assert engine.ledger.summary()["calls"] == 2
    assert engine.store.events()[-1]["kind"] == "model_reply_superseded"
    assert any(
        event["kind"] == "model_reply" and event["payload"]["text"] == "Old final answer."
        for event in engine.store.events()
    )
    await engine.step()
    assert "revised acceptance rule" in json.dumps(provider.requests[-1].input)
    assert engine.done
    assert engine.result == "Corrected final answer."


async def test_completion_validator_defers_and_recovers_across_checkpoint(tmp_path):
    provider = FakeProvider([
        reply("tool", [ToolCall("read", "read_context", {})]),
        reply("pending", text="early"),
        reply("invalid", text="draft"),
        reply("still-invalid", text="another draft"),
        reply("valid", text="accepted"),
    ])
    answers = []

    def validate(answer):
        answers.append(answer)
        return None if answer == "accepted" else "Include the source."

    kwargs = dict(
        run_id="review", agent_id="reviewer", task="Review the source.", provider=provider,
        store=RunStore(tmp_path / "run"), ledger=ExpenseLedger(tmp_path / "expenses.jsonl"),
    )
    guard_results = iter(["Waiting for evidence.", None, None, None])

    def guard():
        return next(guard_results)

    engine = Engine(**kwargs, completion_guard=guard, completion_validator=validate)
    for _ in range(3):
        await engine.step()
    assert answers == ["draft"]
    assert not engine.done and engine.result is None
    assert "Include the source." in engine.context.working
    await engine.checkpoint()
    with pytest.raises(ValueError, match="Supply the completion validator"):
        Engine.resume(**kwargs)
    restored = Engine.resume(**kwargs, completion_guard=guard, completion_validator=validate)
    assert await restored.run() == "accepted"
    assert answers == ["draft", "another draft", "accepted"]
    assert restored.calls_used == 5
    kinds = [event["kind"] for event in restored.store.events()]
    assert kinds.count("completion_deferred") == 3
    assert kinds.count("run_completed") == 1


async def test_completion_validator_cannot_exceed_call_limit(tmp_path):
    provider = FakeProvider([reply("bad", text="draft")])
    engine = setup(tmp_path, provider, limits=Limits(max_calls=1))
    engine.completion_validator = lambda _: "Include the source."
    with pytest.raises(RunLimitError, match="call limit"):
        await engine.run()
    assert engine.result is None
    assert len(provider.requests) == 1
    assert "run_completed" not in [event["kind"] for event in engine.store.events()]


async def test_failed_completion_validator_stops_run(tmp_path):
    def broken_validator(answer):
        raise RuntimeError("Host failure")

    engine = setup(tmp_path, FakeProvider([reply("answer", text="draft")]))
    engine.completion_validator = broken_validator
    with pytest.raises(RunStoppedError, match="Completion validator failed"):
        await engine.run()
    assert engine.done and engine.result is None
    kinds = [event["kind"] for event in engine.store.events()]
    assert "run_stopped" in kinds and "run_completed" not in kinds


async def test_hosted_search_grant_and_evidence_survive_a_checkpoint(tmp_path):
    from dataclasses import replace

    class SearchProvider(FakeProvider):
        backend = "openai"
        supports_web_search = True

    citation = {"url": "https://example.org/", "title": "Example"}
    evidence = [{"action": "search", "citations": [citation]}]
    provider = SearchProvider([
        reply("prepare", [ToolCall("ask", "request_web_search", {"query": "example"})]),
        replace(reply("search", text="Example"), web_search=evidence),
    ])
    args = dict(
        run_id="research", agent_id="reader", task="Find a source.", provider=provider,
        model="gpt-6.2-sol", store=RunStore(tmp_path / "run"),
        ledger=ExpenseLedger(tmp_path / "expenses.jsonl"),
    )
    engine = Engine(**args, web_search=True)
    await engine.step()
    await engine.checkpoint()
    assert not Engine.resume(**args, web_search=False)._model_request().web_search
    resumed = Engine.resume(**args)
    assert await resumed.run() == "Example"
    assert [r.web_search for r in provider.requests] == [False, True]
    replies = [e["payload"] for e in engine.store.events() if e["kind"] == "model_reply"]
    assert [r["web_search"] for r in replies] == [[], evidence]


@pytest.mark.parametrize("route", ["openai", "openrouter"])
async def test_single_call_search_is_direct_and_still_budgeted(tmp_path, route):
    class SearchProvider(FakeProvider):
        backend = route
        supports_web_search = True

    provider = SearchProvider([reply("search", text="Found.")])
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    for name, limit in [("low", "0.10"), ("enough", "1.50")]:
        engine = Engine(
            name, "reader", "Find a source.", provider, RunStore(tmp_path / name), ledger,
            model="openai/gpt-6.2-sol", web_search=True, token_counter=lambda _: 1000,
            limits=Limits(max_calls=1, output_tokens=256, max_cost_usd=Decimal(limit)),
        )
        if name == "low":
            with pytest.raises(RunLimitError, match="possible web search"):
                await engine.run()
            assert not provider.requests
        else:
            assert await engine.run() == "Found."
    (request,) = provider.requests
    assert request.web_search
    assert all(t["name"] != "request_web_search" for t in request.tools)


@pytest.mark.parametrize("route", ["openai", "openrouter"])
async def test_search_is_enabled_for_one_requested_turn_only(tmp_path, route):
    class SearchProvider(FakeProvider):
        backend = route
        supports_web_search = True

    provider = SearchProvider([
        reply("ask", [ToolCall("query", "request_web_search", {"query": "example"})]),
        reply("search", [ToolCall("read", "read_context", {})]),
        reply("finish", text="Done."),
    ])
    engine = Engine(
        "run", "reader", "Find a source.", provider, RunStore(tmp_path / "run"),
        ExpenseLedger(tmp_path / "expenses"), model="openai/gpt-6.2-sol", web_search=True,
    )
    assert await engine.run() == "Done."
    assert [r.web_search for r in provider.requests] == [False, True, False]
    assert [
        any(tool["name"] == "request_web_search" for tool in r.tools) for r in provider.requests
    ] == [True, False, True]


async def test_unsupported_hosted_search_stops_before_dispatch(tmp_path):
    provider = FakeProvider([])
    engine = Engine(
        "research", "reader", "Find a source.", provider, RunStore(tmp_path / "run"),
        ExpenseLedger(tmp_path / "expenses.jsonl"), web_search=True,
    )
    with pytest.raises(RunLimitError, match="supported provider route"):
        await engine.run()
    assert not provider.requests
    assert not engine.ledger.records()


@pytest.mark.parametrize("first", ["step", "run"])
async def test_only_one_turn_can_run_at_a_time(tmp_path, first):
    started, release = asyncio.Event(), asyncio.Event()

    class Provider:
        async def complete(self, request):
            started.set()
            await release.wait()
            return reply("unique", text="done")

    engine = setup(tmp_path, Provider())
    task = asyncio.create_task(getattr(engine, first)())
    await asyncio.wait_for(started.wait(), 2)
    try:
        for operation in (engine.step, engine.run):
            with pytest.raises(RuntimeError, match="already running"):
                await asyncio.wait_for(operation(), 1)
    finally:
        release.set()
        await task
    assert engine.calls_used == 1
    assert [e["kind"] for e in engine.store.events()].count("run_completed") == 1
    assert await engine.step() is None


@pytest.mark.parametrize("replacement", [
    ToolCall("id", "mutate", {"key": "b"}),
    ToolCall("id", "read_context", {}),
])
async def test_call_id_cannot_supply_evidence_for_a_different_action(tmp_path, replacement):
    provider = FakeProvider([
        reply("first", [ToolCall("id", "mutate", {"key": "a"})]),
        reply("second", [replacement]),
    ])
    tools = FakeTools()
    engine = setup(tmp_path, provider, tools)
    await engine.step()
    await engine.checkpoint()
    restored = Engine.resume(
        engine.run_id, engine.agent_id, engine.context.task, provider,
        RunStore(engine.store.root), engine.ledger, tools,
    )
    await restored.step()
    assert restored.done and "different action" in restored.stop_reason
    assert tools.calls == 1


async def test_resume_preserves_exhausted_limits_and_accepts_lower_caps(tmp_path):
    limits = Limits(13000, 500, 1, 90, Decimal("0.15"), 2)
    provider = FakeProvider([reply("first", [ToolCall("id", "read_context", {})])])
    engine = setup(tmp_path, provider, limits=limits)
    await engine.step()
    await engine.checkpoint()
    args = (
        engine.run_id, engine.agent_id, engine.context.task, provider, engine.store, engine.ledger
    )
    restored = Engine.resume(*args)
    assert restored.limits == limits
    restricted = Engine.resume(*args, limits=Limits(max_cost_usd=Decimal("0.05")))
    assert restricted.limits.max_cost_usd == Decimal("0.05")
    assert restricted.limits.max_calls == 1
    with pytest.raises(RunLimitError, match="call limit"):
        await restored.step()
    assert len(provider.requests) == 1


@pytest.mark.parametrize("boundary", ["serialization", "artifact", "receipt"])
async def test_action_result_persistence_failure_stops_without_replaying(
    tmp_path: Path, monkeypatch: Any, boundary: str
) -> None:
    class BrokenResult:
        def __str__(self) -> str:
            raise RuntimeError("cannot serialize result")

    calls = [ToolCall("first", "mutate", {}), ToolCall("second", "mutate", {})]
    provider = FakeProvider([reply("r1", calls), reply("r2", text="Must not complete.")])
    tools = FakeTools(BrokenResult() if boundary == "serialization" else "changed")
    engine = setup(tmp_path, provider, tools)
    checkpoint = await engine.checkpoint()
    with monkeypatch.context() as patch:
        if boundary == "artifact":
            def fail_artifact(text: str) -> str:
                raise OSError("cannot save artifact")

            patch.setattr(engine.store, "save_artifact", fail_artifact)
        if boundary == "receipt":
            append = engine.store.append

            def fail_receipt(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
                if kind == "tool_action_completed":
                    raise OSError("cannot save receipt")
                return append(kind, payload)

            patch.setattr(engine.store, "append", fail_receipt)

        with pytest.raises(RunStoppedError, match="result"):
            await engine.step()

    assert engine.done and engine.result is None
    assert "0" * 64 not in json.dumps(engine.tail)
    assert await engine.step() is None
    resumed = Engine.resume(
        engine.run_id, engine.agent_id, engine.context.task,
        provider, engine.store, engine.ledger, tools, checkpoint=checkpoint,
    )
    assert resumed.done
    assert await resumed.step() is None
    assert len(provider.requests) == tools.calls == 1


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_steering_on_action_start_rejects_dispatch(
    tmp_path: Path, asynchronous: bool
) -> None:
    provider = FakeProvider([reply("r1", [ToolCall("write", "mutate", {})])])
    tools = FakeTools()
    engine = setup(tmp_path, provider, tools)

    def steer_on_start(kind: str, payload: dict[str, Any]) -> None:
        if kind == "tool_action_started":
            engine.steer("Do not write.")

    async def async_steer_on_start(kind: str, payload: dict[str, Any]) -> None:
        if kind == "tool_action_started":
            await asyncio.sleep(0)
            steer_on_start(kind, payload)

    engine.on_event = async_steer_on_start if asynchronous else steer_on_start
    await engine.step()

    assert tools.calls == 0
    assert not engine.done
    assert engine.store.action_records()[0]["outcome"] == "tool_action_rejected"


async def test_unfinished_checkpoint_requires_its_completion_guard(tmp_path: Path) -> None:
    provider = FakeProvider([reply("r1", text="Done.")])
    engine = setup(tmp_path, provider)
    engine.completion_guard = lambda: None
    checkpoint = await engine.checkpoint()
    args = (engine.run_id, engine.agent_id, engine.context.task, provider,
            engine.store, engine.ledger)

    with pytest.raises(ValueError, match="completion guard"):
        Engine.resume(*args, checkpoint=checkpoint)

    restored = Engine.resume(*args, checkpoint=checkpoint, completion_guard=lambda: None)
    assert await restored.run() == "Done."
    assert Engine.resume(*args).result == "Done."


async def test_time_limit_stops_an_in_flight_provider_request(tmp_path: Path) -> None:
    engine = setup(tmp_path, WaitingProvider(), limits=Limits(max_seconds=0.05))

    with pytest.raises(RunLimitError, match="time limit"):
        await asyncio.wait_for(engine.run(), timeout=1)

    assert engine.done and engine.result is None
    assert engine.ledger.summary(run_id=engine.run_id)["unpriced_calls"] == 1
    assert any(event["kind"] == "provider_attempt_unknown" for event in engine.store.events())


async def test_time_limit_stops_an_in_flight_tool_and_preserves_usage(tmp_path: Path) -> None:
    tools = WaitingTools()
    calls = [ToolCall("first", "mutate", {}), ToolCall("second", "mutate", {})]
    engine = setup(
        tmp_path,
        FakeProvider([reply("r1", calls)]),
        tools,
        Limits(max_seconds=0.1),
    )

    with pytest.raises(RunLimitError, match="time limit"):
        await asyncio.wait_for(engine.run(), timeout=1)

    assert engine.done and engine.result is None
    assert tools.started.is_set() and tools.calls == 1
    assert engine.ledger.summary(run_id=engine.run_id)["unpriced_calls"] == 0
    assert [record["outcome"] for record in engine.store.action_records()] == [
        "tool_action_unknown"
    ]
    assert "0" * 64 not in json.dumps(engine.tail)


@pytest.mark.parametrize(
    "boundary", ["model_reply", "tool_action_started", "tool_action_completed"]
)
async def test_time_limit_rejects_late_actions_with_known_usage_and_receipts(
    tmp_path: Path, monkeypatch: Any, boundary: str
) -> None:
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr("metacognitron.core.engine.time", SimpleNamespace(
        monotonic=lambda: clock.now
    ))
    tools = FakeTools()
    calls = [ToolCall("first", "mutate", {}), ToolCall("second", "mutate", {})]
    engine = setup(tmp_path, FakeProvider([reply("r1", calls)]), tools, Limits(max_seconds=1))

    def advance_on_event(kind: str, payload: dict[str, Any]) -> None:
        if kind == boundary:
            clock.now = 3

    engine.on_event = advance_on_event

    with pytest.raises(RunLimitError, match="time limit"):
        await engine.step()

    assert tools.calls == (1 if boundary == "tool_action_completed" else 0)
    assert engine.ledger.summary(run_id=engine.run_id)["unpriced_calls"] == 0
    expected = {
        "model_reply": [],
        "tool_action_started": ["tool_action_rejected"],
        "tool_action_completed": ["tool_action_completed"],
    }
    assert [record["outcome"] for record in engine.store.action_records()] == expected[boundary]
    assert "0" * 64 not in json.dumps(engine.tail)


async def test_time_limit_checks_again_after_completion_callbacks(
    tmp_path: Path, monkeypatch: Any
) -> None:
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr("metacognitron.core.engine.time", SimpleNamespace(
        monotonic=lambda: clock.now
    ))
    engine = setup(
        tmp_path, FakeProvider([reply("r1", text="Late.")]), limits=Limits(max_seconds=1)
    )

    def validator(text: str) -> None:
        clock.now = 3

    engine.completion_validator = validator

    with pytest.raises(RunLimitError, match="time limit"):
        await engine.step()

    assert engine.done and engine.result is None
    assert engine.ledger.summary(run_id=engine.run_id)["unpriced_calls"] == 0
    assert not any(event["kind"] == "run_completed" for event in engine.store.events())


async def test_active_time_survives_restart_and_excludes_idle_time(
    tmp_path: Path, monkeypatch: Any
) -> None:
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr("metacognitron.core.engine.time", SimpleNamespace(
        monotonic=lambda: clock.now
    ))
    provider = FakeProvider([reply("r1", text="First."), reply("r2", text="Followup.")])
    engine = setup(tmp_path, provider, limits=Limits(max_seconds=1))

    def advance_on_reply(kind: str, payload: dict[str, Any]) -> None:
        if kind == "model_reply":
            clock.now += 0.6
        elif kind == "run_completed":
            clock.now += 10

    engine.on_event = advance_on_reply
    clock.now = 20
    assert await engine.run() == "First."
    clock.now = 40
    checkpoint = await engine.checkpoint()
    assert engine.store.load_checkpoint(checkpoint)["elapsed_seconds"] == pytest.approx(0.6)
    clock.now = 60
    restored = Engine.resume(
        engine.run_id, engine.agent_id, engine.context.task,
        provider, engine.store, engine.ledger, on_event=advance_on_reply, checkpoint=checkpoint,
    )
    restored.done, restored.result = False, None

    with pytest.raises(RunLimitError, match="time limit"):
        await restored.run()

    assert restored.result is None
    assert restored.calls_used == 2


async def test_active_time_excludes_explicit_pause_inside_a_tool(tmp_path: Path) -> None:
    signal = asyncio.Event()
    waiting = asyncio.Event()

    class PausedTool(FakeTools):
        async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> Any:
            waiting.set()
            await engine.wait_while_paused(signal)
            return await super().execute(name, arguments, call_id)

    provider = FakeProvider([
        reply("r1", [ToolCall("write", "mutate", {})]),
        reply("r2", text="Done."),
    ])
    tools = PausedTool()
    engine = setup(tmp_path, provider, tools, Limits(max_seconds=0.1))
    task = asyncio.create_task(engine.run())
    await asyncio.wait_for(waiting.wait(), timeout=1)
    await asyncio.sleep(0.15)
    signal.set()

    assert await asyncio.wait_for(task, timeout=1) == "Done."
    assert tools.calls == 1


async def test_resume_keeps_the_known_receipt_when_action_returns_at_the_deadline(
    tmp_path: Path, monkeypatch: Any
) -> None:
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr("metacognitron.core.engine.time", SimpleNamespace(
        monotonic=lambda: clock.now
    ))
    tools = FakeTools()
    provider = FakeProvider([reply("r1", [ToolCall("write", "mutate", {})])])
    engine = setup(tmp_path, provider, tools, Limits(max_seconds=1))
    checkpoint = None

    def on_event(kind: str, payload: dict[str, Any]) -> None:
        nonlocal checkpoint
        if kind == "tool_action_started":
            checkpoint, _ = engine.save_checkpoint()
        elif kind == "tool_action_completed":
            clock.now = 3

    engine.on_event = on_event

    with pytest.raises(RunLimitError, match="time limit"):
        await engine.step()

    assert checkpoint is not None
    resumed = Engine.resume(
        engine.run_id, engine.agent_id, engine.context.task,
        provider, engine.store, engine.ledger, tools, checkpoint=checkpoint,
    )
    assert resumed.done and await resumed.step() is None
    assert [record["outcome"] for record in engine.store.action_records()] == [
        "tool_action_completed"
    ]


async def test_time_limit_blocks_provider_dispatch_without_an_unknown_expense(
    tmp_path: Path, monkeypatch: Any
) -> None:
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr("metacognitron.core.engine.time", SimpleNamespace(
        monotonic=lambda: clock.now
    ))
    provider = FakeProvider([reply("r1", text="Must not be requested.")])
    engine = setup(tmp_path, provider, limits=Limits(max_seconds=1))

    def on_event(kind: str, payload: dict[str, Any]) -> None:
        if kind == "model_request":
            clock.now = 3

    engine.on_event = on_event
    with pytest.raises(RunLimitError, match="time limit"):
        await engine.run()

    assert engine.done and engine.result is None
    assert provider.requests == []
    engine.ledger.recover_requests(engine.store, engine.run_id, engine.agent_id)
    assert engine.ledger.records() == []


async def test_reply_receipt_failure_stops_without_repeating_provider_request(
    tmp_path: Path, monkeypatch: Any
) -> None:
    provider = FakeProvider([reply("r1", text="Done."), reply("r2", text="Must not be requested.")])
    engine = setup(tmp_path, provider)
    checkpoint = await engine.checkpoint()
    append = engine.store.append

    def fail_receipt(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        if kind == "model_reply":
            raise OSError("cannot save reply")
        return append(kind, payload)

    monkeypatch.setattr(engine.store, "append", fail_receipt)
    with pytest.raises(RunStoppedError, match="provider reply"):
        await engine.step()

    assert engine.done and engine.result is None
    assert await engine.step() is None
    resumed = Engine.resume(
        engine.run_id, engine.agent_id, engine.context.task,
        provider, engine.store, engine.ledger, checkpoint=checkpoint,
    )
    assert resumed.done and await resumed.step() is None
    assert len(provider.requests) == 1
    assert engine.ledger.summary(run_id=engine.run_id)["unpriced_calls"] == 0


async def test_read_artifact_delivers_text_when_only_reduced_reply_fits(tmp_path):
    provider = FakeProvider([])
    engine = setup(tmp_path, provider, limits=Limits(context_tokens=6000, output_tokens=4096))
    engine.context.working = "w" * 6500
    text = "The corrected balance is 27. " * 140
    ref = engine.store.save_artifact(text)
    provider.replies = [
        reply("first", [ToolCall("lookup", "read_artifact", {
            "reference": ref, "offset": 0, "limit": len(text)
        })]),
        reply("last", text="Delivered"),
    ]
    assert await engine.run() == "Delivered"
    request = provider.requests[1]
    assert "The corrected balance is 27." in request.input[-1]["output"]
    assert 1024 <= request.max_output_tokens < 4096
    assert engine.request_token_estimate(request) <= 6000
    assert engine.store.read_artifact(ref, limit=None) == text


async def test_repeated_reads_warn_once_without_blocking_or_changing_task(tmp_path):
    provider = FakeProvider([])
    engine = setup(tmp_path, provider)
    ref = engine.store.save_artifact("The corrected balance is 27.")
    provider.replies = [
        reply(str(i), [ToolCall(str(i), "read_artifact", {
            "reference": ref, "offset": 0, "limit": 200
        })]) for i in range(6)
    ] + [reply("last", text="Delivered")]
    assert await engine.run() == "Delivered"
    assert len(provider.requests) == 7
    assert [i for i, req in enumerate(provider.requests)
            if "Repeated inspection" in str(req.input)] == [3]
    assert engine.context.task == "Keep this task protected."
    assert "Repeated inspection" not in engine.context.working
    assert sum(e["kind"] == "loop_warning" for e in engine.store.events()) == 1


def near_limit(tmp_path, provider, tools=None):
    engine = setup(tmp_path, provider, tools, Limits(context_tokens=5000, output_tokens=1024))
    engine.steer("Keep blue.")
    # Size the working notes so only removing tool schemas can free enough space.
    remaining = engine.limits.context_tokens - engine.request_token_estimate()
    engine.context.working = "e" * ((remaining + 40) * 4)
    return engine


async def test_recovery_keeps_all_input_and_restores_tools_after_edit(tmp_path):
    edit = ToolCall("edit", "edit_context", {"content": "chosen by model", "expected_revision": 1})
    provider = FakeProvider([reply("edit", [edit]), reply("done", text="Complete.")])
    engine = near_limit(tmp_path, provider)
    original = engine._model_request()
    assert engine.request_token_estimate(original) > 5000
    await engine.step()
    recovery = provider.requests[0]
    assert [tool["name"] for tool in recovery.tools] == ["edit_context"]
    assert recovery.input[:len(original.input)] == original.input
    assert engine.request_token_estimate(recovery) <= 5000
    assert engine.context.working == "chosen by model"
    assert engine.context.constraints == ["Keep blue."]
    await engine.step()
    assert provider.requests[1].tools == original.tools
    assert engine.result == "Complete."
    assert engine.ledger.summary()["calls"] == engine.calls_used == 2
    assert sum(e["kind"] == "context_recovery" for e in engine.store.events()) == 1


async def test_recovery_after_tool_survives_restart_without_repeating_action(tmp_path):
    tools = FakeTools("immutable result")
    change = ToolCall("change", "mutate", {"data": "x" * 500})
    edit = ToolCall("edit", "edit_context", {"content": "kept", "expected_revision": 1})
    provider = FakeProvider([reply("first", [change]), reply("second", [edit])])
    engine = near_limit(tmp_path, provider, tools)
    engine.context.working = engine.context.working[:-1000]
    await engine.step()
    assert not engine.done and engine.request_token_estimate() > 5000
    engine.save_checkpoint()
    restored = Engine.resume(
        engine.run_id, engine.agent_id, engine.context.task, provider, engine.store,
        engine.ledger, tools=tools, token_counter=engine.token_counter,
    )
    await restored.step()
    req = provider.requests[-1]
    assert [tool["name"] for tool in req.tools] == ["edit_context"]
    assert req.input[-2:] == engine.tail
    ref = restored.store.action_records()[0]["artifact"]
    assert restored.store.read_artifact(ref) == "immutable result"
    assert ref in str(req.input) and tools.calls == 1
    assert restored.context.working == "kept" and restored.calls_used == 2


@pytest.mark.parametrize("mode", ["wrong_tool", "stale", "batch", "too_large"])
async def test_recovery_rejects_unsafe_or_ineffective_calls(tmp_path, mode):
    tools = FakeTools()
    edit = ToolCall("edit", "edit_context", {
        "expected_revision": 0 if mode == "stale" else 1,
        "content": "z" * 22000 if mode == "too_large" else "short",
    })
    write = ToolCall("write", "mutate", {})
    calls = {"batch": [edit, write], "wrong_tool": [write]}.get(mode, [edit])
    provider = FakeProvider([reply("first", calls)])
    engine = near_limit(tmp_path, provider, tools)
    before = engine.context.snapshot()
    await engine.step()
    assert engine.done and engine.stop_reason
    assert engine.context.snapshot() == before
    assert tools.calls == 0 and engine.calls_used == 1
    assert await engine.step() is None


async def test_recovery_respects_cost_limit_and_final_validation(tmp_path):
    provider = FakeProvider([reply("first", text="Answer")])
    engine = near_limit(tmp_path, provider)
    engine.completion_validator = lambda text: "Need more evidence"
    await engine.step()
    assert not engine.done and not engine.result
    assert any(e["kind"] == "completion_deferred" for e in engine.store.events())
    engine.limits = Limits(context_tokens=5000, output_tokens=1024, max_cost_usd=Decimal("0.00001"))
    with pytest.raises(RunLimitError, match="cost limit"):
        await engine.step()
    assert len(provider.requests) == 1


@pytest.mark.parametrize("cause", ["no_editor", "cost", "calls", "protected"])
async def test_recovery_does_not_bypass_limits_or_introduce_tools(tmp_path, cause):
    provider = FakeProvider([])
    engine = near_limit(tmp_path, provider)
    if cause == "no_editor":
        engine._tool_definitions = [
            item for item in engine._tool_definitions if item["name"] != "edit_context"
        ]
        engine.context.working += "x" * 800
    elif cause == "cost":
        engine.limits = Limits(
            context_tokens=5000, output_tokens=1024, max_cost_usd=Decimal("0.00001")
        )
    elif cause == "calls":
        engine.calls_used = engine.limits.max_calls
    else:
        engine.steer("Protected" * 2000)
    before = engine.context.snapshot()
    with pytest.raises(RunLimitError):
        await engine.step()
    assert engine.context.snapshot() == before
    assert engine.done and not provider.requests
    assert engine.ledger.summary()["calls"] == 0


async def test_recovery_can_finish_instead_of_editing(tmp_path):
    provider = FakeProvider([reply("finished", text="Already verified.")])
    engine = near_limit(tmp_path, provider)
    before = engine.context.snapshot()
    assert await engine.run() == "Already verified."
    assert engine.context.snapshot() == before and engine.calls_used == 1
