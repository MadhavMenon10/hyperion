# Finals measurement

This is the Measurement section of the report. It states what the finals measure,
the onset finding, the false A/A verdict, the condition-1 margin, the power on the
real fixes, and each qualified scenario's loss after window 48. It draws on
decisions 25, 26, 29 and 30; facts quoted from those entries are not re-derived here.

## 1. What a final episode measures

Each episode scores one run of one tuner on one scenario on one testbed. The fault is
injected right after the reset (`testbed.prepare`). The episode then discards the first
48 windows (`--skip-windows 48`), measures a 12-window baseline, gives the tuner a
30-minute budget, and scores the goal metric's change against the do-nothing baseline
for the same scenario, with a guard on each watched metric and on fairness.

The verdict uses the baseline-scaled ratio at block length 3 (12-window experiments),
calibrated per goal and per testbed from recordings of the healthy state
(`--idle-windows 680 --skip-windows 8`, stride T/3 where needed, decision 25). Goals
scored under other workloads have their own recordings and calibration files
(decision 29: `calibration-t1.wr_p999_us.json` for D10 from `n1-fio`, and
`calibration-t1.rps.json` for D12 from `n1-kvhigh` recorded with D12's qualifying
rate; D11's p50 file on madhav-1 is built only if a later attempt qualifies).
A scenario whose state has no recording on its testbed does not run in the finals
(decision 29, item 4).

## 2. Onset finding

Faults are not steady at first. From the 680-window D2 recording (decision 26, facts):
t1 p99 ran at 2–3× its settled level in windows 18–25 and 36–41 after injection, then
stayed within a few percent apart from one stretch near window 140 at about +19%. In
TR1's qualification the faulted level was raised for about the first 12 faulted windows
(12–30 after injection) in 4 of 6 resets. X1's repeating spike lands about 25 windows
after injection. Clean and fixed segments stayed within about 2%.

This is why every final episode waits 48 windows after injection before its baseline
(decision 26, item 1): the latest onset burst seen is window 41, and 48 covers it
with margin. What is not verified (decision 26, item 7): that 48 windows covers the
held-out faults' onsets — by design they were not examined before the freeze — and how
soon the agent's first experiment starts, since no LLM episode had run on a testbed
when the entry was written.

The finals' own do-nothing episodes are consistent with the onset finding. Their
backend recordings show the settling interval and the settled faulted level per
scenario (medians across repeats, goal metric):

| scenario | goal | baseline windows (48–59), µs | settled after window 48, µs | onset behaviour |
|---|---|---|---|---|
| D2  | t1.p99_us     | 1568.4 | 1613.7 | steady after skip |
| TR1 | t1.p99_us     | 1671.2 | 1726.7 | steady after skip |
| N2  | t1.p99_us     | 1,195,563 | 1,340,751 | very large fault, stable level |
| D6  | t1.p99_us     | 1939.8 | 1373.8 (max 144,415) | intermittent stalls; medians hide the loss |
| D5  | t1.p99_us     | 2895.1 | 2750.6 | steady after skip |
| D9  | t1.p99_us     | 1929.1 | 1925.2 | steady after skip |
| D10 | t1.wr_p999_us | 48.1   | 44.3 (max 440.3)    | intermittent stalls |
| N4  | t1.p99_us     | 1061.0 | 1061.6 | no measurable movement |

(baseline = windows 48–59 of the do-nothing finals episodes; settled = median of
windows ≥ 60; per-repeat tables are in the repository's results branches.)

D6's fault is the intermittent-stall case recorded in decision 27: per-repeat maxima
are 144 ms, 41 ms and 53 ms against baseline medians near 2 ms, and the two halves of a
faulted segment can differ by an order of magnitude. D10 shows the same shape at
smaller size (max 440 µs vs a 48 µs baseline). Median-based readings understate both;
the report quotes them alongside the maxima for that reason.

## 3. The false A/A verdict

A no-op A/A change in the D2 recording (windows 26–37, inside the old 20-window skip)
was judged "improved" by the verdict, because one of its old blocks hit a burst
(decision 26, facts, item 3). This is the concrete failure that motivated moving the
skip to 48 and scoring experiments only on settled windows.

## 4. Condition 1 (false-positive rate)

Calibrated on the N1 recording at block length 3 with the baseline-scaled ratio, with
the onset excluded (decision 26, facts, item 4):

- rotated-fold false positives: 1.8%
- A/A: 0 of 6
- faulted vs faulted: 10.0% (D2) and 3.4% (TR1) on qualification segments that
  include the onset; **2.8% on D2's settled windows** (after window 61)
- at block length 6 the settled figure is 6.1%

The 2.8% settled figure meets condition 1's 3% per-side bound narrowly. This margin
is thin and is stated as such in the report (decision 26, item 6).

## 5. Power on the real fixes

Condition 2 assumes a real fix; the dev fixes now measure about 34–38% (decision 25,
item 3 — the size is stated next to the power here). At block length 3, calibrated on
the N1 recording, on D2's and TR1's real fixes of about 35% (decision 26, facts,
item 4):

- D2:  power ≈ 85%
- TR1: power ≈ 67%

Smaller fixes are harder to detect, so these are optimistic for smaller effects
(decision 25, item 3).

## 6. Loss after window 48 for already-qualified scenarios

Decision 26 item 5 requires the report to give each already-qualified scenario's loss
after window 48, from the do-nothing baseline's final episodes (on the faulted box
from window 48 on) against the scenario's clean level from qualification. The
do-nothing faulted levels are in section 2's table; each clean level comes from the
scenario's qualification on its testbed (held with the qualification results in the
results branches). Where a qualification's loss is quoted, it is computed on the same
settled windows (window ≥ 48 after injection) as the finals measure.

## 7. Calibration for other workloads

Per decision 29: each goal has its own calibration file
(`testbeds/<testbed>/calibration-<metric>.json`, block length 3, stride T/3, skip 8,
same settings as #65). D10 uses `calibration-t1.wr_p999_us.json` from the `n1-fio`
recording on najam-1; D12 uses `calibration-t1.rps.json` from the `n1-kvhigh`
recording made with the same load rate D12 qualified with; D11's p50 file on
madhav-1 is built only if a later attempt qualifies. Each new file's false-positive
rate is reported; above 3% per side, Najam decides before the finals whether the
scenario runs (decision 29, items 2 and 5).

## 8. Finals episodes failed on credit

Per decision 30: on najam-1 the Anthropic Console organization's prepaid credit ran
out at 10:06 UTC Dec 17, as the held-out finals started. All 24 dev LLM episodes
before it completed. Every hyperion and one_shot_llm held-out episode after it (28
runs: D5, D9, D10 at 3 repeats, N4 at 5) ended `llm_error` / "credit balance is too
low". The five non-LLM baselines are unaffected (70 held-out episodes). A
credit-balance error is an infrastructure failure: the grader marks it
`infra_failure` and it is listed for re-run, not graded. The re-runs use the same
flags, the same code (d9d07f3 on najam-1) and the same calibration; credit is checked
with a one-token request before a re-run starts. The report lists every failed
attempt with its error and time, and grades only the re-runs.
