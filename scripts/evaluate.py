"""Run the synthetic paired benchmark with the project's configured provider."""

import asyncio
import json
from pathlib import Path

import tiktoken

from clm.benchmark import LIMITS, TRIALS, run_benchmark
from clm.providers.openai import OpenAIProvider
from clm_swarm.settings import Settings


async def main() -> None:
    settings = Settings.load()
    # This live command can download the tokenizer before any paid request.
    tiktoken.get_encoding("o200k_base")
    ceiling = LIMITS.max_cost_usd * TRIALS * 3
    print(f"Model: {settings.model}. Nine runs; configured aggregate ceiling: ${ceiling}.")
    report = await run_benchmark(
        provider_factory=lambda: OpenAIProvider(
            settings.api_key, settings.base_url, settings.organization
        ),
        model=settings.model,
        root=Path(".clm/evaluations"),
    )
    print(json.dumps(report.to_dict(), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
