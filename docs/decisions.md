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

Amendment proposed 2026-12-03: within-reset qualification.
Question: compare conditions inside one reset instead of across resets?
Why it matters: the rule above measures each condition after its own reset, so the reset-to-reset level shift sits in the noise and in every comparison. Session 4c measured that shift at 0.33 log SD, against 0.001 to 0.09 between windows of one reset. At 0.33, a scenario needs a loss of roughly 3 x 0.33 in log terms (about 170%) before the signal test can pass, so almost nothing qualifies.
Options: (a) keep the across-reset design; (b) within-reset segments, with the verdict pooled over several resets.
Facts: every reset measures four scored segments in a fixed order: clean, faulted, fixed, clean again (`clean_end`). Before each segment after the first, the backlog of windows written while the injector, the fix or the restore ran is skipped, then 12 settle windows are measured and saved but not scored. The order is fixed, not randomised, because the fault cannot be removed and reapplied cleanly within a reset. Before `clean_end`, the scenario's undo script (`scripts/injectors/undo/<id>.sh`, where one exists) stops what the injector started outside the fix knobs (stress-ng, iperf3, a memory hog), then the reference-fix knobs get back the values they had before injection. Without an undo script, `clean_end` can still hold the injector's load. Every diagnose scenario with an injector has an undo script; a test enforces it. Segment values use the same statistic as above (decision 10). Najam's Dec 2 testbed run saw t1's p99 drift about 4% within one reset.
Proposed rule: noise = sqrt(sum over resets of (log clean_end - log clean)^2 / (2 R)), R df, the SD of one segment value inside a reset. Drift or a leftover load inflates it, which makes the signal test harder, never easier. Signal: the one-sided 95% lower bound (t, R - 1 df) of the mean per-reset log loss, log faulted minus log clean, is at least 3 x max(noise, the scenario's noise floor). Recovery: a one-sided 95% t-test that the mean per-reset contrast (faulted - fixed) - 0.75 x (faulted - clean), direction-signed raw values, is above zero. Both must pass. The reference is the first clean segment only, because a `clean_end` that holds a leftover load sits near the fixed state and would shrink the gap the fix must close. Drift (log clean_end - log clean, with a 95% interval) and a sign-flip permutation p are reported, not used to decide. Detrend: because the fixed segment always follows the faulted one, drift biases the recovery test (Najam's simulation, 30% loss, 90% true recovery, 2% noise, 6 resets: 96% pass with no drift, about 50% at +4%, and a 70% fix passes 18% at -4%). When the undo script ran in every reset, each reset's faulted and fixed values are divided by exp(slope x (t - t_clean)), where slope = (log clean_end - log clean) / (t_clean_end - t_clean) and t is the mean window number of a segment's measured windows. That restores 97% with 0% false passes. Without an undo in every reset the detrend is skipped, because it would read a leftover load as drift (a 60% fix passed 30% that way), and the output says so (`detrended`, `detrend_note`). Undetrended, linear drift biases the loss by about one segment interval's drift, about 1.3% at 4%. 6 resets (minimum 4), 24 windows per scored segment, 12 settle windows. One attempt per scenario per testbed and every attempt reported, as above. `hyperion qualify --design across` keeps the old design for comparison.
Lengths: 6 resets matches the 6 blocks above, giving 5 df for the t-tests and 6 for the noise; each extra reset costs about 13.5 minutes. 24 windows per segment matches the session 3 references and the across design, and a 24-window faulted segment holds the 12-window baseline that `scripts/verdict_validate.py --qualify-json` draws plus 12 more, enough for its pseudo experiments at 3-window blocks (the Dec 4 experiment-length decision). 12 settle windows (60 s) is twice the 30 s `warmup_s` the across design waits after injection; the settle windows are saved, so whether 60 s was enough can be checked from the data.
Time: per reset, a 12.7 s reset, 30 s warmup, about 75 s of post-reset windows up to 21, 4 x 24 scored windows (8 minutes), 3 x 12 settle windows (3 minutes) and about 30 s for the injector, fix and restore: about 13.5 minutes, so about 81 minutes per scenario at 6 resets. The across design is about the same at a 12.7 s reset (18 runs of about 4.5 minutes). The 7.5-minute first reset after a boot comes once per queue.
Recommendation: (b). D1, D2 and every scenario qualified under the across design are re-qualified under (b).
Decision: (b), as proposed, with the detrend and the undo step (#47). D1, D2 and every scenario qualified under the across design are re-qualified under (b). The across design stays available as `hyperion qualify --design across` for comparison only.
Decided by / date: Najam, 2026-12-03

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

## 14. Head-to-head comparisons use intervals

Question: does criterion 1's "more often than the one-shot LLM" pass on the point estimate, as decision 6 allows for the fixed targets?
Why it matters: decision 6 lets a rate pass on its point estimate against a fixed target. A head-to-head comparison at about 10 episodes per tuner can show a large gap by chance.
Options: (a) point estimate only; (b) the 95% interval for the difference of the two rates must exclude zero, with the point estimate reported beside it.
Facts: the interval is Newcombe's hybrid score interval for the difference of two proportions (Wilson-based). Hyperion must also reach the 70% target. With 10 episodes each, Hyperion needs at least this many correct for a given one-shot count:

| One-shot correct | Hyperion needs |
| --- | --- |
| 0 of 10 | 7 |
| 1 of 10 | 7 |
| 2 of 10 | 7 |
| 3 of 10 | 8 |
| 4 of 10 | 9 |
| 5 of 10 | 10 |
| 6 of 10 | 10 |
| 7 of 10 or more | impossible |

Criteria 2 and 4 follow the same idea: they pass only if a two-sided 95% t-interval for the mean paired log difference over scenarios is above zero. The t-interval replaced a percentile bootstrap, which passed a true zero difference at 13% with 3 scenarios and 7% with 6 (nominal 2.5%). The exact sign-flip p is reported beside it and is not used to decide.
Recommendation: (b). `analyze --one-shot-rule point` keeps (a) available.
Decision: (b). Decision 6 covers hitting fixed targets, and head-to-head comparisons use intervals.
Decided by / date: Najam, 2026-11-29

## 15. Guard rule and watches

Question: when should the guard revert an experiment, and which metrics should it watch?
Why it matters: a guard that trips on noise aborts experiments, censors screening runs and records a "worse" verdict against a knob that did nothing; a guard that trips too late leaves a harmful change in place.
Options: (a) keep one window more than 20% worse on every watch; (b) two windows in a row more than 20% worse (Najam's proposal); (c) (b), and also stop watching idle tenants and watch the goal tenant's rps.
Facts: t2 and t3 "throughput" is the guest's cpu_pct. An idle guest reads 0.1 to 0.25%, so a drop from 0.24 to 0.13 counts as 45% harm. On the Session 4b calibration recordings with D2's task, the real guard tripped in 41% (n1), 29% (d2) and 36% (d4) of 24-window experiments with no change, mostly on t2/t3 throughput, and marked 16%, 11% and 8% unfair. In the Session 3 and 4 episodes, 7 of the 14 guard reverts named t3.throughput, an idle guest. The load generator reports p99 0 and rps 0 when t1 stops answering, which the guard read as an improvement; t1 rps stays within 2,497 to 2,502 in every recorded window. Two windows in a row halves d2's false trips from t1 noise (19% to 10%) and catches 97% of a +40% harm, one window (5 s) later. A real D2 fix cannot trip the guard: healthy windows never exceed 892 us, and the lowest d2 reference is 1,887 us.
Recommendation: (c). With it, the same recordings give 6% (n1), 10.5% (d2) and 0% (d4) no-change trips, 0% unfair, and catch 99%, 97% and 100% of a +40% harm.
Decision: (c). A watch trips on two consecutive windows (by window number) more than guard_max_harm_pct worse. Non-goal tenants are watched only if their baseline median is at least 5 (cpu_pct units). A latency goal adds the goal tenant's rps. Explicit task constraints are always watched.
Decided by / date: Madhav (guard owner), proposed by Najam in his screening email, 2026-11-30; approved by Najam in the review of PR #22

## 16. The agent freeze is tied to held-out data, not a date

Question: when does the agent (prompts, tools, harness behavior) stop changing?
Why it matters: the held-out results are only believable if the agent was not tuned after seeing held-out data. The Dec 6 date (Gate 2) was arbitrary. What matters is the first held-out final run.
Options: (a) freeze on a date; (b) freeze when the first held-out final run starts, with a re-run rule for later changes.
Facts: until the first held-out final run starts, no held-out data has been seen by the agent. After that, any change to the agent could be a response to held-out results.
Recommendation: (b).
Decision: (b). The agent can change freely until the first held-out final run starts. After that, a change is allowed only if every completed episode it affects is re-run on the new version (all tuners for a scenario must use the same agent version) and the change and its reason are logged in this file. Najam can override even that. If he does, the report states that the agent changed mid-evaluation and why. This replaces "after Gate 2 the agent's prompts and tools are frozen" wherever it appears (README, docs, the team context). Decision 1's reference to the Gate 2 freeze only dates when the held-out scenarios may be run; the rule here decides when the agent stops changing.
Decided by / date: Najam, 2026-11-30

## 17. Experiment screening is committed

Question: does experiment screening ship in the final runs?
Why it matters: the professor suggested testing many variations together on Nov 29, and the team told him it is being built. The bottleneck is measurement time on the live host, and one host runs one configuration at a time, so the gain has to come from learning about several candidates from each measured window.
Options: (a) keep screening only if it is merged and working by a date; (b) commit to it, and treat the checks as deadlines to fix by.
Facts: a simulation on the Session 4b calibration noise (`scripts/screening/`, with the results in `docs/screening.md`) shows screen and confirm finding a fix that one at a time and pooling miss, including a helpful change cancelled by a harmful one and a fix that needs two knobs together. The guard rule changes how well any strategy does, and it is merged as decision 15 (two bad windows in a row, idle tenants skipped).
Recommendation: (b).
Decision: (b). Screening ships in the final runs. The Dec 2 checks (both screening PRs merged, the live Lumen episodes clean, the real-guard simulation) and the Dec 5 hardware check in Session 6 are fix-by deadlines, not keep-or-drop points: anything failing gets fixed. The `--no-screening` switch stays, for the ablation (Hyperion with and without screening, the evidence that screening helped) and as a last-resort emergency switch only. The design decisions:
1. The agent runs the confirmations as normal experiments. The harness never confirms or commits anything from a screen.
2. A screen has 3 to 6 candidates. Screen runs are exempt from the 3-change cap (up to 6 changes per run), but every candidate and every run's combination must pass the gate, the guard watches every window, and everything is rolled back.
3. A screen is charged by the windows it measures, not a flat 2. It costs `ceil(screen windows / experiment windows)` experiments, computed from the episode config. A screen measures 54 windows (3 baseline, 16 runs of 3, and at least 3 to settle) and an experiment measures 12 at the default config, so the cost is 5 experiments there and 3 at 24-window experiments. This keeps the measurement time comparable with the baselines at the same trial budget. The cost therefore depends on the experiment length decided on Dec 2. The simulation in #26 validated screening only at 24- and 36-window experiments. If Dec 2 picks a shorter length, the simulation is re-run at that length before screening is relied on. At the default 12-window experiments a screen costs 5 of the 6 experiments, which leaves one confirm and no room for the pair test, so on Dec 2 the experiment length and whether to use screening are decided together, from #10's length study and the screening simulation.
4. A `--no-screening` flag removes the tool and its prompt step.
5. The guard change is decision 15 (Madhav's #22, merged), not part of screening.
6. Delivery is two PRs: the engine (S1) and the agent wiring (S2).
Decided by / date: Najam, 2026-11-30

## 18. Post-reset skip length

Question: how many windows after each reset are measured and dropped, now that the guest timers are fixed?
Why it matters: every dropped window is qualification and episode time spent measuring nothing; too few and the post-reset spike leaks into the clean segment.
Options: (a) keep 20; (b) cut to 8.
Facts: Session 4c (results/session4c-20261201): after the timer fixes, all 120 job-queue lines across 20 resets are empty, and the spike is gone from window 6 to 7 in 8 of 8 runs. The first window seen after a reset is about window 7.
Recommendation: (b), from Madhav's Session 4c email.
Decision: (b). Skip 8. The code default (`DEFAULT_SKIP_WINDOWS`, qualify's `--skip-windows`) is still 20, so Session 5 passes 8 to `qualify_queue.sh` by hand on both testbeds; changing the default is a separate PR.
Decided by / date: Najam, 2026-12-02 (email "Hyperion: Dec 2 decisions and your tasks")

## 19. Final model, per-episode cap and final-run budget

Question: which model runs the final episodes, with what per-episode cap and total budget (decision 2 left these to the pilot)?
Why it matters: under #35 an episode that hits the cap counts as a wrong diagnosis, so the cap and the model are chosen together, and the budget decides how many episodes fit.
Options: Opus 5.5, Sonnet 5.5 or Haiku 5.5 as the engineer; the reviewer on the same model or on Opus (the CLI default); a $1 or $2 cap.
Facts: Hamza's pilot (Dec 3; 39 replay episodes on 13 dev recordings, one per model, $8.71, screening on, `--no-strict-tools`). Correct cause on D2: Opus 2 of 9, Sonnet 4 of 9, Haiku 5 of 9, all within noise (the D1 recordings show no fault, so D1 scores say nothing). Cost per episode, mean and max: Opus $0.51 and $0.64, Sonnet $0.15 and $0.32, Haiku $0.011 and $0.019. The governor reserves about $0.42 per Opus call, so a $1 cap stops Opus at about $0.60; 7 of 13 Opus episodes stopped without a report. No model used screening. Nemotron was not run. Replay reads every experiment as "no change", so hardware costs are unknown until Session 6. The final runs hold about 47 to 71 LLM episodes, depending on how many scenarios qualify.
Recommendation: Sonnet 5.5 for engineer and reviewer, cap $1, Console limit $40.
Decision: as recommended. Sonnet 5.5 for both the engineer and the reviewer; per-episode cap $1; the team's Console spend limit goes from $15 to $40, rechecked against Session 6's real costs on Dec 5. The finals stay on Claude, since Nemotron was not piloted.
Decided by / date: Najam, 2026-12-03 (email to Hamza, Dec 4)

## 20. Session 5 run rules

Question: in what order do the two testbeds qualify, and how are attempts numbered?
Why it matters: decision 7 gives one attempt per scenario per testbed, so an attempt spent on a broken setup is lost, and the experiment-length decision needs real D2 and D4 windows early.
Facts: D2 qualifies on najam-1 and D4 on madhav-1. The held-out undo scripts (#49) merged before Nathan's check of their contents, and the within-reset detrend relies on them. D1 and D7 already have attempts on madhav-1 from Sessions 3 and 4 under the old design.
Decision:
1. D2 runs first on najam-1 and D4 first on madhav-1.
2. Held-out scenarios run last on both testbeds, after Nathan's check of #49.
3. A scenario with an earlier attempt on a testbed runs as the next attempt number. The decision 7 amendment is the documented fix that allows the re-run, and every attempt is reported.
Decided by / date: Najam, 2026-12-04 (email "Session 5: the split, and four things before you start madhav-1's queue")

## 21. D10's goal metric

Question: which of t1's fio write latencies is D10's goal, wr_p99_us (as written) or wr_p999_us?
Why it matters: qualification needs the fault to move the goal by at least 3 x the noise; a goal the fault barely moves spends D10's one attempt per testbed on a known fail.
Options: (a) keep wr_p99_us; (b) wr_p999_us.
Facts: Najam's Dec 3 runs on najam-1 (FIO_RATE 4m, one 18-window block per condition, two passes in reverse order), under D10's fault against normal writeback: wr_p99 rose 6% and 8%, wr_p999 rose 47% and 71%. wr_p999 also moved 13% between the two normal blocks, so the size of the rise is rough. This metric was chosen after seeing these numbers, and the report says so. D10's cause is writeback bursts, which show in the tail. The guard and the analysis count wr_p999_us as a latency goal, so t1's wr_mbps stays watched.
Recommendation: (b).
Decision: (b).
Decided by / date: Najam, 2026-12-04

## 22. What counts toward Gate 2: improve and do-nothing scenarios

Question: do improve (G) and do-nothing (N) scenarios count toward Gate 2's 12 qualified scenarios, and if so, by what rule?
Why it matters: decision 7 only defines qualification for scenarios with a fault and a fix, so qualify gave G and N no verdict. With D6 failed on najam-1 (its fault does not reach memcached) and D8 cut, qualify can judge exactly 12 scenarios (D1 to D5, D7, D9 to D12, X1, TR1), so every one would have to pass. The claim covers "recovers or improves", and the do-nothing scenarios test restraint, so leaving them out also narrows what the 12 stand for.
Options: (a) only diagnose and tradeoff scenarios count; (b) G and N count under a rule written now, before madhav-1's and the held-out results are in; (c) Gate 2 becomes a checkpoint and the report states however many qualify.
Facts: Session 5 on najam-1 (Dec 4): G2 and N2 ran with no verdict. N2's within-reset noise read 481% because nothing undid its overload, so its final clean segment was still overloaded. The rule is chosen after D6 failed and before any G or N result was judged; the report says so.
Decision: (b), with (c) as the fallback if fewer than 12 still qualify. Every kind uses the within-reset design and one attempt per scenario per testbed, with every attempt reported (decision 7). Runs before this rule gave G and N no verdict, so they are reported as exploratory and are not attempts.
- Diagnose and tradeoff: unchanged (decision 7).
- Improve (G): the fix is the scenario's `reference_fix`, or the expert static profile (src/hyperion/data/profiles.yaml) when it has none. Values the gate refuses are skipped and listed. The scenario qualifies if the one-sided 95% lower bound of the mean per-reset log gain, fixed against the faulted segment just before it (the G injectors change nothing, so that segment is clean), is at least 3 x the noise the signal test uses (the larger of the within-reset SD and log(1 + floor%)). A scenario's owner may write a `reference_fix` for a G scenario before its run, never after.
- Do-nothing, healthy (`true_cause: none`, N1): qualifies if the within-reset noise is at most the testbed floor, so a harmful change would show, and the one-sided 95% upper bound of the mean per-reset log loss (scenario segment against clean) is below 3 x the noise the signal test uses, so the scenario itself does no detectable harm. The second part is the mirror of the signal test; Madhav proposed it in review (#56), since the noise check alone never looks at the scenario segment.
- Do-nothing, outside tuning (`true_cause: outside_tuning`): qualifies on the signal test alone, since by design no setting fixes it. This needs an undo step so the final clean segment is clean; N2 gets one (restore the offered load).
Decided by / date: Najam, 2026-12-06

## 23. Held-out causes disclosed before the first held-out run; the agent takes bug fixes only

Question: what may change in the agent now that the held-out causes have been seen?
Why it matters: decision 16 lets the agent change freely until the first held-out final run, on the assumption that whoever changes it has not seen the held-out answers. The held-out results are only believable if the agent was not shaped by them.
Facts: On 2026-12-06, the #49 contents check (a PR comment, in this public repository, and an email to Najam, Hamza and Madhav) described what each held-out injector does for D3, D5, D7, D9, D10, D11 and D12. Najam, Hamza and Najam's Claude session have read it. Madhav wrote those injectors. Before that, Najam and his Claude session had already seen D10's values while resolving the #39 conflict (Dec 3) and its write-latency effect (Dec 3 to 4). No held-out final run has started.
Options: (a) keep decision 16 as is; (b) from now until the first held-out final run, the agent takes bug fixes only; (c) freeze the agent now.
Decision: (b). From 2026-12-06 the agent's prompts, tools and logic change only to fix a clear bug, with each fix and its reason logged here before it merges. Examples that qualify: a request the API rejects (#53), or a tool description that states the wrong cost (the screen_changes "Costs 2 experiments" text, against decision 17). Nothing new that could be shaped by knowing the held-out causes. Decision 16 still applies once the first held-out final run starts. The report states this disclosure and the rule.
Bug fixes logged under this rule:
- Dec 12, #60 (found by Madhav in review): `memcached_threads` and `memcached_max_conns` restart memcached, which empties the cache. The load generator loads its keys only when it starts and counted a miss as a success, so after a restart every request was a cheap miss and latency looked better although nothing had improved. Any tuner trying either setting could be scored "improved". Fix: a memcached restart on the load generator's tenant now restarts `hyperion-loadgen` and waits until it has written a window after reloading its keys (the collector repeats the last load generator record while it is down, so waiting is needed, not only the restart). The load generator now counts misses per window, the collector passes them into `WindowMetrics` as `misses`, the guard reverts on any window with misses, and qualification fails an attempt that measured one. The Engineer's `snapshot_metrics` output leaves the field out, so its view is unchanged.
Decided by / date: Najam, 2026-12-06

## 24. Redesigning scenarios that fail qualification, held-out included

Question: may a scenario that failed qualification get a new design, and may held-out scenarios too?
Why it matters: decision 7 gives one attempt per scenario per testbed, and decision 20 allows a re-run only with a documented fix. Most failures so far are scenarios whose fault does not reach t1, not testbed problems, so without new designs the held-out test rests on D9 and D10 alone.
Facts: As of 2026-12-07, D2, TR1, D9, D10, X1 and N2 qualified. D1 (attempt 2), D4, D6, G2 and held-out D3, D5, D7, D11 and D12 failed; most show no effect on t1 at 2,500 rps, and in D3 and D7 t1 ran faster when faulted. madhav-1's clean level held at 1,075 to 1,108 us across all 60 resets, so the testbed is not the cause. The professor moved the deadline to about 2026-12-20. No tuner has run on any held-out scenario. Qualification only tests whether a fault and its fix move the goal; no tuner is involved.
Options: (a) no redesigns; failed scenarios are cut and reported. (b) one documented redesign per scenario. (c) as many documented redesigns as needed, under the rules below.
Decision: (c).
1. Only the scenario's author changes it.
2. A held-out redesign is proposed and reviewed by what changes in the scenario files only, never by what the fault does, and Najam reviews it blind (decision 23 records what has already been seen).
3. Each redesign runs as the next attempt number on its testbed (decision 20, item 3). Every attempt, failed ones included, is logged and reported.
4. Scenarios freeze when the first held-out final run starts. No change to a scenario is ever based on how a tuner did on it. A redesign that has not qualified by then is cut and reported.
Outcome so far (2026-12-09): the author (Madhav, who wrote D1, D3 to D7, D11 and D12) found no version of D3 or D4 that keeps its cause and its reference fix on this testbed, so both are cut and reported. Redesigns of D1, D5, D6, D7, D11 and D12 are on branches.
Gate 2 has fewer than 12 qualified scenarios, so decision 22's fallback applies: it is a checkpoint, and the report states the count.
Decided by / date: Najam, 2026-12-07 (team email "Hyperion: new deadline (Dec 20), revised plan, and held-out redesigns")

## 25. Which recordings the experiment-length rule uses

Question: the experiment-length rule (PR #10, section 14.6) names Session 4b's recordings. Are they still the right data?
Why it matters: the rule decides how long the agent's experiments are in the finals, and it may change only by an entry here, made before the data is scored.
Facts: the Session 4b recordings (madhav-1, 2026-11-29) were made before guest clocks were synced on every reset and guest timers were stopped (#12, #17, #23), before the post-reset skip moved to 8 windows (decision 18) and before within-reset qualification. Each holds 500 idle windows, enough for 39 pieces at block length 3 only. najam-1 has no recordings, and calibration is per testbed (section 10 of the design note). The testbeds are quieter now: across 2,592 windows of N1, G1, D4 and D1 qualification on madhav-1 (Dec 4-5) no window was above 1.5 times its run's median, against A/A swings of about 10% in the 4b D2 recording. Scored against that recording, X1's real fix is detected 1.4% of the time at block length 3, which reflects the old noise, not the current testbed. The validation tools only cut pieces at stride T; stride T/3 was added to #10 (c3dd0bf).
Decision:
1. The rule runs on new recordings made on each testbed from main as of 2026-12-07 or later: one N1 recording (healthy) and one D2 recording, each made with `hyperion record-calibration --idle-windows 680 --skip-windows 8`. 680 windows is sized for the longest candidate: at block length 12 and stride T/3 it gives the 39 pieces the rule asks for, so every candidate length can be tested.
2. Where stride T gives fewer than 39 pieces, the rule uses stride T/3 (`--stride-divisor 3`), as section 14.6 already allows.
3. Condition 2 assumes a real fix that cuts p99 by at least 40% (D2's Session 3 size), but the dev fixes now measure about 34 to 38% (from Session 5 loss and recovery: D2 on najam-1, TR1 on najam-1, X1 on madhav-1). Condition 2 therefore uses each state's dev scenarios' real faulted and fixed windows at the fix size they measured, and the report gives that size next to the power. Smaller fixes are harder to detect, so this can only make condition 2 stricter.
4. The candidate order, conditions 1 and 3 and the 80% power threshold of condition 2, and the state rule in section 7.2 (thresholds frozen, assigned from dev scenarios' qualification windows) are unchanged.
5. The Session 4b recordings stay on their results branch and are reported as the earlier testbed regime. They are not used for the length decision.
Decided by / date: Najam, 2026-12-07

## 26. Wait after injection in the finals, and experiment length for the healthy state

Question: how long should a final episode wait after the fault is injected before it measures its baseline, and how long are the agent's experiments in the healthy state?
Why it matters: an experiment that runs while a fault is still settling can read the settling as an improvement, and the experiment length sets both false positives and power for every tuner.
Facts (najam-1, Session 6, decision 25 recordings; dev scenarios only):
1. Episodes inject the fault right after the reset (testbed.prepare), then skip `--skip-windows` windows (code default 20) and measure 12 baseline windows; the 30-minute clock starts before the skip.
2. Faults are not steady at first. In the 680-window D2 recording, t1 p99 ran at 2 to 3 times its settled level in windows 18-25 and 36-41, then stayed within a few percent apart from one stretch near window 140 at about +19%. In TR1's qualification the faulted level was raised for about the first 12 windows of the faulted segment (12 to 30 windows after injection) in 4 of 6 resets. X1's repeating spike lands about 25 windows after injection. Clean and fixed segments stayed within about 2%.
3. A no-op A/A change in the D2 recording (windows 26-37) was judged improved by the current verdict, because one of its old blocks hit a burst.
4. D2 and TR1 are healthy by the stall index (section 7.2), as are both najam-1 recordings. At block length 3 with the baseline-scaled ratio, calibrated on the N1 recording: rotated-fold false positives 1.8%, A/A 0 of 6, faulted against faulted 10.0% (D2) and 3.4% (TR1) on qualification segments that include the onset, but 2.8% on D2's settled windows (after window 61). At block length 6 the settled figure is 6.1%. Power on D2's and TR1's real fixes (about 35%) is about 85% and 67%.
5. No LLM episode has run on a testbed yet, so the time from injection to the agent's first experiment has not been measured.
6. Qualification settles only 12 windows after injection, so its faulted segment covers roughly windows 12 to 36 after injection, which overlaps the onset bursts. A scenario could qualify on its onset alone and be weaker by window 48, when the finals start measuring (Madhav, review of #59). For D2 it holds: its settled level in the recording is about 52% above its clean level, the same loss qualification measured.
Decision:
1. Every final episode, for every tuner, waits 48 windows after injection before its baseline (`--skip-windows 48`). That covers the latest onset burst seen (window 41) with margin. Calibration settings and the qualifications already run are unchanged; redesign attempts follow item 4.
2. The healthy state uses block length 3 (12-window experiments) with the baseline-scaled ratio, calibrated on each testbed's N1 recording. With the onset excluded it meets condition 1, narrowly (2.8% against 3%). This settles the open question of which recording calibrates a state that has two: the N1 recording, which is not in-sample for any fault.
3. madhav-1 records N1, D2 and X1 (X1 is in the rare-spike state, which has no recording) under decision 25's settings, and its states are judged by the same rule. The outcome is added to this entry before the first final run.
4. Redesign attempts settle 48 windows before the faulted segment (`hyperion qualify --settle-windows 48`), matching the finals.
5. Scenarios already qualified are not re-run. The report gives each one's loss after window 48, from the do-nothing baseline's final episodes (on the faulted box from window 48 on) against the scenario's clean level from qualification.
6. The report states the onset finding, the false A/A verdict, the thin condition-1 margin and the power on the real fixes.
7. Not verified: that 48 windows covers the held-out faults' onsets (not examined, by design), and how soon the agent's first experiment starts.
Decided by / date: Najam, 2026-12-09

## 27. D6 attempt 3: balloon default 512 MiB

Question: D6's attempt 2 lost too little to qualify. Which balloon size does attempt 3 use, and how is it set?
Why it matters: D6 is a dev scenario, and every redesign attempt is logged before it runs (decision 24, items 1 and 3).
Facts:
1. Attempt 1 (Dec 6) failed: the guest swapped stress-ng's idle pages and memcached stayed resident. The rework (1fd3d78) moved memcached to the kvlarge working set (96,000 items, about 774 MB of its 1,024 MB cap) and the goal to t1's p99.
2. Attempt 2 (najam-1, Dec 13) shrank t1's balloon to 640 MiB and lost 12.4% against a bar of about 26%.
3. Two hand checks at 512 MiB on najam-1 (Dec 14, main 5c03119; one reset each, 24 clean windows, injection, 48-window wait, 24 faulted windows) lost 49% (window p99) and 54.9% (pooled-request p99, 1,176 to 1,822 µs). Clean noise was 4.8%. Memcached had 0 misses, 0 evictions and 0 errors.
4. The loss comes from intermittent stalls (3 to 22 ms, and 655 to 730 ms during the onset), not a steady shift: the two halves of the second check's faulted segment lost 7.2% and 108.8%. A 6-reset qualification can fail even though both checks passed. A hand check is not a qualification attempt and is not counted as one.
5. Qualification gives injectors a clean environment, so `D6_BALLOON_MIB` never reaches `d6.sh` from `hyperion qualify`. Only the default can change the size (#64).
6. 774 MB is about 738 MiB, so a 512 MiB balloon is about 226 MiB below memcached's data alone.
Decision:
1. Attempt 3 runs on najam-1 at the new default of 512 MiB (#64), from main as of 2026-12-14 or later, with `--attempt 3 --skip-windows 8 --settle-windows 48` (decision 26, item 4).
2. The result is reported whichever way it goes, with the hand checks and the intermittent-stall finding.
3. If attempt 3 qualifies, D6's verdict state is assigned from its faulted runs by the stall index, like every other scenario. If that state is rare_spike, najam-1 needs a rare-spike (X1) recording before D6 can run in the finals there, since najam-1 has none (the same gap as N2).
4. A further attempt, at any size, needs its own entry here before it runs.
Decided by / date: Najam, 2026-12-14 (Madhav proposed the size in #64)

## 28. Date of the first held-out final run

Question: when does the first held-out final run start?
Why it matters: scenarios freeze at that moment (decision 24, item 4), and so does the agent (section 2 of the team context).
Decision: 2026-12-16. Any redesign that has not qualified by then is cut and reported. The report deadline is about 2026-12-20.
Decided by / date: Najam, 2026-12-14
Amendment (Najam, 2026-12-16): najam-1's finals started at 12:03 CT on Dec 16 (main d9d07f3) as one script, because only Najam can enter the API key on najam-1 and he is away from that afternoon. The script runs the dev scenarios first (D2, TR1, N2, D6, about 15 h), then the held-out ones (D5, D9, D10, N4, about 18 h). The first held-out final run, and so the freeze, is therefore at about 03:00 CT on Dec 17. D1 attempt 4 on madhav-1 (about 15:00 CT Dec 16) is before the freeze and counts if it qualifies. D12 and D11 were cut by their author (no effect at any load tried), and G1 is cut (its last pre-check made the fix 3x slower and najam-1 has no time left for another).

## 29. Calibration for goals scored under other workloads (D10, D11, D12)

Question: decision 25 calibrates from N1 and D2 recordings, which run the default key-value load at 2,500 requests/s. D10 (fio, `t1.wr_p999_us`) and D12 (kvhigh, `t1.rps`) are scored under other workloads, and D11 (`t1.p50_us`) on another metric. How are they calibrated?
Why it matters: a final run refuses any scenario without a calibrated state for its goal (#10), so without this D10 (qualified) and D12 cannot run in the finals.
Facts:
1. A calibration file holds the noise of one goal statistic, measured on a recording with nothing changed. The N1 recordings hold no fio metrics, and their t1 rps is the fixed offered 2,500, which says nothing about rps noise at 40,000 requests/s near saturation (D12's clean run: p99 about 250 ms).
2. D11 runs the default workload, so the N1 and X1 recordings on madhav-1 are the right data for its p50 file (checked Dec 15: 109 ratios per state at block length 3, stride T/3, false positives 0.9% per side). D11 failed attempt 2 (madhav-1, Dec 15, loss -0.16%), so its file is built only if a later attempt qualifies.
3. D10 and D12 differ from N1 only in their workload, goal and wording, apart from the fault. D12's design is not final: its faulted runs have not happened yet (Session 7 on madhav-1), and its load rate may change.
Decision:
1. najam-1 records two no-fault copies of N1 with decision 25's settings (`--idle-windows 680 --skip-windows 8`): N1F (`scenarios/calibration/n1-fio.yaml`, workloads [fio], goal `t1.wr_p999_us`) and N1K (`scenarios/calibration/n1-kvhigh.yaml`, workloads [kvhigh], goal `t1.rps`). Each is the healthy-state recording for that goal on najam-1. N1K is recorded only after D12 qualifies, with the same workload settings (rate included) that D12 qualified with, so the recording matches the load D12 is scored under.
2. Each goal gets its own file, `testbeds/<testbed>/calibration-<metric>.json`, built with the same settings as #65 (block length 3, stride T/3, skip 8). D11's p50 file is built on madhav-1 from its N1 and X1 recordings.
3. Files in `scenarios/calibration/` are for recordings only. They are never benchmark scenarios and contain no fault.
4. A scenario's state comes from its qualification's faulted runs by the stall index, as before. If D10 or D12 lands in a state its testbed has no recording for, it does not run in the finals unless a matching recording is made before the freeze, and the report says so.
5. Each new file's false positive rate is reported. If it is above 3% per side (condition 1), Najam decides before the finals whether that scenario runs, and the report states it.
Decided by / date: Najam, 2026-12-15

## 30. Finals LLM episodes that failed on credit

Question: the Anthropic Console organization ran out of prepaid credit during the finals. How are those episodes reported and re-run?
Why it matters: every held-out LLM episode on najam-1 failed, so without a re-run there is no held-out result for the agent; and the grader scored these failures as wrong diagnoses.
Facts:
1. On najam-1 the credit ran out at 10:06 UTC Dec 17, right as the held-out finals started. All 24 dev LLM episodes before it completed. Every hyperion and one_shot_llm held-out episode after it (28: D5, D9 and D10 at 3 repeats, N4 at 5) ended with status `llm_error` and "Your credit balance is too low to access the Anthropic API". D5-hyperion-r0 ran 2 experiments before the error; the rest made no progress. The five non-LLM baselines are unaffected (70 held-out episodes).
2. madhav-1 uses keys from the same organization, so its LLM episodes since about the same time are expected to have failed the same way.
3. The API returns this as a 400 bad request, which the grader treats as the agent's own invalid request (a miss, not an infrastructure failure). So all 28 were graded as wrong diagnoses and wrong decisions.
Decision:
1. A credit-balance error is an infrastructure failure. The grader marks any `llm_error` whose error text says the credit balance is too low as `infra_failure`: it is listed for re-run, not graded. Other bad requests stay misses.
2. Every failed episode is re-run once credit is restored, with the same flags, the same code (d9d07f3 on najam-1) and the same calibration, as `hyperion` and `one_shot_llm` only. On najam-1: D5, D9, D10 at 3 repeats and N4's failed repeats. On madhav-1: whichever LLM episodes failed.
3. The report lists every failed attempt with its error and time, and grades only the re-runs in its place. D5-hyperion-r0's 2 experiments before the error are reported, not graded.
4. Credit is checked before a re-run starts (a one-token request), so a re-run can't fail the same way unnoticed.

## 31. The agent gets a healthy reference (post-freeze change)

Question: should the agent (and one_shot_llm) be told what this testbed looks like with nothing wrong, and can that change go in after the held-out finals started?
Why it matters: in 8 of the 9 najam-1 held-out fault episodes the agent reported cause "none". Every episode starts after the fault has begun, so the only reference it had (`baseline_means`) was the faulted state, and a degraded but steady level looked normal. No earlier decision chose to withhold healthy levels; it was a gap in the design. CPU placement faults (D2, TR1) leave direct evidence, which is why dev hid it, but D6 (memory, dev) already failed the same way.
Facts (checked Dec 18 against the held-out episode logs and the no-fault recordings):
1. Against the range of 12-window means in the healthy recordings (the same size as `baseline_means`): D5's starting t1 p99 was about 2.5 times the healthy mean, D9's about 1.8 times, and t1 steal was about 10 times healthy in both. These faults are plainly visible with a reference.
2. D10's goal (t1 `wr_p999_us`) is noisy: healthy 12-window means range 31.6 to 45.3 µs, and D10's faulted qualification mean (44.6 µs) is inside that range. Two of the three held-out D10 baselines were just outside it (45.6, 47.9) and one far outside (84.4). The reference alone is not expected to fix D10.
3. In N4 (correct answer: change nothing) a neighbor runs near 100% CPU, against about 0.2% in the reference, where the neighbors are idle. Without care the reference could cause false alarms there.
4. There is no healthy recording under the kvlarge workload, so D6 has no reference until one is recorded.
Decision:
1. Najam overrides the freeze (section 2 of the team context) for this change. It is built and tested on a branch and integrated only if it meets the criteria in point 5.
2. `testbeds/<testbed>/healthy.json` holds, per workload, each tenant's and the host's long-run mean, range of 12-window means and 10th to 90th percentile of single windows, built by `scripts/build_healthy.py` from a no-fault recording on that testbed (najam-1: N1 and N1F; madhav-1: N1). The episode brief and every `snapshot_metrics` result include it, with a note that the neighbors were idle and that a busy neighbor is not a fault by itself. one_shot_llm gets the same reference in its brief. The engineer prompt changes in two places only (working-method step 1 and the "change nothing" bullet), and a test pins the prompt as the measured v0 plus exactly those edits.
3. najam-1 records N1L (`scenarios/calibration/n1-kvlarge.yaml`, 680 windows, decision 25 settings) so D6 has a reference.
4. Test order, hyperion and one_shot_llm only (the other tuners never read the brief, so their episodes are unaffected): dev first (D2, TR1, N2, then D6 once N1L exists), then held-out (D5, D9, D10, N4) with the same repeats as the finals.
5. Integration rule, fixed before any v2 run: v2 goes in if it helps at all (any gain in improved runs or correct diagnoses, dev or held-out) and nothing gets worse: D2 and TR1 improve in every run, and N2 and N4, where nothing should change, are left alone at least as often as v1 (3/3 and 5/5). A false alarm on N2 or N4 counts as getting worse.
6. Reporting: the frozen v1 results stay the held-out headline. v2's held-out results were designed after seeing held-out failures, so they are reported next to v1, labelled post-hoc, with this decision as the reason.
Decided by / date: Najam, 2026-12-18

## 32. V3: fixes from the v2 diagnosis and the blind review (post-freeze)

Question: which changes go into the agent after v2's najam-1 test (results/v2-najam1), and how are they tested and reported?
Why it matters: v2 found the right cause more often, but several correct investigations failed because of our own tooling, not the agent's reasoning. A blind reviewer (an agent given only the code and the 52 v2 episodes, with scenario names, grades, injectors and grading code removed) reached the same findings independently and added several; each finding below was checked against the code.
Facts:
1. D9: applying vhost_pin and emulator_pin together worked, but switching back did not. The revert moved the vhost threads back to CPUs 1 and 3 before widening the emulator cgroup, which the change had narrowed to CPU 2, so `taskset` failed with "Invalid argument" and the rollback reported `restored: false`. A test with a kernel-like fake reproduces the error on v2's code.
2. D6: raising t1's memory ran `swapoff -a` in an already starved guest; afterwards memcached's cache was empty, so every later experiment tripped the guard on cache misses after one window. The agent could not see misses.
3. Fairness for tenants without a workload metric used CPU time (`throughput` = `cpu_pct`), so moving t3's network helper threads counted as harm to t3 whatever happened to its traffic (D9, +28.7% on t1, refused).
4. `thread_placement` claimed to show emulator and vhost threads but returned vCPU threads only. The reviewer asked for probes that don't exist in 12 of 35 non-approvals and enforced a step limit the gate doesn't in 6.
5. Hyperion saw the configuration only knob by knob; one_shot_llm saw all of it. Hyperion never read D10's dirty-page settings or (in one D5 run) the KSM settings.
6. D10: hyperion compared baseline means with single-window noise and called a mean outside the healthy 12-window range "noise".
Decision (Najam, Dec 19):
1. Changes in the same set are applied in a fixed order everywhere (emulator_pin first, vhost_pin last), in experiments, reverts, commits and restores.
2. Raising VM memory no longer touches guest swap. Cache misses trip the guard only above the misses already seen in the control arm of the same experiment (zero in a normal episode, so decision #60's protection is unchanged there), and the agent sees misses.
3. Each VM's network traffic is measured from its host interface (`vnet_mbps`). A neighbour moving at least 50 Mbps is guarded on its traffic; otherwise on CPU as before.
4. The brief lists every knob's current value (as one_shot_llm's already did) and `outside_healthy_range`: baseline means outside the healthy 12-window range, computed by code, also in every snapshot.
5. `thread_placement` reports emulator CPUs and each vhost thread's allowed CPUs, last CPU and CPU use; a new `host_top_threads` probe lists the busiest host threads with their owning VM. The reviewer is told what the gate already checked (including the absolute step limit) and gets the list of real probes. The gate refuses changes to a knob's current value, and an unknown hypothesis id lists the recorded ids. A failed rollback is reported as failed.
6. The prompts define the cause classes by the subsystem at fault. These definitions were written after seeing held-out grades (D9 is graded network, D7 interrupts), so this one change is the most open to teaching to the test; it is stated as such in the report.
7. Not changed: the measurement design (verdict spread, windows per arm). It is the cause of D2/TR1's lower v2 "improved" counts, but changing it needs recalibration.
8. Test as decision 31: hyperion and one_shot_llm on najam-1, dev then held-out, same repeats; v3 goes in if it helps without new false alarms on N2 or N4. Reported next to v1 and v2, labelled post-hoc.
Decided by / date: Najam, 2026-12-19
Result (najam-1, Dec 19, commit 88718e5, results/v3-najam1): hyperion improved runs, V3 against v2 and v1: D2 3/3 (2/3, 3/3), TR1 1/3 (1/3, 3/3), D6 0/3 (0/3, 0/3), D5 3/3 (2/3, 1/3), D9 0/3 (0/3, 0/3), D10 1/3 (0/3, 0/3). Held-out faults improved: 4 of 9 (v2 2 of 9, v1 1 of 9). N2 3/3 and N4 5/5 left as found, as in v1 and v2, so no new false alarms. The rule in point 8 is met and V3 is merged. Diagnosis grades come from the grader on the packed results.

## 33. Rank verdict rule

Question: should new runs judge experiments with the mirrored-round rank rule instead of the calibrated interval?
Why it matters: the interval rule confirmed a real fix in 8% of D10 pieces and 11% of D6 pieces, so correct fixes could not be committed.
Facts: docs/verdict-rank-rule.md. Offline, it detects 69 to 100% of real fixes on the nine fault scenarios, with no false "improved" in 13 do-nothing sets. It has never run live, and it takes up to twice as many windows.
Proposal: use `--verdict-rule rank --max-seconds 2700` for every tuner in the next round. The interval rule stays the default.
Decision: Approved as proposed.
Decided by / date: Madhav, 2026-12-26

## 34. A guard stop is not a "worse" verdict

Question: what does an experiment that the guard stopped say about the goal?
Facts: on D9 the fix improved t1's p99 by about 45% while t2 and t3 lost throughput. The verdict said "worse", and the Reviewer then refused every retry.
Proposal: "worse" only when the goal tenant was harmed, otherwise "no_change" with fairness_ok false. The Engineer and the Reviewer also get one plain sentence on what happened. A guard-stopped change still cannot be committed.
Decision: Approved as proposed.
Decided by / date: Madhav, 2026-12-26

## 35. The reference fix must be fair to qualify

Question: can a scenario qualify when its own fix breaks the guard or the fairness limit?
Facts: D7 and D9 did, in 6 of 6 resets each. Every other qualified scenario passes the new check (D1 and D10 trip in 1 of 6).
Proposal: qualify refuses when the guard would stop the fix in more than half of the resets, or when a neighbour's mean loss is over the fairness limit.
Decision: Approved as proposed.
Decided by / date: Madhav, 2026-12-26

## 36. D7's label

Question: what is done about D7, whose injector stopped moving interrupts on 2026-12-09 while its label stayed "interrupts"?
Facts: the cause is network. Relabelled, the final round reads Hyperion 4 of 12 and one-shot 11 of 12 (graded: 4 and 8). Madhav wrote the redesign and missed the label.
Proposal: keep the finals as graded, state the correction in REPORT.md section 7.6, and retire D7.
Decision: Approved as proposed.
Decided by / date: Madhav, 2026-12-26

## 37. The next agent round and a fresh held-out set

Question: how are the agent changes in docs/audit-2026-12.md tested?
Facts: they were made after reading held-out episodes, so D3 to D12, G3, N3 and N4 can no longer give an unbiased result (decision 16).
Proposal: check on dev scenarios on madhav-1 first, then freeze, then one round there on a sealed held-out set, following docs/audit-2026-12.md. Madhav now works on the project alone, so the set is sealed instead of being written by a second person.
Decision: Approved as proposed.
Decided by / date: Madhav, 2026-12-26
