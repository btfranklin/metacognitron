# Metacognitron

![Metacognitron banner](https://raw.githubusercontent.com/btfranklin/metacognitron/main/.github/social%20preview/metacognitron_social_preview.jpg "Metacognitron")

[![Build Status](https://github.com/btfranklin/metacognitron/actions/workflows/python-package.yml/badge.svg)](https://github.com/btfranklin/metacognitron/actions/workflows/python-package.yml) [![Python versions](https://img.shields.io/pypi/pyversions/metacognitron.svg)](https://pypi.org/project/metacognitron/)

Metacognitron is a Python library for agents that choose what to carry into their next model request. An agent can revise its working notes and retrieve earlier tool results by reference. The harness keeps the original task, user corrections, tool results, and expense records. A team can also share findings and delegate work.

Metacognitron adapts the technique of letting an agent edit the working context
that it receives on its next model call. The technique comes from Rulin Shao
et al. (2026). [Context Language Models](https://arxiv.org/abs/2609.37725)

See [who controls working context](https://github.com/btfranklin/metacognitron/blob/main/docs/context-ownership.md) for the division of responsibility between the agent, harness and application.

## Install

Use Python 3.14 or later. Install the published package with pip.

```sh
python -m pip install metacognitron
```

To install from a local checkout, replace the package name with the path to the checkout.

```sh
python -m pip install /path/to/metacognitron
```

The Python library runs in your process. The optional [coding workbench](https://github.com/btfranklin/metacognitron/blob/main/docs/workbench.md) adds an HTTP service and a 3D interface.

## Run one agent

The example sends a task to OpenAI. Set `OPENAI_API_KEY` before you run it. The host chooses the provider, model, and storage directory. Each new run needs its own ID and directory.

```python
import asyncio
import os
from pathlib import Path
from uuid import uuid4

from metacognitron import Engine, ExpenseLedger, Limits, OpenAIProvider, RunStore


async def main():
    state = Path(".metacognitron")
    run_id = uuid4().hex
    provider = OpenAIProvider(api_key=os.environ["OPENAI_API_KEY"])
    try:
        agent = Engine(
            run_id=run_id,
            agent_id="editor",
            task="Give two possible endings for a story about a missing star.",
            model="gpt-6.2-sol",
            provider=provider,
            store=RunStore(state / "runs" / run_id),
            ledger=ExpenseLedger(state / "expenses.jsonl"),
            limits=Limits(max_calls=6),
        )
        print(await agent.run())
    finally:
        await provider.close()


asyncio.run(main())
```

Pass `completion_validator=` to check a proposed final answer. The callback receives the answer text. Return `None` to accept it or a reason string to request a correction within the remaining run budget. A validator exception stops the run. Supply the same validator when you resume an unfinished run.

Use `await agent.step()` when your application controls individual turns. Use `Engine.resume(...)` with the same run ID, agent ID, store, ledger, and tools to load a checkpoint. Wait for each call to `step()` or `run()` to finish before you start another call on the same engine. Resume uses the saved limits. You can supply stricter limits. For an unfinished checkpoint without saved limits, supply the original limits. Supply the original completion guard and validator if the unfinished run used them. The time limit counts active turns. Inspect stopped runs before retrying. Requests and tool outputs can contain private data. Choose a storage directory with the same access controls as the source data.

## Limit OpenAI cache writes

For direct OpenAI models that support [explicit prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching),
pass `cache_header_only=True` to `OpenAIProvider`. This lets the provider reuse
the initial instructions and tools while keeping changing notes and tool
results out of cache writes. Automatic caching remains the default.
For a team, use `Settings(..., openai_cache_header_only=True)` or set
`METACOGNITRON_OPENAI_CACHE_HEADER_ONLY=true` when using `Settings.load()`.
Google and OpenRouter routes ignore this setting.

## Enable hosted web search

Set `web_search=True` when you create an `Engine` to let the agent search the web.
For the example above, change the task to
`"Search for IANA's Example Domains page and cite its stated purpose."`
and add `web_search=True,` to the engine arguments.
The agent decides when to search. The default is off. A checkpoint retains this setting.
Pass `web_search=False` to `Engine.resume` to turn it off.

Use a search-capable model with `OpenAIProvider` or with
`ChatCompletionsProvider("openrouter", api_key, client)`. For OpenRouter, use a
qualified model ID such as `openai/gpt-6.2-sol`.
The direct Google Chat adapter does not support hosted search.

Use `reply.web_search` after `await agent.step()` to inspect the provider's search
records and citations. When you use `await agent.run()`, these records are also in
the `web_search` field of each saved `model_reply` event. The answer is still a string.
Use the cited URLs to show clickable sources with the answer. An empty list means
the provider supplied no search evidence for that reply.

For a multi-turn task, the agent calls `request_web_search` with a query. The harness
checks the budget for one hosted search on the next model call. Other calls need
only the model budget. The request for search uses a model turn. With `max_calls=1`,
the harness offers hosted search directly and checks the full cost before that call.

The search reserve covers the tool fee and the tokens the provider can add. The
expense ledger uses the OpenRouter receipt or the estimated OpenAI charge.
See [OpenAI web search](https://developers.openai.com/api/docs/guides/tools-web-search)
and [OpenRouter web search](https://openrouter.ai/docs/guides/features/server-tools/web-search).

## Supply application tools

Pass a `ToolSet` as `tools=` to the engine. Its `definitions()` method returns the function schemas the model can see. Its asynchronous `execute(name, arguments, call_id)` method validates the request, performs the action, and returns the result. The harness supplies the context and artifact tools. Give each application tool a distinct name.

For example, a note reader can expose only notes the user selected.

```python
from metacognitron import ToolRejectedError


class NoteReader:
    def __init__(self, notes: dict[str, str]):
        self.notes = notes

    def definitions(self):
        return [{
            "type": "function",
            "name": "read_note",
            "description": "Read one approved note by its title.",
            "parameters": {
                "type": "object",
                "properties": {"title": {"type": "string"}},
                "required": ["title"],
                "additionalProperties": False,
            },
            "strict": True,
        }]

    async def execute(self, name, arguments, call_id):
        title = arguments.get("title")
        if name != "read_note" or not isinstance(title, str) or title not in self.notes:
            raise ToolRejectedError("Select an approved note.")
        return self.notes[title]
```

Raise `ToolRejectedError` only when the action had no external effect. If an action fails with an uncertain outcome, the harness records it and stops. To supply a different model service, implement the `Provider` interface with an asynchronous `complete(ModelRequest)` method that returns a `ModelReply`.

## Run a team

This function uses the same note reader. It gives each agent access to approved notes and the shared team tools. Call it from an async application. Give each independent team its own state directory.

```python
import os
from pathlib import Path

from metacognitron.team import ModelRoutes, Settings, Swarm


async def compare_notes(root: Path, notes: dict[str, str]):
    settings = Settings(
        workspace=root / "workspace",
        state_dir=root / "team-state",
        api_key=os.environ["OPENAI_API_KEY"],
    )
    team = Swarm(
        settings,
        ModelRoutes(settings),
        tools_for_agent=lambda agent_id: NoteReader(notes),
    )
    try:
        lead = team.create_agent("Editor", "Coordinator")
        outcome = await team.run_task(
            lead["id"], "Compare the notes titled Alpha and Beta. Cite each by title."
        )
        if outcome.status != "completed":
            raise RuntimeError(outcome.error or outcome.status)
        return outcome.output
    finally:
        await team.close()
```

`await team.run_task(...)` returns a frozen `RunResult` from `metacognitron.team`.
Use `outcome.run_id` to identify this assignment, even after the agent starts another one.
Use `outcome.usage` for the lead and `outcome.mission_usage` for the lead and all workers.
Each `UsageSummary` includes request counts, token counts, and cost in US dollars.
The `cost_usd` property returns a `Decimal` or `None` if any charge is unknown.
In that case, use `known_cost_usd` and `unpriced_calls` to inspect the partial total.
Optional workbench summaries have a separate budget.

The team saves agent identities, assignments, and shared notes between tasks. Use `team.send_user_message(agent_id, text)` to continue a completed assignment with its remaining budget. Use `run_task` to start a new assignment. Read `team.get_agent(agent_id)` for a fresh snapshot. The factory supplies tools for each new or resumed run, including delegated work. Omitting the factory enables the built-in coding workspace tools. See the [workbench guide](https://github.com/btfranklin/metacognitron/blob/main/docs/workbench.md#delegated-workers) for worker model selection and provider settings.

## Develop

```sh
pdm install -G workbench
pdm run check
pdm build
```

The Python check uses Perfect Doc, Ruff, mypy, and pytest. Install Perfect Doc on the host. See the [workbench guide](https://github.com/btfranklin/metacognitron/blob/main/docs/workbench.md) for browser setup and checks, the [implementation guide](https://github.com/btfranklin/metacognitron/blob/main/docs/implementation.md) for recovery and storage, and the [evaluation guide](https://github.com/btfranklin/metacognitron/blob/main/docs/evaluation.md) for benchmark use.

The offline Hypothesis tests generate sequences of context edits, restarts, team assignments, and budget reservations. They use scripted providers and a fresh temporary workspace for each example. Run them separately with `pdm run pytest tests/test_stateful.py --hypothesis-show-statistics`. Hypothesis reduces a failure to a short sequence of steps and saves examples locally in `.hypothesis/` for the next run.
