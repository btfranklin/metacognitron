from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from metacognitron.core import ExpenseLedger, ModelReply, RunStore, Usage
from metacognitron.core.jsonl import LogCorruptionError


def model_reply(
    response_id: str = "resp-1",
    *,
    model: str = "gpt-6-luna",
    usage: Usage | None = None,
    tier: str = "default",
) -> ModelReply:
    return ModelReply(
        id=response_id,
        text="",
        calls=[],
        usage=usage
        or Usage(input_tokens=100, output_tokens=20, cached_input_tokens=40, cache_write_tokens=10),
        output=[],
        model=model,
        service_tier=tier,
    )


def test_cached_input_and_cache_write_tokens_use_separate_rates(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    result = ledger.record("run", "agent", model_reply())

    expected = (
        Decimal(50) * Decimal("0.10")
        + Decimal(40) * Decimal("0.01")
        + Decimal(10) * Decimal("0.125")
        + Decimal(20) * Decimal("0.50")
    ) / Decimal(1_000_000)
    assert Decimal(result["cost_usd"]) == expected
    assert result["rates_per_million"]["cached_input"] == "0.01"
    assert Decimal(ledger.summary(run_id="run")["total_usd"]) == expected


def test_service_tier_and_long_context_multipliers_apply(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    usage = Usage(input_tokens=272_001, output_tokens=1)

    standard = ledger.estimate("gpt-6-luna", usage)
    fast = ledger.estimate("gpt-6-luna", usage, "fast")
    batch = ledger.estimate("gpt-6-luna", usage, "batch")

    assert standard is not None and fast == standard * 2 and batch == standard / 2
    row = ledger.record("run", "agent", model_reply(usage=usage))
    assert row["context_rate"] == "long"


def test_astra_rates_cover_short_context_long_context_and_historical_runs(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    for model in ("gpt-6.3-astra", "gpt-6.2-astra"):
        short = Usage(272_000, 10_000, cached_input_tokens=100_000, cache_write_tokens=100_000)
        long = replace(short, input_tokens=272_001)
        assert ledger.estimate(model, short) == Decimal("2.016")
        assert ledger.estimate(model, long) == Decimal("3.832016")


def test_unknown_model_is_unpriced_and_duplicate_response_is_idempotent(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    reply = model_reply(model="provider-new-model")
    first = ledger.record("run", "agent", reply)
    again = ledger.record("run", "agent-other", reply)

    assert first["cost_usd"] is None
    assert first["unpriced_reason"] == "unknown model"
    assert again == first
    summary = ledger.summary()
    assert summary["calls"] == 1
    assert summary["unpriced_calls"] == 1
    assert summary["complete_cost_usd"] is None


def test_csv_export_keeps_usage_and_rate_provenance(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    ledger.record("run", "agent", model_reply())
    target = ledger.export_csv(tmp_path / "report.csv")

    csv_text = target.read_text(encoding="utf-8")
    assert "price_source" in csv_text
    assert "cached_input_tokens" in csv_text
    assert "gpt-6-luna" in csv_text


def test_unknown_provider_attempt_is_durable_and_blocks_complete_total(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    first = ledger.record_unknown("run", "agent", "attempt-1", "gpt-6-luna", "timeout")
    again = ledger.record_unknown("run", "agent", "attempt-1", "gpt-6-luna", "timeout")

    assert first == again
    assert first["input_tokens"] is None
    summary = ledger.summary(run_id="run")
    assert summary["calls"] == 1
    assert summary["unpriced_calls"] == 1
    assert summary["complete_cost_usd"] is None


def test_recovery_records_all_unresolved_requests_once(tmp_path: Path) -> None:
    from metacognitron.core import RunStore

    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    store = RunStore(tmp_path / "run")
    for request_id in ["run:1", "run:2"]:
        store.append("model_request", {"request_id": request_id, "model": "gpt-6-luna"})
    store.append("provider_attempt_unknown", {"request_id": "run:1", "attempt_id": "attempt"})

    assert ledger.recover_requests(store, "run", "agent") == ["run:1", "run:2"]
    ledger.recover_requests(store, "run", "agent")

    assert ledger.summary()["calls"] == 2
    assert ledger.summary()["unpriced_calls"] == 2
    assert {row["request_id"] for row in ledger.records()} == {"run:1", "run:2"}


def test_recovery_keeps_preflight_rejections_out_of_expenses(tmp_path: Path) -> None:
    from metacognitron.core import RunStore

    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    store = RunStore(tmp_path / "run")
    store.append("model_request", {"request_id": "run:1", "model": "gpt-6-luna"})
    store.append("model_request_rejected", {"request_id": "run:1", "reason": "budget"})

    assert ledger.recover_requests(store, "run", "agent") == []
    assert ledger.records() == []


def test_recovery_can_restore_usage_from_a_complete_response_event(tmp_path: Path) -> None:
    from metacognitron.core import RunStore

    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    store = RunStore(tmp_path / "run")
    store.append("model_request", {"request_id": "run:1", "model": "gpt-6-luna"})
    store.append(
        "model_reply",
        {
            "request_id": "run:1",
            "response_id": "reply",
            "text": "Original response.",
            "output": [{"type": "message", "text": "Original response."}],
            "usage": {"input_tokens": 20, "output_tokens": 7, "cached_input_tokens": 10},
            "raw_usage": {"input_tokens": 20, "output_tokens": 7},
            "model": "gpt-6-luna",
            "service_tier": "default",
            "status": "completed",
        },
    )
    original_events = store.events_path.read_bytes()

    assert ledger.recover_requests(store, "run", "agent") == []

    summary = ledger.summary()
    assert summary["calls"] == 1
    assert summary["unpriced_calls"] == 0
    assert summary["input_tokens"] == 20
    assert summary["output_tokens"] == 7
    assert ledger.records()[0]["raw_usage"] == {"input_tokens": 20, "output_tokens": 7}
    assert store.events_path.read_bytes() == original_events


def test_gemini_introductory_rate_expires(tmp_path):
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    usage = Usage(input_tokens=1_000_000, output_tokens=0)
    for model in ("gemini-4-argon", "gemini-4-carbon"):
        assert ledger.estimate(model, usage, on="2026-11-30") == Decimal("2")
        assert ledger.estimate(model, usage, on="2026-12-01") == Decimal("4")


def test_web_search_fee_and_router_receipt_are_charged_once(tmp_path):
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    reply = model_reply()
    base = ledger.estimate(reply.model, reply.usage)
    assert base is not None
    direct = replace(reply, raw_usage={"route": "openai", "web_search_calls": 1})
    row = ledger.record("run", "agent", direct)
    assert Decimal(row["cost_usd"]) == base + Decimal("0.01")
    assert Decimal(row["web_search_fee_usd"]) == Decimal("0.01")
    assert ledger.record("run", "agent", direct) == row
    # The OpenRouter receipt already includes tools and tokens.
    router = replace(reply, id="router", raw_usage={
        "route": "openrouter", "cost": "0.021", "web_search_calls": 1,
    })
    assert Decimal(ledger.record("r", "a", router)["cost_usd"]) == Decimal("0.021")


def test_indeterminate_search_charge_remains_unknown(tmp_path):
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    reply = replace(model_reply(), raw_usage={"route": "openai", "web_search_calls": None})
    assert ledger.record("run", "agent", reply)["cost_usd"] is None
    assert ledger.summary()["unpriced_calls"] == 1


def test_search_reservation_includes_content_and_the_route_fee(tmp_path):
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    for route, fee in (("openai", "0.01"), ("openrouter", "0.007")):
        quote = ledger.web_search_reserve(route, "openai/gpt-6.2-sol", 1000, 256)
        assert Decimal(fee) < quote < Decimal("2")


def test_search_reserve_does_not_count_cache_writes_on_the_prompt_twice(tmp_path):
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    for inputs in (1000, 15000):
        extra = ledger.web_search_reserve("openai", "openai/gpt-6.3-astra", inputs, 4096)
        assert extra == Decimal("1.29")
    # Search content can push the combined request into long-context pricing.
    assert ledger.web_search_reserve("openai", "gpt-6.3-astra", 150000, 4096) > extra


def test_receipt_replay_is_idempotent_and_a_conflicting_request_is_unpriced(
    tmp_path: Path,
) -> None:
    path = tmp_path / "expenses.jsonl"
    ledger = ExpenseLedger(path)
    reply = replace(model_reply(), raw_usage={"route": "openai"})

    first = ledger.record("run-1", "agent-1", reply, request_id="run-1:1")
    assert ledger.record("run-1", "agent-1", reply, request_id="run-1:1") == first
    assert first["cost_usd"] is not None

    conflict = ledger.record("run-2", "agent-2", reply, request_id="run-2:1")
    assert conflict["request_id"] == "run-2:1"
    assert conflict["response_id"] == reply.id
    assert conflict["cost_usd"] is None
    assert conflict["unpriced_reason"] == "provider response ID already used by another request"
    assert ExpenseLedger(path).record("run-2", "agent-2", reply, request_id="run-2:1") == conflict
    assert ledger.summary()["calls"] == 2
    assert ledger.summary()["complete_cost_usd"] is None
    assert ledger.summary(run_id="run-1")["complete_cost_usd"] == first["cost_usd"]
    assert ledger.summary(run_id="run-2")["unpriced_calls"] == 1

    other_route = replace(reply, raw_usage={"route": "openrouter", "cost": "0.021"})
    assert ledger.record("run-3", "agent-2", other_route, request_id="run-3:1")[
        "cost_usd"
    ] == "0.021"
    assert ledger.summary(agent_id="agent-2")["calls"] == 2


@pytest.mark.parametrize(
    ("first_route", "next_route"),
    [(None, "openai"), ("openai", None), (None, None), ("openai", "openai")],
)
@pytest.mark.parametrize("request_id", [None, "request"])
def test_receipt_replay_across_a_route_change_keeps_other_runs_unpriced(
    tmp_path: Path, first_route: str | None, next_route: str | None, request_id: str | None,
) -> None:
    path = tmp_path / "expenses.jsonl"
    initial = replace(model_reply(), raw_usage={"route": first_route} if first_route else None)
    replay = replace(initial, raw_usage={"route": next_route} if next_route else None)
    first = ExpenseLedger(path).record("first", "agent", initial, request_id)
    ledger = ExpenseLedger(path)

    assert ledger.record("first", "agent", replay, request_id) == first
    conflict = ledger.record("second", "agent", replay, request_id)
    assert conflict["run_id"] == "second"
    assert conflict["cost_usd"] is None
    assert ledger.record("second", "agent", replay, request_id) == conflict
    assert ledger.summary()["calls"] == 2
    assert ledger.summary()["unpriced_calls"] == 1


def test_route_less_receipt_cannot_choose_between_two_providers(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    reply = model_reply()
    for raw_usage in ({"route": "openai"}, {"route": "openrouter", "cost": "0.021"}):
        row = ledger.record("run", "agent", replace(reply, raw_usage=raw_usage), "request")
        assert row["cost_usd"] is not None

    conflict = ledger.record("run", "agent", reply, "request")
    assert conflict["cost_usd"] is None
    assert ledger.record("run", "agent", reply, "request") == conflict
    assert ledger.summary()["calls"] == 3
    assert ledger.summary()["complete_cost_usd"] is None


def test_cached_records_and_summaries_do_not_share_mutable_values(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    reply = replace(model_reply(), raw_usage={"nested": {"input_tokens": 100}})
    row = ledger.record("run", "agent", reply, "run:1")
    cost = row["cost_usd"]

    assert reply.raw_usage is not None
    reply.raw_usage["nested"]["input_tokens"] = 0
    row["raw_usage"]["nested"]["input_tokens"] = 1
    ledger.records()[0]["raw_usage"]["nested"]["input_tokens"] = 2
    ledger.summary()["total_usd"] = "0"
    request = ledger.record_for_request("run", "run:1")
    assert request is not None
    request["raw_usage"]["nested"]["input_tokens"] = 3

    assert ledger.records()[0]["raw_usage"]["nested"]["input_tokens"] == 100
    assert ledger.summary()["total_usd"] == cost
    assert ledger.record_for_request("other-run", "run:1") is None


def test_external_expenses_refresh_indexes_and_corruption_requires_repair(tmp_path: Path) -> None:
    path = tmp_path / "expenses.jsonl"
    ledger = ExpenseLedger(path)
    ledger.record("run-1", "agent", model_reply(), "run-1:1")
    first = path.read_bytes()
    ExpenseLedger(path).record("run-2", "agent", model_reply("resp-2"), "run-2:1")
    assert ledger.summary(agent_id="agent")["calls"] == 2
    assert ledger.record_for_request("run-2", "run-2:1") is not None

    complete = path.read_bytes()
    path.write_bytes(b"!" + complete[1:])
    with pytest.raises(LogCorruptionError, match="Corrupt record"):
        ledger.summary()
    with pytest.raises(LogCorruptionError, match="Corrupt record"):
        ledger.record("run-3", "agent", model_reply("resp-3"), "run-3:1")
    assert path.read_bytes() == b"!" + complete[1:]

    replacement = tmp_path / "replacement.jsonl"
    replacement.write_bytes(first)
    replacement.replace(path)
    assert ledger.summary()["calls"] == 1
    assert ledger.record_for_request("run-2", "run-2:1") is None
    path.unlink()
    assert ledger.summary()["calls"] == 0


def test_recent_records_limit_keeps_saved_order_and_returns_copies(tmp_path: Path) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    for index in range(3):
        reply = replace(model_reply(str(index)), raw_usage={"nested": {"index": index}})
        ledger.record("run", "agent", reply)

    rows = ledger.recent_records(2)
    assert [row["response_id"] for row in rows] == ["1", "2"]
    rows[0]["raw_usage"]["nested"]["index"] = 99
    assert ledger.recent_records(10)[1]["raw_usage"]["nested"]["index"] == 1
    assert ledger.recent_records(0) == []


def test_eight_agent_reads_use_one_ledger_read(tmp_path: Path, monkeypatch) -> None:
    from metacognitron.core import ledger as ledger_module

    path = tmp_path / "expenses.jsonl"
    ExpenseLedger(path).record("previous", "agent-0", model_reply())
    read_calls = 0
    read_records = ledger_module.read_records

    def counted_read(target: Path):
        nonlocal read_calls
        read_calls += 1
        return read_records(target)

    monkeypatch.setattr(ledger_module, "read_records", counted_read)
    ledger = ExpenseLedger(path)
    for index in range(8):
        agent = f"agent-{index}"
        run = f"run-{index}"
        store = RunStore(tmp_path / run)
        for number in range(3):
            request_id = f"{run}:{number}"
            store.append("model_request", {"request_id": request_id, "model": "gpt-6-luna"})
            reply = model_reply(response_id=request_id)
            ledger.record(run, agent, reply, request_id)
            ledger.record(run, agent, reply, request_id)
        ledger.recover_requests(store, run, agent)
        ledger.recover_requests(store, run, agent)

    for _ in range(20):
        assert ledger.summary()["calls"] == 25
        for index in range(8):
            assert ledger.summary(agent_id=f"agent-{index}")["calls"] == 3 + (index == 0)
            assert ledger.summary(run_id=f"run-{index}")["calls"] == 3
            assert ledger.summary(agent_id=f"agent-{index}", run_id=f"run-{index}")["calls"] == 3
    assert read_calls == 1
