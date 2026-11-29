# Honest verdict intervals: design note (T5), revision 3

Status: approved by Najam on Nov 29 and implemented in this PR (decisions in section 11 and `docs/decisions.md` entry 11). Every table below is pasted from the output of `scripts/verdict_stats_sim.py` (fixed seed, about 2.5 minutes, `uv run python scripts/verdict_stats_sim.py`; `--only requests,length` runs the new parts). Two runs give identical output apart from the elapsed-time line.

Revision 2 applied Najam's decision 10 (`docs/decisions.md`): for latency percentile goals the arm statistic is the percentile over all requests in the kept windows, from merged per-window histograms (PR #11). Throughput and other averaged metrics use the mean of the kept windows. Without histograms the mean of window values is used and the verdict is marked `statistic="window_mean"`. The median proposed in revision 1 is dropped for latency goals. Sections 5.1 to 5.5 are the evidence about the interval method. Sections 6 and 7 cover the request-level statistic. Revision 3 adds the power at realistic fix sizes (section 6.6), the state-assignment rule with its thresholds (section 7.2), the decisions, and what was built.

## 1. Summary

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
4. Tier 1, per state. Interval `effect - r_max x spread` to `effect - r_min x spread`, with r the contrast / spread ratios of the pieces from the same state, the shape and the statistic. With m = 39, each side is 1/40 = 2.5%. Pooling states is not allowed (section 6.2). The ratio makes scenarios with different noise levels in one state comparable, and it costs power against the raw contrast (section 6.3). The simulated false-positive rate of this rule is 1.8 to 3.6% (section 6.2).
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

The thresholds are registered now and changed only before any held-out scenario is classified, from the D4 recording in Session 4. `hyperion calibrate --assign SCENARIO=FILE[,FILE]` computes the index from one metrics file per faulted run and stores the state and the index in the calibration file. The T4 qualification output records run means only, not windows, so it does not yet feed this; saving each run's windows in `qualify` is a follow-up on PR #9 (together with the request-level statistic for qualification).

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
