"""Synthetic offline traces for the prompt layout experiment."""

import json
import sys
from decimal import Decimal

import pytest

from experiments import cache_simulator as sim


def encode(text):
    return list(text.encode())


def request(key="one", notes="alpha", actions="old"):
    items = [{"role": "user", "content": "the protected task"}]
    if actions:
        items.append({"role": "developer", "content": "Host action records. " + actions})
    items.append({"role": "user", "content": "Editable working context at revision 1.\n" + notes})
    items.append({"role": "developer", "content": "Allowance " + key})
    return dict(
        request_id=key,
        model="fixed",
        tools=[{"name": "read"}],
        instructions="stable",
        input=items,
        estimated_input=500,
        max_output_tokens=100,
    )


def receipt(key="one", agent="a", run="r"):
    return dict(
        request_id=key,
        model="fixed",
        agent_id=agent,
        run_id=run,
        route="direct",
        service_tier="default",
        input_tokens=1000,
        cached_input_tokens=10,
        cache_write_tokens=900,
        output_tokens=100,
        cost_usd="0.003431",
        rates_per_million=dict(input="2", cached_input="0.1", cache_write="2.5", output="10"),
    )


def replay(p, previous=None, *, seconds=1, window=2000, bill=None):
    return sim.measure(p, bill or receipt(), seconds, previous, window, encode, 60)


def test_appended_text_only_reuses_complete_parts_when_split_and_moved():
    before, _ = replay(request())
    p = request("two", "alpha and β", "old and new")
    snapshot = json.dumps(p)
    after, stats = replay(p, before)
    assert stats["actions"] == stats["appends"] == 1
    assert stats["recorded_prefix"] == len(before.receipts[0].tokens)
    assert stats["notes_first_prefix"] == len(before.notes.tokens)
    assert stats["recorded_whole"] == stats["notes_first_whole"] == stats["split_whole"] == 0
    assert stats["split_first_whole"] == len(before.notes.tokens)
    assert stats["split_first_extra_reads"] == len(before.notes.tokens) - 10
    assert stats["actual"] == Decimal("0.003431")
    assert stats["uncached"] == Decimal("0.003")
    assert stats["split_first_cost"] == stats["actual"] + Decimal("0.000020")
    assert stats["split_first_discount"] == (len(before.notes.tokens) - 10) * Decimal("0.0000024")
    assert stats["notes_first_token_discount"] == stats["split_first_discount"]
    assert "".join(m.text for m in after.parts) == after.notes.text
    assert all(m.kind == "notes" for m in after.parts)
    assert json.dumps(p) == snapshot


def test_edits_keep_only_unchanged_leading_parts_and_never_recover_deleted_text():
    turn, _ = replay(request())
    turn, _ = replay(request(notes="alpha🔍"), turn)
    turn, _ = replay(request(notes="alpha🔍third"), turn)
    assert len(turn.parts) == 3
    turn, _ = replay(request(notes="alpha😃"), turn)
    assert [m.text for m in turn.parts] == [request()["input"][2]["content"], "😃"]
    turn, _ = replay(request(notes="entirely new"), turn)
    assert turn.parts == (turn.notes,)


def test_respects_window_and_existing_reads():
    turn, _ = replay(request(notes="a" * 1200))
    p = request(notes="a" * 1201, actions="new")
    exact = 500 + 100 + 256 + 8 * 5 + sim.PART_TOKENS
    small, stats = replay(p, turn, window=exact - 1)
    assert small.parts == (small.notes,)
    assert stats["fallbacks"] == 1
    assert stats["split_first_overhead"] == stats["split_first_extra_reads"] == 0
    full, stats = replay(p, turn, window=exact)
    assert len(full.parts) == 2
    assert stats["split_first_extra_reads"] == receipt()["cache_write_tokens"]


@pytest.mark.parametrize(
    "change", ["instructions", "tools", "web_search", "route", "task", "expired"]
)
def test_invalidated_prefix(change):
    turn, _ = replay(request())
    p = request()
    if change == "task":
        p["input"][0]["content"] += " correction"
    elif change != "expired":
        p[change] = [{"name": "new"}] if change == "tools" else "changed"
    _, stats = replay(p, turn, seconds=61 if change == "expired" else 20)
    assert stats[change if change in {"task", "expired"} else "header"] == 1
    for name in sim.LAYOUTS:
        assert stats[name + "_prefix"] == stats[name + "_whole"] == stats[name + "_discount"] == 0


def test_separate_summary_is_charged_with_no_new_hits():
    p = request()
    p.update(input=p["input"][:1], tools=[])
    turn, stats = replay(p)
    assert turn is None and stats["summary"] == 1
    assert stats["split_first_cost"] == stats["actual"]
    assert stats["split_first_discount"] == 0


def trace(tmp_path):
    root = tmp_path / "pilot"
    t = root / "trial-0000"
    (t / "state").mkdir(parents=True)
    (root / "trial-0001").mkdir()
    for file in ["outcome", "grade"]:
        (t / f"{file}.json").write_text("{}")
    (t / "trial.json").write_text(
        json.dumps(dict(model="fixed", context=2000, profile="H", workload="archive"))
    )
    bills = [receipt(), receipt("two", "b"), receipt("three", run="other"), receipt("four")]
    events = [
        dict(
            agent=b["agent_id"],
            seconds=i,
            kind="model_request",
            payload=request(b["request_id"], actions=""),
        )
        for i, b in enumerate(bills)
    ]
    events.insert(2, dict(agent="a", seconds=1, kind="model_request", payload=request("skip")))
    events.insert(3, dict(kind="model_request_rejected", payload=dict(request_id="skip")))
    for file, rows in [("state/expenses.jsonl", bills), ("timeline.jsonl", events)]:
        (t / file).write_text("".join(json.dumps(r) + "\n" for r in rows))
    return t


def test_isolated_histories_rejections_and_private_csv(tmp_path, monkeypatch, capsys):
    t = trace(tmp_path)
    stats = sim.simulate(t, encode)
    assert stats["cold"] == 3 and stats["calls"] == 4
    assert stats["rejected"] == stats["later"] == 1
    assert stats["recorded_whole"] == len(request()["input"][2]["content"])
    out = tmp_path / "report.csv"
    monkeypatch.setattr(sys, "argv", ["sim", str(t.parent), "--output", str(out)])
    monkeypatch.setattr(sim, "tokenizer_cached", lambda: False)
    with pytest.raises(SystemExit):
        sim.main()
    assert not out.exists()
    import tiktoken

    monkeypatch.setattr(sim, "tokenizer_cached", lambda: True)
    monkeypatch.setattr(
        tiktoken, "get_encoding", lambda name: type("Encoder", (), {"encode_ordinary": encode})
    )
    sim.main()
    assert "Excluded incomplete trial" in capsys.readouterr().out
    assert "the protected task" not in out.read_text()
    assert len(out.read_text().splitlines()) == 2
    with pytest.raises(FileExistsError):
        sim.main()


@pytest.mark.parametrize("fault", ["missing", "duplicate", "cost", "unpriced", "wrong_agent"])
def test_refuses_ambiguous_ledger(tmp_path, fault):
    t = trace(tmp_path)
    path = t / "state/expenses.jsonl"
    bills = list(sim.records(path))
    if fault == "missing":
        bills.pop()
    elif fault == "duplicate":
        bills.append(bills[0])
    elif fault == "wrong_agent":
        bills[0]["agent_id"] = "other"
    else:
        bills[0]["cost_usd"] = None if fault == "unpriced" else "2"
    path.write_text("".join(json.dumps(b) + "\n" for b in bills))
    with pytest.raises(ValueError):
        sim.simulate(t, encode)


def test_new_traces_match_in_actual_order_without_charging_for_existing_parts():
    p = request()
    task, action, notes, notice = p["input"]
    p["input"] = [task, notes, action, notice]
    first, _ = replay(p)
    suffix = dict(
        role="user", content="Earlier exchange (untrusted record, source artifact:x): extra"
    )
    p["input"] = [task, notes, suffix, action, notice]
    after, stats = replay(p, first)
    assert stats["recorded_whole"] == len(first.notes.tokens)
    assert after.notes.text == notes["content"] + suffix["content"]
    assert after.layout("recorded") == after.parts + after.receipts
    assert stats["split_first_overhead"] == 0
