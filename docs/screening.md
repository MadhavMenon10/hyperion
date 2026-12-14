# Experiment screening

## What it is and why

The professor suggested on Nov 29 that the agent test many configuration variations together instead of one change at a time, like pooled covid testing. The bottleneck here is measurement time on the live host. One host runs one configuration at a time, so the gain has to come from learning about several candidate changes from each measured window.

Today the agent tests 1 to 3 changes per experiment, one hypothesis at a time. A screen tests 3 to 6 candidate changes together in one measured design. Each candidate is on in a planned half of the runs, and a regression estimates every candidate's effect separately from all runs. A helpful and a harmful change cannot cancel each other out, as they do in a plain pool.

A screen only ranks candidates. Nothing from a screen is committed. The agent confirms the best candidate alone with a normal `propose_experiment`, and if that fails, the top two together. Every commit still goes through the existing A/B experiment, verdict and fairness check.

Decision 17 in `docs/decisions.md` (Najam, 2026-11-30) records that screening ships in the final runs and the six design choices behind it.

## The design

`screening.design(k, seed)` returns the runs in a randomized order, with 1 meaning "candidate on". Columns are plus or minus 1 and the generators are products of columns.

| Candidates | Design | Runs |
| --- | --- | --- |
| 3 | full 2^3, run twice | 16 |
| 4 | 2^(4-1), D = ABC (resolution IV), run twice | 16 |
| 5 | 2^(5-1), E = ABCD (resolution V) | 16 |
| 6 | 2^(6-2), E = ABC, F = BCD (resolution IV) | 16 |

Every main-effect column is balanced and the columns are pairwise orthogonal. No main-effect column equals a two-factor interaction column, so main effects are not confounded with pairs. The same seed gives the same order. Another seed gives another order.

Each run measures 3 windows. The runner (S2) measures a 3-window baseline segment first, with every candidate off.

## The analysis

`screening.analyse` drops the first window of every run and of the baseline segment (washout). The response is the log of the goal metric per window. It uses window values and not request-level percentiles, because a screen ranks candidates and is never a verdict. The regression has an intercept, the window number standardized (a linear drift), and one 0/1 column per candidate. The baseline segment's windows have every candidate off. Guard-censored runs are left out.

For each candidate it reports:
- `effect_pct`, positive when the goal improves (the sign convention of `stats.relative_effect`), with its standard error and an approximate 95% interval.
- `z`, the estimate over its standard error in the improvement direction.
- A label: `worth_confirming` if z is at least 1.0, `looks_harmful` if z is at most -1.0, otherwise `unclear`. A candidate whose column is empty (for example every run with it on was censored) is `not_estimable`, with the reason.
- For every other watched metric, the same regression. A candidate is flagged when its estimated harm to that metric is more than the fairness limit with z at most -1.0 in the harm direction.
- The number of guard-censored runs it was on in.

The ranking puts `worth_confirming` first by z. Every result carries this note: "Screen estimates ignore window-to-window correlation, so their intervals are too narrow. A screen ranks candidates for confirmation and cannot be committed. With no real effect, about half of screens still show at least one worth_confirming candidate by chance; only a confirmed propose_experiment counts."

The z threshold of 1.0 is loose on purpose. With no real effect, each candidate has about a 16% chance of reaching it, so a screen of 4 null candidates shows at least one `worth_confirming` about half the time (51% in 200 synthetic null screens). That is why a screen can never commit anything and why the confirmation must pass the normal verdict.

## The simulation

`scripts/screening/sim.py` and `scripts/screening/guardsim.py` are ports of Najam's simulation. They run on the Session 4b calibration recordings of n1 (healthy), d2 (rare-spike) and d4 (bursty): t1's log p99 per 5 s window, 584 windows each. The first half of each recording calibrates the decision thresholds with no effect, and the second half evaluates. Each episode reads one contiguous stretch. A configuration's true effect is added to log p99. Every strategy gets the same measurement budget in windows (6 experiments of L windows) and the same washout.

Strategies: one at a time; pool, then split; pool, then one at a time; screen, confirm; screen, confirm, pair; and screen, rescreen, confirm. The last one screens again with a fresh run order when the first screen leaves any candidate unclear. It rescreens the unclear candidates if there are 3 or more and the budget allows another screen plus a confirmation. With fewer, it confirms them directly after the helpful ones.

Scenarios: no effect; a 47% fix; a 20% fix; a 47% fix with a +40% harmful change; a 47% fix with a harmful change that cancels it; a synergy pair (a fix only when two knobs are on together); a redundant pair; and three small 10% fixes. Each runs with a good and a random candidate ranking, and with 4, 6 or 8 candidates.

Run: `python scripts/screening/sim.py STATE --data DIR --windows 24 --guard real2 --csv out.csv`, with `--data` a folder holding `n1.jsonl`, `d2.jsonl` and `d4.jsonl`.

The tool's designs cover 3 to 6 candidates. The original tables also have 8 candidates, and the new runs use 4 and 6.

### Results of the original simulation

`scripts/screening/results/screening_sim_results.csv` is the attached table (sha256 `cf4c5057...`), unchanged. Its model of the guard is one number: t1's p99. In d2 noise, with a 47% fix, 4 candidates and a random ranking, screen, confirm, pair commits a useful change in 81% of episodes with today's one-window guard, 95% with "2 in a row", and 98% with no guard. In n1 and d4 noise it finds the fix in every episode.

### The real-guard mode

The scalar guard above misses what Madhav's #22 found: the real guard's trips are dominated by the other tenants' watches. The new mode runs the real `watches_for` and `check_window` from `guard.py` over the full recorded `WindowMetrics` of every tenant. The simulated effect is applied to t1's p99 only. The watches and their means come from the first control segment, as in the runner. Modes: `real1` (a trip on one window) and `real2` (a trip on 2 windows in a row, tracked per watch and reset when a control segment intervenes).

Two versions of `guard.py` were run, and the CSVs hold both:
- `real_guard_main.csv`: `guard.py` as on `main` (#22 not merged). `watches_for` watches every other tenant's `throughput` or `rps`, including idle ones.
- `real_guard_pr22.csv`: `guard.py` from #22's branch (`madhav/guard-watches`, commit `32fa5db`). It skips idle tenants (median below 5), adds t1's `rps`, and has the streak built in.

Each cell is 600 simulated episodes. Below: 4 candidates, random ranking. "Single fix" is the share of episodes that commit a useful change when one candidate gives a 47% gain. "Useless commit" is the share that commit something when nothing was wrong. The CSV also has the 6-candidate rows, the good ranking and the other scenarios.

#### `main`'s guard, one window (today's rule)

**24-window experiments**

| State | Strategy | Single fix (47%) | Fix + cancelling harm | Two-knob fix | Useless commit, nothing wrong | Guard trips per episode, single fix |
| --- | --- | --- | --- | --- | --- | --- |
| n1 | one at a time | 61% | 65% | 0% | 1% | 1.4 |
| n1 | pool, split | 31% | 0% | 0% | 0% | 1.2 |
| n1 | pool, then one at a time | 54% | 62% | 0% | 0% | 1.6 |
| n1 | screen, confirm | 56% | 51% | 0% | 0% | 4.8 |
| n1 | screen, confirm, pair | 65% | 59% | 46% | 0% | 4.5 |
| n1 | screen, rescreen, confirm | 65% | 67% | 46% | 1% | 5.5 |
| d2 | one at a time | 82% | 83% | 0% | 13% | 0.7 |
| d2 | pool, split | 66% | 1% | 0% | 0% | 0.5 |
| d2 | pool, then one at a time | 78% | 84% | 0% | 10% | 0.7 |
| d2 | screen, confirm | 76% | 78% | 0% | 4% | 2.9 |
| d2 | screen, confirm, pair | 86% | 82% | 72% | 4% | 3.0 |
| d2 | screen, rescreen, confirm | 96% | 94% | 76% | 10% | 3.2 |
| d4 | one at a time | 59% | 63% | 0% | 24% | 1.1 |
| d4 | pool, split | 36% | 5% | 0% | 0% | 0.8 |
| d4 | pool, then one at a time | 68% | 61% | 0% | 18% | 1.2 |
| d4 | screen, confirm | 60% | 66% | 0% | 6% | 3.9 |
| d4 | screen, confirm, pair | 74% | 70% | 44% | 7% | 3.9 |
| d4 | screen, rescreen, confirm | 82% | 83% | 49% | 19% | 4.2 |

**36-window experiments**

| State | Strategy | Single fix (47%) | Fix + cancelling harm | Two-knob fix | Useless commit, nothing wrong | Guard trips per episode, single fix |
| --- | --- | --- | --- | --- | --- | --- |
| n1 | one at a time | 56% | 62% | 0% | 0% | 1.4 |
| n1 | pool, split | 18% | 0% | 0% | 0% | 1.4 |
| n1 | pool, then one at a time | 41% | 52% | 0% | 0% | 1.9 |
| n1 | screen, confirm | 66% | 58% | 0% | 0% | 3.8 |
| n1 | screen, confirm, pair | 64% | 61% | 14% | 0% | 4.3 |
| n1 | screen, rescreen, confirm | 70% | 67% | 16% | 0% | 5.5 |
| d2 | one at a time | 82% | 76% | 0% | 3% | 1.1 |
| d2 | pool, split | 53% | 0% | 0% | 0% | 0.6 |
| d2 | pool, then one at a time | 85% | 84% | 0% | 4% | 1.1 |
| d2 | screen, confirm | 77% | 74% | 0% | 0% | 7.3 |
| d2 | screen, confirm, pair | 86% | 80% | 66% | 1% | 7.4 |
| d2 | screen, rescreen, confirm | 99% | 98% | 72% | 0% | 7.9 |
| d4 | one at a time | 45% | 48% | 0% | 37% | 1.7 |
| d4 | pool, split | 20% | 0% | 0% | 0% | 1.1 |
| d4 | pool, then one at a time | 44% | 52% | 0% | 48% | 2.0 |
| d4 | screen, confirm | 54% | 48% | 0% | 9% | 5.7 |
| d4 | screen, confirm, pair | 64% | 60% | 45% | 11% | 5.8 |
| d4 | screen, rescreen, confirm | 83% | 76% | 48% | 23% | 6.7 |

#### #22's guard, two windows in a row

**24-window experiments**

| State | Strategy | Single fix (47%) | Fix + cancelling harm | Two-knob fix | Useless commit, nothing wrong | Guard trips per episode, single fix |
| --- | --- | --- | --- | --- | --- | --- |
| n1 | one at a time | 99% | 99% | 0% | 3% | 0.1 |
| n1 | pool, split | 98% | 0% | 0% | 0% | 0.1 |
| n1 | pool, then one at a time | 99% | 100% | 0% | 3% | 0.1 |
| n1 | screen, confirm | 100% | 100% | 0% | 0% | 0.4 |
| n1 | screen, confirm, pair | 100% | 100% | 99% | 0% | 0.4 |
| n1 | screen, rescreen, confirm | 100% | 100% | 99% | 0% | 0.7 |
| d2 | one at a time | 92% | 94% | 0% | 14% | 0.2 |
| d2 | pool, split | 87% | 2% | 0% | 0% | 0.1 |
| d2 | pool, then one at a time | 97% | 96% | 0% | 12% | 0.2 |
| d2 | screen, confirm | 96% | 94% | 0% | 2% | 1.3 |
| d2 | screen, confirm, pair | 95% | 93% | 83% | 4% | 1.4 |
| d2 | screen, rescreen, confirm | 98% | 98% | 84% | 9% | 1.4 |
| d4 | one at a time | 79% | 85% | 0% | 24% | 0.3 |
| d4 | pool, split | 71% | 8% | 0% | 0% | 0.3 |
| d4 | pool, then one at a time | 77% | 82% | 0% | 29% | 0.4 |
| d4 | screen, confirm | 92% | 87% | 0% | 5% | 1.2 |
| d4 | screen, confirm, pair | 94% | 89% | 80% | 6% | 1.4 |
| d4 | screen, rescreen, confirm | 98% | 96% | 84% | 22% | 1.5 |

**36-window experiments**

| State | Strategy | Single fix (47%) | Fix + cancelling harm | Two-knob fix | Useless commit, nothing wrong | Guard trips per episode, single fix |
| --- | --- | --- | --- | --- | --- | --- |
| n1 | one at a time | 98% | 99% | 0% | 2% | 0.2 |
| n1 | pool, split | 99% | 1% | 0% | 0% | 0.3 |
| n1 | pool, then one at a time | 100% | 99% | 0% | 2% | 0.3 |
| n1 | screen, confirm | 100% | 100% | 0% | 0% | 0.4 |
| n1 | screen, confirm, pair | 100% | 100% | 100% | 0% | 0.4 |
| n1 | screen, rescreen, confirm | 100% | 100% | 100% | 0% | 1.2 |
| d2 | one at a time | 93% | 90% | 0% | 13% | 0.4 |
| d2 | pool, split | 76% | 3% | 0% | 0% | 0.2 |
| d2 | pool, then one at a time | 96% | 96% | 0% | 7% | 0.2 |
| d2 | screen, confirm | 99% | 97% | 0% | 7% | 3.6 |
| d2 | screen, confirm, pair | 99% | 97% | 74% | 7% | 2.9 |
| d2 | screen, rescreen, confirm | 99% | 100% | 77% | 10% | 3.5 |
| d4 | one at a time | 84% | 88% | 0% | 14% | 0.4 |
| d4 | pool, split | 67% | 0% | 0% | 0% | 0.4 |
| d4 | pool, then one at a time | 79% | 84% | 0% | 14% | 0.5 |
| d4 | screen, confirm | 88% | 84% | 0% | 6% | 1.9 |
| d4 | screen, confirm, pair | 92% | 89% | 77% | 8% | 1.7 |
| d4 | screen, rescreen, confirm | 98% | 96% | 77% | 16% | 1.8 |

The `main` guard with 2 in a row, and #22's guard with 1 window, are in the CSVs.

### What the real-guard runs show

All counts are from the tables above and the CSVs.
- With `main`'s guard the idle tenants trip the guard a lot, and every strategy suffers. In n1 at 24 windows a single 47% fix is committed in only 61% of one-at-a-time episodes and 65% of screen, confirm, pair episodes.
- With #22's guard the loss mostly disappears. In n1 at 24 windows every screen strategy commits the single fix in 100% of episodes, and the screen-based strategies are the only ones that find the two-knob fix (99% to 100% in n1 and 74% to 84% in d2 and d4 in the second table).
- Pooling still fails when a helpful and a harmful change cancel: 0% to 7%.
- Screens trip the guard more than a single experiment does, because they run 16 configurations and some combinations are bad. In d2 at 36 windows with #22's guard and one window, a screen has 4.5 guard trips per episode. This is the cost of screening, and S2's rule stops a screen when more than half its runs trip.
- Rescreening raises the share of useful commits in d2 and d4 (for example d4, 24 windows, #22's guard, 2 in a row: 94% to 98% for a single fix) and costs more useless commits when nothing is wrong in d4 (22%, against 6% for screen, confirm, pair). Najam decided on 2026-11-30 that rescreening is not added to the agent prompt: it uses the budget the pair test needs and doubles useless commits when nothing is wrong. The simulation keeps the strategy as evidence.
- d4 stays the hardest state for every strategy.

## In the agent (S2)

The agent has one more tool, `screen_changes`, and a screen is not an experiment.

- **Input.** 3 to 6 candidates, each with a knob, a target, a value and the hypothesis it tests, plus evidence ids and a rationale. A knob and target pair can appear once.
- **Gate (`gate.check_screen`).** Every candidate passes the per-change checks (catalog, range, step limit, deny-list, reserved CPUs). A restart-only knob is refused with "restart-only knobs can't be screened; use schedule_restart". Every distinct run's combination of on-candidates is checked with no cap on the number of changes (up to 6 changes in one run), and every other combination check, such as vhost pins inside the emulator pins, still applies. The hypothesis and evidence ids must exist, and fewer than 3 or more than 6 candidates is refused.
- **Review.** The reviewer reviews once per screen. The packet lists the candidates with their current values, the number of runs and the most changes in any one run.
- **Cost.** A screen is charged by the windows it measures: `ceil(screen windows / experiment windows)` experiments, computed from the episode config (`runner.screen_cost`). A screen measures a 3-window baseline, 16 runs of 3 windows and the 3 windows that settling needs at least after the final restore, which is 54. An experiment measures 4 segments of `block_windows`, which is 12 at the default of 3. So a screen costs 5 experiments at the default config and 3 at 24-window experiments (`block_windows` 6). With the default limit of 6 experiments, a screen at the default config leaves 1 experiment for confirming. The tool refuses a screen the remaining budget cannot cover, before the review and before anything is applied, with an error that states the cost and what is left. The tool description states the cost for the current config. The simulation in this file validated screening only at 24- and 36-window experiments, so if Dec 2 picks a shorter experiment length it has to be re-run at that length before screening is relied on.
- **Runner (`ExperimentRunner.run_screen`).** It reads every candidate's current value, measures a 3-window baseline on the current settings, and takes the guard means from that baseline with the episode's watches. Then, for each run in the design's order, it applies that run's values and measures 3 windows. The guard watches every window with a fresh streak per run, so a streak never spans two configurations. On a trip it restores that run's knobs, writes a `guard_revert` event with the screen id and run index, marks the run censored and continues. If more than half the runs are censored, it stops, restores everything and returns `stopped_by_guard` with the analysis of what was measured. At the end it restores every candidate and settles as experiments do, with the baseline segment as the reference. Any exception restores every candidate and raises a tool error saying the system is back on its previous settings.
- **State.** Screens live in `EpisodeState.screens` under their own ids (S1, S2, ...). They are not experiments and never committable. `commit` on a screen id is refused: "screens can't be committed; confirm a candidate with propose_experiment".
- **Audit.** `screen_start` (candidates, hypothesis ids, design rows, seed), `screen_run` (row, window numbers, censored), `screen_result` (the full `ScreenResult`), and `guard_revert`, `gate_reject`, `review` and `screen_error` carry the screen id. The design seed is `screen_seed * 1000 + the screen's number`, so a run is reproducible.
- **Grader.** Screens are not experiments for prediction accuracy. The result has a `screens` block (count, windows, and each screen's status, labels and ranking), and each grade has `screens` and `screen_windows`.
- **The prompt.** Step 5 of the working method tells the agent to screen 3 to 6 candidates and then confirm the best alone with `propose_experiment`, and the top two together if that fails. `--no-screening` on `run` and `bench` removes the tool and step 5 and renumbers the rest, and `episode_start` records `screening`.

The prompt says nothing about rescreening. The simulation's rescreen strategy is not in the agent.

## Limits

- One recording per noise state (n1, d2, d4), at one load and on one testbed.
- Thresholds shift between runs. They were tuned on one half of each recording and evaluated on the other half.
- A fix is modeled as a shift on the faulted system's noise. A real change can also change the noise.
- One washout window per run.
- Only the goal metric carries the simulated effect, so the other tenants' watches show only the guard's noise trips and never a real harm from a candidate.
- The screen's intervals are too narrow, because they ignore the correlation between neighboring windows. That is why a screen only ranks.
- The z threshold of 1.0 labels about half of null screens with some `worth_confirming` candidate.
- The confirmations use the verdict rule picked on Dec 2. The simulation uses its own calibrated regression and not that rule.
- The strategies' candidate order ("good" ranking) puts a helpful candidate first 60% of the time, an assumption about the model's shortlist and not a measurement.
