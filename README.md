# Metacognitron

A local coding swarm with editable context, saved evidence, expense records, and a 3D interface.
The CLM library in `src/clm` is independent of the swarm service and browser interface.

## Run

Use Python 3.14 or later, PDM, and Node.js with npm. The local build was checked with
Python 3.14.8 and Node.js 26.10.0.

On a new checkout:

```sh
pdm install
npm --prefix web ci
npm --prefix web exec playwright install chromium
npm --prefix web run build
cp .env.example .env
```

Set provider keys in the environment or in `.env`. You can also set `CLM_ENV_FILE`
to an existing credential file. To read more than one file, separate paths with the OS
path separator (`:` on macOS and Linux). The first file that contains a key supplies its
value. The service reads the keys without copying them into run state.

```sh
pdm run serve
```

Open [the local app](http://127.0.0.1:8765). Create an agent, select its form, and assign a task.
Use **Message** to steer a task. Pause takes effect at a model or tool boundary.
Open an agent's details to inspect its result, context, and saved outputs.

Agents see the current team and assigned work in each request. They can assign useful parts
to available peers, exchange messages, and share findings. Existing agents are used before
new workers are created. A coordinator waits for its workers and checks their results.
A message within the same task can let a completed agent continue under its existing limits.
Idle agents need an assignment. Paused and cancelled tasks do not start from peer messages.

Use workspace settings to select an existing project and enable shell commands.
File tools stay in the selected workspace and reject credential files and symbolic links.
Shell commands run with the local user's permissions. They do not run in an OS sandbox.

## Model selection

Set `CLM_MODEL` to the worker model for the service. By default, each run uses that model
for every turn.
OpenAI and Google workers use their direct keys when present. Use `GEMINI_API_KEY`
or `GOOGLE_API_KEY` for Google. An absent direct key selects the same model through
OpenRouter. A failed direct call stops the run.

| Policy | Behavior |
|---|---|
| `fixed` | Use `CLM_MODEL` on each turn. |
| `auto-code` | Let OpenRouter select and serve the worker from its coding pool. |

Auto Code uses the highest input and output price limits from the configured candidate
pool and rejects per-request fees. To restrict Auto Code to specific model IDs, set
`CLM_AUTO_CODE_MODELS`. OpenRouter can reject a restricted pool when it has no eligible
coding model. The expense log identifies worker calls, routes, and
served models. See the [routing comparison](docs/routing-evaluation.md).

### Delegated workers

The harness selects a fixed model when an agent creates a worker. By default,
it considers the current-generation models in the packaged YAML model catalog.
Set `CLM_CANDIDATES` to select a subset. OpenAI and Gemini models use direct
keys when available. The other catalog models use OpenRouter.
Set `CLM_MODEL_CATALOG` to supply a replacement catalog with the same structure.
`CLM_GOOGLE_SELECTOR_MODEL` sets the priced Gemini model for Google-only selection.

The harness calls a selector when two or more models qualify. It sends the assignment
and the eligible profiles to OpenAI Decisions, OpenRouter Jev, or Gemini, in that order
of key availability. It uses the lowest estimated first-turn cost among the models the
selector approves. The selection is charged to the parent run. The worker keeps its
model for later tasks. The agent inspector shows the model.

## Components

| Location | Responsibility |
|---|---|
| `src/clm` | Request reconstruction, context edits, validation, saved outputs, checkpoints, and expenses |
| `src/clm/providers/openai.py` | Stateless OpenAI Responses API requests |
| `src/clm/evaluation.py` | Paired append, fixed-summary, and CLM trials with explicit scoring thresholds |
| `src/clm_swarm` | Coding tools, task scheduling, agent exchanges, shared context, and local HTTP API |
| `web` | Polygonal agent forms, inner lights, plasma selection, interaction links, and user controls |
| `tests` | Provider-independent checks, mocked HTTP calls, tools, scheduling, and evaluation tests |

Each model request uses the current working context. The host retains user instructions,
original outputs, and action outcomes. An edit cannot change those records.
The direct OpenAI provider uses `store=false` and disables automatic truncation. It does not use a saved
server conversation to restore discarded history.

## State and expenses

The service saves local state in `.metacog/`:

```text
swarm.sqlite                    agents, shared context, UI events, and workspace settings
expenses.jsonl                  per-call token use, rate source, and estimated cost
runs/<run-id>/events.jsonl       original requests, replies, actions, and context edits
runs/<run-id>/artifacts/         complete saved outputs, addressed by content hash
runs/<run-id>/checkpoints/       context, host rules, action references, and log position
```

Expense totals use direct-provider token estimates and charges from OpenRouter receipts.
The log includes cached input and cache writes. Unknown usage or prices remain unknown.
An unknown provider outcome stops further spending until the records can be checked.
Use the **Costs** panel or `/api/expenses.csv` to inspect or export records.
See [the rate table](src/clm/rates.json) and [OpenAI pricing](https://developers.openai.com/api/docs/pricing).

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

The Python suite runs without API credentials. It tests the CLM core with fake providers,
the OpenAI adapter with mocked HTTP, and the swarm through its actual tools and API.
A live team check used Atlas, Sage, and Relay to create a duration utility, check its input
rules, and review the finished code. All 18 workspace tests passed. The agents found peers,
assigned work, exchanged messages, and combined saved evidence without user steering.
The original attempts and their costs remain in the local records.

See [implementation details](docs/implementation.md), [the web API](docs/web-api.md),
[evaluation use](docs/evaluation.md), and [validation evidence](docs/validation.md).
The implementation supports text tasks. It does not train model weights, optimize instructions,
or change inference caches. No general quality or cost improvement is claimed.
