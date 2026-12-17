import json
from pathlib import Path
from uuid import uuid4

import pytest

from metacognitron.core import Engine, ExpenseLedger, Limits, ModelReply, RunStore, ToolCall, Usage


class Provider:
    def __init__(self, replies):
        self.replies = replies
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        return self.replies.pop(0)


def reply(calls=(), text=""):
    return ModelReply(str(uuid4()), text, list(calls), Usage(100, 20), [], "gpt-6-luna")


class OutputTool:
    def __init__(self, text):
        self.text = text

    def definitions(self):
        return [{"type": "function", "name": "observe", "parameters": {"type": "object"}}]

    async def execute(self, name, arguments, call_id):
        return self.text


def engine(tmp_path: Path, provider, tools=None, limits=None):
    return Engine(
        "run",
        "agent",
        "Keep exact value 91827.",
        provider,
        RunStore(tmp_path / "run"),
        ExpenseLedger(tmp_path / "expenses.jsonl"),
        tools,
        limits or Limits(),
    )


@pytest.mark.asyncio
async def test_action_record_survives_total_context_deletion(tmp_path):
    provider = Provider(
        [
            reply([ToolCall("effect", "observe", {})]),
            reply(
                [
                    ToolCall(
                        "edit",
                        "edit_context",
                        {
                            "content": "",
                            "old_text": None,
                            "new_text": None,
                            "replace_all": False,
                            "expected_revision": 0,
                        },
                    )
                ]
            ),
            reply(text="done"),
        ]
    )
    core = engine(tmp_path, provider, OutputTool("changed file once"))
    await core.step()
    await core.step()
    await core.step()
    request = provider.requests[-1]
    assert core.context.working != "changed file once"
    assert "tool_action_completed" in json.dumps(request.input)
    assert request.input[0] == provider.requests[0].input[0]
    assert "91827" in request.input[0]["content"]
    assert request.input[1] == core.context.messages()[1]
    assert request.input[2]["role"] == "developer"
    assert "effect" in request.input[2]["content"]
    assert "91827" in json.dumps(request.input)


@pytest.mark.asyncio
async def test_large_observation_remains_saved_and_next_request_fits(tmp_path):
    text = "\n".join(f"line {i}: exact={i * 17}" for i in range(5000))
    provider = Provider([reply([ToolCall("read", "observe", {})]), reply(text="done")])
    core = engine(
        tmp_path, provider, OutputTool(text), Limits(context_tokens=7500, output_tokens=256)
    )
    await core.step()
    assert core.request_token_estimate() <= 7500
    completion = next(
        event for event in core.store.events() if event["kind"] == "tool_action_completed"
    )
    reference = completion["payload"]["artifact"]
    assert core.store.read_artifact(reference, 0, len(text)) == text
    assert reference in json.dumps(core.tail)
    await core.step()
    assert core.result == "done"


def test_artifact_references_in_json_and_punctuation_are_valid(tmp_path):
    core = engine(tmp_path, Provider([]))
    reference = core.store.save_artifact("evidence")
    core._validate_artifact_references(json.dumps({"source": reference}))
    core._validate_artifact_references(f"Verified at {reference}.")
    with pytest.raises(ValueError):
        core._validate_artifact_references("artifact:missing")


@pytest.mark.asyncio
async def test_context_reads_do_not_copy_their_contents_back_into_working_state(tmp_path):
    provider = Provider(
        [
            reply([ToolCall("read-1", "read_context", {})]),
            reply([ToolCall("read-2", "read_context", {})]),
            reply(text="done"),
        ]
    )
    core = engine(tmp_path, provider)
    core.context.working = "Exact value 87394. " * 100
    original = core.context.working
    await core.step()
    await core.step()
    await core.step()
    assert core.context.working == original
    assert all("87394" in json.dumps(request.input) for request in provider.requests)


@pytest.mark.asyncio
async def test_resume_keeps_host_rules_and_recovers_a_later_user_correction(tmp_path):
    core = engine(tmp_path, Provider([]))
    core.add_instructions("Keep the exact host rule 73841.")
    checkpoint = await core.checkpoint()
    core.steer("Keep the exact user value 91273.")
    provider = Provider([reply(text="done")])
    resumed = Engine.resume(
        core.run_id,
        core.agent_id,
        core.context.task,
        provider,
        core.store,
        core.ledger,
        core.tools,
        checkpoint=checkpoint,
    )
    await resumed.step()
    assert "73841" in provider.requests[0].instructions
    assert "91273" in json.dumps(provider.requests[0].input)
    assert resumed.context.revision == 1
    assert resumed.result == "done"
    with pytest.raises(ValueError, match="different run or agent"):
        Engine.resume(
            "another-run", core.agent_id, core.context.task, provider, core.store, core.ledger, None
        )


@pytest.mark.asyncio
async def test_large_action_result_is_a_reference_in_the_checkpoint(tmp_path):
    original = "original result " * 20_000
    provider = Provider([reply([ToolCall("effect", "observe", {})])])
    core = engine(tmp_path, provider, OutputTool(original))
    await core.step()
    path = await core.checkpoint()
    saved = json.loads(Path(path).read_text())
    reference = saved["action_results"]["effect"]
    assert reference.startswith("artifact:")
    assert core.store.read_artifact(reference, limit=None) == original
    assert Path(path).stat().st_size < 20_000


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [None, '{"changed":true}'])
async def test_invalid_native_tool_calls_stop_before_the_effect(tmp_path, arguments):
    call = {"type": "function_call", "call_id": "effect", "name": "observe", "arguments": "{}"}
    output = [call, dict(call)] if arguments is None else [{**call, "arguments": arguments}]
    response = ModelReply(
        "invalid", "", [ToolCall("effect", "observe", {})], Usage(100, 20), output, "gpt-6-luna"
    )
    core = engine(tmp_path, Provider([response]), OutputTool("changed file"))
    await core.step()
    assert core.done and "invalid tool calls" in core.stop_reason
    assert not any(event["kind"] == "tool_action_started" for event in core.store.events())
    assert core.ledger.summary()["calls"] == 1


@pytest.mark.asyncio
async def test_malformed_revision_keeps_the_last_valid_context(tmp_path):
    provider = Provider(
        [reply([ToolCall("edit", "edit_context", {"content": "bad", "expected_revision": None})])]
    )
    core = engine(tmp_path, provider)
    core.context.working = "Verified evidence 78392."
    await core.step()
    assert core.context.working == "Verified evidence 78392."
    assert core.context.revision == 0
    assert core.invalid_edits == 1
    assert "expected_revision must be an integer" in core.tail[-1]["output"]
