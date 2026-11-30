import json
from pathlib import Path
from typing import Any

import pytest

from metacognitron.core import Engine, ExpenseLedger, ModelReply, ModelRequest, RunStore
from metacognitron.core.models import ToolCall, Usage

FIXED_MODEL = "gpt-6-luna"
AUTO_CODE = "openrouter/auto-code"


class WorkProvider:
    def __init__(self, calls: list[ToolCall] | None = None):
        self.calls = calls or []
        self.requests: list[ModelRequest] = []
        self.route: str | None = None
        self.output: list[dict[str, Any]] = [
            {"type": "reasoning", "encrypted_content": "provider-specific"}
        ]

    async def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        return ModelReply(
            id=f"work-{len(self.requests)}",
            text="Done",
            calls=self.calls,
            usage=Usage(input_tokens=10, output_tokens=2),
            output=self.output if self.calls else [],
            model=FIXED_MODEL,
            raw_usage={"route": self.route} if self.route else None,
        )


class WorkTools:
    def __init__(self, *, fail: bool = False):
        self.calls = 0
        self.fail = fail

    def definitions(self) -> list[dict[str, Any]]:
        return [{"type": "function", "name": "mutate"}]

    async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> str:
        self.calls += 1
        if self.fail:
            raise TimeoutError("Outcome unknown")
        return "External action result"


def engine_args(tmp_path: Path, provider: WorkProvider, tools: WorkTools) -> dict[str, Any]:
    return {
        "run_id": "turns",
        "agent_id": "agent",
        "task": "Complete the work",
        "provider": provider,
        "store": RunStore(tmp_path / "run"),
        "ledger": ExpenseLedger(tmp_path / "ledger.jsonl"),
        "tools": tools,
        "token_counter": lambda text: len(text) // 4,
    }


@pytest.mark.parametrize(
    ("first_model", "next_model", "portable"),
    [
        (FIXED_MODEL, FIXED_MODEL, False),
        (FIXED_MODEL, "openai/gpt-6-astra", True),
        (AUTO_CODE, AUTO_CODE, True),
        (AUTO_CODE, FIXED_MODEL, True),
    ],
)
async def test_model_transcripts_preserve_observations(
    tmp_path: Path, first_model: str, next_model: str, portable: bool
) -> None:
    provider = WorkProvider(
        [
            ToolCall("initial", "read_context", {}),
            ToolCall(
                "edit",
                "edit_context",
                {"content": "New working context", "replace_all": True, "expected_revision": 0},
            ),
            ToolCall("mutate", "mutate", {}),
        ]
    )
    tools = WorkTools()
    engine = Engine(**engine_args(tmp_path, provider, tools), model=first_model)
    engine.add_instructions("Review documentation.")
    engine.context.working = "Original working context"
    await engine.step()
    provider.calls = [ToolCall("mutate", "mutate", {})]
    engine.model = next_model
    engine.steer("Keep the original record.")
    await engine.step()

    assert [request.model for request in provider.requests] == [first_model, next_model]
    assert tools.calls == 1
    request = provider.requests[-1]
    if portable:
        assert all("type" not in item for item in request.input)
        working = "\n".join(item["content"] for item in request.input)
        assert "Original working context" in working
        assert "New working context" in working
        assert "External action result" in working
        assert "provider-specific" not in working
    else:
        assert any(item.get("type") == "reasoning" for item in request.input)
        assert any(
            item.get("type") == "function_call_output"
            and "External action result" in item["output"]
            for item in request.input
        )


@pytest.mark.parametrize("change_route", [False, True])
async def test_only_public_assistant_text_is_folded(tmp_path: Path, change_route: bool) -> None:
    provider = WorkProvider([ToolCall("mutate", "mutate", {})])
    provider.route = "google"
    provider.output = [
        {
            "type": "message",
            "role": "assistant",
            "content": [
                {"type": "output_text", "text": "Public assistant text"},
                {"type": "reasoning", "text": "private-part"},
            ],
            "reasoning_details": [{"data": "private-reasoning"}],
            "extra_content": {"signature": "private-signature"},
        },
        {"type": "reasoning", "encrypted_content": "private-encrypted"},
        {
            "type": "function_call",
            "call_id": "mutate",
            "name": "mutate",
            "arguments": "{}",
            "extra_content": {"signature": "private-tool-signature"},
        },
    ]
    def model_route(model: str) -> str | None:
        return provider.route

    kwargs = engine_args(tmp_path, provider, WorkTools())
    engine = Engine(**kwargs, model_route=model_route)
    await engine.step()
    await engine.checkpoint()
    if change_route:
        provider.route = "openai"
    resumed = Engine.resume(**kwargs, model_route=model_route)
    await resumed.step()

    second_request = json.dumps(provider.requests[-1].input)
    if change_route:
        assert "private-" not in second_request
        assert "Public assistant text" in second_request
    else:
        assert "private-signature" in second_request
    assert "Public assistant text" in resumed.context.working
    assert "private-" not in resumed.context.working

    folded = next(
        event["payload"]["artifact"]
        for event in resumed.store.events()
        if event["kind"] == "context_exchange_folded"
    )
    assert "Public assistant text" in resumed.store.read_artifact(folded)
    assert "private-" not in resumed.store.read_artifact(folded)
    replies = [event for event in resumed.store.events() if event["kind"] == "model_reply"]
    assert "private-signature" in json.dumps(replies[0]["payload"]["output"])
