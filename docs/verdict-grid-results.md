# Verdict grid results

Full output of `uv run python scripts/verdict_grid_sim.py` (about 167 seconds on 16 cores), the study in section 14 of `docs/verdict-stats-design.md`. Every simulated number is a percent with its Monte Carlo standard error after the plus-minus sign. The seed is fixed, so a rerun gives the same numbers apart from the elapsed-time line.


Repetitions per cell: 60, tests per repetition and cell: 30 (the sensitivity grid uses 40 repetitions, the stride grid 100 repetitions of 60 tests, the harness grid 300 experiments).

### Windows 1 to 20 after a reset: the spike at windows 17 to 20 against windows 6 to 16, and what is left after window 20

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

### Rare-spike (D2) stall model fitted to the session 3 do_nothing series by likelihood (counts are windows with p99 / median at most 1.05, 1.05 to 1.9, 1.9 to 4, above 4)

| windows used | counts | best fit | log-likelihood | stall frequency within 1.92 log-lik of best | grid points within |
|---|---|---|---|---|---|
| all 32 windows | 28/2/1/1 | p=0.15, f median=0.015, k median=8.0 | -16.25 | 0.06 to 0.25 | 99 |
| windows > 20 only (18) | 15/2/1/0 | p=0.15, f median=0.04, k median=3.0 | -10.27 | 0.06 to 0.25 | 92 |

### Power (% improved), fix type uniform, true reduction 40%, m = 39, SD spread, piece stride T

| state | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|
| healthy | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| rare-spike | 18 ±2 | 26 ±2 | 30 ±1 | 32 ±1 |
| rare-spike refit | 12 ±1 | 16 ±1 | 13 ±1 | 14 ±1 |
| bursty | 5 ±1 | 7 ±1 | 8 ±1 | 8 ±1 |

### Power (% improved), fix type uniform, true reduction 50%, m = 39, SD spread, piece stride T

| state | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|
| healthy | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| rare-spike | 18 ±2 | 28 ±2 | 34 ±2 | 34 ±2 |
| rare-spike refit | 13 ±2 | 19 ±1 | 17 ±1 | 16 ±1 |
| bursty | 7 ±1 | 9 ±1 | 10 ±1 | 11 ±2 |

### Power (% improved), fix type stalls_removed, true reduction 40%, m = 39, SD spread, piece stride T

| state | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|
| rare-spike | 17 ±2 | 26 ±2 | 32 ±1 | 33 ±1 |
| rare-spike refit | 11 ±1 | 19 ±2 | 15 ±2 | 17 ±1 |
| bursty | 2 ±0 | 3 ±1 | 4 ±1 | 4 ±1 |

### Power (% improved), fix type stalls_removed, true reduction 50%, m = 39, SD spread, piece stride T

| state | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|
| rare-spike | 19 ±2 | 27 ±2 | 34 ±1 | 35 ±1 |
| rare-spike refit | 15 ±2 | 20 ±1 | 16 ±1 | 17 ±1 |
| bursty | 3 ±1 | 5 ±1 | 6 ±1 | 7 ±1 |

### Power (% improved), fix type partial, true reduction 40%, m = 39, SD spread, piece stride T

| state | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|
| rare-spike | 16 ±2 | 26 ±2 | 29 ±1 | 30 ±1 |
| rare-spike refit | 10 ±1 | 15 ±1 | 14 ±1 | 16 ±1 |
| bursty | 3 ±1 | 4 ±1 | 5 ±1 | 6 ±1 |

### Power (% improved), fix type partial, true reduction 50%, m = 39, SD spread, piece stride T

| state | b=3 (12 windows) | b=6 (24 windows) | b=9 (36 windows) | b=12 (48 windows) |
|---|---|---|---|---|
| rare-spike | 20 ±2 | 27 ±2 | 33 ±1 | 31 ±1 |
| rare-spike refit | 13 ±1 | 19 ±1 | 17 ±1 | 16 ±1 |
| bursty | 4 ±1 | 6 ±1 | 7 ±1 | 7 ±1 |

### False positives with no change (% improved; 100/(m+1) is the target: 5.0 for m = 19, 2.5 for m = 39)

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

### Power by true reduction (m = 39, SD spread)

| state | fix type | reduction % | b=3 | b=6 | b=9 | b=12 |
|---|---|---|---|---|---|---|
| healthy | uniform | 20 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| healthy | uniform | 30 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| healthy | uniform | 40 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| healthy | uniform | 50 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| healthy | uniform | 60 | 100 ±0 | 100 ±0 | 100 ±0 | 100 ±0 |
| rare-spike | uniform | 20 | 9 ±1 | 18 ±2 | 22 ±1 | 26 ±1 |
| rare-spike | uniform | 30 | 13 ±2 | 21 ±2 | 29 ±1 | 30 ±2 |
| rare-spike | uniform | 40 | 18 ±2 | 26 ±2 | 30 ±1 | 32 ±1 |
| rare-spike | uniform | 50 | 18 ±2 | 28 ±2 | 34 ±2 | 34 ±2 |
| rare-spike | uniform | 60 | 21 ±2 | 29 ±2 | 34 ±1 | 36 ±1 |
| rare-spike | stalls_removed | 20 | 11 ±2 | 17 ±2 | 23 ±1 | 25 ±1 |
| rare-spike | stalls_removed | 30 | 17 ±2 | 22 ±2 | 26 ±1 | 31 ±1 |
| rare-spike | stalls_removed | 40 | 17 ±2 | 26 ±2 | 32 ±1 | 33 ±1 |
| rare-spike | stalls_removed | 50 | 19 ±2 | 27 ±2 | 34 ±1 | 35 ±1 |
| rare-spike | stalls_removed | 60 | 21 ±2 | 30 ±2 | 35 ±1 | 38 ±1 |
| rare-spike refit | uniform | 20 | 6 ±1 | 11 ±1 | 8 ±1 | 9 ±1 |
| rare-spike refit | uniform | 30 | 8 ±1 | 12 ±1 | 11 ±1 | 11 ±1 |
| rare-spike refit | uniform | 40 | 12 ±1 | 16 ±1 | 13 ±1 | 14 ±1 |
| rare-spike refit | uniform | 50 | 13 ±2 | 19 ±1 | 17 ±1 | 16 ±1 |
| rare-spike refit | uniform | 60 | 16 ±2 | 21 ±1 | 18 ±2 | 19 ±1 |
| rare-spike refit | stalls_removed | 20 | 7 ±1 | 11 ±1 | 8 ±1 | 8 ±1 |
| rare-spike refit | stalls_removed | 30 | 9 ±1 | 16 ±1 | 12 ±1 | 13 ±1 |
| rare-spike refit | stalls_removed | 40 | 11 ±1 | 19 ±2 | 15 ±2 | 17 ±1 |
| rare-spike refit | stalls_removed | 50 | 15 ±2 | 20 ±1 | 16 ±1 | 17 ±1 |
| rare-spike refit | stalls_removed | 60 | 16 ±2 | 22 ±2 | 19 ±1 | 19 ±1 |
| bursty | uniform | 20 | 4 ±1 | 4 ±1 | 4 ±1 | 4 ±1 |
| bursty | uniform | 30 | 5 ±1 | 6 ±1 | 6 ±1 | 6 ±1 |
| bursty | uniform | 40 | 5 ±1 | 7 ±1 | 8 ±1 | 8 ±1 |
| bursty | uniform | 50 | 7 ±1 | 9 ±1 | 10 ±1 | 11 ±2 |
| bursty | uniform | 60 | 8 ±1 | 11 ±2 | 13 ±2 | 14 ±2 |
| bursty | stalls_removed | 20 | 1 ±0 | 2 ±0 | 1 ±0 | 2 ±0 |
| bursty | stalls_removed | 30 | 1 ±0 | 2 ±0 | 3 ±0 | 2 ±0 |
| bursty | stalls_removed | 40 | 2 ±0 | 3 ±1 | 4 ±1 | 4 ±1 |
| bursty | stalls_removed | 50 | 3 ±1 | 5 ±1 | 6 ±1 | 7 ±1 |
| bursty | stalls_removed | 60 | 4 ±1 | 8 ±1 | 8 ±1 | 11 ±2 |

### Spread: false positives (%) / power (%) at a 50% reduction, m = 39. 'none' ranks the raw contrast with no scaling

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

### Raw contrast, no scaling by a baseline spread (rank rule m = 39 on the contrast itself): power by true reduction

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

### Calibration length: power at a 50% reduction, m = 19 against m = 39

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

### Piece stride at b = 3 (T = 12): false positives with no change against the 1/(m+1) target, and power at a 50% uniform reduction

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

### Sensitivity of the stall model: false positives and power at a 50% reduction (m = 39, SD spread)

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

### Harness alternate scoring (new old old new): estimate of a true 50% reduction (mean ±SE, SD, share within 10 points)

| state | fix type | 20 windows | 40 windows | 60 windows |
|---|---|---|---|---|
| healthy | uniform | 50.0 ±0.0, SD 0.4, within 10 points 100% | 49.9 ±0.0, SD 0.3, within 10 points 100% | 49.9 ±0.0, SD 0.3, within 10 points 100% |
| rare-spike | uniform | 47.8 ±1.3, SD 23.1, within 10 points 89% | 49.5 ±0.3, SD 6.0, within 10 points 97% | 49.8 ±0.3, SD 4.6, within 10 points 98% |
| rare-spike | stalls_removed | 51.4 ±0.4, SD 6.8, within 10 points 95% | 50.9 ±0.2, SD 3.5, within 10 points 98% | 50.5 ±0.1, SD 2.0, within 10 points 99% |
| rare-spike | partial | 49.0 ±1.2, SD 21.5, within 10 points 94% | 49.7 ±0.4, SD 6.9, within 10 points 98% | 49.7 ±0.1, SD 1.8, within 10 points 100% |
| bursty | uniform | 36.4 ±2.6, SD 45.7, within 10 points 21% | 38.6 ±2.1, SD 36.4, within 10 points 26% | 45.3 ±1.4, SD 24.7, within 10 points 34% |
| bursty | stalls_removed | 26.7 ±2.1, SD 37.1, within 10 points 27% | 34.2 ±1.6, SD 27.0, within 10 points 39% | 37.5 ±1.3, SD 22.4, within 10 points 49% |
| bursty | partial | 21.2 ±3.4, SD 58.5, within 10 points 17% | 30.6 ±2.8, SD 49.1, within 10 points 28% | 34.4 ±2.1, SD 37.0, within 10 points 31% |

### Recording cost per state (5 s windows; the first 20 windows after each reset are dropped on top), and the same for three states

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

### Episode time against the 30-minute cap: experiment time (windows x 5 s), plus up to 12 settle windows, from a budget of 30 minutes less the 12-window baseline and the 20-window final scoring

| length | windows | experiment minutes | with settling minutes | experiments that fit | experiments run (cap 6) |
|---|---|---|---|---|---|
| b=3 | 12 | 1.0 | 2.0 | 13 | 6 |
| b=6 | 24 | 2.0 | 3.0 | 9 | 6 |
| b=9 | 36 | 3.0 | 4.0 | 6 | 6 |
| b=12 | 48 | 4.0 | 5.0 | 5 | 5 |

elapsed 167 s
