# Deep code elegance and beauty review

Later implementation changes are recorded in [review repairs and validation](2026-10-17-remediation.md).
This review retains its original findings and evidence.

Review date: 2026-10-17, America/Phoenix.

Scope: design clarity and maintenance experience in the agent core,
swarm service, browser code, tests, commands, and documents. This review followed
the separate deep codebase review. It used a small council for clarity and naming,
language conventions, and developer experience. The lead checked the observations
and combined them here. This is not a visual-design review or another defect list.
See the [codebase review](2026-10-17-codebase-review.md) for verified defects.

## First impression

Before detailed elegance checks, the lead recorded this impression:

> The package boundaries are clear, but state ownership is less clear inside the
> engine, scheduler, and browser entry point.

The reviewer orientations also found a clear map of three owners: the agent core, swarm,
and web. The small context, provider, artifact, and expense APIs appeared direct.
The README gave a short path from setup to a real task. Large engine and swarm
modules called for closer reading, but file size alone did not justify a split.

Detailed inspection supports the first part of that impression. The architecture
has a clear purpose and useful boundaries. It also limits the concern about large
modules: much of their code belongs to the lifecycle that they own. The strongest
maintenance concerns are specific hidden contracts and incomplete validation
workflows. A broad rewrite would make the project harder to understand.

This first impression was made after the correctness review. It is not presented
as an independent first encounter with the repository.

## What is beautiful

### The main idea is visible in small domain objects

`Context` has four fields and direct operations for protected instructions,
editable text, request messages, and snapshots (`src/metacognitron/core/context.py:8–55`). A reader
can see the product's central rule without tracing a framework. The constraint
list is copied in a snapshot, which makes ownership visible.

The provider-neutral records in `src/metacognitron/core/models.py:10–74` use frozen dataclasses.
They give requests, replies, usage, tools, and limits ordinary names and explicit
fields. The small `Provider` protocol in `src/metacognitron/core/provider.py:20–21` gives test
providers and the HTTP adapter the same clear boundary.

This is a good use of Python. It uses ordinary data and a small protocol to state
the design. Preserve these records and their useful validation. Do not replace
them with a configurable object hierarchy.

### The core accepts team facts without owning the team

`Swarm._engine` supplies `request_observations` and `completion_guard` callbacks
(`src/metacognitron/swarm/swarm.py:282–308`). `Engine._input` uses observations without
importing swarm code (`src/metacognitron/core/engine.py:163–211`).

These callbacks have specific jobs. A maintainer can change team snapshots or
completion policy in the swarm while keeping the agent request loop. The boundary
is small enough to understand at its call site. A generic event bus or scheduler
interface would add concepts without an established need.

### Important operations have direct names

The complete calls express useful differences:

```python
await provider.complete(request)
reference = store.save_artifact(text)
text = store.read_artifact(reference)
engine.steer(text)
await engine.checkpoint()
```

The documented API in `docs/implementation.md:40–56` uses the same vocabulary.
These names communicate request, storage, retrieval, steering, and persistence.
There is no useful reason to rename them.

`assign_task` and `delegate_task` also deserve protection. One reuses an existing
peer; the other creates a worker and then uses the assignment path
(`src/metacognitron/swarm/tools.py:86–96`, `270–281`). A single method with a creation flag
would make that resource effect less visible.

### The visual effect has a real lifecycle owner

`SelectionPlasma` owns its geometry, shader materials, update behavior, and cleanup
(`web/src/plasma.ts:74–160`). The scene constructs it, sets its color, updates it,
and disposes it with the agent form (`web/src/scene.ts:401–423`, `619`).

That class earns its place because it owns resources and behavior. The scene can
change an agent's form without knowing the shader's internal operations. This is
a better boundary than a collection of unrelated visual helper functions.

The broader scene also has explicit cleanup for listeners, the animation frame,
the resize observer, geometry, materials, and textures (`web/src/scene.ts:175–201`).
These visible lifetimes help a maintainer reason about a stateful renderer.

### The Python tests explain why the design exists

`tests/test_core_integration.py:46–105` deletes working context while checking
protected values and saved action evidence, then checks retrieval of a large
result. These are understandable examples of the system's purpose.

`tests/test_swarm_coordination.py:61–149` uses actual child engines, workspace
writes, saved evidence, expenses, and restart behavior with controlled providers.
`tests/test_team_awareness.py:70–106` uses named events to control the moment a
request is in flight. It then checks that peer observations and user corrections
have different destinations.

These tests help a maintainer learn the contract. Keep their real filesystem and
ledger assertions. Small local provider doubles are acceptable when they make
the scenario easier to read. Repetition alone is not a reason for a shared test
framework.

### Documents distinguish evidence from claims

The README maps each directory to its responsibility. The evaluation guide says
what the caller must supply and requires scoring from outcomes, not model claims
(`docs/evaluation.md:38–55`). The validation document separates offline checks,
historical live results, and work that did not run.

This makes the project easier to assess. Keep the dates and limits of historical
evidence. A later successful build must not replace them with a broad claim of
live acceptance or cost improvement.

## What causes maintenance difficulty

### Message authority is hidden in an optional argument

`Swarm.message` has two paths selected by whether `sender` is present
(`src/metacognitron/swarm/swarm.py:406–434`). The HTTP route omits it; a coding tool supplies
it. The first path changes protected instructions and propagates them to current
workers. The second path adds an editable peer observation.

The distinction is intentional and tested. The maintenance cost is that a caller
must remember the meaning of an omitted argument or open the implementation to
discover the authority of the message.

Current representative calls:

```python
swarm.message(agent_id, body.text)
self.swarm.message(target, text, sender=self.agent_id)
```

A possible small improvement:

```python
swarm.send_user_message(agent_id, body.text)
self.swarm.send_peer_observation(target, text, sender=self.agent_id)
```

The optional authority switch disappears. Two direct operations remain. Keep
shared persistence and wake behavior simple. Preserve worker propagation, task
identity, observation queues, wake rules, and event records. No message hierarchy
or routing service is needed.

The HTTP route and model tool names are external contracts and can remain as they
are. Repository callers are visible, but external Python consumers were not
inventoried. Check that boundary before removing a Python method. Do not add a
compatibility wrapper without a real consumer that needs it.

Retaining the current method is reasonable if this policy stays stable. The next
change to worker propagation or a new message source is the condition to revisit
the split. This is clarity guidance, not a separate defect finding.

### Browser state and markup require too much simultaneous reading

`web/src/main.ts` owns server snapshots, selection, caches, dialogs, mutation
outcomes, artifact retrieval, and HTML rendering. The initial state is visible
at lines 87–96; dialogs are at lines 294–321; artifact controls are at lines
397–440. Several view templates and handlers compress many operations onto one
line. A maintainer must read data attributes, callbacks, and current selection
together to understand one interaction.

This is a locality and reading problem, not an objection to plain DOM code.
Keep the small framework-free interface. Start by formatting the affected
templates and handlers for readable changes. When changing a dialog, keep its
state, cursor, and event handlers together. Extract a small artifact-dialog module
only if it gives that interaction one clear owner. Do not add a state framework,
generic component layer, or a folder for each function.

Under that limited extraction, artifact-specific DOM access and cursor handling
leave `main.ts`; application selection and server state remain there. Preserve
escaped output, error reporting, and dialog behavior. If moving the code only
requires more global callbacks, retain it in place and improve local structure.

The existing `AgentStatus` union also offers one small language improvement.
Both color tables accept any string (`web/src/main.ts:24–28`,
`web/src/scene.ts:11–15`), although their callers use the finite status type from
`web/src/types.ts:1`. On the next status change, use that existing type as the key:

```typescript
// Current
const statusColor: Record<string, string> = { /* colors */ };

// Suggested
const statusColor: Record<AgentStatus, string> = { /* colors */ };
```

Use `Record<AgentStatus, number>` for the scene table. This lets the compiler show
a missing status entry. Keep the tables separate because CSS and Three.js need
different values. It adds no runtime abstraction and changes no public API.
Retain open string keys only if extensible statuses become an explicit contract.

### Validation knowledge is not fully available as commands

The Python checks are easy to find and run. The browser check runs TypeScript and
Vite only (`web/package.json:6–10`). The detailed scene, disclosure, viewport, and
motion checks in `docs/validation.md:31–60` have no retained test files or command.
Playwright is already a development dependency.

The next maintainer must reconstruct those checks before changing the browser.
Save a small set of representative checks with that existing tool. Give them one
named command and state whether it is part of the aggregate check. Start with
artifact pagination, state updates while a disclosure is open, unknown mutation
outcomes, and one scene attachment or reduced-motion case. Keep the dated evidence
document; remove the need to rely on unrecorded test procedures.

Documentation has a similar setup gap. Perfect Doc is installed, but there is no
repository contract or documented offline command. The Python aggregate check
contains only lint, type checking, and tests (`pyproject.toml:33–38`). Configure
the existing tool and add its offline command to the aggregate check. A second
documentation checker is not needed.

## Review-area summary

| Review area | Assessment |
|---|---|
| Intended structure | Clear owners for the agent core, swarm, and web; the code largely supports the documented map |
| Cognitive clarity | Strong small core records; message authority and browser interaction state need more local explanation |
| Python conventions | Dataclasses, protocols, explicit exceptions, and asynchronous methods fit the problem |
| TypeScript conventions | Strict checking, finite status types, and direct resource ownership help; dense DOM code and wider lookup types reduce the benefit |
| Names and composition | Most effect names are clear; the optional sender has a larger meaning than its call syntax shows |
| Tests and developer experience | Python scenarios teach the contracts; browser checks need a repeatable path |
| Documents | Useful entry points and honest evidence limits; missing repository documentation-check setup |
| Likely change | Focused changes fit existing owners; no plugin system or architectural rewrite is justified |

These are design assessments. No score is assigned. Formatting preferences,
file length, and repeated syntax are not treated as defects on their own.

## What to protect

- Keep protected instructions, working context, original action outcomes, and
  expense evidence distinct.
- Keep the core independent of HTTP, browser state, and swarm ownership.
- Keep the small provider protocol and explicit request/reply records.
- Keep direct assignment checks and the distinction between peer reuse and
  worker creation.
- Keep content-addressed artifacts and conservative handling of unknown actions.
- Keep resource ownership inside `SelectionPlasma` and `SwarmScene`.
- Keep controlled providers, exact-value assertions, real side-effect checks,
  and event-based synchronization in tests.
- Keep the simple tool dispatcher. Protocol definitions, execution, and visual
  activity are different responsibilities even when one new tool touches all three.

## Guidance

### Two likely changes

These are review assumptions supported by existing variants, not promised roadmap
items.

| Likely change | Required knowledge today | Smallest useful response |
|---|---|---|
| Change message delivery or continuation policy | `message`, `_wake`, `_run`, current worker ownership, and team tests | Make user-message and peer-observation entry points explicit when the policy next changes. Keep lower-authority observations separate. |
| Add a coding tool | Tool definition, `_execute`, activity mapping, and behavior tests | Retain these existing owners. Those edits are normal coordination. Consider shared metadata only if several additions repeat the same permission or activity rule. |

The separate correctness review found important steering and expense-recovery
risks. Use its reproductions and acceptance checks for those repairs. The positive
design assessment here does not close those findings.

For maintenance work, first make message authority and browser interaction state
easy to see. Then retain browser checks and configure documentation validation.
Keep the direct package design. Defer larger module splits until a specific change
shows that they reduce the number of concepts a maintainer must hold at once.

No application source was changed for this review. The baseline passed all 65
Python tests, TypeScript checks, and the production build. The web bundle warning
remains. The review did not repeat live model or visual-rendering acceptance.
