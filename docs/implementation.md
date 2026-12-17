# Implementation and acceptance

This project implements the context editing harness and a coding swarm. It does not change model weights or inference caches.

## Research basis

Rulin Shao et al. (2026) describe a technique that gives the model control of
its live context through an editable file. Edits to that file change the
context for the next model call. [Context Language Models](https://arxiv.org/abs/2609.37725)

Metacognitron adapts this technique to an API-based harness. The model edits
its working Markdown through a tool. The harness uses the revised Markdown
to build the next request and protects the original task, user corrections,
and action records from those edits.

See [who controls working context](context-ownership.md) for the design decision
and the questions to ask when changing agent behavior.

## Required evidence

- The agent core can run with a fake provider. An accepted edit changes the next request.
- Protected user instructions survive edits. Invalid edits leave the last valid state.
- Original tool results remain retrievable. Tool calls and results form valid request pairs.
- Checkpoints preserve context, log position, and outcomes. Unknown actions do not run again.
- Every model call has a usage and price record. Unknown charges remain unknown.
- Agents can read, search, edit, patch, and run commands in the selected workspace.
- Agent messages arrive before the next request. Pause, resume, and cancel affect real tasks.
- Shared context has ownership and conflict checks. Workspace writes are serialized.
- The interface shows agents as 3D polygonal forms, shared context inside a lit column, and events as links.
- Clicking an agent opens message and task controls. Users can inspect context, activity, and expenses.
- Desktop and narrow viewports work. Keyboard controls and reduced motion are available.
- Offline tests and a live model coding task prove the complete path.

## Module contract

The public Metacognitron API uses these records:

```python
ToolCall(id: str, name: str, arguments: dict)
Usage(input_tokens: int, output_tokens: int, cached_input_tokens: int = 0,
      cache_write_tokens: int = 0)
ModelRequest(instructions: str, input: list[dict], tools: list[dict],
             max_output_tokens: int, model: str)
ModelReply(id: str, text: str, calls: list[ToolCall], usage: Usage,
           output: list[dict], model: str, service_tier: str = "default",
           status: str = "completed", raw_usage: dict | None = None)
Limits(context_tokens: int = 24000, output_tokens: int = 4096,
       max_calls: int = 80, max_seconds: float = 1800,
       max_cost_usd: Decimal = Decimal("2"), max_invalid_edits: int = 5)
```

`Provider.complete(request)` is asynchronous. It returns a `ModelReply`.
`Engine(run_id, agent_id, task, provider, store, ledger, tools, limits, model, on_event=None)`
owns a `Context` and can run one turn with `await engine.step()`. Task tools expose
`definitions()` and asynchronous `execute(name, arguments, call_id)`.
A provider change converts the last tool exchange into portable observations.
Auto Code uses portable observations on every turn because it can change
the model during dispatch.

The engine places the protected task and corrections first, then working notes,
host action records, runtime observations, the resource notice and the intact
tool exchange. A new action can change its receipt without changing the prefix
through the notes. The provider adapter controls final serialization.

The engine serializes the action list as compact JSON. This preserves all
receipt fields while removing spaces between elements and around separators.
Stored receipts and artifact contents stay unchanged.

With `OpenAIProvider(..., cache_header_only=True)`, the Responses adapter
uses explicit mode with one breakpoint at the end of the initial developer
message. It places no breakpoint when the instructions are empty. A short
prefix may receive no cache reads. Tasks, notes, action records and tool results
remain in the request. Budget checks still allow for full cache writes and
the ledger uses the provider's actual usage. See the
[controlled comparison](research.md#check-cache-reads-with-a-small-controlled-task)
for an offline rehearsal and a bounded live test.

`Engine(..., split_exchanges=True)` also preserves earlier note boundaries as
separate user messages when the host appends a labeled, untrusted exchange.
This experimental option defaults to off. Concatenating the messages recovers
the exact notes. A rewrite invalidates stale boundaries. The engine keeps one
message if splitting would reduce the reply allowance or exceed the budget.
A resumed run inherits the option unless overridden and starts with fresh
boundaries. The engine assumes no cache discount during budget checks.

Optional `request_observations` and `completion_guard` callbacks supply current runtime
facts and hold a proposed final result when assigned work is still pending. The core does
not import swarm code. Runtime facts stay outside editable context and count in the full
request budget. The original request keeps the snapshot that the model received.
The engine adds `read_context`, `edit_context`, and `read_artifact` tools.
`engine.steer(text)` adds a protected user correction. `engine.checkpoint()` saves state.
`Engine.resume(...)` restores a saved run. `engine.done`, `engine.result`, and
`engine.calls_used` describe its progress. Events use `(kind, payload)` callbacks.

`RunStore(root)` saves immutable events and complete tool outputs. It exposes
`save_artifact(text) -> str`, `read_artifact(reference, offset=0, limit=12000) -> str`,
`append(kind, payload)`, and checkpoint methods.
`ExpenseLedger(path)` records priced model usage, supports a run/agent summary and exports.
The engine measures active turns with a monotonic clock. It applies the remaining
time to provider calls, tool execution, and final validation. It saves elapsed
time in checkpoints. Explicit pause waits, time offline, and idle time between
turns do not use the allowance. An in-flight action still uses time until it stops.
Custom providers and tools must allow asynchronous cancellation. A blocking
synchronous operation can delay cancellation. The engine checks the deadline
again before the next action and before it accepts a final reply.

The frontend API contract is stored in `docs/web-api.md`.

## Runtime state

The core imports no swarm or web code. Providers and task tools can be replaced with test doubles.
Each request uses protected host rules, user instructions, the current working Markdown,
and one native tool exchange. Working Markdown is labelled as an untrusted observation.
The host checks native call IDs and arguments before executing a task tool.

Completed exchanges become source-labelled observations. Complete originals remain saved.
Context reads and edit receipts do not copy the context into itself. `edit_context` accepts
a full replacement or an exact substring change. It checks the revision, structure, references,
and full next-request budget. A rejected edit keeps the last valid state.
The receipt includes the new revision and token estimates. Budget validation uses the
actual receipt and artifact hash. It does not reserve a temporary full-size tool result.
The engine saves the full result before fitting a preview. When a full reply would
hide the evidence, it can use optional reply space for up to 1,024 characters of
the result. It still reserves the minimum reply and checks price before dispatch.
If even a partial preview cannot fit, the receipt explains the lack of space.

When a request cannot fit even with the minimum reply, the engine can omit
all tool definitions except an existing `edit_context` tool for one turn.
This requires nonempty working notes. The engine preserves the full input
and adds a short explanation. A pending hosted search or an
unavailable editor prevents this fallback. The engine also stops if a
tool result overflows the window during a batch. The reduced request
must fit and pass the usual budget checks. A `context_recovery` event links
the attempt to its request ID.

The agent can return a final answer subject to normal completion checks,
or make one edit. The engine checks the edit against the next request with the
usual tools restored. A rejected recovery edit stops the run. A tool outside
the editor or a batch in the recovery reply stops before any action runs.
No extra call allowance is granted. Recovery is recalculated after a restart
from the saved notes, current observations and last exchange.

The engine remembers fingerprints from up to six consecutive single-tool turns.
It looks for three matching inspections, a pair repeated three times, similar
commands separated by a read of the first result, or two rejected context edits.
Three reads of the same artifact at the same offset within that history
also count when each returns the same 100 or more characters. Changing
the requested length alone does not make identical evidence new.
For commands with different arguments it compares hashes of substantial output
lines. This heuristic can flag a deliberate recheck. The next affordable resource
notice reports the observation. A delivered notice records a
`loop_warning` event. It leaves tool access and completion rules unchanged.
A new instruction, an accepted edit, a tool outside the inspection list or a
batch of calls clears the history. Checkpoints retain the fingerprints and
pending notice across restarts.

Checkpoints save host rules, protected and working context, the current native exchange,
counts, elapsed time, run limits, action-result references, and the log position. Large results stay in
the artifact store. Resume checks run and agent identity and recovers later user corrections.
A repeated call ID must have the same tool name and arguments to retrieve the saved result.
The engine stops if the ID has a different meaning. It never repeats an action with an unknown outcome.
If the engine cannot save a result after dispatch, it stops. Inspect the action
before you decide how to continue. A retry cannot submit an incomplete tool exchange.
An unfinished run that used a completion guard or validator requires the caller
to supply that callback again.

The store updates the event count and action index after each append. It reads the log again
if another writer changes the file. Each run needs one writer.
Newer action or response state beyond a checkpoint stops resume so it cannot restore stale state.
At startup, the swarm reconciles requests from every saved run with the expense ledger.
A request with no saved outcome adds an unknown cost record and prevents new spending.
Complete replies restore known usage without duplicate charges. The ledger indexes requests by run and request ID.
A receipt for the same request does not add a charge. If another request uses
the same receipt from the same provider, the ledger records an unknown cost.
It keeps totals by run, agent, and team in memory. It updates them after each
durable append and rebuilds them if another writer changes the file.
A corrupt or incomplete JSONL record stops reads and writes. The original bytes remain available for inspection.

The direct OpenAI provider sends `store=false`, disables automatic truncation, and preserves the current
opaque reasoning data. It does not use a stored server conversation. Token counts use a verified
local tokenizer cache, or UTF-8 bytes when that cache is absent. Framing and output reserves
are included. Counts remain estimates; actual API usage is stored separately.

The output setting is a ceiling for each request. If the full reply would exceed
the context or available funds, the engine reduces the reply limit for that
request. It checks the price again for the selected route, including hosted
search when active. It stops before dispatch if it cannot reserve 1,024 output
tokens or the configured maximum, whichever is smaller. The next turn starts
with the original ceiling. The team still reserves funds under its budget lock.

A short notice shows the actual reply limit and the calls, active time and
funds left before the request. The engine checks the cost of the updated text.
The engine omits the notice if it would prevent the request. The notice does
not change the protected task or the agent's working notes.

## Swarm and interface

Each agent has a persistent identity and a reference to its current assignment.
SQLite stores each assignment by run ID. The parent run ID identifies the direct
coordinator. The root run ID identifies the mission. Reports and controls use these
IDs so a later assignment cannot receive an earlier assignment’s automatic report.
The service separates existing combined records in one transaction. It stops for
inspection if it cannot identify the parent assignment. Earlier events, checkpoints,
artifacts, shared notes, and expenses stay in place.

`Swarm.run_task` returns a frozen `RunResult` with `agent_id`, `run_id`,
`root_run_id`, `model`, `status`, `output`, `error`, `usage`, and `mission_usage`.
Both usage summaries are snapshots at the end of that job. Each request belongs
to one run. The mission total includes all distinct runs under the same root,
including earlier assignments of a reused worker. Selector calls count against
the parent run. Workbench summaries stay separate. Read `Swarm.state()` or
`Swarm.get_agent(id)` again after a change. Their return values are independent copies.

Agents run separate asynchronous engines. A shared SQLite board checks ownership and revision.
Workspace writes and commands share one lock. Exact writes check prior contents. Patches
must match each block of complete lines exactly once before writing. Other programs that edit these files do not use this lock.

Each request includes a current team snapshot with agent IDs, roles, availability, assigned
tasks, results, and shared-note previews. Long fields have explicit truncation flags.
`read_team` refreshes the snapshot. `read_shared_context` reads complete shared notes.
These observations cannot change protected user instructions. The snapshot does not
accumulate in editable context.

`assign_task` reuses an available existing agent. The host binds its scope to the coordinator's
protected user task. It rejects busy, paused, cancelled, failed, and ancestor agents.
A completed worker stays reserved for its active coordinator. Assignment and availability
checks occur without an asynchronous gap. `delegate_task` can create a worker when the
existing team has no suitable peer. Agents look for independent work that can run in
parallel. They decide whether a separate investigation, implementation or check justifies
the cost. They share file ownership before editing and check the evidence that workers return.

Workers send their final results to the coordinator as observations. A proposed final
result is held while assigned workers are active or new team messages are waiting.
The coordinator receives another model turn to check the results and combine the evidence.
A useful message within the same task can continue a completed agent's existing run.
This retains its call, time, and cost limits. Messages do not start unassigned idle agents,
resume paused tasks, undo cancellation, or wake completed agents from unrelated tasks.
Queued messages remain available when an idle agent later receives an assignment.
Corrections queued for a stopped old run do not enter a new assignment. Message history
is retained. `send_user_message` adds protected instructions; `send_peer_observation`
adds lower-authority evidence. Callers do not select authority with an optional argument.
Cancelling a coordinator also cancels its active assigned workers.

Tools cover file listing, line reads, literal search, writes, replacements, patches, optional
shell commands, shared context, delegation, inspection, bounded waits, messages, and imports
of another agent's saved result. Imported evidence gets a verified reference in the receiving run.
Delegated scope and agent messages remain observations. Direct user messages become protected
corrections for the selected agent and its current assigned workers before the next request.
When instructions change during a provider request, the host retains the reply and usage
but discards its actions and final answer. Coding tools check again after pause and write
lock waits, before any action starts. An action already in progress can finish; its actual
outcome remains saved. The next request receives the correction.

Shared notes include the author's `run_id`. `read_agent_artifact` requires that run ID,
the agent ID, and the artifact reference. It verifies ownership and the content hash.
This keeps old evidence accessible after the author starts a new task. Existing notes
with no recorded run retain a null source; the host does not invent one.

Past tasks do not become corrections for a new assignment. Concurrent calls reserve
conservative estimated costs. If a turn cannot afford even its minimum reply, it
waits only when the run can pay and settling pending team charges could free enough
funds. A release wakes waiting agents to process new messages, rebuild the request
and recheck the limits. Waiting counts toward active time and consumes no call.
Pause and cancellation interrupt the wait. An unknown charge blocks further spending.

The artifact dialog owns its page cursor and request lifetime. It uses the server's
`next_offset`, measured in Unicode code points, and `eof` flag. Closing the dialog
cancels its pending read.

Before each mutation, the browser saves the exact path, body, and time. An unknown
outcome stays available for inspection after reload. The same unresolved request cannot
run again. A distinct request can proceed. The user can inspect server state and mark
an outcome checked; this removes the local block without sending the request again.

The browser reads real state and SSE events. It groups agents by root run ID.
The journal uses recorded events. The optional summary service has its own
expense ledger and no agent tools.

`web/src/agent-appearance.ts` maps roles to shapes and models to colors.
Coordinators use octahedrons, builders use shards, and researchers use icosahedrons.
Reviewers use dodecahedrons, testers use tetrahedrons, and designers and writers
use prisms. For a generic worker, the browser checks the job title for a known role.
Other agents use cubes. The model family determines the hue, even through OpenRouter.
The shade indicates the relative tier in the current palette. The gold selection
ring preserves the model color.

Each form has translucent facets, lit edges, and a soft, round core light.
The core has a slow pulse. The label shows the agent name and activity.
Links start at the core. Each frame updates the link positions as agents move. The column stays at the
center while the agents rotate around it.
The column has a transparent light shell, bright end rings, and moving light bands.
Each saved note has its own 3D object. The note key connects that object to its
inspector and to the stream from the agent. A confirmed `shared.write` event
starts the stream. The browser updates the endpoints when the view rotates
or the note layout changes. Loading a saved board does not replay writes.
The view rotates slowly by default. Its stop and start control preserves the user's choice
during agent updates, zoom, and camera reset. Reduced motion starts with rotation stopped.
The user can still start rotation with the control.

The selected agent has two luminous plasma streams that rotate around its center.
`web/src/plasma.ts` owns their geometry, density shader, rotation, and resource cleanup.
The shader creates moving hot spots, bright filaments, and soft gas edges. The field stays
close to the agent. The default field fades out during selection
and returns during deselection. Both use the same transition state, which survives SSE updates.
Long text opens on demand and stays open across live updates. Roster and camera controls
support keyboard use. Reduced motion freezes
field movement. The roster and controls remain usable if WebGL is unavailable.

This is a local application with one owning service process. Mutation requests require JSON
and a local origin. File tools reject credentials, symbolic links, host records, and outside paths.
Shell access is a separate trusted local capability and uses the local user's permissions.
It does not provide an OS sandbox or multi-user access. Expenses are estimated from provider
usage and saved prices. Unknown cost remains unknown. Quality and savings require a paired
evaluation on the selected model and workload; see `docs/evaluation.md`.

## Delegated model selection

The swarm prepares the worker’s first request with its actual tools, task, team,
and corrections before it saves the worker. Each candidate must fit the smaller
of the service and catalog context limits. Auto Code uses the smallest limit in
its pool. The same limits apply on later turns and on resume.
The first request must fit both budgets under the same reservation calculation
used at dispatch. This includes a hosted search allowance only for a request
that enables the hosted tool. Estimated cost ranks eligible models.
The service checks funds again under the budget lock before each provider call. The provider adapters
normalize typed suitability answers to a list of model IDs. Luna and Jev probabilities
must exceed 0.5 to qualify. The catalog and selector are in the swarm package.

A selection request and response use their own run events. The expense ledger recovers
usage from the response before the service can spend again. The worker record stores the
selected model and delegation ID. Its first checkpoint is saved before the worker starts.

Provider response contracts were checked on November 29, 2026.

- [OpenAI Decisions](https://developers.openai.com/api/docs/guides/decisions)
- [OpenRouter Jev](https://openrouter.ai/blog/tutorials/how-to-use-jev/)
- [Gemini structured output](https://ai.google.dev/gemini-api/docs/structured-output)
