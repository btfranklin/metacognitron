from pathlib import Path

import pytest

from metacognitron.core import ExpenseLedger, RunStore
from metacognitron.core.jsonl import LogCorruptionError


@pytest.mark.parametrize("damage", [b'{"unfinished":', b'{"finished":true}', b"\xf0\x9f"])
@pytest.mark.parametrize("kind", ["events", "expenses"])
def test_incomplete_final_record_blocks_reads_and_appends_without_erasing_evidence(
    tmp_path: Path, kind: str, damage: bytes
) -> None:
    store = RunStore(tmp_path / "run")
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    if kind == "events":
        store.append("started", {"id": "first"})
        target = store.events_path
    else:
        ledger.record_unknown("run", "agent", "first", "gpt-6-luna", "interrupted")
        target = ledger.path
    with target.open("ab") as stream:
        stream.write(damage)
    original = target.read_bytes()

    with pytest.raises(LogCorruptionError, match="Incomplete final record"):
        store.events() if kind == "events" else ledger.summary()
    with pytest.raises(LogCorruptionError, match="Incomplete final record"):
        if kind == "events":
            store.append("must_not_append", {})
        else:
            ledger.record_unknown("run", "agent", "second", "gpt-6-luna", "interrupted")

    assert target.read_bytes() == original


@pytest.mark.parametrize("damage", [b"not json\n", b"[]\n", b"\xff\n"])
def test_earlier_corrupt_record_is_distinct_from_an_incomplete_tail(
    tmp_path: Path, damage: bytes
) -> None:
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    original = damage + b'{"later":"complete"}\n'
    ledger.path.write_bytes(original)

    with pytest.raises(LogCorruptionError, match="Corrupt record.*line 1"):
        ledger.records()

    assert ledger.path.read_bytes() == original


def test_recovery_cannot_ignore_a_damaged_expense_record(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "run")
    store.append("model_request", {"request_id": "run:1", "model": "gpt-6-luna"})
    ledger = ExpenseLedger(tmp_path / "expenses.jsonl")
    damaged = b'{"request_id":"run:1","cost_usd":'
    ledger.path.write_bytes(damaged)

    with pytest.raises(LogCorruptionError, match="Incomplete final record"):
        ledger.recover_requests(store, "run", "agent")

    assert ledger.path.read_bytes() == damaged
    assert len(store.events()) == 1


def test_event_index_rebuilds_after_external_changes_only(tmp_path, monkeypatch):
    import metacognitron.core.store as storage

    store = RunStore(tmp_path)
    store.append("initial", {})
    other = RunStore(tmp_path)
    other.append("tool_action_completed", {"name": "test", "call_id": "1"})
    reads = 0
    read = storage.read_records

    def counted(path):
        nonlocal reads
        reads += 1
        return read(path)

    monkeypatch.setattr(storage, "read_records", counted)
    for seq in range(2, 32):
        assert store.append("model_request", {"text": "x" * 1000})["seq"] == seq
        store.save_checkpoint({"event_position": store.event_count})
        assert store.action_records()[0]["call_id"] == "1"
    assert reads == 1
    with store.events_path.open("r+b") as stream:
        stream.write(b"!")
    with pytest.raises(LogCorruptionError):
        store.append("must_not_append", {})
