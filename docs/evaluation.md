# Evaluation

Use `metacognitron.core.evaluation.run_evaluation` to compare append history, fixed-threshold summaries,
and model-directed context edits. Each treatment gets a fresh provider, workspace, store,
and ledger. Treatment order rotates across repeated trials.

Define tasks, a tools factory, a provider factory, a scorer, and acceptance thresholds before
the first call. `EvaluationTask.expected_facts` is used only for scoring. It is not given
to the model or used to reject a lossy summary.

```python
from decimal import Decimal
from metacognitron.core import Limits
from metacognitron.core.evaluation import AcceptanceThresholds, run_evaluation

thresholds = AcceptanceThresholds(
    minimum_mean_score=0.95,
    minimum_success_rate=0.95,
    minimum_exact_retention=1.0,
    maximum_constraint_violation_rate=0.0,
    maximum_mean_cost_usd=Decimal("1.00"),
    maximum_relative_cost_increase=Decimal("0.10"),
)
report = await run_evaluation(
    tasks,
    provider_factory=provider_factory,
    tools_factory=tools_factory,
    scorer=scorer,
    root=".metacognitron-evaluations",
    model="gpt-6.1-sol",
    limits=Limits(context_tokens=24000, output_tokens=4096, max_calls=80),
    trials=3,
    summary_threshold_tokens=8000,
    thresholds=thresholds,
)
```

This is an API example. Supply the task list and factories for the workload being measured.
The scorer gets the result, workspace, event log, protected text, working context, and references.
It returns `ScoreResult(score, success, constraint_violations)`.
Check actual tool outcomes and changed files. A model's claim alone is not acceptance evidence.

The report records success, exact-value retention, constraint violations, edits, retrieval
failures, repeated task actions, calls, token categories, estimated cost, and elapsed time.
It reports per-treatment variation and paired score and cost differences.
Summary calls have their own request, usage, and price records.
Each run saves a final checkpoint and closes its provider.

A stopped run retains its raw score. It counts as unsuccessful even if its files pass
the checks. Its treatment cannot qualify for a paired cost comparison. Unknown prices also prevent a complete cost conclusion.
A provider-close or checkpoint failure stops collection and leaves the saved run records.

The offline tests prove protocol behavior and metric collection. They do not measure real-model
quality or savings. For a model decision, use tasks that exceed the active context budget,
exact facts, large-output retrieval, coding actions, user corrections, and interrupted runs.
Keep development cases separate from final acceptance cases. Set thresholds before inspecting results.

## Fixed synthetic benchmark

Run `pdm run evaluate` with the configured project API key. This command makes paid
provider calls. It runs three trials for each treatment: append, fixed summary, and model-directed edits.
Each run has the same 20-call, 600-second, and $0.20 estimated cost limits. The nine
runs have a combined configured estimate limit of $1.80. These are limits based on the
saved price table, not invoice guarantees. A provider error stops all later provider calls.
The command does not retry an unknown outcome.

The runner initializes the tokenizer before calls. It saves a plan under
`.metacognitron/evaluations/` before the first request. The plan includes the task, fixture hashes,
model, limits, and acceptance thresholds. Each trial has an isolated workspace and ledger.
Current facts occur beyond the initial result preview. The model must retrieve all three
saved outputs, preserve exact facts, and save a plain Python function.

The scorer parses source without executing it. It checks the exact returned dictionary,
final SKU strings, actual retrieved artifact contents, and one read per batch. The fixed
thresholds require full success, full retention, no constraint violations, and no cost
increase relative to append. Failed baselines prevent a cost-improvement conclusion.
This small synthetic workload cannot establish general coding quality or savings.

See the [research guide](research.md) for the isolated comparisons of tools, memory, and collaboration.
