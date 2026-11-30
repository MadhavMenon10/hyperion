# Honest verdict intervals: design note (T5), revision 4

Status: approved by Najam on Nov 29 and implemented in this PR (decisions in section 11 and `docs/decisions.md` entry 11). Revision 4 (section 14) is a design study of the experiment length and the interval scale, after the Session 4 finding of a latency spike at windows 17 to 18 after every reset. It changes no code. Najam decides after `scripts/verdict_validate.py` has run on Session 4b data. Every table below is pasted from the output of `scripts/verdict_stats_sim.py` (fixed seed, about 2.5 minutes, `uv run python scripts/verdict_stats_sim.py`; `--only requests,length` runs the new parts). Two runs give identical output apart from the elapsed-time line.

Revision 2 applied Najam's decision 10 (`docs/decisions.md`): for latency percentile goals the arm statistic is the percentile over all requests in the kept windows, from merged per-window histograms (PR #11). Throughput and other averaged metrics use the mean of the kept windows. Without histograms the mean of window values is used and the verdict is marked `statistic="window_mean"`. The median proposed in revision 1 is dropped for latency goals. Sections 5.1 to 5.5 are the evidence about the interval method. Sections 6 and 7 cover the request-level statistic. Revision 3 adds the power at realistic fix sizes (section 6.6), the state-assignment rule with its thresholds (section 7.2), the decisions, and what was built.

## 1. Summary

Revision 4 headline (section 14): the false-positive guarantee of the rank rule holds in every simulated state, length and calibration size. The power in stall-prone states does not. With the baseline-scaled ratio the code implements it plateaus at 3 to 35% at any length up to 48 windows, because the scale comes from the same 12 baseline windows. The raw contrast rises with length in the rare-spike state (21% at 12 windows, 48% at 24, 77% at 36, 93% at 48, for a 50% reduction) and stays weak in the bursty state. The live protocol also does not match the calibration: the episode baseline contains the post-reset spike. Section 14.7 separates what the simulation supports from what waits for real data.

- Today's `stats.judge` says "improved" 13 to 22% of the time when nothing changed, against a nominal 2.5% (one-sided). A moving-block bootstrap is no better (15 to 17%). The recorded "do nothing drifted +19.5%" is one 8024 us spike inside the 12 baseline windows.
- The interval method stands: an A/A-calibrated ABBA contrast with washout of the first window of every segment, using a distribution-free rank rule. Calibrated per state, it holds its false-positive rate for the request-level percentile (1.6 to 3.1% at a 2.5% target, section 6.2).
- New and important: with 12-window experiments (4 to 5 windows per arm), no statistic can tell a 10 or 30% change from chance stall bursts in the two stall-prone states we simulate (power 2 to 24%, section 6.3). The quiet healthy state is fine (100%). The cause is the recorded noise itself, not the statistic. Detecting a uniform 10% change needs about 19 windows per arm (median of window p99s) to 59 (request-level p99) in the rare-spike state. In the bursty state the median needs about 59, and the request-level p99 reaches only 11% even at 179 windows, with 57% for a 30% change (section 6.4).
- The expectation that the request-level percentile catches a halved stall rate and the median misses it holds only in the bursty state, and only with long experiments: 38% at 59 windows per arm and 79% at 179, against 0 to 2% for the median. In the rare-spike state the stalls touch about 0.2% of requests, so no p99 statistic sees them (12% at 179 windows). Section 6.4.
- At realistic fix sizes (40 and 50% latency reductions, section 6.6), the request-level p99 at 12 windows has 100% power in the healthy state and 7 to 21% in the two stall-prone states. Twelve windows are viable only where noise is quiet.
- Pooling calibration across states does not work: the three states are not exchangeable. False positives reach 5.7% in the rare-spike state and power in the bursty state falls to 1 to 4% (sections 6.2 and 6.3). Calibration has to be per state. The tier 0 default built on the baseline SD is also not safe in the rare-spike state: 6.6% false positives for the request-level p99.
- Consequences are in section 7: calibration per state needs about 40 minutes of idle recording per state at m = 39 (about 2 hours per testbed), more than the 65 minutes first proposed. Only the runner's verdicts need it. The decisions are in section 11.

## 2. What is wrong today

`stats.judge(control, treatment, direction, noise_floor_pct)` resamples single windows independently inside each arm (2,000 rounds, 95% percentile interval). It returns "improved" if the interval's lower end is above `noise_floor_pct`, and "worse" if the upper end is below minus that. The floor is the scenario file's `noise_floor_pct` (default 3.0). Nothing measured feeds it. `hyperion noise` computes a suggested floor from run-to-run variation, but nothing outside its own test reads it.

Four uses of it matter:

| Call site | Design | Windows | Consumers of the result |
| --- | --- | --- | --- |
| `runner._verdict` (interleaved experiment) | old, new, new, old with 3-window blocks | 12 (6 per arm) | `harness.commit` (needs "improved" and `fairness_ok`), tuners (rank by `effect_pct`), the agent's tool result, `state.py` |
| `runner._verdict` with `restart=True` | old then new, 6 windows each | 12 | the same |
| `harness._alternate`, then `_compare` (scoring kept changes) | new, old, old, new with 5-window blocks; restart knobs: new then old, 10 each | 20 | `grader` (`goal_effect_pct` comes from `effect_pct`), then `analysis` (geometric means, paired intervals) |
| `harness.score`, `end_state` | the 12 baseline windows against the 20 end windows | 32 | `grader` (`left_residue` is `end_state.outcome == "worse"`) |

Also: `runner._guard_verdict` calls `judge` on a handful of windows, duplicates the treatment list when it has fewer than two windows, and then overwrites the outcome with "worse". It is not an inference.

## 3. Washout

Rule: drop the first `w` windows of every segment, default `w = 1`. A segment is a run of consecutive windows in one arm. The first segment is dropped too, even though no switch precedes it, and this is deliberate. With ABBA, the arms have the same mean position in time, so a linear drift cancels exactly in the contrast. Dropping only the windows after a switch would keep window 0 and break that balance. Dropping the first window of every segment keeps it.

| Design | Windows (0-based) | Old arm keeps | New arm keeps | Mean position, old / new |
| --- | --- | --- | --- | --- |
| runner interleaved (3-window blocks) | 12: old 0-2, new 3-8, old 9-11 | 1, 2, 10, 11 | 4 to 8 | 6.0 / 6.0 |
| harness alternate (5-window blocks) | 20: new 0-4, old 5-14, new 15-19 | 6 to 14 | 1 to 4, 16 to 19 | 10.0 / 10.0 |
| restart, runner | 12: old 0-5, new 6-11 | 1 to 5 | 7 to 11 | 3.0 / 9.0, not balanced |
| restart, harness | 20: new 0-9, old 10-19 | 11 to 19 | 1 to 9 | not balanced |

`windows_per_arm` becomes the smaller of the two kept counts: 4, 8, 5 and 9.

The before/after designs cannot cancel drift. The calibration below measures how large the drift term is for these shapes instead.

## 4. How the simulation is built, and what is measured

Measured: one recorded episode (D2 do_nothing, session 3, 32 windows, t1 p99). Everything else is assumed.

| statistic | all baseline windows | without the 8024 us spike |
|---|---|---|
| mean | +19.5% | -4.7% |
| median | +0.4% | +0.0% |

| statistic | experiments | SD of the contrast | largest absolute contrast |
|---|---|---|---|
| mean | 21 | 39.32% | 74.10% |
| median | 21 | 1.85% | 5.14% |

The second table cuts the same 32 windows into 21 overlapping 12-window experiments. The labels old and new are arbitrary because nothing changed. The mean-based contrast has an SD of 39%, and the median-based contrast has 1.85%. This is one episode at one load (2,500 requests/s) in one scenario state, so it shows the shape of the noise and not its size elsewhere.

Two noise models:

- Gaussian: AR(1) noise with a marginal SD of 10% of the baseline, lag-1 correlation 0.6 or 0.8, plus a linear drift of 0.1% per window (0.5% as a stress case). These values are assumed, not measured. The recorded episode cannot estimate a drift rate, because its spikes dominate any trend.
- Spiky: a flat AR(1) core with SD 1.2%, plus a spike in 12% of windows with a lognormal size (median 10%). Matched by eye to the recorded episode (28 of 32 windows within 4% of 1730 us, four spikes).

Each cell uses 4,000 simulated experiments. The false-positive rate (FP) is the share of "improved" with no true effect. Power is the share of "improved" at a true effect of 1, 2 or 3 times the window noise SD, which is 10, 20 or 30%. The false-positive target is 2.5%, because the interval is two-sided 95% and "improved" uses its lower end. The floor is 0 in these tables so they show the statistics alone. Section 7 shows the 3% floor.

Because T4 showed that a threshold built on an estimated noise level does not deliver its nominal rate, every option includes its own estimation step in the simulation. A/A calibration runs are drawn fresh for each simulated experiment.

Check that the simulated `today` row is the real function (300 series, floor 3%):

| implementation | improved rate with no effect |
|---|---|
| numpy, 1000 rounds | 7.3% |
| hyperion.stats.judge, 2000 rounds | 6.7% |

## 5. The options

Names in the tables:

| Name | What it is |
| --- | --- |
| today | `stats.judge` unchanged, no washout |
| calibrated-m | Option (a). ABBA contrast with washout. Interval is the contrast, centre-corrected by the mean of m A/A contrasts, plus or minus the t quantile (m - 1 df) times their SD times sqrt(1 + 1/m) |
| rank-m | Option (a), distribution-free. Improved only if the contrast exceeds the largest of m A/A contrasts. FP is exactly 1/(m + 1) when A/A and real experiments are exchangeable: 5% for m = 19, 2.5% for m = 39 |
| stretch-39 | rank-39 with the 39 A/A contrasts cut from one long no-change recording (39 pieces of the design's length) instead of 39 separate A/A runs |
| kapparank-39 | Pooled calibration. Rank rule on the ratio contrast / baseline spread, with the A/A ratios drawn from scenarios whose noise differs (SD 3% to 30%). Spread is the SD of the 12 baseline windows for the mean statistic, and the MAD times 1.4826 for the median |
| kappa-24 | The same pooling with a t interval on the ratios, 24 A/A runs |
| default | No hardware calibration. Half-width = t(11 df) x 1.5 x the baseline spread |
| block-bootstrap | Option (b). Moving-block bootstrap within each arm, blocks of 2 windows inside a segment, 500 rounds |
| paired-blocks | Option (c). Paired t test on block means, 1 df (two differences: block 1 against 2, block 3 against 4) |

### 5.1 Current design, runner interleaved, Gaussian noise, mean

| method | FP phi 0.6 drift 0.1 | FP phi 0.8 drift 0.1 | FP phi 0.8 drift 0.5 | power 1 sigma | power 2 sigma | power 3 sigma |
|---|---|---|---|---|---|---|
| today | 13.2% | 14.5% | 13.5% | 53.8% | 88.5% | 98.0% |
| calibrated-6 | 1.8% | 2.4% | 1.8% | 19.3% | 60.3% | 90.5% |
| calibrated-12 | 1.6% | 2.4% | 2.0% | 23.7% | 72.8% | 97.2% |
| calibrated-24 | 1.7% | 2.5% | 1.9% | 26.7% | 78.3% | 98.6% |
| rank-19 | 4.9% | 5.1% | 4.9% | 36.7% | 84.2% | 99.0% |
| rank-39 | 2.3% | 2.4% | 2.2% | 26.9% | 77.6% | 98.4% |
| stretch-39 | 3.0% | 2.4% | 5.3% | 34.2% | 85.3% | 99.5% |
| kapparank-39 | 2.1% | 2.3% | 2.8% | 33.1% | 60.0% | 75.7% |
| kappa-24 | 2.1% | 2.6% | 2.8% | 36.0% | 63.1% | 78.6% |
| default | 0.2% | 0.2% | 0.2% | 7.3% | 36.6% | 74.5% |
| block-bootstrap | 17.0% | 16.2% | 15.3% | 59.6% | 92.3% | 99.6% |
| paired-blocks | 2.8% | 3.0% | 2.9% | 11.5% | 22.1% | 33.3% |

Option (b) is worse than today (15 to 17%). With washout there are only two possible 2-window blocks in the old arm, so the bootstrap has almost nothing to resample. Option (c) controls false positives (2.8 to 3.0%) but has almost no power: 33% at a 30% effect, because 1 df needs a t of 12.7. Option (a) keeps false positives at about 2.5% or below and keeps power near today's (97 to 99% at 3 sigma for m of 12 or more). The cost is the A/A data.

The `default` row is the answer to "what does the code do before calibration exists". It is conservative (0.2% false positives) and still detects a 30% effect 74% of the time.

### 5.2 The median of window values (a window-level study, superseded for latency goals by decision 10)

| method | FP phi 0.6 drift 0.1 | FP phi 0.8 drift 0.1 | FP phi 0.8 drift 0.5 | power 1 sigma | power 2 sigma | power 3 sigma |
|---|---|---|---|---|---|---|
| calibrated-12, median | 1.6% | 2.5% | 2.1% | 21.4% | 67.0% | 95.4% |
| rank-19, median | 5.0% | 5.5% | 4.7% | 33.2% | 80.2% | 98.3% |
| rank-39, median | 2.2% | 2.5% | 2.2% | 24.5% | 72.5% | 97.0% |
| stretch-39, median | 2.8% | 2.5% | 4.9% | 30.1% | 81.4% | 98.8% |
| kapparank-39, median | 2.3% | 2.5% | 2.1% | 25.9% | 50.7% | 66.5% |
| kappa-24, median | 2.5% | 2.8% | 2.9% | 30.7% | 56.0% | 71.7% |
| default, median | 0.8% | 1.5% | 1.2% | 12.2% | 41.3% | 71.6% |
| kappa-24, median (SD scale) | 2.2% | 2.4% | 3.0% | 34.3% | 60.1% | 76.2% |
| default, median (SD scale) | 0.3% | 0.4% | 0.5% | 8.3% | 36.7% | 73.7% |

Taking the median of window values costs little under Gaussian noise (95.4% against 97.2% at 3 sigma for calibrated-12). Under spiky noise it matters a great deal:

| method | FP | 5% | 10% | 30% |
|---|---|---|---|---|
| today (mean) | 9.5% | 65.4% | 76.1% | 89.2% |
| calibrated-12, mean | 4.8% | 8.5% | 22.1% | 72.4% |
| calibrated-12, median | 4.8% | 72.5% | 92.2% | 99.7% |
| rank-19, mean | 5.5% | 12.0% | 26.4% | 72.9% |
| rank-19, median | 5.5% | 66.3% | 85.3% | 99.0% |
| rank-39, mean | 2.8% | 4.3% | 9.0% | 55.3% |
| rank-39, median | 2.8% | 44.8% | 72.2% | 97.6% |
| stretch-39, median | 1.5% | 51.4% | 77.6% | 98.6% |
| kapparank-39, median (MAD scale) | 2.5% | 36.8% | 66.6% | 94.7% |
| kappa-24, mean (SD scale) | 3.6% | 7.9% | 16.6% | 44.6% |
| kappa-24, median (MAD scale) | 4.2% | 58.8% | 87.2% | 99.2% |
| default, mean (SD scale) | 7.4% | 25.1% | 40.5% | 68.2% |
| default, median (MAD scale) | 3.6% | 65.8% | 97.9% | 100.0% |
| default, median (SD scale) | 1.4% | 26.3% | 44.9% | 71.0% |

Under spiky noise, option (a) with the mean has 22% power at a 10% effect, and with the median 92%. The t-based rows also let through 4.8% against a 2.5% target, because spikes are not normal. The rank rows hold their nominal rate under both noise models (2.2 to 2.8% at m = 39). `today` has 9.5% false positives and 76% power at a 10% effect.

### 5.3 Harness alternate scoring (20 windows)

| method | FP phi 0.6 drift 0.1 | FP phi 0.8 drift 0.1 | FP phi 0.8 drift 0.5 | power 1 sigma | power 2 sigma | power 3 sigma |
|---|---|---|---|---|---|---|
| today | 15.1% | 18.0% | 16.2% | 59.1% | 87.9% | 97.1% |
| calibrated-6 | 1.9% | 1.9% | 1.9% | 16.9% | 54.2% | 87.8% |
| calibrated-12 | 2.0% | 1.8% | 1.8% | 21.8% | 69.5% | 96.4% |
| calibrated-24 | 1.8% | 2.0% | 1.7% | 23.4% | 75.6% | 98.2% |
| rank-19 | 5.0% | 4.9% | 5.1% | 36.7% | 84.8% | 99.2% |
| rank-39 | 2.6% | 2.8% | 2.4% | 27.7% | 78.5% | 98.6% |
| stretch-39 | 3.0% | 2.9% | 6.9% | 39.6% | 88.5% | 99.6% |
| kapparank-39 | 2.7% | 2.4% | 2.5% | 32.1% | 60.9% | 75.1% |
| kappa-24 | 2.5% | 2.2% | 2.7% | 32.7% | 62.4% | 76.4% |
| default | 0.1% | 0.3% | 0.4% | 6.9% | 36.6% | 73.8% |
| paired-blocks | 2.5% | 2.6% | 2.4% | 11.8% | 21.6% | 31.9% |

### 5.4 Restart path (old 6 then new 6), Gaussian noise

| method | FP phi 0.8 drift 0.1 | FP phi 0.8 drift 0.5 | power 1 sigma | power 2 sigma | power 3 sigma |
|---|---|---|---|---|---|
| today | 21.6% | 16.7% | 54.6% | 81.3% | 95.1% |
| calibrated-12 | 1.7% | 1.8% | 14.3% | 47.4% | 83.2% |
| calibrated-24 | 1.8% | 1.9% | 15.2% | 53.3% | 88.3% |
| rank-19 | 4.9% | 4.9% | 26.7% | 66.7% | 93.5% |
| rank-39 | 2.5% | 2.4% | 18.9% | 57.3% | 90.1% |
| kappa-24 | 2.3% | 1.3% | 24.0% | 51.3% | 67.3% |
| default | 1.5% | 0.4% | 9.9% | 36.1% | 70.1% |

The before/after shape does not cancel drift, but the A/A contrasts carry it, so the calibrated rows hold their rate with drift at 0.5% per window. Today's judge is at 17 to 22%.

### 5.5 Where the ratio comes from

| phi | SD(contrast) / sigma | SD(contrast / baseline SD) | 95th pct of abs(contrast / baseline SD) |
|---|---|---|---|
| 0.0 | 0.68 | 0.76 | 1.50 |
| 0.3 | 0.80 | 0.93 | 1.89 |
| 0.6 | 0.83 | 1.10 | 2.20 |
| 0.8 | 0.69 | 1.17 | 2.36 |
| 0.9 | 0.52 | 1.16 | 2.37 |

The contrast SD is 0.5 to 0.8 of the window SD and the ratio to the baseline SD is 0.8 to 1.2, so a pooled ratio is stable across Gaussian noise levels. It is not stable across stall regimes (section 6.2). That is the basis of kapparank. Its cost is that the scale comes from only 12 baseline windows: power at 3 sigma is 66.5% (median) against 98.8% for a per-state stretch.

## 6. The request-level percentile (decision 10)

### 6.1 The model, and how it matches the recorded episode

Each window holds 12,500 requests (2,500 requests/s for 5 s). A window's latency histogram is a multinomial draw over the same 1% buckets the load generator emits, so the simulated statistic is the one the code will compute, bucket midpoints included. Base service times are lognormal (log SD 0.35). A stall episode in a window slows a fraction f of that window's requests by a factor k. For the rare-spike state (D2) a window has an episode with probability 0.12, f has median 1.5% and k median 8. The bursty state (D4) has episodes in 30% of windows, f median 8%, k median 5. The healthy state (N1) has none. The stall parameters were set by eye. The core SD was not tuned: it follows from 12,500 requests and the lognormal shape.

| quantity | model | recorded |
|---|---|---|
| median window p99 (us) | 1733 | 1731 |
| SD of the core windows | 1.22% | 1.13% |
| windows above 1.05 x core | 11.4% | 12.5% (4 of 32) |
| windows above 1.9 x core | 6.8% | 6.2% (2 of 32) |
| windows above 4 x core | 3.5% | 3.1% (1 of 32) |

The three states stand in for scenario classes: N1 is quiet, D2 has rare spikes, D4 stands for compaction, KSM and writeback bursts (D4, D5, D10). They are assumptions, not measurements of D4. The recording in Session 4 measures D4.

### 6.2 False positives with no change

Rank rule, m = 39 A/A experiments, nominal 2.5%. Each cell is 40 repetitions of 60 experiments.

Calibrated per state (39 no-change experiments from the state being tested):

| statistic | N1 (healthy) | D2 (rare spikes) | D4 (bursty stalls) |
|---|---|---|---|
| req-p99 | 1.6% | 2.1% | 2.1% |
| median-p99 | 2.1% | 1.6% | 2.2% |
| mean-p99 | 2.7% | 2.4% | 2.7% |
| req-p999 | 1.8% | 3.1% | 2.6% |
| median-p999 | 2.2% | 1.9% | 2.4% |
| mean-p999 | 2.1% | 2.7% | 2.7% |

Calibrated per state on the ratio contrast / baseline SD (what the code does, section 7):

| statistic | N1 (healthy) | D2 (rare spikes) | D4 (bursty stalls) |
|---|---|---|---|
| req-p99 | 3.5% | 2.6% | 3.2% |
| median-p99 | 3.0% | 1.8% | 3.2% |
| mean-p99 | 2.9% | 2.8% | 3.1% |
| req-p999 | 2.3% | 2.9% | 2.8% |
| median-p999 | 2.3% | 2.5% | 3.5% |
| mean-p999 | 2.8% | 2.9% | 2.7% |

Calibrated on the ratio contrast / baseline SD, with 13 experiments from each state pooled (what a single calibration for all scenarios would do):

| statistic | N1 (healthy) | D2 (rare spikes) | D4 (bursty stalls) |
|---|---|---|---|
| req-p99 | 1.8% | 5.7% | 1.8% |
| median-p99 | 4.1% | 3.0% | 1.7% |
| mean-p99 | 0.9% | 5.5% | 0.9% |
| req-p999 | 1.0% | 5.2% | 0.8% |
| median-p999 | 3.2% | 2.2% | 1.0% |
| mean-p999 | 1.3% | 4.5% | 0.6% |

Per state, every statistic is near 2.5%. Pooled, the rare-spike state reaches 5.7% for the request-level p99, because its contrasts are large when a spike lands in an arm while the baseline was quiet, and the healthy state's ratios cannot cover that. The ratio is not exchangeable across states. This is the exchangeability risk named in section 6 of revision 1, now measured.

Tier 0 default (contrast minus 2.2 x 1.5 x the SD of the 12 baseline window p99s, as a percent of their mean):

| statistic | N1 (healthy) | D2 (rare spikes) | D4 (bursty stalls) |
|---|---|---|---|
| req-p99 | 0.0% | 6.6% | 1.0% |
| median-p99 | 0.1% | 1.8% | 0.4% |
| mean-p99 | 0.0% | 9.7% | 0.9% |
| req-p999 | 0.0% | 6.5% | 0.8% |
| median-p999 | 0.0% | 1.5% | 0.4% |
| mean-p999 | 0.0% | 6.5% | 0.7% |

The default was derived under Gaussian noise and is not safe here: 6.6% in the rare-spike state for the request-level p99 (9.7% for the mean of window p99s). With a quiet baseline the SD is about 1.2%, so the threshold is about 4%, while one spike window moves a 4-window arm by tens of percent.

### 6.3 Power at 12 windows

Improved rate with a true change, 12-window runner experiments. Calibrated per state on the raw contrast (an upper bound on what the ratio rule can do):

| statistic | N1 uniform 10% | N1 uniform 30% | D2 uniform 10% | D2 uniform 30% | D2 half the stalls | D4 uniform 10% | D4 uniform 30% | D4 half the stalls |
|---|---|---|---|---|---|---|---|---|
| req-p99 | 100.0% | 100.0% | 2.5% | 9.3% | 2.2% | 3.8% | 7.0% | 5.5% |
| median-p99 | 100.0% | 100.0% | 12.5% | 24.1% | 2.0% | 3.3% | 8.1% | 2.5% |
| mean-p99 | 100.0% | 100.0% | 2.6% | 6.3% | 1.9% | 3.8% | 9.2% | 5.4% |
| req-p999 | 99.4% | 100.0% | 3.0% | 5.8% | 2.8% | 4.2% | 6.2% | 6.2% |
| median-p999 | 98.8% | 100.0% | 2.8% | 6.2% | 1.8% | 3.5% | 8.3% | 2.8% |
| mean-p999 | 99.7% | 100.0% | 3.4% | 7.0% | 2.1% | 3.9% | 8.9% | 5.4% |

Per state on the ratio (what the code does):

| statistic | N1 uniform 10% | N1 uniform 30% | D2 uniform 10% | D2 uniform 30% | D2 half the stalls | D4 uniform 10% | D4 uniform 30% | D4 half the stalls |
|---|---|---|---|---|---|---|---|---|
| req-p99 | 100.0% | 100.0% | 8.9% | 17.5% | 3.0% | 4.2% | 5.1% | 4.7% |
| median-p99 | 100.0% | 100.0% | 17.9% | 28.9% | 1.9% | 4.4% | 7.8% | 3.0% |
| mean-p99 | 100.0% | 100.0% | 4.0% | 8.3% | 2.8% | 4.2% | 6.2% | 4.1% |
| req-p999 | 97.0% | 100.0% | 3.2% | 4.1% | 3.1% | 3.6% | 4.3% | 4.6% |
| median-p999 | 95.5% | 100.0% | 12.4% | 15.8% | 2.2% | 4.0% | 7.0% | 2.6% |
| mean-p999 | 98.2% | 100.0% | 3.8% | 5.0% | 2.8% | 4.0% | 6.0% | 4.1% |

Pooled ratio calibration:

| statistic | N1 uniform 10% | N1 uniform 30% | D2 uniform 10% | D2 uniform 30% | D2 half the stalls | D4 uniform 10% | D4 uniform 30% | D4 half the stalls |
|---|---|---|---|---|---|---|---|---|
| req-p99 | 71.6% | 90.5% | 17.7% | 29.2% | 6.3% | 2.2% | 2.9% | 2.1% |
| median-p99 | 79.7% | 90.8% | 23.5% | 34.6% | 2.5% | 2.1% | 3.6% | 1.6% |
| mean-p99 | 37.6% | 60.1% | 10.5% | 16.4% | 5.5% | 1.3% | 1.4% | 0.8% |
| req-p999 | 24.2% | 40.0% | 7.5% | 8.7% | 5.8% | 1.4% | 1.5% | 1.5% |
| median-p999 | 79.7% | 83.2% | 17.2% | 19.3% | 2.8% | 1.9% | 2.8% | 1.1% |
| mean-p999 | 23.6% | 42.9% | 7.0% | 9.3% | 5.2% | 0.9% | 1.1% | 0.6% |

Tier 0 default:

| statistic | N1 uniform 10% | N1 uniform 30% | D2 uniform 10% | D2 uniform 30% | D2 half the stalls | D4 uniform 10% | D4 uniform 30% | D4 half the stalls |
|---|---|---|---|---|---|---|---|---|
| req-p99 | 100.0% | 100.0% | 22.9% | 33.0% | 6.5% | 1.2% | 1.2% | 1.0% |
| median-p99 | 100.0% | 100.0% | 25.9% | 34.7% | 1.7% | 1.5% | 1.6% | 0.6% |
| mean-p99 | 100.0% | 100.0% | 21.3% | 28.5% | 10.1% | 1.1% | 1.1% | 0.7% |
| req-p999 | 57.0% | 100.0% | 11.2% | 15.0% | 7.6% | 1.0% | 0.9% | 0.8% |
| median-p999 | 58.7% | 100.0% | 12.3% | 21.2% | 1.5% | 1.0% | 1.4% | 0.5% |
| mean-p999 | 57.8% | 100.0% | 11.2% | 15.2% | 7.5% | 0.9% | 0.9% | 0.6% |

In the healthy state every statistic detects a 10% change (100%, calibrated per state). In the two stall-prone states nothing detects 10 or 30% (2 to 24%), and nothing detects halved stalls (2 to 6%). The median of window p99s is the best at uniform changes (12.5% and 24.1% in D2) and the request-level p99 is not. At 12 windows the choice of statistic is not what limits detection.

### 6.4 Longer experiments

Power with an oracle threshold (the true 97.5th percentile of the no-change contrasts, which no calibration can beat), as the arms get longer. "Needs" is the contrast that threshold requires.

| state | windows per new arm | true change | req-p99 | median-p99 | mean-p99 |
|---|---|---|---|---|---|
| D2 | 5 (12 total) | uniform 10% | 2% (needs 71%) | 2% (needs 42%) | 2% (needs 66%) |
| D2 | 5 (12 total) | uniform 30% | 5% (needs 71%) | 4% (needs 42%) | 8% (needs 66%) |
| D2 | 5 (12 total) | half the stalls | 2% (needs 71%) | 2% (needs 42%) | 3% (needs 66%) |
| D2 | 19 (40 total) | uniform 10% | 24% (needs 12%) | 100% (needs 1%) | 7% (needs 43%) |
| D2 | 19 (40 total) | uniform 30% | 98% (needs 12%) | 100% (needs 1%) | 21% (needs 43%) |
| D2 | 19 (40 total) | half the stalls | 4% (needs 12%) | 4% (needs 1%) | 4% (needs 43%) |
| D2 | 59 (120 total) | uniform 10% | 95% (needs 6%) | 100% (needs 1%) | 13% (needs 26%) |
| D2 | 59 (120 total) | uniform 30% | 100% (needs 6%) | 100% (needs 1%) | 57% (needs 26%) |
| D2 | 59 (120 total) | half the stalls | 6% (needs 6%) | 0% (needs 1%) | 12% (needs 26%) |
| D2 | 179 (360 total) | uniform 10% | 100% (needs 4%) | 100% (needs 0%) | 12% (needs 19%) |
| D2 | 179 (360 total) | uniform 30% | 100% (needs 4%) | 100% (needs 0%) | 92% (needs 19%) |
| D2 | 179 (360 total) | half the stalls | 12% (needs 4%) | 1% (needs 0%) | 16% (needs 19%) |
| D4 | 5 (12 total) | uniform 10% | 4% (needs 79%) | 2% (needs 72%) | 2% (needs 69%) |
| D4 | 5 (12 total) | uniform 30% | 8% (needs 79%) | 7% (needs 72%) | 9% (needs 69%) |
| D4 | 5 (12 total) | half the stalls | 4% (needs 79%) | 2% (needs 72%) | 3% (needs 69%) |
| D4 | 19 (40 total) | uniform 10% | 4% (needs 66%) | 5% (needs 32%) | 4% (needs 45%) |
| D4 | 19 (40 total) | uniform 30% | 11% (needs 66%) | 6% (needs 32%) | 23% (needs 45%) |
| D4 | 19 (40 total) | half the stalls | 13% (needs 66%) | 2% (needs 32%) | 14% (needs 45%) |
| D4 | 59 (120 total) | uniform 10% | 4% (needs 47%) | 100% (needs 1%) | 11% (needs 28%) |
| D4 | 59 (120 total) | uniform 30% | 17% (needs 47%) | 100% (needs 1%) | 56% (needs 28%) |
| D4 | 59 (120 total) | half the stalls | 38% (needs 47%) | 1% (needs 1%) | 30% (needs 28%) |
| D4 | 179 (360 total) | uniform 10% | 11% (needs 27%) | 100% (needs 1%) | 25% (needs 16%) |
| D4 | 179 (360 total) | uniform 30% | 57% (needs 27%) | 100% (needs 1%) | 97% (needs 16%) |
| D4 | 179 (360 total) | half the stalls | 79% (needs 27%) | 0% (needs 1%) | 79% (needs 16%) |

What this shows:

- Uniform changes. The median of window p99s detects a 10% change from about 19 windows per arm in the rare-spike state (100%) and from about 59 in the bursty state. The request-level p99 needs about 59 (95%) in the rare-spike state and does not reach 80% for a 10% change in the bursty state even at 179 (11%). For a 30% change it needs 19 windows in the rare-spike state (98%) and reaches only 57% in the bursty state at 179.
- Halved stall frequency (case ii). The median never sees it (0 to 4%). The request-level p99 sees it in the bursty state: 13% at 19 windows, 38% at 59, 79% at 179. In the rare-spike state it does not (2 to 12%), because the stalls are about 0.2% of requests and p99 is the 99th percentile of 100% of them. A p999 goal would be more sensitive, but p999 is noisier (section 6.3).
- The mean of window p99s also sees halved stalls in the bursty state (79% at 179) but needs the largest thresholds and is the weakest on uniform changes.

That premise holds in the bursty state and not in the rare-spike one. Experiments of 12 windows are far too short either way. A 179-window arm is a 360-window experiment: 30 minutes, against the episode's 30-minute budget. That conflict is decided in section 11, item 2: the design length is a setting, and the choice is made from Session 4 data.

### 6.5 False commits per episode

With a 2.5% false-positive rate per experiment, a tuner that runs 6 no-change experiments commits at least one false change with probability 1 - 0.975^6 = 14.2%. For do-nothing scenarios that caps the "kept no change" rate of a busy tuner at about 86%, against the 80% target of criterion 3, with little room if the real false-positive rate is above nominal. This is a property of a tuner's strategy, not a flaw in the interval. It is why criterion 3 should be read together with how many experiments each tuner ran.

### 6.6 Power at realistic fix sizes

Qualified faults lose 100% or more, and qualification needs a fix to recover at least 75%, so real fixes cut latency by tens of percent, not 10%. Rank rule m = 39, calibrated per state, 12 windows, request-level p99, with latency reduced uniformly by 40 and 50%:

| statistic | state | no change (FP) | 40% reduction | 50% reduction |
|---|---|---|---|---|
| req-p99 | N1 (healthy) | 0.7% | 100.0% | 100.0% |
| req-p99 | D2 (rare spikes) | 1.9% | 11.0% | 15.6% |
| req-p99 | D4 (bursty stalls) | 3.0% | 11.2% | 14.8% |
| req-p99 on the ratio | N1 (healthy) | 2.7% | 100.0% | 100.0% |
| req-p99 on the ratio | D2 (rare spikes) | 3.0% | 18.8% | 21.3% |
| req-p99 on the ratio | D4 (bursty stalls) | 3.6% | 7.0% | 7.9% |
| median-p99 | N1 (healthy) | 1.7% | 100.0% | 100.0% |
| median-p99 | D2 (rare spikes) | 2.2% | 48.2% | 63.0% |
| median-p99 | D4 (bursty stalls) | 2.4% | 12.5% | 16.7% |

In the healthy state 12 windows are enough (100%). In the stall-prone states the request-level p99 detects 40 and 50% reductions 11 to 16% of the time on the raw contrast and 7 to 21% on the ratio the code uses. The median of window p99s does better in the rare-spike state (63% on the raw contrast at 50%) and no better in the bursty one. So 12 windows are not viable for stall-prone scenarios, and the design length has to be a setting (section 11, item 2).

## 7. The recommendation, and where each threshold comes from

Option (a) with these parts. Items 1 and 2 follow decision 10.

1. Statistic. Latency percentile goals (p50_us, p99_us, p999_us): the percentile over all requests in the arm's kept windows, from merged histograms, using the midpoint rule in `hyperion.latency_hist`. Averaged metrics (rps, ops/s, MB/s, Gbps, cpu_pct): the mean of the kept windows. If any kept window lacks a histogram, the mean of window values is used for both arms, and `statistic="window_mean"` is recorded. Statistics are never mixed in one comparison.
2. Washout: the first window of every segment, as in section 3.
3. The spread that scales tier 0 and tier 1, pinned. It is the SD of the 12 baseline windows' own window values of the goal metric (for a latency goal, the 12 `p99_us` values), as a percent of their mean. It is the SD, not the MAD or any outlier-resistant spread, so a spike in the baseline makes the rule more cautious. The 12 windows are the episode's setup baseline (`harness.setup`, `baseline_windows`). Every idle piece is built like a live experiment: its own 12 preceding windows are its baseline, and its T design windows follow them. Pieces are cut from one stretch with a stride of T, so a piece's baseline overlaps the previous piece's design windows. A stretch for m pieces is m x T + 12 windows.
4. Tier 1, per state. Interval `effect - r_max x spread` to `effect - r_min x spread`, with r the contrast / spread ratios of the pieces from the same state, the shape and the statistic. With m = 39, each side is 1/40 = 2.5%. Pooling states is not allowed (section 6.2). The ratio makes scenarios with different noise levels in one state comparable, and it costs power against the raw contrast (section 6.3). The simulated false-positive rate of this rule is 1.8 to 3.6% (section 6.2). Revision 4 (section 14.2) finds that this scale caps the power in stall-prone states, and the choice of scale is made by the rule in section 14.6.
5. Only the runner's experiments need a calibration. The harness alternate scoring and the end-of-episode comparison feed `goal_effect_pct`, and `grader` and `analysis` read their `effect_pct` and `fairness_ok`, not their outcome or interval. They are reported with `calibration="default"`.
6. Tier 0, the default before a calibration exists. The baseline-SD rule is not safe in stall-prone states (6.6% false positives). Decided in section 11, item 5: development sessions only, always marked.

### 7.1 Calibration states and recording length

States: N1 (quiet), D2 (rare spikes) and D4 (bursty), replacing D1. D4 is a dev scenario. All three are idle recordings with nothing changed.

At m = 39 and the runner shape (T = 12), a state's stretch is 39 x 12 + 12 = 480 windows, 40 minutes. Three states take 2 hours per testbed, plus the resets. At m = 19 (5% per side) it is 240 windows, 20 minutes a state, 1 hour per testbed. This is more than the 65 minutes first proposed, for two reasons: each piece now carries its own 12-window baseline, and calibration is per state. The same stretch also gives restart-shape pieces (6 and 6 windows, T = 12). The harness shape (T = 20) is not calibrated (item 5).

Recording: Session 4 records with `hyperion record-calibration` (Madhav's PR #13; it is being renamed from `calibrate`, and `hyperion calibrate` here is the builder). It writes a `RecordingBackend` .jsonl (lines with op `window`, `read` and `write`) and a summary .json next to it. The builder reads that format, using only the summary's idle range so the same-value A/A pieces stay out of the calibration, and plain `metrics.jsonl`. `--skip-windows` (default 20) drops windows numbered that or below in each recording, because Session 4 found a latency spike at windows 17 to 18 after every reset in 6 of 7 recordings. It works by window number, so a recorder that already skipped them loses nothing more, every reset in a plain file is handled, and no piece spans a gap.

Timing: Session 4 (Madhav, Nov 30 to Dec 1) for his testbed; Session 5 (Najam, Dec 3 to 4) for the other. The histogram change (PR #11) must be built on the testbed first: `setup_host.sh` rebuilds `hyperion-loadgen`, and it must be rerun after the bundle copy, before recording. Until then the recordings have no histograms, and a calibration for the request-level statistic cannot be built from them.

### 7.2 Which state a scenario belongs to (pre-registered rule)

Never by fault type, because the fault type is ground truth the tuner is not given, and the commit statistic must match the scoring statistic. By a rule computed from the scenario's own qualification windows:

- Stall index S: over the scenario's faulted qualification runs (one goal-metric window series per run, the first window of each run dropped), the share of windows above 1.9 times that run's median.
- healthy if S < 2%; rare_spike if 2% <= S < 15%; bursty if S >= 15%.

The thresholds come from the model's three states, whose indices are well apart:

| state | mean | 5th percentile | median | 95th percentile |
|---|---|---|---|---|
| N1 (healthy) | 0.0% | 0.0% | 0.0% | 0.0% |
| D2 (rare spikes) | 6.7% | 3.5% | 6.9% | 9.7% |
| D4 (bursty stalls) | 25.2% | 19.4% | 25.0% | 31.2% |

The thresholds are registered now and frozen before any held-out scenario's qualification windows are examined. They may change only on the evidence of dev scenarios and the D4 recording in Session 4, and any change is recorded in `docs/decisions.md` entry 11 with its date before a held-out scenario is classified. `hyperion calibrate --assign SCENARIO=FILE[,FILE]` computes the index from one metrics file per faulted run and stores the state and the index in the calibration file. The T4 qualification output records run means only, not windows, so it does not yet feed this; saving each run's windows in `qualify` is a follow-up on PR #9 (together with the request-level statistic for qualification).

### 7.3 How the first recordings test exchangeability

1. For each state, compute the ratio of every piece. Report each state's ratios against the other states' maximum. The simulation says to expect failure across states (section 6.2); the recording shows how large the gap is for the real states.
2. In Session 4, run 6 real A/A experiments per state: the experiment runner with old and new set to the same value (a no-op write, as the alternation does), about 20 minutes in all. Compare their contrasts with the idle pieces of the same state, using a rank-sum test on the absolute contrasts and a check that no real A/A contrast exceeds the idle maximum. With 6 against 39 the test is weak, so it can reveal a large switching effect and nothing finer.
3. Proposed pass rule, for approval: calibrate per state; use a state's calibration only if its real A/A contrasts are not above its idle maximum and the rank-sum p-value is above 0.1. If it fails, the state's calibration uses the larger of the idle and real maxima.
4. Stationarity: plot the stretch, and check that a linear trend explains any drift. The earlier simulation showed that a drift of 0.5% per window across the recording breaks the stretch method (5 to 7%).

## 8. The Verdict fields after the change

| Field | Meaning now | Meaning after |
| --- | --- | --- |
| `outcome` | improved if the 95% interval's lower end is above `noise_floor_pct`, worse if the upper end is below minus it | the same rule, with the new interval |
| `effect_pct` | relative change of the arm means, positive is better | the same sign convention, for the statistic of decision 10: the request-level percentile for latency percentile goals, the mean of kept windows for averaged metrics |
| `ci_low_pct`, `ci_high_pct` | percentile bootstrap interval, too narrow | tier 1: `effect - r_max x spread` and `effect - r_min x spread`, a prediction interval from A/A ratios. Tier 0: the contrast plus or minus the default half-width |
| `windows_per_arm` | the smaller of the two arm sizes (6) | the smaller kept size after washout (4, 8, 5, 9, see section 3) |
| `fairness_ok`, `harmed_tenants` | unchanged | unchanged (still computed on window means of the other tenants, see section 10) |
| `design` | interleaved, before_after, guard_stopped, no_changes | unchanged |
| `residue_pct`, `settled` | unchanged | unchanged |

New fields, approved, optional with defaults. `calibration: Literal["testbed", "default"] = "default"` lets `analysis` report how many verdicts used the default rule. `statistic: Literal["request_percentile", "window_mean"] = "window_mean"` records which statistic produced the verdict (decision 10 asks for the `window_mean` mark when histograms are missing). Both defaults keep old JSON readable.

## 9. The call sites and the restart path

1. Runner, interleaved. Keep `INTERLEAVED` and 3-window blocks. The runner must keep window order. Today `samples["old"]` and `samples["new"]` lose the segment structure, because the two old blocks are joined into one list. Step 2 records `(arm, segment, window)` and passes that to the judge. The calibration key is the design shape (`runner_abba`, 3-window blocks) and the state (section 7.2).
2. Guard-stopped. No inference. `_guard_verdict` sets `outcome = "worse"` from the guard's own rule, `effect_pct` from the windows seen, and both interval ends equal to the effect. The `treatment * 2` duplication goes. `design = "guard_stopped"` already says the interval is not an inference.
3. Restart-only before/after in the runner (6 and 6 windows). Same method, calibration key `before_after_6_6` per state, cut from the same stretch as the interleaved pieces. It cannot cancel drift, so the verdict is only as good as the A/A pieces of that shape. If no calibration exists, tier 0 applies. Its half-width has no drift allowance. It was simulated at 0.1 and 0.5% per window with Gaussian noise (false positives 1.5% and 0.4%, window-mean statistic), and the request-level model was not simulated for this shape. The harness restart scoring (10 and 10) is not calibrated (section 7, item 5).
4. Harness alternate scoring of kept changes. Same statistic and washout, reported with `calibration="default"`. This path produces `goal_effect_pct`, the headline number in `analysis`, so the choice of statistic changes reported effects for every tuner by the same rule. Its outcome and interval are not read by `grader` or `analysis`.
5. End of episode (`end_state`, the 12 baseline windows against the 20 end windows). For a tuner that runs experiments, the gap between the two sets is the whole episode, and a step or drift can enter during it. For `do_nothing` there is no gap, so its contrasts are not a null for the other tuners, and idle recordings do not have that gap either. A valid null would need idle runs as long as an episode, at least 19 per testbed, which is about 10 hours. So this verdict cannot be calibrated cheaply. Decided and built: `end_state` keeps reporting `effect_pct` but sets `outcome = "no_change"` and is not an inference. `grader.left_residue` then stops reading `end_state.outcome`. Residue evidence already exists per experiment: `settled` and `residue_pct` (the grader already counts `unsettled_experiments`). Set `left_residue` from the last experiment's `settled == False`. This changed `grader.py`.

## 10. Per testbed (ties to T7)

The calibration is one more per-testbed artifact next to the noise floor and the stock profile. Shape, keyed by the testbed ID (`extra.testbed_id` in `testbed.yaml`, with the placeholder `madhav-1` until T7 adds a real field): a JSON file on the testbed (for example `/etc/hyperion/calibration.json`) and a copy in the results, holding for each design shape the statistic, the washout, the piece length, the three state names, and the list of ratios with their source piece. Verdict code loads it by testbed ID. A file whose shape or washout does not match the code is ignored, with tier 0 used instead and a warning. No threshold is shared between testbeds.

Fairness. `runner._fairness` and `harness.score` still compare window means of other tenants without washout. That is the same defect in a different place, and the outliers affect it the same way. I leave it out of this task and list it for the T10 review.

## 11. Decisions (Najam, 2026-11-29)

Recorded in `docs/decisions.md` entry 11.

1. Decision 10 stands for all latency goals. The statistic follows the goal metric in the scenario file, never the fault type: choosing by fault type would use ground truth, and the commit statistic must match the scoring statistic. Known trade-off, from section 6.4: for uniform shifts the median of window p99s is far more efficient (it detects a 10% change from about 19 windows per arm in the rare-spike state, where the request-level p99 needs about 59), and it is blind to stalls.
2. Experiment length: keep 12 windows for now, but as a setting, not a constant. The design length is `--block-windows` (default 3), which fixes the segment lengths, and the calibration is keyed by it (`interleaved_b3`, `interleaved_b5`, and so on), so a longer design needs its own recording. The decision is made from Session 4 data before Gate 2 (Dec 6).
3. Per-state calibration with three states: healthy (N1), rare-spike (D2), bursty (D4). Each scenario is assigned by the pre-registered stall-index rule of section 7.2, never by fault type.
4. m = 39 per state: 480 windows (40 minutes) per state, about 2 hours of recording per testbed.
5. Tier 0 for dev sessions only, always marked `calibration="default"`. `hyperion bench --final`, or any held-out scenario, refuses to start without a calibration file for the testbed with at least 39 ratios for each scenario's state.
6. The `Verdict.statistic` and `Verdict.calibration` fields (optional, with defaults), `collect_results.sh` copying `metrics.jsonl` (proposed to Madhav in the PR body, his file is not edited), and the Session 4 prerequisites (rebuild the load generator, 6 same-value A/A experiments per state). D4 is recorded early in Session 4.

Still open, for Session 4 data: the experiment length for stall-prone scenarios (section 6.4), and the stall-index thresholds (section 7.2).

## 12. What was built

- `src/hyperion/verdictstats.py` (new, called by `stats.py`): segments and washout, the statistic by goal metric (request-level percentile from merged histograms for p50/p99/p999 goals, the window mean otherwise and as the marked fallback, never mixed in one comparison), tier 0 and the rank-rule tier 1, the calibration file (load, save, shape, washout and statistic checks, a placeholder-safe testbed ID), pieces built like live experiments (12 preceding baseline windows, stride T), the stall index and state assignment, and `final_problems`.
- `stats.py`: `judge_segments` calls it. The old `judge` stays as a documented legacy function so a test can show it fails the false-positive requirement.
- `runner.py` and `harness.py` keep window order and segments. The runner takes the calibration, the scenario ID and the setup baseline. The guard stop is no longer an inference (outcome from the guard, interval equal to the effect). The end-of-episode comparison reports an effect and is never judged. The harness alternate scoring uses the new statistic with `calibration="default"`.
- `grader.py`: `left_residue` is the last experiment's `settled == False`.
- `cli.py`: `hyperion calibrate` builds the file from metrics recordings; `--calibration` on `run` and `bench`; `bench --final` refusal. The testbed ID is `extra.testbed_id` in `testbed.yaml`, with the placeholder `madhav-1` and a warning until T7 adds a real field.
- `models.py`: `Verdict.statistic` and `Verdict.calibration`.
- `tests/test_verdict_stats.py`: 27 tests, about 10 s. The legacy judge says improved 12 to 14% of the time with no effect (the test requires more than 8%), the default rule 0.1 to 0.3%, and the calibrated rule at most 5%. Per-state request-level false positives are 0.8%, 3.7% and 1.7% (healthy, rare-spike, bursty), and pooling the states gives 4.5% in the rare-spike state. The rest cover washout, the statistic rules, the calibration file, the refusal, `hyperion calibrate`, state assignment, the guard and end-state changes, and `left_residue`.

Not built, by design: calibration of the harness alternate scoring, a calibration for stall-prone experiment lengths beyond 12 windows, and saving windows in `qualify`.

## 13. Limits of this evidence

- One recorded no-change episode at one load and in one scenario state (D2 faulted). The Gaussian parameters are assumed.
- The request-level model is matched to that episode (core level, core SD, spike frequencies). Its stall parameters were set by eye. The bursty state (D4) is an assumption, not a measurement.
- Stalls are independent between windows in the simulation. Real stalls may cluster, which would make short experiments worse.
- The length table uses an oracle threshold, so it is an upper bound on power.
- The rank rule assumes the A/A pieces and real experiments are exchangeable. It cannot be checked until the recordings exist.
- Nothing here has run on hardware. A real change can also alter the noise in the new arm. The rule controls false positives under no change, and says nothing about power in that case.

## 14. Revision 4: the design study

This section is the study the supervisor asked for on Nov 29, after the Session 4 finding of a latency spike at windows 17 to 18 after every reset. It uses two scripts. `scripts/verdict_grid_sim.py` runs the simulation grid (167 seconds on 16 cores, `uv run python scripts/verdict_grid_sim.py`); its full output is `docs/verdict-grid-results.md`. `scripts/verdict_validate.py` checks the rule on real recordings (section 14.5). Every simulated number carries a Monte Carlo standard error: the SD across 60 repetitions (each with its own random calibration, 30 tests per cell and repetition) over the square root of 60, so the calibration's randomness is in it. The model is the request-level model of section 6.1 (12,500 requests per window, 1% buckets), with the fix types, effects, block lengths, spreads, calibration sizes and strides listed below.

### 14.1 What the real data says once the first 20 windows after a reset are excluded

| recording | windows 1-20 | windows >20 | largest p99 in windows 17-20 / median of windows 6-16 | windows >20: median and CV |
|---|---|---|---|---|
| session3 D2-bayes_opt-20261128-042840 | 14 | 42 | 5.29x at window 17 | 4472 us, CV 46% |
| session3 D2-do_nothing-20261128-042517 | 14 | 18 | 4.64x at window 17 | 1731 us, CV 21% |
| session4 D2-bayes_opt-20261129-032343 | 14 | 70 | 6.22x at window 17 | 4715 us, CV 75% |
| session4 D2-do_nothing-20261129-030300 | 14 | 18 | 8.74x at window 18 | 6482 us, CV 25% |
| session4 D2-expert_profile-20261129-031127 | 14 | 38 | 4.77x at window 18 | 7015 us, CV 42% |
| session4 D2-random_search-20261129-031631 | 14 | 61 | 2.67x at window 19 | 5720 us, CV 41% |
| session4 D2-reset_to_stock-20261129-030623 | 14 | 38 | 3.22x at window 18 | 734 us, CV 45% |
| session4 evidence/d1 | 12 | 0 | 41.18x at window 17 | n/a |
| session4 evidence/d11 | 12 | 0 | 1.00x at window 17 | n/a |
| session4 evidence/d2 | 12 | 0 | 1.68x at window 17 | n/a |
| session4 evidence/d7 | 12 | 0 | 1.00x at window 17 | n/a |
| session4 evidence/d9 | 12 | 0 | 1.17x at window 17 | n/a |
| session4 evidence/n1 | 12 | 0 | 1.02x at window 17 | n/a |

Only the `do_nothing` rows are no-change recordings. The other episodes applied knob changes after window 20, so their "windows > 20" column is not a noise measurement.

- The spike is real and general. The largest p99 in windows 17 to 20 is 2.7 to 8.7 times the median of windows 6 to 16 in all seven episodes, and 41 times in the D1 evidence, 1.7 in D2, 1.2 in D9. D7 and D11 show none (1.00) and N1 almost none (1.02). The 8,024 us spike that the stall model was matched to, at window 17 of the session 3 D2 recording, is this spike (4.64 times).
- After the exclusion, only one flat no-change series is left: session 3 D2 `do_nothing`, windows 21 to 38, 18 windows. The evidence files end at window 17 or 18, so healthy, bursty and the other D scenarios have no usable window.
- Session 4's D2 `do_nothing` is not flat after window 20: median 6,482 us with a CV of 25%, against a flat 1,731 us in session 3. That is a different regime. It is not fitted here. It may be the testbed defect that PR #12 tests, or something else; Session 4b will show which.

| windows used | counts | best fit | log-likelihood | stall frequency within 1.92 log-lik of best | grid points within |
|---|---|---|---|---|---|
| all 32 windows | 28/2/1/1 | p=0.15, f median=0.015, k median=8.0 | -16.25 | 0.06 to 0.25 | 99 |
| windows > 20 only (18) | 15/2/1/0 | p=0.15, f median=0.04, k median=3.0 | -10.27 | 0.06 to 0.25 | 92 |

The likelihood is flat. With 32 windows or with 18, every stall frequency from 0.06 to 0.25 is within 1.92 log-likelihood units of the best fit (about 95%). Excluding the first 20 windows moves the best fit from (stall frequency 0.15, median fraction 1.5%, median slowdown 8) to (0.15, 4%, 3): fewer large slowdowns, more moderate ones. The one window the exclusion removes is the 4.6 times one. So the data cannot say how much of the stall frequency was the post-reset spike. They say the largest spike was. Both versions are in the grid: "rare-spike" is the model matched to all 32 windows, and "rare-spike refit" is the fit to windows above 20. Healthy and bursty stay assumptions.

### 14.2 What the grid shows

Setup in brief. States: healthy, rare-spike, rare-spike refit, bursty. Fix types, each hitting a true reduction X of the state's long-run p99: the stalls removed (the new arm is healthy, with a base shift to reach X), a uniform shift with stalls kept, and a partial fix (half the stalls plus a shift). X is 20, 30, 40, 50 and 60%. Block length b is 3, 6, 9 and 12 windows, so experiments of 12, 24, 36 and 48 windows. The rank rule uses m = 19 or 39 pieces, cut from one no-change stretch with stride T = 4b, T/2 or T/3, each piece with its own 12 preceding windows as the baseline. The spread that scales the contrast is SD, MAD times 1.4826, the median absolute successive difference, or none (the raw contrast).

False positives with no change. The target is 100/(m + 1)%.

| state | m | b=3 | b=6 | b=9 | b=12 |
|---|---|---|---|---|---|
| healthy | 19 | 3.7 ±0.6 | 4.6 ±0.8 | 5.3 ±0.8 | 4.1 ±0.6 |
| healthy | 39 | 2.4 ±0.5 | 2.3 ±0.5 | 2.4 ±0.5 | 1.8 ±0.4 |
| rare-spike | 19 | 4.9 ±1.0 | 3.7 ±0.6 | 4.7 ±0.8 | 5.0 ±1.1 |
| rare-spike | 39 | 1.6 ±0.3 | 2.3 ±0.4 | 1.9 ±0.4 | 2.3 ±0.4 |
| rare-spike refit | 19 | 4.4 ±0.7 | 6.4 ±0.9 | 3.7 ±0.6 | 4.3 ±0.8 |
| rare-spike refit | 39 | 1.4 ±0.4 | 3.4 ±0.5 | 1.9 ±0.4 | 1.7 ±0.4 |
| bursty | 19 | 4.8 ±0.7 | 5.4 ±0.8 | 5.4 ±0.9 | 3.9 ±0.6 |
| bursty | 39 | 2.8 ±0.5 | 2.9 ±0.6 | 2.6 ±0.4 | 2.1 ±0.4 |

No cell is more than two standard errors above its target. The rule holds its false-positive rate in every state, at every length, and for m of 19 and 39. Rare-spike at m = 39 sits below target (1.6 to 2.3%), which is conservative.

Power with the baseline-scaled ratio, which is what `verdictstats.py` implements. A uniform 50% reduction, m = 39:

| state | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|
| healthy | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| rare-spike | 18 ±2 | 28 ±2 | 34 ±2 | 34 ±2 |
| rare-spike refit | 13 ±2 | 19 ±1 | 17 ±1 | 16 ±1 |
| bursty | 7 ±1 | 9 ±1 | 10 ±1 | 11 ±2 |

Removing the stalls at a 50% reduction:

| state | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|
| rare-spike | 19 ±2 | 27 ±2 | 34 ±1 | 35 ±1 |
| rare-spike refit | 15 ±2 | 20 ±1 | 16 ±1 | 17 ±1 |
| bursty | 3 ±1 | 5 ±1 | 6 ±1 | 7 ±1 |

The healthy state is 100% at every length and every reduction from 20 to 60%. In the stall-prone states the ratio rule plateaus: the rare-spike state stays at 18 to 35%, the refit at 13 to 20%, and the bursty state at 3 to 11% at every length from 12 to 48 windows. Longer experiments do not help because the scale is the SD of the same 12 baseline windows however long the experiment is, and one spike window in those 12 decides it.

The raw contrast, ranked against the contrast of the no-change pieces with no scaling, does get better with length:

| state | fix type | reduction % | b=3 | b=6 | b=9 | b=12 |
|---|---|---|---|---|---|---|
| healthy | uniform | 30 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| healthy | uniform | 40 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| healthy | uniform | 50 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| healthy | uniform | 60 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| rare-spike | uniform | 30 | 11 ±3 | 33 ±5 | 66 ±6 | 84 ±4 |
| rare-spike | uniform | 40 | 14 ±4 | 42 ±6 | 71 ±6 | 92 ±3 |
| rare-spike | uniform | 50 | 21 ±4 | 48 ±6 | 77 ±5 | 93 ±3 |
| rare-spike | uniform | 60 | 29 ±5 | 57 ±6 | 86 ±4 | 97 ±2 |
| rare-spike | stalls_removed | 30 | 12 ±3 | 33 ±6 | 68 ±6 | 84 ±5 |
| rare-spike | stalls_removed | 40 | 14 ±4 | 44 ±6 | 71 ±6 | 93 ±3 |
| rare-spike | stalls_removed | 50 | 22 ±5 | 48 ±6 | 78 ±5 | 94 ±3 |
| rare-spike | stalls_removed | 60 | 31 ±6 | 59 ±6 | 86 ±4 | 97 ±2 |
| rare-spike refit | uniform | 30 | 9 ±2 | 13 ±2 | 13 ±3 | 18 ±3 |
| rare-spike refit | uniform | 40 | 13 ±3 | 22 ±4 | 25 ±4 | 37 ±4 |
| rare-spike refit | uniform | 50 | 21 ±3 | 38 ±5 | 44 ±5 | 64 ±4 |
| rare-spike refit | uniform | 60 | 33 ±5 | 55 ±5 | 73 ±4 | 87 ±3 |
| rare-spike refit | stalls_removed | 30 | 9 ±2 | 13 ±3 | 15 ±3 | 19 ±4 |
| rare-spike refit | stalls_removed | 40 | 12 ±3 | 26 ±4 | 27 ±4 | 39 ±5 |
| rare-spike refit | stalls_removed | 50 | 21 ±4 | 40 ±5 | 48 ±5 | 71 ±5 |
| rare-spike refit | stalls_removed | 60 | 36 ±5 | 58 ±6 | 79 ±4 | 90 ±3 |
| bursty | uniform | 30 | 6 ±1 | 10 ±1 | 9 ±1 | 8 ±1 |
| bursty | uniform | 40 | 9 ±1 | 13 ±1 | 14 ±1 | 13 ±1 |
| bursty | uniform | 50 | 12 ±1 | 19 ±1 | 22 ±2 | 19 ±2 |
| bursty | uniform | 60 | 19 ±1 | 27 ±2 | 36 ±2 | 32 ±2 |
| bursty | stalls_removed | 30 | 0 ±0 | 1 ±0 | 2 ±0 | 0 ±0 |
| bursty | stalls_removed | 40 | 1 ±0 | 2 ±0 | 3 ±1 | 2 ±1 |
| bursty | stalls_removed | 50 | 2 ±1 | 4 ±1 | 7 ±1 | 5 ±1 |
| bursty | stalls_removed | 60 | 4 ±1 | 12 ±2 | 17 ±2 | 17 ±2 |

For the rare-spike state at a 50% reduction the raw rule goes from 21% at 12 windows to 48% at 24, 77% at 36 and 93% at 48 (stalls removed: 22, 48, 78, 94). The refit variant is slower (21, 38, 44, 64 uniform; 21, 40, 48, 71 stalls removed). The bursty state barely moves: 12, 19, 22, 19% uniform and 2, 4, 7, 5% with the stalls removed, and reaches only 36% at a 60% reduction.

Which spread:

| state | fix type | length | SD | MAD x 1.4826 | median abs successive difference | none (raw contrast) |
|---|---|---|---|---|---|---|
| healthy | uniform | b=3 | 2.4 ±0.5 / 100 ±0 | 2.8 ±0.5 / 100 ±0 | 2.9 ±0.5 / 100 ±0 | 1.0 ±0.3 / 100 ±0 |
| healthy | uniform | b=6 | 2.3 ±0.5 / 100 ±0 | 1.8 ±0.4 / 100 ±0 | 2.3 ±0.5 / 100 ±0 | 0.5 ±0.2 / 100 ±0 |
| rare-spike | uniform | b=3 | 1.6 ±0.3 / 18 ±2 | 2.6 ±0.5 / 28 ±4 | 2.1 ±0.5 / 27 ±4 | 2.0 ±0.4 / 21 ±4 |
| rare-spike | uniform | b=6 | 2.3 ±0.4 / 28 ±2 | 1.8 ±0.5 / 39 ±5 | 2.2 ±0.6 / 44 ±5 | 1.9 ±0.5 / 48 ±6 |
| rare-spike | stalls_removed | b=3 | 1.6 ±0.3 / 19 ±2 | 2.6 ±0.5 / 29 ±4 | 2.1 ±0.5 / 28 ±4 | 2.0 ±0.4 / 22 ±5 |
| rare-spike | stalls_removed | b=6 | 2.3 ±0.4 / 27 ±2 | 1.8 ±0.5 / 40 ±5 | 2.2 ±0.6 / 45 ±5 | 1.9 ±0.5 / 48 ±6 |
| rare-spike | partial | b=3 | 1.6 ±0.3 / 20 ±2 | 2.6 ±0.5 / 28 ±4 | 2.1 ±0.5 / 28 ±4 | 2.0 ±0.4 / 21 ±5 |
| rare-spike | partial | b=6 | 2.3 ±0.4 / 27 ±2 | 1.8 ±0.5 / 40 ±5 | 2.2 ±0.6 / 45 ±5 | 1.9 ±0.5 / 48 ±6 |
| rare-spike refit | uniform | b=3 | 1.4 ±0.4 / 13 ±2 | 1.9 ±0.3 / 15 ±2 | 2.4 ±0.5 / 17 ±2 | 2.8 ±0.5 / 21 ±3 |
| rare-spike refit | uniform | b=6 | 3.4 ±0.5 / 19 ±1 | 3.4 ±0.5 / 29 ±4 | 3.5 ±0.6 / 30 ±3 | 3.0 ±0.5 / 38 ±5 |
| rare-spike refit | stalls_removed | b=3 | 1.4 ±0.4 / 15 ±2 | 1.9 ±0.3 / 18 ±3 | 2.4 ±0.5 / 19 ±3 | 2.8 ±0.5 / 21 ±4 |
| rare-spike refit | stalls_removed | b=6 | 3.4 ±0.5 / 20 ±1 | 3.4 ±0.5 / 33 ±4 | 3.5 ±0.6 / 32 ±4 | 3.0 ±0.5 / 40 ±5 |
| rare-spike refit | partial | b=3 | 1.4 ±0.4 / 13 ±1 | 1.9 ±0.3 / 16 ±2 | 2.4 ±0.5 / 18 ±3 | 2.8 ±0.5 / 22 ±4 |
| rare-spike refit | partial | b=6 | 3.4 ±0.5 / 19 ±1 | 3.4 ±0.5 / 32 ±4 | 3.5 ±0.6 / 30 ±4 | 3.0 ±0.5 / 38 ±5 |
| bursty | uniform | b=3 | 2.8 ±0.5 / 7 ±1 | 2.3 ±0.4 / 5 ±1 | 2.4 ±0.5 / 6 ±1 | 2.6 ±0.5 / 12 ±1 |
| bursty | uniform | b=6 | 2.9 ±0.6 / 9 ±1 | 2.9 ±0.7 / 7 ±1 | 3.6 ±0.7 / 10 ±1 | 3.4 ±0.6 / 19 ±1 |
| bursty | stalls_removed | b=3 | 2.8 ±0.5 / 3 ±1 | 2.3 ±0.4 / 3 ±1 | 2.4 ±0.5 / 4 ±1 | 2.6 ±0.5 / 2 ±1 |
| bursty | stalls_removed | b=6 | 2.9 ±0.6 / 5 ±1 | 2.9 ±0.7 / 5 ±1 | 3.6 ±0.7 / 6 ±1 | 3.4 ±0.6 / 4 ±1 |
| bursty | partial | b=3 | 2.8 ±0.5 / 4 ±1 | 2.3 ±0.4 / 5 ±1 | 2.4 ±0.5 / 4 ±1 | 2.6 ±0.5 / 5 ±1 |
| bursty | partial | b=6 | 2.9 ±0.6 / 6 ±1 | 2.9 ±0.7 / 6 ±1 | 3.6 ±0.7 / 6 ±1 | 3.4 ±0.6 / 10 ±1 |

MAD and the successive difference are better than SD in the rare-spike state at 24 windows (39 and 44% against 28%), because they ignore a single spike in the baseline. The raw contrast is as good or better at 24 windows (48%). Of the two spreads measured at all four lengths, SD and the raw contrast, only the raw contrast keeps improving with length; MAD and the successive difference were measured at 12 and 24 windows only. In the bursty state the raw contrast is the best of the four (19% at 24 windows, against 7 to 10%), and still weak.

Calibration size:

| state | fix type | length | m = 19 | m = 39 |
|---|---|---|---|---|
| healthy | uniform | b=3 | 100 ±0 | 100 ±0 |
| healthy | uniform | b=6 | 100 ±0 | 100 ±0 |
| healthy | uniform | b=12 | 100 ±0 | 100 ±0 |
| rare-spike | uniform | b=3 | 31 ±3 | 18 ±2 |
| rare-spike | uniform | b=6 | 35 ±2 | 28 ±2 |
| rare-spike | uniform | b=12 | 40 ±2 | 34 ±2 |
| rare-spike | stalls_removed | b=3 | 33 ±3 | 19 ±2 |
| rare-spike | stalls_removed | b=6 | 33 ±2 | 27 ±2 |
| rare-spike | stalls_removed | b=12 | 43 ±2 | 35 ±1 |
| rare-spike refit | uniform | b=3 | 24 ±3 | 13 ±2 |
| rare-spike refit | uniform | b=6 | 27 ±2 | 19 ±1 |
| rare-spike refit | uniform | b=12 | 28 ±3 | 16 ±1 |
| rare-spike refit | stalls_removed | b=3 | 28 ±3 | 15 ±2 |
| rare-spike refit | stalls_removed | b=6 | 29 ±3 | 20 ±1 |
| rare-spike refit | stalls_removed | b=12 | 28 ±3 | 17 ±1 |
| bursty | uniform | b=3 | 12 ±2 | 7 ±1 |
| bursty | uniform | b=6 | 15 ±2 | 9 ±1 |
| bursty | uniform | b=12 | 21 ±2 | 11 ±2 |
| bursty | stalls_removed | b=3 | 6 ±1 | 3 ±1 |
| bursty | stalls_removed | b=6 | 11 ±2 | 5 ±1 |
| bursty | stalls_removed | b=12 | 15 ±2 | 7 ±1 |

m = 19 gives about 1.2 to 2 times the power of m = 39, at 5% false positives per side instead of 2.5%. It is a choice between two false-positive rates, not a free gain.

Piece stride, which tests whether overlapping pieces leak false positives:

| state | m | stride (windows) | stretch windows | stretch minutes | false positives % | power % |
|---|---|---|---|---|---|---|
| healthy | 19 | 12 (T) | 240 | 20 | 5.2 ±0.6 | 100 ±0 |
| healthy | 19 | 6 (T/2) | 132 | 11 | 4.5 ±0.4 | 100 ±0 |
| healthy | 19 | 4 (T/3) | 96 | 8 | 4.5 ±0.5 | 100 ±0 |
| healthy | 39 | 12 (T) | 480 | 40 | 2.2 ±0.3 | 100 ±0 |
| healthy | 39 | 6 (T/2) | 252 | 21 | 2.0 ±0.3 | 100 ±0 |
| healthy | 39 | 4 (T/3) | 176 | 15 | 2.9 ±0.3 | 100 ±0 |
| rare-spike | 19 | 12 (T) | 240 | 20 | 4.9 ±0.6 | 31 ±2 |
| rare-spike | 19 | 6 (T/2) | 132 | 11 | 4.4 ±0.5 | 29 ±2 |
| rare-spike | 19 | 4 (T/3) | 96 | 8 | 5.1 ±0.5 | 33 ±2 |
| rare-spike | 39 | 12 (T) | 480 | 40 | 2.4 ±0.3 | 22 ±1 |
| rare-spike | 39 | 6 (T/2) | 252 | 21 | 2.3 ±0.3 | 19 ±1 |
| rare-spike | 39 | 4 (T/3) | 176 | 15 | 2.5 ±0.3 | 21 ±1 |
| bursty | 19 | 12 (T) | 240 | 20 | 4.8 ±0.4 | 14 ±1 |
| bursty | 19 | 6 (T/2) | 132 | 11 | 4.2 ±0.4 | 12 ±1 |
| bursty | 19 | 4 (T/3) | 96 | 8 | 5.2 ±0.5 | 13 ±1 |
| bursty | 39 | 12 (T) | 480 | 40 | 2.1 ±0.2 | 7 ±1 |
| bursty | 39 | 6 (T/2) | 252 | 21 | 2.4 ±0.3 | 7 ±1 |
| bursty | 39 | 4 (T/3) | 176 | 15 | 2.9 ±0.3 | 7 ±1 |

Overlap does not leak at stride T/2 (2.0 to 2.4% at m = 39) or at m = 19 (4.2 to 5.2% against 5.0%). At m = 39 with stride T/3 the rate is 2.5 to 2.9% against a target of 2.5%, and two states are 0.7 and 0.8 points above their stride-T values (2.9 against 2.2 and 2.1, about 1.8 standard errors of the difference), so a small excess is possible. Stride T/3 shortens the recording by 63% (176 windows instead of 480 at b = 3), so it is usable, with the false-positive rate checked on real data (section 14.5).

Sensitivity to the stall model (m = 39, SD spread):

| state | variant | length | false positives % | uniform | stalls removed | partial |
|---|---|---|---|---|---|---|
| rare-spike | as matched | b=3 | 2.1 ±0.6 | 23 ±2 | 25 ±3 | 25 ±3 |
| rare-spike | as matched | b=6 | 2.3 ±0.6 | 26 ±3 | 28 ±3 | 26 ±3 |
| rare-spike | half the stall frequency | b=3 | 3.8 ±0.8 | 43 ±4 | 43 ±4 | 44 ±4 |
| rare-spike | half the stall frequency | b=6 | 3.1 ±0.7 | 53 ±3 | 52 ±3 | 54 ±3 |
| rare-spike | double the stall frequency | b=3 | 1.7 ±0.4 | 11 ±1 | 10 ±1 | 11 ±1 |
| rare-spike | double the stall frequency | b=6 | 2.4 ±0.5 | 16 ±2 | 14 ±2 | 15 ±2 |
| rare-spike | half the stall size | b=3 | 1.9 ±0.5 | 59 ±3 | 57 ±3 | 58 ±3 |
| rare-spike | half the stall size | b=6 | 2.7 ±0.4 | 72 ±2 | 73 ±2 | 74 ±2 |
| rare-spike | double the stall size | b=3 | 2.1 ±0.5 | 7 ±1 | 8 ±2 | 9 ±2 |
| rare-spike | double the stall size | b=6 | 2.3 ±0.5 | 9 ±2 | 9 ±2 | 10 ±2 |
| rare-spike | clustered stalls (rho 0.7) | b=3 | 2.2 ±0.6 | 22 ±3 | 21 ±4 | 21 ±3 |
| rare-spike | clustered stalls (rho 0.7) | b=6 | 2.4 ±0.5 | 25 ±4 | 27 ±4 | 29 ±4 |
| bursty | as matched | b=3 | 2.3 ±0.5 | 6 ±1 | 3 ±1 | 5 ±1 |
| bursty | as matched | b=6 | 2.6 ±0.4 | 9 ±2 | 6 ±1 | 6 ±1 |
| bursty | half the stall frequency | b=3 | 2.8 ±0.6 | 6 ±1 | 6 ±1 | 6 ±1 |
| bursty | half the stall frequency | b=6 | 1.5 ±0.5 | 6 ±1 | 5 ±1 | 5 ±1 |
| bursty | double the stall frequency | b=3 | 2.5 ±0.8 | 10 ±1 | 5 ±1 | 18 ±2 |
| bursty | double the stall frequency | b=6 | 1.4 ±0.3 | 20 ±2 | 14 ±2 | 28 ±3 |
| bursty | half the stall size | b=3 | 1.6 ±0.4 | 10 ±2 | 10 ±2 | 8 ±1 |
| bursty | half the stall size | b=6 | 3.7 ±0.7 | 16 ±3 | 15 ±3 | 15 ±2 |
| bursty | double the stall size | b=3 | 2.0 ±0.5 | 4 ±1 | 1 ±0 | 6 ±1 |
| bursty | double the stall size | b=6 | 2.3 ±0.6 | 7 ±1 | 3 ±1 | 10 ±2 |
| bursty | clustered stalls (rho 0.7) | b=3 | 3.1 ±0.8 | 6 ±1 | 3 ±1 | 2 ±0 |
| bursty | clustered stalls (rho 0.7) | b=6 | 2.2 ±0.4 | 6 ±1 | 5 ±1 | 5 ±1 |

The false-positive rate holds in every variant (1.4 to 3.8%), including clustered stalls. The power does not: at a 50% reduction and 12 windows the rare-spike state runs from 7 to 59% across the variants, and the bursty state from 1 to 18%. Halving the stall size takes the rare-spike state to 57 to 74%, doubling it to 7 to 10%. So any claim about power in a stall-prone state depends on stall parameters that we cannot yet measure.

Harness alternate scoring (new old old new), the estimate of a true 50% reduction:

| state | fix type | 20 windows | 40 windows | 60 windows |
|---|---|---|---|---|
| healthy | uniform | 50.0 ±0.0, SD 0.4, within 10 points 100% | 49.9 ±0.0, SD 0.3, within 10 points 100% | 49.9 ±0.0, SD 0.3, within 10 points 100% |
| rare-spike | uniform | 47.8 ±1.3, SD 23.1, within 10 points 89% | 49.5 ±0.3, SD 6.0, within 10 points 97% | 49.8 ±0.3, SD 4.6, within 10 points 98% |
| rare-spike | stalls_removed | 51.4 ±0.4, SD 6.8, within 10 points 95% | 50.9 ±0.2, SD 3.5, within 10 points 98% | 50.5 ±0.1, SD 2.0, within 10 points 99% |
| rare-spike | partial | 49.0 ±1.2, SD 21.5, within 10 points 94% | 49.7 ±0.4, SD 6.9, within 10 points 98% | 49.7 ±0.1, SD 1.8, within 10 points 100% |
| bursty | uniform | 36.4 ±2.6, SD 45.7, within 10 points 21% | 38.6 ±2.1, SD 36.4, within 10 points 26% | 45.3 ±1.4, SD 24.7, within 10 points 34% |
| bursty | stalls_removed | 26.7 ±2.1, SD 37.1, within 10 points 27% | 34.2 ±1.6, SD 27.0, within 10 points 39% | 37.5 ±1.3, SD 22.4, within 10 points 49% |
| bursty | partial | 21.2 ±3.4, SD 58.5, within 10 points 17% | 30.6 ±2.8, SD 49.1, within 10 points 28% | 34.4 ±2.1, SD 37.0, within 10 points 31% |

At 20 windows, the default (`stable_windows` is 20), the estimate in the rare-spike state is within 10 points of the truth 89 to 95% of the time (the SD is 23 for a uniform shift), and at 40 windows 97 to 98%. In the bursty state it is within 10 points only 17 to 27% of the time at 20 windows and 31 to 49% at 60. The effect that goes into `analysis` for a stall-prone scenario is therefore noisy at the default length, and unreliable in the bursty state at any of the three lengths.

Costs:

| length | windows per experiment | m | stride | stretch windows | minutes per state | minutes for three states |
|---|---|---|---|---|---|---|
| b=3 | 12 | 39 | T | 480 | 40 | 120 |
| b=3 | 12 | 19 | T | 240 | 20 | 60 |
| b=3 | 12 | 39 | T/3 | 176 | 15 | 44 |
| b=6 | 24 | 39 | T | 948 | 79 | 237 |
| b=6 | 24 | 19 | T | 468 | 39 | 117 |
| b=6 | 24 | 39 | T/3 | 340 | 28 | 85 |
| b=9 | 36 | 39 | T | 1416 | 118 | 354 |
| b=9 | 36 | 19 | T | 696 | 58 | 174 |
| b=9 | 36 | 39 | T/3 | 504 | 42 | 126 |
| b=12 | 48 | 39 | T | 1884 | 157 | 471 |
| b=12 | 48 | 19 | T | 924 | 77 | 231 |
| b=12 | 48 | 39 | T/3 | 668 | 56 | 167 |

| length | windows | experiment minutes | with settling minutes | experiments that fit | experiments run (cap 6) |
|---|---|---|---|---|---|
| b=3 | 12 | 1.0 | 2.0 | 13 | 6 |
| b=6 | 24 | 2.0 | 3.0 | 9 | 6 |
| b=9 | 36 | 3.0 | 4.0 | 6 | 6 |
| b=12 | 48 | 4.0 | 5.0 | 5 | 5 |

A raw-contrast rule that reaches 77% in the rare-spike state at 36 windows needs a 118-minute stretch per state at stride T (42 at T/3), 354 minutes for three states (126 at T/3). The 48-window experiment fits 5 times in the 30-minute cap.

### 14.3 The supervisor's rough check

The hypothesis was that at 12 windows the rank-39 rule rarely confirms a fix that removes stalls, about 2% at 12 windows, 28% at 24 and 42% at 36, from hand-picked parameters, 2,500 requests per window and about 400 trials. This study agrees in direction and not in size. At 12,500 requests per window with stalls removed at a 50% reduction, the raw contrast gives 22, 48 and 78% (rare-spike matched), 21, 40 and 48% (rare-spike refit) and 2, 4 and 7% (bursty) at 12, 24 and 36 windows. The refit variant is close to the hand-picked numbers. The ratio rule is far below them and flat (19, 27, 34%). The size depends on the stall parameters and on the spread, as the sensitivity table shows.

### 14.4 The baseline timing gap, and Madhav's recording

Runner verdicts use the episode's baseline: `harness.setup` measures 12 windows straight after the reset and its 30-second warmup, so they are windows 7 to 18 after the reset, as the recordings show. The calibration pieces use the 12 windows immediately before each piece. Two things follow.

1. In a live episode the post-reset spike at windows 17 to 20 lands inside the baseline (or the first experiment), so the baseline spread and the guard's baseline means include it. Both the grid and the calibration assume windows 1 to 20 are excluded. The harness does not exclude them. The protocol therefore does not match the calibration until the harness drops the first 20 windows after the reset before it records the baseline. That is a code change outside this task (`harness.setup`, a `skip_windows` setting). It is the first thing to decide.
2. Even with the spike excluded, a baseline at the start of the episode and an experiment 10 or 20 minutes later are separated by a gap that the pieces do not have. Madhav's `record-calibration` (on `main`) tests this: it records 12 baseline windows, then A/A pieces early and late, around the idle stretch. `hyperion calibrate` does not use those baseline windows or the A/A pieces. It reads only the summary's idle range and builds every piece with its own 12 preceding windows. `scripts/verdict_validate.py` uses the recorded baseline: it scores each real A/A piece, early and late, with the recorded start baseline (as a live experiment is) and with its preceding windows (as the calibration pieces are), and compares both with the idle maximum. A late piece scored with the start baseline is the gap test.

The raw contrast needs no baseline spread, so it removes both problems. That is a point for it that the grid does not capture.

### 14.5 Real-data validation (part C)

`scripts/verdict_validate.py` takes a `record-calibration` recording (the `.jsonl` with its summary `.json`) or a plain `metrics.jsonl`, plus faulted and fixed runs (one file per run, or a qualify output whose runs carry their windows, a format the T4 follow-up must write). It drops windows numbered `--skip-windows` (20) or below and reports:

- the post-reset spike per input;
- the calibration pieces, and the empirical false-positive rate from rotated folds (each fold of contiguous pieces tested against the maximum of the others, leaving out the neighbours that share windows with it), plus first half against second half and the reverse, which shows drift;
- the real A/A pieces with both baselines, which is the timing-gap test;
- the empirical power of pseudo experiments whose old arm is cut from real faulted windows and whose new arm is cut from real fixed windows, and the faulted-against-faulted rate, which should be about 1/(m + 1). Pseudo experiments reuse windows, so the distinct windows are printed next to every rate.

On the Session 4 recordings it can do only the first part, as expected: they predate `record-calibration` and `latency_hist`, and the idle stretches are 18 windows (do_nothing after window 20) or none (the evidence files end at window 17 or 18). It printed the spike line for the D2 do_nothing recordings (8.74 times in session 4, 4.64 in session 3), the D2 reset-to-stock episode (3.22) and the D1 evidence (41.18), and "too few windows for calibration pieces" for each. It needs Session 4b's recordings. Its calculation was tested end-to-end on a recording written through `RecordingBackend` in Madhav's format from the request model, with a start baseline, early and late A/A pieces, a 372-window idle stretch, and faulted and fixed runs. In the healthy state it gave 3.3% rotated false positives (target 4.3%), 0 of 4 real A/A pieces improved with either baseline, 100% pseudo-experiment power, and 3.5% faulted against faulted (target 3.2%). `tests/test_verdict_validate.py` runs it.

### 14.6 Pre-registered rule for the experiment length (part D)

Registered on Nov 29, 2026, in the commit that adds this section, before any Session 4b data exists. The rule fixes how the experiment length per state is chosen, so the choice cannot depend on which answer is wanted.

For each state with a Session 4b recording, take the candidates in this order: block length b = 3, 6, 9, 12, and for each b the baseline-scaled ratio first, then the raw contrast. A candidate qualifies if all hold when scored by `scripts/verdict_validate.py` on that state's recordings at that b, with m = 39 pieces (stride T/3 allowed when the recorded stretch is too short for stride T, and m smaller if fewer pieces exist, which makes the false-positive requirement below stricter in practice):

1. Empirical false positives from the rotated folds are at most 3%, and the faulted-against-faulted pseudo experiments are at most 3%, and at most 1 of the real A/A pieces (early and late together, scored with the start baseline) is improved.
2. Empirical power on pseudo experiments built from the state's real faulted and fixed windows is at least 80%, where the real fix reduces the p99 by at least 40% (the D2 fix size: the session 3 qualification measured 2,030 us faulted and 1,075 us fixed, a 47% reduction).
3. The experiment fits the episode: at least 3 experiments of 4b windows plus up to 12 settle windows fit in the 30-minute cap (b = 12 fits 5).

The state's length is the first candidate that qualifies. If none does for b up to 12, the state is judged unjudgeable by a single experiment. Its scenarios still report an effect and an interval, and never an "improved" verdict from tier 1; the benchmark reports them in a separate row, and criteria 2 and 4 are computed with and without them. The healthy state stays at b = 3 with the baseline-scaled ratio unless it fails condition 1. The rule is changed only by an entry in `docs/decisions.md` with its date.

### 14.7 Recommendation (part E)

What the simulation supports.

- The rank rule keeps its false-positive rate everywhere: 1.4 to 3.4% at m = 39 and 3.7 to 6.4% at m = 19, never more than two standard errors above target, across states, lengths, spreads, stalls clustered or not, and stalls half or double the size. Keep it.
- The healthy state stays at 12 windows. Power is 100% from a 20% reduction at every length.
- In the stall-prone states the baseline-scaled ratio plateaus at 3 to 35% at any length up to 48 windows. Lengthening alone will not rescue it. The raw contrast does improve with length in the rare-spike state (77% at 36 windows, 93% at 48, for a 50% reduction), and MAD or the successive difference as the spread improves the ratio rule (39 to 44% at 24 windows), but none confirms bursty-state fixes (at most 36% for a 60% reduction at any length up to 48 windows).
- m = 19 raises the power 1.2 to 2 times at 5% false positives. Stride T/3 cuts recording by 63% for up to about 0.8 points of extra false positives at m = 39 (none at m = 19). The harness alternate scoring needs 40 windows to be reliable in the rare-spike state and is unreliable in the bursty one.

What waits for real data.

- The stall parameters of D2 and D4. Only 18 usable windows exist, and the likelihood is flat over stall frequencies of 0.06 to 0.25. The power at stall-prone states (1 to 59% across the sensitivity variants at 12 windows) depends entirely on them.
- Whether session 4's noisy D2 regime (6 ms median, 25% CV) is the testbed defect or the real state.
- Whether scenarios in one state share a noise scale. That decides raw contrast against ratio: the raw rule is valid only within a state of similar noise, and the ratio exists to cover the case where they differ.
- The baseline timing gap, and the real size of fixes in D2 and D4. The validation script measures both.

Recommendation, in order:

1. Make the harness skip the first 20 windows after a reset before it records the baseline (a setting, default 20). Without it the live protocol does not match the calibration, whatever else is chosen.
2. Keep tier 1 as it is for the healthy state, and choose the scale (ratio or raw contrast) and the length for stall-prone states by the rule in 14.6 from the Session 4b data, with the scale stored in the calibration file. Do not lengthen stall-prone experiments before then.
3. Keep state assignment by the stall index, never by fault type.
4. Record Session 4b with the stride T/3 stretch (176 windows, about 15 minutes per state at b = 3) as well as the long one, so that the stride and the m can be checked on real data.

### 14.8 Exploratory: a longer baseline for the baseline-scaled ratio

Labelled as decided after Session 4b data existed. Session 4b started on `main` at `6855d9c` before this analysis was asked for, and its recordings and qualification runs were not opened while doing it: the numbers below are simulation only, from `uv run python scripts/verdict_grid_sim.py --only baseline` (83 seconds), at the same Monte Carlo standard as the grid (60 repetitions, 30 tests per cell and repetition, a standard error after every number). It does not change the candidate order of section 14.6, which stays as committed at `b999686`.

The question: section 14.2 found that the ratio's power plateaus because its scale is the SD of only 12 baseline windows, so a single spike in them decides it. Would a longer baseline, measured once per episode after the 20-window skip, remove the plateau? The ratio is compared with a 12, 24 and 36 window baseline, and with the raw contrast, in the rare-spike and bursty states, at b = 3, 6, 9 and 12 (m = 39, stride T). A calibration piece uses the baseline windows immediately before it, as `hyperion calibrate` does. A test experiment has one baseline, measured at the start of its episode.

A uniform 50% reduction:

| state | scale | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|---|
| rare-spike | ratio, 12-window baseline | 24 ±2 | 26 ±2 | 31 ±1 | 35 ±1 |
| rare-spike | ratio, 24-window baseline | 21 ±2 | 26 ±3 | 28 ±3 | 31 ±4 |
| rare-spike | ratio, 36-window baseline | 20 ±3 | 35 ±4 | 41 ±5 | 47 ±5 |
| rare-spike | raw contrast | 19 ±4 | 62 ±6 | 75 ±5 | 96 ±2 |
| bursty | ratio, 12-window baseline | 6 ±1 | 9 ±1 | 11 ±1 | 11 ±2 |
| bursty | ratio, 24-window baseline | 7 ±1 | 9 ±1 | 14 ±2 | 17 ±2 |
| bursty | ratio, 36-window baseline | 8 ±1 | 10 ±1 | 16 ±2 | 18 ±2 |
| bursty | raw contrast | 14 ±1 | 16 ±1 | 21 ±2 | 24 ±2 |

The stalls removed, 50% reduction:

| state | scale | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|---|
| rare-spike | ratio, 12-window baseline | 21 ±2 | 30 ±2 | 31 ±1 | 35 ±1 |
| rare-spike | ratio, 24-window baseline | 19 ±2 | 26 ±3 | 28 ±3 | 32 ±3 |
| rare-spike | ratio, 36-window baseline | 21 ±3 | 36 ±4 | 42 ±5 | 45 ±5 |
| rare-spike | raw contrast | 20 ±5 | 64 ±6 | 76 ±6 | 97 ±2 |
| bursty | ratio, 12-window baseline | 2 ±0 | 5 ±1 | 6 ±1 | 7 ±1 |
| bursty | ratio, 24-window baseline | 3 ±0 | 4 ±1 | 8 ±1 | 8 ±1 |
| bursty | ratio, 36-window baseline | 2 ±0 | 4 ±1 | 7 ±1 | 9 ±1 |
| bursty | raw contrast | 2 ±0 | 3 ±1 | 8 ±1 | 8 ±1 |

False positives with no change (the target is 2.5%):

| state | scale | b=3 | b=6 | b=9 | b=12 |
|---|---|---|---|---|---|
| rare-spike | ratio, 12-window baseline | 3.1 ±0.5 | 2.8 ±0.5 | 2.7 ±0.5 | 2.2 ±0.4 |
| rare-spike | ratio, 24-window baseline | 2.7 ±0.5 | 2.3 ±0.4 | 2.6 ±0.4 | 1.7 ±0.3 |
| rare-spike | ratio, 36-window baseline | 2.4 ±0.6 | 2.8 ±0.5 | 2.1 ±0.5 | 1.8 ±0.5 |
| rare-spike | raw contrast | 2.8 ±0.5 | 2.6 ±0.4 | 1.9 ±0.3 | 2.3 ±0.4 |
| bursty | ratio, 12-window baseline | 1.9 ±0.4 | 2.7 ±0.5 | 2.8 ±0.5 | 2.6 ±0.5 |
| bursty | ratio, 24-window baseline | 2.4 ±0.5 | 1.8 ±0.5 | 2.2 ±0.4 | 2.1 ±0.4 |
| bursty | ratio, 36-window baseline | 2.6 ±0.5 | 2.0 ±0.4 | 2.2 ±0.4 | 2.6 ±0.4 |
| bursty | raw contrast | 2.5 ±0.4 | 2.3 ±0.4 | 2.5 ±0.4 | 2.7 ±0.6 |

Cost of the longer baseline:

| baseline | minutes | extra minutes against 12 windows | extra share of the 30-minute cap |
|---|---|---|---|
| 12 windows | 1 | 0 | 0.0% |
| 24 windows | 2 | 1 | 3.3% |
| 36 windows | 3 | 2 | 6.7% |

What it shows.

- The false-positive rate holds for every scale and length (1.7 to 3.1%), so the comparison is about power only.
- A 24-window baseline does not help in the rare-spike state: at a 50% uniform reduction it gives 21, 26, 28 and 31% at 12, 24, 36 and 48 windows, against 24, 26, 31 and 35% with 12 windows. In the bursty state it helps a little (7, 9, 14, 17% against 6, 9, 11, 11%).
- A 36-window baseline helps more, in the rare-spike state by 9 to 12 points at 24 windows and above (35, 41, 47% against 26, 31, 35%), and in the bursty state by up to 7 points (18% against 11% at 48 windows). It costs 2 minutes of each episode (6.7% of the 30-minute cap).
- The raw contrast is still far ahead in the rare-spike state from 24 windows on (62, 75, 96% against 26 to 47% for any baseline length). In the bursty state it is ahead for the uniform shift (24% against 11 to 18% at 48 windows) and level with the ratio when the stalls are removed (about 8% for every scale).
- At 12 windows (b = 3) the four scales are within 5 points of each other in the rare-spike state (19 to 24%) and within 8 in the bursty state (6 to 14%), so no baseline length or scale rescues 12-window experiments in these states.
- The gain from 36 windows in the rare-spike state is about 2 standard errors of the difference (for example 35 against 26% at 24 windows, standard errors 4 and 2), so it is real in this model but not large. The 24-window baseline shows neither a gain nor a loss beyond about one standard error of the difference, which this model does not explain.

Reading. A longer baseline narrows the gap between the ratio and the raw contrast and does not close it. If the ratio is kept for its comparability across scenarios (section 14.7), a 36-window baseline is the version worth testing on Session 4b data, not 24. This is a lead for the real data and not a recommendation: the stall parameters are assumptions, and the exploratory analysis was decided after the data it would be judged against existed.
