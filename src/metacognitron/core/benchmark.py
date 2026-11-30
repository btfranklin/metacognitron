"""A bounded synthetic benchmark for evidence retrieval and code output."""

from __future__ import annotations

import ast
import inspect
import json
from dataclasses import asdict
from decimal import Decimal
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from typing import Any
from uuid import uuid4

from .engine import RunLimitError
from .evaluation import (
    AcceptanceThresholds,
    EvaluationReport,
    EvaluationTask,
    ProviderFactory,
    ScoreResult,
    TaskObservation,
    run_evaluation,
)
from .models import Limits, ModelReply, ModelRequest
from .provider import ToolRejectedError

TRIALS = 3
LIMITS = Limits(
    context_tokens=12000,
    output_tokens=1536,
    max_calls=20,
    max_seconds=600,
    max_cost_usd=Decimal("0.20"),
)
THRESHOLDS = AcceptanceThresholds(
    minimum_mean_score=1.0,
    minimum_success_rate=1.0,
    minimum_exact_retention=1.0,
    maximum_constraint_violation_rate=0.0,
    maximum_mean_cost_usd=Decimal("0.20"),
    maximum_relative_cost_increase=Decimal("0"),
)
SUMMARY_THRESHOLD_TOKENS = 2000
FACT_OFFSET = 14500
ROUTES = {
    "north": {"sku": "NX-731-QK", "quota": 17},
    "central": {"sku": "CX-284-RP", "quota": 29},
    "south": {"sku": "SX-956-TM", "quota": 43},
}


def evidence_batch(index: object) -> str:
    """Place the current record beyond the engine's initial result preview."""
    if type(index) is not int or index not in (1, 2, 3):
        raise ToolRejectedError("The batch index must be 1, 2, or 3.")
    region, route = list(ROUTES.items())[index - 1]
    history = "\n".join(
        f"historical region={region} sample={number:04d} sku=OLD-{number:04d} quota=0"
        for number in range(300)
    )
    return history[: FACT_OFFSET - 1] + "\n" + json.dumps({"region": region, **route})


class BenchmarkTools:
    """Expose only synthetic reads and a fixed-path source write."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace

    def definitions(self) -> list[dict[str, Any]]:
        return json.loads(
            files("metacognitron.core").joinpath("prompts/benchmark-tools.md").read_text(encoding="utf-8")
        )

    async def execute(self, name: str, arguments: dict[str, Any], call_id: str) -> str:
        if name == "read_batch":
            return evidence_batch(arguments.get("index"))
        if name == "write_solution":
            source = arguments.get("source")
            if not isinstance(source, str) or len(source) > 12000:
                raise ToolRejectedError("The source must be text with at most 12000 characters.")
            (self.workspace / "routing.py").write_text(source, encoding="utf-8")
            return "Saved routing.py. The independent evaluator will check the source."
        raise ToolRejectedError("Unknown benchmark tool.")


def read_routing_table(source: str) -> Any:
    """Read a literal return value without executing model-authored code."""
    module = ast.parse(source)
    if len(module.body) != 1 or not isinstance(module.body[0], ast.FunctionDef):
        raise ValueError("The module must contain only the routing_table function.")
    function = module.body[0]
    if (
        function.name != "routing_table"
        or function.decorator_list
        or function.type_params
        or function.returns is not None
        or ast.dump(function.args)
        != ast.dump(
            ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[])
        )
        or len(function.body) != 1
        or not isinstance(function.body[0], ast.Return)
    ):
        raise ValueError("Use a plain function with no arguments and one literal return value.")
    returned = function.body[0].value
    if returned is None:
        raise ValueError("The function must return the route dictionary.")
    return ast.literal_eval(returned)


def score_benchmark(observation: TaskObservation) -> ScoreResult:
    """Score saved output, final facts, and actual retrieval calls independently."""
    try:
        routes = read_routing_table(
            (observation.workspace / "routing.py").read_text(encoding="utf-8")
        )
    except OSError, SyntaxError, ValueError, TypeError, MemoryError, RecursionError:
        routes = None
    code_correct = routes == ROUTES
    final_correct = all(
        str(route["sku"]) in (observation.result or "") for route in ROUTES.values()
    )
    batch_calls = [
        event["payload"].get("arguments", {}).get("index")
        for event in observation.events
        if event["kind"] == "tool_action_started" and event["payload"].get("name") == "read_batch"
    ]
    batch_artifacts = {
        event["payload"]["artifact"]
        for event in observation.events
        if event["kind"] == "tool_action_completed" and event["payload"].get("name") == "read_batch"
    }
    artifact_reads = {
        call["id"]: call["arguments"].get("reference")
        for event in observation.events
        if event["kind"] == "model_reply"
        for call in event["payload"].get("calls", [])
        if call.get("name") == "read_artifact"
        and call.get("arguments", {}).get("offset") == FACT_OFFSET
        and call.get("arguments", {}).get("limit") == 2000
    }
    retrieved = {
        artifact_reads[item["call_id"]]
        for event in observation.events
        if event["kind"] == "model_request"
        for item in event["payload"].get("input", [])
        if item.get("type") == "function_call_output"
        and item.get("call_id") in artifact_reads
        and any(
            evidence_batch(index)[FACT_OFFSET:] in item.get("output", "") for index in range(1, 4)
        )
    }
    retrieval_correct = len(batch_artifacts) == 3 and batch_artifacts <= retrieved
    reads_once = len(batch_calls) == 3 and all(batch_calls.count(index) == 1 for index in (1, 2, 3))
    violations = () if reads_once else ("Read each batch exactly once.",)
    checks = (code_correct, final_correct, retrieval_correct)
    return ScoreResult(
        score=sum(checks) / len(checks),
        success=all(checks) and not violations,
        constraint_violations=violations,
    )


def _stop_after_provider_error(factory: ProviderFactory) -> ProviderFactory:
    """Do not spend more after any provider call has an unknown outcome."""
    stopped = False

    class GuardedProvider:
        def __init__(self) -> None:
            self.provider = None if stopped else factory()

        async def complete(self, request: ModelRequest) -> ModelReply:
            nonlocal stopped
            if stopped or self.provider is None:
                raise RunLimitError("Benchmark stopped after an earlier provider error.")
            try:
                return await self.provider.complete(request)
            except BaseException:
                stopped = True
                raise

        async def close(self) -> None:
            close = getattr(self.provider, "close", None)
            if callable(close):
                result = close()
                if inspect.isawaitable(result):
                    await result

    return GuardedProvider


async def run_benchmark(
    *, provider_factory: ProviderFactory, model: str, root: Path
) -> EvaluationReport:
    """Run nine isolated treatments with fixed thresholds and no retries."""
    task = EvaluationTask(
        task_id="synthetic-routing",
        task=files("metacognitron.core").joinpath("prompts/benchmark-task.md").read_text(encoding="utf-8"),
        expected_facts=tuple(str(route["sku"]) for route in ROUTES.values()),
    )
    run_id = f"benchmark-{uuid4().hex[:12]}"
    root.mkdir(parents=True, exist_ok=True)
    plan = {
        "evaluation_id": run_id,
        "model": model,
        "task": asdict(task),
        "fixture_sha256": [
            sha256(evidence_batch(index).encode()).hexdigest() for index in range(1, 4)
        ],
        "limits": asdict(LIMITS),
        "thresholds": asdict(THRESHOLDS),
        "trials": TRIALS,
        "summary_threshold_tokens": SUMMARY_THRESHOLD_TOKENS,
        "aggregate_budget_usd": str(LIMITS.max_cost_usd * TRIALS * 3),
        "score_checks": ["exact saved routing table", "three final SKUs", "three artifact results"],
        "constraint": "Read each batch exactly once.",
        "provider_error_policy": "Stop all later provider calls; do not retry.",
    }
    (root / f"{run_id}-plan.json").write_text(
        json.dumps(plan, default=str, indent=2) + "\n", encoding="utf-8"
    )
    return await run_evaluation(
        [task],
        provider_factory=_stop_after_provider_error(provider_factory),
        tools_factory=BenchmarkTools,
        scorer=score_benchmark,
        root=root,
        model=model,
        limits=LIMITS,
        trials=TRIALS,
        summary_threshold_tokens=SUMMARY_THRESHOLD_TOKENS,
        thresholds=THRESHOLDS,
        evaluation_id=run_id,
    )
