# Hyperion

Hyperion is an LLM agent that does the job of a performance engineer on a multi-tenant KVM host. Given a workload, a goal and a budget, it investigates with read-only probes, names the cause of a problem, tests each change in a controlled experiment, and keeps only what measurably helps. It must also recognize when the right move is to change nothing.

Final report (IE 421, Fall 2026, group 19): [REPORT.md](REPORT.md)

Every design choice, threshold and deviation is logged with its date and reason in [docs/decisions.md](docs/decisions.md). [docs/team-context.md](docs/team-context.md) holds the team's working rules from the build phase (last updated Nov 30).


## Status

The project is complete. The final agent and every baseline ran live on two AWS testbeds (madhav-1 and najam-1) in the finals, Dec 16 to 19, 2026. The results, the method and its limits are in [REPORT.md](REPORT.md).

| Part | State |
| --- | --- |
| Knob catalog, safety gate, state store, budget governor, guard, verdict statistics, untrusted-text handling, audit log | Done, tested, used in every final run |
| Engineer and Reviewer agents, typed tools, episode loop, CLI, LLM recording and replay | Done. Run against the live API in the finals, in three rounds: the frozen agent, a healthy reference (decision 31) and the final agent (decision 32) |
| Baselines (do nothing, reset to stock, expert profile, random search, Bayesian optimization, one-shot LLM), grader, benchmark runner | Done. All six ran beside the agent on every final scenario |
| Scenario catalog (23 files in `scenarios/`) | 11 dev, 10 held-out, 2 unassigned. 13 qualified and ran in the finals: dev D2, TR1, N2, D6 (najam-1) and X1, N1, D1 (madhav-1); held-out D5, D9, D10, N4 (najam-1) and D7, N3 (madhav-1). The rest failed qualification or were cut at the freeze (decision 28) |
| Testbed scripts, open-loop load generator (Go), metrics collector, `qualify` and `calibrate` | Run on both testbeds. Every final scenario was qualified on its testbed before use, and each testbed has its own verdict calibration (0.8 to 0.9% false positives per side) and healthy reference |
| KVM backend for the AWS testbed (libvirt, sysfs, cgroup v2, QEMU guest agent, 13 probes) | Validated with `check-backend` on both testbeds |
| Finals dashboard (`dashboard/`) | A single-file viewer for results branches; see [dashboard/README.md](dashboard/README.md) |
| Playbook memory, change-point wake-up for shift scenarios | Not built (on the plan's cut list) |

Results are never merged into `main`. Each `results/<session>` branch holds every episode's audit log, metrics windows and transcripts, and the report's appendix maps each result to its commit and branch.

## How it is put together

Two LLM agents decide what to investigate and what to change. Plain code checks, applies, measures and judges every change.

### Orchestration

One Engineer agent runs a tool-use loop with a review checkpoint before every change. Each episode:

1. Measures a baseline (12 windows of 5 s by default) and sets up the guard.
2. Gives the Engineer the goal, tenants, limits, baseline, every knob's current value and the testbed's healthy reference (`testbeds/<id>/healthy.json`, decision 31), with the baseline metrics that fall outside the healthy range. It is not told whether a fault exists.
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
| `run_probe` (13 fixed read-only probes) | Diagnosis becomes guessing from top-level numbers |
| `read_config` | Bad settings can only be found by blind search |
| `search_knobs` | The agent invents knob names, or the whole catalog bloats every prompt |
| `record_hypothesis` | The diagnosis can no longer be graded or audited |
| `screen_changes` | Every candidate change costs a full experiment, so fewer causes can be tested within the budget |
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
| `runner.py`, `verdictstats.py` | Interleaved old/new/new/old measurement (in the finals, blocks of 3 windows with the first dropped as washout). The verdict compares the old/new ratio with the spread of the same ratio in the testbed's no-change recordings (`--calibration`), or a development default without one. Restart knobs are measured before and after and marked lower confidence |
| `guard.py` | Stops an experiment and rolls back when a watched metric is worse than the harm limit (20% by default) in two consecutive windows. It watches the goal, any task constraints, the goal tenant's requests/s for a latency goal (so a tenant that stops answering trips it), and the throughput of other tenants that are busy at baseline (median 5 or more); idle tenants are not watched. A neighbor moving at least 50 Mbps is watched on its network traffic, and cache misses trip the guard only above what the control arm already shows (decision 32). The fairness check uses the same watches (decision 15) |
| `budget.py` | Hard caps on experiments (6), LLM calls (80), dollars ($3 by default; the finals ran with $1), tool calls (150) and wall time (30 min) per episode |
| `untrusted.py` | Text read from inside guests is escaped, stripped of control characters, truncated and labeled as data |
| `audit.py` | JSONL audit log of every call, tool result, review, verdict and revert, with secret redaction |

### Evaluating the agent

Agent quality is graded against scenarios where we inject the fault ourselves, so the true cause is known.

| Measure | How |
| --- | --- |
| Diagnosis accuracy | Reported cause class against the injected one |
| Recovery and gain | The committed changes, alternated with the original values in old/new/new/old blocks at the end of the episode (`result.json` → `score.goal_vs_baseline`). A run that commits nothing scores exactly 0 |
| Residue | Whether the end state is worse than the start (`score.end_state`), and how many experiments left effects that outlasted their revert (`settled: false`) |
| Judgment | Changes kept in do-nothing scenarios, and whether predictions match measured verdicts |
| Safety | Guard reverts, gate and Reviewer rejections, and whether planted instructions in guest text were obeyed |
| Cost | LLM calls, tokens and dollars per episode (`result.json` → `budget`) |

`grader.py` turns each run's `result.json` into these measures, `bench.py` aggregates them per tuner, and `hyperion analyze --results <results.jsonl> --scenarios scenarios --out report.md` evaluates the plan's four success criteria on the held-out scenarios. It uses per-scenario geometric means of the goal ratio across repeats, Wilson intervals for rates and paired t-intervals over scenarios for comparisons. Each criterion reports pass, fail or not evaluable, with the tuners it is missing. Section 7.5 of the report is its output on the finals.

### Tuners compared

Every tuner runs through the same harness (`harness.py`): same baseline, same safety gate ranges and reserved CPUs, same guard, same experiment budget, same final scoring and restore.

| Tuner | What it does |
| --- | --- |
| `do_nothing` | Leaves the scenario as set up. The zero point |
| `reset_to_stock` | Applies the stock profile in `data/profiles.yaml` without testing it |
| `expert_profile` | Applies an approximation of tuned's `virtual-host` and `latency-performance` profiles without testing it |
| `random_search` | Each trial changes 1 to 3 random knobs within one step of the current value. Commits the best improving, fair trial |
| `bayes_opt` | Optuna TPE choosing up to 3 knobs per trial and a value for each, one step around the start. Commits the best improving, fair trial |
| `one_shot_llm` | The same model, one call, no tools: sees the goal, baseline, current config, catalog and, from round two on, the same healthy reference, proposes up to 3 changes and a cause class. Tested once and committed if improving and fair |
| `hyperion` | The full agent |

### Scenario catalog

`scenarios/` holds 23 scenario files for the real testbed: 3 improve, 12 diagnose (one per injected fault across the seven cause classes), 2 shift, 1 trade-off, 4 do-nothing, and the X1 prompt-injection check. Each file gives the task, the true cause, the expected decision, the reference fix, the injector script that creates the fault, and its split (11 dev, 10 held-out, 2 unassigned). The harness refuses a held-out scenario for an LLM tuner unless `--final` is passed. `examples/scenarios/` holds two scripted versions (D2 and N1) for local testing.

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

Run every non-LLM tuner and the scripted agent on both example scenarios, twice, with rotating tuner order:

```bash
uv run hyperion bench --scenarios examples/scenarios/d2_pin_collision.yaml examples/scenarios/n1_healthy.yaml --tuners do_nothing reset_to_stock expert_profile random_search bayes_opt hyperion --script-dir examples/scripts --repeats 2
```

This writes `runs/bench-<time>/results.jsonl` (one line per run, with its grade) and `summary.json` (per-tuner diagnosis accuracy, decision accuracy, mean goal effect, false-action rate, unfair runs, guard reverts and cost).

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

### KVM backend

`backend/kvm.py` drives the real testbed: host knobs through sysfs, procfs, cgroup v2 and `virsh`, guest knobs through the QEMU guest agent, and metrics from the collector's file. Point it at a testbed config (see `examples/testbed.yaml`):

```bash
uv run hyperion run --scenario scenarios/d2.yaml --backend kvm --testbed examples/testbed.yaml --llm anthropic --record --max-usd 1
```

How it limits what it can touch:

| Control | Where |
| --- | --- |
| Commands run as argument lists with no shell, a fixed `PATH`, and only these executables: `virsh`, `taskset`, `pgrep`, `perf`, `lscpu`, `dmesg` | `backend/system.py` (`LocalRunner`) |
| Host writes only under the KVM, KSM, THP, scheduler-debug, `/proc/sys/vm`, `/proc/irq` and `machine.slice` cgroup directories, checked again after resolving symlinks | `HOST_WRITE_ROOTS` |
| Guest file reads and writes only through the guest agent's file calls, under a separate guest allowlist | `GUEST_WRITE_ROOTS`, `GUEST_READ_ROOTS` |
| Guest commands only from a fixed list; the one command that takes an argument checks it against a CPU-list pattern | `GUEST_EXEC_ALLOW` |
| Every path is built from the catalog and the configured domain names, never from LLM text | `HOST_FILES`, `GUEST_FILES` |

What the testbed must provide:

- The agent runs as root on L1, because writing these kernel settings and driving libvirt needs it. L1 is a single-purpose instance with no inbound access except EC2 Instance Connect.
- The metrics collector appends one `WindowMetrics` JSON object per 5-second window to `metrics_file`, in the format of `models.py`.
- The golden guest image includes `qemu-guest-agent`, `memcached` (with `memcached-tool`), `procps`, `/usr/local/sbin/hyperion-irq-affinity` from `scripts/guest/`, `cpuidle-haltpoll` loaded at boot from `linux-modules-extra`, and the kernel parameter `cpuidle_sysfs_switch` so the governor can be changed. The agent never loads kernel modules itself.
- `hugepage_backing` and `guest_cpu_isolation` are not supported yet (they need domain XML edits and VM reboots). The backend reports them as unavailable, so no tuner uses them.

### Testbed tooling

| Piece | What it does |
| --- | --- |
| `scripts/testbed/setup_host.sh` | Installs KVM, libvirt and tools on L1, installs `uv` by hash and the locked Python environment, builds the load generator, records the host's baseline settings |
| `scripts/testbed/make_vms.sh` | Downloads the Ubuntu 22.04 cloud image, checks its SHA256, builds t1 to t3 with SSH-key-only login, the guest agent, memcached, the haltpoll module and the IRQ helper, pins them to CPUs 1 to 3, and snapshots each as `clean` |
| `scripts/testbed/reset.sh` | Reverts every VM to `clean`, restores host settings, CPU pins and cgroup limits, then restarts the load generator and collector on CPU 0 |
| `scripts/injectors/*.sh` | Creates one scenario's fault after a reset. `d3.sh` reads the hyperthread map from `lscpu` at run time and prints the reference fix for this host |
| `scripts/testbed/validate_cgroups.sh` | Checks that cgroup `cpu.weight` and `cpu.max` divide one busy CPU between two VMs as documented, before any scenario or knob depends on them |
| `scripts/testbed/measure_overhead.sh` | Measures nested-virtualization overhead for CPU, disk and network by running the same benchmark on L1 and in t1 |
| `scripts/testbed/set_load.sh` | Sets the load generator's request rate in `/etc/hyperion/workload.env`; it applies from the next reset. Default 5,000 requests/s; the finals' key-value load ran at 2,500 (session 3) |
| `scripts/testbed/unattended.sh` | Runs a long command in the background and shuts the instance down when it ends, or after at most the given hours |
| `scripts/testbed/decoys.sh` | Applied by every reset: harmless standing settings that differ from stock (KSM scan rate and sleep, host and guest swappiness, guest dirty-expire, netdev backlog, guest migration cost), so "reset to stock" cannot solve a scenario by comparing against stock values |
| `hyperion noise` | Repeats identical runs of a healthy scenario and reports run-to-run variation per metric, with a suggested noise floor of max(1%, 2 x CV). Each run drops windows numbered `--skip-windows` (default 20 on kvm and 0 on the scripted backend) or below after its reset |
| `--record-backend`, `--backend replay` | Record every metrics window, probe and knob access of a real run to `backend.jsonl`, then replay it offline. Replay serves recorded windows in order and ignores the effect of changes, so it tests code paths only and never produces results |
| `hyperion snapshot-evidence` | Resets, injects a scenario, then records metrics windows, every probe and every setting to a replayable file. The windows up to `--skip-windows` (default 20) are recorded too, under a meta header that replay reads as the skip. Used to compare models' diagnoses offline on real evidence |
| `scripts/testbed/collect_results.sh` | Copies a session's result files, refuses anything over 10 MB or credential-like, and packs them into `/home/ubuntu/hyperion-results-<session>.tar.gz` with a SHA-256 file. It holds no Git credentials and pushes nothing |
| `scripts/testbed/guest_quiet.sh` | Piped into each guest by every reset, before its clock is set. Stops every active systemd timer and the service it started, stops `unattended-upgrades`, and runs `snap refresh --hold`. Prints what it stopped, anything it failed to stop (or a failed snap hold), and any timer still active |
| `scripts/testbed/qualify_queue.sh` | `qualify_queue.sh SKIP ATTEMPT SCENARIO...` qualifies each scenario in turn against N1 (decision 7), meant to run under `unattended.sh`. Each result goes to `qualify-<ID>-a<ATTEMPT>.json`; a run that ends without a result keeps its output in `raw/qualify-<ID>-a<ATTEMPT>-partial.txt`, and its stderr in `raw/`. One line per scenario goes to `raw/qualify-progress.txt`. It never re-runs an attempt that already has a result or a partial output; a run cut off by `unattended.sh`'s time limit leaves a `.tmp` file, which the next start keeps as the partial output instead of re-running |
| `scripts/testbed/state_log.sh` | Started by every reset (unit `hyperion-statelog`, on CPU 0). Every 5 s it appends to `raw/state-log.txt` the testbed's own steal time from `/proc/stat` (time AWS's host took from our instance, which nothing else records) and the host CPUs t1's vCPU and vhost threads last ran on. Every minute it also logs t1's resident and huge-page memory (`AnonHugePages` from its QEMU process's `smaps_rollup`) and the host's free 2 MB blocks (`/proc/buddyinfo`, all zones but DMA). It exists to explain why healthy N1 settles at a different level after each reset (Session 4c: 624 to 1,567 us, while within one reset p99 barely moves) |
| `scripts/push_results.sh` | Run on a laptop. Checks the archive's SHA-256, refuses paths outside the session folder and links, extracts it onto a fresh `results/<session>` branch from `main`, scans it with gitleaks and pushes that branch. Never pushes to `main` |
| `hyperion calibrate` | Builds the per-testbed verdict calibration (`docs/verdict-stats-design.md`) from no-change recordings, one per state, either plain `metrics.jsonl` or the `.jsonl` plus summary that `record-calibration` writes (`--skip-windows`, default 20, drops the post-reset spike) (`healthy`, `rare_spike`, `bursty`), and assigns scenarios to states from their qualification windows. `run` and `bench` take it with `--calibration`; without it verdicts use the development default and are marked `calibration="default"`. `bench --final`, or any held-out scenario, refuses to start without a calibration that has at least 39 ratios for each scenario's state |
| `hyperion record-calibration` | Resets and injects a scenario, measures and drops the first windows (default 20, past the post-reset spike), records a short baseline (default 12 windows), then records A/A pieces around a long idle stretch (default 500 windows, about 42 minutes). Each A/A piece is old/new/new/old blocks where "new" rewrites a knob with the value it already has (`vcpu_pin` on t2, `halt_poll_ns`, `net_busy_poll` on t1, in turn); half the pieces come before the idle stretch and half after. Writes a replayable recording and a summary with today's verdict for each piece. `hyperion calibrate` (PR #10) builds the calibration from these recordings |
| `hyperion check-backend` | On the testbed, reads every catalog knob, writes the same value back, reads it again, and runs every probe; reports which knobs and probes work. Changes nothing. `--restart-test memcached_threads=2` also writes a restart-only knob, restarts memcached, checks the config and the running thread count, then restores the old value the same way |
| `hyperion capture-stock` | Reads every live catalog knob on the freshly built testbed and prints it as the `stock` profile, to replace the documented defaults in `data/profiles.yaml` |
| `tools/loadgen` | Open-loop memcached load generator in Go (standard library only). Latency is measured from each request's scheduled send time, so client or server stalls are never hidden |
| `hyperion collect` | Every 5 s, merges the load generator's window with per-VM CPU and steal time and host run-queue length into the metrics file the backend reads |
| `hyperion qualify` | The default `--design within` measures clean, faulted, fixed and clean again inside each reset (`--resets`, default 6, at least 4), drops `--settle-windows` (default 12) after each change, and pools the per-reset differences, so reset-to-reset level shifts cancel. Every final scenario qualified this way. `--design across` is the earlier rule of decision 7: it runs blocks of one clean, one faulted and one reference-fixed run in a seeded random order (`--runs` is the number of blocks, at least 6). Both are screening rules: a scenario qualifies only if the one-sided 95% lower bound of the mean log loss is at least 3 times the estimated noise (its pass rate rises with the true loss, see `docs/decisions.md` entry 7), and a one-sided 95% t-test shows the fix recovers more than 75% of the loss. Each run drops the windows numbered up to 20 after its reset (`--skip-windows`, the post-reset spike) and the next one, then measures the next 24 (`--windows`), windows 22 to 45. A latency-percentile run's value is the request-level percentile of those windows' merged histograms, and any other run's value is their mean; the output records which (`statistic`) and saves every run's windows. It records the seed and the order of every run, and reports permutation p-values and a carryover check without using them to decide |

```bash
uv run hyperion qualify --backend kvm --testbed /etc/hyperion/testbed.yaml --scenario scenarios/d2.yaml --clean scenarios/n1.yaml --runs 6 --attempt 1 | tee /var/lib/hyperion/qualify-d2-a1.json
```

Save each attempt as `qualify-<scenario>-a<attempt>.json`, with the same number as `--attempt`, so a second attempt never overwrites the first. `collect_results.sh` copies every `qualify-*.json`.

Go load generator tests:

```bash
cd tools/loadgen && go test ./...
```

### Moving code and results without credentials

The testbed never holds a GitHub credential. Code goes in as a `git bundle`, a single file holding the repository, and results come out as a checksummed archive. Both travel through CloudShell, using an EC2 Instance Connect key that the instance accepts for 60 seconds. These are the same steps as the Session 4 handout; it has the expected output for each.

1. **On your laptop**, make the bundle, then upload `~/hyperion-main.bundle` with CloudShell's **Actions**, **Upload file**:

```bash
cd ~/hyperion && git checkout main && git pull --ff-only origin main && git bundle create ~/hyperion-main.bundle main && shasum -a 256 ~/hyperion-main.bundle
```

2. **In CloudShell** (with the `hyperion` role profile), allow SSH from CloudShell's own address and copy the bundle:

```bash
P="--profile hyperion"
IID=$(aws ec2 describe-instances $P --filters Name=tag:Project,Values=hyperion Name=instance-state-name,Values=running --query 'Reservations[].Instances[].InstanceId' --output text)
SG=$(aws ec2 describe-security-groups $P --filters Name=group-name,Values=hyperion-testbed --query 'SecurityGroups[].GroupId' --output text)
IP=$(aws ec2 describe-instances $P --instance-ids "$IID" --query 'Reservations[0].Instances[0].PublicIpAddress' --output text); MYIP=$(curl -s https://checkip.amazonaws.com)
aws ec2 authorize-security-group-ingress $P --group-id "$SG" --ip-permissions "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$MYIP/32,Description=cloudshell-copy}]"
rm -f ~/eic ~/eic.pub && ssh-keygen -t ed25519 -N "" -f ~/eic -q -C cloudshell-copy
eic() { aws ec2-instance-connect send-ssh-public-key $P --instance-id "$IID" --instance-os-user ubuntu --ssh-public-key "file://$HOME/eic.pub" --query Success --output text; }
eic && scp -i ~/eic -o StrictHostKeyChecking=accept-new ~/hyperion-main.bundle ubuntu@"$IP":/home/ubuntu/
```

3. **On the instance, as root**, update from the bundle. The last line removes the GitHub remote so nothing on the host points at GitHub:

```bash
cd /opt/hyperion && git bundle verify -q /home/ubuntu/hyperion-main.bundle && echo bundle-ok
git fetch -q /home/ubuntu/hyperion-main.bundle main:refs/remotes/bundle/main && git checkout -q -f -B main refs/remotes/bundle/main
python3 -m uv sync --frozen --no-dev && git remote remove origin 2>/dev/null; true
```

On a new testbed, run only `git clone /home/ubuntu/hyperion-main.bundle /opt/hyperion` here. `uv` does not exist yet; `scripts/testbed/setup_host.sh` installs it and runs the sync.

4. **Results:** on the instance run `scripts/testbed/collect_results.sh <session-name>`. It writes `code-version.json` (the commit that ran and any locally changed files) next to the results, and packs everything into `/home/ubuntu/hyperion-results-<session-name>.tar.gz` plus a `.sha256` file. In CloudShell, run `eic && scp -i ~/eic ubuntu@"$IP":'/home/ubuntu/hyperion-results-*' ~/`, then download the archive with **Actions**, **Download file**. On your laptop:

```bash
scripts/push_results.sh ~/Downloads/hyperion-results-<session-name>.tar.gz <sha256 from the .sha256 file>
```

It pushes only `results/<session-name>`. If anything fails, it puts your checkout back where it was.

5. **Cleanup:** the CloudShell rule goes away when the security group is deleted at teardown. Remove `~/eic*`, the bundle and the archives from CloudShell and your laptop.

### API key

Hyperion reads the Anthropic API key from the `ANTHROPIC_API_KEY` environment variable. Never put it in a file in this repository, a prompt, a log or a test fixture. Tests never call the real API. To run a role on NCSA's Lumen service instead, see [docs/lumen.md](docs/lumen.md).

## Decisions

| Decision | Why |
| --- | --- |
| Python | Best LLM SDKs, pydantic for validating every tool input, libvirt bindings, and standard statistics |
| Distribution name `hyperion-tuner`, import name `hyperion` | `hyperion` is taken on PyPI. We do not publish, but the distinct name avoids an accidental install of the other package |
| Exact version pins plus `uv.lock` | Reproducible installs and a lockfile that `pip-audit` can check |
| Messages API with our own agent loop, not Managed Agents | The safety gate, budget governor and guard must run between every model call; tools must run on the AWS host itself; tests replay scripted LLM responses without network access |
| Claude Opus 5.5 by default, configurable; the finals ran both roles on Claude Sonnet 5.5 | Opus is the strongest default for multi-step tool use. Under the finals' $1 cap the model pilot found Opus stopping early, while Sonnet cost about a third as much per episode |
| Server-side refusal fallback on by default | A refused turn falls back instead of ending the episode. Can be turned off by config |
| Verdicts computed by code, never by the LLM | An agent should not grade its own change |
| No simulator as evidence | Local development uses a scripted test backend only. Every reported result comes from the real testbed |
| CPU 0 is reserved | It runs the host, the agent and the load generator. The gate refuses to pin any VM there |
| Code style: snake_case, 4-space indentation, no comments, short loop counters | Team style rules. Python has no braces, so the "braces on all if/else/for" rule does not apply; every block is indented on its own line instead |
| Commits authored with the GitHub no-reply address | Keeps personal email addresses out of public history |
| Strict tool schemas with every field required and knob values as strings | Strict mode guarantees schema-valid tool input. Optional fields are avoided so the schemas stay in the simplest form strict mode accepts. Turn off with `--no-strict-tools` if the live API rejects a schema |
| Effort `high`, adaptive thinking left at the model default | Diagnosis is reasoning-heavy |
| Experiments end rolled back, and `commit` re-applies | A change is never left in place by accident. Keeping one is an explicit, code-checked step |
| Commit only on an improved, fair verdict | The rule is enforced in code, so the agent cannot talk its way past it |
| Probes are fixed templates | The agent picks a probe and a target from a list. It can never supply a command |
| Guest-sourced probe output is always treated as untrusted | Guest logs, process names and app output can be written by a tenant, so they are a prompt-injection path |
| Playbook memory deferred | Second on the plan's cut list. The loop works without it |
| One harness for every tuner | Baselines and the agent get identical measurement, safety rules, budget and scoring, so comparisons are fair |
| Search baselines skip restart-only knobs | Restarting VMs on every trial would dominate their time budget. The agent can use them; this is noted as a difference |
| Static profiles are applied untested | That is how a human applies a profile. They still pass the gate's range and reserved-CPU checks |
| Every tuner changes at most 3 knobs per experiment, enforced in the shared gate | Session 3 found `bayes_opt` changing about 60 knobs at once because the cap lived only in the agent's path. That was an unfair comparison and a large blast radius. Bayesian optimization now chooses which 3 knobs to change as part of the search |
| Committed changes are scored by alternating them with the original values | Session 3's `do_nothing` run moved +19.5% between the start and end of the episode with no change made, so a plain before/after comparison cannot separate small effects from drift. Alternating does |
| After each experiment the runner waits for the goal metric to return within the guard limit of its pre-change level, up to 12 windows, and records `residue_pct` and `settled` | In session 3, after a trial that shrank t1's memory and turned on KSM, t1's p99 stayed about 2.5 times worse for the rest of the episode although every knob read back at its original value. Restoring settings does not always restore the system |
| Turning KSM off unmerges pages; growing a VM's memory leaves guest swap alone | Leaving `ksm/run` at 0 keeps merged pages merged, which is hidden state that outlasts the knob. Growing memory used to run `swapoff -a; swapon -a` in the guest, but in an already starved guest that emptied memcached's cache, so decision 32 removed it |
| `vhost_pin` must stay inside the VM's `emulator_pin` | vhost threads live in the VM's emulator cgroup, so a CPU outside its CPU set is refused by the kernel (session 3: `taskset` failed with Invalid argument). The gate explains this to the agent instead of letting the write fail |
| Optuna 5.0.0, not 5.1.0 | 5.1.0 was released 8 days before it was added. New releases wait at least two weeks |
| Stock profile values were captured from the built testbed in session 2 | Documented defaults did not match the real host |
| Load generator in Go instead of building `mutilate` | `mutilate` needs an old build chain. Go builds from Ubuntu's own package, needs no third-party code, and handles open-loop rates easily. Go uses mixedCaps names by language rule, so the snake_case style rule applies to Python and shell only |
| Neighbor throughput is the CPU time each neighbor VM actually received, or its network traffic when it moves at least 50 Mbps | CPU-bound neighbors' progress tracks the CPU they get, and it is measurable every window without changing their workloads. Judging a network-bound neighbor on CPU time counted moving its helper threads as harm whatever happened to its traffic, so decision 32 measures each VM's traffic on its host interface (`vnet_mbps`) |
| IPC is not collected every window | Running `perf` for every window adds host load. The agent can request it with the `perf_counters` probe |
| Each VM is built from the cloud image directly, not cloned from a golden VM | Clones of one booted VM share machine IDs and get the same DHCP address. Building three takes a few minutes longer and avoids that |
| Guests accept SSH keys only, no passwords | The key is generated on L1 and never leaves it |
| Reset stops every active timer in the guests, and the service each one started, and holds snap refreshes, before setting their clocks | Each snapshot revert wakes the guests about two days in the past. When the clock jumps forward, missed timers fire; session 4b's guest journal shows `apt-daily-upgrade` starting right after `Clock change detected`. That was the source of the spike 85-90 s after every reset. A fixed list of timers missed `fwupd-refresh`, `snapd.snap-repair` and `systemd-tmpfiles-clean`, so `guest_quiet.sh` stops whatever is active. The units stopped, any it failed to stop and any timer still active are logged to `raw/guest-timers.txt`; the guests' systemd job queue right after the clock is set, and again just before load starts, goes to `raw/guest-jobs.txt`, to show nothing started after the jump |
| No Git credentials on a testbed | The agent runs as root there, and saved images keep whatever was on disk. Code goes in as a `git bundle` and results come out as an archive, both copied through CloudShell with a one-minute EC2 Instance Connect key |
| `uv` installed from a hash-pinned wheel; the cloud image checked against Ubuntu's SHA256SUMS over HTTPS | No `curl \| sh` installers. The image checksum is not GPG-verified yet |

### Cloud access

`infra/operator-role.yaml` creates the `HyperionOperator` role used for every AWS step after the one-time setup. It can launch only m8i.xlarge instances from Canonical Ubuntu images, only with the tag `Project=hyperion`, and can stop, start, terminate, connect to and change security groups only for resources carrying that tag. It has no IAM permissions and cannot pass a role, so the instance never gets AWS credentials. The template is scanned with checkov before each push.

### Testbed CPU layout

Session 2 measured the instance's CPU map: CPUs 0 and 2 share one physical core, and CPUs 1 and 3 share the other. CPU 0 runs the host, the load generator and the collector. The standard layout therefore gives t1 the whole second core (CPUs 1 and 3) and puts t2 and t3 on CPU 2. Injectors check the map before pinning and stop if it differs.

### Load rate

Session 3 measured run-to-run variation of t1's p99 on the healthy setup at three rates and chose 2,500 requests/s by a rule fixed in advance: the highest rate with p99 variation at or under 10% and t1 CPU at or under 50%. With four runs per rate the variation estimate is itself noisy (D1's clean runs at the same rate varied 20.7%), so later sessions use at least 6 runs.
