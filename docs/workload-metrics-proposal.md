# Workload metrics for D8, D10, G2 — field design proposal

Owner: Nathan (measurement). Consumers asked for a yes before anything lands: Najam (agent/backend), Hamza (scenarios/scoring), Madhav (testbeds/injectors).

## Problem

The collector can only observe the memcached loadgen in t1. Three scenarios need other workloads measured per 5 s window:

| Scenario | Workload | Needed metric | Current goal metric in YAML |
|---|---|---|---|
| D8 | iperf3 network transfer (t3) | `net_gbps` | t1 `rps` (unchanged — D8's fault is in t1's socket buffers; iperf3 is the neighbor, see "traps") |
| D10 | fio write log (t1) | `wr_mbps`, `wr_p50_us`, `wr_p99_us` | currently `p99_us` — proposes `wr_p99_us` |
| G2 | stress-ng batch compute (t2) | `batch_ops_s` | currently `throughput` — proposes `batch_ops_s` |

## Proposed fields (additive, optional on every model)

New `TenantMetrics` fields, all `float | None = None`, added to `TENANT_METRICS`:

- `net_gbps` — iperf3 received throughput for the network-transfer tenant
- `batch_ops_s` — stress-ng bogo ops/s (relative measure; same-machine comparisons only — state this wherever G2 is reported)
- `wr_mbps`, `wr_p50_us`, `wr_p99_us` — fio write bandwidth and write-latency percentiles

Why explicit names instead of overloading `p99_us`/`throughput`: a disk-write p99 is not a request p99; putting it in `p99_us` silently changes the unit of the agent's headline metric per scenario. Explicit names also flow into `TENANT_METRICS`, which makes them agent-queryable (`query_timeseries`) and noise-floor-eligible automatically, per decision 11's design.

Old recordings and old windows deserialize unchanged (fields absent → `None`, `exclude_none` keeps files clean).

## Fixed start commands

One JSONL line per completed run, appended by the workload itself; the collector tails the last complete line each window (same contract as the loadgen tail, which is unchanged).

- **iperf3**: server `iperf3 -s` in t3; client on host pinned to reserved CPU 0 via systemd-run (`hyperion-iperf3` unit), looping `iperf3 -c <t3-ip> -t 5 -J`, emitting `{"net_gbps": .end.sum_received.bits_per_second / 1e9}` to `/var/lib/hyperion-iperf3/iperf3.jsonl`.
- **fio** (D10 t1, instead of memcached): append-style write log, `rw=write bs=4k ioengine=psync iodepth=1 fsync=4 size=1G filesize=1G runtime=5 --time_based`, JSON output parsed with jq into `wr_mbps` (bw_bytes/1 MiB) + `write.lat.percentile` p50/p99 to `/run/hyperion/workload.jsonl` inside the guest.
- **stress-ng** (G2 t2): `--cpu 1 --cpu-method matrixprod --timeout 5 --metrics-brief` looped, "bogo ops/s (real time)" parsed into `batch_ops_s` at the same guest path.

`scripts/testbed/workloads.sh` carries these as `start_fio`, `start_stressng`, `start_iperf3_server`, `start_iperf3_client`, `stop_workloads`. Guest paths read through qemu-guest-agent, so `GUEST_READ_ROOTS`/`GUEST_WRITE_ROOTS` gain `/run/hyperion/`.

Collector change: `Collector(backend, tails: dict[str, tail], latency_tenant)` — one tail per tenant, each exposing `latest() -> dict | None`. `LoadgenTail` is unchanged; new `GuestTail` reads via the guest agent. Tail records keep only keys in `TENANT_METRICS`, so a bad line can never inject arbitrary fields into `WindowMetrics`.

## Also in the PR (needs your eyes)

1. `d10.yaml` goal metric `p99_us` → `wr_p99_us`; `g2.yaml` `throughput` → `batch_ops_s` (Hamza — one line each, please confirm).
2. **The `throughput = cpu_pct` fabrication is removed.** Every non-latency tenant's `throughput` was literally a copy of its CPU%. Nothing grades on t2/t3 `throughput` today except G2, whose metric becomes `batch_ops_s`, but flag anything that assumed it (harness summaries, guard) — the field now only appears when a real workload provides it.
3. `--loadgen-file` becomes optional (D10 has no memcached loadgen on the host). New repeatable flags: `--tail tenant=host_path`, `--guest-tail tenant=guest_path`.

## Traps designed around (and why reviewers should care)

- **fio must stay buffered.** `scripts/testbed/measure_overhead.sh` uses `--direct=1`; with direct I/O the D10 dirty-page fault is completely invisible (no page cache). The D10 load uses buffered writes with periodic fsync so dirty-ratio limits actually bite.
- **In D8, `net_gbps` will NOT drop under the fault.** The fault is tiny socket buffers in t1; the iperf3 stream lives in t3 and never touches them. D8's diagnosis signal is t1 `rps`; `net_gbps` is the fairness witness and neighbor realism. Expecting it to drop is the most likely false-alarm review comment.
- **G2's number is "bogo".** stress-ng ops/s is a relative index, only meaningful same-machine. Fine for a goal metric; must be labeled as such in the report.
- **No `latency_hist` for D10.** fio has no request histogram; `qualify` falls back to window means for `wr_p99_us` (its default path when hists are absent). Confirm that's the intended statistic for the disk goal (decision: yes — window mean of per-window p99, consistent with how other non-hist metrics are treated).

## Not in this PR (follow-up wiring after yes)

- Which workloads reset/episode start per scenario (reset.sh is Madhav's, scenario schema is Hamza's — propose a per-scenario `workloads:` list, e.g. D10 = [fio@t1], D8 = [loadgen@host, iperf3@t3], G2 = [loadgen@host, stress-ng@t2, iperf3@t3]).
- Injectors d8.sh / d10.sh (Madhav).
- One hardware sanity pass for fio sizing (is 1G file + fsync=4 enough writeback pressure to expose dirty_ratio=80?) before the Dec 3-4 qualification runs.

## Verification so far

- 349 tests pass (9 new: field validation, GuestTail line/rotation semantics, per-tenant merge, hist-on-latency-tenant regression, scenario goal metrics, old-recording deserialization). Loop bodies executed locally with stubbed fio/stress-ng/iperf3 emitting exactly the JSONL shapes above.
- ruff/mypy: no new findings on touched files (43/103 pre-existing repo-wide, unchanged).

## Asks

1. Najam: yes on field names + `GUEST_READ_ROOTS` addition + tails dict change to `Collector` (shared with your backend interface).
2. Hamza: yes on the two scenario metric renames + `wr_p99_us` as the qualified statistic for D10.
3. Madhav: yes on the workload start commands (and a slot to sanity-run fio on hardware before Dec 3-4).
