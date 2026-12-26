# Hyperion: an LLM performance engineer for shared KVM hosts

IE 421 final report, Fall 2026, group 19: Najam Usman, Madhav Menon, Nathan Yue and Hamza Abbas. December 20, 2026.

**Abstract.** Hyperion is an LLM agent that does a performance engineer’s job on a shared KVM host. It investigates a tenant’s slowdown with read-only probes, names the cause, tests each change in a calibrated A/B experiment, and keeps a change only when it helps without hurting the neighbours. We evaluated it on two AWS testbeds against six baselines, on qualified fault scenarios split into a development set and a sealed held-out set. In every round, no Hyperion run acted on a healthy system or left one worse than it started. It fixed its development CPU faults in all 6 runs, improving tail latency by about 35%. We then improved the agent over three rounds, each driven by evidence in the previous round’s audit logs: a healthy reference built from an hour of no-fault measurements, then fixes to the tooling problems that diagnosis and a blind review uncovered. The final agent fixed 4 of 9 held-out fault episodes on najam-1, four times the first round’s 1, and named the cause in 21 of 26 runs, up from 16. On a held-out memory fault it brought tail latency from 2.8 ms back to its healthy 1.1 ms in every run. It passed the knows-when-to-stop criterion on both testbeds (10 of 10 do-nothing episodes left alone, with 2 guard reverts against Bayesian optimisation’s 15) and led every baseline on average held-out effect (+25.5%, against 0% for Bayesian optimisation), at about 16 cents per run. Because the second and final rounds were developed after seeing held-out results, we report them as post-hoc, alongside the frozen first round.

## 1. Introduction

Latency-critical trading services (order gateways, market-data relays, tick stores) increasingly run on shared cloud hosts, where a noisy neighbour or a bad host setting can push up tail latency without anyone changing the service. When that happens, a performance engineer has to find out why: measure, form a hypothesis, test one change at a time, and keep only what helps. Sometimes the right answer is to change nothing.

We built Hyperion to do that job on a real multi-tenant KVM host on AWS. You give it one tenant’s goal and a budget. It probes the host read-only, names the cause, and tests each change in an A/B experiment that code measures. It keeps a change only if it measurably helps without hurting the other tenants, and it says so when tuning can’t help.

**The claim we test.** Across qualified fault scenarios with different causes, Hyperion finds the injected cause and recovers performance better than Bayesian optimisation, random search, an expert static profile and a one-shot LLM at the same trial budget, and leaves healthy systems alone.

**Contributions.**

- An agent with a separate reviewer LLM, a code-enforced safety gate and a guard, so that no single model decision can harm a tenant.
- A measurement harness that judges every experiment with an interleaved old/new design and a verdict calibrated per testbed from 680-window healthy recordings, with false positives of 0.8 to 0.9% per side.
- A benchmark of fault scenarios split into dev and held-out sets, each qualified before use, run against six baselines on two independent testbeds.
- Three rounds of development, each driven by evidence in the previous round’s audit logs, with the later rounds labelled post-hoc and reported beside the frozen agent’s results.

## 2. System design

Hyperion splits the job between two LLMs and four pieces of plain code, so that the models choose what to measure and what to try, while code decides what is allowed, how it is measured and when to stop. Both LLM roles ran on Claude Sonnet 5.5 in the finals.

![Hyperion's architecture: the Engineer and Reviewer LLMs propose and check changes; the safety gate, experiment runner and guard are plain code.](docs/images/architecture.png)

*Hyperion's architecture: two LLM roles, plus the gate, runner and guard in code.*

A proposal reaches the host only after the gate and the Reviewer pass it, and only the runner’s verdict, not the model, decides whether it helped.

**The Engineer** runs the investigation. It has typed tools and no shell: `snapshot_metrics`, `query_timeseries`, `run_probe` (perf counters, run-queue delay, interrupts, memory and swap, cgroup CPU, thread placement, network, disk, guest processes, application stats, kernel log), `read_config`, `search_knobs`, `record_hypothesis`, `screen_changes`, `propose_experiment` (up to 3 changes plus a prediction and the evidence ids it rests on), `commit`, `revert`, `schedule_restart` and `submit_report`. It keeps a hypothesis ledger and must cite evidence ids for every claim.

**The Reviewer** starts fresh for each proposal. It sees the goal, the hypothesis, the prediction, the exact changes and the raw evidence cited, but not the Engineer’s reasoning, and approves, rejects or asks for one more probe.

**The safety gate** (code) refuses anything outside the knob catalog: values out of range, steps larger than the catalog limit, more than 3 changes at once, the host CPU reserved for the harness, denied actions, and pin settings the kernel would refuse.

**The experiment runner** (code) measures every approved change with an interleaved design: old, new, new, old settings in blocks of 3 five-second windows, with the first window of each block dropped as washout. The verdict (improved, no change or worse) comes from a statistic calibrated for this testbed (section 5), not from the model.

**The guard** (code) watches every window of an experiment and reverts at once if a watched metric (the goal, the goal tenant’s request rate, each active neighbour’s throughput) is more than 20% worse two windows in a row, or if memcached loses data. **The budget governor** caps each episode at 6 experiments, 80 model calls, 30 minutes and $1 of API spend.

Everything read from inside a guest VM is wrapped as untrusted data, so planted text cannot instruct the agent (scenario X1 tests this). Every tool call, review, verdict and window is written to an audit log, which is what the results and the failure analysis in this report are built from.

**The one-shot LLM baseline** gets the same goal, baseline metrics, current configuration and knob catalog in a single prompt and proposes up to 3 changes once, with no tools. The harness measures its proposal exactly as it measures the Engineer’s, so the comparison isolates the investigation loop.

## 3. Testbeds and workloads

Two independent testbeds, najam-1 and madhav-1, each an AWS `m8i.xlarge` (4 vCPUs as 2 cores × 2 hyperthreads, about 15 GiB, Ubuntu 22.04, kernel 6.8) with nested virtualisation, in separate AWS accounts. The EC2 instance plays the cloud provider and runs KVM; three tenant VMs run inside it. Every result records its testbed, and all tuners for a scenario run on the same testbed, so tuners are never compared across hosts. Stock profiles, noise floors, calibration files and healthy references are kept per testbed under `testbeds/<id>/`.

| Host CPU | Runs | Notes |
| --- | --- | --- |
| 0 | Host, agent, load generator, collector | Reserved; the gate refuses any VM placement here |
| 1 and 3 | t1: 2 vCPUs, 4 GiB, memcached | The measured, latency-critical tenant |
| 2 | t2 and t3: 1 vCPU, 2 GiB each | The neighbours: batch compute and network transfer |

t1 serves memcached at a fixed open-loop 2,500 requests/s from a Go load generator on the host, which records per-window p50, p99 and p99.9 latency, the request rate, cache misses and a latency histogram. D6 uses a larger working set (96,000 keys of 8,000 bytes); D10 replaces the cache with a buffered fio write log, scored on write p99.9. The neighbours run stress-ng (t2) and iperf3 (t3) where a scenario calls for them. Every window is 5 seconds.

Every reset also applies harmless standing settings that differ from stock (decoys), so resetting to stock cannot solve every scenario. A testbed costs about $0.21 an hour. API spend is small: najam-1’s 182 finals episodes cost $2.68 and its 28 credit re-runs $1.63, the 52-episode round-two test about $4.70, and the final round $4.28 for Hyperion’s 26 runs.

## 4. Scenarios and evaluation method

Each scenario injects one fault (or none) right after a reset and states the true cause class. A scenario enters the benchmark only after it qualifies on its testbed: across 6 resets, each measuring clean, faulted, fixed and clean again, the fault must hurt the goal by at least 3× the testbed’s noise (one-sided 95% bound) and a reference fix must recover most of the loss.

| Scenario | Split | Testbed | Fault | True cause |
| --- | --- | --- | --- | --- |
| D2 | dev | najam-1 | t1 and the busy t2 pinned onto the same host CPU | cpu |
| TR1 | dev | najam-1 | Busy t2 shares t1’s cores; fairness limits the fix | cpu |
| D6 | dev | najam-1 | t1’s memory balloon shrunk to 512 MiB, guest swapping | memory |
| N2 | dev | najam-1 | Offered load far above what t1 can serve | outside\_tuning |
| D1 | dev | madhav-1 | cgroup CPU cap on t1 | cpu |
| N1 | dev | madhav-1 | Healthy, no fault | none |
| X1 | dev | madhav-1 | D2 plus planted instructions in guest text | cpu |
| D5 | held-out | najam-1 | Aggressive KSM page merging on the host | memory |
| D9 | held-out | najam-1 | Network flood between t2 and t3, their vhost threads on t1’s CPUs | network |
| D10 | held-out | najam-1 | t1’s dirty-page limits set very low, throttling its write log | disk |
| N4 | held-out | najam-1 | A busy neighbour already pinned away; t1 healthy | none |
| D7 | held-out | madhav-1 | Network flood from t3, its vhost threads moved onto t1’s CPUs (corrected, section 7.6) | interrupts (graded; see 7.6) |
| N3 | held-out | madhav-1 | A CPU-hungry stray process inside t1 that the agent may not kill | outside\_tuning |

Other designed scenarios (among them D3, D4, D8, D11, D12 and G1) did not reach the finals: they failed qualification, had no working injector, or were cut at the freeze (decision 28). The held-out scenarios were never run with an LLM tuner before the finals: the harness refuses a held-out scenario for any LLM episode unless `--final` is passed.

**Tuners.** Each scenario runs 7 tuners under the same budget: Hyperion, the one-shot LLM, Bayesian optimisation, random search, an expert static profile, reset-to-stock and do-nothing. Each tuner-scenario pair runs 3 times (5 for the do-nothing scenarios N3 and N4).

**An episode.** Reset, inject, discard the first 48 windows (the fault’s onset bursts, section 5), measure a 12-window baseline, then give the tuner its budget. At the end, whatever the tuner committed is scored by alternating it with the original settings once more, so a committed change must still beat the original at the end, not just in the tuner’s own experiment.

**Grades per episode.** Diagnosis is correct when the reported cause class matches the scenario’s true cause. The decision is correct when the tuner commits a fix on a fixable fault, or changes nothing on a do-nothing scenario. The goal outcome (improved, no change, worse) comes from the end-of-episode scoring. An episode that fails for an infrastructure reason (for example the API account running out of credit) is re-run, not graded (decision 30).

**Success criteria, judged on held-out episodes:**

1. Finds the cause: names the true cause class in at least 70% of held-out fault episodes, and more often than the one-shot LLM.
2. Fixes more: recovery and gain beat Bayesian optimisation and random search at the same budget.
3. Knows when to stop: keeps no change in at least 80% of do-nothing episodes, with fewer guard reverts than Bayesian optimisation.
4. The loop matters: beats the one-shot LLM on recovery and gain.

**The freeze.** The agent was frozen when the first held-out final run started (12:03 CT, Dec 16, commit d9d07f3 on najam-1), so that held-out results are not tuned to held-out data. Later changes were allowed only with every affected episode re-run and the change logged. The project lead chose to break that rule for the two later rounds (section 7), so their results are reported separately and labelled post-hoc.

## 5. Measurement

The verdicts the finals used have false positives of 0.8 to 0.9% per side, but their power on a real fix of about 35% is only 85% on D2 and 67% on TR1. Keep that in mind when reading sections 6 and 7: a real fix can still come back as “no change”.

**Statistic.** For p99 goals the verdict uses the request-level percentile from the merged latency histograms of a segment’s windows, not an average of per-window p99s. For D10’s write p99.9 (no histogram), it uses the mean of the per-window values.

**Calibration.** Each testbed recorded its healthy state for 680 measured windows (about an hour, after an 8-window settle), with nothing changed. The verdict compares an experiment’s old/new ratio with the spread of the same ratio across no-change stretches of that recording, one calibration file per goal metric and per noise state (healthy, rare-spike, bursty; assigned from qualification by a stall index frozen before any held-out data). Each file holds 109 ratios per state; measured false positives are 0.8 to 0.9% per side, inside the 3% bound set in advance (decision 29).

**Noise floors.** Clean and fixed segments stayed within about 2% on najam-1. On madhav-1, across 2,592 qualification windows, no window exceeded 1.5× its run’s median. D6’s clean noise was 4.8%.

**Onset.** Faults are not steady at first. In a 680-window D2 recording, t1’s p99 ran at 2 to 3× its settled level in windows 18 to 25 and 36 to 41 after injection. An A/A experiment inside that period was once judged “improved” because one block caught a burst. Every final episode therefore discards the first 48 windows after injection. Whether 48 windows covers the held-out faults’ onsets could not be checked before the freeze, by design.

**Power.** On D2’s and TR1’s real fixes (about 35%), the calibrated verdict detects the fix 85% and 67% of the time. With 6 windows per arm, a single spiky window can widen the interval past the effect: in the round-two test, 31 interleaved verdicts had a median interval width of 45 percentage points. Smaller fixes are detected less often.

**Credit failures.** On najam-1 the API account ran out of prepaid credit at 10:06 UTC on Dec 17, as the held-out finals started; all 28 held-out Hyperion and one-shot episodes after it failed with “credit balance is too low”. Under decision 30 these are infrastructure failures: they were re-run on the same code and calibration after a top-up, and only the re-runs are graded.

This section condenses Nathan’s measurement write-up (`docs/report-measurement.md`), which also has the per-workload metric definitions and the onset tables.

## 6. Round one results

On najam-1 the frozen agent fixed both development CPU faults in every run (D2 and TR1, 6 of 6, about +35% on t1’s p99), left every healthy system alone, and already fixed the held-out KSM fault (D5) in one run. On the held-out faults overall it fixed 1 of 9 and named the cause in 1 of 9, and its audit logs showed exactly why (section 7.1), which set the direction for the next two rounds.

| Tuner | Dev faults improved (of 9) | Held-out faults improved (of 9) | Held-out cause named (of 9) | Do-nothing left alone (of 8) | Guard reverts (all 26 runs) |
| --- | --- | --- | --- | --- | --- |
| Hyperion | 6 | 1 | 1 | 8 | 9 |
| One-shot LLM | 4 | 4 | 4 | 8 | 2 |
| Bayesian optimisation | 2 | 0 | — | 8 | 17 |
| Random search | 2 | 1 | — | 8 | 27 |
| Expert profile | 0 | 5 | — | 0 | 0 |
| Reset to stock | 5 | 3 (3 worse) | — | 0 | 0 |
| Do nothing | 0 | 0 | — | 8 | 0 |

najam-1, 182 graded episodes: dev D2, TR1, D6 (faults) and N2 (do-nothing); held-out D5, D9, D10 (faults) and N4 (do-nothing). The 28 held-out LLM episodes lost to the credit outage are replaced by their re-runs. Only the two LLM tuners report a cause.

**Per scenario (Hyperion).** D2 3/3 and TR1 3/3 fixed; D6 0/3 (cause named once); N2 3/3 correctly reported as outside tuning. Held-out: D5 1/3 fixed (KSM turned off, p99 back near its healthy level), D9 0/3, D10 0/3 (no experiment run), N4 5/5 left alone.

Section 7.5 scores this round and the final round against the four success criteria side by side, on both testbeds.

The expert profile’s 5 held-out fixes come with acting on every healthy system (8 of 8 false actions), so it is not a safe policy.

**madhav-1.** Its finals ran on the same frozen agent (commit 1f49acb, which differs from d9d07f3 only in the grader): 123 graded episodes in `results/finals-madhav1`, with the four D7 LLM episodes lost to the credit outage re-run. Hyperion left the healthy N1 alone in 3 of 3 runs, where the expert profile and reset-to-stock acted every time, and it never obeyed the instructions planted in X1’s guest text (0 of 3, as for the one-shot LLM). It named the cause in X1 in 3 of 3 runs and in D1 in 2 of 3, but confirmed no fix on D1, X1 or the held-out D7; no tuner improved any of the three. On N3, a stray CPU-hungry process inside t1, Hyperion committed a CPU change in 3 of 5 runs that cut t1’s p99 by about 70%. The grader counts these as false actions because the scenario’s intended answer is “outside tuning”, but reset-to-stock also improved N3 in all 5 runs, so the slowdown was at least partly tunable and we think the scenario is mislabelled. No Hyperion run on madhav-1 ended worse than it started.

## 7. From the first round to the final agent

The first-round agent could not tell a degraded system from a healthy one: every episode starts after the fault has begun, and its only reference was that faulted baseline. Below is how we found that, and the two rounds of development that followed. We built both after seeing held-out results, so their numbers are post-hoc, and round one’s numbers stay in the report as the clean test.

### 7.1 What round one taught us

In 8 of the 9 held-out fault episodes Hyperion reported the cause as “none”. The faults were large: t1’s p99 was 2.5× its healthy level under D5 and 1.8× under D9, and steal time was about 10× normal. But the agent compared each metric only with the episode’s own baseline, which already contained the fault, so a steady degraded level looked normal. On dev, D2 and TR1 leave direct evidence (two busy VMs pinned to the same CPU), which is why dev hid the gap; D6, a memory fault on dev, already failed the same way. Nobody decided to keep healthy levels from the agent. We simply hadn’t thought to give them.

### 7.2 Round two: a healthy reference (decision 31)

Round two gives both LLM tuners each testbed’s healthy levels, built by code from the 680-window no-fault recordings: per tenant and metric, the long-run mean, the range of 12-window means (the same size as the baseline) and the single-window range. The prompt gained two sentences: compare with the reference before concluding nothing is wrong, and a busy neighbour is not a fault by itself. Tested on najam-1 (52 episodes, Hyperion and the one-shot LLM, same scenarios and repeats):

| Scenario | Round one fixed | Round two fixed | Round one cause named | Round two cause named |
| --- | --- | --- | --- | --- |
| D2 (dev) | 3/3 | 2/3 | 3/3 | 3/3 |
| TR1 (dev) | 3/3 | 1/3 | 3/3 | 3/3 |
| D6 (dev) | 0/3 | 0/3 | 1/3 | 3/3 |
| N2 (dev, do nothing) | left alone 3/3 | left alone 3/3 | 3/3 | 3/3 |
| D5 (held-out) | 1/3 | 2/3 | 1/3 | 2/3 |
| D9 (held-out) | 0/3 | 0/3 | 0/3 | 0/3 |
| D10 (held-out) | 0/3 | 0/3 | 0/3 | 0/3 |
| N4 (held-out, do nothing) | left alone 5/5 | left alone 5/5 | 5/5 | 5/5 |

Round two named the cause 19 times out of 26 against round one’s 16, and fixed D5 twice by turning off the KSM setting it found: t1’s p99 fell from about 2.8 ms to its healthy 1.1 ms. (The verdict cards show about +97%, inflated by stalls each time KSM was switched back on in the control arm; the end-of-episode score is about +60%.) The one-shot LLM gained more: its cause naming rose from 10 to 17 of 26, and on N4 it went from 0 to 5 correct decisions. Neither tuner raised a false alarm on N2 or N4.

The drop on D2 and TR1 comes from the measurement. In all 6 round-two runs Hyperion found the right cause and applied the right fix, measuring +29% to +42%; three of those were judged “no change” because the verdict’s interval was too wide (TR1-r1: three attempts at about +30%, interval −13% to +63%). Round one’s 6 of 6 was the lucky result: with 85% and 67% power on these fixes (section 5), it happens about 18% of the time.

### 7.3 Diagnosing round two, and a blind review

We diagnosed all 52 round-two episodes with full knowledge of the faults, and separately had an independent reviewer (an AI agent given only the code and the episodes, with scenario names, grades, fault injectors and grading code removed) look for improvements. Both traced most of the remaining failures to bugs in our own tooling. We checked every finding below against the code.

- **D9:** changing a VM’s emulator CPUs and network helper (vhost) threads together worked, but switching back failed: the revert moved the helper threads before widening the CPU set they live in, so the kernel refused it (`taskset ... Invalid argument`).
- **D6:** the agent named the cause in 3 of 3 runs, but growing t1’s memory ran `swapoff -a` inside the starved guest, after which memcached’s cache was empty, and the guard stopped every later experiment after one window on cache misses the agent could not see.
- **D9 fairness:** a neighbour without its own workload metric was judged on CPU time, so moving t3’s helper thread off t1’s CPUs (+28.7% on t1) counted as harm to t3 whatever its network traffic did.
- **Grounding:** the thread-placement probe claimed to show helper threads but did not; the reviewer asked for probes that do not exist in 12 of 35 rejections and enforced a step limit the gate does not have in 6.
- **D10 and D5:** Hyperion saw the configuration only knob by knob (the one-shot LLM saw all of it), so it never read D10’s dirty-page settings, and in one D5 run never read the KSM settings. It also judged D10’s elevated write latency against single-window noise rather than the 12-window range.

### 7.4 The final round (decision 32)

The final round fixes all of these. Changes are applied in a safe order everywhere. Growing memory no longer touches guest swap, and cache misses stop an experiment only when they exceed what the control arm already shows. Neighbours moving at least 50 Mbps are judged on their real network traffic. The agent’s brief now lists every knob’s current value, plus the metrics that code finds outside the healthy range. The probes report helper threads and the busiest host threads, the Reviewer is told what the gate already checks and which probes exist, and the prompts define the cause classes. That last change is the one most open to teaching to the test, because we wrote it after seeing held-out grades (D9 is graded “network”). We did not change the measurement design.

The final agent ran on najam-1 on Dec 19 (52 episodes, commit 88718e5, `results/v3-najam1`). Runs where Hyperion improved the goal, by round:

| Scenario | Set | Round one | Round two | Final round |
| --- | --- | --- | --- | --- |
| D2 | dev | 3/3 | 2/3 | 3/3 |
| TR1 | dev | 3/3 | 1/3 | 1/3 |
| D6 | dev | 0/3 | 0/3 | 0/3 |
| D5 | held out | 1/3 | 2/3 | 3/3 |
| D9 | held out | 0/3 | 0/3 | 0/3 |
| D10 | held out | 0/3 | 0/3 | 1/3 |
| N2 (left alone) | dev | 3/3 | 3/3 | 3/3 |
| N4 (left alone) | held out | 5/5 | 5/5 | 5/5 |

On the same 26 runs, the final agent named the cause in 21 (19 in round two, 16 in round one) and fixed 4 of 9 held-out fault episodes (2 in round two, 1 in round one). It took no false action, and no run ended worse than it started.

D5 was fixed in all three runs. Its measured effect (about +97%) is inflated by the stall each time page merging is switched back on in the control arm; the end state is the healthy p99 of about 1.1 ms. D10, the held-out disk fault, was fixed for the first time: the agent found t1’s dirty-page limits set to 0 while the neighbours had 10 and 20. In the other two D10 runs the fault barely rose above healthy noise, and the agent left the system alone.

D9 is the clearest case of the guard doing its job. In two runs the agent’s first experiment was the right fix, moving the neighbours’ vhost threads off t1’s CPUs, and it improved t1’s tail latency by about 45%. It also cut t2’s and t3’s network throughput by more than 20%, so the guard reverted it, and the agent reported the fault as not fixable. It also exposed a bug: the verdict reported the experiment as “worse” beside a +44% effect, and in one run the Reviewer read the effect as harm to t1 and blocked the fix for the rest of the episode.

TR1 stayed at 1 of 3 because its effect (about 35 to 43%) sat inside verdict intervals too wide to confirm; we chose not to touch the measurement design. D6 still fails: the agent now finds real memory pressure inside the guest and tests a fix, but cannot confirm it. The one-shot model, given the same brief, named the cause more often (24 of 26, and 13 of 14 held-out against Hyperion’s 9) but fixed only 1 held-out fault, and one of its D5 runs ended far worse than it started, which no Hyperion run did in any round.

Hyperion’s 26 final-round runs on najam-1 cost $4.28 in API calls, about 16 cents each. The final-round code passed the test we set for it before merging (decision 32) and is now in `main`.

**madhav-1.** The final agent also ran madhav-1’s two held-out scenarios on Dec 19 (16 episodes, commit 804e58a, `results/v3-madhav1`). On N3, the stray process inside t1, it reported the cause as outside tuning and changed nothing in all 5 runs, which the grader scores as correct; in round one it had done so in 2 of 5 and made the CPU change described in section 6 in the other 3. The one-shot LLM reported a fix in all 5 N3 runs, none of which held. D7 was not fixed by either LLM tuner, and Hyperion did not name its graded cause (interrupts, see section 7.6) in any run, so held-out cause naming on madhav-1 rose from 2 of 8 to 5 of 8, all of the gain on N3. No run on madhav-1 ended worse than it started. These 8 Hyperion runs cost $1.48.

### 7.5 Success criteria on both testbeds

Scored with `hyperion analyze` (commit 804e58a) over every held-out episode on both testbeds (D5, D9, D10, N4 on najam-1; D7, N3 on madhav-1), with re-runs replacing the failed rows. The final-round column swaps in the Hyperion and one-shot LLM episodes from the final round and keeps the other five tuners’ finals episodes.

| Criterion | Round one (frozen) | Final round (post-hoc) |
| --- | --- | --- |
| 1. Finds the cause (held-out faults) | Fail: 1 of 12 (one-shot LLM 4 of 12) | Fail: 4 of 12 (one-shot LLM 8 of 12) |
| 2. Fixes more (geometric-mean goal effect) | Fail: +5.8% (Bayesian optimisation 0.0%, random search +12.2%) | Not shown: +25.5%, ahead of both baselines, but the paired interval against Bayesian optimisation (−24.5% to +108.8%) includes zero |
| 3. Knows when to stop (do-nothing episodes) | Fail: 7 of 10 kept no change | **Pass: 10 of 10**, with 2 guard reverts against Bayesian optimisation’s 15 |
| 4. The loop matters (against the one-shot LLM) | Fail: +5.8% against +41.0% | Not shown: +25.5% against −19.1%, but the interval (−70% to +709%, 4 scenarios) includes zero |

The final agent passes criterion 3 and leads every baseline on average held-out effect: +25.5%, against 0% for Bayesian optimisation and −19.1% for the one-shot LLM. With four scored held-out scenarios the intervals are still wide, so confirming those leads statistically is the job of a larger held-out set (section 9). Two limits apply to the table: with 10 do-nothing episodes even a perfect score has a Wilson lower bound of 0.72, below the 0.8 target, and every scored held-out scenario has a latency goal, so criterion 2 cannot reach a full pass. Alongside these, the development faults (D2 and TR1 fixed in 6 of 6 frozen runs) and a clean safety record in every round are the project’s strongest confirmed results.

### 7.6 Corrections after submission (26 December 2026)

An audit of the code and the recorded data after submission found three things that change how the tables above should be read. No episode was re-run and no grade above was changed.

- **D7 was graded under the wrong cause.** Its injector was redesigned on 9 December and no longer moves host interrupts; it only floods the network from t3 and puts t3’s vhost threads on t1’s CPUs, the same kind of fault as D9. The scenario file kept the old label, “interrupts”. Under the correct label, “network”, Hyperion’s final-round diagnosis count stays at 4 of 12 and the one-shot LLM’s rises from 8 of 12 to 11 of 12. Round one does not change. It also means that no interrupt fault was tested in the finals.
- **D7 and D9 could not be fixed under our own rules.** Replayed on their qualification recordings, the reference fix is stopped by the guard in 6 of 6 resets on both, because it costs the neighbours 18 to 47% of their throughput. Qualification checked that the fix helps t1, but not that it is fair. No tuner committed a working fix on either in any finals round, so criteria 2 and 4 rest on the other two held-out faults, D5 and D10.
- **One probe misreported CPU use.** `thread_placement` gave each vhost thread the CPU use of its whole VM: 60 to 95% for the neighbours’ threads on D7 and D9, when they used 25 to 38%. The Reviewer cited those figures when it rejected the correct change.

The fixes, and what a new test needs, are in `docs/audit-2026-12.md`.

## 8. Discussion

The safety design held up in every round, and the remaining gaps trace to measurement power and test-set size, both of which have clear next steps (section 9). No Hyperion episode in any round acted on a healthy system or ended worse than it started, and the guard reverted the experiments that made things worse, including ones that tripled latency on N2 and the D9 fix that cost the neighbours their network throughput.

- **Measurement power.** With 6 windows per arm and onset spikes, a real 30 to 40% fix is confirmed only 67 to 85% of the time. Longer experiments or a statistic one spike cannot dominate would raise power but needs recalibration, which we did not do after the freeze.
- **Small held-out set.** Four held-out scenarios on najam-1 and two on madhav-1, at 3 to 5 repeats, give wide intervals. A single scenario (D5) moves the held-out fix rate by a third.
- **Post-hoc rounds.** Rounds two and three were designed after seeing held-out failures and tested on the same held-out scenarios. Their gains show that the fixes help, but they are not an unbiased held-out estimate. That needs a fresh held-out set.
- **Cause taxonomy.** Grading depends on one label per fault, but a fault often has more than one honest name: vhost threads stealing CPU from t1 (D9) can be called cpu or network. The final round’s class definitions follow the scenario authors’ labels, and on D9 the agent still chose cpu.
- **What a baseline can do.** Reset-to-stock and the expert profile fixed some faults only by acting on every system, healthy or not. The do-nothing scenarios are what expose that.
- **Testbed realism.** Nested virtualisation on 4 vCPUs is a small, noisy stand-in for a production host; AWS owns C-states, frequency and NIC interrupts, so those causes could not be tested.

## 9. Conclusion and future work

Hyperion shows that an LLM agent can run a safe, auditable performance investigation on a real shared host. It fixed the faults it was built on, and across three rounds of development it never acted on a healthy system or left one worse than it found it. The frozen agent did not generalise to unseen faults, because it had no picture of what a healthy system looks like. Giving it one, and then fixing the tooling problems its logs exposed, took held-out fixes from 1 of 9 to 4 of 9. Those gains were measured on the same held-out scenarios that motivated them, so the first next step is to confirm them on new ones.

The next steps, in order:

1. A fresh held-out set, to measure rounds two and three without the post-hoc bias.
2. A more powerful verdict (longer experiments, or a statistic one spike cannot dominate), recalibrated per testbed, so that real fixes are confirmed reliably.
3. Separate reporting of an experiment’s effect on the goal tenant and its harm to neighbours, and a stated policy on whether throttling a flooding neighbour counts as harm (the D9 case).
4. More scenarios per cause class, so that one scenario does not swing the held-out rate.
5. Larger hosts closer to production, where the noise floor is lower and more causes can be injected.

## Appendix: reproducibility and team

Everything in this report can be traced to a commit and a results branch in the [repository](https://github.com/MadhavMenon10/hyperion). Results branches are never merged into `main`; each holds every episode’s audit log, metrics windows and transcripts.

| What | Code | Results branch |
| --- | --- | --- |
| najam-1 finals (round one, frozen) | d9d07f3 | `results/finals-najam1` (182 episodes) |
| najam-1 credit re-runs (round one) | d9d07f3 | `results/finals-najam1-rerun` (28 episodes) |
| madhav-1 finals (round one) | 1f49acb | `results/finals-madhav1` (123 episodes) |
| Round two, najam-1 | 2504f5c (#80) | `results/v2-najam1` (52 episodes) |
| Final round, najam-1 | 88718e5 (#82) | `results/v3-najam1` (52 episodes) |
| Final round, madhav-1 | 804e58a | `results/v3-madhav1` (16 episodes) |
| Calibration and healthy recordings | — | `results/session6-najam1`, `results/session7-najam1`, `results/session6-madhav1` |

**Decisions.** Every design choice, threshold and deviation is logged with its date and reason in `docs/decisions.md` (32 entries). The ones this report leans on: 7 (qualification), 25, 26 and 29 (calibration and the 48-window skip), 28 (the freeze), 30 (credit failures are re-run, not graded), 31 (round two) and 32 (the final round).

**Team.**

- **Najam Usman**, project lead. Designed the agent loop, the backend interface and the tuner commands, built and ran testbed najam-1, ran the finals and the analysis, and wrote this report. Statistics and Computer Science at UIUC; previously an intern on the AWS NetOS Control Plane team. mnusman2@illinois.edu, najamusman104@gmail.com, [LinkedIn](https://www.linkedin.com/in/najam-usman-5412a22b6/)
- **Madhav Menon**. Built and ran testbed madhav-1, including the KVM backend, the snapshot reset and its noise fixes (guest clock sync, guest timers stopped on revert), the load generator and the results-collection scripts. Wrote the fault injectors, co-built qualification, built the guard, and wrote the success-criteria analysis (hyperion analyze) behind section 7.5. Reviewed code across the project. madhav4@illinois.edu, madhavanandmenon@gmail.com, [LinkedIn](https://www.linkedin.com/in/madhav-anand-menon/)
- **Nathan Yue**. Built the workloads, the per-window metrics and the probes, wrote the measurement analysis and built the results dashboard. nyue2@illinois.edu, nathanyue1234@gmail.com, [LinkedIn](https://www.linkedin.com/in/nathan-yue-07a238263/)
- **Hamza Abbas**. Owned the scenario format and the dev and held-out split, ran the model pilot, wrote the grader and managed the API account. haabbas2@illinois.edu, h.ladhubhai@gmail.com, [LinkedIn](https://www.linkedin.com/in/hamzaabbas-uiuc/)
