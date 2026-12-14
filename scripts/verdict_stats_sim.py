#!/usr/bin/env python3
"""Reproduces the numbers in docs/verdict-stats-design.md.

Run from the repo root:  uv run python scripts/verdict_stats_sim.py [--trials N] [--seed S]
Needs numpy, which is already installed because optuna depends on it. Nothing in hyperion imports this file.

Series model, in percent of a baseline of 100:
  gauss: AR(1) noise with marginal SD sigma and lag-1 correlation phi, plus a linear drift per window.
  spiky: a flat core (SD 1.2%, phi 0.5) plus rare positive spikes, matched by eye to the one recorded
         no-change episode (D2 do_nothing, session 3: 28 of 32 windows within 4% of 1730 us, 4 spikes).
A true effect of delta percent lowers the "new" windows by delta (the goal is a lower metric).
A method says "improved" when its lower confidence limit is above the floor.
"""

import argparse
import math
import time
import zlib

import numpy as np

# Two-sided 97.5% t critical values, df 1 to 30 (scipy t.ppf(0.975, df)), as in the qualification statistics.
T_TWO_SIDED_975 = (12.706205, 4.302653, 3.182446, 2.776445, 2.570582, 2.446912, 2.364624, 2.306004, 2.262157, 2.228139, 2.200985, 2.178813, 2.160369, 2.144787, 2.131450, 2.119905, 2.109816, 2.100922, 2.093024, 2.085963, 2.079614, 2.073873, 2.068658, 2.063899, 2.059539, 2.055529, 2.051831, 2.048407, 2.045230, 2.042272)

BASELINE_WINDOWS = 12

# t1 p99 (us) per 5 s window of the D2 do_nothing episode of session 3 (results/session3-20261128): 12 baseline windows, then 20 end windows.
# Windows 1 to 6 of the run were not recorded. Window 17 of the run, the 11th value here, is the 8024.3 us spike.
RECORDED = (1764.9, 1766.0, 1731.0, 1730.7, 1724.2, 1730.1, 1731.0, 1754.0, 1744.9, 1726.3, 8024.3, 1769.9, 1730.9, 1731.5, 1730.9, 1699.0, 1729.2, 1730.7, 1730.8, 1731.3, 1879.2, 1873.5, 1729.5, 1730.3, 1673.1, 1724.6, 3395.0, 1731.7, 1764.0, 1734.4, 1730.8, 1706.0)


def t975(df):
    return T_TWO_SIDED_975[min(df, 30) - 1]


DESIGNS = {
    # runner.py INTERLEAVED with 3-window blocks: old new new old
    "runner_abba": {"T": 12, "segments": [("old", 0, 3), ("new", 3, 6), ("old", 9, 3)], "blocks": [(0, 3), (3, 6), (6, 9), (9, 12)]},
    # harness._alternate with 5-window blocks: new old old new
    "harness_alt": {"T": 20, "segments": [("new", 0, 5), ("old", 5, 10), ("new", 15, 5)], "blocks": [(0, 5), (5, 10), (10, 15), (15, 20)]},
    # the restart path in runner.py: old then new, 6 windows each
    "before_after": {"T": 12, "segments": [("old", 0, 6), ("new", 6, 6)], "blocks": None},
}


def build(design, washout):
    """Windows used per arm after dropping the first `washout` windows of every segment."""
    d = DESIGNS[design]
    arms = {"old": [], "new": []}
    segs = {"old": [], "new": []}
    kept = set()
    for arm, start, length in d["segments"]:
        idx = list(range(start + washout, start + length))
        arms[arm].extend(idx)
        segs[arm].append(idx)
        kept.update(idx)
    blocks = arm_of = None
    if d["blocks"]:
        blocks = [[i for i in range(a, b) if i in kept] for a, b in d["blocks"]]
        arm_of = [next(arm for arm, s, n in d["segments"] if s <= a < s + n) for a, _ in d["blocks"]]
    return {"T": d["T"], "old": np.array(arms["old"]), "new": np.array(arms["new"]), "segs": segs, "blocks": blocks, "arm_of": arm_of}


def ar1(rng, n, length, phi, sigma):
    sigma = np.broadcast_to(np.asarray(sigma, dtype=float), (n,))
    x = np.empty((n, length))
    x[:, 0] = rng.normal(size=n) * sigma
    scale = math.sqrt(1 - phi * phi)
    for t in range(1, length):
        x[:, t] = phi * x[:, t - 1] + scale * sigma * rng.normal(size=n)
    return x


class Noise:
    def __init__(self, model="gauss", phi=0.8, sigma=10.0, drift=0.1):
        self.model, self.phi, self.sigma, self.drift = model, phi, sigma, drift

    def series(self, rng, n, length, sigma=None, effect=0.0, new_idx=None):
        sigma = self.sigma if sigma is None else sigma
        if self.model == "gauss":
            noise = ar1(rng, n, length, self.phi, sigma)
        else:
            noise = ar1(rng, n, length, 0.5, 1.2)
            spike = rng.random((n, length)) < 0.12
            noise = noise + spike * np.exp(rng.normal(math.log(10.0), 1.5, (n, length)))
        y = 100.0 + self.drift * np.arange(length) + noise
        if effect and new_idx is not None:
            y[:, new_idx] -= effect
        return y


def effect_pct(y, old, new, stat="mean"):
    f = np.mean if stat == "mean" else np.median
    o, n = f(y[:, old], axis=1), f(y[:, new], axis=1)
    return -(n - o) / np.abs(o) * 100.0


def judge_today(rng, y, old, new, floor, rounds=1000):
    """stats.judge: resample single windows independently in each arm, 95% percentile interval."""
    def means(idx):
        k = len(idx)
        counts = rng.multinomial(k, [1.0 / k] * k, size=rounds).astype(float)
        return y[:, idx] @ counts.T / k
    eff = -(means(new) / means(old) - 1.0) * 100.0
    return np.quantile(eff, 0.025, axis=1) > floor


def calibrated(e, aa, floor):
    """Prediction interval from m A/A contrasts: centre-corrected, t with m - 1 df."""
    m = aa.shape[1]
    half = t975(m - 1) * aa.std(axis=1, ddof=1) * math.sqrt(1 + 1 / m)
    return (e - aa.mean(axis=1) - half) > floor


def moving_block(rng, y, des, floor, length=2, rounds=500, chunk=500):
    def plan(arm_segs, n):
        pool = [tuple(s[i:i + length]) for s in arm_segs for i in range(len(s) - length + 1)]
        pick = rng.integers(0, len(pool), size=(rounds, math.ceil(n / length)))
        return np.array([[w for b in row for w in pool[b]][:n] for row in pick])
    io, inn = plan(des["segs"]["old"], len(des["old"])), plan(des["segs"]["new"], len(des["new"]))
    lo = np.empty(len(y))
    for a in range(0, len(y), chunk):
        yy = y[a:a + chunk]
        lo[a:a + chunk] = np.quantile(-(yy[:, inn].mean(axis=2) / yy[:, io].mean(axis=2) - 1.0) * 100.0, 0.025, axis=1)
    return lo > floor


def paired_blocks(y, des, floor):
    """Paired t on block means. Pairs are (block 1, block 2) and (block 3, block 4): two differences, 1 df."""
    means = np.stack([y[:, b].mean(axis=1) for b in des["blocks"]], axis=1)
    diffs = []
    for i, j in ((0, 1), (2, 3)):
        new_i, old_i = (i, j) if des["arm_of"][i] == "new" else (j, i)
        diffs.append(means[:, new_i] - means[:, old_i])
    d = np.stack(diffs, axis=1)
    base = y[:, des["old"]].mean(axis=1)
    return (-d.mean(axis=1) - t975(1) * d.std(axis=1, ddof=1) / math.sqrt(2)) / base * 100.0 > floor


class Experiment:
    def __init__(self, design, noise, trials, seed, washout=1, stat="mean", scale_kind=None):
        self.design, self.noise, self.trials, self.stat = design, noise, trials, stat
        self.scale_kind = scale_kind or ("sd" if stat == "mean" else "mad")
        self.des, self.raw = build(design, washout), build(design, 0)
        self.rng = np.random.default_rng(seed)
        self.T = self.des["T"]

    def y(self, effect=0.0, sigma=None, length=None, n=None):
        return self.noise.series(self.rng, n or self.trials, length or self.T, sigma, effect, self.des["new"])

    def contrast(self, y):
        return effect_pct(y, self.des["old"], self.des["new"], self.stat)

    def aa(self, m, sigma=None):
        return np.stack([self.contrast(self.y(sigma=sigma)) for _ in range(m)], axis=1)

    def improved(self, method, effect, floor):
        if method == "today":
            return judge_today(self.rng, self.y(effect), self.raw["old"], self.raw["new"], floor)
        if method.startswith("calibrated-"):
            return calibrated(self.contrast(self.y(effect)), self.aa(int(method.split("-")[1])), floor)
        if method == "block-bootstrap":
            return moving_block(self.rng, self.y(effect), self.des, floor)
        if method == "paired-blocks":
            return paired_blocks(self.y(effect), self.des, floor)
        if method.startswith("kappa-"):
            return self.kappa(int(method.split("-")[1]), effect, floor)
        if method.startswith("rank-"):
            m = int(method.split("-")[1])
            e, aa = self.contrast(self.y(effect)), self.aa(m)
            return (e > aa.max(axis=1)) & (e > floor)
        if method.startswith("kapparank-"):
            return self.kapparank(int(method.split("-")[1]), effect, floor)
        if method.startswith("stretch-"):
            return self.stretch(int(method.split("-")[1]), effect, floor)
        if method == "default":
            return self.default_scale(effect, floor)
        raise KeyError(method)

    def with_baseline(self, effect=0.0, sigma=None):
        """A baseline of 12 windows followed by the experiment, as in an episode."""
        y = self.noise.series(self.rng, self.trials, BASELINE_WINDOWS + self.T, sigma, effect, self.des["new"] + BASELINE_WINDOWS)
        return y[:, :BASELINE_WINDOWS], y[:, BASELINE_WINDOWS:]

    def scale(self, base):
        """Baseline spread: SD for the mean statistic, MAD times 1.4826 for the median statistic."""
        if self.scale_kind == "sd":
            return base.std(axis=1, ddof=1)
        return 1.4826 * np.median(np.abs(base - np.median(base, axis=1, keepdims=True)), axis=1)

    def ratio(self, effect=0.0, sigma=None):
        base, y = self.with_baseline(effect, sigma)
        return self.contrast(y), self.scale(base)

    def kappa(self, m, effect, floor):
        """Calibrate once per testbed on A/A runs from other scenarios, then scale by this episode's baseline SD."""
        sig = lambda: np.exp(self.rng.uniform(math.log(3.0), math.log(30.0), self.trials)) if self.noise.model == "gauss" else None
        e, sb = self.ratio(effect, sig())
        r = np.stack([a / np.maximum(b, 1e-9) for a, b in (self.ratio(0.0, sig()) for _ in range(m))], axis=1)
        half = t975(m - 1) * r.std(axis=1, ddof=1) * math.sqrt(1 + 1 / m)
        return (e - (r.mean(axis=1) + half) * sb) > floor

    def kapparank(self, m, effect, floor):
        """Like kappa, but a rank rule on the scale-free ratios: false positives are 1/(m + 1) if the ratios are exchangeable."""
        sig = lambda: np.exp(self.rng.uniform(math.log(3.0), math.log(30.0), self.trials)) if self.noise.model == "gauss" else None
        e, sb = self.ratio(effect, sig())
        r = np.stack([a / np.maximum(b, 1e-9) for a, b in (self.ratio(0.0, sig()) for _ in range(m))], axis=1)
        return (e / np.maximum(sb, 1e-9) > r.max(axis=1)) & (e > floor)

    def stretch(self, m, effect, floor):
        """A/A contrasts carved from ONE long no-change recording (m consecutive pieces of this design's length),
        which needs one stretch of m x T windows on the testbed instead of m separate A/A runs. Rank rule."""
        long = self.noise.series(self.rng, self.trials, m * self.T)
        aa = np.stack([self.contrast(long[:, k * self.T:(k + 1) * self.T]) for k in range(m)], axis=1)
        return (self.contrast(self.y(effect)) > aa.max(axis=1)) & (self.contrast(self.y(effect)) > floor)

    def default_scale(self, effect, floor):
        e, sb = self.ratio(effect)
        return (e - t975(BASELINE_WINDOWS - 1) * KAPPA_DEFAULT * sb) > floor


KAPPA_DEFAULT = 1.5


# --- request-level model: per-window latency histograms ---------------------------------------------------------

BUCKETS = 1801
GROWTH = 1.01
LOG_GROWTH = math.log(GROWTH)
EDGES = GROWTH ** np.arange(BUCKETS + 1)
MIDS = GROWTH ** (np.arange(BUCKETS) + 0.5)
REQUESTS = 12500


def lognormal_probs(median, sigma_ln):
    z = (np.log(EDGES) - math.log(median)) / sigma_ln
    cdf = 0.5 * (1.0 + np.vectorize(math.erf)(z / math.sqrt(2.0)))
    p = np.diff(cdf)
    return p / p.sum()


def shift(p, buckets):
    """Move a bucket distribution by a possibly fractional number of buckets (linear interpolation)."""
    lo = math.floor(buckets)
    a = buckets - lo
    def roll(k):
        out = np.zeros_like(p)
        if k >= 0:
            out[k:] = p[:BUCKETS - k] if k else p
        else:
            out[:k] = p[-k:]
        return out
    q = (1 - a) * roll(lo) + a * roll(lo + 1)
    return q / q.sum()


class State:
    """A scenario state: base latency distribution and stall episodes.

    A stall episode in a window slows a fraction f of that window's requests by a factor k.
    p_stall, f and k are matched by eye to the recorded D2 episode for the rare state, and made frequent for the bursty one.
    """

    def __init__(self, name, median, sigma_ln, p_stall, f_median, f_sigma, f_range, k_median, k_sigma, k_range):
        self.name, self.p_stall = name, p_stall
        self.f = (f_median, f_sigma, f_range)
        self.k = (k_median, k_sigma, k_range)
        self.base = lognormal_probs(median, sigma_ln)


STATES = {
    "N1 (healthy)": State("N1", 600.0, 0.35, 0.0, 0.015, 0.8, (0.002, 0.2), 8.0, 0.6, (2.0, 40.0)),
    "D2 (rare spikes)": State("D2", 766.0, 0.35, 0.12, 0.015, 0.8, (0.002, 0.2), 8.0, 0.6, (2.0, 40.0)),
    "D4 (bursty stalls)": State("D4", 900.0, 0.35, 0.30, 0.08, 0.6, (0.01, 0.4), 5.0, 0.5, (1.5, 20.0)),
}


def window_counts(rng, st, n_windows, uniform=0.0, stall_scale=1.0):
    """Counts (n_windows, BUCKETS): multinomial draws of REQUESTS requests per window."""
    base = shift(st.base, math.log(1.0 - uniform / 100.0) / LOG_GROWTH) if uniform else st.base
    counts = np.empty((n_windows, BUCKETS), dtype=np.int32)
    stalled = rng.random(n_windows) < st.p_stall * stall_scale
    plain = np.flatnonzero(~stalled)
    if len(plain):
        counts[plain] = rng.multinomial(REQUESTS, base, size=len(plain))
    for w in np.flatnonzero(stalled):
        f = float(np.clip(st.f[0] * math.exp(st.f[1] * rng.normal()), *st.f[2]))
        k = float(np.clip(st.k[0] * math.exp(st.k[1] * rng.normal()), *st.k[2]))
        mix = (1 - f) * base + f * shift(base, math.log(k) / LOG_GROWTH)
        counts[w] = rng.multinomial(REQUESTS, mix / mix.sum())
    return counts


def quantile_counts(counts, q):
    """Percentile of the requests in each row (or of a single 1-D histogram): the geometric midpoint of the bucket
    holding the ceil(q n)-th smallest request, as in hyperion.latency_hist.percentile."""
    c = np.atleast_2d(counts)
    n = c.sum(axis=1)
    rank = np.maximum(np.ceil(q * n), 1)
    idx = (np.cumsum(c, axis=1) >= rank[:, None]).argmax(axis=1)
    out = MIDS[idx]
    return out[0] if counts.ndim == 1 else out


def experiment_stats(rng, st, n, effect="none", amount=0.0, half=3):
    """n independent experiments of 12 baseline windows plus an ABBA design with blocks of `half` windows (3 is the
    runner's design: 12 windows, washout 1). Returns {statistic: contrast array} and the SD of the baseline window p99s and p999s as a percent of their mean."""
    old = np.array([i for lo, hi in ((0, half), (3 * half, 4 * half)) for i in range(lo + 1, hi)])
    new = np.arange(half + 1, 3 * half)
    out = {k: np.empty(n) for k in ("req-p99", "median-p99", "mean-p99", "req-p999", "median-p999", "mean-p999")}
    sd99, sd999 = np.empty(n), np.empty(n)
    for i in range(n):
        base = window_counts(rng, st, BASELINE_WINDOWS)
        exp = np.empty((4 * half, BUCKETS), dtype=np.int32)
        exp[old] = window_counts(rng, st, len(old))
        uniform = amount if effect == "uniform" else 0.0
        scale = 0.5 if effect == "stalls" else 1.0
        exp[new] = window_counts(rng, st, len(new), uniform=uniform, stall_scale=scale)
        for q, tag in ((0.99, "p99"), (0.999, "p999")):
            wo, wn = quantile_counts(exp[old], q), quantile_counts(exp[new], q)
            ro, rn = quantile_counts(exp[old].sum(axis=0), q), quantile_counts(exp[new].sum(axis=0), q)
            out[f"req-{tag}"][i] = -(rn - ro) / ro * 100.0
            out[f"median-{tag}"][i] = -(np.median(wn) - np.median(wo)) / np.median(wo) * 100.0
            out[f"mean-{tag}"][i] = -(wn.mean() - wo.mean()) / wo.mean() * 100.0
        b99, b999 = quantile_counts(base, 0.99), quantile_counts(base, 0.999)
        sd99[i], sd999[i] = b99.std(ddof=1) / b99.mean() * 100.0, b999.std(ddof=1) / b999.mean() * 100.0
    return out, sd99, sd999


REQUEST_STATS = ("req-p99", "median-p99", "mean-p99", "req-p999", "median-p999", "mean-p999")


def requests_tables(seed, reps, tests):
    """Request-level model. Per repetition, per state: 39 no-change experiments for calibration, then `tests` experiments
    for each condition. Rank rule with m = 39 (one-sided FP 1/40). Pooled calibration uses 13 experiments from each state."""
    rng = np.random.default_rng(seed + 99)
    conditions = [("none", 0.0), ("uniform", 10.0), ("uniform", 30.0), ("stalls", 0.0)]
    methods = ("per-state", "per-state ratio", "pooled", "default")
    hit = {}
    total = {}
    for _ in range(reps):
        cal, test = {}, {}
        for name, st in STATES.items():
            cal[name] = experiment_stats(rng, st, 39)
            for cond in conditions:
                if cond[0] == "stalls" and st.p_stall == 0:
                    continue
                test[(name, cond)] = experiment_stats(rng, st, tests, *cond)
        for stat in REQUEST_STATS:
            sdi = 1 if stat.endswith("p99") else 2
            pooled = np.concatenate([cal[n][0][stat][:13] / cal[n][sdi][:13] for n in STATES])
            for (name, cond), res in test.items():
                e, sd = res[0][stat], res[sdi]
                own = cal[name][0][stat] / cal[name][sdi]
                got = {"per-state": e > cal[name][0][stat].max(), "per-state ratio": e / sd > own.max(), "pooled": e / sd > pooled.max(), "default": e - 2.2 * 1.5 * sd > 0}
                for m in methods:
                    key = (stat, m, name, cond)
                    hit[key] = hit.get(key, 0) + int(got[m].sum())
                    total[key] = total.get(key, 0) + len(e)
    names = list(STATES)

    def cell(stat, m, name, cond):
        k = (stat, m, name, cond)
        return rate(hit[k] / total[k]) if k in hit else "n/a"

    print(f"\nRequest-level model: {reps} repetitions x {tests} experiments per cell, rank rule m = 39 (nominal 2.5%), runner_abba, washout 1, floor 0")
    for m, label in (("per-state", "calibrated on 39 no-change experiments of the same state"), ("per-state ratio", "calibrated per state on the ratio contrast / baseline SD (what the code does)"), ("pooled", "calibrated on the ratio contrast / baseline SD, 13 experiments from each state pooled"), ("default", "tier 0 default: contrast minus 2.2 x 1.5 x baseline SD")):
        table(f"False positives with no change, {label}", ["statistic"] + names, [[stat] + [cell(stat, m, n, ("none", 0.0)) for n in names] for stat in REQUEST_STATS])
    cols = [(n, c) for n in names for c in conditions[1:] if not (c[0] == "stalls" and STATES[n].p_stall == 0)]
    head = ["statistic"] + [f"{n.split()[0]} {'uniform ' + format(c[1], 'g') + '%' if c[0] == 'uniform' else 'half the stalls'}" for n, c in cols]
    for m, label in (("per-state", "calibrated per state, raw contrast"), ("per-state ratio", "calibrated per state on the ratio (what the code does)"), ("pooled", "pooled ratio calibration"), ("default", "tier 0 default")):
        table(f"Power: improved rate with a true change, {label}", head, [[stat] + [cell(stat, m, n, c) for n, c in cols] for stat in REQUEST_STATS])


def length_table(seed, tests=400, nulls=600):
    """Power at a fixed 2.5% false-positive rate (the true 97.5th percentile of the no-change contrasts, an oracle that
    no calibration can beat) as the experiment gets longer. Arms keep about 2 x half windows each."""
    rng = np.random.default_rng(seed + 123)
    rows = []
    for name in ("D2 (rare spikes)", "D4 (bursty stalls)"):
        st = STATES[name]
        for half in (3, 10, 30, 90):
            null, _, _ = experiment_stats(rng, st, nulls, half=half)
            thr = {k: np.quantile(null[k], 0.975) for k in ("req-p99", "median-p99", "mean-p99")}
            for label, effect, amount in (("uniform 10%", "uniform", 10.0), ("uniform 30%", "uniform", 30.0), ("half the stalls", "stalls", 0.0)):
                res, _, _ = experiment_stats(rng, st, tests, effect, amount, half=half)
                rows.append([name.split()[0], f"{2 * half - 1} ({4 * half} total)", label] + [f"{100 * np.mean(res[k] > thr[k]):.0f}% (needs {thr[k]:.0f}%)" for k in thr])
    table("Power at an oracle 2.5% false-positive threshold, by arm length (request-level model, no calibration noise)",
          ["state", "windows per new arm", "true change", "req-p99", "median-p99", "mean-p99"], rows)


def request_check(seed):
    """Compare the request-level model with the one recorded no-change episode (D2 do_nothing, session 3)."""
    rng = np.random.default_rng(seed + 7)
    x = np.array(RECORDED)
    core = np.median(x)
    rec_core = x[x < 1.05 * core]
    st = STATES["D2 (rare spikes)"]
    p99 = quantile_counts(window_counts(rng, st, 20000), 0.99)
    m_core = np.median(p99)
    m_core_w = p99[p99 < 1.05 * m_core]
    rows = [
        ["median window p99 (us)", f"{m_core:.0f}", f"{core:.0f}"],
        ["SD of the core windows", f"{m_core_w.std() / m_core_w.mean() * 100:.2f}%", f"{rec_core.std() / rec_core.mean() * 100:.2f}%"],
        ["windows above 1.05 x core", f"{np.mean(p99 > 1.05 * m_core) * 100:.1f}%", f"{np.mean(x > 1.05 * core) * 100:.1f}% (4 of 32)"],
        ["windows above 1.9 x core", f"{np.mean(p99 > 1.9 * m_core) * 100:.1f}%", f"{np.mean(x > 1.9 * core) * 100:.1f}% (2 of 32)"],
        ["windows above 4 x core", f"{np.mean(p99 > 4 * m_core) * 100:.1f}%", f"{np.mean(x > 4 * core) * 100:.1f}% (1 of 32)"],
    ]
    table("Request-level model (12,500 requests per window, D2 state) against the recorded episode",
          ["quantity", "model", "recorded"], rows)


def fixsize_table(seed, reps=40, tests=60):
    """Rank rule m = 39 calibrated per state, request-level p99, 12 windows (runner design). Latency reductions of 40 and 50%,
    the size of fixes on qualified faults (losses of 100% or more, recovery of at least 75%)."""
    rng = np.random.default_rng(seed + 321)
    hit, total = {}, {}
    for _ in range(reps):
        for name, st in STATES.items():
            cal, sd_cal, _ = experiment_stats(rng, st, 39)
            thr = {k: cal[k].max() for k in ("req-p99", "median-p99")}
            ratio_thr = (cal["req-p99"] / sd_cal).max()
            for amt in (0.0, 40.0, 50.0):
                res, sd_test, _ = experiment_stats(rng, st, tests, "uniform", amt)
                for k, limit in thr.items():
                    key = (k, name, amt)
                    hit[key] = hit.get(key, 0) + int(np.sum(res[k] > limit))
                    total[key] = total.get(key, 0) + tests
                key = ("req-p99 on the ratio", name, amt)
                hit[key] = hit.get(key, 0) + int(np.sum(res["req-p99"] / sd_test > ratio_thr))
                total[key] = total.get(key, 0) + tests
    rows = []
    for k in ("req-p99", "req-p99 on the ratio", "median-p99"):
        for name in STATES:
            rows.append([k, name] + [rate(hit[(k, name, a)] / total[(k, name, a)]) for a in (0.0, 40.0, 50.0)])
    table("Power at realistic fix sizes: improved rate, 12 windows, rank rule m = 39 calibrated per state (raw contrast, and the baseline-scaled ratio the code uses)",
          ["statistic", "state", "no change (FP)", "40% reduction", "50% reduction"], rows)


def stall_index_table(seed, runs=6, windows=24, draws=400):
    """The state-assignment index: share of a scenario's qualification windows above 1.9 x the median of its run, pooled over
    `runs` runs of `windows` windows (the first of each run dropped). Distribution over repeated qualifications."""
    rng = np.random.default_rng(seed + 555)
    rows = []
    for name, st in STATES.items():
        idx = []
        for _ in range(draws):
            over = tot = 0
            for _ in range(runs):
                w = quantile_counts(window_counts(rng, st, windows + 1)[1:], 0.99)
                over += int(np.sum(w > 1.9 * np.median(w)))
                tot += len(w)
            idx.append(over / tot)
        q = np.quantile(idx, [0.05, 0.5, 0.95])
        rows.append([name, f"{100 * np.mean(idx):.1f}%", f"{100 * q[0]:.1f}%", f"{100 * q[1]:.1f}%", f"{100 * q[2]:.1f}%"])
    table(f"Stall index (share of windows above 1.9 x the run median), {runs} runs of {windows} windows",
          ["state", "mean", "5th percentile", "median", "95th percentile"], rows)


def rate(x):
    return f"{100 * float(np.mean(x)):.1f}%"


def table(title, header, rows):
    print(f"\n### {title}\n")
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    for r in rows:
        print("| " + " | ".join(r) + " |")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=4000)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--only", help="comma list of table names to run")
    args = ap.parse_args()
    start = time.time()
    N, seed = args.trials, args.seed
    print(f"trials per cell: {N}, seed: {seed}, washout 1, floor 0 unless noted")
    only = set(args.only.split(",")) if args.only else None

    def run(name):
        return only is None or name in only

    if run("kappa"):
        rows = []
        for phi in (0.0, 0.3, 0.6, 0.8, 0.9):
            ex = Experiment("runner_abba", Noise("gauss", phi, 10.0, 0.0), N, seed)
            e, sb = ex.ratio()
            rows.append([f"{phi}", f"{np.std(e) / 10.0:.2f}", f"{np.std(e / sb):.2f}", f"{np.quantile(np.abs(e / sb), 0.95):.2f}"])
        table("Contrast SD against window SD, runner_abba, washout 1", ["phi", "SD(contrast) / sigma", "SD(contrast / baseline SD)", "95th pct of abs(contrast / baseline SD)"], rows)

    methods = ["today", "calibrated-6", "calibrated-12", "calibrated-24", "rank-19", "rank-39", "stretch-39", "kapparank-39", "kappa-24", "default", "block-bootstrap", "paired-blocks"]

    def grid(design, methods, settings, sigma, stat="mean", scale_kind=None):
        rows = []
        for method in methods:
            line = [method if stat == "mean" else f"{method}, median" + (" (SD scale)" if scale_kind == "sd" else "")]
            for kind, phi, drift in settings:
                noise = Noise("gauss", phi, sigma, drift)
                ex = Experiment(design, noise, N, seed + zlib.crc32(repr((design, kind, phi, drift)).encode()) % 100000, stat=stat, scale_kind=scale_kind)
                if kind == "fp":
                    line.append(rate(ex.improved(method, 0.0, 0.0)))
                else:
                    line.append(rate(ex.improved(method, kind * sigma, 0.0)))
            rows.append(line)
        return rows

    settings = [("fp", 0.6, 0.1), ("fp", 0.8, 0.1), ("fp", 0.8, 0.5), (1, 0.8, 0.1), (2, 0.8, 0.1), (3, 0.8, 0.1)]
    header = ["method", "FP phi 0.6 drift 0.1", "FP phi 0.8 drift 0.1", "FP phi 0.8 drift 0.5", "power 1 sigma", "power 2 sigma", "power 3 sigma"]
    if run("abba"):
        table("runner_abba, gauss sigma 10%, floor 0 (FP = improved rate with no true effect; power at the effect in units of sigma; drift in % per window)", header, grid("runner_abba", methods, settings, 10.0))
    if run("median"):
        rows = grid("runner_abba", ["calibrated-12", "rank-19", "rank-39", "stretch-39", "kapparank-39", "kappa-24", "default"], settings, 10.0, stat="median")
        rows += grid("runner_abba", ["kappa-24", "default"], settings, 10.0, stat="median", scale_kind="sd")
        table("runner_abba, gauss sigma 10%, floor 0, MEDIAN of the kept windows per arm instead of the mean", header, rows)
    if run("harness"):
        table("harness_alt, gauss sigma 10%, floor 0", header, grid("harness_alt", [m for m in methods if m != "block-bootstrap"], settings, 10.0))

    if run("restart"):
        st = [("fp", 0.8, 0.1), ("fp", 0.8, 0.5), (1, 0.8, 0.1), (2, 0.8, 0.1), (3, 0.8, 0.1)]
        table("before_after (restart path, old 6 then new 6), gauss sigma 10%, floor 0",
              ["method", "FP phi 0.8 drift 0.1", "FP phi 0.8 drift 0.5", "power 1 sigma", "power 2 sigma", "power 3 sigma"],
              grid("before_after", ["today", "calibrated-12", "calibrated-24", "rank-19", "rank-39", "kappa-24", "default"], st, 10.0))

    if run("floor"):
        rows = []
        for sigma in (10.0, 3.0):
            for floor in (0.0, 3.0):
                line = [f"sigma {sigma:g}%, floor {floor:g}%"]
                for method in ("today", "calibrated-12"):
                    ex = Experiment("runner_abba", Noise("gauss", 0.8, sigma, 0.1), N, seed + 7)
                    line.append(rate(ex.improved(method, 0.0, floor)))
                    ex = Experiment("runner_abba", Noise("gauss", 0.8, sigma, 0.1), N, seed + 8)
                    line.append(rate(ex.improved(method, 3 * sigma, floor)))
                rows.append(line)
        table("Effect of the 3% floor, runner_abba, phi 0.8, drift 0.1 (FP then power at 3 sigma, for each method)",
              ["setting", "today FP", "today power", "calibrated-12 FP", "calibrated-12 power"], rows)

    if run("spiky"):
        rows = []
        for label, method, stat in (("today (mean)", "today", "mean"), ("calibrated-12, mean", "calibrated-12", "mean"), ("calibrated-12, median", "calibrated-12", "median"),
                                    ("rank-19, mean", "rank-19", "mean"), ("rank-19, median", "rank-19", "median"), ("rank-39, mean", "rank-39", "mean"), ("rank-39, median", "rank-39", "median"), ("stretch-39, median", "stretch-39", "median"), ("kapparank-39, median (MAD scale)", "kapparank-39", "median"),
                                    ("kappa-24, mean (SD scale)", "kappa-24", "mean"), ("kappa-24, median (MAD scale)", "kappa-24", "median"), ("default, mean (SD scale)", "default", "mean"), ("default, median (MAD scale)", "default", "median"), ("default, median (SD scale)", "default", "median-sd")):
            line = [label]
            for effect in (0.0, 5.0, 10.0, 30.0):
                ex = Experiment("runner_abba", Noise("spiky"), N, seed + 11 + int(effect), stat=stat.split("-")[0], scale_kind="sd" if stat == "median-sd" else None)
                line.append(rate(ex.improved(method, effect, 0.0)))
            rows.append(line)
        table("runner_abba, spiky noise (flat core plus rare spikes), floor 0: improved rate at effect 0 (FP), 5%, 10%, 30%",
              ["method", "FP", "5%", "10%", "30%"], rows)

    if run("reqcheck"):
        request_check(args.seed)

    if run("requests"):
        requests_tables(args.seed, reps=40, tests=60)

    if run("length"):
        length_table(args.seed)

    if run("fixsize"):
        fixsize_table(args.seed)

    if run("stallindex"):
        stall_index_table(args.seed)

    if run("check"):
        from hyperion.stats import judge
        ex = Experiment("runner_abba", Noise("gauss", 0.8, 10.0, 0.1), 300, seed + 5)
        raw = ex.raw
        vec = ex.improved("today", 0.0, 3.0)
        y = ex.y(0.0)
        real = np.mean([judge(list(r[raw["old"]]), list(r[raw["new"]]), "minimize", 3.0).outcome == "improved" for r in y])
        table("Check: vectorised today row against hyperion.stats.judge (300 series each, floor 3%, phi 0.8, drift 0.1)",
              ["implementation", "improved rate with no effect"], [["numpy, 1000 rounds", rate(vec)], ["hyperion.stats.judge, 2000 rounds", rate([real])]])

    if run("recorded"):
        x = np.array(RECORDED)
        base, end = x[:12], x[12:]
        rows = []
        for stat, f in (("mean", np.mean), ("median", np.median)):
            rows.append([stat, f"{(1 - f(end) / f(base)) * 100:+.1f}%", f"{(1 - f(end) / f(base[base < 5000])) * 100:+.1f}%"])
        table("Recorded do_nothing episode (session 3): improvement of the 20 end windows over the 12 baseline windows",
              ["statistic", "all baseline windows", "without the 8024 us spike"], rows)
        des = build("runner_abba", 1)
        rows = []
        for stat in ("mean", "median"):
            e = np.array([effect_pct(x[None, s:s + 12], des["old"], des["new"], stat)[0] for s in range(len(x) - 11)])
            rows.append([stat, f"{len(e)}", f"{np.std(e):.2f}%", f"{np.max(np.abs(e)):.2f}%"])
        table("Same data cut into overlapping 12-window pseudo A/A experiments (runner_abba, washout 1); the labels old and new are arbitrary here",
              ["statistic", "experiments", "SD of the contrast", "largest absolute contrast"], rows)

    print(f"\nelapsed {time.time() - start:.0f} s")


if __name__ == "__main__":
    main()
