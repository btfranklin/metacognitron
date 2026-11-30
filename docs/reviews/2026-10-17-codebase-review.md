# Deep codebase review

Later implementation changes are recorded in [review repairs and validation](2026-10-17-remediation.md).
This review retains its original findings and evidence.

Review date: 2026-10-17, America/Phoenix.

Scope: the current implementation in `src/metacognitron/core`, `src/metacognitron/swarm`, `web`, tests,
package configuration, and project documents. The implementation was untracked in
Git at review time. This is a review of the current files, not a branch diff.
The review used three specialists and a lead reviewer. Their scopes were core
lifecycle, swarm boundaries and scheduling, and tests with browser/API contracts.
The lead checked the findings against the source and repeated the main failure cases.
See the [elegance review](2026-10-17-elegance-review.md) for the separate design assessment.

## Findings ordered by severity

Six findings are verified: two High and four Medium. No Critical finding was established.

### F1 — High: a pending response can act after the user withdraws permission

Evidence: `src/metacognitron/swarm/swarm.py:419–423`, `src/metacognitron/core/engine.py:445–483`, and
`src/metacognitron/swarm/tools.py:188–200`.

A direct user message updates protected context while a provider request is in
flight. When that request returns, the engine does not check whether its protected
instructions are still current. It executes the returned tools. Tool dispatch checks
the pause signal and available tools, but it does not check this instruction change.

The review held a fake provider request for `Write a file`, then sent:
`Do not create must-not-exist.txt. Stop file edits.` The provider then returned a
`write_file` call. The file was created after the correction. The run made two model
requests and completed. The second request saw the correction after the prohibited
write had occurred.

A second case returned a final answer instead of a tool call. The run completed
after one request with the old answer. The correction was saved in protected
context, but the model never received it.

This conflicts with the instruction to follow a correction before the next action
in `src/metacognitron/swarm/prompts/coding-agent.md:39`. It is an authority and timing defect,
not a model-quality problem.

Smallest useful correction: retain the protected-instruction state used by each
request. Before accepting its actions or final answer, check that state again.
If it changed, retain the response as evidence and ask for a new decision under
the current instructions. This check belongs in the core response boundary.
Keep peer observations separate from protected user instructions. A new scheduler
or cancellation framework is not required.

Acceptance check: hold a request, send a correction, then return both a tool call
and a final answer in separate tests. Neither may take effect before a new request
contains the correction. Keep the original response and its usage record.

### F2 — High: process-loss recovery omits unknown expense records

Evidence: `src/metacognitron/core/engine.py:937–949`, `src/metacognitron/swarm/swarm.py:54–59`, and
`src/metacognitron/swarm/swarm.py:101–106`.

Resume detects a saved request without a saved response. It appends a
`provider_attempt_unknown` event and stops that run. It does not add the matching
unknown entry to the expense ledger. The swarm budget gate checks that ledger,
not the run event log. Startup also changes active agents to paused without
reconciling their outstanding requests.

The review saved a checkpoint, appended `model_request` for `r:1`, and resumed.
The engine correctly stopped with an unknown provider outcome. The ledger still
reported `calls=0`, `unpriced_calls=0`, and `complete_cost_usd="0"`.

The interrupted request can have incurred a charge. Other tasks can continue to
spend because the shared budget gate sees no unknown cost. This breaks the stated
rule that unknown provider outcomes stop further spending.

Smallest useful correction: reconcile saved request IDs with expense records
before the restarted service permits provider calls. Use the existing
`record_unknown` operation for an unresolved attempt. Check for a known response
record first: the budgeted provider can save usage before the engine saves the
response event. Do not add a second ledger or infer a zero charge.

Acceptance check: interrupt between submission and response persistence, restart,
and try another agent. Its request must stop while the cost is unknown. Also test
the case where usage was saved before interruption, so recovery does not add a
false unknown charge.

### F3 — Medium: placeholder output rejects valid context reductions

Evidence: `src/metacognitron/core/engine.py:478–483` and `src/metacognitron/core/engine.py:606–613`.

Before tool execution, the engine fills each tool-result slot with 12,000 `x`
characters. `edit_context` validates the next request while its own placeholder
is still present. The check can reject an edit that fits once the short receipt
replaces that placeholder. The rejection consumes the invalid-edit allowance.

A controlled reproduction used a 5,000-token context limit, a 256-token output
reserve, and a deterministic token counter. The initial request estimate was
3,748 tokens. A reduction from 10,500 to 3,000 characters was rejected. The same
candidate with the actual short receipt estimated 2,753 tokens and fitted the
limit. The context revision stayed at zero and `invalid_edits` increased to one.

This can prevent the central context-reduction operation and eventually stop a
run that could have continued.

Smallest useful correction: validate the edit with a realistic bounded receipt
in its result slot. Keep conservative reservations for other pending results
where required. Remove the edit's fictitious large output, not the full-request
budget check.

Acceptance check: a reducing edit must pass near the limit when the complete
request with its receipt fits. A genuinely oversized candidate must still fail
without changing the last valid context.

### F4 — Medium: a stopped task's queued correction reaches a new task

Evidence: `src/metacognitron/swarm/swarm.py:419–423`, `src/metacognitron/swarm/swarm.py:323–337`, and
`src/metacognitron/swarm/swarm.py:479–480`.

When an engine is done, a user message enters `pending_user_messages`.
`start_task` replaces the task and run identity but retains that queue. The new
run then promotes all queued messages into protected constraints.

The review ran a task with `max_calls=1` until it became blocked. It sent a
correction for Task A, then started unrelated Task B through the public methods.
Task B's first request contained Task A's correction as a protected instruction.
No internal state was changed for the reproduction.

This conflicts with the documented rule that past task messages do not become
corrections for a new assignment. It can constrain unrelated work with stale
instructions.

Smallest useful correction: scope pending corrections to the run that owns them.
On a new assignment, remove old pending corrections from the delivery path while
retaining their historical message records. Preserve the separate intended case
where a message to an unassigned idle agent waits for its first task.

Acceptance check: cover blocked and cancelled tasks, a new assignment, same-run
continuation, and messages queued before the first assignment.

### F5 — Medium: artifact pagination repeats the second page

Evidence: `web/src/main.ts:397–409`, `web/src/main.ts:418`, and
`web/src/main.ts:439–440`.

`loadArtifactChunk` writes the next offset to the content element. The click
handler reads the button's offset. That offset stays at 12,000. After the first
two pages, every later click loads the second page again.

The review executed the source function with a small DOM substitute and an
artifact made of three 12,000-character blocks. The request offsets were
`[0, 12000, 12000]`. The output was `A + B + B`, not `A + B + C`.
The interface therefore cannot show evidence beyond the second page. The saved
artifact and the API remain available; the failure is in the browser control.

Smallest useful correction: use one owner for the cursor. Remove the second
offset field. Define cursor units consistently with the Python slice operation;
JavaScript string length counts UTF-16 units, which can differ for some text.

Acceptance check: load at least three pages, a short final page, and text with
non-BMP characters. Confirm that each character appears once and loading stops.

### F6 — Medium: an unknown outcome permanently blocks unrelated actions

Evidence: `web/src/main.ts:45–56`, `web/src/main.ts:298–314`, and action keys at
`web/src/main.ts:329`, `343`, `349`, and `369`.

The browser stores unknown mutation outcomes in local storage. The key identifies
an action class, such as `create-agent`, `message:<agent-id>`, or `workspace`.
Every later submission with that key is disabled. There is no resolution,
inspection-acknowledgment, or removal path.

Thus, a lost response while creating Atlas also blocks a later attempt to create
Sage. A lost message response blocks different later messages to the same agent.
Reloading retains the block. The instruction to inspect current state does not
provide a way to continue after that inspection.

This finding was verified by tracing the storage write, all key consumers, and
the absence of a clearing path. It was not tested with a real dropped connection.

Smallest useful correction: retain the unresolved operation and its submitted
data as evidence. Give the user a way to inspect and resolve it, and distinguish
a new action from replay of that operation. Do not automatically retry an action
whose result is unknown. Do not solve this by silently clearing all blocks on reload.

Acceptance check: lose a mutation response, reload, inspect the state, and submit
a distinct action. The original operation must stay unresolved until explicit
resolution; the distinct action must not be permanently disabled.

## Structural future risks and likely refactors

These items are not additional verified defects.

### Whole-log reads can make request fitting expensive

`Engine._input` reads the full event log on each request estimate
(`src/metacognitron/core/engine.py:164–211`). `_fit_observation` repeats estimates during a binary
search (`src/metacognitron/core/engine.py:490–520`). Completed tool outputs are saved in both the
event payload and the artifact store. Expense summaries also read the complete
ledger (`src/metacognitron/core/ledger.py:25–30`, `186–210`).

The current limits bound a task, but saved swarm expenses accumulate across tasks.
No latency failure was measured. Retain the simple storage design for now. If a
representative long run shows a delay, first derive the action-reference projection
once per event boundary and avoid repeated full parsing in one fit operation.
Keep the complete original evidence. Do not add a general cache or storage service
without a measurement.

### Interrupted JSONL writes need a recovery test

`RunStore.events` and `ExpenseLedger.records` parse every nonempty line as complete
JSON (`src/metacognitron/core/store.py:39–43`, `src/metacognitron/core/ledger.py:25–30`). File flush and `fsync`
reduce exposure, but they do not provide a reader policy for a partial final row.
The review did not force an operating-system crash during a write.

Before claiming crash-safe persistence, test a partial final event and expense
record. Retain the damaged evidence and distinguish an incomplete final record
from corruption in an earlier record. Do not silently discard unknown usage.

### Cross-task evidence reuse needs an explicit boundary

Shared notes persist, but `read_agent_artifact` reads the author's current run
(`src/metacognitron/swarm/tools.py:300–307`). After agent reuse, a note can refer to an older
artifact that this tool cannot locate. Active coordinator reservation limits the
current exposure. No cross-task evidence-reuse contract was established.

Retain current-run lookup if the board is intended only for current work. If
cross-task reuse becomes required, retain run identity with evidence references
and add direct lookup for that run. A general knowledge service is not justified.

### Two likely changes tested against current boundaries

| Change and evidence | Current edit path | Assessment |
|---|---|---|
| Enforce corrections before the next action; required by the coding prompt | Swarm receives correction; core validates returned response; tool boundary executes it | Keep these owners. Add the instruction-state check in the core. Do not move swarm messaging into the core. |
| Reuse peers safely across assignments; already supported by `assign_task` | Availability check, `start_task`, pending messages, run ownership, and scenario tests | Keep the synchronous availability check and parent reservation. Scope task-local queues at assignment. Do not add a second assignment system. |

## Roadmap and design alignment

The review used `AGENTS.md`, `README.md`, the four project documents, and the local
source design document in the Development docs library. The source
document is a proposal and research summary, not current acceptance evidence.
Its external paper claims were not independently rechecked.

The implementation supports the intended boundaries. the agent core imports no swarm or
web code. Provider requests use explicit records. Authored prompts are packaged
Markdown. Original outputs, action records, protected instructions, and editable
context have separate roles. The swarm owns scheduling and workspace tools; the
browser consumes actual state. No broad architectural replacement is warranted.

The implementation also provides all three evaluation treatments and explicit
thresholds. The source proposal called for paired single-agent evaluation before
swarm expansion. The swarm exists, but no live paired benchmark is recorded in
`docs/validation.md`. This is an acceptance gap, not evidence that model-directed edits improve or
reduces quality. The README correctly makes no general savings claim.

## Open questions and residual risk

### Checks completed for this review

| Check | Current result |
|---|---|
| `pdm run check` | Passed Ruff, mypy, and all 65 tests |
| `npm --prefix web run check` | Passed TypeScript and production build |
| Web build warning | Main JavaScript bundle was 604.57 kB, 154.36 kB gzip; warning only |
| Controlled failure cases | Repeated F1 through F5 with fake providers or a DOM substitute |
| F6 verification | Source and call-path inspection |

The provider tests use mocked HTTP. No paid model requests, deployment, publication,
or live browser rendering check ran during this review. Historical live checks in
`docs/validation.md` were read as prior evidence, not repeated or claimed as new
acceptance. The generated workspace examples and local task histories were not
reviewed as application source. Rates were not checked against current provider
pricing. Shell execution remains a trusted local capability, as documented.

### Test and setup gaps

- Cancellation tests let Python handlers record unknown costs. They do not cover
  process loss before response persistence.
- Steering tests cover delivery on later requests. They miss the response that is
  already in flight and the stopped-task queue case.
- Context-edit tests miss the constrained-budget placeholder case.
- `web/package.json:7–10` runs type checking and a build. There are no retained
  browser behavior tests. Historical manual checks do not replace pagination and
  lost-response regression tests.
- Perfect Doc is installed, but this repository has no Perfect Doc configuration
  or documented offline documentation command. The aggregate Python check omits
  documentation checks (`pyproject.toml:35–38`). The required setup is missing.
  This review does not change project configuration to repair that gap.

The two review reports passed `perfect-doc --no-banner check --offline docs/reviews`
with default rules. This checks the new reports; it does not supply the missing
repository contract or validate the complete documentation collection.

## Follow-up actions with the highest verified benefit

1. Prevent stale responses from executing after protected instructions change.
2. Reconcile outstanding provider requests into the shared expense ledger before
   any restarted task can spend.
3. Fix context-edit budget validation and isolate pending corrections by task.
4. Give artifact pagination one cursor owner and add focused browser tests.
5. Add a safe resolution path for unknown browser operations.
6. Configure Perfect Doc and include its offline command in the aggregate check.
7. Run the planned paired evaluation before making quality or cost claims.

Keep the existing package boundaries, audit records, conservative unknown-action
handling, and simple local deployment. The findings require focused corrections.
They do not justify a new framework, schema version, or compatibility layer.
