#!/usr/bin/env python3
"""Simulation grid behind the choice of experiment length (docs/verdict-stats-design.md, revision 4).

Run from the repo root:  uv run python scripts/verdict_grid_sim.py [--only data,main,stride,sens,harness,cost] [--reps N]
Needs numpy and git (the recorded data comes from the results branches via `git show`). About 5 minutes on 16 cores.

Model. Each window holds 12,500 requests, drawn as a multinomial over the load generator's 1% latency buckets
(scripts/verdict_stats_sim.py has the base model and its check against the one recorded episode). Base service times are
lognormal (log SD 0.35). A stall episode slows a fraction f of a window's requests by a factor k. A state is the base
median plus the stall frequency, f and k. States are healthy (no stalls), rare-spike (D2-like) and bursty (D4-like).

The experiment is the runner's ABBA design with blocks of b windows (old b, new 2b, old b) and a washout of the first
window of every segment, judged by the request-level p99 with the per-state rank rule: improved if contrast / baseline
spread exceeds the largest of m ratios from no-change pieces. Pieces are cut from one no-change stretch with stride s,
each with its own 12 preceding windows as the baseline, as hyperion calibrate does. The baseline spread is computed from
the 12 baseline window p99s, as a percent of their mean, three ways: SD, MAD x 1.4826, and the median absolute
window-to-window difference. A floor of 0.1% keeps a quantised, constant baseline from giving a zero spread.

Fix types, each hitting a true reduction X of the long-run p99 of the state (the p99 of 800 pooled windows):
  stalls_removed: the new arm has no stalls, and its base latency is shifted so that its p99 is (1 - X) of the state's;
  uniform: the stalls stay and every latency is scaled by (1 - X);
  partial: half the stalls, with a base shift that reaches (1 - X).

Every number carries a Monte Carlo standard error: the SD across repetitions (each with its own random calibration, so the
calibration's randomness is included) divided by the square root of the repetitions.
"""

import argparse
import concurrent.futures as cf
import json
import math
import subprocess
import sys
import time
import zlib
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verdict_stats_sim import (
    BUCKETS,
    LOG_GROWTH,
    REQUESTS,
    lognormal_probs,
    quantile_counts,
    shift,
)

BASELINE = 12
SPREADS = ("sd", "mad", "mdiff", "raw")
SPREAD_FLOOR = 0.1
EFFECTS = (20, 30, 40, 50, 60)
BLOCKS = (3, 6, 9, 12)
STALL_FIELDS = ("f_med", "f_sig", "f_lo", "f_hi", "k_med", "k_sig", "k_lo", "k_hi")

STATE_PARAMS = {
    "healthy": {"median": 600.0, "p": 0.0, "f": (0.015, 0.8, 0.002, 0.2), "k": (8.0, 0.6, 2.0, 40.0), "rho": 0.0},
    "rare-spike": {"median": 766.0, "p": 0.12, "f": (0.015, 0.8, 0.002, 0.2), "k": (8.0, 0.6, 2.0, 40.0), "rho": 0.0},
    "bursty": {"median": 900.0, "p": 0.30, "f": (0.08, 0.6, 0.01, 0.4), "k": (5.0, 0.5, 1.5, 20.0), "rho": 0.0},
}

_BASE_CACHE: dict[float, np.ndarray] = {}


def base_probs(median):
    if median not in _BASE_CACHE:
        _BASE_CACHE[median] = lognormal_probs(median, 0.35)
    return _BASE_CACHE[median]


def gen_windows(rng, n, prm, shift_buckets=0.0, stall_scale=1.0):
    """n windows of request counts for a state. stall_scale multiplies the stall frequency; prm['rho'] > 0 makes stalls
    persist across windows (a Markov chain with the same long-run frequency)."""
    base = base_probs(prm["median"])
    if shift_buckets:
        base = shift(base, shift_buckets)
    p = prm["p"] * stall_scale
    if p <= 0:
        stalled = np.zeros(n, dtype=bool)
    elif prm["rho"] > 0:
        stay, enter = prm["rho"], p * (1 - prm["rho"]) / (1 - p)
        stalled = np.zeros(n, dtype=bool)
        on = rng.random() < p
        for i in range(n):
            stalled[i] = on
            on = rng.random() < (stay if on else enter)
    else:
        stalled = rng.random(n) < p
    counts = np.empty((n, BUCKETS), dtype=np.int32)
    plain = np.flatnonzero(~stalled)
    if len(plain):
        counts[plain] = rng.multinomial(REQUESTS, base, size=len(plain))
    fm, fs, flo, fhi = prm["f"]
    km, ks, klo, khi = prm["k"]
    for i in np.flatnonzero(stalled):
        f = min(max(fm * math.exp(fs * rng.normal()), flo), fhi)
        k = min(max(km * math.exp(ks * rng.normal()), klo), khi)
        mix = (1 - f) * base + f * shift(base, math.log(k) / LOG_GROWTH)
        counts[i] = rng.multinomial(REQUESTS, mix / mix.sum())
    return counts


def pooled_p99(prm, stall_scale, seed=7, windows=800):
    rng = np.random.default_rng(seed)
    return quantile_counts(gen_windows(rng, windows, prm, 0.0, stall_scale).sum(axis=0), 0.99)


def fix_shifts(prm, effect):
    """Bucket shifts for each fix type that reach a true p99 reduction of `effect` (a fraction) of the state's long-run p99."""
    target = (1 - effect) * pooled_p99(prm, 1.0)
    out = {"uniform": math.log(1 - effect) / LOG_GROWTH}
    if prm["p"] > 0:
        out["stalls_removed"] = (math.log(target / pooled_p99(prm, 0.0))) / LOG_GROWTH
        out["partial"] = (math.log(target / pooled_p99(prm, 0.5))) / LOG_GROWTH
    return out


def layout(b):
    old = np.array([i for lo, hi in ((0, b), (3 * b, 4 * b)) for i in range(lo + 1, hi)])
    new = np.arange(b + 1, 3 * b)
    return 4 * b, old, new


def spreads(wp):
    mean = wp.mean()
    sd = wp.std(ddof=1) / mean * 100
    mad = 1.4826 * np.median(np.abs(wp - np.median(wp))) / mean * 100
    mdiff = np.median(np.abs(np.diff(wp))) / mean * 100
    return np.array([max(sd, SPREAD_FLOOR), max(mad, SPREAD_FLOOR), max(mdiff, SPREAD_FLOOR), 1.0])


def contrast(exp, old, new):
    o = quantile_counts(exp[old].sum(axis=0), 0.99)
    n = quantile_counts(exp[new].sum(axis=0), 0.99)
    return -(n - o) / o * 100.0


def calibration_ratios(rng, prm, b, m, stride):
    T, old, new = layout(b)
    length = BASELINE + (m - 1) * stride + T
    stretch = gen_windows(rng, length, prm)
    wp = quantile_counts(stretch, 0.99)
    ratios = np.empty((m, len(SPREADS)))
    for j in range(m):
        s = j * stride
        ratios[j] = contrast(stretch[s + BASELINE : s + BASELINE + T], old, new) / spreads(wp[s : s + BASELINE])
    return ratios


def test_experiment(rng, prm, b, shift_buckets=0.0, stall_scale=1.0):
    T, old, new = layout(b)
    baseline = gen_windows(rng, BASELINE, prm)
    exp = np.empty((T, BUCKETS), dtype=np.int32)
    old_idx = np.r_[0:b, 3 * b : 4 * b]
    exp[old_idx] = gen_windows(rng, 2 * b, prm)
    exp[b : 3 * b] = gen_windows(rng, 2 * b, prm, shift_buckets, stall_scale)
    return contrast(exp, old, new), spreads(quantile_counts(baseline, 0.99))


def run_task(task):
    """One (state, block length) cell of the grid: R repetitions, each with its own random calibration. Returns
    {(kind, effect, spread, m, stride): array of per-repetition rates}."""
    rng = np.random.default_rng(task["seed"])
    prm, b, ms, strides = task["prm"], task["b"], task["ms"], task["strides"]
    reps, n_t, fixes, effects = task["reps"], task["tests"], task["fixes"], task["effects"]
    shifts = {x: fix_shifts(prm, x / 100) for x in effects}
    results: dict = {}
    for _ in range(reps):
        for stride in strides:
            ratios = calibration_ratios(rng, prm, b, max(ms), stride)
            thr = {(si, m): ratios[:m, si].max() for si in range(len(SPREADS)) for m in ms}
            cells = [("none", 0)] + [(f, x) for f in fixes for x in effects if f in shifts[x]]
            for kind, x in cells:
                hits = {(si, m): 0 for si in range(len(SPREADS)) for m in ms}
                for _ in range(n_t):
                    if kind == "none":
                        e, sp = test_experiment(rng, prm, b)
                    elif kind == "stalls_removed":
                        e, sp = test_experiment(rng, prm, b, shifts[x][kind], 0.0)
                    elif kind == "partial":
                        e, sp = test_experiment(rng, prm, b, shifts[x][kind], 0.5)
                    else:
                        e, sp = test_experiment(rng, prm, b, shifts[x][kind], 1.0)
                    for si in range(len(SPREADS)):
                        for m in ms:
                            hits[(si, m)] += e / sp[si] > thr[(si, m)]
                for (si, m), h in hits.items():
                    results.setdefault((kind, x, SPREADS[si], m, stride), []).append(h / n_t)
    return {k: np.array(v) for k, v in results.items()}


def harness_task(task):
    """Precision of the harness alternate scoring's effect estimate: new old old new with blocks of w/4 windows."""
    rng = np.random.default_rng(task["seed"])
    prm, windows, n = task["prm"], task["windows"], task["n"]
    block = windows // 4
    out = {}
    shifts = fix_shifts(prm, 0.5)
    for kind in task["fixes"]:
        if kind not in shifts:
            continue
        scale = {"uniform": 1.0, "stalls_removed": 0.0, "partial": 0.5}[kind]
        est = np.empty(n)
        for i in range(n):
            new = np.r_[0:block, 3 * block : 4 * block]
            old = np.arange(block, 3 * block)
            exp = np.empty((windows, BUCKETS), dtype=np.int32)
            exp[new] = gen_windows(rng, 2 * block, prm, shifts[kind], scale)
            exp[old] = gen_windows(rng, 2 * block, prm)
            keep_new = np.r_[1:block, 3 * block + 1 : 4 * block]
            keep_old = np.arange(block + 1, 3 * block)
            o = quantile_counts(exp[keep_old].sum(axis=0), 0.99)
            nw = quantile_counts(exp[keep_new].sum(axis=0), 0.99)
            est[i] = -(nw - o) / o * 100.0
        out[kind] = est
    return out


BASELINE_LENGTHS = (12, 24, 36)


def spread_sd(wp):
    return max(wp.std(ddof=1) / wp.mean() * 100, SPREAD_FLOOR)


def experiment_with_baseline(rng, prm, b, baseline_windows, shift_buckets=0.0, stall_scale=1.0):
    """Contrast of one test experiment and the window p99s of its baseline of the given length."""
    T, old, new = layout(b)
    baseline = gen_windows(rng, baseline_windows, prm)
    exp = np.empty((T, BUCKETS), dtype=np.int32)
    exp[np.r_[0:b, 3 * b : 4 * b]] = gen_windows(rng, 2 * b, prm)
    exp[b : 3 * b] = gen_windows(rng, 2 * b, prm, shift_buckets, stall_scale)
    return contrast(exp, old, new), quantile_counts(baseline, 0.99)


def baseline_task(task):
    """The baseline-scaled ratio with a baseline of 12, 24 or 36 windows, against the raw contrast. The calibration pieces
    use the baseline windows immediately before them (as hyperion calibrate does); a test experiment has one baseline,
    measured once at the start of its episode after the skip."""
    rng = np.random.default_rng(task["seed"])
    prm, b, m = task["prm"], task["b"], 39
    T, old, new = layout(b)
    longest = max(BASELINE_LENGTHS)
    shifts = {x: fix_shifts(prm, x / 100) for x in task["effects"]}
    results: dict = {}
    for _ in range(task["reps"]):
        stretch = gen_windows(rng, longest + (m - 1) * T + T, prm)
        wp = quantile_counts(stretch, 0.99)
        cal = {("sd", bl): [] for bl in BASELINE_LENGTHS}
        cal[("raw", 0)] = []
        for j in range(m):
            off = longest + j * T
            e = contrast(stretch[off : off + T], old, new)
            for bl in BASELINE_LENGTHS:
                cal[("sd", bl)].append(e / spread_sd(wp[off - bl : off]))
            cal[("raw", 0)].append(e)
        thr = {k: max(v) for k, v in cal.items()}
        cells = [("none", 0)] + [(f, x) for f in task["fixes"] for x in task["effects"]]
        for kind, x in cells:
            hits = {k: 0 for k in thr}
            for _ in range(task["tests"]):
                if kind == "none":
                    e, bwp = experiment_with_baseline(rng, prm, b, longest)
                elif kind == "stalls_removed":
                    e, bwp = experiment_with_baseline(rng, prm, b, longest, shifts[x][kind], 0.0)
                else:
                    e, bwp = experiment_with_baseline(rng, prm, b, longest, shifts[x][kind], 1.0)
                for bl in BASELINE_LENGTHS:
                    hits[("sd", bl)] += e / spread_sd(bwp[-bl:]) > thr[("sd", bl)]
                hits[("raw", 0)] += e > thr[("raw", 0)]
            for k, h in hits.items():
                results.setdefault((kind, x, k), []).append(h / task["tests"])
    return {k: np.array(v) for k, v in results.items()}


def baseline_grid(reps, tests):
    tasks = []
    for name in ("rare-spike", "bursty"):
        for b in BLOCKS:
            tasks.append(((name, b), {"prm": STATE_PARAMS[name], "b": b, "reps": reps, "tests": tests,
                                      "fixes": ("uniform", "stalls_removed"), "effects": EFFECTS, "seed": seed_for("baseline", name, b)}))
    res = {}
    with cf.ProcessPoolExecutor() as pool:
        futures = {pool.submit(baseline_task, t): key for key, t in tasks}
        for fut in cf.as_completed(futures):
            res[futures[fut]] = fut.result()
    labels = [("sd", 12, "ratio, 12-window baseline"), ("sd", 24, "ratio, 24-window baseline"), ("sd", 36, "ratio, 36-window baseline"), ("raw", 0, "raw contrast")]
    for fix in ("uniform", "stalls_removed"):
        for x in (40, 50, 60):
            rows = []
            for name in ("rare-spike", "bursty"):
                for kind, bl, label in labels:
                    rows.append([name, label] + [fmt(res[(name, b)].get((fix, x, (kind, bl)))) for b in BLOCKS])
            table(f"Exploratory: power (%), fix type {fix}, true reduction {x}%, m = 39, stride T", ["state", "scale"] + [f"b={b} ({4 * b} windows)" for b in BLOCKS], rows)
    rows = []
    for name in ("rare-spike", "bursty"):
        for kind, bl, label in labels:
            rows.append([name, label] + [fmt(res[(name, b)].get(("none", 0, (kind, bl))), digits=1) for b in BLOCKS])
    table("Exploratory: false positives with no change (%), m = 39; the target is 2.5", ["state", "scale"] + [f"b={b}" for b in BLOCKS], rows)
    rows = []
    for bl in BASELINE_LENGTHS:
        extra = (bl - 12) * 5
        rows.append([f"{bl} windows", f"{bl * 5 / 60:.0f}", f"{extra / 60:.0f}", f"{(bl - 12) * 5 / 1800 * 100:.1f}%"])
    table("Exploratory: cost of a longer baseline per episode (5 s windows)", ["baseline", "minutes", "extra minutes against 12 windows", "extra share of the 30-minute cap"], rows)


def seed_for(*parts):
    return zlib.crc32(repr(parts).encode()) % (2**31)


def fmt(arr, scale=100.0, digits=0):
    if arr is None:
        return "n/a"
    reps = len(arr)
    return f"{scale * arr.mean():.{digits}f} ±{scale * arr.std(ddof=1) / math.sqrt(reps):.{digits}f}"


def table(title, header, rows):
    print(f"\n### {title}\n")
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    for r in rows:
        print("| " + " | ".join(str(c) for c in r) + " |")


# --- real data (part A) ---------------------------------------------------------------------------------------------

DATA_BRANCHES = {
    "session3": "origin/results/session3-20261128",
    "session4": "origin/results/session4-20261129",
}


def git_show(branch, path):
    return subprocess.run(["git", "show", f"{branch}:{path}"], capture_output=True, text=True, check=True).stdout


def recorded_series():
    """(label, [(window number, t1 p99 us)]) for every recording on the results branches that has windows."""
    out = []
    for name, branch in DATA_BRANCHES.items():
        files = subprocess.run(["git", "ls-tree", "-r", "--name-only", branch], capture_output=True, text=True, check=True).stdout.split()
        for f in files:
            if not (f.endswith("backend.jsonl") or "/evidence/" in f and f.endswith(".jsonl")):
                continue
            rows = [json.loads(line) for line in git_show(branch, f).splitlines() if line.strip()]
            wins = [r["data"] if "op" in r else r for r in rows if "op" not in r or r["op"] == "window"]
            series = [(w["window"], w["tenants"].get("t1", {}).get("p99_us")) for w in wins]
            series = [(n, p) for n, p in series if p is not None]
            if series:
                label = f"{name} {f.split('/')[-2] if 'episodes' in f else 'evidence/' + f.split('/')[-1][:-6]}"
                out.append((label, series))
    return out


def spike_table():
    rows = []
    for label, series in recorded_series():
        early = [p for n, p in series if 6 <= n <= 16]
        late = [p for n, p in series if n > 20]
        peak = max(((n, p) for n, p in series if 17 <= n <= 20), key=lambda x: x[1], default=None)
        ref = float(np.median(early)) if early else None
        rows.append([
            label[:48],
            len([1 for n, _ in series if n <= 20]),
            len(late),
            "none" if peak is None else f"{peak[1] / ref:.2f}x at window {peak[0]}",
            f"{np.median(late):.0f} us, CV {np.std(late, ddof=1) / np.mean(late) * 100:.0f}%" if len(late) > 2 else "n/a",
        ])
    table("Windows 1 to 20 after a reset: the spike at windows 17 to 20 against windows 6 to 16, and what is left after window 20",
          ["recording", "windows 1-20", "windows >20", "largest p99 in windows 17-20 / median of windows 6-16", "windows >20: median and CV"], rows)


def share_counts(values):
    core = np.median(values)
    r = np.asarray(values) / core
    return [int(np.sum(r <= 1.05)), int(np.sum((r > 1.05) & (r <= 1.9))), int(np.sum((r > 1.9) & (r <= 4))), int(np.sum(r > 4))]


def fit_task(args):
    prm, seed = args
    rng = np.random.default_rng(seed)
    p99 = quantile_counts(gen_windows(rng, 3000, prm), 0.99)
    r = p99 / np.median(p99)
    probs = np.array([np.mean(r <= 1.05), np.mean((r > 1.05) & (r <= 1.9)), np.mean((r > 1.9) & (r <= 4)), np.mean(r > 4)])
    return np.maximum(probs, 1e-4)


def fit_table():
    """Likelihood fit of the rare-spike stall model to the session 3 D2 do_nothing series (the one flat, usable recording):
    counts of windows by p99 / median in four bands, with and without the windows 1 to 20 after the reset."""
    series = dict(recorded_series())["session3 D2-do_nothing-20261128-042517"]
    allv = [p for _, p in series]
    late = [p for n, p in series if n > 20]
    obs = {"all 32 windows": share_counts(allv), f"windows > 20 only ({len(late)})": share_counts(late)}
    grid = [(p, fm, km) for p in (0.03, 0.06, 0.09, 0.12, 0.15, 0.2, 0.25) for fm in (0.006, 0.01, 0.015, 0.025, 0.04) for km in (3.0, 5.0, 8.0, 12.0, 20.0)]
    tasks = []
    for p, fm, km in grid:
        prm = {**STATE_PARAMS["rare-spike"], "p": p, "f": (fm, 0.8, 0.002, 0.2), "k": (km, 0.6, 2.0, 40.0)}
        tasks.append((prm, seed_for("fit", p, fm, km)))
    with cf.ProcessPoolExecutor() as pool:
        probs = list(pool.map(fit_task, tasks))
    rows, best_by = [], {}
    for name, counts in obs.items():
        ll = np.array([float(np.sum(np.array(counts) * np.log(pr))) for pr in probs])
        order = np.argsort(-ll)
        best = grid[order[0]]
        plausible = [grid[i] for i in range(len(grid)) if ll[i] >= ll[order[0]] - 1.92]
        ps = sorted({g[0] for g in plausible})
        rows.append([name, "/".join(map(str, counts)), f"p={best[0]}, f median={best[1]}, k median={best[2]}", f"{ll[order[0]]:.2f}", f"{ps[0]} to {ps[-1]}", len(plausible)])
        best_by[name] = best
    table("Rare-spike (D2) stall model fitted to the session 3 do_nothing series by likelihood (counts are windows with p99 / median at most 1.05, 1.05 to 1.9, 1.9 to 4, above 4)",
          ["windows used", "counts", "best fit", "log-likelihood", "stall frequency within 1.92 log-lik of best", "grid points within"], rows)
    return best_by


# --- grids ----------------------------------------------------------------------------------------------------------


def main_grid(reps, tests, refit):
    states = [("healthy", STATE_PARAMS["healthy"]), ("rare-spike", STATE_PARAMS["rare-spike"]), ("bursty", STATE_PARAMS["bursty"])]
    if refit:
        p, fm, km = refit
        states.insert(2, ("rare-spike refit", {**STATE_PARAMS["rare-spike"], "p": p, "f": (fm, 0.8, 0.002, 0.2), "k": (km, 0.6, 2.0, 40.0)}))
    tasks = []
    for name, prm in states:
        for b in BLOCKS:
            tasks.append(((name, b), {"prm": prm, "b": b, "ms": (19, 39), "strides": (4 * b,), "reps": reps, "tests": tests,
                                      "fixes": ("uniform", "stalls_removed", "partial"), "effects": EFFECTS, "seed": seed_for(name, b)}))
    return run_pool(tasks), states


def run_pool(tasks):
    out = {}
    with cf.ProcessPoolExecutor() as pool:
        futures = {pool.submit(run_task, t): key for key, t in tasks}
        for fut in cf.as_completed(futures):
            out[futures[fut]] = fut.result()
    return out


def render_main(res, states):
    names = [n for n, _ in states]
    for fix in ("uniform", "stalls_removed", "partial"):
        for x in (40, 50):
            rows = []
            for name in names:
                if fix != "uniform" and name == "healthy":
                    continue
                rows.append([name] + [fmt(res[(name, b)].get((fix, x, "sd", 39, 4 * b))) for b in BLOCKS])
            table(f"Power (% improved), fix type {fix}, true reduction {x}%, m = 39, SD spread, piece stride T", ["state"] + [f"b={b} ({4 * b} windows)" for b in BLOCKS], rows)
    rows = []
    for name in names:
        for m in (19, 39):
            rows.append([name, m] + [fmt(res[(name, b)].get(("none", 0, "sd", m, 4 * b)), digits=1) for b in BLOCKS])
    table("False positives with no change (% improved; 100/(m+1) is the target: 5.0 for m = 19, 2.5 for m = 39)", ["state", "m"] + [f"b={b}" for b in BLOCKS], rows)
    rows = []
    for name in names:
        for fix in ("uniform", "stalls_removed"):
            if fix != "uniform" and name == "healthy":
                continue
            for x in EFFECTS:
                rows.append([name, fix, x] + [fmt(res[(name, b)].get((fix, x, "sd", 39, 4 * b))) for b in BLOCKS])
    table("Power by true reduction (m = 39, SD spread)", ["state", "fix type", "reduction %"] + [f"b={b}" for b in BLOCKS], rows)
    rows = []
    for name in names:
        for fix in ("uniform", "stalls_removed", "partial"):
            if fix != "uniform" and name == "healthy":
                continue
            for b in (3, 6):
                rows.append([name, fix, f"b={b}"] + [f"{fmt(res[(name, b)].get(('none', 0, sp, 39, 4 * b)), digits=1)} / {fmt(res[(name, b)].get((fix, 50, sp, 39, 4 * b)))}" for sp in SPREADS])
    table("Spread: false positives (%) / power (%) at a 50% reduction, m = 39. 'none' ranks the raw contrast with no scaling", ["state", "fix type", "length", "SD", "MAD x 1.4826", "median abs successive difference", "none (raw contrast)"], rows)
    rows = []
    for name in names:
        for fix in ("uniform", "stalls_removed"):
            if fix != "uniform" and name == "healthy":
                continue
            for b in (3, 6, 12):
                rows.append([name, fix, f"b={b}", fmt(res[(name, b)].get((fix, 50, "sd", 19, 4 * b))), fmt(res[(name, b)].get((fix, 50, "sd", 39, 4 * b)))])
    rows_raw = []
    for name in names:
        for fix in ("uniform", "stalls_removed"):
            if fix != "uniform" and name == "healthy":
                continue
            for x in (30, 40, 50, 60):
                rows_raw.append([name, fix, x] + [fmt(res[(name, b)].get((fix, x, "raw", 39, 4 * b))) for b in BLOCKS])
    table("Raw contrast, no scaling by a baseline spread (rank rule m = 39 on the contrast itself): power by true reduction", ["state", "fix type", "reduction %"] + [f"b={b}" for b in BLOCKS], rows_raw)
    table("Calibration length: power at a 50% reduction, m = 19 against m = 39", ["state", "fix type", "length", "m = 19", "m = 39"], rows)


def stride_grid(reps, tests):
    tasks = []
    for name in ("healthy", "rare-spike", "bursty"):
        tasks.append((name, {"prm": STATE_PARAMS[name], "b": 3, "ms": (19, 39), "strides": (12, 6, 4), "reps": reps, "tests": tests,
                             "fixes": ("uniform",), "effects": (50,), "seed": seed_for("stride", name)}))
    res = run_pool(tasks)
    rows = []
    for name in ("healthy", "rare-spike", "bursty"):
        for m in (19, 39):
            for stride in (12, 6, 4):
                need = BASELINE + (m - 1) * stride + 12
                rows.append([name, m, f"{stride} (T{'' if stride == 12 else '/' + str(12 // stride)})", need, f"{need * 5 / 60:.0f}",
                             fmt(res[name].get(("none", 0, "sd", m, stride)), digits=1), fmt(res[name].get(("uniform", 50, "sd", m, stride)))])
    table("Piece stride at b = 3 (T = 12): false positives with no change against the 1/(m+1) target, and power at a 50% uniform reduction",
          ["state", "m", "stride (windows)", "stretch windows", "stretch minutes", "false positives %", "power %"], rows)


def sensitivity_grid(reps, tests):
    variants = {}
    for name in ("rare-spike", "bursty"):
        base = STATE_PARAMS[name]
        variants[(name, "as matched")] = base
        variants[(name, "half the stall frequency")] = {**base, "p": base["p"] / 2}
        variants[(name, "double the stall frequency")] = {**base, "p": min(base["p"] * 2, 0.7)}
        fm, fs, flo, fhi = base["f"]
        km, ks, klo, khi = base["k"]
        variants[(name, "half the stall size")] = {**base, "f": (fm / 2, fs, flo, fhi), "k": (1 + (km - 1) / 2, ks, klo, khi)}
        variants[(name, "double the stall size")] = {**base, "f": (fm * 2, fs, flo, min(fhi * 2, 0.6)), "k": (1 + (km - 1) * 2, ks, klo, khi)}
        variants[(name, "clustered stalls (rho 0.7)")] = {**base, "rho": 0.7}
    tasks = []
    for (name, label), prm in variants.items():
        for b in (3, 6):
            tasks.append(((name, label, b), {"prm": prm, "b": b, "ms": (39,), "strides": (4 * b,), "reps": reps, "tests": tests,
                                             "fixes": ("uniform", "stalls_removed", "partial"), "effects": (50,), "seed": seed_for("sens", name, label, b)}))
    res = run_pool(tasks)
    rows = []
    for name, label in variants:
        for b in (3, 6):
            r = res[(name, label, b)]
            rows.append([name, label, f"b={b}", fmt(r.get(("none", 0, "sd", 39, 4 * b)), digits=1)] + [fmt(r.get((f, 50, "sd", 39, 4 * b))) for f in ("uniform", "stalls_removed", "partial")])
    table("Sensitivity of the stall model: false positives and power at a 50% reduction (m = 39, SD spread)",
          ["state", "variant", "length", "false positives %", "uniform", "stalls removed", "partial"], rows)


def harness_grid(n):
    tasks = []
    names = ("healthy", "rare-spike", "bursty")
    for name in names:
        for w in (20, 40, 60):
            tasks.append(((name, w), {"prm": STATE_PARAMS[name], "windows": w, "n": n, "fixes": ("uniform", "stalls_removed", "partial"), "seed": seed_for("harness", name, w)}))
    out = {}
    with cf.ProcessPoolExecutor() as pool:
        futures = {pool.submit(harness_task, t): key for key, t in tasks}
        for fut in cf.as_completed(futures):
            out[futures[fut]] = fut.result()
    rows = []
    for name in names:
        for fix in ("uniform", "stalls_removed", "partial"):
            if fix != "uniform" and name == "healthy":
                continue
            row = [name, fix]
            for w in (20, 40, 60):
                est = out[(name, w)][fix]
                se = est.std(ddof=1) / math.sqrt(len(est))
                row.append(f"{est.mean():.1f} ±{se:.1f}, SD {est.std(ddof=1):.1f}, within 10 points {100 * np.mean(np.abs(est - 50) <= 10):.0f}%")
            rows.append(row)
    table("Harness alternate scoring (new old old new): estimate of a true 50% reduction (mean ±SE, SD, share within 10 points)", ["state", "fix type", "20 windows", "40 windows", "60 windows"], rows)


def cost_table():
    rows = []
    for b in BLOCKS:
        windows = 4 * b
        for m, stride_label, stride in ((39, "T", 4 * b), (19, "T", 4 * b), (39, "T/3", max(1, 4 * b // 3))):
            stretch = BASELINE + (m - 1) * stride + 4 * b
            rows.append([f"b={b}", windows, m, stride_label, stretch, f"{stretch * 5 / 60:.0f}", f"{3 * stretch * 5 / 60:.0f}"])
    table("Recording cost per state (5 s windows; the first 20 windows after each reset are dropped on top), and the same for three states",
          ["length", "windows per experiment", "m", "stride", "stretch windows", "minutes per state", "minutes for three states"], rows)
    rows = []
    for b in BLOCKS:
        windows = 4 * b
        per = windows * 5 + 12 * 5
        fit = int((1800 - BASELINE * 5 - 20 * 5 - 20) // per)
        rows.append([f"b={b}", windows, f"{windows * 5 / 60:.1f}", f"{per / 60:.1f}", fit, min(fit, 6)])
    table("Episode time against the 30-minute cap: experiment time (windows x 5 s), plus up to 12 settle windows, from a budget of 30 minutes less the 12-window baseline and the 20-window final scoring",
          ["length", "windows", "experiment minutes", "with settling minutes", "experiments that fit", "experiments run (cap 6)"], rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="data,main,stride,sens,harness,cost", help="comma list of sections; 'baseline' is the exploratory longer-baseline study and is not in the default list")
    ap.add_argument("--reps", type=int, default=60)
    ap.add_argument("--tests", type=int, default=30)
    args = ap.parse_args()
    only = set(args.only.split(","))
    start = time.time()
    print(f"repetitions per cell: {args.reps}, tests per repetition and cell: {args.tests}")
    refit = None
    if "data" in only:
        spike_table()
        best = fit_table()
        refit = best["windows > 20 only (18)"]
    if "main" in only:
        res, states = main_grid(args.reps, args.tests, refit)
        render_main(res, states)
    if "stride" in only:
        stride_grid(100, 60)
    if "sens" in only:
        sensitivity_grid(40, args.tests)
    if "harness" in only:
        harness_grid(300)
    if "cost" in only:
        cost_table()
    if "baseline" in only:
        baseline_grid(args.reps, args.tests)
    print(f"\nelapsed {time.time() - start:.0f} s")


if __name__ == "__main__":
    main()
