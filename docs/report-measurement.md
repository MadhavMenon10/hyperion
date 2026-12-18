# Finals measurement

This is the Measurement section of the report. It covers the workloads and their
per-window metrics, the noise floors per testbed, how the finals verdicts are
calibrated, the onset finding, the false A/A verdict, the condition-1 margin, the
power on the real fixes, and each qualified scenario's loss after window 48. It
draws on decisions 25, 26, 29 and 30 and on `docs/workload-metrics-proposal.md`;
facts quoted from those entries are not re-derived here.

## 1. Workloads and their per-window metrics

Every window is 5 s. `backend.jsonl` records one `window` op per window per
episode, with per-tenant metrics, host metrics, and a request-latency histogram for
the latency tenant.

| Tenant | Workload | Metrics recorded per window | Notes |
|---|---|---|---|
| t1 (latency tenant) | memcached + loadgen (key-value, fixed offered rate 2,500 req/s; kvlarge = 96,000 keys × 8 KB for D6) | `rps`, `p50_us`, `p99_us`, `p999_us`, `cpu_pct`, `steal_pct`, plus `latency_hist` (request histogram, basis for the verdict statistic) | the goal metric for every finals scenario except D10 |
| t1 (D10 only) | fio buffered writes (`rw=write bs=4k ioengine=psync fsync=32 --time_based`, 1G file) | `wr_mbps`, `wr_p50_us`, `wr_p99_us` | buffered, not direct I/O — direct I/O makes the dirty-page fault invisible; `wr_p99_us` is fio's `write.lat` percentile (write() latency; fsync time is in fio's separate `sync.lat`) |
| t2 | stress-ng batch compute (`--cpu 1 --metrics-brief`, 5 s loop) | `throughput` (= `cpu_pct` proxy on runs without a real metric), `cpu_pct`, `steal_pct`; `batch_ops_s` on recordings with it | bogo ops/s is a relative index — same-machine comparisons only, and labelled as such wherever it is reported |
| t3 | iperf3 network transfer (fixed `-b 500M`, 5 s loop) | `net_gbps`, `cpu_pct`, `steal_pct`; `throughput` proxy otherwise | the iperf3 stream never crosses a t1 socket-buffer fault (D8's design) — a flat `net_gbps` under a t1 fault is expected, it is the fairness witness |
| host | — | `runq`, `cpu_pct` | grounding for guard watches |

Scenario → goal metric: D2, TR1, N2, D5, D6, D9, N4 → `t1.p99_us` (minimize);
D10 → `t1.wr_p999_us` (minimize). Workload sets differ per scenario (default
key-value; D6 `kvlarge`; D10 `fio`).

Metrics hygiene, from the field design: explicit names per workload (a disk-write
p99 is not a request p99); every externally-written workload line carries a `ts`,
and a line older than ~2 windows is treated as missing so a stalled workload
cannot repeat its last good value; a tail can only emit keys in `TENANT_METRICS`,
so a bad line cannot inject arbitrary fields into a window.

## 2. The verdict statistic, and pooled-request p99

The verdict statistic for `p99_us` goals is computed from the request histogram
(`latency_hist`) recorded per window. For metrics with no histogram (D10's
`wr_p99_us`, from fio), the scorer falls back to the window mean of the per-window
p99 — the default path for non-hist metrics, the same statistic qualification uses.

Qualification additionally reports a **pooled-request p99**: the p99 over all
requests in a segment, pooled across windows, as opposed to the per-window p99s
that the scorer uses. Both are quoted where a qualification or hand check reports
a loss; they can differ noticeably under intermittent faults. Example (decision
27): D6's 512 MiB hand check lost 49% on window p99 and 54.9% on pooled-request
p99 (1,176 → 1,822 µs).

## 3. Noise floors per testbed

- Clean and fixed segments stayed within about 2% on the najam-1 recordings
  (decision 26, facts, item 2).
- Across 2,592 windows of N1, G1, D4 and D1 qualification on madhav-1
  (Dec 4–5), no window was above 1.5× its run's median (decision 25) — against
  A/A swings of about 10% in the Session 4b recordings, which predate guest clock
  sync, the 8-window post-reset skip and within-reset qualification, and reflect
  the earlier, noisier testbed regime. The 4b recordings stay on their results
  branch and are reported as that earlier regime (decision 25, item 5).
- D6's hand checks measured 4.8% clean noise (decision 27).
- Within-episode onset noise is treated separately in section 5: the first
  ~48 windows after injection are not a noise floor, they are excluded.

## 4. What a final episode measures

Each episode scores one run of one tuner on one scenario on one testbed. The
fault is injected right after the reset (`testbed.prepare`). The episode then
discards the first 48 windows (`--skip-windows 48`), measures a 12-window
baseline, gives the tuner a 30-minute budget, and scores the goal metric's change
against the do-nothing baseline for the same scenario, with a guard on each
watched metric and on fairness.

## 5. Onset finding

Faults are not steady at first. From the 680-window D2 recording (decision 26,
facts): t1 p99 ran at 2–3× its settled level in windows 18–25 and 36–41 after
injection, then stayed within a few percent apart from one stretch near window
140 at about +19%. In TR1's qualification the faulted level was raised for about
the first 12 faulted windows (12–30 after injection) in 4 of 6 resets. X1's
repeating spike lands about 25 windows after injection.

This is why every final episode waits 48 windows after injection before its
baseline (decision 26, item 1): the latest onset burst seen is window 41, and
48 covers it with margin. What is not verified (decision 26, item 7): that 48
windows covers the held-out faults' onsets — by design they were not examined
before the freeze — and how soon the agent's first experiment starts, since no
LLM episode had run on a testbed when the entry was written.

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

D6's fault is the intermittent-stall case recorded in decision 27: per-repeat
maxima are 144 ms, 41 ms and 53 ms against baseline medians near 2 ms, and the two
halves of a faulted segment can differ by an order of magnitude. D10 shows the
same shape at smaller size (max 440 µs vs a 48 µs baseline). Median-based readings
understate both; the report quotes them alongside the maxima for that reason.

## 6. The false A/A verdict

A no-op A/A change in the D2 recording (windows 26–37, inside the old 20-window
skip) was judged "improved" by the verdict, because one of its old blocks hit a
burst (decision 26, facts, item 3). This is the concrete failure that motivated
moving the skip to 48 and scoring experiments only on settled windows.

## 7. How the finals verdicts are calibrated

Calibrated per goal and per testbed from recordings of the healthy state
(`--idle-windows 680 --skip-windows 8`, stride T/3 where needed, decision 25).
Verdict: baseline-scaled ratio at block length 3 (12-window experiments). Each
goal gets its own calibration file (`testbeds/<testbed>/calibration-<metric>.json`,
block length 3, stride T/3, skip 8, same settings as #65):

- `t1.p99_us`: from each testbed's N1 recording.
- `t1.wr_p999_us` (D10): from the `n1-fio` no-fault recording on najam-1.
- `t1.rps` (D12): from the `n1-kvhigh` recording, made with the same load rate
  D12 qualified with (decision 29, item 1).
- `t1.p50_us` (D11): on madhav-1 from its N1 and X1 recordings; built only if a
  later D11 attempt qualifies (decision 29, item 2). Its measured false-positive
  rate is about 0.9% per side (109 ratios per state at block length 3, stride
  T/3, checked Dec 15).

A scenario whose state has no recording on its testbed does not run in the
finals (decision 29, item 4). Each new file's false-positive rate is reported; if
it is above 3% per side, Najam decides before the finals whether that scenario
runs (decision 29, item 5).

## 8. Condition 1 (false-positive rate)

Calibrated on the N1 recording at block length 3 with the baseline-scaled ratio,
with the onset excluded (decision 26, facts, item 4):

- rotated-fold false positives: 1.8%
- A/A: 0 of 6
- faulted vs faulted: 10.0% (D2) and 3.4% (TR1) on qualification segments that
  include the onset; **2.8% on D2's settled windows** (after window 61)
- at block length 6 the settled figure is 6.1%

The 2.8% settled figure meets condition 1's 3% per-side bound narrowly. This
margin is thin and is stated as such in the report (decision 26, item 6).

## 9. Power on the real fixes

Condition 2 assumes a real fix; the dev fixes now measure about 34–38% (decision
25, item 3 — the size is stated next to the power here). At block length 3,
calibrated on the N1 recording, on D2's and TR1's real fixes of about 35%
(decision 26, facts, item 4):

- D2:  power ≈ 85%
- TR1: power ≈ 67%

Smaller fixes are harder to detect, so these are optimistic for smaller effects
(decision 25, item 3).

## 10. Loss after window 48 for already-qualified scenarios

Decision 26 item 5 requires the report to give each already-qualified scenario's
loss after window 48, from the do-nothing baseline's final episodes (on the
faulted box from window 48 on) against the scenario's clean level from
qualification. The do-nothing faulted levels are in section 5's table; each clean
level comes from the scenario's qualification on its testbed (held with the
qualification results in the results branches). Where a qualification's loss is
quoted, it is computed on the same settled windows (window ≥ 48 after injection)
as the finals measure.

## 11. Finals episodes failed on credit

Per decision 30: on najam-1 the Anthropic Console organization's prepaid credit
ran out at 10:06 UTC Dec 17, as the held-out finals started. All 24 dev LLM
episodes before it completed. Every hyperion and one_shot_llm held-out episode
after it (28 runs: D5, D9, D10 at 3 repeats, N4 at 5) ended `llm_error` / "credit
balance is too low". The five non-LLM baselines are unaffected (70 held-out
episodes). A credit-balance error is an infrastructure failure: the grader marks
it `infra_failure` and it is listed for re-run, not graded. The re-runs use the
same flags, the same code (d9d07f3 on najam-1) and the same calibration; credit is
checked with a one-token request before a re-run starts. The report lists every
failed attempt with its error and time, and grades only the re-runs.
