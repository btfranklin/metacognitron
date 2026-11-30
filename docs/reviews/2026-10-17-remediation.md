# Review repairs and validation

Date: 2026-10-17, America/Phoenix.

This record follows the [correctness review](2026-10-17-codebase-review.md) and
[elegance review](2026-10-17-elegance-review.md). Those reports describe the code
before these changes. This record maps their findings to the current implementation.

## Correctness findings

| Finding | Change | Acceptance evidence |
|---|---|---|
| F1: a stale reply can act after a correction | The engine compares protected instructions with the request snapshot. It retains superseded replies and expenses, but does not execute their actions or accept their final answer. Coding tools check again after pause and workspace-lock waits. | Controlled request, pause, and lock tests check that no withdrawn write occurs and the next request contains the correction. |
| F2: restart omits unknown expenses | Startup checks every saved run, including historical runs. Missing outcomes add unknown ledger records. Saved replies restore known usage; saved charges are not duplicated. | Recovery tests reconstruct process-loss states, restart the service, and check that unknown usage blocks another agent's request. |
| F3: a placeholder rejects valid context edits | The edit budget uses the actual short receipt and its content hash. Rejected edits restore the prior text, revision, and output. | A constrained-budget test accepts a valid reduction and retains invalid-edit checks. |
| F4: old corrections enter a new task | New assignments clear pending corrections from the previous run. Idle-agent corrections still enter the first task. Message history remains saved. | Tests cover blocked and cancelled old tasks, idle assignment, and completed-task continuation. |
| F5: artifact paging repeats content | One dialog owns the cursor. The server returns `next_offset` and `eof` in Unicode code points. | Chromium reads four pages, including 12,000 astral characters, and checks every character and requested offset. |
| F6: unknown actions block unrelated requests | The browser saves the exact path, body, and time before submission. It blocks only an unresolved identical request. A visible inspection flow records a confirmed outcome without replay. | Chromium drops a response after the server applies it, reloads the page, checks duplicate prevention, submits a distinct request, and resolves the original. |

An action already in progress can finish after a correction. Its actual outcome remains
saved. This is different from starting a new action from a superseded response.

## Structural risks and evidence gaps

- Observation fitting now constructs one request for its search. A 300-event controlled
  case fell from 15 full log reads to one. A regression test checks this boundary.
  Complete original output remains in both the event evidence and artifact store.
  No general cache or storage service was added. Ledger growth remains a scale limit
  to measure against a real workload, not an established current failure.
- JSONL readers distinguish an incomplete final row from earlier corrupt data. Both
  stop further use and retain all original bytes. Tests cover event logs, expenses,
  interrupted UTF-8, and recovery. No silent truncation or automatic repair occurs.
  These tests do not simulate a physical disk failure or prove crash-safe storage.
- Shared notes record their source run. Evidence imports require the run, agent, and
  artifact identity. Tests reuse the author for another task, retrieve the older
  evidence, and reject a wrong owner or an outside path. Existing notes with no run
  keep that source unknown. The existing SQLite table receives one nullable column
  in place; there is no schema version or migration framework.
- Browser behavior checks are retained in `web/tests/`. The web aggregate check runs
  Chromium against the actual API with temporary state and a controlled provider.
- Perfect Doc 0.1.0 is installed on this host. `perfect-doc.toml` defines the Markdown
  and local-link contract. `pdm run docs` runs offline and is part of `pdm run check`.
- A fixed synthetic comparison now has a runnable command, plan, independent scorer,
  and isolated append, summary, and model-directed trials. See [evaluation use](../evaluation.md)
  and [validation evidence](../validation.md) for its scope and measured results.

## Elegance guidance

| Guidance | Implementation |
|---|---|
| Make message authority visible | `send_user_message` and `send_peer_observation` replace the optional-sender switch. Repository callers use the appropriate operation. No old alias remains. |
| Keep browser interaction state local | `artifact-dialog.ts` owns page state, cancellation, DOM updates, and closure. `mutations.ts` owns submitted request records and manual resolution. Application selection and snapshots remain in `main.ts`. |
| Make affected browser code easier to read | Dialog templates and handlers use readable blocks. The interface remains plain TypeScript and DOM code. |
| Use the existing status union | CSS and Three.js color tables use `Record<AgentStatus, ...>`. Each table keeps its own value type. |
| Make validation repeatable | The documented aggregate checks include Perfect Doc and retained browser tests. |
| Preserve useful design | The agent core remains independent of swarm and web. Small records, the provider protocol, direct assignment checks, the tool dispatcher, content-addressed evidence, and scene resource ownership remain. |

The repository is a local, unpublished implementation. The removed Python `message`
method had repository callers only in the inspected source. The HTTP message route and
model tool name remain the same. Model artifact imports now require an explicit run ID.

## Verification

`pdm run check` passed Perfect Doc, Ruff, mypy, and 108 tests.
`npm --prefix web run check` passed TypeScript, the production build, and six Chromium tests.
The dependency lock check and Python package build also passed.

The live comparison completed nine runs with 78 calls and $0.9762485 estimated cost.
Fixed summary and model-directed edits each passed three of three runs. Append stopped at the fixed context
limit in all three runs, so no paired cost conclusion is eligible. The
[benchmark report](2026-10-17-benchmark-report.json) preserves each result.
Full command results and evidence limits are in [validation evidence](../validation.md). No deployment, publication, or commit was made.
No claim of absolute correctness, broad model quality, or general cost savings follows
from these checks.
