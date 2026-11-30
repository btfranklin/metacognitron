from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from metacognitron.core.benchmark import (
    FACT_OFFSET,
    LIMITS,
    ROUTES,
    THRESHOLDS,
    TRIALS,
    BenchmarkTools,
    evidence_batch,
    read_routing_table,
    score_benchmark,
)
from metacognitron.core.evaluation import EvaluationTask, TaskObservation
from metacognitron.core.provider import ToolRejectedError


def test_fixture_requires_saved_result_retrieval() -> None:
    for index, (region, route) in enumerate(ROUTES.items(), 1):
        body = evidence_batch(index)
        assert str(route["sku"]) not in body[:12000]
        assert json.loads(body[FACT_OFFSET:]) == {"region": region, **route}
        assert len(body) < FACT_OFFSET + 2000
    for invalid in (0, 4, True, "1", None):
        with pytest.raises(ToolRejectedError):
            evidence_batch(invalid)


@pytest.mark.parametrize(
    "source",
    [
        "import os\ndef routing_table():\n    return {}",
        "def routing_table():\n    return dict()",
        "def routing_table(x=print('effect')):\n    return {}",
        "@print('effect')\ndef routing_table():\n    return {}",
        "def other():\n    return {}",
        "def routing_table():\n    print('effect')\n    return {}",
    ],
)
def test_scorer_never_executes_source(source: str) -> None:
    with pytest.raises(ValueError):
        read_routing_table(source)


def observation(workspace: Path, *, omit_retrieval: bool = False) -> TaskObservation:
    events = []
    for index in range(1, 4):
        reference = f"artifact:{index:064x}"
        events.extend(
            [
                {
                    "kind": "tool_action_started",
                    "payload": {
                        "name": "read_batch",
                        "arguments": {"index": index},
                    },
                },
                {
                    "kind": "tool_action_completed",
                    "payload": {
                        "name": "read_batch",
                        "artifact": reference,
                    },
                },
            ]
        )
        if not omit_retrieval:
            events.append(
                {
                    "kind": "model_reply",
                    "payload": {
                        "calls": [
                            {
                                "id": f"read-{index}",
                                "name": "read_artifact",
                                "arguments": {
                                    "reference": reference,
                                    "offset": FACT_OFFSET,
                                    "limit": 2000,
                                },
                            }
                        ]
                    },
                }
            )
            events.append(
                {
                    "kind": "model_request",
                    "payload": {
                        "input": [
                            {
                                "type": "function_call_output",
                                "call_id": f"read-{index}",
                                "output": evidence_batch(index)[FACT_OFFSET:],
                            }
                        ]
                    },
                }
            )
    return TaskObservation(
        evaluation_id="test",
        task=EvaluationTask("routes", "Make the routes."),
        trial=1,
        treatment="model-directed",
        result=" ".join(str(r["sku"]) for r in ROUTES.values()),
        working_context="",
        protected_text="",
        workspace=workspace,
        events=tuple(events),
        artifact_references=(),
    )


async def test_saved_code_and_retrieval_are_required_for_success(tmp_path: Path) -> None:
    tools = BenchmarkTools(tmp_path)
    assert {tool["name"] for tool in tools.definitions()} == {"read_batch", "write_solution"}
    assert await tools.execute("read_batch", {"index": 2}, "batch") == evidence_batch(2)
    assert not score_benchmark(observation(tmp_path)).success
    await tools.execute(
        "write_solution", {"source": f"def routing_table():\n    return {ROUTES!r}\n"}, "write"
    )
    assert read_routing_table((tmp_path / "routing.py").read_text()) == ROUTES
    assert score_benchmark(observation(tmp_path)).success
    assert not score_benchmark(observation(tmp_path, omit_retrieval=True)).success
    (tmp_path / "routing.py").write_text("def routing_table():\n    return {}\n")
    assert not score_benchmark(observation(tmp_path)).success


def test_thresholds_and_total_budget_are_predeclared() -> None:
    assert LIMITS.max_cost_usd * TRIALS * 3 == Decimal("1.80")
    assert LIMITS.max_calls == 20
    assert THRESHOLDS.minimum_mean_score == 1
    assert THRESHOLDS.minimum_success_rate == 1
    assert THRESHOLDS.minimum_exact_retention == 1
    assert THRESHOLDS.maximum_relative_cost_increase == 0


async def test_fixture_and_scorer_work_with_real_engine_records(tmp_path: Path) -> None:
    from hashlib import sha256

    from metacognitron.core.evaluation import run_evaluation
    from metacognitron.core.models import Limits, ModelReply, ModelRequest, ToolCall, Usage

    class Provider:
        def __init__(self) -> None:
            self.calls = [
                call
                for index in range(1, 4)
                for call in (
                    ToolCall(f"batch-{index}", "read_batch", {"index": index}),
                    ToolCall(
                        f"artifact-{index}",
                        "read_artifact",
                        {
                            "reference": "artifact:"
                            + sha256(evidence_batch(index).encode()).hexdigest(),
                            "offset": FACT_OFFSET,
                            "limit": 2000,
                        },
                    ),
                )
            ]
            self.calls.append(
                ToolCall(
                    "write",
                    "write_solution",
                    {
                        "source": f"def routing_table():\n    return {ROUTES!r}\n",
                    },
                )
            )
            self.sequence = 0

        async def complete(self, request: ModelRequest) -> ModelReply:
            self.sequence += 1
            call = self.calls.pop(0) if self.calls else None
            return ModelReply(
                id=str(self.sequence),
                text=" ".join(str(r["sku"]) for r in ROUTES.values()),
                calls=[call] if call else [],
                usage=Usage(200, 100),
                output=[],
                model="gpt-6-luna",
            )

    report = await run_evaluation(
        [EvaluationTask("fixture", "Use the fixture tools.")],
        provider_factory=Provider,
        tools_factory=BenchmarkTools,
        scorer=score_benchmark,
        root=tmp_path,
        model="gpt-6-luna",
        limits=Limits(context_tokens=64000),
        trials=1,
        summary_threshold_tokens=64000,
        thresholds=THRESHOLDS,
    )
    assert all(trial.success for trial in report.trials)


async def test_provider_error_prevents_all_later_spending() -> None:
    from metacognitron.core.benchmark import _stop_after_provider_error
    from metacognitron.core.engine import RunLimitError
    from metacognitron.core.models import ModelReply, ModelRequest
    from metacognitron.core.provider import ProviderError

    created = 0
    closed = 0
    attempted = 0

    class FailedProvider:
        def __init__(self) -> None:
            nonlocal created
            created += 1

        async def complete(self, request: ModelRequest) -> ModelReply:
            nonlocal attempted
            attempted += 1
            raise ProviderError("Unknown outcome.", "attempt")

        async def close(self) -> None:
            nonlocal closed
            closed += 1

    factory = _stop_after_provider_error(FailedProvider)
    request = ModelRequest("", [], [], 1, "gpt-6.1-sol")
    first = factory()
    with pytest.raises(ProviderError):
        await first.complete(request)
    await first.close()  # type: ignore[attr-defined]
    for _ in range(8):
        later = factory()
        with pytest.raises(RunLimitError, match="earlier provider error"):
            await later.complete(request)
        await later.close()  # type: ignore[attr-defined]
    assert (created, attempted, closed) == (1, 1, 1)
