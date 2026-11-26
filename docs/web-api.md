# Web API

All routes use the same origin. The local server binds to loopback.

`GET /api/state` returns:

```json
{
  "workspace": "/path/to/workspace",
  "model": "gpt-6.1-sol",
  "provider_ready": true,
  "allow_shell": false,
  "agents": [{"id":"agent-id","name":"Atlas","role":"Builder","status":"idle",
    "task":"","result":"","error":null,"context_tokens":0,"context_limit":24000,
    "calls":0,"cost_usd":"0.000000","unpriced_calls":0,"messages":[],"activity":"Ready"}],
  "shared": [{"key":"plan","text":"Plan text","owner":"agent-id","revision":1,"run_id":"run-id"}],
  "expenses": {"total_usd":"0.000000","calls":0,"input_tokens":0,"output_tokens":0,
    "cached_input_tokens":0,"cache_write_tokens":0,"priced_calls":0,"unpriced_calls":0,
    "complete_cost_usd":"0.000000"},
  "events": [{"id":1,"kind":"agent.created","agent_id":"agent-id","time":"ISO time",
    "text":"Atlas joined","payload":{}}],
  "limits": {"max_agents":8,"swarm_budget_usd":"10.00"}
}
```

Agent states: `idle`, `thinking`, `reading`, `writing`, `running`, `editing_context`,
`sharing`, `paused`, `completed`, `cancelled`, `error`, `blocked`.

- `POST /api/agents` with `{name, role}` creates an agent. It returns its state.
- `POST /api/agents/{id}/task` with `{text}` starts a coding task.
- `POST /api/agents/{id}/message` with `{text}` sends a protected user message.
  Current assigned workers receive the correction too. A completed task can continue
  under its existing limits. A paused or cancelled task stays stopped.
- `POST /api/agents/{id}/control` with `{action: "pause"|"resume"|"cancel"}` controls a task.
- `GET /api/agents/{id}/context` returns `{protected, working, revision, artifacts}`.
- `GET /api/agents/{id}/artifacts/{reference}` retrieves a saved output with `offset` and `limit`.
  It returns `{reference, offset, text, next_offset, eof}`. Offsets and limits count Unicode code points.
  Use `next_offset` for the next page and stop when `eof` is true.
- `GET /api/expenses` returns `{summary, records}` with per-call usage and rate data.
  Records include `recorded_at`, `run_id`, `agent_id`, `request_id`, provider response ID,
  model, service tier, raw usage, token categories, price source, and estimated cost.
  Unknown costs use `null`. Summary totals contain known costs; `complete_cost_usd` is
  `null` if any call has an unknown cost.
- `GET /api/expenses.csv` exports the expense log.
- `GET /api/events` is an SSE stream. Each `state` event contains a full state snapshot.
  Each `activity` event contains an event record. The client reconnects and reads current state.
- `POST /api/workspace` with `{path, allow_shell}` changes the workspace while agents are stopped.
- `POST /api/shared` with `{key,text,revision}` updates a board entry with a conflict check.

Agent messages have `{role: "user"|"assistant", text, time}`.
Agent state also includes `parent`, `run_id`, and `root_run_id` for work ownership.
`team.assigned` events include a `target` agent ID and assigned task text.
`agent.observation` events retain the sender ID, task identity, and observation text.
`agent.woken` records a continuation within the same run. `team.waiting` records a held
final result. These events describe actual agent activity.
The `workspace.read`, `workspace.write`, `shared.read`, and `shared.write` events draw
links between the agent and the central workspace. `context.edited` changes the agent pulse.
Do not invent costs or task results in the interface. All failures have visible error text.

Shared notes retain the source `run_id`. A user note or an older note can have a null
run ID. Model tools use the recorded run ID to import evidence after agent reuse.
