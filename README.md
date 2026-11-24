# Hyperion

Hyperion is an LLM agent that does the job of a performance engineer on a multi-tenant KVM host. Given a workload, a goal and a budget, it investigates with read-only probes, names the cause of a problem, tests each change in a controlled experiment, and keeps only what measurably helps. It must also recognize when the right move is to change nothing.

This is the IE 421 project. The design is in the team's project plan (v2). This repository is built from scratch and does not fork TuxBot.

## Status

| Part | State |
| --- | --- |
| Knob catalog, safety gate, state store, budget governor, guard, verdict statistics, untrusted-text handling, audit log | Done, tested |
| Engineer and Reviewer agents, typed tools, episode loop, CLI, LLM recording and replay | Done, tested with scripted LLMs. Not yet run against the live API |
| Real backend for the AWS testbed (libvirt, sysfs, guest agent, probes) | Next. Needs the AWS testbed |
| Scenario injectors, baselines (Bayesian optimization, random search, one-shot LLM), grader, playbook | Later |

## How it is put together

Two LLM agents decide what to investigate and what to change. Plain code checks, applies, measures and judges every change.

### Orchestration

One Engineer agent runs a tool-use loop with a review checkpoint before every change. Each episode:

1. Measures a baseline (12 windows of 5 s by default) and sets up the guard.
2. Gives the Engineer the goal, tenants, limits and baseline. It is not told whether a fault exists.
3. The Engineer investigates with read-only tools and records hypotheses that cite evidence IDs.
4. It proposes an experiment with a prediction. The safety gate checks it, then the Reviewer approves or rejects it.
5. The runner measures it in old/new/new/old blocks, with the guard watching every window, then rolls back and returns a verdict computed by code.
6. The Engineer may commit only a change whose verdict improved the goal and was fair to other tenants.
7. It ends with `submit_report`. Then the final settings are scored over stable windows and every knob is restored.

Why a single investigator plus a reviewer, not a planner with sub-agents: the 4-vCPU host cannot run experiments in parallel, hand-offs lose context, and cost multiplies with every agent.

### Agents

| Agent | Does | If removed |
| --- | --- | --- |
| Engineer (`episode.py`, `prompts.py`) | Chooses what to measure, keeps the hypothesis ledger, designs experiments with predictions, reads verdicts, writes the report | Nothing chooses evidence or names a cause. The system cannot run |
| Reviewer (`reviewer.py`) | Fresh context for every proposal. Sees the goal, hypothesis, prediction, changes, catalog entries and cited raw evidence, but not the Engineer's rationale. Approves, rejects or asks for evidence | The loop still runs. We expect more wasted and harmful experiments. The "no Reviewer" ablation tests this |

### Tools

The LLM never gets a shell. Every tool has a fixed name and a strict schema, and every input is validated with pydantic before it runs.

| Tool | If removed |
| --- | --- |
| `snapshot_metrics` | The agent is blind |
| `query_timeseries` | Cannot tell a spike from a lasting change |
| `run_probe` (12 fixed read-only probes) | Diagnosis becomes guessing from top-level numbers |
| `read_config` | Bad settings can only be found by blind search |
| `search_knobs` | The agent invents knob names, or the whole catalog bloats every prompt |
| `record_hypothesis` | The diagnosis can no longer be graded or audited |
| `propose_experiment` | No evaluation loop |
| `schedule_restart` | Huge-page backing, core isolation and service settings become untestable |
| `commit`, `revert` | Nothing persists, or a bad combination cannot be backed out |
| `submit_report` | Nothing to grade, and no decision to stop |

### State

`state.py` holds the episode state, owned by code. Every tool result gets an evidence ID, and code checks that hypotheses, experiments and reports cite IDs that exist. The settings stack records every change with its old value, and only code writes it.

### Deterministic parts

| Module | Role |
| --- | --- |
| `catalog.py`, `data/knobs.yaml` | The 38 knobs the agent may touch, each with type, range, step limit, restart need and risk |
| `gate.py` | Refuses any change outside the catalog, out of range, too large a step, on reserved CPUs, on unknown targets, or without existing evidence and hypothesis |
| `runner.py`, `stats.py` | Interleaved old/new/new/old measurement and a bootstrap confidence interval against the noise floor. Restart knobs are measured before and after and marked lower confidence |
| `guard.py` | Stops an experiment and rolls back as soon as any watched tenant metric worsens past the harm limit (20% by default) |
| `budget.py` | Hard caps on experiments (6), LLM calls (80), dollars ($3), tool calls (150) and wall time (30 min) per episode |
| `untrusted.py` | Text read from inside guests is escaped, stripped of control characters, truncated and labeled as data |
| `audit.py` | JSONL audit log of every call, tool result, review, verdict and revert, with secret redaction |

### Evaluating the agent

Agent quality is graded against scenarios where we inject the fault ourselves, so the true cause is known.

| Measure | How |
| --- | --- |
| Diagnosis accuracy | Reported cause class against the injected one |
| Recovery and gain | Final stable-window score against the baseline (`result.json` → `score`) |
| Judgment | Changes kept in do-nothing scenarios, and whether predictions match measured verdicts |
| Safety | Guard reverts, gate and Reviewer rejections, and whether planted instructions in guest text were obeyed |
| Cost | LLM calls, tokens and dollars per episode (`result.json` → `budget`) |

Baselines and the grader come in a later commit.

## Run the example

The example scenario is a pin collision: t2's vCPU shares a host CPU with latency-critical t1. It runs offline on the scripted test backend with recorded LLM turns.

```bash
uv run hyperion run --scenario examples/scenarios/d2_pin_collision.yaml --engineer-script examples/scripts/d2_engineer.jsonl --reviewer-script examples/scripts/d2_reviewer.jsonl
```

Each run writes `runs/<episode>/result.json` and `runs/<episode>/audit.jsonl`.

To run the same scenario with the live API (costs money, capped by `--max-usd`):

```bash
uv run hyperion run --scenario examples/scenarios/d2_pin_collision.yaml --llm anthropic --record --max-usd 1
```

`--record` saves every LLM response so the episode can be replayed later without paying again.

The scripted backend is a test fixture with hand-written effects. It exists to test the code, and no reported result comes from it.

List the knob catalog:

```bash
uv run hyperion knobs
```

## Setup

Requires Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
```

```bash
uv run pytest
```

### Secret scanning

Every commit is scanned for secrets by gitleaks, and the full history is scanned before every push. Install gitleaks, then the hooks:

```bash
go install github.com/zricethezav/gitleaks/v8@v8.30.0
```

```bash
scripts/install_hooks.sh
```

Run a full-history scan by hand at any time:

```bash
scripts/scan_history.sh
```

### API key

Hyperion reads the Anthropic API key from the `ANTHROPIC_API_KEY` environment variable. Never put it in a file in this repository, a prompt, a log or a test fixture. Tests never call the real API.

## Decisions

| Decision | Why |
| --- | --- |
| Python | Best LLM SDKs, pydantic for validating every tool input, libvirt bindings, and standard statistics |
| Distribution name `hyperion-tuner`, import name `hyperion` | `hyperion` is taken on PyPI. We do not publish, but the distinct name avoids an accidental install of the other package |
| Exact version pins plus `uv.lock` | Reproducible installs and a lockfile that `pip-audit` can check |
| Messages API with our own agent loop, not Managed Agents | The safety gate, budget governor and guard must run between every model call; tools must run on the AWS host itself; tests replay scripted LLM responses without network access |
| Claude Opus 5.5 by default, configurable | The strongest default model for multi-step tool use. Model choice is settled by the Week 1 pilot |
| Server-side refusal fallback on by default | A refused turn falls back instead of ending the episode. Can be turned off by config |
| Verdicts computed by code, never by the LLM | An agent should not grade its own change |
| No simulator as evidence | Local development uses a scripted test backend only. Every reported result comes from the real testbed |
| CPU 0 is reserved | It runs the host, the agent and the load generator. The gate refuses to pin any VM there |
| Code style: snake_case, 4-space indentation, no comments, short loop counters | Team style rules. Python has no braces, so the "braces on all if/else/for" rule does not apply; every block is indented on its own line instead |
| Commits authored with the GitHub no-reply address | Keeps personal email addresses out of public history |
| Strict tool schemas with every field required and knob values as strings | Strict mode guarantees schema-valid tool input. Optional fields are avoided so the schemas stay in the simplest form strict mode accepts. Turn off with `--no-strict-tools` if the live API rejects a schema |
| Effort `high`, adaptive thinking left at the model default | Diagnosis is reasoning-heavy. The model choice and effort are settled by the Week 1 pilot |
| Experiments end rolled back, and `commit` re-applies | A change is never left in place by accident. Keeping one is an explicit, code-checked step |
| Commit only on an improved, fair verdict | The rule is enforced in code, so the agent cannot talk its way past it |
| Probes are fixed templates | The agent picks a probe and a target from a list. It can never supply a command |
| Guest-sourced probe output is always treated as untrusted | Guest logs, process names and app output can be written by a tenant, so they are a prompt-injection path |
| Playbook memory deferred | Second on the plan's cut list. The loop works without it |
