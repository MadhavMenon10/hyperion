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
