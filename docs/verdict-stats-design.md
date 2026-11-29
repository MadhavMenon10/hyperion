# Honest verdict intervals: design note (T5, step 1)

Status: design only. No code in `src/` changes until this note is approved. Every table below is pasted from the output of `scripts/verdict_stats_sim.py` (fixed seed, about 15 s, `uv run python scripts/verdict_stats_sim.py`). Two runs give identical output apart from the elapsed-time line.

## 1. Summary

- Today's `stats.judge` says "improved" 13 to 22% of the time when nothing changed, against a nominal 2.5% (one-sided). The window bootstrap treats correlated windows as independent. A moving-block bootstrap on this design is no better (15 to 17%).
- The one recorded no-change episode shows a second problem. The "do nothing drifted +19.5%" figure in the session 3 log is one 8024 us spike inside the 12 baseline windows. Medians of the same windows give +0.4%. Window noise on the real testbed is a flat core with rare large spikes, not slow Gaussian drift, and a mean is the wrong summary of it.
- Recommendation: the A/A-calibrated ABBA contrast (option a), with three choices. Drop the first window of every segment, so the design stays balanced for linear drift. Summarise each arm by its median. Take the interval from a distribution-free rank rule over no-change recordings made on the same testbed, with a conservative default until those recordings exist.
- The calibration needs one idle recording per testbed (about 65 minutes of no-change windows, split over three scenario states). Session 4 (Madhav, Nov 30 to Dec 1) can record it for his testbed. Session 5 (Najam, Dec 3 to 4) can record it for the other. No new code is needed to record it.
- Decisions for Najam are in section 10. The main one is the median.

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

### 5.2 The median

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

The median costs little under Gaussian noise (95.4% against 97.2% at 3 sigma for calibrated-12). Under spiky noise it matters a great deal:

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

The contrast SD is 0.5 to 0.8 of the window SD and the ratio to the baseline SD is 0.8 to 1.2, so a pooled ratio is stable across noise levels. That is the basis of kapparank. Its cost is that the scale comes from only 12 baseline windows: power at 3 sigma is 66.5% (median) against 98.8% for a per-state stretch.

## 6. The recommendation, and where each threshold comes from

Recommend option (a), median statistic, washout 1 per segment, in two tiers.

Tier 0, default. No calibration file exists for the testbed. The interval is the contrast plus or minus 2.2 x 1.5 x the SD of the 12 baseline windows, as a percent of the old-arm median. The SD, not the MAD, is deliberate: spikes widen it, so the default errs toward "no change". Simulated: false positives 0.3 to 0.5% (Gaussian) and 1.4% (spiky), power 74% at a 30% effect (Gaussian) and 45% at 10% and 71% at 30% (spiky). The verdict is marked as uncalibrated.

Tier 1, calibrated. The threshold comes from no-change windows recorded on the same testbed. Cut the recording into pieces of the design's length, compute each piece's contrast and its baseline spread, and keep the m ratios. A new verdict's interval is `effect - r_max x spread` to `effect - r_min x spread`. With m = 39, FP is 1/40 = 2.5% on each side. Simulated (kapparank-39, median): false positives 2.1 to 2.5% (Gaussian), 2.5% (spiky); power 66.5% at a 30% effect (Gaussian), 37% at 5%, 67% at 10% and 95% at 30% (spiky).

Why not per-scenario calibration: a stretch recorded in the scenario's own state gives the best power (stretch-39: 98.8% at 3 sigma) but needs a 65-minute recording per scenario state, which is about 23 hours of instance time per testbed for 21 scenarios. The pooled rule is the compromise. If the idle recordings show the three states differ clearly, calibrate per state.

Option (a) with t quantiles (calibrated-m) needs fewer runs but is wrong under spikes (4.8% false positives), so it is not recommended.

### 6.1 The floor

`noise_floor_pct` stays a field and keeps its value (default 3.0) but changes meaning: the smallest effect worth keeping, not a stand-in for noise. A verdict is still "improved" only if the interval's lower end is above it. `hyperion noise`'s suggested floor is not used. Effect of the floor, for today and for calibrated-12:

| setting | today FP | today power | calibrated-12 FP | calibrated-12 power |
|---|---|---|---|---|
| sigma 10%, floor 0% | 15.9% | 97.9% | 2.4% | 97.4% |
| sigma 10%, floor 3% | 6.5% | 94.3% | 0.8% | 93.9% |
| sigma 3%, floor 0% | 15.8% | 98.0% | 2.6% | 97.3% |
| sigma 3%, floor 3% | 0.3% | 67.6% | 0.1% | 72.8% |

At sigma 3% today's judge is held down by the floor (0.3%) but loses power (67.6%). At sigma 10%, where the floor is small against the noise, it leaves 6.5% false positives. The floor is protection only where noise is small against it.

### 6.2 What the recording needs

- Three states, about 22 minutes each, with nothing changed: healthy (N1), D2 and D1 (both dev scenarios). Total about 65 minutes and about 780 windows. That yields 39 pieces of 20 windows (harness alternate) and 65 pieces of 12 (runner and restart).
- Madhav's Session 4 (Nov 30 to Dec 1) for his testbed. Najam's Session 5 (Dec 3 to 4) for the other. The recording is the collector's `metrics.jsonl` copied after each idle stretch. `collect_results.sh` does not copy it today, so either Madhav copies it by hand or the script adds it (his file, so I would propose, not edit).
- Check on the first pieces: no trend beyond a linear drift, and the three states' ratios are not clearly different. A real A/A on hardware (write the same value, as the alternation does) should also be run for a few pieces, to confirm that switching adds no transient beyond the first window.
- The stretch method fails if the series is not stationary. In the simulation, a drift of 0.5% per window carried across the whole recording (234 to 390% of the baseline) takes the false-positive rate to 5 to 7%. At 0.1% per window it stays at 2.4 to 3.0%.

Until the recording exists for a testbed, tier 0 applies. Session 5 on Najam's testbed (Dec 3 to 4) therefore runs on tier 0. Final runs (Dec 7 to 10) can run on tier 1 for both testbeds.

## 7. The Verdict fields after the change

| Field | Meaning now | Meaning after |
| --- | --- | --- |
| `outcome` | improved if the 95% interval's lower end is above `noise_floor_pct`, worse if the upper end is below minus it | the same rule, with the new interval |
| `effect_pct` | relative change of the arm means, positive is better | the same, for the medians of the kept windows (the mean if Najam keeps the mean) |
| `ci_low_pct`, `ci_high_pct` | percentile bootstrap interval, too narrow | tier 1: `effect - r_max x spread` and `effect - r_min x spread`, a prediction interval from A/A ratios. Tier 0: the contrast plus or minus the default half-width |
| `windows_per_arm` | the smaller of the two arm sizes (6) | the smaller kept size after washout (4, 8, 5, 9, see section 3) |
| `fairness_ok`, `harmed_tenants` | unchanged | unchanged (still computed on window means of the other tenants, see section 9) |
| `design` | interleaved, before_after, guard_stopped, no_changes | unchanged |
| `residue_pct`, `settled` | unchanged | unchanged |

Proposed new field, needs approval because `models.py` is shared: `calibration: Literal["testbed", "default"] = "default"`. It lets `analysis` report how many verdicts used the conservative default. The default value keeps old JSON readable.

## 8. The three call sites and the restart path

1. Runner, interleaved. Keep `INTERLEAVED` and 3-window blocks. The runner must keep window order. Today `samples["old"]` and `samples["new"]` lose the segment structure, because the two old blocks are joined into one list. Step 2 records `(arm, segment, window)` and passes that to the judge. The calibration key is the design shape (`runner_abba`, 3-window blocks).
2. Guard-stopped. No inference. `_guard_verdict` sets `outcome = "worse"` from the guard's own rule, `effect_pct` from the windows seen, and both interval ends equal to the effect. The `treatment * 2` duplication goes. `design = "guard_stopped"` already says the interval is not an inference.
3. Restart-only before/after (runner and `_alternate`). Same method, calibration key `before_after_6_6` and `before_after_10_10`. These cannot cancel drift, so the A/A mean is subtracted (the centre correction) and the verdict is only as good as the A/A pieces of that shape. If no calibration exists, tier 0 applies. Its half-width has no drift allowance, and it was simulated with 0.1 and 0.5% per window (false positives 1.5% and 0.4%, mean statistic). The harness restart shape (10 and 10) was not simulated separately.
4. Harness alternate scoring of kept changes. Same method, key `harness_alt_5x4`. This path produces `goal_effect_pct`, the headline number in `analysis`, so the choice of mean or median changes reported effects for every tuner by the same rule.
5. End of episode (`end_state`, the 12 baseline windows against the 20 end windows). For a tuner that runs experiments, the gap between the two sets is the whole episode, and a step or drift can enter during it. For `do_nothing` there is no gap, so its contrasts are not a null for the other tuners, and idle recordings do not have that gap either. A valid null would need idle runs as long as an episode, at least 19 per testbed, which is about 10 hours. So this verdict cannot be calibrated cheaply. Proposal: `end_state` keeps reporting `effect_pct` but sets `outcome = "no_change"` and is not an inference. `grader.left_residue` then stops reading `end_state.outcome`. Residue evidence already exists per experiment: `settled` and `residue_pct` (the grader already counts `unsettled_experiments`). Set `left_residue` from the last experiment's `settled == False`. This changes `grader.py`.

## 9. Per testbed (ties to T7)

The calibration is one more per-testbed artifact next to the noise floor and the stock profile. Proposed shape, to be keyed by the testbed ID field T7 introduces: a JSON file on the testbed (for example `/etc/hyperion/calibration.json`) and a copy in the results, holding for each design shape the statistic, the washout, the piece length, the three state names, and the list of ratios with their source piece. Verdict code loads it by testbed ID. A file whose shape or washout does not match the code is ignored, with tier 0 used instead and a warning. No threshold is shared between testbeds.

Fairness. `runner._fairness` and `harness.score` still compare window means of other tenants without washout. That is the same defect in a different place, and the outliers affect it the same way. I leave it out of this task and list it for the T10 review.

## 10. Needs decision

1. Mean or median for the arm statistic. Recommendation: the median. It changes `effect_pct` for every tuner by the same rule, and it is what makes the recorded no-change episode read as no change. If you keep the mean, option (a) still beats today, but with spiky noise it has little power (22% at a 10% effect).
2. `noise_floor_pct` becomes the smallest effect worth keeping, and `hyperion noise`'s suggested floor is retired. Recommendation: yes.
3. The new `Verdict.calibration` field. It touches a shared model. Recommendation: yes.
4. The idle recordings: about 65 minutes per testbed in Sessions 4 and 5, and whether `collect_results.sh` should copy `metrics.jsonl` (Madhav's file). Recommendation: yes to both, with Madhav's agreement.
5. The end-of-episode verdict (section 8, item 5): stop judging it, and compute `left_residue` from the last experiment's `settled` flag. Other options: keep judging with the before/after rule and an unquantified drift term, or run 19 or more episode-length idle runs per testbed. Recommendation: stop judging it.
6. m = 39 (2.5% per side) or m = 19 (5% per side, a shorter recording). Recommendation: 39.

## 11. What step 2 would build, tests first

- `tests/test_verdict_stats.py`, written before any change to `stats.py`: with AR(1) noise (phi 0.6 and 0.8), a linear drift and no true effect, "improved" is at most 5% over at least 2,000 seeded experiments, and the current `judge` fails that (13 to 22%). A true effect of 3 times the noise SD is detected in at least 80%. A spiky-noise case. The washout window sets in section 3. A/A calibration file round trip, and the tier 0 default. Fixed seeds, under about 20 s.
- `stats.py`: the new judge, calibration loading, and the default. `runner.py` and `harness.py`: keep window order and segments, and call the judge with the design. `models.py`: the optional field, if approved.
- Existing tests must pass, or each change is explained. `docs/` and the README gain the calibration steps.

## 12. Limits of this evidence

- One recorded no-change episode at one load and in one scenario state (D2 faulted). The Gaussian parameters are assumed.
- The spiky model is matched by eye to that episode.
- The rank rule assumes the A/A pieces and real experiments are exchangeable. It cannot be checked until the recordings exist.
- Nothing here has run on hardware. A real change can also alter the noise in the new arm. The rule controls false positives under no change, and says nothing about power in that case.
