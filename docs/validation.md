# Validation evidence

Historical checks below ran on 2026-10-03 with Python 3.14.8 and Node.js 26.10.0.
The review repair checks ran on 2026-10-17.
This file separates local checks, live provider results, and work that was not run.

## Review repair checks: 2026-10-17

`pdm run check` passed Perfect Doc, Ruff, mypy, and all 108 tests. The tests cover
superseded replies, callback steering before completion, pause and lock waits,
startup reconciliation of historical requests, exact context-edit receipts, task-scoped
corrections, cross-run evidence, and damaged JSONL preservation.

`npm --prefix web run check` passed TypeScript, the production build, and six retained
Chromium tests. The tests use temporary state and the actual FastAPI routes. They check
four-page artifact reads with astral Unicode characters, dropped mutation responses,
reload and exact-request blocking, distinct requests, manual outcome resolution, SSE
disclosure state, reduced-motion controls, and old or malformed saved action records.
No API key is used by these browser tests.

Perfect Doc 0.1.0 is installed at `/Users/bt/.local/bin/perfect-doc`. The repository
contract is `perfect-doc.toml`. `pdm run docs` validates Markdown and local links offline.
The contract covers application documents and packaged prompts; it excludes generated
task files in `workspace/`. External link reachability is not part of this check.

`pdm lock --check` and `pdm build` passed. The wheel contains the benchmark and recovery
modules, all new prompt resources, and the rate table. It excludes credentials and task
state. The web build remains a separate asset. Its main bundle is 609.26 kB before
compression and 155.55 kB after gzip. The existing size warning does not fail the build.

See [the repair map](reviews/2026-10-17-remediation.md) for each review item and its
implementation. Earlier live evidence below is retained with its original date and scope.

## Historical local checks: 2026-10-03

`pdm run check` passed: Ruff, mypy, and all 65 tests.
`pdm lock --check` passed.

The tests cover request reconstruction, protected instructions, valid and rejected context
edits, saved results, native tool pairs, limits, unknown outcomes, and checkpoint recovery.
They also cover expense records, mocked OpenAI HTTP calls, file tools, command timeouts,
shared-context conflicts, delegation, and evaluation reports.

The delegation test starts an actual child engine with a fake provider. It writes a file,
waits for the child, checks the result, imports saved evidence, and records all five calls.
The restart test resumes a paused agent, retains a later user correction, and proves that
a completed write does not run again. These tests do not call OpenAI.

Team checks cover fresh request snapshots, existing-agent assignment, task ownership,
busy-agent conflicts, scoped messages, continuation after completion and restart, and
coordinator completion gates. Direct user corrections reach current workers. Old task
messages do not become protected instructions for a new task. Cancelling a coordinator
also stops its active workers. Runtime observations count in the full context budget.

`npm --prefix web run check` passed TypeScript checks and the production build.
The build reports one size warning: the renderer bundle is about 605 kB before compression
and 154 kB after gzip. This is a build warning, not a failed check.

Browser checks used the running local service and its real saved state. They passed at
320, 375, 414, 768, and 1280 pixels without horizontal overflow. The checks covered agent
selection, task dialog controls, saved results, context inspection, shared-note ownership,
expense display, and disclosures across SSE updates. The browser reported no page errors.
The selected field was also inspected with normal and reduced motion. Pixel comparisons
confirmed that the normal scene changes between frames and the reduced-motion scene stays still.

The later polygon-form check covered all six role forms, mesh selection, the inner-core
geometry, selection transitions, and a role change during a transition. The three saved agents
rendered as a cube, an octahedron, and a dodecahedron. The fixed field was hidden on selection
and returned on deselection. The reduced-motion scene stayed still. No page errors occurred.

The later plasma check confirmed orbital rotation, smooth selection and deselection,
preserved transition state during updates, and correct mesh selection. The shader compiled
without browser console errors. Pixel comparisons confirmed that reduced motion stops
the field. The final page passed the same narrow-viewport checks.

The later orbit check used an isolated scene with the actual renderer and local test data.
All 18 checks passed. Line ends matched the moving core and column positions within
0.000001 scene units after yaw, pitch, zoom, reset, agent updates, and roster changes.
A separate pointer drag also kept all line ends attached. The check covered default
rotation, explicit stop and start, selection state, removed agents, the eight-link limit,
and expired-link cleanup. Reduced motion produced identical rendered images between frames.
An explicit stop survived later motion-preference changes. No model calls were made.

The running page showed soft core lights and the brighter column shell. Button checks
covered navigation, scene controls, agent controls, shared notes, expenses, dialogs, and
saved artifacts. CSV and Add note used centered layouts. Hidden buttons stayed hidden.
Saved-artifact buttons used a transparent background and left-aligned file references.
The production page reported no browser errors.

`pdm build` created a Python wheel and source archive. Both contain the agent core and swarm
modules, prompt resources, and price table. Neither contains credentials, local task state,
the coding workspace, or Node.js dependencies. The browser build is a separate checkout
asset in `web/dist`; the Python wheel does not include it.

## Live coding check

Atlas used `gpt-6.1-sol` to create `workspace/math_utils.py` and
`workspace/tests/test_math_utils.py`. It ran:

```sh
python3 -m unittest discover -s tests -v
```

All four tests passed. A separate local run of the same command also passed.
The function checks inclusive bounds and raises `ValueError` for reversed bounds.
Atlas published the exact test output in the `clamp-verification` shared entry.
Direct user steering reached the active run before a later model request.

The completed run is `cfd835ad-3b50-4fe6-bc77-ee7f41f865e2` in `.metacognitron/runs/`.
Its complete test output is saved as:

```text
artifact:8b29f2fad1209295c55bdcd44aa4de9b06023a6a1e8e2d39a2ab476b1c7f988a
```

The completed attempt used 63 calls. An earlier eight-call attempt stopped because repeated
context reads caused context growth. The original evidence and expenses remain saved.
The host now avoids context self-copy, and the prompt directs agents to make task progress.
The local tests cover these changes.

The two live attempts together used 71 calls. Their recorded cost estimate is $0.6753034,
with no unknown cost records. This is a usage-based estimate, not an invoice total.
It is a validation expense, not evidence of a cost improvement.

## Live team check

The user approved sending the generated test files, team messages, and test results to
OpenAI. All three existing agents used the configured `gpt-6.1-sol` provider.
The task came from `tests/scenarios/team-cooperation.md`. It requested duration parsing,
formatting, tests, examples, and independent checks. It supplied no agent names, IDs,
or tool calls. No user steering was needed after the task started.

| Agent | Work | Model calls | Run |
|---|---|---|---|
| Atlas | Assigned work, wrote the utility, tested it, and combined the results | 22 | `db8992c9-3baf-496c-a39d-fa2e9beec722` |
| Sage | Checked accepted and rejected input cases | 4 | `d6c0f80b-600f-4c26-9078-947f67c87239` |
| Relay | Reviewed the files, tested them independently, and checked the clamp baseline | 17 | `11b191aa-20c7-4e19-877c-9dea874ad034` |

Atlas used `read_team`, then assigned Sage and Relay through `assign_task`. No new agent
was created. Atlas and Relay exchanged messages and imported each other's saved evidence.
Each of the 43 model requests contained one current team snapshot with all three agent IDs.
Each saved context retained the same protected root user task. All three agents completed
without a blocked state or unknown provider cost.

The task created `workspace/duration_utils.py`, `workspace/tests/test_duration_utils.py`,
and `workspace/duration_usage.md`. Atlas ran 18 passing workspace tests. Relay ran the
same suite independently and checked 20,006 round trips, accepted and rejected inputs,
token order, spacing, and zero omission. A separate local run also passed all 18 tests.
The original clamp files matched Atlas's saved baseline line for line.

One context edit tried to retain a peer's artifact reference before importing it.
The host rejected that edit. The agents imported saved evidence and completed without
human correction. This confirms the reference boundary as well as the shared workflow.

Atlas's exact suite output is saved at:

```text
artifact:e80fd26583be04d87a2b1700497cd092148d23ea2891e9548a8939bdc5b7ab5e
```

Relay's independent checks and suite output are saved at:

```text
artifact:7383ef6cb57206e3120e403613692cc2739ed837431aa2e1a09c25cf44d08157
artifact:b776a43b42c29ed761556e812b518faec25ebdec5e1ebd13179db79d0f69e077
```

The local record `.metacognitron/live-team-check.json` contains the submitted task, before and after
state, run IDs, acceptance checks, and per-run expenses. The live team check used 43 calls
with an estimated cost of $1.1033224 and no unknown cost records. This is a usage-based
estimate, not an invoice total. Message continuation, restart recovery, cancellation,
and ownership conflicts were tested locally with controlled providers. The live check
confirms team discovery, assignment, message exchange, evidence transfer, and combined results.

## Live paired comparison: 2026-10-17

`pdm run evaluate` completed the fixed synthetic routing workload with the configured
`gpt-6.1-sol` provider. The task, limits, fixture hashes, and thresholds were saved before
the first call. The three treatments used fresh workspaces, stores, providers, and ledgers
for each trial. Their order rotated. The limit was 12,000 tokens per request, including
output reserve, and $0.20 estimated cost per run. No threshold changed after inspection.

| Treatment | Successful runs | Exact retention | Calls | Mean estimated cost |
|---|---|---|---|---|
| Append | 0 of 3 | 2 of 3 exact facts | 18 | $0.100683 |
| Fixed summary | 3 of 3 | All exact facts | 33 | $0.115458 |
| Model-directed edits | 3 of 3 | All exact facts | 27 | $0.10927517 |

Fixed summary and model-directed edits passed all source, final-answer, retrieval, and constraint checks.
Append stopped before completion at request estimates of 12,014, 12,008, and 12,003
against the 12,000-token limit. These failures remain in the report. No tool action was
duplicated. There were no retrieval failures, rejected edits, or unknown cost records.

The total was 78 provider calls and an estimated $0.9762485. Costs use the configured
price table and provider usage. They are not invoice totals. The three summary trials
made nine summary calls. The three model-directed trials let the model edit its context.
The append baseline failed the fixed acceptance thresholds. Thus neither treatment
has an eligible paired cost comparison. No cost-saving conclusion is supported.

The saved [plan](reviews/2026-10-17-benchmark-plan.json) and
[report](reviews/2026-10-17-benchmark-report.json) are retained with these documents.
Full local request, reply, artifact, and expense records remain under
`.metacognitron/evaluations/benchmark-1b3511e96e61/`. This is one synthetic task with three trials,
not a general coding evaluation. The run does not establish broad quality or latency gains.

## Limits of this evidence

The fixed synthetic comparison above is complete. It does not establish a general
quality, latency, or cost benefit. Use the workflow in `evaluation.md` for broader held-out
workloads. The project has not been deployed or published.
