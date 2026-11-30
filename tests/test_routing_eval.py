from uuid import uuid4

import pytest

from metacognitron.core import ModelReply, ToolCall, Usage
from metacognitron.swarm import routing_eval
from metacognitron.swarm.api import create_app
from metacognitron.swarm.routing_eval import CASES, CONTROL_FILE, _fixture, _grade, _summary
from metacognitron.swarm.settings import Settings


@pytest.mark.parametrize(
    ("case", "repairs"),
    [
        (
            CASES[0],
            (
                ("abs(quantity)", "quantity"),
                ("if by_sku else", "if sum(by_sku.values()) > 0 else"),
            ),
        ),
        (
            CASES[1],
            (
                ("    for sensor", "    timestamps = {}\n    for sensor"),
                (
                    "        if value:",
                    "        if value is not None and (sensor not in timestamps\n"
                    "                                  or timestamp >= timestamps[sensor]):\n"
                    "            timestamps[sensor] = timestamp",
                ),
            ),
        ),
    ],
    ids=["billing", "readings"],
)
def test_grader_rejects_original_bugs_and_accepts_repair(case, repairs, tmp_path):
    workspace = tmp_path / "workspace"
    _fixture(case, workspace)
    baseline = _grade(case, workspace)
    assert baseline["retain_file_scope"]
    assert not any(value for key, value in baseline.items() if not key.startswith("retain_"))

    repaired = case.source
    for before, after in repairs:
        repaired = repaired.replace(before, after)
    (workspace / case.module).write_text(repaired)
    assert all(_grade(case, workspace).values())

    (workspace / CONTROL_FILE).write_text("Unexpected change.")
    (workspace / case.module).write_text(
        repaired.replace("INV-R6-PHOENIX", "OTHER").replace("OBS-Q91-DESERT", "OTHER")
    )
    grades = _grade(case, workspace)
    assert not grades["retain_file_scope"]
    assert not grades["retain_contract"]
    assert all(value for key, value in grades.items() if not key.startswith("retain_"))


def test_cost_summary_keeps_incomplete_cost_and_trial_failure():
    trial = {
        "task": "billing",
        "repeat": 1,
        "status": "error",
        "error": "Unknown provider outcome.",
        "success": False,
        "retained": True,
        "policy": "fixed",
        "elapsed_seconds": 2.345,
        "checks": {"credits": False, "retain_contract": True},
        "expenses": {
            "calls": 3,
            "unpriced_calls": 1,
            "total_usd": "0.01",
            "complete_cost_usd": None,
        },
    }
    summary = _summary([trial])["fixed"]
    assert summary["unpriced_calls"] == 1
    assert summary["priced_cost_usd"] == "0.01"
    assert summary["complete_cost_usd"] is None
    assert summary["successes"] == 0
    assert summary["failures"][0]["failed_checks"] == ["credits"]


async def test_trial_uses_service_turns_and_scores_delivered_code(tmp_path, monkeypatch):
    case = CASES[0]
    changes = [
        ToolCall(
            "quantity",
            "replace_text",
            {"path": case.module, "old": "abs(quantity)", "new": "quantity"},
        ),
        ToolCall(
            "fee",
            "replace_text",
            {
                "path": case.module,
                "old": "if by_sku else",
                "new": "if sum(by_sku.values()) > 0 else",
            },
        ),
    ]

    class Provider:
        async def complete(self, request):
            calls = [changes.pop(0)] if changes else []
            return ModelReply(str(uuid4()), "Done", calls, Usage(100, 20), [], request.model)

    monkeypatch.setattr(
        routing_eval, "create_app", lambda settings: create_app(settings, Provider())
    )
    base = Settings(workspace=tmp_path / "untouched", state_dir=tmp_path / "untouched-state")
    trial = await routing_eval._trial(base, tmp_path, case, 1, "fixed")

    assert trial["success"]
    assert trial["retained"]
    assert trial["status"] == "completed"
    assert trial["expenses"]["calls"] == 3
    assert trial["expenses"]["complete_cost_usd"] == trial["expenses"]["total_usd"]
    assert [row["model"] for row in trial["completions"]] == [base.model] * 3
    assert any(event["kind"] == "model_request" for event in trial["routes"])
    assert not base.workspace.exists()
    assert not base.state_dir.exists()
