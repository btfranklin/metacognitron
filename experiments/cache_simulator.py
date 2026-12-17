"""Read saved research traces and compare prompt layouts without a provider or tools."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from metacognitron.core.context import EXCHANGE_PREFIX
from metacognitron.core.tokenizer import tokenizer_cached

Encode = Callable[[str], list[int]]
MILLION = Decimal(1_000_000)
LAYOUTS = ("recorded", "notes_first", "split", "split_first")
# A segment is a hypothetical text part of the existing untrusted user message.
# It never gains a new role. Count its framing even if none of it is reused.
PART_TOKENS = 8


@dataclass(frozen=True)
class Message:
    kind: str
    text: str
    tokens: list[int]


@dataclass(frozen=True)
class Turn:
    header: str
    task: str
    receipts: tuple[Message, ...]
    notes: Message
    parts: tuple[Message, ...]
    seconds: float
    cacheable: int
    fell_back: bool
    recorded: tuple[Message, ...]
    overhead: int

    def layout(self, name: str) -> tuple[Message, ...]:
        if name == "recorded":
            return self.recorded
        notes = self.parts if name.startswith("split") else (self.notes,)
        if name.endswith("first"):
            return notes + self.receipts
        return self.receipts + notes


def segment(notes: Message, previous: tuple[Message, ...], encode: Encode) -> tuple[Message, ...]:
    """Retain only complete matching parts. Never look ahead to a future edit."""
    offset = 0
    parts = []
    for part in previous:
        if not notes.text.startswith(part.text, offset):
            break
        parts.append(part)
        offset += len(part.text)
    if not parts:
        return (notes,)
    if suffix := notes.text[offset:]:
        parts.append(Message("notes", suffix, encode(suffix)))
    return tuple(parts)


def match(left: tuple[Message, ...], right: tuple[Message, ...]) -> tuple[int, int]:
    """Count tokens up to complete boundaries and up to the first differing token."""
    whole = 0
    for a, b in zip(left, right):
        if a.kind != b.kind:
            break
        if a.text != b.text:
            shared = 0
            for x, y in zip(a.tokens, b.tokens):
                if x != y:
                    break
                shared += 1
            return whole, whole + shared
        whole += len(a.tokens)
    return whole, whole


def extra_tokens(notes: Message, parts: tuple[Message, ...]) -> int:
    retokenized = sum(len(part.tokens) for part in parts) - len(notes.tokens)
    return PART_TOKENS * (len(parts) - 1) + max(0, retokenized)


def make_turn(p, bill, seconds, previous, window, encode):
    items = p["input"]
    if not items or items[0].get("role") != "user":
        raise ValueError("Missing task in recorded request")
    # A separate automatic summary has only one user message. Charge it unchanged.
    if len(items) == 1 and not p["tools"]:
        return None
    # Old pilots put receipts first. New ones may have several user messages
    # for notes, then receipts. Stop before dynamic observations and the tool tail.
    recorded: list[Message] = []
    fragments: list[Message] = []
    receipts: tuple[Message, ...] = ()
    for item in items[1:]:
        role, text = item.get("role"), item.get("content")
        if not isinstance(text, str):
            break
        if role == "developer" and text.startswith("Host action records.") and not receipts:
            receipts = (Message("actions", text, encode(text)),)
            recorded.extend(receipts)
        elif role == "user" and (
            (
                not fragments
                and text.startswith(
                    (
                        "Editable working context at revision ",
                        "Read-only working context at revision ",
                    )
                )
            )
            or (fragments and text.lstrip("\n").startswith(EXCHANGE_PREFIX))
        ):
            fragments.append(Message("notes", text, encode(text)))
            recorded.append(fragments[-1])
        else:
            break
    if not fragments:
        raise ValueError("Missing or unrecognized notes in recorded request")
    notes = fragments[0]
    if len(fragments) > 1:
        body = "".join(part.text for part in fragments)
        notes = Message("notes", body, encode(body))
    existing = extra_tokens(notes, tuple(fragments))
    # Preserve schema order. Different model or tool settings invalidate the entire prefix.
    header = json.dumps(
        [
            bill["route"],
            bill["model"],
            bill["service_tier"],
            p["model"],
            p.get("route"),
            p.get("web_search", False),
            p["tools"],
            p["instructions"],
        ],
        ensure_ascii=False,
    )
    parts = segment(notes, previous.parts if previous else (), encode)
    framing = 256 + 8 * (len(items) + len(p["tools"]))
    available = window - framing - p["estimated_input"] - p["max_output_tokens"]
    # Encoding pieces separately can also change tokenization at their edges.
    overhead = max(0, extra_tokens(notes, parts) - existing)
    fell_back = overhead > max(0, available)
    if fell_back:
        parts = (notes,)
    return Turn(
        header,
        items[0]["content"],
        receipts,
        notes,
        parts,
        seconds,
        bill["cached_input_tokens"] + bill["cache_write_tokens"],
        fell_back,
        tuple(recorded),
        0 if fell_back else overhead,
    )


def divergence(before: Turn, after: Turn, ttl: float) -> str:
    if not 0 <= after.seconds - before.seconds < ttl:
        return "expired"
    if before.header != after.header:
        return "header"
    if before.task != after.task:
        return "task"
    if before.receipts != after.receipts:
        return "actions"
    if before.notes != after.notes:
        return "notes"
    return "later"


def measure(p, bill, seconds, previous, window, encode, ttl):
    """Keep historical usage fixed, converting only eligible writes into reads."""
    rates = {key: Decimal(str(value)) for key, value in bill["rates_per_million"].items()}
    reads, writes = bill["cached_input_tokens"], bill["cache_write_tokens"]
    inputs, outputs = bill["input_tokens"], bill["output_tokens"]
    fresh = inputs - reads - writes
    if min(fresh, reads, writes, outputs) < 0 or p["model"] != bill["model"]:
        raise ValueError("Inconsistent model or token counts")
    ordinary = inputs * rates["input"] + outputs * rates["output"]
    premium = writes * (rates["cache_write"] - rates["input"])
    discount = reads * (rates["input"] - rates["cached_input"])
    actual = ordinary + premium - discount
    if actual / MILLION != Decimal(bill["cost_usd"]):
        raise ValueError("Historical rates do not reproduce the ledger charge")
    turn = make_turn(p, bill, seconds, previous, window, encode)
    first = "summary" if turn is None else "cold"
    if previous and turn:
        first = divergence(previous, turn, ttl)
    row = dict(
        calls=1,
        read_calls=int(reads > 0),
        fallbacks=int(turn is not None and turn.fell_back),
        appends=int(
            bool(
                turn
                and previous
                and first in ("actions", "notes")
                and turn.notes.text != previous.notes.text
                and turn.notes.text.startswith(previous.notes.text)
            )
        ),
        inputs=inputs,
        reads=reads,
        writes=writes,
        outputs=outputs,
        actual=actual / MILLION,
        uncached=ordinary / MILLION,
        **{first: 1},
    )
    for layout in LAYOUTS:
        whole = partial = overhead = eligible = token_eligible = 0
        if turn and layout.startswith("split"):
            overhead = turn.overhead
        if turn and previous and first in ("actions", "notes", "later"):
            whole, partial = match(previous.layout(layout), turn.layout(layout))
            # Allow for overlap with every billed read, even if the read was in
            # the header. No simulated read can exceed previously cached input.
            limit = min(previous.cacheable, turn.cacheable)
            eligible = max(0, min(whole, limit) - reads)
            token_eligible = max(0, min(partial, limit) - reads)
        row[layout + "_whole"] = whole
        row[layout + "_prefix"] = partial
        row[layout + "_extra_reads"] = eligible
        row[layout + "_overhead"] = overhead
        row[layout + "_cost"] = (actual + overhead * rates["cache_write"]) / MILLION
        unit = (rates["cache_write"] - rates["cached_input"]) / MILLION
        row[layout + "_discount"] = eligible * unit
        row[layout + "_token_discount"] = token_eligible * unit
    return turn, row


def records(path: Path) -> Iterator[dict]:
    with path.open() as stream:
        for line in stream:
            yield json.loads(line)


def simulate(trial: Path, encode: Encode, ttl: float = 1800) -> dict:
    spec = json.loads((trial / "trial.json").read_text())
    ledger: dict[str, dict] = {}
    for bill in records(trial / "state/expenses.jsonl"):
        key = bill["request_id"]
        if key in ledger or bill["cost_usd"] is None:
            raise ValueError(f"Duplicate or unpriced receipt in {trial.name}")
        ledger[key] = bill
    events = trial / "timeline.jsonl"
    rejected = {
        e["payload"]["request_id"] for e in records(events) if e["kind"] == "model_request_rejected"
    }
    history: dict[tuple, Turn | None] = {}
    totals: Counter = Counter()
    for event in records(events):
        if event["kind"] != "model_request":
            continue
        p = event["payload"]
        key = p["request_id"]
        if key in rejected:
            totals["rejected"] += 1
            continue
        if key not in ledger:
            raise ValueError(f"Missing or reused receipt in {trial.name}")
        bill = ledger.pop(key)
        if event["agent"] != bill["agent_id"] or spec["model"] != bill["model"]:
            raise ValueError(f"Missing or mismatched receipt in {trial.name}")
        stream = (bill["agent_id"], bill["run_id"])
        turn, row = measure(
            p, bill, event["seconds"], history.get(stream), spec["context"], encode, ttl
        )
        history[stream] = turn
        totals.update(row)
    if ledger or not totals["calls"]:
        raise ValueError(f"Unmatched ledger or empty trial in {trial.name}")
    return dict(
        pilot=trial.parent.name,
        trial=trial.name,
        model=spec["model"],
        workload=spec["workload"],
        profile=spec["profile"],
        **totals,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilots", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, help="New CSV file with per-trial measurements")
    parser.add_argument("--ttl", type=int, default=1800, help="Maximum gap in seconds")
    args = parser.parse_args()
    if args.ttl <= 0 or len(set(p.resolve() for p in args.pilots)) != len(args.pilots):
        parser.error("Use a positive TTL and distinct pilot directories.")
    if not tokenizer_cached():
        parser.error("Missing verified local o200k_base tokenizer. No download attempted.")
    import tiktoken

    encode = tiktoken.get_encoding("o200k_base").encode_ordinary
    rows = []
    for root in args.pilots:
        trials = sorted(root.glob("trial-*"))
        if not trials:
            parser.error(f"No trials in {root}")
        for trial in trials:
            if not (trial / "grade.json").is_file() or not (trial / "outcome.json").is_file():
                print("Excluded incomplete trial", root.name, trial.name)
                continue
            rows.append(simulate(trial, encode, args.ttl))
    if not rows:
        parser.error("No graded trials")
    if args.output:
        fields = list(dict.fromkeys(k for row in rows for k in row))
        with args.output.open("x", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, restval=0)
            writer.writeheader()
            writer.writerows(rows)
    for model in sorted({row["model"] for row in rows}):
        stats: Counter = Counter()
        for row in rows:
            if row["model"] == model:
                stats.update({k: v for k, v in row.items() if not isinstance(v, str)})
        print(model, stats["calls"], "priced calls,", stats["inputs"], "input tokens")
        print(f"Measured USD {stats['actual']:.4f}   Uncached USD {stats['uncached']:.4f}")
        print(
            f"Recorded reads {stats['reads']}   Writes {stats['writes']}   "
            f"Skipped splits {stats['fallbacks']}"
        )
        print("Modeled USD keeps observed reads and converts eligible writes to reads.")
        print(
            "Layout           Whole tokens  Prefix tokens     Whole at 0% / 25% / 100%"
            "   Prefix at 25%"
        )
        for name in LAYOUTS:
            cost, saving = stats[name + "_cost"], stats[name + "_discount"]
            print(
                f"{name:15} {stats[name + '_whole']:13} {stats[name + '_prefix']:14}"
                f"    {cost:.4f} / {cost - saving / 4:.4f} / {cost - saving:.4f}"
                f"   {cost - stats[name + '_token_discount'] / 4:.4f}"
            )


if __name__ == "__main__":
    main()
