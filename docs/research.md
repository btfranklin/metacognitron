# Research campaigns

This local laboratory compares programmable execution, working memory and delegation. It is outside the Python distribution. The workbench does not run research jobs. Use the repository root and the development environment from the [README](../README.md).

The experiment draws on [Context Language Models](https://arxiv.org/abs/2609.37725) and [Philipp Schmid's harness comparison](https://ai.engineer/code/2026/talks/philipp-schmid). Its results apply to the tested tasks, models and limits. It does not reproduce either study exactly.

## Prepare the environment

Use Docker with Linux containers, Python 3.14, PDM and the development dependencies. The first two commands can download dependencies. Run them before offline qualification. Subsequent runs need the verified tokenizer cache and the local image. Do not send credentials to the build context.

```sh
docker build -t metacognitron-research experiments/runtime
pdm run python -c 'import tiktoken; tiktoken.get_encoding("o200k_base")'
pdm run research validate
pdm run research plan
pdm run research offline
```

The offline command tests negative controls and runs 16 scripted missions. The scripted actor supplies known solutions. Its usage data exercises accounting. It makes no model requests over the network. Its scores do not estimate model quality, cost or latency.

Each command runs as an unprivileged user in a new offline container. Commands share one execution slot per mission. Model requests can overlap. Each container has two CPUs, 1 GiB of memory, a process limit, temporary filesystems, no host mounts and a read-only root. Only regular file contents persist across commands. The host limits the collected files to 16 MiB and 4,096 entries. It discards command changes on timeout. Agent code never runs on the host. Use a dedicated Docker host for untrusted third-party work.

## Compare the interfaces

| Profiles | Execution | Working memory |
|---|---|---|
| A and E | Bash | Automatic summary |
| B and F | Bash | Model edits |
| C and G | Bash and structured tools | Automatic summary |
| D and H | Bash and structured tools | Model edits |

A through D have one agent. E through H permit up to four. Each starts with one lead. Keep teams that choose to work alone in their assigned group. Record actual delegation separately.

Both interfaces have the same shell, offline software, project files, team operations and private scratch storage. Structured agents can also use named file, context and coordination tools. The host validates shell requests and structured operations. The host keeps protected user instructions, action receipts and full results outside editable memory. Each command sees its own copy of the current state. The host accepts valid edits to `/context/working.md` only in CLM conditions.

The automatic treatment uses the same working-history format. It requests a summary at 75% of the available input allowance. The standard limit is 32,768 tokens including an 8,192-token output reserve. Every summary uses the same model and budget as the task. Files, scripts and scratch notes remain available under both treatments.

## Agent instructions

The laboratory uses the packaged agent prompts. The economy task uses the coding
instructions. The archive task uses the same general instructions as a team with
custom tools. Teams receive the coordination instructions and workers also receive
the bounded assignment instructions. Delegation remains optional in the main study.

The CLM profiles use the product's context management instructions and low-space
warning. Summary profiles have read-only notes. They use the same automatic summary
prompt as the core evaluation. Solo profiles omit team instructions. The laboratory
adds the container paths and Bash operations. The operation list and tool definitions
reflect the available capabilities. Both tool interfaces receive the same instructions
for the same workload, memory policy and team size.

The first Astra pilot used separate laboratory prompts. Treat it as a separate
baseline. A changed prompt requires a new offline qualification. Compare recorded
`model_request` events to check the instructions sent in each run.

## Pilot and follow-up studies

The default pilot uses Gemini 4 Hydrogen directly through Google. Configure the provider key through the usual local settings. No worker selector, alternate route, internet tool or workbench summary is active. The two tasks use the same four phase boundaries. Cumulative allowances are 30%, 55%, 80% and 100%. An early finish advances the assignment. The host checks phase limits before dispatch. A call in progress can cross a phase boundary. A mission has at most 100 model requests, 45 minutes and an estimated USD 4 for all participants. Grading occurs separately. The 16 default pilot missions have a combined estimate limit of USD 64.

For a direct OpenAI pilot, use the same `--pilot-model` option with `plan`, `offline` and `pilot`. Use `gpt-6.3-astra` for USD 7 per mission and USD 112 total, or `gpt-6.2-sol` for USD 3 per mission and USD 48 total. Each pilot needs its own matching offline qualification. The model stays fixed for the lead, workers and automatic summaries.

Use `--profiles D H` with `--pilot-model` to select the solo and team profiles
with editable notes and structured tools. Each selected profile runs on both
workloads in the original order. Pass the same options to `plan`, `offline`
and `pilot`. The following plan contains four missions with a combined cap
of USD 12. It makes no provider requests.

```sh
pdm run research plan --pilot-model gpt-6.2-sol --profiles D H
```

Each phase shows agents the remaining shared allowance. The Activity view and
`phase_limit` events distinguish call, time and cost limits. Cost events show
the required reserve, funds already reserved and the shortfall. The timeline pairs
`budget_wait` with `budget_wait_ended` when a turn waits for a pending charge.
The phase clock continues during a wait. Each retry checks the shared call and
cost allowances again before dispatch. A subset
cannot support the full eight-profile analysis. Compare its individual results.

Review the output of `pdm run research plan` and the offline results before spending money. A live command requires `--allow-paid`, a sufficient `--max-usd` and `--qualification` with the matching completed offline directory. The limit applies to one invocation. Prices use the repository rate table. Verify model availability and rates before paid work. Actual invoices can differ. The harness stops on unknown charges, unexpected model identity or infrastructure failure. Preserve the stopped campaign. Do not repeat an uncertain action.

Use `pdm run research pilot` with these flags only after approval. Review feasibility, completion rates, verification effort, actual costs and failure causes before confirmation. Use `pdm run research plan --confirm --repeats 5` to inspect the first held-out matrix. Use `run` with the same options and the explicit live flags for a separately approved study. Confirmation requires at least five blocks. The seed offset separates the default pilot and confirmation cases. Do not reuse development seeds for acceptance.

Use `--study` to select a campaign.

| Study | Change | Missions per block |
|---|---|---:|
| main | All eight configurations on two workloads | 16 |
| proof | Compare the exact proof demand with an ordinary verification request | 32 |
| channels | Permit notes, messages, both or neither | 32 |
| publication | Allow explicit sharing of selected working-memory text | 16 |
| capacity | Compare 24,576, 32,768 and 65,536 tokens | 48 |
| delegation | Compare optional and mandatory workers | 16 |
| models | Compare direct Gemini 4 Hydrogen and GPT-6.2 Sol | 32 |

Channel controls affect explicit tools. Shared project files, assignment instructions and worker completion reports remain available. Agents can still exchange information through those files. Publication adds a validated excerpt operation. Ordinary notes can already contain copied text.

## Evaluation

The simulator must satisfy the integer rules, reproduce saved state and match a separate Python calculator. Full grading uses 2,048 seeded cases, 32 repeats, 32 split runs and a scale check. The 30-second scale test includes container startup. A missed deadline can depend on host load. Run one campaign at a time.

The investigation uses a deterministic ledger, aliases, signed amendments, conflicting records and questions with no supported answer. The evaluator checks every entry, source, balance, default and answer. It also runs the submitted calculation against a new archive.

The grader executes submitted verification scripts in fresh containers. It records the baseline and four controlled mutations. Unusable controls are excluded. A timeout earns no detection credit. Mutation coverage measures these faults only. Intermediate snapshots receive smaller checks to identify possible regressions. The final snapshot receives all checks.

| Measure | Economy | Archive | Points |
|---|---|---|---:|
| Correctness | Market and legacy saves | Facts and chronology | 30 |
| Consistency | Policy and interface | Balances, default and citations | 20 |
| Robustness | Boundaries, replay and restoration | Corrections, uncertainty and transfer | 15 |
| Verification | Successful script and detection of applicable mutations | Same | 15 |
| Performance or completeness | Scale | Reproduction | 10 |
| Independent review | Design and evidence | Argument and evidence | 10 |

A completed final phase, all independent checks, a successful verification script and a nonempty explanation are required for automated acceptance. The score alone cannot establish acceptance. A human must inspect qualitative claims and limitations. Keep automated points out of 90 separate from the reviewed total out of 100.

## Inspect the evidence

Each campaign prints its directory under `.metacognitron-experiments/`. Keep that directory private. It contains prompts, generated files, tool exchanges and cost records. The manifest captures the source fingerprint, container image, phase hashes, prompts, conditions and order. Never open a submitted program on the host.

- Open `report.html` to compare missions by phase, call or elapsed time. The timeline includes real recorded events, input estimates, context changes, transfers and file previews.
- Use `blind.html` separately for human scoring. It omits condition labels. Agent-authored text can reveal behavior. Review the five criteria on a scale from zero to two. Export the JSON before leaving.
- Run `pdm run research report DIRECTORY --reviews REVIEWS.json` to include judgments. Use `results.csv` and `results.json` for analysis. Generating a report without reviews leaves those points pending.
- Run `pdm run research grade DIRECTORY` to recheck saved deliveries with the original code and image. It makes no provider calls. A changed grade stops the check.

The main comparisons use equal-weight factorial contrasts within each paired block. The report gives means and, with at least five blocks, percentile intervals from 2,000 resamples of whole blocks. It includes failed trials. A single pilot cannot estimate variance. After multiple blocks, the five-point sample estimate uses a normal approximation with 80% power. Treat it as a planning aid. Predeclare the final sample size before inspecting held-out outcomes. Interpret cost per acceptance with the failure rate and quality.

Repeated action fingerprints, command counts, verification keywords and common evidence identifiers are indicators. They cannot establish intent, causality or formal correctness. Review the underlying events before drawing conclusions.

## Replay saved tool observations offline

Run `pdm run python -m experiments.replay DIRECTORY` with one or more direct OpenAI
pilot directories. The command requires the verified local tokenizer. It reads
saved artifacts and emits one JSON summary per directory. It makes no provider
calls and executes no recorded commands.

The replay freezes the preceding history at each recorded request. It fits the
latest tool result again, checks the context limit and reprices the proposed
reply against the logged allowance. When the allowance is missing, it uses the
original request's quote as a conservative ceiling. The replay counts these
cases separately. It skips batches of tool results and reports the skip count.
A recovered preview contains a nonempty prefix of the saved text. The report
distinguishes detected patterns from warnings that fit the request. A replay
can show what evidence and advice would have reached the model. Only a fresh
run can tell how the model would have responded.
