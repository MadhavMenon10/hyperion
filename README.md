# Hyperion

Hyperion is an LLM agent that does the job of a performance engineer on a multi-tenant KVM host. Given a workload, a goal and a budget, it investigates with read-only probes, names the cause of a problem, tests each change in a controlled experiment, and keeps only what measurably helps. It must also recognize when the right move is to change nothing.

This is the IE 421 project. The design is in the team's project plan (v2). This repository is built from scratch and does not fork TuxBot.

## Status

| Part | State |
| --- | --- |
| Knob catalog, safety gate, state store, budget governor, guard, verdict statistics, untrusted-text handling, audit log | Done, tested |
| LLM agents (Engineer, Reviewer), typed tools, episode loop, CLI | Next commit |
| Real backend for the AWS testbed (libvirt, sysfs, guest agent) | Needs the AWS testbed |
| Scenario injectors, baselines, grader | Later |

## How it is put together

Two LLM agents decide what to investigate and what to change. Plain code checks, applies, measures and judges every change.

| Module | Role | LLM? |
| --- | --- | --- |
| `catalog.py`, `data/knobs.yaml` | The only knobs the agent may touch, each with type, range, step limit, restart need and risk | No |
| `gate.py` | Refuses any change outside the catalog, out of range, too large a step, on reserved CPUs, or without cited evidence | No |
| `state.py` | Evidence store, hypothesis ledger, experiment log and settings stack. Every claim must cite evidence IDs that exist | No |
| `stats.py` | Interleaved-control verdict with a bootstrap confidence interval against the noise floor | No |
| `guard.py` | Flags any tenant whose watched metric worsens beyond the harm limit in a window, so the change is reverted | No |
| `budget.py` | Hard caps on LLM calls, dollars, tool calls, experiments and wall time | No |
| `untrusted.py` | Neutralizes text read from inside guests before any LLM sees it | No |
| `audit.py` | JSONL audit log with secret redaction | No |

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
