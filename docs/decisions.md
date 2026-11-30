# Decisions

This file is the project's decision record. Najam owns it and fills in each `Decision:` line. Every teammate's agent should read it before changing scope, thresholds, the held-out split or budgets, and should treat a blank `Decision:` as undecided, not as approval of the recommendation. Entries give the question, why it matters, the options, the facts with numbers, and a recommendation. Facts come from the project context file and the repo at commit `8bdbf34`.

## 1. Held-out split

Question: which scenarios are held out until the Gate 2 freeze (Dec 6)?
Why it matters: until the split is locked, any prompt tuning can leak into the test set.
Options: (a) approve Hamza's proposal; (b) change it.
Facts: Hamza proposes D3, D5, D7, D9, D11, D12, G3, N4, plus D10 if it becomes injectable. One held-out Diagnose scenario per cause class needs 7, more than the plan's "about 6". D10 has no injector yet, so the disk class may go unrepresented. Today 22 scenario files say `split: unassigned` and 1 says `dev`. With N4 alone as a Do-nothing scenario at 3 repeats, criterion 3 would rest on 3 episodes.
Recommendation: (a), with N3 added so criterion 3 has two Do-nothing scenarios. Run N3 and N4 for 5 repeats per tuner instead of 3, giving about 10 episodes. Then Hamza sets `split:` in every scenario file.
Decision: Approved. Held-out: D3, D5, D7, D9, D11, D12, G3, N3, N4, plus D10 if it becomes injectable. Dev: D1, D2, D4, D6, D8, G1, G2, TR1, N1, N2, X1. N3 and N4 run 5 repeats per tuner. Hamza sets `split:` in the scenario files.
Decided by / date: Najam, 2026-11-28

## 2. LLM key, spending cap, who pays

Question: who pays for LLM calls, and what are the caps?
Why it matters: the agent has never made a live call, so the pilot (Dec 1) and Sessions 5 and 6 cannot run without a key.
Options: (a) the team pays out of pocket through one Console organization with a spend limit; (b) wait for course or student credits; (c) both.
Facts: no one on the team has a Max plan (Max includes monthly API credits, Pro does not). Prices in `budget.py`: Opus 5.5 $4 / $20 per million input / output tokens, Sonnet 5.5 $2 / $10. The default per-episode cap in `budget.py` is $3 and is being lowered to $1. Rough estimates, until the pilot reports real numbers: about $1.50 per episode on Opus 5.5, $0.75 on Sonnet 5.5, $0.05 on Haiku 5.5. For about 50 final Hyperion episodes that is about $75, $40 or under $5. Najam is applying for student credits through UIUC's Claude Builder Club and asking the professor about course credits. Keys go to the pilot runner as environment variables and never into git, logs or chat.
Recommendation: (c). One Console organization with a workspace spend limit starting at $15, teammates added as members who create their own keys. Pilot cap $10, comparing Opus 5.5, Sonnet 5.5 and Haiku 5.5. Set the final-run budget on Dec 2 from the pilot's real cost per episode.
Decision: (c) as recommended. The team pays out of pocket for now, with a workspace spend limit starting at $15. Pilot cap $10 across Opus 5.5, Sonnet 5.5 and Haiku 5.5. Per-episode cap lowered from $3 to $1. Final-run budget set on Dec 2.
Decided by / date: Najam, 2026-11-28

## 3. Sign-off on departures from the v2 plan

Question: which of the seven departures do you accept?
Why it matters: four of them change shared interfaces or rules.
Options: accept, reject or change each one separately.
Facts: (1) custom Go open-loop load generator instead of mutilate, keep; (2) Anthropic-only model interface, default `claude-opus-5-5`, a new adapter is needed if the pilot picks another provider; (3) IPC only through the `perf_counters` probe; (4) neighbor throughput measured as CPU time received, Nathan and Hamza agree; (5) qualification recovery 50% in code against "most" in the plan, being raised to 75% (see 7); (6) restart-only knobs for huge pages and isolation are unsupported, effectively cut; (7) playbook and change-point wake-up deferred.
Recommendation: accept all seven. The pilot compares only Anthropic models, so the Anthropic-only interface (item 2) stands. Item 5 follows entry 7. Item 7 follows entry 4.
Decision: Accepted all seven departures. The Anthropic-only interface stands.
Decided by / date: Najam, 2026-11-28

## 4. Cut S1 and S2

Question: confirm the Shift scenarios S1 and S2 are cut?
Why it matters: it sets the scenario count and the cut list.
Options: (a) cut; (b) keep.
Facts: S1 and S2 have no injectors. They need the change-point wake-up, which is deferred. Cutting leaves 21 scenarios. Gate 2 needs at least 12 qualified.
Recommendation: (a).
Decision: S1 and S2 are cut.
Decided by / date: Najam, 2026-11-28

## 5. Success thresholds: 70% and 80%

Question: confirm the thresholds for criteria 1 and 3?
Why it matters: they decide pass or fail for the project claim, and they must not move after results exist.
Options: (a) keep 70% (diagnosis) and 80% (do-nothing); (b) change them.
Facts: `DIAGNOSIS_TARGET = 0.70` and `DO_NOTHING_TARGET = 0.80` in `analysis.py`. Criterion 1 also needs Hyperion to beat the one-shot LLM.
Recommendation: (a), and lock them before any held-out run.
Decision: Keep 70% and 80%, locked before any held-out run.
Decided by / date: Najam, 2026-11-28

## 6. Pass rule for criteria 1 and 3

Question: with about 10 episodes, what makes a rate pass?
Why it matters: the context plan says a criterion passes only if its interval supports it, but at this sample size that is very hard to meet.
Options: (a) pass on the point estimate and report the Wilson interval beside it; (b) require the interval's lower bound to clear the target.
Facts: Wilson 95% lower bound for 9 of 10 is 0.596, and for 10 of 10 it is 0.722. So under (b) criterion 3 (target 0.80) cannot pass at 10 episodes even with a perfect score, and criterion 1 (target 0.70) passes only at 10 of 10. At 20 episodes, 18 of 20 gives 0.699 and 20 of 20 gives 0.839.
Recommendation: (a), with the lower bound printed in the report and the limitation stated. This departs from the plan's wording. T6 implements (a) as the default and keeps (b) as an option behind a flag.
Decision: (a) Pass on the point estimate, with the Wilson interval and the small-sample limitation reported beside it. (b) stays available behind a flag.
Decided by / date: Najam, 2026-11-28

## 7. Qualification rule

Question: raise the rule to 75% recovery and at least 6 runs per noise estimate?
Why it matters: the code requires only 50% recovery, where the plan says "most". A noise estimate from few runs is unreliable.
Options: (a) 75% and 6 runs; (b) another threshold.
Facts: current `MIN_RECOVERY = 0.5`. D1 recovers about 0.89 and D2 about 0.92, so both still qualify at 75%. The D1 noise estimate came from only 4 runs (20.7%). Effect must also be at least 3 times the noise floor. The old code ran all clean runs, then all faulted runs, then all fixed runs, so slow drift was confounded with the effect.
Operating characteristics: the signal test is a screening rule, not a 95% confidence statement about loss against noise, because its threshold uses the estimated noise. Pass rate by true loss as a multiple of the noise SD (6 blocks, equal noise in faulted and clean runs, 20,000 simulated scenarios per row): 2x 5%, 3x 23%, 4x 53%, 6x 94%, 10x 100%. Qualification filters scenarios before any tuner runs and applies to all tuners alike, so it cannot bias tuner comparisons; the valid inference lives in the analysis (T5, T6). The benchmark covers faults large enough to detect. The recovery test is an ordinary one-sided t-test.
Recommendation: (a). It costs no current scenario.
Decision: Amended. Qualification uses 6 blocks; each block runs one clean, one faulted and one fixed run, and the 6 possible orders of the three are each used once, assigned to blocks by a recorded seed. Every run gets the same reset, settle and first-window drop. Noise = sample SD of the clean runs' log values (5 df). Signal: the one-sided 95% lower bound of the mean within-block log loss must be at least 3 x max(noise, the scenario's noise floor). Recovery: a one-sided 95% t-test that the mean per-block contrast (faulted - fixed) - 0.75 x (faulted - clean), in direction-signed raw values, is above zero. Both must pass. A sign-flip permutation test and a carryover check are reported, not used to decide. One attempt per scenario per testbed; re-runs only after a documented fix, with all attempts reported. D1 and D2 must be re-qualified under this rule. Run values and windows (set 2026-11-29): after the reset, the injection, the reference fix (fixed runs) and the settle, every run measures and drops the windows numbered 20 or below (the post-reset spike; on the testbed the first window seen is about window 7, so about 14 windows), drops window 21 (the first-window drop), and measures the next `--windows` windows, numbers 22 to 21 + `--windows` (22 to 45 by default). A run's value is, for latency-percentile goals (p50_us, p99_us, p999_us), the request-level percentile of the merged histograms of its measured windows (decision 10), and otherwise the mean of its measured windows. All runs of an attempt use the same statistic: the window mean if any measured window lacks a histogram. The output records the statistic and saves every run's measured windows.
Every run, of every type, gets the same reset, settle and first-window drop. That costs about 7.5 extra minutes per scenario at the default 30 s warmup (12 more settles, 6 minutes, and 18 dropped windows, 1.5 minutes), on purpose: the three conditions must be measured the same way.
Decided by / date: Najam, 2026-11-28 (amended); wording corrected 2026-11-28; run definition 2026-11-29

## 8. Criterion 2, goal types absent from the scored set

Question: how should a goal type with no scored scenario count in criterion 2?
Why it matters: the current code requires a win in every goal type (latency, throughput, efficiency). If a type has no scenario, the criterion fails without saying why.
Options: (a) exclude the type and report it as "not covered"; (b) exclude it, but cap the criterion at "partial"; (c) count it as a fail.
Facts: in the held-out proposal, G3 is the only efficiency scenario, so efficiency has one held-out episode set and nothing else behind it. Throughput is covered by D12. G2 (an Improve scenario on batch compute) needs a stress-ng metric that does not exist yet. Criterion 2 will compare Hyperion against both `bayes_opt` and `random_search`.
Recommendation: (b). It does not punish the design for a gap in the scenario set, and it does not let a "pass" claim more than the data covers. The supervisor also recommends (b).
Decision: (b) A goal type with no scored scenario caps criterion 2 at "partial".
Decided by / date: Najam, 2026-11-28

## 9. Repo visibility

Question: keep the repo public, or make it private again, and does the course allow it?
Why it matters: the repo holds results branches, recorded backend data and the audit trail, and a public repo exposes them.
Options: (a) keep public; (b) make private again; (c) keep public only after a check of the course rules and a review of what is exposed.
Facts: the repo became public on Nov 28; it was private earlier that evening. The context file describes it as private. The audit found no secrets in git history. Madhav owns the setting. Whether the course allows a public repo is not recorded anywhere in the repo.
Recommendation: none. This needs the course rules, and Madhav changes the setting.
Decision: (a) Keep the repo public.
Decided by / date: Najam, 2026-11-28

## 10. Verdict statistic

Question: which statistic summarises one arm of an experiment, for verdicts and for scoring kept changes?
Why it matters: it defines what "latency got better" means for every tuner. The mean of window p99s is dominated by single spikes: the session 3 do_nothing "+19.5% drift" was one 8,024 us spike inside 12 baseline windows. The median of window p99s hides intermittent stalls, which D4 (compaction), D5 (KSM bursts) and D10 (writeback bursts) are made of.
Options: (a) the mean of window values; (b) the median of window values; (c) for latency percentiles, the percentile over all requests in the kept windows, from merged per-window histograms, and the mean of windows for averaged metrics.
Facts: the load generator now emits a sparse per-window histogram (1% wide log buckets, 1 us to 60 s), about 2.5 KB per window. A request-level percentile weights each window by its requests, so one spike window cannot dominate, but frequent stalls still count. Old recordings have no histograms.
Recommendation: (c). It replaces the median proposed in the T5 design note.
Decision: (c). Latency percentile goals (p50_us, p99_us, p999_us): the percentile over all requests in the arm's kept windows, from merged histograms. Throughput and other averaged metrics (rps, ops/s, MB/s, Gbps, cpu_pct): the mean of the kept windows. When histograms are missing (old recordings, older JSON): the mean of window values, with the verdict marked statistic="window_mean". Statistics are never mixed in one comparison. The qualification statistic will follow as a T4 follow-up once the histograms merge, so qualification and verdicts measure the same thing.
Decided by / date: Najam, 2026-11-29

## 11. Verdict calibration

Question: how are verdict intervals calibrated, and how is the arm statistic chosen across scenarios?
Why it matters: today's judge says "improved" 13 to 22% of the time when nothing changed, so tuners keep changes that did not help. The recorded noise is a flat core with rare stalls, and one stall window can move a 4-window arm by tens of percent.
Options: (a) one calibration for the testbed; (b) a calibration per noise state, with each scenario assigned to a state by a rule; (c) a calibration per scenario. For the statistic: choose by goal metric, or by fault type.
Facts: pooling states gives 5.7% false positives in the rare-spike state and near-zero power in the bursty one. Per state, the rank rule holds 1.8 to 3.6% on the baseline-scaled ratio the code uses (1.6 to 3.1% on the raw contrast). At 12 windows the request-level p99 detects 40 and 50% latency reductions 100% of the time in the healthy state and 7 to 21% in the two stall-prone states. A per-scenario calibration needs about 40 minutes per scenario state. Choosing the statistic by fault type would use ground truth the tuner is not given.
Recommendation: (b), a statistic that follows the goal metric, and a longer design for stall-prone scenarios if Session 4 data supports it.
Decision: (1) Decision 10 stands for all latency goals. The statistic follows the goal metric in the scenario file, never the fault type, because the commit statistic must match the scoring statistic. The median's efficiency for uniform shifts is a known trade-off. (2) Experiment length: 12 windows for now, as a setting, not a constant. The decision is made from Session 4 data before Gate 2 (Dec 6). (3) Per-state calibration with three states: healthy (N1), rare-spike (D2), bursty (D4). Each scenario is assigned by a pre-registered rule computed from its qualification windows (the share of windows above 1.9 times the run median: healthy below 2%, rare-spike from 2% to below 15%, bursty from 15%), never by fault type. (4) m = 39 per state, about 2 hours of recording per testbed. (5) Tier 0 for dev sessions only, always marked calibration="default". The benchmark runner refuses final runs (`--final`, or held-out scenarios) without a calibration file for the testbed. (6) The Verdict.statistic and Verdict.calibration fields (optional, with defaults), `collect_results.sh` copying `metrics.jsonl` (proposed to Madhav), and the Session 4 prerequisites (rebuild the load generator, 6 same-value A/A experiments per state). D4 is recorded early in Session 4.
Freeze (confirmed by Najam, 2026-11-29): the stall-index thresholds (2% and 15%) are frozen before any held-out scenario's qualification windows are examined. They may change only on the evidence of dev scenarios and the Session 4 D4 recording, and any change is recorded here with its date before a held-out scenario is classified.
Experiment-length rule (approved by Najam, 2026-11-29): the rule in section 14.6 of docs/verdict-stats-design.md, exactly as committed at b999686, before any Session 4b data existed. It is not amended from here on, because Session 4b data now exists. Also approved: skipping the first 20 windows after a reset, as a setting (default 20), in the harness and in qualification.
Decided by / date: Najam, 2026-11-29

## 12. D1 fault strength

Question: how hard should D1's cpu.max cap on t1 be?
Why it matters: a cap that barely binds produces rare spikes instead of a steady fault; a cap below t1's demand overloads it, so with the open-loop load generator the queue grows for the whole run and latency depends on where you measure. Neither is a stable fault to qualify.
Options: (a) keep 0.6 CPU; (b) 0.35 CPU; (c) 0.5 CPU.
Facts: session 4 measured t1 at about 0.44 CPU at 2,500 requests/s (`cpu_pct` 19 to 23% of 2 vCPUs). That usage comes from the VM's cgroup scope, the same cgroup cpu.max caps, so it includes the vCPU, emulator and vhost threads. At 0.6 (about 73% load) 11 of 12 windows matched healthy N1 and one read 42,137 us. 0.35 is about 126% load. 0.5 is about 88% load.
Recommendation: (c). Check the first run for a rising p99 across windows and for loadgen `dropped` counts; if either appears, raise the cap.
Session 4b (2026-11-29): at 0.5, t1 measured 24.1 to 25.0% of its 2 vCPUs in every window, which is the cap itself, so its demand was about 0.48 CPU, not 0.44. It sat near 640 us for about 25 windows, then queued to 50 to 72 ms for 5 windows and 4 to 8 ms after; loadgen `dropped` stayed 0. 0.5 is about 100% load in practice.
Decision: amended to 0.55 CPU (`55000 100000`), about 87% of the measured 0.48. Check the first run again for a rising p99 and `dropped`. D1 is re-qualified under the new rule.
Decided by / date: Madhav (scenario owner), proposed by Najam in the review of PR #12, 2026-11-29; amended after Session 4b, 2026-11-30

## 13. Code comments

Question: do code comments and docstrings belong in the repository?
Why it matters: the team's style is no comments or docstrings, and the statistics modules define numbers that a reviewer needs to be able to check.
Options: (a) none anywhere; (b) none, with an exception for the statistics modules; (c) allow them freely.
Facts: `qualstats.py`, `verdictstats.py` and `latency_hist.py` define what a number means, which tests and thresholds were used, and where hardcoded tables came from. The rest of the code carries none.
Recommendation: (b).
Decision: The team's style is no comments or docstrings. Exception: the statistics modules qualstats.py, verdictstats.py and latency_hist.py may keep docstrings that define what a number means, the tests and thresholds used, and where hardcoded tables came from. The simulation scripts scripts/verdict_stats_sim.py and scripts/verdict_grid_sim.py, which are the evidence behind the statistics, may keep their docstrings and comments. Everywhere else, no comments or docstrings.
Decided by / date: Najam, 2026-11-29
