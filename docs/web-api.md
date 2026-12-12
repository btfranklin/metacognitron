# Web API

All routes use the same origin. The local server binds to loopback.

`GET /api/state` returns:

```json
{
  "workspace": "/path/to/workspace",
  "model": "gpt-6.1-sol",
  "provider_ready": true,
  "allow_shell": false,
  "task_options": {
    "default_model": "openai/gpt-6.1-sol",
    "models": [{"id":"openai/gpt-6.1-sol","route":"openai","web_search":true}],
    "max_calls": 80,
    "max_cost_usd": "2"
  },
  "agents": [{"id":"agent-id","name":"Atlas","role":"Builder","status":"idle",
    "model":"openai/gpt-6.1-sol","last_reply_model":null,
    "task":"","result":"","error":null,"context_tokens":0,"context_limit":24000,
    "calls":0,"cost_usd":"0.000000","unpriced_calls":0,"messages":[],"activity":"Ready"}],
  "missions": [],
  "shared": [{"key":"plan","text":"Plan text","owner":"agent-id","revision":1,"run_id":"run-id"}],
  "expenses": {"total_usd":"0.000000","calls":0,"input_tokens":0,"output_tokens":0,
    "cached_input_tokens":0,"cache_write_tokens":0,"priced_calls":0,"unpriced_calls":0,
    "complete_cost_usd":"0.000000"},
  "summary_expense_revision": 0,
  "events": [{"id":1,"kind":"agent.created","agent_id":"agent-id","time":"ISO time",
    "text":"Atlas joined","payload":{}}],
  "limits": {"max_agents":8,"swarm_budget_usd":"10.00"}
}
```

Each agent has a configured `model`. Its `last_reply_model` identifies the model
that returned the latest reply in this run. The value is `null` before the first
reply. For Auto Code, the two model IDs can differ.

Agent states: `idle`, `thinking`, `reading`, `writing`, `running`, `editing_context`,
`sharing`, `paused`, `completed`, `cancelled`, `error`, `blocked`.

- `POST /api/agents` with `{name, role}` creates an agent. It returns its state.
- `POST /api/agents/{id}/task` with `{text}` starts a task with the service defaults.
  It also accepts `model`, `web_search`, `max_calls`, and `max_cost_usd`.
  Choose a model from `task_options.models`. Use a positive call limit and a positive
  cost limit in US dollars. Both must be at or below the limits from `task_options`.
  Search defaults to off. Turn it on only for a model with `web_search: true`.
  Agent state stores the selected values in `run_options`. These values stay with the
  task when it resumes or continues. Assigned workers inherit the search permission
  and the per-agent limits.
- `POST /api/agents/{id}/message` with `{text, expected_run_id}` sends a protected user message.
  Current assigned workers receive the correction too. A completed task can continue
  under its existing limits. A paused or cancelled task stays stopped.
- `POST /api/agents/{id}/control` with `{action, expected_run_id}` controls a task.
  Use `pause`, `resume`, or `cancel` for `action`.
  Message and control requests must include the run ID shown for the agent.
  Send `null` if the agent has no run. If the run changed, the service returns
  HTTP 409 and skips the action.
- `GET /api/agents/{id}/context` returns `{protected, working, revision, artifacts}`.
- `GET /api/agents/{id}/artifacts/{reference}` retrieves a saved output with `offset` and `limit`.
  It returns `{reference, offset, text, next_offset, eof}`. Offsets and limits count Unicode code points.
  Use `next_offset` for the next page and stop when `eof` is true.
- `GET /api/expenses` returns the agent ledger as `{summary, records}` with per-call
  usage and rate data. The same response includes `summary_expenses` with its own
  `{summary, records}` and `combined_usd` for both ledgers. The combined total is
  `null` while a summary is in progress or when either ledger has an unknown cost.
  Use `limit` from 0 to 200 to read recent records from each ledger with the full totals.
  Omit `limit` to read all records. Records stay in the order in which the service saved them.
  Records include `recorded_at`, `run_id`, `agent_id`, `request_id`, provider response ID,
  model, service tier, raw usage, token categories, price source, and estimated cost.
  Unknown costs use `null`. Summary totals contain known costs; `complete_cost_usd` is
  `null` if any call has an unknown cost.
- `GET /api/expenses.csv` exports the expense log.
- `GET /api/events` is an SSE stream. Each `state` event contains a full state snapshot.
  Each `activity` event contains an event record. The state field
  `summary_expense_revision` changes when a summary call starts or its charge changes.
  The client reconnects and reads current state.
- `POST /api/workspace` with `{path, allow_shell}` changes the workspace while agents are stopped.
- `POST /api/shared` with `{key, text, revision}` updates a board entry with a conflict check.
  Send the exact saved key and revision to edit a note. Use revision zero for a new note.

Agent messages have `{role: "user"|"assistant", text, time}`.
Agent state also includes `parent`, `run_id`, and `root_run_id` for work ownership.
`team.assigned` events use the assigning agent ID and include `target`, `task`,
`run_id` for the assigning agent, and `target_run_id` for the recipient.
`agent.observation` events use the recipient agent ID and include `sender`, `text`,
`root_run_id`, `sender_run_id`, and `run_id` for the recipient. A run ID can be null
if an agent has no run. A worker's completion notice includes `result_excerpt`.
`agent.woken` records a continuation within the same run. `team.waiting` records a held
final result. These events describe actual agent activity.
The `shared.read` and `shared.write` events draw links between the agent and the
central column. File actions appear in the agent panel and history. `context.edited` changes the agent pulse.
Live assignments and observations draw links between the two agents. The workbench checks
both run IDs before it draws a link.
Do not invent costs or task results in the interface. All failures have visible error text.

Shared notes retain the source `run_id`. A user note or an older note can have a null
run ID. Model tools use the recorded run ID to import evidence after agent reuse.

## Missions

The `missions` field in state lists the current assignments by root run ID.
Each item includes `id`, `task`, `agents`, `status`, `updated_at`, and `last_event_id`.
An agent can have multiple saved runs. Use the run ID to identify an assignment.

- `GET /api/missions` includes earlier assignments.
- `GET /api/missions/{id}/history` returns `events` in descending ID order.
  Pass `next_before` as `before` for the next page. The default `limit` is 50.
  The maximum is 200.
- `GET /api/missions/{id}/evidence/{event_id}` returns the event, available
  details, and links to related records. Check `unavailable` for missing data.
- `GET /api/missions/{id}/summary` reads the summary settings and current report.
  `PUT` with `{"enabled":true,"model":"provider/model","max_cost_usd":"0.10"}`
  enables summaries. Send `{"enabled":false}` to disable them.
  `POST` with `{}` requests an update. The service checks for new activity,
  a 30-second interval, a fixed route, and sufficient funds before each call.
- `GET /api/summary-expenses` reports summary costs from `summary-expenses.jsonl`.
  Agent charges stay in the original ledger.

## Evidence in activity events

The following events identify the agent and include its run ID in the payload.
Use the event ID to order previews. A preview is a literal excerpt. An empty
string means the text at that position was empty.

| Event | Evidence |
|---|---|
| `tool.completed` | Tool name, call ID, optional file path, artifact reference, and the first 2,000 characters of its result. |
| `context.edited` | Accepted revision, estimated tokens, and up to 480 characters each from the old and new working text near the first change. The fields `change`, `removed`, and `added` describe changed lines. |
| `model.request` | Request ID, requested model, working revision, and up to 480 characters of working text. The preview shows the latest accepted edit when its exact text appears in the request. |
| `web.search` | Request ID, provider action and status when available, query excerpts, sources, and citations. The provider reports this evidence with its reply. The `citations` action contains only citations. |

A request, edit, or publication with a verified text or URL match includes
`source_event_id` and `source_match`. These fields identify the earlier event and
the type of match, either `exact_excerpt` or `url`. Matches use records from the
same run. A state snapshot includes the latest evidence of each type for each
current run, even when the event is older than the recent activity list.
