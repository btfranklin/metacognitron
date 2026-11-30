"""Run the synthetic paired benchmark with the project's configured provider."""

import asyncio
import json

import tiktoken

from metacognitron.core.benchmark import LIMITS, TRIALS, run_benchmark
from metacognitron.core.providers.openai import OpenAIProvider
from metacognitron.swarm.settings import Settings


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
        root=settings.state_dir / "evaluations",
    )
    print(json.dumps(report.to_dict(), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
