"""Replay individual saved OpenAI requests offline. Never execute recorded tools."""

import argparse
import asyncio
import json
import re
import tempfile
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from metacognitron.core import Engine, Limits, ModelRequest, RunLimitError, RunStore
from metacognitron.core.models import ToolCall
from metacognitron.core.progress import ProgressWatch
from metacognitron.core.providers.openai import OpenAIProvider
from metacognitron.core.tokenizer import tokenizer_cached
from metacognitron.swarm.budget import BudgetedProvider
from metacognitron.team import Settings, Swarm


class ReplayEngine(Engine):
    """Freeze history and restore just the latest tool output and resource notice."""

    frozen: ModelRequest
    funds: Decimal
    resources: tuple[int, float]

    def _model_request(self) -> ModelRequest:
        return self.frozen

    def _remaining_funds(self) -> tuple[Decimal, str]:
        return self.funds, "team"

    def _resources(self) -> tuple[int, float]:
        return self.resources


def replay(path: Path, swarm: Swarm) -> dict:
    spec = json.loads((path / "trial.json").read_text())
    if not spec["model"].startswith("gpt-"):
        raise ValueError("This replay needs direct OpenAI pricing.")
    pricing = BudgetedProvider(swarm, OpenAIProvider, "agent", "run")
    engine = ReplayEngine(
        "run",
        "agent",
        "",
        pricing,
        RunStore(swarm.settings.state_dir / "run"),
        swarm.ledger,
        limits=Limits(context_tokens=spec["context"], output_tokens=spec["output"]),
        model=spec["model"],
    )
    history: dict[str, ProgressWatch] = defaultdict(ProgressWatch)
    calls: dict[tuple[str, str], ToolCall] = {}
    counts: Counter[str] = Counter()
    warnings = []
    restored_chars = []
    with (path / "timeline.jsonl").open() as stream:
        for event in map(json.loads, stream):
            data = event["payload"]
            kind, agent = event["kind"], event["agent"]
            watch = history[agent]
            if kind == "model_reply":
                if len(data["calls"]) != 1:
                    watch.reset()
                for raw in data["calls"]:
                    calls[agent, raw["id"]] = ToolCall(**raw)
            if kind == "steering":
                watch.reset()
            if kind != "model_request":
                continue
            items = data["input"]
            outputs = [i for i in items if i.get("type") == "function_call_output"]
            if not outputs:
                continue
            if len(outputs) != 1:
                counts["skipped_batch"] += 1
                watch.reset()
                continue
            entry = outputs[0]
            call = calls[agent, entry["call_id"]]
            header, _, body = entry["output"].partition("\n")
            ref = header.removeprefix("Saved complete result: ")
            run = data["request_id"].split(":")[0]
            if not re.fullmatch("[a-f0-9-]{32,36}", run):
                raise ValueError("Invalid recorded run ID")
            root = path / "state" / "runs" / run
            if not (root / "artifacts").is_dir():
                raise ValueError("Missing recorded artifacts")
            text = RunStore(root).read_artifact(ref, limit=None)
            empty = bool(text) and body == "\n[Read the saved result for the remaining text.]"
            artifact = call.name == "read_artifact"
            counts["observations"] += 1
            counts["artifact_reads"] += artifact
            counts["empty_before"] += empty
            counts["empty_reads_before"] += artifact and empty

            watch.observe(call, text)
            if watch.pending:
                counts["detected"] += 1
            engine._progress = watch
            engine.tail = [i for i in items if "type" in i]
            engine._tool_definitions = data["tools"]
            engine.frozen = ModelRequest(
                data["instructions"], items, data["tools"], spec["output"], spec["model"]
            )
            notice = next(
                (
                    i
                    for i in items
                    if i.get("role") == "developer"
                    and "Allowance including this turn" in i["content"]
                ),
                None,
            )
            original = ModelRequest(
                data["instructions"], items, data["tools"], data["max_output_tokens"], spec["model"]
            )
            if notice:
                items.remove(notice)
            engine.done = False
            result = engine._fit_observation(call.id, text)
            if not result.startswith(header + "\n"):
                raise ValueError("Changed artifact reference")
            visible = result[len(header) + 1 :]
            shown = visible.removesuffix("\n[Read the saved result for the remaining text.]")
            if text and not (shown and text.startswith(shown)):
                counts["empty_after"] += 1
            elif empty:
                counts["recovered"] += 1
                counts["recovered_reads"] += artifact
                if artifact:
                    restored_chars.append(len(shown))
            if notice:
                match = re.search(
                    r"calls left (\d+), seconds left (\d+), available USD ([.\d]+)\.",
                    notice["content"],
                )
                if not match:
                    raise ValueError("Unrecognized resource notice")
                engine.resources = int(match[1]), float(match[2])
                engine.funds = Decimal(match[3])
            else:
                # Without a recorded balance the old request's approved quote is a lower bound.
                counts["missing_allowance"] += 1
                engine.resources = 1, 0
                engine.funds, _ = pricing.reservation(original)
            try:
                req = engine._request(dispatch=True)
            except RunLimitError:
                counts["blocked"] += 1
            else:
                amount, _ = pricing.reservation(req)
                if amount > engine.funds or engine.request_token_estimate(req) > spec["context"]:
                    raise ValueError("Replayed request exceeded limits")
                counts["fitted"] += 1
                if warning := engine._consume_warning(req):
                    warnings.append(
                        dict(
                            phase=event["phase"],
                            call=event["call"],
                            agent=agent,
                            reason=warning,
                            tool=call.name,
                        )
                    )
            watch.pending = None
    return dict(
        trial=path.name,
        task=spec["workload"],
        profile=spec["profile"],
        counts=dict(counts),
        recovered_chars=restored_chars,
        warnings=warnings,
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilots", type=Path, nargs="+")
    args = parser.parse_args()
    if not tokenizer_cached():
        raise SystemExit("Verified offline tokenizer required.")
    with tempfile.TemporaryDirectory(prefix="metacognitron-replay-") as folder:
        scratch = Path(folder)
        swarm = Swarm(Settings(scratch / "workspace", scratch / "state"), None)
        try:
            for pilot in args.pilots:
                results = [replay(p, swarm) for p in sorted(pilot.glob("trial-*"))]
                if not results:
                    raise ValueError(f"No recorded trials at {pilot}")
                print(json.dumps(dict(pilot=pilot.name, results=results)), flush=True)
        finally:
            await swarm.close()


if __name__ == "__main__":
    asyncio.run(main())
