# Coding workbench

## Run

Use Python 3.14 or later, PDM, and Node.js with npm. The local build was checked with
Python 3.14.8 and Node.js 26.10.0.

On a new checkout:

```sh
pdm install -G workbench
npm --prefix web ci
npm --prefix web exec playwright install chromium
npm --prefix web run build
cp .env.example .env
```

Set provider keys in the environment or in `.env`. You can also set `METACOGNITRON_ENV_FILE`
to an existing credential file. To read more than one file, separate paths with the OS
path separator (`:` on macOS and Linux). The first file that contains a key supplies its
value. The service reads the keys without copying them into run state.

```sh
pdm run serve
```

When a provider key is available, the server checks the local tokenizer cache.
If necessary, it downloads the public `o200k_base` data from OpenAI and verifies
the checksum. This download sends no task data or API key. Set `TIKTOKEN_CACHE_DIR`
to an empty string in the shell to disable the download and cache. If there is no
verified data, each UTF-8 byte counts as one token. This can stop tasks early.

Open [the local app](http://127.0.0.1:8765). Select **Choose workspace** to set the
directory for file tools. Enter a task and select **Review task**. You can change
the lead agent name before you start. Use **New agent** to add an agent manually.
The task form lists models that can use the configured provider keys.
You can lower the model-call or cost limit for that run. A paused task keeps its
model, search permission, and limits. Use **Message** to steer the task. Pause takes
effect at a model or tool boundary.

Select **Hosted web search** in the task form to let the agent search through a
supported route. On a multi-turn task, the agent requests search for one subsequent
model call. Only that call needs the search reserve. With a one-call limit, the
workbench checks the search reserve before the only call. If the run or team budget
cannot cover the reserve, the workbench stops before sending the request.

When the provider reports a completed action or returns citations,
a light pulse goes from the teal gateway to the agent. Select a recorded source
at the gateway to open its page. The expense log includes the search charge.

## Open a task link

[Open the workbench](http://127.0.0.1:8765/) to write your own task. To prepare a demo,
add `?task=` and the URL-encoded assignment. For example, open the
[Antikythera simulation](http://127.0.0.1:8765/?task=Build%20a%20full%20working%20simulation%20of%20the%20Antikythera%20mechanism)
or [write a short story](http://127.0.0.1:8765/?task=Write%20a%20short%20story%20about%20a%20radio%20operator%20who%20receives%20tomorrow%27s%20news.).

Review or edit the task, check the agent and run limits, then select **Start task**.
If there are no agents, this creates one coordinator. Its default name is **Task lead**.
The coordinator can work alone, use available agents, or create workers. The agent
that creates a worker chooses a short name that describes the job.
The link supplies only the task text. All links use the same workspace and saved
history. Keep private information out of URLs because browsers and servers can log them.

For the Antikythera demo, use a clean workspace. A large file can exceed the
default limit of 4,096 output tokens. To give the agents more room, start the
workbench with these settings and select `openai/gpt-6.2-sol` for the lead agent.

```sh
METACOGNITRON_CONTEXT_TOKENS=65536 METACOGNITRON_OUTPUT_TOKENS=12288 pdm run serve
```

This command keeps the configured cost limits. The service reserves the full output
allowance before each call. A higher allowance can leave less budget for later calls.
The expense log records usage for each agent. A delegated task has its own run limit.
The team limit applies to all agents together.

## Follow a mission

**Orbit** shows one assignment and its workers. Select the task title to change
missions. The alert beside the title tells you if another mission needs attention.
Use **Team** to select an agent or add one. You can drag the view left or right.
The rotation control stops the view. It does not pause an agent.

Select an agent or its label to see its current action, working context, and
recent messages to the team. Select a change to inspect the saved text.
The crystal shape shows the role. The color shows the model family. For example,
OpenAI models use green, Google models use blue, and Anthropic models use coral.
A lighter shade indicates a higher model tier within that family. The gold ring
shows your selection. The model name appears next to the role. For Auto Code,
the name and color show the last model that replied, if available.
Open **Details** for the task, result, costs, full context, and artifacts.

Each object in the center column represents one saved note. A stream of light
connects the agent to the note when the server confirms a new note or an edit.
Select an object to highlight it and read the full note. The panel shows new
revisions as they arrive. An edit keeps the original note key. Use **Add note**
to create an entry with a different key. The column dims notes from other missions. You can
still select them. Select **Shared notes** to open the full project board.

The **Mission journal** shows up to three recent changes. Select an entry to
inspect its record. **History** includes earlier assignments. Select a mission
and filter by agent or event type. Select **All events** for individual model
calls and tool operations. Load older records to extend the filter.

**Evidence** shows the selected run. Use **Cross-section** to inspect its layers.
Select an arrow to open a record at the evidence desk. A link shows where the
harness found matching text or a URL. Select **Before edit** to see what changed.
Use **Pin** to hold the view during updates. Select **Orbit** or press Escape to
return to the team.

## Optional summaries

By default, the workbench describes recorded events without a model call.
In **Settings**, select **Mission summaries** to enable summaries for the
selected mission. Choose a fixed model and a separate limit in US dollars.
The provider receives short excerpts of the assignment, actions, notes, and
results. Check that you can share this information with that provider.

While you watch the mission, the service can request a new summary after a
significant change, at most once every 30 seconds. Select the numbered links
beside **AI summary** to inspect the cited events. A citation identifies a
record. Check the record before you rely on the interpretation.

If the summary is unavailable, the workbench shows recorded activity.
An unknown cost stops further summary calls. **Settings** → **Expenses** shows
summary costs separately. Summary requests do not use the agent budget.

## Team controls

Agents see the current team and assigned work in each request. They can assign useful parts
to available peers, exchange messages, and share findings. Existing agents are used before
new workers are created. An assignment, message, or result sends a pulse between the two agents
and shows a short excerpt in the orbit view. Select the excerpt to inspect the full transfer.
A coordinator waits for its workers and checks their results.
A message within the same task can let a completed agent continue under its existing limits.
Idle agents need an assignment. Paused and cancelled tasks do not start from peer messages.

Each worker receives the user corrections for its assignment, including those that its
coordinator received before it assigned the work. For a large worker result, the
coordinator receives a preview and a reference to the complete report.

If an agent starts a new assignment while you compose a message or send a control,
the workbench reports the change. Check the new task before you send another request.
The default time limit is 30 minutes of active work per run. Pauses, time offline,
and idle time after completion do not use the allowance. A follow-up uses the
remaining time, calls, and funds.

Use workspace settings to select an existing project and enable shell commands.
Stop all tasks before you change these settings. To continue a task, restore its
original workspace and shell permission. Start a new task if the saved run has no
workspace settings or if you want to use different settings.
File tools stay in the selected workspace and reject credential files and symbolic links.
Search can scan files larger than the read limit. Check the result for skipped
files and truncated matches before you conclude that the text is absent.
Shell commands run with the local user's permissions. They do not run in an OS sandbox.

## Model selection

Set `METACOGNITRON_MODEL` to the worker model for the service. By default, each run uses that model
for every turn.
OpenAI and Google workers use their direct keys when present. Use `GEMINI_API_KEY`
or `GOOGLE_API_KEY` for Google. An absent direct key selects the same model through
OpenRouter. A failed direct call stops the run.

| Policy | Behavior |
|---|---|
| `fixed` | Use `METACOGNITRON_MODEL` on each turn. |
| `auto-code` | Let OpenRouter select and serve the worker from its coding pool. |

Auto Code uses the highest input and output price limits from the configured candidate
pool and rejects per-request fees. To restrict Auto Code to specific model IDs, set
`METACOGNITRON_AUTO_CODE_MODELS`. OpenRouter can reject a restricted pool when it has no eligible
coding model. The expense log identifies worker calls, routes, and
served models. See the [routing comparison](routing-evaluation.md).

### Delegated workers

The harness selects a fixed model when an agent creates a worker. By default,
it considers the current-generation models in the packaged YAML model catalog.
Set `METACOGNITRON_CANDIDATES` to select a subset. OpenAI and Gemini models use direct
keys when available. The other catalog models use OpenRouter.
Set `METACOGNITRON_MODEL_CATALOG` to supply a replacement catalog with the same structure.
Each model profile must include `use_when`, `context_tokens`, `search_routes`, `evidence`,
and a quoted `reviewed_on` date. Set `search_routes` to the supported subset of
`[openai, openrouter]`. Use `[]` if the model does not support hosted search.
`METACOGNITRON_GOOGLE_SELECTOR_MODEL` sets the priced Gemini model for Google-only selection.

The harness checks each candidate against the full first request and the available
budget. The context limit in **Details** includes the model’s catalog limit.
The harness calls a selector when two or more models qualify. It sends the assignment
and the eligible profiles to OpenAI Decisions, OpenRouter Jev, or Gemini, in that order
of key availability. It uses the lowest estimated first-turn cost among the models the
selector approves. The selection is charged to the parent run. The worker keeps its
model for later tasks. The agent inspector shows the model.

## Components

| Location | Responsibility |
|---|---|
| `src/metacognitron/core` | Request reconstruction, context edits, validation, saved outputs, checkpoints, and expenses |
| `src/metacognitron/core/providers/openai.py` | Stateless OpenAI Responses API requests |
| `src/metacognitron/core/evaluation.py` | Paired append, fixed-summary, and model-directed trials with explicit scoring thresholds |
| `src/metacognitron/swarm` | Coding tools, task scheduling, agent exchanges, shared context, and local HTTP API |
| `web` | Polygonal agent forms, inner lights, plasma selection, interaction links, and user controls |
| `tests` | Provider-independent checks, mocked HTTP calls, tools, scheduling, and evaluation tests |

Each model request uses the current working context. The host retains user instructions,
original outputs, and action outcomes. An edit cannot change those records.
The direct OpenAI provider uses `store=false` and disables automatic truncation. It does not use a saved
server conversation to restore discarded history.

## State and expenses

The service saves local state in `.metacognitron/`:

```text
swarm.sqlite                    agents, shared context, UI events, and workspace settings
expenses.jsonl                  agent token use, rate source, and estimated cost
summary-expenses.jsonl          separate charges for optional summaries
runs/<run-id>/events.jsonl       original requests, replies, actions, and context edits
runs/<run-id>/artifacts/         complete saved outputs, addressed by content hash
runs/<run-id>/checkpoints/       context, host rules, action references, and log position
```

The first start after the update separates saved agent identities and assignments
in SQLite. If an assignment has an ambiguous parent, the service stops and keeps
the original records for inspection.

The **Expenses** panel updates both ledgers together. The combined total stays
unknown while a summary is pending or any charge is unknown.
Expense totals use direct-provider token estimates and charges from OpenRouter receipts.
The log includes cached input and cache writes. Unknown usage or prices remain unknown.
An unknown provider outcome stops further spending until the records can be checked.
Use **Settings** → **Expenses** to inspect charges. The CSV export at `/api/expenses.csv`
includes only agent calls.
See [the rate table](../src/metacognitron/core/rates.json) and [OpenAI pricing](https://developers.openai.com/api/docs/pricing).

The defaults are eight agents, 24,000 tokens per request including output reserve,
4,096 output tokens, 80 calls per task, $2 per task, and $10 across the saved swarm state.
Edit `.env` to change these limits. Every model call counts, including context edits.

## Check

Install Perfect Doc on the host and keep `perfect-doc` on `PATH`. The repository
uses `perfect-doc.toml` for Markdown and local links. Run its offline check with
`pdm run docs`. The Python aggregate command includes this check.


```sh
pdm run check
npm --prefix web run check
```

The web check includes retained Chromium tests. It starts an isolated local service
with a fake provider and temporary state. It does not use saved swarm data or API keys.
Use `npm --prefix web run test` to run these browser tests alone.

The Python suite runs without API credentials. It tests the agent core with fake providers,
the OpenAI adapter with mocked HTTP, and the swarm through its actual tools and API.
A live team check used Atlas, Sage, and Relay to create a duration utility, check its input
rules, and review the finished code. All 18 workspace tests passed. The agents found peers,
assigned work, exchanged messages, and combined saved evidence without user steering.
The original attempts and their costs remain in the local records.

See [implementation details](implementation.md), [the web API](web-api.md),
[evaluation use](evaluation.md), and [validation evidence](validation.md).
The implementation supports text tasks. It does not train model weights, optimize instructions,
or change inference caches. No general quality or cost improvement is claimed.
