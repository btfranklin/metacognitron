# Routing evaluation

Run the routing evaluation from the repository root.

```sh
pdm run python -m metacognitron.swarm.routing_eval
```

This command uses paid APIs. It loads the same credentials and routing settings as
the local service. The default run uses fixed and Auto Code routing.
Use `--policies` with a space-separated list to select policies. Use `--repeats`
to repeat the paired tasks. The order rotates by task and repeat.

Each policy gets the same two Python repair tasks and the same limits. Each
trial starts with a new workspace and an empty service data directory. It uses
one agent, no shell tools, at most 12 worker turns, and a 150-second time limit.
The estimated cost limit is $1.00 per trial. For one repeat, the combined
estimated limit is $4.00. An unknown charge prevents a complete cost total.

The report starts with the task prompts, fixture hashes, and limits. It is
updated after every trial. It includes the requested model, the actual model
reported by the provider, worker expenses, elapsed time, and
failed checks. Use `--output` to set the report path. By default, the command
writes the report and the trial directories under `.metacognitron/routing-evals`.

Private checks run after the agent stops. They check the requested fixes,
exact codes, order, and preserved files. The checks execute the generated
Python code locally with a time limit and with an empty environment.
Use this harness for its supplied tasks and trusted endpoints. The local
process has the current user's file access.

A run succeeds when the agent completes and all checks pass. The retention
measure covers the contract and file scope in these tasks. It measures the
delivered code. A successful trial does not show that the model would
retain instructions through context edits or a long task. Use the separate
[context evaluation](evaluation.md) for that question.

Compare paired task results before comparing elapsed time or cost. A blocked
provider, an incomplete cost, or two successful small repairs give limited
evidence for a change to the default policy.

## Live comparison on November 28, 2026

This historical comparison included two experimental selectors for per-turn selection. The current service uses selectors only when it creates a worker.
Each configuration ran each task once in sequence. The fixed Gemini control ran
after the four-policy comparison. All ten runs completed and passed all four
checks for their task. Median time includes selection and worker calls. Cost is
the sum for both tasks, including selector calls. Direct costs use the saved
token rates. Routed costs use OpenRouter receipts.

| Policy | Worker served | Tasks passed | Worker turns | Median time per task | Total USD |
|---|---|---:|---:|---:|---:|
| Fixed OpenAI | GPT-6.1 Sol | 2/2 | 18 | 21.23 s | 0.11931 |
| Luna | Gemini 4 Hydrogen | 2/2 | 7 | 10.57 s | 0.05794 |
| Jev | Gemini 4 Hydrogen | 2/2 | 6 | 8.63 s | 0.04784 |
| Auto Code | GPT-6.2 Sol | 2/2 | 13 | 14.17 s | 0.12529 |
| Fixed Google | Gemini 4 Hydrogen | 2/2 | 6 | 8.87 s | 0.04878 |

Luna selected Gemini on all seven turns. Its decision calls took a median of
166 ms and cost $0.00078 in total. Jev selected Gemini on all six turns. Its
decision calls took a median of 194 ms and cost $0.00035 in total. Fixed Gemini
achieved the same quality. These small repairs did not establish a benefit from
changing models during a task.

In the first comparison, OpenRouter rejected both Auto Code requests. Its
coding policy had no eligible measured model in the two-model pool. The final
comparison used Auto Code's own pool with a price ceiling of $2.50 per million
input tokens, $10 per million output tokens, and $0 per request. The table
includes completed comparison trials only. The initial trials and diagnostic
requests are separate.

A separate handoff test kept one agent and one run. Luna chose Gemini 4 Hydrogen
for three lookup turns. After a user instruction changed the assignment to a
cross-file diagnosis, Luna chose GPT-6.1 Sol for the next eight turns. The final
answer retained the exact lookup marker and identified both the concurrent
delivery and the crash-after-charge failure. All 22 selector and worker calls
had priced usage. The estimate for this test was $0.07151.
