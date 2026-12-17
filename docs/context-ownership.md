# Who controls working context?

**Accepted design decision · December 2026**

The agent decides what to keep in working memory and how to use it.
The harness makes evidence available, reports constraints and enforces limits.
An application defines what counts as an acceptable result for its own task.

Use this decision when changing prompts, request construction, tools, team
coordination or completion rules. It applies to the library and its workbench.
The [research harness](research.md) may deliberately change these conditions
for an experiment.

## Why this boundary matters

An agent can carry the wrong conclusion forward even when it has access to
the right evidence. It can also fail because the harness hid the evidence or
left no room for a context edit. Those failures can look identical in the
final answer. Inspect the request the agent actually received before deciding
which component to change.

[Context Language Models](https://arxiv.org/abs/2609.37725) gives the model
control of its live context through an editable file. The authors also
describe reminders near a context limit and different overflow policies
across tasks in their [experimental setup](https://arxiv.org/html/2609.37725v1).
Metacognitron adapts that approach to provider APIs. Each agent can replace
or patch its working notes. The harness rebuilds the next request from the
revised notes and protected state.

## Who decides what?

| Concern | Harness | Agent | Consuming application |
|---|---|---|---|
| Working memory | Expose versioned edits, available space and full results by reference | Choose what to keep, retrieve, revise or forget | Supply the task and authorized data |
| Evidence | Preserve originals and action outcomes | Interpret evidence and reconcile conflicts | Supply independent checks when available |
| Resources | Measure use and enforce cost, time, call and context limits | Allocate remaining effort | Set limits and permitted models |
| Tools and teams | Enforce permissions, deliver messages and preserve assignment ownership | Choose tools, collaborators and strategy within scope | Grant capabilities and set any task-specific restrictions |
| Completion | Honor protected instructions, pending assignments and explicit validation | Verify the latest requirements and deliver the result | Define acceptance rules, for example with a completion validator |

The original request, user corrections, authorization boundaries, action
receipts and expense records remain outside editable notes. An agent cannot
erase a prior action by deleting its notes. An action with an unknown
outcome stays stopped for inspection.

## How to apply the decision

- **Show what happened.** A repeated read may be deliberate. Tell the agent
  when recent reads returned the same evidence. Leave the next move open.
  A warning grants no permissions and blocks no action.
- **Preserve the ability to edit.** When the usual tool definitions crowd out
  even a minimum reply, first try a request with just the context editor.
  Retain the instructions, notes, runtime observations and tool exchange.
  The agent can edit or answer. The same budgets and completion checks apply.
  If it cannot fit or pay for that request, stop with a reason. Never silently
  rewrite the notes, replay an action or spend beyond the configured limits.
- **Keep task knowledge with its owner.** If a corrected ledger contradicts
  a report, the agent must reconcile them. A finance application can validate
  the two outputs. The core has no general basis for deciding which documents
  depend on a ledger, what a report must contain or how a team must divide work.

## Review questions

1. What did the agent see? Check the actual request, saved evidence and remaining
   allowance. Distinguish a missing capability from a poor choice.
2. Who decides what information matters after this change? Can the agent
   still choose a different strategy, keep its notes or return a valid answer?
3. Is a new restriction required by a user instruction, a safety or resource
   limit, a provider constraint or an explicit application contract?
4. Would this rule still make sense for an unrelated task, such as editing a
   novel? Keep domain rules in the caller or evaluator.
5. Can we demonstrate the mechanism offline? For a live comparison, measure
   whether the intervention actually occurred, independent correctness,
   completion, latency and cost. Record failures and mixed outcomes too.

A poor benchmark result alone does not justify another standing instruction.
Revisit this decision explicitly if a proposed change transfers ownership of
working memory or task strategy to the harness.

See [engine behavior](implementation.md) for the mechanics and
[research findings](research.md#findings-and-limits) for the observations
behind these decisions.
