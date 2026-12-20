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
| t1 (D10 only) | fio buffered writes (`rw=write bs=4k ioengine=psync fsync=32 --time_based`, 1G file) | `wr_mbps`, `wr_p50_us`, `wr_p99_us`, `wr_p999_us` | buffered, not direct I/O — direct I/O makes the dirty-page fault invisible; `wr_p999_us` is fio's `write.clat_ns` 99.9th percentile (completion latency, in µs; `workloads.sh` records it from fio's clat percentiles, not `write.lat`) and it is the D10 goal metric — a tight writeback limit moves wr_p999 +50-68% while wr_p99 moves only ~7% (workloads.sh header) |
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
`wr_p999_us`, from fio), the scorer falls back to the window mean of the
per-window p999 — the default path for non-hist metrics, the same statistic
qualification uses.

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
baseline, and gives the tuner a 30-minute budget. The score comes from
experiments run inside the episode itself: the harness alternates the old and new
settings on a block-by-block basis (`harness._alternate`, design
`interleaved_b3`), it is not a comparison against the do-nothing episodes. The
do-nothing episodes exist to measure the fault's own level (section 5). Guards
watch each watched metric and fairness.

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

The finals' own do-nothing episodes are consistent with the onset finding.
Method: for each do-nothing episode the baseline is the median of its first 12
recorded windows and the settled level is the median of its recorded windows
numbered 49 or higher (`backend.jsonl`, per-window goal metric) — the same
post-onset cut the scorer applies; the per-scenario figure is the median of
those per-repeat medians across repeats. (Separately, the episode scorer
discards the first 48 windows and measures its own 12-window baseline for
scoring, section 4 — the first-12-recorded split is the simpler window onto
settling used in this table.)

| scenario | goal | baseline (first 12 recorded), µs | settled (windows ≥49), µs | onset behaviour |
|---|---|---|---|---|
| D2  | t1.p99_us     | 1605.3 | 1580.3 | steady after the early windows |
| TR1 | t1.p99_us     | 1663.2 | 1704.3 | steady after the early windows |
| N2  | t1.p99_us     | 1,766,682 | 1,190,369 | very large fault; the level falls from onset into settled |
| D6  | t1.p99_us     | 1351.6 | 1476.6 | every repeat has a 1.4 to 1.5 s stall window within its first two recorded windows; medians understate it |
| D5  | t1.p99_us     | 3103.9 | 2830.5 | steady after the early windows |
| D9  | t1.p99_us     | 1896.2 | 1925.4 | steady after the early windows |
| D10 | t1.wr_p999_us | 43.26  | 45.82  | intermittent; per-repeat maxima 281 / 440 / 449 µs |
| N4  | t1.p99_us     | 1058.5 | 1062.7 | no measurable movement |
| D7  | t1.p99_us     | 1318.5 | 1311.0 | steady after the early windows; madhav-1 finals, 3 repeats |
| N3  | t1.p99_us     | 2891.9 | 2927.8 | steady after the early windows; madhav-1 finals, 5 repeats |

D7 and N3 ran on madhav-1 (`results/finals-madhav1`); every other row is
najam-1 (`results/finals-najam1`).

D6's fault is the intermittent-stall case recorded in decision 27, and the
finals recordings show it directly: each repeat's worst window (1.41 to 1.49 s)
lands within its first two recorded windows. The 144 / 41 / 53 ms maxima quoted in
decision 27 are that entry's earlier hand checks, not the finals recordings. D10
shows the same shape at smaller size (449 µs vs a 43 µs baseline). Median-based
readings understate both; the report quotes them alongside the maxima for that
reason.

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

- `t1.p99_us`: from each testbed's N1 recording. On madhav-1 the p99 file
carries two states: healthy (from the Session 6 N1 recording; covers N1, N3,
D7) and rare_spike (from the Session 6 X1 recording; covers X1, D1).
- `t1.wr_p999_us` (D10): from the `n1-fio` no-fault recording on najam-1.

D11 (`t1.p50_us`) and D12 (`t1.rps`) were cut at the freeze and never ran in the
finals (decision 28 amendment, #75); their calibration files were never built.
The measured false-positive rates quoted below are from the finals' p99 files
(#73), not from a D11 p50 file.

A scenario whose state has no recording on its testbed does not run in the
finals (decision 29, item 4). Each new file's false-positive rate is reported; if
it is above 3% per side, Najam decides before the finals whether that scenario
runs (decision 29, item 5).

## 8. Condition 1 (false-positive rate)

Condition 1 is checked on the calibration files the finals actually used (#73):
every state in `calibration-p99.json` and `calibration-wr_p999_us.json` carries
109 ratios (interleaved_b3; 131 before_after_w6) from 680 measured windows, with
false positives of 0.8 to 0.9% per side — inside decision 29's 3% bound. On
madhav-1 the p99 file's two states meet the same shape: healthy and rare_spike
each carry 109 ratios (interleaved_b3; 131 before_after_w6) from 680 measured
windows — the same 0.8 to 0.9% false-positive bound per side.

The pre-finals history on the D2/TR1 recordings (decision 26, facts, item 4;
these predate the finals files and the earlier, noisier regime): rotated-fold
false positives 1.8%; A/A 0 of 6; faulted vs faulted 10.0% (D2) and 3.4% (TR1)
on qualification segments that include the onset; **2.8% on D2's settled windows**
(after window 61); at block length 6 the settled figure is 6.1%.

The 2.8% settled figure was the one checked against condition 1's 3% per-side
bound, and it met it narrowly. This margin is thin and is stated as such in the
report (decision 26, item 6).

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
faulted box, past the 48-window skip) against the scenario's clean level from
qualification. Method: the faulted level is the do-nothing episode's settled
level from section 5 (median of recorded windows ≥49 per repeat, median across
repeats); the clean level is the pooled clean-segment level from the scenario's
qualification on its testbed (held with the qualification results in the results
branches). Loss = faulted ÷ clean − 1.

| scenario | testbed | faulted do-nothing level, settled (µs) | clean level (µs) | loss |
|---|---|---|---|---|
| D2  | najam-1  | 1580.3    | 1093.2 | +44.6% |
| TR1 | najam-1  | 1704.3    | 1073.3 | +58.8% |
| N2  | najam-1  | 1,190,369 | 1075.1 | ×1107 (+110,623%) |
| D5  | najam-1  | 2830.5    | 1098.5 | +157.7% |
| D9  | najam-1  | 1925.4    | 1073.3 | +79.4% |
| D10 | najam-1  | 45.82     | 34.28  | +33.7% |
| N4  | najam-1  | 1062.7    | 1087.7 | −2.3% |
| D7  | madhav-1 | 1311.0    | 1096.7 | +19.5% |
| N3  | madhav-1 | 2927.8    | 1104.0 | +165.2% |

Clean levels come from the qualification results branches (najam-1:
`results/session7-najam1`; madhav-1: `results/session7-madhav1`, D7 attempt 3 and
N3 attempt 1). D6's loss is not tabulated: its intermittent stalls are covered in
section 5 and decision 27.

## 11. Finals episodes failed on credit

Per decision 30: on najam-1 the Anthropic Console organization's prepaid credit
ran out at 10:06 UTC Dec 17, as the held-out finals started. All 24 dev LLM
episodes before it completed. Every hyperion and one_shot_llm held-out episode
after it (28 runs: D5, D9, D10 at 3 repeats, N4 at 5) ended `llm_error` / "credit
balance is too low". The five non-LLM baselines are unaffected (70 held-out
episodes). A credit-balance error is an infrastructure failure: the grader marks
it `infra_failure` and it is listed for re-run, not graded. The re-runs use the
same flags, the same code (d9d07f3 on najam-1; madhav-1 reports against 1f49acb —
d9d07f3 plus #78's grader.py change marking credit-balance errors as infra
failures, nothing else grading-relevant) and the same calibration; credit is
checked with a one-token request before a re-run starts. All 28 re-runs (D5, D9
and D10 at 3 repeats and N4 at 5, for hyperion and one_shot_llm) are on
`results/finals-najam1-rerun`. The report lists every failed attempt with its
error and time, and grades only the re-runs.

On madhav-1 the credit failure hit only D7's held-out LLM episodes — exactly
four: hyperion r0/r1 and one_shot_llm r0/r1 (bench-20261218-050346, Dec 18),
each `llm_error` with the Anthropic credit-balance error. They were graded
before #78 added the infra-failure classification, so none carries an
`infra_failure` mark; the loss was the testbed's credit balance, not the
episode. N3's LLM episodes did not fail — every run in its bench reported.
`results/finals-madhav1` re-ran the four D7 episodes on 1f49acb
(bench-20261218-211540, Dec 18); all four reported, and those rows supersede
the failed ones.
