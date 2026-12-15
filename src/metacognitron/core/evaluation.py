"""Paired offline and live evaluations for context management treatments."""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import re
import statistics
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from typing import Any

from .engine import Engine, RunLimitError
from .ledger import ExpenseLedger
from .models import Limits, ModelRequest
from .provider import Provider, ProviderError
from .store import RunStore

TREATMENTS = ("append", "summary", "model-directed")
ScoreFunction = Callable[["TaskObservation"], "ScoreResult | Any"]
ProviderFactory = Callable[[], Provider]
ToolsFactory = Callable[[Path], Any]


@dataclass(frozen=True, slots=True)
class EvaluationTask:
    task_id: str
    task: str
    expected_facts: tuple[str, ...] = ()
    protected_constraints: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.task_id.strip() or not self.task.strip():
            raise ValueError("Each evaluation task needs an ID and task text.")
        if any(not fact for fact in self.expected_facts):
            raise ValueError("Expected facts cannot be empty strings.")


@dataclass(frozen=True, slots=True)
class AcceptanceThresholds:
    minimum_mean_score: float
    minimum_success_rate: float
    minimum_exact_retention: float
    maximum_constraint_violation_rate: float
    maximum_mean_cost_usd: Decimal
    maximum_relative_cost_increase: Decimal

    def __post_init__(self) -> None:
        for name in (
            "minimum_mean_score",
            "minimum_success_rate",
            "minimum_exact_retention",
            "maximum_constraint_violation_rate",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"{name} must be between zero and one.")
        if self.maximum_mean_cost_usd < 0:
            raise ValueError("maximum_mean_cost_usd must be zero or greater.")
        if self.maximum_relative_cost_increase < 0:
            raise ValueError("maximum_relative_cost_increase must be zero or greater.")


@dataclass(frozen=True, slots=True)
class ScoreResult:
    score: float
    success: bool
    constraint_violations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not math.isfinite(self.score) or not 0 <= self.score <= 1:
            raise ValueError("Score must be between zero and one.")


@dataclass(frozen=True, slots=True)
class TaskObservation:
    evaluation_id: str
    task: EvaluationTask
    trial: int
    treatment: str
    result: str | None
    working_context: str
    protected_text: str
    workspace: Path
    events: tuple[dict[str, Any], ...]
    artifact_references: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TrialResult:
    task_id: str
    trial: int
    treatment: str
    status: str
    stop_reason: str | None
    score: float
    success: bool
    exact_retention: float
    expected_facts_found: int
    expected_facts_total: int
    constraint_violations: tuple[str, ...]
    calls: int
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    cache_write_tokens: int
    cost_usd: str | None
    unpriced_calls: int
    elapsed_seconds: float
    rejected_edits: int
    retrieval_failures: int
    duplicate_actions: int
    tool_actions: int
    summary_calls: int
    workspace: str
    event_log: str


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    evaluation_id: str
    thresholds: AcceptanceThresholds
    trials: tuple[TrialResult, ...]
    treatment_summaries: dict[str, dict[str, Any]]
    comparisons: dict[str, dict[str, Any]]
    report_path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "evaluation_id": self.evaluation_id,
            "thresholds": _jsonable(asdict(self.thresholds)),
            "trials": [_jsonable(asdict(result)) for result in self.trials],
            "treatment_summaries": _jsonable(self.treatment_summaries),
            "comparisons": _jsonable(self.comparisons),
            "report_path": self.report_path,
        }


class _AppendEngine(Engine):
    """An Engine with model-directed edits disabled."""

    def _definitions(self) -> list[dict[str, Any]]:
        return [
            definition
            for definition in super()._definitions()
            if definition.get("name") != "edit_context"
        ]

    async def _run_tool(self, call: Any) -> str:
        if call.name == "edit_context":
            self.invalid_edits += 1
            receipt = "Context edits are disabled for this treatment."
            await self._emit(
                "context_edit_rejected",
                {"reason": receipt, "invalid_edits": self.invalid_edits},
            )
            return receipt
        return await super()._run_tool(call)


async def run_evaluation(
    tasks: Sequence[EvaluationTask],
    *,
    provider_factory: ProviderFactory,
    tools_factory: ToolsFactory,
    scorer: ScoreFunction,
    root: str | Path,
    model: str,
    limits: Limits,
    trials: int,
    summary_threshold_tokens: int,
    thresholds: AcceptanceThresholds,
    evaluation_id: str | None = None,
) -> EvaluationReport:
    """Run paired append, threshold-summary, and model-directed trials.

    Thresholds are validated before the first provider or tools factory call.
    Each task/trial/treatment pair gets a fresh workspace, provider, store, and ledger.
    """
    if not isinstance(thresholds, AcceptanceThresholds):
        raise TypeError("Pass AcceptanceThresholds before running an evaluation.")
    if trials < 1 or summary_threshold_tokens < 1:
        raise ValueError("Trials and summary_threshold_tokens must be positive.")
    if not tasks:
        raise ValueError("At least one evaluation task is required.")
    task_ids = [task.task_id for task in tasks]
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("Evaluation task IDs must be unique.")

    run_id = evaluation_id or f"eval-{uuid.uuid4().hex[:12]}"
    base = Path(root) / _slug(run_id)
    base.mkdir(parents=True, exist_ok=False)
    results: list[TrialResult] = []
    treatments_by_trial = list(TREATMENTS)

    for task in tasks:
        for trial in range(1, trials + 1):
            order = (
                treatments_by_trial[trial % len(TREATMENTS) :]
                + treatments_by_trial[: trial % len(TREATMENTS)]
            )
            for treatment in order:
                results.append(
                    await _run_trial(
                        evaluation_id=run_id,
                        task=task,
                        trial=trial,
                        treatment=treatment,
                        provider_factory=provider_factory,
                        tools_factory=tools_factory,
                        scorer=scorer,
                        run_dir=(base / _slug(task.task_id) / f"trial-{trial:03d}" / treatment),
                        model=model,
                        limits=limits,
                        summary_threshold_tokens=summary_threshold_tokens,
                    )
                )

    summaries = _summarize_treatments(results, thresholds)
    comparisons = _compare_to_append(summaries, results, thresholds)
    report_path = base / "report.json"
    report = EvaluationReport(
        evaluation_id=run_id,
        thresholds=thresholds,
        trials=tuple(results),
        treatment_summaries=summaries,
        comparisons=comparisons,
        report_path=str(report_path),
    )
    report_path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


async def _run_trial(
    *,
    evaluation_id: str,
    task: EvaluationTask,
    trial: int,
    treatment: str,
    provider_factory: ProviderFactory,
    tools_factory: ToolsFactory,
    scorer: ScoreFunction,
    run_dir: Path,
    model: str,
    limits: Limits,
    summary_threshold_tokens: int,
) -> TrialResult:
    run_dir.mkdir(parents=True, exist_ok=True)
    workspace = run_dir / "workspace"
    workspace.mkdir()
    store = RunStore(run_dir / "run")
    ledger = ExpenseLedger(run_dir / "expenses.jsonl")
    provider = provider_factory()
    tools = tools_factory(workspace)
    engine_type = Engine if treatment == "model-directed" else _AppendEngine
    engine = engine_type(
        run_id=f"{evaluation_id}:{task.task_id}:{trial}:{treatment}",
        agent_id=f"{task.task_id}:{treatment}",
        task=task.task,
        provider=provider,
        store=store,
        ledger=ledger,
        tools=tools,
        limits=limits,
        model=model,
    )
    for constraint in task.protected_constraints:
        engine.steer(constraint)
    if treatment != "model-directed":
        name = "evaluation-summary.md" if treatment == "summary" else "evaluation-append.md"
        engine.add_instructions(files("metacognitron.core").joinpath("prompts", name).read_text())

    start = time.monotonic()
    summary_handler = (
        _ThresholdSummarizer(summary_threshold_tokens) if treatment == "summary" else None
    )
    try:
        while not engine.done:
            try:
                if summary_handler is not None:
                    await summary_handler.before_step(engine)
                if not engine.done:
                    await engine.step()
            except RunLimitError:
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                engine.done = True
                engine.stop_reason = f"Evaluation run failed: {type(exc).__name__}: {exc}"
                store.append(
                    "evaluation_error",
                    {"error": type(exc).__name__, "message": str(exc)},
                )
    finally:
        try:
            await engine.checkpoint()
        finally:
            close = getattr(provider, "close", None)
            if callable(close):
                closed = close()
                if inspect.isawaitable(closed):
                    await closed

    elapsed = time.monotonic() - start
    events = tuple(store.events())
    artifacts = tuple(sorted(_artifact_references(events)))
    observation = TaskObservation(
        evaluation_id=evaluation_id,
        task=task,
        trial=trial,
        treatment=treatment,
        result=engine.result,
        working_context=engine.context.working,
        protected_text=engine.context.protected_text,
        workspace=workspace,
        events=events,
        artifact_references=artifacts,
    )
    try:
        score_value = scorer(observation)
        if inspect.isawaitable(score_value):
            score_value = await score_value
        score = score_value if isinstance(score_value, ScoreResult) else ScoreResult(**score_value)
    except Exception as exc:
        score = ScoreResult(
            score=0.0,
            success=False,
            constraint_violations=(f"scorer error: {type(exc).__name__}: {exc}",),
        )

    searchable = f"{engine.result or ''}\n{engine.context.working}"
    facts_found = sum(fact in searchable for fact in task.expected_facts)
    fact_total = len(task.expected_facts)
    exact_retention = facts_found / fact_total if fact_total else 1.0
    expense = ledger.summary(run_id=engine.run_id)
    action_metrics = _action_metrics(events, engine.tail)
    status = "completed" if engine.result is not None else "stopped"
    return TrialResult(
        task_id=task.task_id,
        trial=trial,
        treatment=treatment,
        status=status,
        stop_reason=engine.stop_reason,
        score=score.score,
        success=score.success and status == "completed",
        exact_retention=exact_retention,
        expected_facts_found=facts_found,
        expected_facts_total=fact_total,
        constraint_violations=score.constraint_violations,
        calls=engine.calls_used,
        input_tokens=int(expense["input_tokens"]),
        output_tokens=int(expense["output_tokens"]),
        cached_input_tokens=int(expense["cached_input_tokens"]),
        cache_write_tokens=int(expense.get("cache_write_tokens", 0)),
        cost_usd=expense.get("complete_cost_usd"),
        unpriced_calls=int(expense["unpriced_calls"]),
        elapsed_seconds=elapsed,
        rejected_edits=sum(event["kind"] == "context_edit_rejected" for event in events),
        retrieval_failures=action_metrics["retrieval_failures"],
        duplicate_actions=action_metrics["duplicate_actions"],
        tool_actions=action_metrics["tool_actions"],
        summary_calls=sum(
            event["kind"] == "model_request" and event["payload"].get("purpose") == "summary"
            for event in events
        ),
        workspace=str(workspace),
        event_log=str(store.events_path),
    )


class _ThresholdSummarizer:
    def __init__(self, threshold_tokens: int):
        self.threshold_tokens = threshold_tokens
        self.last_attempted_text: str | None = None
        self.prompt = (
            files("metacognitron.core").joinpath("prompts/summarize.md").read_text(encoding="utf-8")
        )

    async def before_step(self, engine: Engine) -> None:
        source = engine.context.working
        if not source or engine._token_count(source) < self.threshold_tokens:
            return
        if source == self.last_attempted_text:
            return
        request = ModelRequest(
            instructions=self.prompt,
            input=[{"role": "user", "content": source}],
            tools=[],
            max_output_tokens=engine.limits.output_tokens,
            model=engine.model,
        )
        try:
            request = engine._check_limits(request)
        except RunLimitError as exc:
            if exc.scope == "team":
                # The team scheduler can wait without consuming the summary attempt.
                raise
            engine.done = True
            engine.stop_reason = str(exc)
            await engine._emit("run_stopped", {"reason": engine.stop_reason})
            return

        self.last_attempted_text = source
        engine.calls_used += 1
        request_id = f"{engine.run_id}:{engine.calls_used}"
        engine._record_event(
            "model_request",
            {
                "request_id": request_id,
                "model": request.model,
                "instructions": request.instructions,
                "input": request.input,
                "tools": [],
                "max_output_tokens": request.max_output_tokens,
                "purpose": "summary",
            },
        )
        try:
            reply = await engine.provider.complete(request)
        except asyncio.CancelledError:
            engine.done = True
            engine.stop_reason = "Summary outcome is unknown after cancellation."
            engine.ledger.record_unknown(
                engine.run_id,
                engine.agent_id,
                request_id,
                engine.model,
                "cancelled summary request",
                request_id,
            )
            engine._record_event(
                "provider_attempt_unknown",
                {
                    "request_id": request_id,
                    "attempt_id": request_id,
                    "error": "Cancelled during summary request.",
                },
            )
            raise
        except RunLimitError as exc:
            engine.done = True
            engine.stop_reason = str(exc)
            await engine._emit(
                "model_request_rejected", {"request_id": request_id, "reason": str(exc)}
            )
            return
        except ProviderError as exc:
            engine.done = True
            engine.stop_reason = "Summary outcome is unknown; inspect the attempt."
            engine.ledger.record_unknown(
                engine.run_id,
                engine.agent_id,
                exc.attempt_id,
                engine.model,
                str(exc),
                request_id,
            )
            await engine._emit(
                "provider_attempt_unknown",
                {"request_id": request_id, "attempt_id": exc.attempt_id, "error": str(exc)},
            )
            return
        except Exception as exc:
            engine.done = True
            engine.stop_reason = "Summary outcome is unknown; inspect the attempt."
            engine.ledger.record_unknown(
                engine.run_id,
                engine.agent_id,
                request_id,
                engine.model,
                f"{type(exc).__name__}: {exc}",
                request_id,
            )
            await engine._emit(
                "provider_attempt_unknown",
                {
                    "request_id": request_id,
                    "attempt_id": request_id,
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
            return

        engine.ledger.record(engine.run_id, engine.agent_id, reply, request_id=request_id)
        await engine._emit(
            "model_reply",
            {
                "request_id": request_id,
                "response_id": reply.id,
                "model": reply.model,
                "status": reply.status,
                "text": reply.text,
                "output": reply.output,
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
                "purpose": "summary",
            },
        )
        if reply.status != "completed" or reply.calls:
            engine.done = True
            engine.stop_reason = "Summary reply was incomplete or included unsupported tool calls."
            await engine._emit("run_stopped", {"reason": engine.stop_reason})
            return

        candidate = reply.text.strip()
        if not candidate or engine._token_count(candidate) >= engine._token_count(source):
            await engine._emit(
                "context_summary_rejected",
                {
                    "reason": "Summary did not reduce working context.",
                    "revision": engine.context.revision,
                },
            )
            return
        try:
            engine._validate_artifact_references(candidate)
        except ValueError as exc:
            await engine._emit(
                "context_summary_rejected",
                {
                    "reason": str(exc),
                    "revision": engine.context.revision,
                },
            )
            return

        old = engine.context.working
        old_revision = engine.context.revision
        engine.context.working = candidate
        engine.context.revision += 1
        try:
            engine._request()
        except RunLimitError:
            engine.context.working = old
            engine.context.revision = old_revision
            await engine._emit(
                "context_summary_rejected",
                {
                    "reason": "Summary does not fit the complete next request.",
                    "revision": old_revision,
                },
            )
            return
        self.last_attempted_text = candidate
        await engine._emit(
            "context_summary_accepted",
            {
                "revision": engine.context.revision,
                "before_tokens": engine._token_count(source),
                "after_tokens": engine._token_count(candidate),
                "working": candidate,
            },
        )


def _action_metrics(
    events: Sequence[dict[str, Any]], tail: Sequence[dict[str, Any]]
) -> dict[str, int]:
    actions: list[tuple[str, str]] = []
    for event in events:
        if event.get("kind") == "tool_action_started":
            payload = event["payload"]
            fingerprint = json.dumps(
                [payload.get("name"), payload.get("arguments", {})],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            actions.append((str(payload.get("call_id", "")), fingerprint))
    fingerprints = [fingerprint for _, fingerprint in actions]
    duplicate_actions = sum(count - 1 for count in Counter(fingerprints).values() if count > 1)
    artifact_reads: set[str] = set()
    failed_reads: set[str] = set()
    for event in events:
        if event.get("kind") != "model_reply":
            continue
        for call in event.get("payload", {}).get("calls", []):
            if call.get("name") == "read_artifact":
                artifact_reads.add(str(call.get("id", "")))
    for event in events:
        if event.get("kind") != "model_request":
            continue
        for item in event.get("payload", {}).get("input", []):
            if (
                item.get("type") == "function_call_output"
                and str(item.get("call_id", "")) in artifact_reads
                and "Artifact read failed:" in str(item.get("output", ""))
            ):
                failed_reads.add(str(item["call_id"]))
    for item in tail:
        call_id = str(item.get("call_id", ""))
        if (
            item.get("type") == "function_call_output"
            and call_id in artifact_reads
            and "Artifact read failed:" in str(item.get("output", ""))
        ):
            failed_reads.add(call_id)
    retrieval_failures = len(failed_reads)
    return {
        "tool_actions": len(actions),
        "duplicate_actions": duplicate_actions,
        "retrieval_failures": retrieval_failures,
    }


def _artifact_references(events: Sequence[dict[str, Any]]) -> set[str]:
    found: set[str] = set()
    for event in events:
        payload = event.get("payload", {})
        if isinstance(payload, dict):
            reference = payload.get("artifact")
            if isinstance(reference, str) and reference.startswith("artifact:"):
                found.add(reference)
    return found


def _summarize_treatments(
    results: Sequence[TrialResult], thresholds: AcceptanceThresholds
) -> dict[str, dict[str, Any]]:
    summaries: dict[str, dict[str, Any]] = {}
    for treatment in TREATMENTS:
        rows = [result for result in results if result.treatment == treatment]
        if not rows:
            continue
        known_costs = [Decimal(result.cost_usd) for result in rows if result.cost_usd is not None]
        all_costs_known = len(known_costs) == len(rows)
        mean_score = statistics.fmean(result.score for result in rows)
        success_rate = statistics.fmean(float(result.success) for result in rows)
        exact_retention = statistics.fmean(result.exact_retention for result in rows)
        violations = sum(bool(result.constraint_violations) for result in rows) / len(rows)
        mean_cost = sum(known_costs, Decimal("0")) / len(rows) if all_costs_known else None
        reasons = []
        if any(row.status != "completed" for row in rows):
            reasons.append("one or more runs stopped before completion")
        if mean_score < thresholds.minimum_mean_score:
            reasons.append("mean score below threshold")
        if success_rate < thresholds.minimum_success_rate:
            reasons.append("success rate below threshold")
        if exact_retention < thresholds.minimum_exact_retention:
            reasons.append("exact retention below threshold")
        if violations > thresholds.maximum_constraint_violation_rate:
            reasons.append("constraint violation rate above threshold")
        if not all_costs_known:
            reasons.append("one or more run costs are unknown")
        elif mean_cost is not None and mean_cost > thresholds.maximum_mean_cost_usd:
            reasons.append("mean cost above threshold")
        summaries[treatment] = {
            "runs": len(rows),
            "completed_runs": sum(result.status == "completed" for result in rows),
            "stopped_runs": sum(result.status != "completed" for result in rows),
            "mean_score": mean_score,
            "score_stddev": statistics.pstdev(result.score for result in rows),
            "success_rate": success_rate,
            "exact_retention": exact_retention,
            "exact_retention_stddev": statistics.pstdev(result.exact_retention for result in rows),
            "constraint_violation_rate": violations,
            "mean_cost_usd": str(mean_cost) if mean_cost is not None else None,
            "cost_stddev_usd": (
                str(Decimal(str(statistics.pstdev(float(cost) for cost in known_costs))))
                if all_costs_known and len(known_costs) > 1
                else ("0" if all_costs_known else None)
            ),
            "cost_known": all_costs_known,
            "calls": sum(result.calls for result in rows),
            "input_tokens": sum(result.input_tokens for result in rows),
            "output_tokens": sum(result.output_tokens for result in rows),
            "cached_input_tokens": sum(result.cached_input_tokens for result in rows),
            "cache_write_tokens": sum(result.cache_write_tokens for result in rows),
            "unpriced_calls": sum(result.unpriced_calls for result in rows),
            "elapsed_seconds_mean": statistics.fmean(result.elapsed_seconds for result in rows),
            "rejected_edits": sum(result.rejected_edits for result in rows),
            "retrieval_failures": sum(result.retrieval_failures for result in rows),
            "duplicate_actions": sum(result.duplicate_actions for result in rows),
            "tool_actions": sum(result.tool_actions for result in rows),
            "summary_calls": sum(result.summary_calls for result in rows),
            "eligible": not reasons,
            "eligibility_reasons": reasons,
        }
    return summaries


def _compare_to_append(
    summaries: dict[str, dict[str, Any]],
    results: Sequence[TrialResult],
    thresholds: AcceptanceThresholds,
) -> dict[str, dict[str, Any]]:
    comparisons: dict[str, dict[str, Any]] = {}
    append = summaries.get("append")
    if append is None:
        return comparisons
    append_runs = {
        (result.task_id, result.trial): result for result in results if result.treatment == "append"
    }
    for treatment in ("summary", "model-directed"):
        candidate = summaries.get(treatment)
        if candidate is None:
            continue
        treatment_runs = {
            (result.task_id, result.trial): result
            for result in results
            if result.treatment == treatment
        }
        paired = [
            (append_runs[key], treatment_runs[key])
            for key in sorted(append_runs.keys() & treatment_runs.keys())
        ]
        paired_score_deltas = [new.score - old.score for old, new in paired]
        paired_costs_known = all(
            old.cost_usd is not None and new.cost_usd is not None for old, new in paired
        )
        relative_cost_changes: list[Decimal] = []
        positive_baseline_costs = all(
            old.cost_usd is not None and Decimal(old.cost_usd) > 0 for old, _ in paired
        )
        if paired_costs_known and positive_baseline_costs:
            for old, new in paired:
                if old.cost_usd is None or new.cost_usd is None:
                    continue
                old_cost = Decimal(old.cost_usd)
                relative_cost_changes.append((Decimal(new.cost_usd) - old_cost) / old_cost)
        relative_cost_change = (
            float(statistics.fmean(relative_cost_changes)) if relative_cost_changes else None
        )
        cost_within_threshold = (
            relative_cost_change is not None
            and Decimal(str(relative_cost_change)) <= thresholds.maximum_relative_cost_increase
        )
        comparison_available = bool(
            append["eligible"]
            and candidate["eligible"]
            and paired
            and paired_costs_known
            and relative_cost_changes
        )
        eligible = comparison_available and cost_within_threshold
        if not append["eligible"]:
            note = "No paired cost conclusion: append did not meet the configured thresholds."
        elif not candidate["eligible"]:
            note = f"No paired cost conclusion: {treatment} did not meet the configured thresholds."
        elif not paired_costs_known:
            note = "No paired cost conclusion: complete priced costs are unavailable."
        elif not relative_cost_changes:
            note = "No relative cost conclusion: append cost was zero for every pair."
        elif eligible:
            note = "Passes the configured quality, retention, and relative cost thresholds."
        else:
            note = "Fails the configured relative cost threshold against append."
        comparisons[treatment] = {
            "comparison_available": comparison_available,
            "eligible": eligible,
            "relative_cost_change_vs_append": relative_cost_change,
            "relative_cost_change_stddev": (
                statistics.pstdev(float(value) for value in relative_cost_changes)
                if len(relative_cost_changes) > 1
                else (0.0 if relative_cost_changes else None)
            ),
            "mean_paired_score_delta_vs_append": (
                statistics.fmean(paired_score_deltas) if paired_score_deltas else None
            ),
            "paired_score_delta_stddev": (
                statistics.pstdev(paired_score_deltas)
                if len(paired_score_deltas) > 1
                else (0.0 if paired_score_deltas else None)
            ),
            "mean_score_delta_vs_append": candidate["mean_score"] - append["mean_score"],
            "success_rate_delta_vs_append": candidate["success_rate"] - append["success_rate"],
            "exact_retention_delta_vs_append": (
                candidate["exact_retention"] - append["exact_retention"]
            ),
            "note": note,
        }
    return comparisons


def _slug(value: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-.")
    return safe or "evaluation"


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value
