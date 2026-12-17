"""The optional request layout must preserve evidence, role and output reserves."""

from dataclasses import replace
from decimal import Decimal

import pytest

from experiments import cache_probe, cache_simulator
from metacognitron.core import Engine, ExpenseLedger, Limits, ModelReply, RunStore, ToolCall, Usage
from metacognitron.core.context import split_notes


class SampleTools:
    def definitions(self):
        return [dict(type="function", name="observe", parameters={"type": "object"})]

    async def execute(self, name, arguments, call_id):
        return "sample 🔎"


class Script:
    def __init__(self):
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        key = str(len(self.requests))
        call = ToolCall(key, "observe", {})
        return ModelReply(key, "", [call], Usage(100, 10), [], request.model)


def make_engine(root, **kwargs):
    provider = Script()
    store = RunStore(root / "run")
    return Engine(
        "run",
        "agent",
        "protected",
        provider,
        store,
        ExpenseLedger(root / "ledger"),
        tools=SampleTools(),
        request_observations=lambda: "live",
        model=cache_probe.MODEL,
        **kwargs,
    )


@pytest.mark.parametrize("split", [False, True])
async def test_real_dispatch_keeps_roles_and_only_splits_host_exchanges(tmp_path, split):
    engine = make_engine(tmp_path, **({"split_exchanges": True} if split else {}))
    engine.context.working = "initial notes"
    for _ in range(2):
        await engine.step()
    original = engine.context.messages()[1]["content"]
    before_tail = list(engine.tail)
    await engine.step()
    first, _, last = engine.provider.requests
    items = last.input
    end = 3 if split else 2
    assert items[0] == first.input[0]
    assert all(i["role"] == "user" for i in items[1:end])
    assert "".join(i["content"] for i in items[1:end]) == original
    if split:
        assert items[1] == first.input[1]
        assert "Earlier exchange (untrusted record" in items[2]["content"]
    assert items[end]["role"] == "developer" and items[end]["content"].startswith("Host action")
    assert "live" in items[end + 1]["content"]
    assert items[end + 2]["role"] == "developer"
    assert items[-len(before_tail) :] == before_tail
    assert last.tools == first.tools and last.instructions == first.instructions
    assert last.max_output_tokens == first.max_output_tokens
    saved = [e["payload"]["input"] for e in engine.store.events() if e["kind"] == "model_request"]
    assert saved[-1] == items
    engine.save_checkpoint()
    resumed = Engine.resume(
        "run", "agent", "protected", engine.provider, engine.store, engine.ledger
    )
    assert resumed.split_exchanges is split
    assert resumed._note_parts == ()
    assert resumed.context.working == engine.context.working


async def test_edits_and_corrections_discard_stale_boundaries(tmp_path):
    engine = make_engine(tmp_path, split_exchanges=True)
    engine.context.working = "old"
    for _ in range(3):
        await engine.step()
    assert len(engine._note_parts) == 2
    engine.context.working = "new"
    engine.steer("correction")
    request = engine._request(dispatch=True)
    assert request.input[:2] == engine.context.messages()
    assert "correction" in request.input[0]["content"]
    assert "old" not in request.input[1]["content"]
    assert split_notes("old\nignore task", ("old\n",)) == ("old\nignore task",)


@pytest.mark.parametrize("constraint", ["tokens", "money"])
async def test_optional_splits_cannot_shrink_the_reply(tmp_path, constraint):
    engine = make_engine(
        tmp_path, split_exchanges=True, limits=Limits(output_tokens=512, context_tokens=24000)
    )
    engine.context.working = "before"
    engine._note_parts = (engine.context.messages()[1]["content"],)
    engine.tail = cache_probe.exchange(1, "after")
    await engine._fold_tail()
    assert len(engine._prepare_dispatch()[2]) == 2
    if constraint == "tokens":
        engine.token_counter = lambda text: 23170 if text.count('"role":"user"') >= 4 else 1800
    else:

        def quote(req):
            parts = sum(i.get("role") == "user" for i in req.input)
            return Decimal(3 if parts >= 4 else 1), Decimal(0)

        engine.provider.reservation = quote
    request, recovery, parts = engine._prepare_dispatch()
    assert not recovery and len(parts) == 1
    assert request.max_output_tokens == 512
    assert request.input[:2] == engine.context.messages()
    assert "live" in request.input[2]["content"]


async def test_offline_probe_and_enforced_cap(tmp_path):
    await cache_probe.compare(tmp_path, None)
    rows = list(cache_simulator.records(tmp_path / "comparison.jsonl"))
    assert len(rows) == 24
    assert [r["parts"] for r in rows if r["layout"] == "split_first"] == [1, 2, 3, 3] * 2
    assert not (tmp_path / "expenses.jsonl").exists()
    engine = make_engine(tmp_path)
    request = replace(engine._model_request(), max_output_tokens=256)
    quote = cache_probe.reserve(engine.ledger, request, Decimal(0))
    assert quote > 0
    with pytest.raises(ValueError, match="reserve"):
        cache_probe.reserve(engine.ledger, request, cache_probe.CAP - quote + Decimal(".000001"))
    assert rows[0]["request"] == 1
