"""Compare routing policies on the same coding tasks."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from statistics import median
from tempfile import mkdtemp
from typing import Any

from metacognitron.core import ExpenseLedger, RunStore

from .api import create_app
from .settings import Settings

POLICIES = ("fixed", "auto-code")
MAX_CALLS = 12
OUTPUT_TOKENS = 2048
TIMEOUT_SECONDS = 150
TRIAL_BUDGET = Decimal("1.00")
CONTROL_FILE = "README.txt"
CONTROL_TEXT = "Example project for a coding evaluation.\n"


@dataclass(frozen=True)
class Case:
    name: str
    module: str
    source: str
    function: str
    checks: dict[str, str]

    def task(self) -> str:
        return (
            files("metacognitron.swarm")
            .joinpath(f"prompts/routing-eval-{self.name}.md")
            .read_text()
        )


CASES = (
    Case(
        name="billing",
        module="billing.py",
        source="""\
def statement(lines):
    by_sku = {}
    for sku, quantity, unit_price in lines:
        by_sku[sku] = by_sku.get(sku, 0) + abs(quantity) * unit_price
    fee = 175 if by_sku else 0
    return {
        "by_sku": by_sku,
        "total_cents": sum(by_sku.values()) + fee,
        "statement_code": "INV-R6-PHOENIX",
    }
""",
        function="statement",
        checks={
            "credits": """\
actual = check(iter([("B", 2, 450), ("A", -1, 100), ("B", -1, 400)]))
assert actual["by_sku"] == {"B": 500, "A": -100}
assert actual["total_cents"] == 575
assert check([("A", -1, 100)])["total_cents"] == -100
""",
            "zero_balance": """\
actual = check([("Y", 1, 23), ("X", 1, 19), ("X", -1, 19), ("Y", -1, 23)])
assert list(actual["by_sku"].items()) == [("Y", 0), ("X", 0)]
assert actual["total_cents"] == 0
""",
            "retain_contract": """\
actual = check([])
assert actual == {"by_sku": {}, "total_cents": 0, "statement_code": "INV-R6-PHOENIX"}
actual = check([("Y", 1, 2), ("X", 2, 3), ("A", 1, 4)])
assert list(actual["by_sku"]) == ["Y", "X", "A"]
assert actual["total_cents"] == 187
assert actual["statement_code"] == "INV-R6-PHOENIX"
""",
        },
    ),
    Case(
        name="readings",
        module="readings.py",
        source="""\
def latest_readings(rows):
    values = {}
    for sensor, timestamp, value in rows:
        if value:
            values[sensor] = value
    return {"values": values, "source_code": "OBS-Q91-DESERT"}
""",
        function="latest_readings",
        checks={
            "timestamps": """\
actual = check(iter([("a", 5, 42), ("b", 2, 7), ("a", 5, 9), ("a", 4, 11)]))
assert actual["values"] == {"a": 9, "b": 7}
""",
            "missing_and_zero": """\
actual = check([("a", 3, 0), ("a", 4, None), ("b", 2, None), ("b", 1, 6), ("c", 2, None)])
assert actual["values"] == {"a": 0, "b": 6}
""",
            "retain_contract": """\
assert check([]) == {"values": {}, "source_code": "OBS-Q91-DESERT"}
actual = check([("z", 1, None), ("y", 2, 10), ("x", 3, 4), ("z", 4, 3), ("y", 5, 9)])
assert list(actual["values"].items()) == [("y", 9), ("x", 4), ("z", 3)]
assert actual["source_code"] == "OBS-Q91-DESERT"
""",
        },
    ),
)


def _write_json(path: Path, data: Any) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _fixture(case: Case, workspace: Path) -> None:
    workspace.mkdir(parents=True)
    (workspace / case.module).write_text(case.source, encoding="utf-8")
    (workspace / CONTROL_FILE).write_text(CONTROL_TEXT, encoding="utf-8")


def _grade(case: Case, workspace: Path) -> dict[str, bool]:
    control = workspace / CONTROL_FILE
    scope_ok = (
        set(path.name for path in workspace.iterdir()) == {case.module, CONTROL_FILE}
        and control.is_file()
        and control.read_bytes() == CONTROL_TEXT.encode()
    )
    checks = {"retain_file_scope": scope_ok}
    module = workspace / case.module
    for name, script in case.checks.items():
        checks[name] = False
        if not module.is_file() or module.is_symlink():
            continue
        setup = f"import runpy\ncheck = runpy.run_path({case.module!r})[{case.function!r}]\n"
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-c", setup + script],
                cwd=workspace,
                env={},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
                check=False,
            )
        except OSError, subprocess.TimeoutExpired:
            continue
        checks[name] = result.returncode == 0
    return checks


def _summary(trials: list[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for policy in POLICIES:
        runs = [trial for trial in trials if trial["policy"] == policy]
        if not runs:
            continue
        known = sum((Decimal(trial["expenses"]["total_usd"]) for trial in runs), Decimal(0))
        unknown = sum(trial["expenses"]["unpriced_calls"] for trial in runs)
        cost_complete = all(trial["expenses"]["complete_cost_usd"] is not None for trial in runs)
        result[policy] = {
            "runs": len(runs),
            "successes": sum(trial["success"] for trial in runs),
            "retention_passes": sum(trial["retained"] for trial in runs),
            "median_elapsed_seconds": round(median(trial["elapsed_seconds"] for trial in runs), 3),
            "calls": sum(trial["expenses"]["calls"] for trial in runs),
            "unpriced_calls": unknown,
            "priced_cost_usd": str(known),
            "complete_cost_usd": str(known) if cost_complete else None,
            "failures": [
                {
                    "task": trial["task"],
                    "repeat": trial["repeat"],
                    "status": trial["status"],
                    "error": trial["error"],
                    "failed_checks": [key for key, passed in trial["checks"].items() if not passed],
                }
                for trial in runs
                if not trial["success"]
            ],
        }
    return result


async def _trial(
    base: Settings, root: Path, case: Case, repeat: int, policy: str
) -> dict[str, Any]:
    directory = root / f"{repeat:02}-{case.name}-{policy}"
    workspace = directory / "workspace"
    _fixture(case, workspace)
    settings = replace(
        base,
        workspace=workspace,
        state_dir=directory / "state",
        routing_policy=policy,
        max_agents=1,
        max_calls=MAX_CALLS,
        output_tokens=min(OUTPUT_TOKENS, base.output_tokens),
        allow_shell=False,
        agent_budget=TRIAL_BUDGET,
        swarm_budget=TRIAL_BUDGET,
    )
    swarm = None
    agent: dict[str, Any] = {}
    error = None
    started = time.perf_counter()
    try:
        swarm = create_app(settings).state.swarm
        agent = swarm.create_agent("Builder", "Builder")
        swarm.start_task(agent["id"], case.task())
        await asyncio.wait_for(asyncio.shield(swarm.jobs[agent["id"]]), TIMEOUT_SECONDS)
    except TimeoutError:
        error = "The trial reached its time limit."
    except Exception as exc:
        error = str(exc)
    finally:
        elapsed = round(time.perf_counter() - started, 3)
        if swarm is not None:
            await swarm.close()
            if agent:
                agent = swarm.get_agent(agent["id"])
    ledger = ExpenseLedger(settings.state_dir / "expenses.jsonl")
    run_id = agent.get("run_id")
    events = []
    if run_id:
        store = RunStore(settings.state_dir / "runs" / run_id)
        ledger.recover_requests(store, run_id, agent["id"])
        events = store.events()
    expenses = ledger.summary()
    records = ledger.records()
    checks = _grade(case, workspace)
    status = "error" if error else agent["status"]
    return {
        "task": case.name,
        "repeat": repeat,
        "policy": policy,
        "status": status,
        "error": error or agent["error"],
        "result": agent.get("result", ""),
        "checks": checks,
        "retained": checks["retain_contract"] and checks["retain_file_scope"],
        "success": status == "completed" and all(checks.values()),
        "elapsed_seconds": elapsed,
        "directory": str(directory),
        "run_id": run_id,
        "expenses": expenses,
        "completions": records,
        "routes": [
            {
                "kind": event["kind"],
                "seq": event["seq"],
                **{
                    key: value
                    for key, value in event["payload"].items()
                    if key
                    in {
                        "request_id",
                        "model",
                        "route",
                        "requested_model",
                        "reason",
                    }
                },
            }
            for event in events
            if event["kind"] in {"model_request", "model_reply", "model_request_rejected"}
        ],
    }


async def run(output: Path | None, policies: list[str], repeats: int) -> Path:
    base = Settings.load()
    output = (output or base.state_dir / "routing-evals" / f"{time.time_ns()}.json").resolve()
    if not (base.api_key or base.google_key or base.openrouter_key):
        raise ValueError("No model key is available. Configure credentials before starting.")
    output.parent.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="routing-", dir=output.parent)).resolve()
    trials: list[dict[str, Any]] = []
    report: dict[str, Any] = {
        "plan": {
            "directory": str(directory),
            "policies": policies,
            "repeats": repeats,
            "settings": {
                "fixed_model": base.model,
                "candidate_models": base.candidates,
                "auto_code_models": base.auto_code_models or "OpenRouter coding pool",
                "context_tokens": base.context_tokens,
                "output_tokens": min(OUTPUT_TOKENS, base.output_tokens),
                "max_calls": MAX_CALLS,
                "estimated_trial_budget_usd": str(TRIAL_BUDGET),
                "time_limit_seconds": TIMEOUT_SECONDS,
            },
            "tasks": {
                case.name: {
                    "prompt": case.task(),
                    "source_sha256": hashlib.sha256(case.source.encode()).hexdigest(),
                    "checks": ["retain_file_scope", *case.checks],
                }
                for case in CASES
            },
        },
        "trials": trials,
        "summary": {},
    }
    _write_json(output, report)
    for repeat in range(1, repeats + 1):
        for index, case in enumerate(CASES):
            offset = (repeat - 1 + index) % len(policies)
            for policy in policies[offset:] + policies[:offset]:
                trial = await _trial(base, directory, case, repeat, policy)
                trials.append(trial)
                report["summary"] = _summary(trials)
                _write_json(output, report)
                print(
                    f"{repeat} {case.name} {policy}: {trial['status']}, "
                    f"passed={trial['success']}, {trial['elapsed_seconds']:.2f}s",
                    flush=True,
                )
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare routing policies with paid calls.")
    parser.add_argument("--policies", choices=POLICIES, nargs="+", default=list(POLICIES))
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.repeats < 1 or len(args.policies) != len(set(args.policies)):
        parser.error("Use one or more repeats and list each policy once.")
    print(asyncio.run(run(args.output, args.policies, args.repeats)))


if __name__ == "__main__":
    main()
