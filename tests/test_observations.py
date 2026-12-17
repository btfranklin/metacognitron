"""Finite property checks for tool-result fitting and short action sequences."""

import json
from dataclasses import asdict
from itertools import product
from pathlib import Path

import pytest

from metacognitron.core import Engine, ExpenseLedger, Limits, ModelReply, RunStore, ToolCall, Usage
from metacognitron.core.observations import fit_preview
from metacognitron.core.progress import ProgressWatch


@pytest.mark.parametrize("ceiling", [256, 1024, 4096, 8192])
def test_preview_preserves_exact_prefix_and_reply_floor(ceiling):
    ref = "artifact:" + "f" * 64
    header = f"Saved complete result: {ref}\n"
    more = "\n[Read the saved result for the remaining text.]"
    minimum = min(1024, ceiling)

    def size(value):
        return len(json.dumps(value, ensure_ascii=False).encode())

    # A byte-counting tokenizer provides an independent, monotone size oracle.
    for unit, length, spare in product(
        ["a", "🐍", "漢", '"', "\n", "\\"],
        [0, 1, 17, 1023, 1024, 1025, 12000, 12001],
        [0, 1, 4, 19, 256, 1024, 4096, 65536],
    ):
        text = unit * length
        capacity = size(header + more) + minimum + spare

        def remaining(candidate):
            return capacity - size(candidate)

        output = fit_preview(text, ref, remaining, ceiling, minimum)
        assert output.startswith(header)
        assert size(output) + minimum <= capacity
        body = output[len(header) :]
        if body.startswith("[No preview space"):
            assert text and size(header + text[0] + more) + minimum > capacity
            assert "Read the saved result" not in body
        else:
            visible = body.removesuffix(more)
            assert text.startswith(visible)
            assert len(visible) <= 12000
            assert body.endswith(more) == (len(visible) < length)
            if text:
                assert visible
            if length <= 1024 and size(header + text) + minimum <= capacity:
                assert visible == text


def test_short_read_sequences_match_independent_pattern_oracle():
    # Distinct observations include the same path changing and a second path
    # with the same contents. A write breaks both repeats and alternating pairs.
    for sequence in product("abc!", repeat=6):
        watch = ProgressWatch([])
        warnings = []
        for index, code in enumerate(sequence):
            call = ToolCall(
                str(index),
                "write_file" if code == "!" else "read_file",
                {"path": "second" if code == "c" else "first"},
            )
            watch.observe(call, "new" if code == "b" else "original")
            if watch.pending:
                warnings.append(index)
                watch.warned = True
                watch.pending = None
        stream = "".join(sequence)
        expected = [
            end
            for end in range(2, 6)
            if stream[end] != "!"
            and stream[end - 2 : end + 1] == stream[end] * 3
            and (end == 2 or stream[end - 3] != stream[end])
        ]
        if "!" not in stream and stream[:2] * 3 == stream and stream[0] != stream[1]:
            expected.append(5)
        assert warnings == expected, stream


def test_shell_inspection_across_artifact_and_checkpoint():
    watch = ProgressWatch([])
    first = "\n".join(f"evidence {i}" for i in range(12))
    watch.observe(ToolCall("1", "run_command", {"command": "ls; cat file"}), first)
    watch.observe(ToolCall("2", "read_artifact", {"reference": "artifact:x"}), first)
    state = json.dumps(asdict(watch))
    assert "evidence" not in state and "ls; cat" not in state
    watch = ProgressWatch.restore(json.loads(state))
    watch.observe(ToolCall("3", "run_command", {"command": "cat file; ls -a"}), first + "\n.")
    assert watch.pending == "repeated_inspection"


def test_different_pages_short_results_and_mutations_do_not_warn():
    watch = ProgressWatch([])
    for i in range(12):
        watch.observe(ToolCall(str(i), "read_artifact", {"offset": i}), "same")
        assert not watch.pending
    for i in range(12):
        watch.observe(ToolCall(str(i), "run_command", {"command": f"echo {i}"}), "exit 0")
        assert not watch.pending
    for i in range(12):
        watch.observe(ToolCall(str(i), "custom_write", {}), "done")
        assert not watch.pending


class Script:
    def __init__(self, call):
        self.call = call
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        i = str(len(self.requests))
        return ModelReply(i, "", [self.call(i)], Usage(20, 10), [], request.model)


@pytest.mark.parametrize("steer", [False, True])
async def test_checkpoint_preserves_warning_until_new_instructions(tmp_path: Path, steer):
    store = RunStore(tmp_path / "run")
    ref = store.save_artifact("unmodified")
    provider = Script(lambda i: ToolCall(i, "read_artifact", {"reference": ref}))
    args = ("run", "agent", "Inspect", provider, store, ExpenseLedger(tmp_path / "cost"))
    engine = Engine(*args)
    for _ in range(3):
        await engine.step()
    await engine.checkpoint()
    engine = Engine.resume(*args)
    if steer:
        engine.steer("Double-check this evidence.")
    await engine.step()
    assert ("Repeated inspection" in str(provider.requests[-1].input)) == (not steer)
    assert engine.calls_used == 4


async def test_rejected_edit_warning_preserves_stop_limit(tmp_path):
    provider = Script(lambda i: ToolCall(i, "edit_context", {"expected_revision": -1}))
    engine = Engine(
        "run",
        "agent",
        "Task",
        provider,
        RunStore(tmp_path / "run"),
        ExpenseLedger(tmp_path / "cost"),
        limits=Limits(max_invalid_edits=3),
    )
    for _ in range(3):
        await engine.step()
    assert "Recent edits failed" in str(provider.requests[2].input)
    assert engine.done and engine.stop_reason == "Invalid context edit limit reached."


async def test_replay_fits_original_quote_without_invoking_provider(tmp_path):
    from experiments.replay import replay
    from metacognitron.team import Settings, Swarm

    run = "a" * 32
    trial = tmp_path / "trial"
    store = RunStore(trial / "state" / "runs" / run)
    text = "Important evidence " * 120
    ref = store.save_artifact(text)
    spec = {
        "context": 6000,
        "output": 4096,
        "model": "gpt-6.2-sol",
        "workload": "archive",
        "profile": "D",
    }
    (trial / "trial.json").write_text(json.dumps(spec))
    events = []
    for i in range(3):
        key = str(i)
        fields = {"agent": "reader", "call": i, "phase": 1}
        args = {"reference": ref, "offset": 0, "limit": len(text)}
        call = {"id": key, "name": "read_artifact", "arguments": args}
        events.append(dict(fields, kind="model_reply", payload={"calls": [call]}))
        items = [
            {"role": "user", "content": "task"},
            {
                "type": "function_call",
                "call_id": key,
                "name": "read_artifact",
                "arguments": json.dumps(args),
            },
            {
                "type": "function_call_output",
                "call_id": key,
                "output": (
                    f"Saved complete result: {ref}\n\n"
                    "[Read the saved result for the remaining text.]"
                ),
            },
        ]
        request = dict(
            input=items,
            tools=[],
            instructions="Read.",
            max_output_tokens=4096,
            request_id=f"{run}:{i}",
        )
        events.append(dict(fields, kind="model_request", payload=request))
    timeline = trial / "timeline.jsonl"
    original = "".join(json.dumps(e) + "\n" for e in events)
    timeline.write_text(original)
    swarm = Swarm(Settings(tmp_path / "workspace", tmp_path / "state"), None)
    try:
        report = replay(trial, swarm)
        assert report["counts"]["recovered_reads"] == report["counts"]["fitted"] == 3
        assert report["counts"]["missing_allowance"] == 3
        assert len(report["warnings"]) == 1
        assert timeline.read_text() == original
        assert store.read_artifact(ref) == text
        assert swarm.ledger.summary()["calls"] == 0
    finally:
        await swarm.close()


def test_identical_artifact_page_across_different_limits_and_intervening_reads():
    watch = ProgressWatch()
    for i, limit in enumerate([2200, 1600, 1500]):
        if i:
            watch.observe(ToolCall(f"other-{i}", "read_file", {"path": str(i)}), "other")
        watch.observe(
            ToolCall(str(i), "read_artifact", {"reference": "artifact:x", "limit": limit}),
            "unchanged evidence" * 24,
        )
        if i < 2:
            assert watch.pending is None
    assert watch.pending == "repeated_inspection"


def test_increasing_artifact_limit_with_new_information_is_progress():
    watch = ProgressWatch()
    for i in range(1, 9):
        watch.observe(
            ToolCall(str(i), "read_artifact", {"reference": "artifact:x", "limit": i * 100}),
            "a" * (i * 100),
        )
        assert watch.pending is None
