from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from metacognitron.core.engine import RunLimitError
from metacognitron.core.evaluation import (
    AcceptanceThresholds,
    EvaluationTask,
    ScoreResult,
    TaskObservation,
    _action_metrics,
    run_evaluation,
)
from metacognitron.core.models import Limits, ModelReply, ModelRequest, ToolCall, Usage
from metacognitron.core.provider import ProviderError


class ScriptedProvider:
    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []
        self.main_replies = [
            _reply("first", ToolCall("call-1", "mutate", {"step": 1})),
            _reply("second", ToolCall("call-2", "mutate", {"step": 2})),
            _reply("final", text="Final answer: needle fact."),
        ]
        self.summary_replies = 0

    async def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        if "Summarize only the editable working context" in request.instructions:
            self.summary_replies += 1
            source = request.input[0]["content"]
            references = " ".join(sorted(set(re.findall(r"artifact:[a-f0-9]{64}", source))))
            return _reply(
                f"summary-{self.summary_replies}",
                text=f"Earlier evidence: needle fact. {references}".strip(),
            )
        return self.main_replies.pop(0)


class FinalProvider:
    async def complete(self, request: ModelRequest) -> ModelReply:
        return _reply("final", text="needle fact")


class BudgetBlockedProvider:
    async def complete(self, request: ModelRequest) -> ModelReply:
        raise RunLimitError("request exceeds the configured budget")


class FailingProvider:
    async def complete(self, request: ModelRequest) -> ModelReply:
        raise ProviderError("connection ended after dispatch", "attempt-unknown")


class SummaryLossProvider:
    def __init__(self) -> None:
        self.main_replies = [
            _reply("first", ToolCall("call-1", "mutate", {"step": 1})),
            _reply("second", ToolCall("call-2", "mutate", {"step": 2})),
            _reply("final", text="I cannot recall the exact fact."),
        ]

    async def complete(self, request: ModelRequest) -> ModelReply:
        if "Summarize only the editable working context" in request.instructions:
            return _reply("summary", text="A brief note.")
        return self.main_replies.pop(0)


class MalformedReferenceProvider(SummaryLossProvider):
    async def complete(self, request: ModelRequest) -> ModelReply:
        if "Summarize only the editable working context" in request.instructions:
            return _reply("summary", text="Short note. artifact:invalid")
        return self.main_replies.pop(0)


class CloseTrackingProvider(FinalProvider):
    def __init__(self, closed: list[str]) -> None:
        self.closed = closed

    def close(self) -> None:
        self.closed.append("closed")


class AsyncCloseTrackingProvider(FinalProvider):
    def __init__(self, closed: list[str]) -> None:
        self.closed = closed

    async def close(self) -> None:
        self.closed.append("closed-async")


class WorkspaceTools:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace

    def definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "name": "mutate",
                "description": "Write one trial result.",
                "parameters": {
                    "type": "object",
                    "properties": {"step": {"type": "integer"}},
                    "required": ["step"],
                    "additionalProperties": False,
                },
            }
        ]

    async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> str:
        value = "needle fact" if arguments["step"] == 1 else "second tool output"
        with (self.workspace / "actions.txt").open("a", encoding="utf-8") as stream:
            stream.write(value + "\n")
        return value


def _reply(
    response_id: str,
    call: ToolCall | None = None,
    *,
    text: str = "",
) -> ModelReply:
    return ModelReply(
        id=response_id,
        text=text,
        calls=[call] if call is not None else [],
        usage=Usage(input_tokens=200, output_tokens=25),
        output=[],
        model="gpt-6-luna",
    )


def _thresholds() -> AcceptanceThresholds:
    return AcceptanceThresholds(
        minimum_mean_score=0.8,
        minimum_success_rate=0.8,
        minimum_exact_retention=0.8,
        maximum_constraint_violation_rate=0.0,
        maximum_mean_cost_usd=Decimal("10"),
        maximum_relative_cost_increase=Decimal("10"),
    )


async def _score(observation: TaskObservation) -> ScoreResult:
    result = observation.result or ""
    marker_exists = (observation.workspace / "actions.txt").is_file()
    success = "needle fact" in result and marker_exists
    return ScoreResult(score=1.0 if success else 0.0, success=success)


@pytest.mark.asyncio
async def test_paired_treatments_use_fresh_workspaces_and_count_summary_calls(
    tmp_path: Path,
) -> None:
    providers: list[ScriptedProvider] = []
    workspaces: list[Path] = []

    def provider_factory() -> ScriptedProvider:
        provider = ScriptedProvider()
        providers.append(provider)
        return provider

    def tools_factory(workspace: Path) -> WorkspaceTools:
        workspaces.append(workspace)
        return WorkspaceTools(workspace)

    report = await run_evaluation(
        [
            EvaluationTask(
                task_id="facts",
                task="Run two actions, preserve the exact fact, and answer with it.",
                expected_facts=("needle fact",),
                protected_constraints=("Keep both action records.",),
            )
        ],
        provider_factory=provider_factory,
        tools_factory=tools_factory,
        scorer=_score,
        root=tmp_path,
        model="gpt-6-luna",
        limits=Limits(max_calls=10),
        trials=1,
        summary_threshold_tokens=1,
        thresholds=_thresholds(),
        evaluation_id="paired-run",
    )

    by_treatment = {result.treatment: result for result in report.trials}
    assert set(by_treatment) == {"append", "summary", "model-directed"}
    assert len(workspaces) == len(set(workspaces)) == 3
    assert len({path.parent for path in workspaces}) == 3
    assert all(result.success for result in report.trials)
    assert all(result.exact_retention == 1.0 for result in report.trials)
    assert by_treatment["summary"].summary_calls == 1
    assert by_treatment["summary"].calls == 4
    assert by_treatment["append"].calls == 3
    assert by_treatment["model-directed"].calls == 3
    assert all(result.calls >= result.summary_calls for result in report.trials)
    assert report.treatment_summaries["model-directed"]["eligible"]
    assert report.comparisons["model-directed"]["eligible"]
    assert report.comparisons["model-directed"]["relative_cost_change_vs_append"] is not None
    assert Path(report.report_path).is_file()
    assert (
        json.loads(Path(report.report_path).read_text(encoding="utf-8"))["evaluation_id"]
        == "paired-run"
    )

    summary_provider = providers[
        next(index for index, item in enumerate(providers) if item.summary_replies)
    ]
    summary_request = next(
        request
        for request in summary_provider.requests
        if "Summarize only the editable working context" in request.instructions
    )
    assert summary_request.tools == []
    assert len(summary_request.input) == 1
    final_request = summary_provider.requests[-1]
    call_items = [item for item in final_request.input if item.get("type") == "function_call"]
    result_items = [
        item for item in final_request.input if item.get("type") == "function_call_output"
    ]
    assert [item["call_id"] for item in call_items] == [item["call_id"] for item in result_items]
    assert any("Earlier evidence: needle fact." in json.dumps(item) for item in final_request.input)


def test_thresholds_reject_invalid_values_before_running(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="minimum_success_rate"):
        AcceptanceThresholds(
            minimum_mean_score=0.5,
            minimum_success_rate=1.1,
            minimum_exact_retention=0.9,
            maximum_constraint_violation_rate=0.0,
            maximum_mean_cost_usd=Decimal("5"),
            maximum_relative_cost_increase=Decimal("0.1"),
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_unknown_cost_blocks_eligibility_and_cost_comparison(tmp_path: Path) -> None:
    report = await run_evaluation(
        [EvaluationTask(task_id="unknown", task="Inspect a known source.")],
        provider_factory=FailingProvider,
        tools_factory=WorkspaceTools,
        scorer=_score,
        root=tmp_path,
        model="gpt-6-luna",
        limits=Limits(),
        trials=1,
        summary_threshold_tokens=100,
        thresholds=_thresholds(),
        evaluation_id="unknown-cost",
    )

    assert all(result.cost_usd is None for result in report.trials)
    assert all(result.unpriced_calls == 1 for result in report.trials)
    assert all(
        not report.treatment_summaries[treatment]["eligible"]
        for treatment in ("append", "summary", "model-directed")
    )
    comparison = report.comparisons["model-directed"]
    assert not comparison["comparison_available"]
    assert not comparison["eligible"]
    assert "append did not meet" in comparison["note"]


@pytest.mark.asyncio
async def test_append_and_summary_treatments_hide_context_edit_tool(tmp_path: Path) -> None:
    providers: list[ScriptedProvider] = []

    def provider_factory() -> ScriptedProvider:
        provider = ScriptedProvider()
        providers.append(provider)
        return provider

    await run_evaluation(
        [EvaluationTask(task_id="tools", task="Use the task tool.")],
        provider_factory=provider_factory,
        tools_factory=WorkspaceTools,
        scorer=_score,
        root=tmp_path,
        model="gpt-6-luna",
        limits=Limits(max_calls=10),
        trials=1,
        summary_threshold_tokens=1,
        thresholds=_thresholds(),
        evaluation_id="tool-access",
    )

    first_requests = [provider.requests[0] for provider in providers]
    for request in first_requests:
        editable = any(tool["name"] == "edit_context" for tool in request.tools)
        assert ("Manage your working notes" in request.instructions) == editable
        assert ("Read-only working context" in request.input[1]["content"]) != editable
    assert all(
        any(tool.get("name") == "mutate" for tool in request.tools) for request in first_requests
    )
    assert (
        sum(
            any(tool.get("name") == "edit_context" for tool in request.tools)
            for request in first_requests
        )
        == 1
    )


@pytest.mark.asyncio
async def test_append_budget_failure_prevents_global_cost_conclusion(tmp_path: Path) -> None:
    created = 0

    def provider_factory() -> Any:
        nonlocal created
        created += 1
        # Trial one runs summary, model-directed, then append.
        return BudgetBlockedProvider() if created == 3 else FinalProvider()

    report = await run_evaluation(
        [
            EvaluationTask(
                task_id="budget", task="Return needle fact.", expected_facts=("needle fact",)
            )
        ],
        provider_factory=provider_factory,
        tools_factory=WorkspaceTools,
        scorer=lambda observation: ScoreResult(score=1.0, success=True),
        root=tmp_path,
        model="gpt-6-luna",
        limits=Limits(),
        trials=1,
        summary_threshold_tokens=100,
        thresholds=_thresholds(),
        evaluation_id="append-budget",
    )

    assert report.treatment_summaries["summary"]["eligible"]
    assert report.treatment_summaries["model-directed"]["eligible"]
    assert not report.treatment_summaries["append"]["eligible"]
    comparison = report.comparisons["model-directed"]
    assert not comparison["comparison_available"]
    assert not comparison["eligible"]
    assert "append did not meet" in comparison["note"]


@pytest.mark.asyncio
async def test_summary_can_drop_an_exact_fact_and_scorer_records_the_loss(
    tmp_path: Path,
) -> None:
    task = EvaluationTask(
        task_id="summary-loss",
        task="Use the actions to answer with the exact fact.",
        expected_facts=("needle fact",),
    )

    def score(observation: TaskObservation) -> ScoreResult:
        searchable = f"{observation.result or ''}\n{observation.working_context}"
        found = all(fact in searchable for fact in observation.task.expected_facts)
        return ScoreResult(score=1.0 if found else 0.0, success=found)

    report = await run_evaluation(
        [task],
        provider_factory=SummaryLossProvider,
        tools_factory=WorkspaceTools,
        scorer=score,
        root=tmp_path,
        model="gpt-6-luna",
        limits=Limits(max_calls=10),
        trials=1,
        summary_threshold_tokens=1,
        thresholds=_thresholds(),
        evaluation_id="summary-loss",
    )

    summary = next(result for result in report.trials if result.treatment == "summary")
    assert summary.expected_facts_found == 0
    assert summary.exact_retention == 0.0
    assert summary.score == 0.0
    assert summary.summary_calls == 1


@pytest.mark.asyncio
async def test_malformed_summary_reference_keeps_previous_context(tmp_path: Path) -> None:
    observations: list[TaskObservation] = []

    def score(observation: TaskObservation) -> ScoreResult:
        observations.append(observation)
        return ScoreResult(score=0.0, success=False)

    report = await run_evaluation(
        [EvaluationTask(task_id="bad-ref", task="Keep prior context intact.")],
        provider_factory=MalformedReferenceProvider,
        tools_factory=WorkspaceTools,
        scorer=score,
        root=tmp_path,
        model="gpt-6-luna",
        limits=Limits(max_calls=10),
        trials=1,
        summary_threshold_tokens=1,
        thresholds=_thresholds(),
        evaluation_id="malformed-summary-reference",
    )

    summary = next(result for result in report.trials if result.treatment == "summary")
    assert observations
    assert "needle fact" in observations[0].working_context
    events = [
        json.loads(line)
        for line in Path(summary.event_log).read_text(encoding="utf-8").splitlines()
    ]
    rejected = [event for event in events if event["kind"] == "context_summary_rejected"]
    assert len(rejected) == 1
    assert "malformed" in rejected[0]["payload"]["reason"]


@pytest.mark.asyncio
async def test_trial_closes_provider_and_saves_checkpoint(tmp_path: Path) -> None:
    closed: list[str] = []
    created = 0

    def provider_factory() -> FinalProvider:
        nonlocal created
        created += 1
        if created % 2:
            return CloseTrackingProvider(closed)
        return AsyncCloseTrackingProvider(closed)

    report = await run_evaluation(
        [
            EvaluationTask(task_id="close-one", task="Return the result."),
            EvaluationTask(task_id="close-two", task="Return the result."),
        ],
        provider_factory=provider_factory,
        tools_factory=WorkspaceTools,
        scorer=_score,
        root=tmp_path,
        model="gpt-6-luna",
        limits=Limits(),
        trials=1,
        summary_threshold_tokens=100,
        thresholds=_thresholds(),
        evaluation_id="closed-provider",
    )

    assert closed.count("closed") == 3
    assert closed.count("closed-async") == 3
    assert len(list((tmp_path / "closed-provider").glob("**/checkpoints/checkpoint-*.json"))) == 6
    assert len(report.trials) == 6


def test_retrieval_failures_count_each_actual_read_once() -> None:
    failure = {
        "type": "function_call_output",
        "call_id": "read-1",
        "output": "Saved complete result: artifact:abc\nArtifact read failed: missing",
    }
    events = [
        {
            "kind": "model_reply",
            "payload": {"calls": [{"id": "read-1", "name": "read_artifact"}]},
        },
        {"kind": "model_request", "payload": {"input": [failure]}},
        {"kind": "model_request", "payload": {"input": [failure]}},
    ]

    assert _action_metrics(events, [failure])["retrieval_failures"] == 1


async def test_passing_output_does_not_qualify_stopped_trials(tmp_path):
    def score(observation):
        correct = (observation.workspace / "actions.txt").read_text().strip() == "needle fact"
        return ScoreResult(score=float(correct), success=correct)

    report = await run_evaluation(
        [EvaluationTask("file", "Save the correct fact.")],
        provider_factory=ScriptedProvider, tools_factory=WorkspaceTools, scorer=score,
        root=tmp_path, model="gpt-6-luna", limits=Limits(max_calls=1), trials=1,
        summary_threshold_tokens=20000, thresholds=_thresholds(),
    )
    assert all(t.status == "stopped" and not t.success and t.score == 1 for t in report.trials)
    assert all(not s["eligible"] for s in report.treatment_summaries.values())
    assert all(not c["comparison_available"] for c in report.comparisons.values())
