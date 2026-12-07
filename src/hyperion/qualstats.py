"""Statistics for scenario qualification: pure functions, no I/O.

The critical values (t one-sided 95% and two-sided 97.5%, chi-square 2.5% and 97.5% quantiles, df 1 to 30) were generated
once with scipy 1.18.1 (`uv run --with scipy python`, t.ppf and chi2.ppf) and hardcoded, so the runtime needs no new
dependency. tests/test_qualstats.py spot-checks them.
"""

import hashlib
import math
import random
from itertools import permutations
from statistics import fmean, stdev
from typing import Any, Literal

Direction = Literal["minimize", "maximize"]

MAX_DF = 30
T_ONE_SIDED_95 = (6.313752, 2.919986, 2.353363, 2.131847, 2.015048, 1.943180, 1.894579, 1.859548, 1.833113, 1.812461, 1.795885, 1.782288, 1.770933, 1.761310, 1.753050, 1.745884, 1.739607, 1.734064, 1.729133, 1.724718, 1.720743, 1.717144, 1.713872, 1.710882, 1.708141, 1.705618, 1.703288, 1.701131, 1.699127, 1.697261)
T_TWO_SIDED_975 = (12.706205, 4.302653, 3.182446, 2.776445, 2.570582, 2.446912, 2.364624, 2.306004, 2.262157, 2.228139, 2.200985, 2.178813, 2.160369, 2.144787, 2.131450, 2.119905, 2.109816, 2.100922, 2.093024, 2.085963, 2.079614, 2.073873, 2.068658, 2.063899, 2.059539, 2.055529, 2.051831, 2.048407, 2.045230, 2.042272)
CHI2_LOW_025 = (0.000982, 0.050636, 0.215795, 0.484419, 0.831212, 1.237344, 1.689869, 2.179731, 2.700389, 3.246973, 3.815748, 4.403789, 5.008751, 5.628726, 6.262138, 6.907664, 7.564186, 8.230746, 8.906516, 9.590777, 10.282898, 10.982321, 11.688552, 12.401150, 13.119720, 13.843905, 14.573383, 15.307861, 16.047072, 16.790772)
CHI2_HIGH_975 = (5.023886, 7.377759, 9.348404, 11.143287, 12.832502, 14.449375, 16.012764, 17.534546, 19.022768, 20.483177, 21.920049, 23.336664, 24.735605, 26.118948, 27.488393, 28.845351, 30.191009, 31.526378, 32.852327, 34.169607, 35.478876, 36.780712, 38.075627, 39.364077, 40.646469, 41.923170, 43.194511, 44.460792, 45.722286, 46.979242)

CONDITIONS = ("clean", "faulted", "fixed")
EXACT_PERMUTATION_LIMIT = 20


def _table(values: tuple[float, ...], df: int) -> float:
    if not 1 <= df <= MAX_DF:
        raise ValueError(f"degrees of freedom must be between 1 and {MAX_DF}, got {df}")
    return values[df - 1]


def t_one_sided_95(df: int) -> float:
    return _table(T_ONE_SIDED_95, df)


def t_two_sided_975(df: int) -> float:
    return _table(T_TWO_SIDED_975, df)


def chi2_quantiles(df: int) -> tuple[float, float]:
    return _table(CHI2_LOW_025, df), _table(CHI2_HIGH_975, df)


def direction_sign(direction: Direction) -> int:
    return 1 if direction == "minimize" else -1


def default_seed(scenario_id: str, attempt: int) -> int:
    digest = hashlib.sha256(f"{scenario_id}:{attempt}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


def block_orders(conditions: tuple[str, ...] | list[str], blocks: int, seed: int) -> list[tuple[str, ...]]:
    """Block orders for `blocks` blocks: each cycle uses every permutation of the conditions once (6 for three), in a seeded random sequence, and a new shuffled cycle starts after a full one."""
    rng = random.Random(seed)
    every = list(permutations(conditions))
    out: list[tuple[str, ...]] = []
    while len(out) < blocks:
        cycle = list(every)
        rng.shuffle(cycle)
        out.extend(cycle)
    return out[:blocks]


def _logs(values: list[float], name: str) -> list[float]:
    if any(not math.isfinite(v) or v <= 0 for v in values):
        raise ValueError(f"{name} values must be positive and finite to take logs: {values}")
    return [math.log(v) for v in values]


def noise_log_sd(clean: list[float]) -> tuple[float, tuple[float, float]]:
    """Sample SD (n - 1) of the log of the clean run values, and its 95% interval from the chi-square quantiles."""
    logs = _logs(clean, "clean")
    df = len(logs) - 1
    sd = stdev(logs)
    low_q, high_q = chi2_quantiles(df)
    return sd, (math.sqrt(df * sd * sd / high_q), math.sqrt(df * sd * sd / low_q))


def mean_lcb(values: list[float]) -> tuple[float, float, float]:
    """Mean, standard error and one-sided 95% lower confidence bound of the values (t, n - 1 df)."""
    n = len(values)
    mean = fmean(values)
    se = stdev(values) / math.sqrt(n)
    return mean, se, mean - t_one_sided_95(n - 1) * se


def fieller_ci(num: list[float], den: list[float]) -> tuple[float, float] | None:
    """Fieller 95% interval for mean(num) / mean(den) from paired per-block values. None when the denominator is not clearly nonzero, because the interval is then unbounded."""
    n = len(num)
    d_bar, e_bar = fmean(num), fmean(den)
    v_dd = stdev(num) ** 2 / n
    v_ee = stdev(den) ** 2 / n
    v_de = sum((a - d_bar) * (b - e_bar) for a, b in zip(num, den, strict=True)) / (n - 1) / n
    t2 = t_two_sided_975(n - 1) ** 2
    a = e_bar * e_bar - t2 * v_ee
    if a <= 0:
        return None
    half_b = d_bar * e_bar - t2 * v_de
    c = d_bar * d_bar - t2 * v_dd
    disc = half_b * half_b - a * c
    if disc < 0:
        return None
    root = math.sqrt(disc)
    return (half_b - root) / a, (half_b + root) / a


def sign_flip_p(values: list[float]) -> float | None:
    """Exact one-sided sign-flip p for mean(values) > 0 over all 2^n sign patterns. None above 20 values."""
    n = len(values)
    if n > EXACT_PERMUTATION_LIMIT:
        return None
    sums = [0.0]
    for x in values:
        sums = [s + x for s in sums] + [s - x for s in sums]
    observed = sum(values)
    slack = 1e-9 * (sum(abs(x) for x in values) + 1.0)
    return sum(1 for s in sums if s >= observed - slack) / len(sums)


def carryover(runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Mean clean value for clean runs right after a faulted run (counting across block boundaries) against all other clean runs, with both counts. Reported, not used to decide."""
    after: list[float] = []
    other: list[float] = []
    for i, run in enumerate(runs):
        if run["condition"] != "clean":
            continue
        previous = runs[i - 1]["condition"] if i else None
        (after if previous == "faulted" else other).append(run["value"])

    def summary(vals: list[float]) -> dict[str, Any]:
        return {"n": len(vals), "mean": fmean(vals) if vals else None}

    return {"after_faulted": summary(after), "other": summary(other)}


def analyze(
    blocks: list[dict[str, float]],
    direction: Direction,
    noise_floor_pct: float,
    signal_ratio: float = 3.0,
    min_recovery: float = 0.75,
) -> dict[str, Any]:
    """Per-block run values {"clean", "faulted", "fixed"} to the qualification statistics.

    signal_ok is a screening rule, not a confidence statement about loss against noise: the one-sided 95% lower bound of the
    mean log loss is at least signal_ratio times max(noise SD of the logs, log(1 + floor%)). Its pass rate by true loss as a
    multiple of the noise is 2x 5%, 3x 23%, 4x 53%, 6x 94%, 10x 100% (docs/decisions.md entry 7).
    fix_ok is a one-sided 95% t-test that the mean per-block contrast (faulted - fixed) - min_recovery x (faulted - clean),
    in direction-signed values, is above zero. Without "fixed" values the recovery fields are None and fix_ok is False.
    """
    n = len(blocks)
    if n < 2:
        raise ValueError("need at least two blocks")
    s = direction_sign(direction)
    clean = [b["clean"] for b in blocks]
    faulted = [b["faulted"] for b in blocks]
    has_fix = all("fixed" in b for b in blocks)

    sd, sd_ci = noise_log_sd(clean)
    floor = math.log1p(noise_floor_pct / 100.0)
    noise_used = max(sd, floor)
    loss = [s * (lf - lc) for lf, lc in zip(_logs(faulted, "faulted"), _logs(clean, "clean"), strict=True)]
    loss_mean, _, loss_lcb = mean_lcb(loss)
    threshold = signal_ratio * noise_used
    out: dict[str, Any] = {
        "blocks": n,
        "noise_log_sd": sd,
        "noise_sd_ci": sd_ci,
        "noise_floor_log": floor,
        "noise_used": noise_used,
        "loss_log_mean": loss_mean,
        "loss_lcb": loss_lcb,
        "signal_threshold": threshold,
        "signal_ok": loss_lcb >= threshold,
        "recovery": None,
        "recovery_contrast_mean": None,
        "recovery_contrast_lcb": None,
        "recovery_fieller_ci": None,
        "fix_ok": False,
        "permutation_p": {"loss": sign_flip_p(loss), "recovery": None},
    }
    if not has_fix:
        return out
    fixed = [b["fixed"] for b in blocks]
    drop = [s * (f - x) for f, x in zip(faulted, fixed, strict=True)]
    gap = [s * (f - c) for f, c in zip(faulted, clean, strict=True)]
    contrast = [d - min_recovery * g for d, g in zip(drop, gap, strict=True)]
    c_mean, _, c_lcb = mean_lcb(contrast)
    out["recovery"] = fmean(drop) / fmean(gap) if fmean(gap) != 0 else None
    out["recovery_contrast_mean"] = c_mean
    out["recovery_contrast_lcb"] = c_lcb
    out["recovery_fieller_ci"] = fieller_ci(drop, gap)
    out["fix_ok"] = c_lcb > 0
    out["permutation_p"]["recovery"] = sign_flip_p(contrast)
    return out


WITHIN_RESET_SEGMENTS = ("clean", "faulted", "fixed", "clean_end")


def analyze_within_reset(
    resets: list[dict[str, float]],
    direction: Direction,
    noise_floor_pct: float,
    signal_ratio: float = 3.0,
    min_recovery: float = 0.75,
    positions: list[dict[str, float]] | None = None,
) -> dict[str, Any]:
    """Per-reset segment values {"clean", "faulted", "fixed", "clean_end"} to the within-reset qualification statistics.

    Every segment of one reset shares that reset's level, so each comparison is made inside a reset and only the per-reset
    differences are pooled across resets. The clean reference of a reset is its first clean segment, the only one measured
    before anything was injected. The final clean segment restores only the reference-fix knobs, so where an injector also
    starts a load (D4's stress-ng, D7's iperf3, X1's stress-ng on t2) it sits near the fixed state, not the clean one.
    Using it in the reference would shrink the gap the fix has to close and let a weak fix pass; here it only feeds the
    noise and the drift, where a leftover load can make the rule stricter, never looser.

    Noise is the within-reset segment-to-segment SD of the log values, from the two clean segments of each reset:
    sqrt(sum((log clean_end - log clean)^2) / (2 R)) with R degrees of freedom. Drift inside a reset, or a load the
    restore leaves behind, inflates it, so either makes the signal test harder, never easier. Its 95% interval comes from the chi-square
    quantiles with R df.

    signal_ok: the one-sided 95% lower bound (t, R - 1 df) of the mean per-reset log loss, log faulted minus log clean in
    the bad direction, is at least signal_ratio times max(noise, log(1 + floor%)). The same screening rule as
    the across-reset design (docs/decisions.md entry 7), with the noise now measured where the comparison is made.
    no_harm_ok: the mirror of signal_ok for healthy do-nothing scenarios (decision 22): the one-sided 95% upper bound of
    the same mean per-reset log loss is below signal_ratio times the noise, so harm as large as the signal threshold is
    ruled out.
    fix_ok: a one-sided 95% t-test (R - 1 df) that the mean per-reset contrast (faulted - fixed) - min_recovery x
    (faulted - clean), direction-signed, is above zero. Without "fixed" values the recovery fields are None and
    fix_ok is False.
    drift: the per-reset log change from the first clean segment to the last, direction-signed so that positive means the
    clean level got worse. Reported with its mean and two-sided 95% interval, not used to decide. Linear drift biases the
    loss by the drift over one segment interval, a third of the clean-to-clean_end drift: about 1.3% at the 4% seen on t1.
    The fixed segment always comes after the faulted one, so the same drift also biases the recovery test: in Najam's
    simulation (30% loss, 90% true recovery, 2% noise, 6 resets) the pass rate fell from 96% to about 50% at +4% drift,
    and a 70% fix passed 18% at -4%.

    positions: per reset, the time of each segment (the mean window number of its measured windows). When given, every
    reset is detrended on its own: slope = (log clean_end - log clean) / (t_clean_end - t_clean), and the faulted and fixed
    values are divided by exp(slope x (t - t_clean)) before the loss and the recovery are computed. That recovers the
    96% pass rate with no false passes in the simulation. It is valid only when clean_end is truly clean (the injector's
    load stopped before the restore); with a leftover load the detrend reads the load as drift and a 60% fix passed 30%,
    so the caller passes positions only for scenarios whose undo step ran in every reset. The noise is computed from the
    raw clean segments either way, so drift still inflates it.
    """
    n = len(resets)
    if n < 2:
        raise ValueError("need at least two resets")
    if n > MAX_DF:
        raise ValueError(f"at most {MAX_DF} resets, got {n}")
    s = direction_sign(direction)
    start = _logs([r["clean"] for r in resets], "clean")
    end = _logs([r["clean_end"] for r in resets], "clean_end")
    detrended = positions is not None
    if positions is not None and len(positions) != n:
        raise ValueError(f"positions has {len(positions)} resets, values have {n}")
    slopes = [
        (b - a) / (p["clean_end"] - p["clean"]) if detrended and p["clean_end"] != p["clean"] else 0.0
        for a, b, p in zip(start, end, positions or [{"clean": 0.0, "clean_end": 0.0}] * n, strict=True)
    ]

    def corrected(segment: str) -> list[float]:
        values = [r[segment] for r in resets]
        if positions is None:
            return values
        return [v * math.exp(-k * (p[segment] - p["clean"])) for v, k, p in zip(values, slopes, positions, strict=True)]

    faulted_logs = _logs(corrected("faulted"), "faulted")
    diffs = [b - a for a, b in zip(start, end, strict=True)]

    sd = math.sqrt(sum(d * d for d in diffs) / (2 * n))
    low_q, high_q = chi2_quantiles(n)
    sd_ci = (math.sqrt(n * sd * sd / high_q), math.sqrt(n * sd * sd / low_q))
    floor = math.log1p(noise_floor_pct / 100.0)
    noise_used = max(sd, floor)
    loss = [s * (f - c) for f, c in zip(faulted_logs, start, strict=True)]
    loss_mean, _, loss_lcb = mean_lcb(loss)
    loss_ucb = 2 * loss_mean - loss_lcb
    threshold = signal_ratio * noise_used
    drift = [s * d for d in diffs]
    drift_mean = fmean(drift)
    drift_half = t_two_sided_975(n - 1) * stdev(drift) / math.sqrt(n)
    out: dict[str, Any] = {
        "resets": n,
        "noise_log_sd": sd,
        "noise_sd_ci": sd_ci,
        "noise_floor_log": floor,
        "noise_used": noise_used,
        "loss_log_mean": loss_mean,
        "loss_lcb": loss_lcb,
        "loss_ucb": loss_ucb,
        "signal_threshold": threshold,
        "signal_ok": loss_lcb >= threshold,
        "no_harm_ok": loss_ucb < threshold,
        "detrended": detrended,
        "drift_log_mean": drift_mean,
        "drift_log_ci": (drift_mean - drift_half, drift_mean + drift_half),
        "recovery": None,
        "recovery_contrast_mean": None,
        "recovery_contrast_lcb": None,
        "recovery_fieller_ci": None,
        "fix_ok": False,
        "permutation_p": {"loss": sign_flip_p(loss), "recovery": None},
    }
    if not all("fixed" in r for r in resets):
        return out
    clean = [r["clean"] for r in resets]
    faulted = corrected("faulted")
    fixed = corrected("fixed")
    drop = [s * (f - x) for f, x in zip(faulted, fixed, strict=True)]
    gap = [s * (f - c) for f, c in zip(faulted, clean, strict=True)]
    contrast = [d - min_recovery * g for d, g in zip(drop, gap, strict=True)]
    c_mean, _, c_lcb = mean_lcb(contrast)
    out["recovery"] = fmean(drop) / fmean(gap) if fmean(gap) != 0 else None
    out["recovery_contrast_mean"] = c_mean
    out["recovery_contrast_lcb"] = c_lcb
    out["recovery_fieller_ci"] = fieller_ci(drop, gap)
    out["fix_ok"] = c_lcb > 0
    out["permutation_p"]["recovery"] = sign_flip_p(contrast)
    return out


def gain_within_reset(resets: list[dict[str, float]], direction: Direction, noise_used: float, signal_ratio: float = 3.0) -> dict[str, Any]:
    s = direction_sign(direction)
    before = _logs([r["faulted"] for r in resets], "faulted")
    after = _logs([r["fixed"] for r in resets], "fixed")
    gain = [s * (b - a) for b, a in zip(before, after, strict=True)]
    mean, _, lcb = mean_lcb(gain)
    threshold = signal_ratio * noise_used
    return {"gain_log_mean": mean, "gain_lcb": lcb, "gain_threshold": threshold, "improve_ok": lcb >= threshold}
