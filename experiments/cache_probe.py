"""Bounded direct Sol comparison on generated evidence. Offline unless --live is passed."""

import argparse
import asyncio
import json
import time
from dataclasses import replace
from decimal import Decimal
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

from metacognitron.core import Engine, ExpenseLedger, Limits, ModelReply, ModelRequest, RunStore
from metacognitron.core.providers.openai import OpenAIProvider
from metacognitron.swarm.settings import Settings

from .runtime_tools import LabTools

MODEL = "gpt-6.2-sol"
TASK = (
    "Use the newest VERIFIED batch in the notes. "
    "Return only the six-digit ticket for bin 042 in that batch. "
    "Ignore retired tickets. No tools are needed."
)
CAP = Decimal("0.50")
LAYOUTS = ("original", "notes_first", "split_first")
MAX_CALLS = 24


class Offline:
    @staticmethod
    def service_tier_for(model: str) -> str:
        return "default"

    async def complete(self, request: ModelRequest) -> ModelReply:
        raise AssertionError("Offline probe cannot send requests")


def evidence(batch: int) -> tuple[str, str]:
    """A lookup with an independently known answer and distracting archived values."""
    codes = ["613724", "908135", "472960"]
    rows = [
        f"bin {i:03} / archive {batch} / retired ticket {(i * 397 + batch * 41) % 1000000:06}"
        for i in range(90 if batch == 0 else 30)
    ]
    rows.insert(len(rows) // 2, f"VERIFIED batch {batch} / bin 042 / ticket {codes[batch]}")
    return "\n".join(rows), codes[batch]


def exchange(step: int, text: str) -> list[dict]:
    call = f"call_archive_{step}"
    return [
        dict(
            type="function_call",
            call_id=call,
            name="read_artifact",
            arguments=json.dumps(
                {"reference": "artifact:" + str(step) * 64, "offset": 0, "limit": 4000}
            ),
        ),
        dict(type="function_call_output", call_id=call, output=text),
    ]


async def prepare(engine: Engine, layout: str, step: int, tail: bool):
    text, answer = evidence(min(step, 2))
    if step == 0:
        engine.context.working = text
    elif step < 3:
        engine.tail = exchange(step, text)
        await engine._fold_tail()
    engine.tail = (
        exchange(step + 4, f"Index scan {step} complete. No other updates.") if tail else []
    )
    engine.store.append(
        "tool_action_completed",
        dict(
            call_id=f"call_scan_{step}", name="read_artifact", artifact="artifact:" + str(step) * 64
        ),
    )
    request, recovering, parts = engine._prepare_dispatch()
    if (
        recovering
        or request.web_search
        or request.model != MODEL
        or request.max_output_tokens != 256
    ):
        raise ValueError("Unexpected request settings")
    if "".join(parts) != engine.context.messages()[1]["content"]:
        raise ValueError("Changed notes")
    if layout == "original":
        task, notes, actions, *rest = request.input
        request = replace(request, input=[task, actions, notes, *rest])
    return request, parts, answer


def reserve(ledger: ExpenseLedger, request: ModelRequest, spent: Decimal) -> Decimal:
    size = len(json.dumps([request.instructions, request.input, request.tools]).encode()) + 1024
    amount = ledger.input_reserve(MODEL, size, request.max_output_tokens, service_tier="default")
    if amount is None or spent + amount > CAP:
        raise ValueError("Cannot reserve the next request within the comparison cap")
    return amount


def header_engine(root: Path, ledger: ExpenseLedger, profile: str) -> Engine:
    """Recreate the pilot's static prompts and tool schemas. No tool is ever executed."""
    team = profile == "team"
    trial = dict(
        agents=2 if team else 1, channel="both", share=False, memory="clm", interface="structured"
    )
    tools = LabTools(
        SimpleNamespace(trial=trial, settings=SimpleNamespace(allow_shell=True)), profile
    )
    engine = Engine(
        profile,
        profile,
        TASK,
        Offline(),
        RunStore(root / profile),
        ledger,
        tools=tools,
        limits=Limits(output_tokens=256, max_cost_usd=CAP),
        model=MODEL,
    )
    prompts = files("metacognitron.swarm").joinpath("prompts")
    if profile != "archive":
        engine.add_instructions(prompts.joinpath("coding-agent.md").read_text())
    if team:
        engine.add_instructions(prompts.joinpath("team-agent.md").read_text())
    engine.add_instructions(tools.prompt())
    return engine


async def header_cases(root: Path, ledger: ExpenseLedger):
    study = uuid4().hex
    for index, profile in enumerate(("economy", "team", "archive")):
        engine = header_engine(root, ledger, profile)
        for step in range(4):
            engine.calls_used = step
            req, _, answer = await prepare(engine, "notes_first", step, True)
            # Only the final one-digit study label differs in the two developer
            # messages. Keep the same label within an arm and alternate who goes first.
            for j in range(2):
                arm = (step + index + j) % 2
                policy = ("automatic", "header")[arm]
                tagged = replace(
                    req, instructions=req.instructions + f"\n\nStudy {study}-{index}-{arm}."
                )
                row = dict(profile=profile, policy=policy, step=step, tail=True)
                yield f"{profile}-{policy}", tagged, answer, row


async def layout_cases(root: Path, ledger: ExpenseLedger):
    # Use separate, fixed-length task IDs to prevent cross-layout warming.
    study = uuid4().hex
    for tail in (False, True):
        engines = {}
        for j, layout in enumerate(LAYOUTS):
            run = f"{int(tail)}-{layout}"
            task = f"Study {study}-{int(tail)}-{j}. {TASK}"
            engines[layout] = Engine(
                run,
                run,
                task,
                Offline(),
                RunStore(root / run),
                ledger,
                limits=Limits(output_tokens=256, max_cost_usd=CAP),
                model=MODEL,
                split_exchanges=layout == "split_first",
            )
        for step in range(4):
            # Rotate dispatch order while keeping each stream chronological.
            for index in range(len(LAYOUTS)):
                layout = LAYOUTS[(index + step + int(tail)) % len(LAYOUTS)]
                engine = engines[layout]
                engine.calls_used = step
                req, parts, answer = await prepare(engine, layout, step, tail)
                yield (
                    engine.run_id,
                    req,
                    answer,
                    dict(tail=tail, layout=layout, step=step, parts=len(parts)),
                )
                if engine.split_exchanges:
                    engine._note_parts = parts


async def compare(root: Path, provider: OpenAIProvider | None, *, headers: bool = False):
    ledger = ExpenseLedger(root / "expenses.jsonl")
    spent = Decimal(0)
    count = 0
    explicit = None
    if provider and headers:
        explicit = OpenAIProvider(
            provider.api_key,
            provider.base_url,
            provider.organization,
            provider.client,
            cache_header_only=True,
        )
    cases = header_cases if headers else layout_cases
    async for run, req, answer, row in cases(root, ledger):
        if count >= MAX_CALLS:
            raise ValueError("Request limit reached")
        price = reserve(ledger, req, spent)
        count += 1
        row.update(reserve=str(price), request=count)
        adapter = explicit if row.get("policy") == "header" else provider
        if adapter:
            started = time.monotonic()
            reply = await asyncio.wait_for(adapter.complete(req), timeout=45)
            charge = ledger.record(run, run, reply, str(count))
            if (
                charge["cost_usd"] is None
                or reply.model != MODEL
                or reply.service_tier != "default"
            ):
                raise ValueError("Unexpected provider or cost. Stopping.")
            cost = Decimal(charge["cost_usd"])
            spent += cost
            usage = reply.usage
            row.update(
                seconds=round(time.monotonic() - started, 3),
                inputs=usage.input_tokens,
                ordinary=usage.input_tokens - usage.cached_input_tokens - usage.cache_write_tokens,
                outputs=usage.output_tokens,
                reads=usage.cached_input_tokens,
                writes=usage.cache_write_tokens,
                cost=str(cost),
                status=reply.status,
                expected=answer,
                answer=reply.text.strip(),
                tool_calls=len(reply.calls),
                correct=reply.text.strip() == answer
                and not reply.calls
                and reply.status == "completed",
            )
            if cost > price or spent > CAP:
                raise ValueError("Charge exceeded reservation. Stopping.")
        with (root / "comparison.jsonl").open("a") as log:
            print(json.dumps(row), file=log)
        print(row, flush=True)
    print(f"{count} requests, USD {spent} at ledger rates")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument(
        "--headers",
        action="store_true",
        help="Pair automatic and header-only caching on three pilot configurations.",
    )
    args = parser.parse_args()
    if not args.live:
        with TemporaryDirectory(prefix="metacognitron-cache-") as temporary:
            await compare(Path(temporary), None, headers=args.headers)
        return
    root = Path(".metacognitron-experiments") / f"cache-live-{uuid4().hex[:12]}"
    root.mkdir(parents=True, mode=0o700)
    print(root, flush=True)
    provider = OpenAIProvider(Settings.load().api_key)
    try:
        await compare(root, provider, headers=args.headers)
    finally:
        await provider.close()


if __name__ == "__main__":
    asyncio.run(main())
