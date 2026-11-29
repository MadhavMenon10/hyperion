import math
import random
from itertools import permutations
from statistics import fmean

import pytest

from hyperion import qualstats
from hyperion.qualstats import analyze

# Monte Carlo error of a 2,000-trial rate near 5% is about 0.5 percentage points,
# so "at most 5%" is checked as 5% plus two standard errors.
FIVE_PERCENT_PLUS_MC = 0.05 + 2 * math.sqrt(0.05 * 0.95 / 2000)
SIMS = 2000
SIGMA = 0.05
CLEAN = 1000.0


def simulate_blocks(rng, n_blocks, loss_log, recovery, sigma=SIGMA):
    faulted = CLEAN * math.exp(loss_log)
    fixed = faulted - recovery * (faulted - CLEAN)
    noise = lambda: math.exp(rng.gauss(0.0, sigma))
    return [{"clean": CLEAN * noise(), "faulted": faulted * noise(), "fixed": fixed * noise()} for _ in range(n_blocks)]


def rate(predicate, loss_log, recovery, seed, n_blocks=6, sims=SIMS):
    rng = random.Random(seed)
    hits = 0
    for _ in range(sims):
        blocks = simulate_blocks(rng, n_blocks, loss_log, recovery)
        hits += bool(predicate(blocks))
    return hits / sims


def test_critical_values_match_published_tables():
    assert qualstats.t_one_sided_95(5) == pytest.approx(2.015, abs=5e-4)
    assert qualstats.t_one_sided_95(10) == pytest.approx(1.812, abs=5e-4)
    assert qualstats.t_two_sided_975(5) == pytest.approx(2.571, abs=5e-4)
    low, high = qualstats.chi2_quantiles(5)
    assert low == pytest.approx(0.831, abs=5e-4)
    assert high == pytest.approx(12.833, abs=5e-4)
    with pytest.raises(ValueError):
        qualstats.t_one_sided_95(0)
    with pytest.raises(ValueError):
        qualstats.chi2_quantiles(31)


def test_signal_rule_false_positive_rate_without_a_fault():
    fp = rate(lambda b: analyze(b, "minimize", 3.0)["signal_ok"], loss_log=0.0, recovery=0.9, seed=11)
    assert fp <= 0.05


def test_signal_rule_operating_characteristics_are_pinned():
    # The threshold uses the estimated noise, so the rule is a screening rule, not a 95% statement.
    # Pass rate by true loss as a multiple of the noise SD, 6 blocks, equal noise in all runs.
    # 20,000-trial values: 2x 5%, 3x 23%, 4x 53%, 6x 94%, 10x 100%. Here 1,000 seeded trials and wider ranges.
    # A change that makes the rule stricter or looser moves these and fails this test.
    def pass_rate(multiple, seed):
        return rate(lambda b: analyze(b, "minimize", 3.0)["signal_ok"], multiple * SIGMA, 0.9, seed, sims=1000)

    assert pass_rate(2, 201) <= 0.08
    assert 0.18 <= pass_rate(3, 202) <= 0.29
    assert pass_rate(6, 203) >= 0.90


def test_signal_rule_detects_a_large_fault():
    power = rate(lambda b: analyze(b, "minimize", 3.0)["signal_ok"], loss_log=10 * SIGMA, recovery=0.9, seed=12)
    assert power >= 0.80


def test_recovery_rule_rarely_passes_at_exactly_the_threshold_and_the_old_rule_almost_always_did():
    def new_rule(blocks):
        return analyze(blocks, "minimize", 3.0)["fix_ok"]

    def old_rule(blocks):
        faulted = fmean(b["faulted"] for b in blocks)
        clean = fmean(b["clean"] for b in blocks)
        fixed = fmean(b["fixed"] for b in blocks)
        return (faulted - fixed) / (faulted - clean) >= 0.5

    assert rate(new_rule, 10 * SIGMA, 0.75, seed=21) <= FIVE_PERCENT_PLUS_MC
    assert rate(old_rule, 10 * SIGMA, 0.75, seed=21) >= 0.95


def test_recovery_rule_passes_a_clearly_good_fix():
    power = rate(lambda b: analyze(b, "minimize", 3.0)["fix_ok"], 10 * SIGMA, 0.95, seed=22)
    assert power >= 0.80


def test_noise_interval_covers_the_true_sd_about_95_percent_of_the_time():
    rng = random.Random(31)
    covered = 0
    for _ in range(SIMS):
        clean = [CLEAN * math.exp(rng.gauss(0.0, SIGMA)) for _ in range(6)]
        _, (low, high) = qualstats.noise_log_sd(clean)
        covered += low <= SIGMA <= high
    assert 0.92 <= covered / SIMS <= 0.98


def linear_drift(index, per_run=0.01):
    return math.exp(per_run * index)


def test_randomized_blocks_cancel_linear_drift_and_the_old_sequential_order_does_not():
    # No fault, no noise, value drifts upward by 1% per run across all 18 runs.
    seed = qualstats.default_seed("D2", 1)
    orders = qualstats.block_orders(qualstats.CONDITIONS, 6, seed)
    new_loss = []
    for b, order in enumerate(orders):
        values = {cond: CLEAN * linear_drift(b * 3 + pos) for pos, cond in enumerate(order)}
        new_loss.append(math.log(values["faulted"]) - math.log(values["clean"]))
    assert abs(fmean(new_loss)) < 1e-9

    # Old design: 6 clean runs, then 6 faulted, then 6 fixed.
    clean = [CLEAN * linear_drift(i) for i in range(6)]
    faulted = [CLEAN * linear_drift(6 + i) for i in range(6)]
    old_loss = math.log(fmean(faulted)) - math.log(fmean(clean))
    assert old_loss > 0.05


def test_loss_signal_is_the_same_when_the_metric_is_inverted_to_higher_is_better():
    blocks = simulate_blocks(random.Random(41), 6, 0.4, 0.9)
    k = 1e6
    inverted = [{c: k / v for c, v in b.items()} for b in blocks]
    low = analyze(blocks, "minimize", 3.0)
    high = analyze(inverted, "maximize", 3.0)
    assert high["loss_lcb"] == pytest.approx(low["loss_lcb"])
    assert high["noise_log_sd"] == pytest.approx(low["noise_log_sd"])
    assert high["signal_ok"] == low["signal_ok"]


def test_recovery_contrast_is_the_same_when_the_metric_is_mirrored_to_higher_is_better():
    blocks = simulate_blocks(random.Random(42), 6, 0.4, 0.9)
    m = 1e4
    mirrored = [{c: m - v for c, v in b.items()} for b in blocks]
    low = analyze(blocks, "minimize", 3.0)
    high = analyze(mirrored, "maximize", 3.0)
    assert high["recovery_contrast_lcb"] == pytest.approx(low["recovery_contrast_lcb"])
    assert high["recovery"] == pytest.approx(low["recovery"])
    assert high["fix_ok"] == low["fix_ok"]


def test_block_orders_use_each_permutation_once_and_repeat_for_the_same_seed():
    seed = qualstats.default_seed("D2", 1)
    orders = qualstats.block_orders(qualstats.CONDITIONS, 6, seed)
    assert sorted(orders) == sorted(permutations(qualstats.CONDITIONS))
    assert orders == qualstats.block_orders(qualstats.CONDITIONS, 6, seed)
    sequences = {tuple(qualstats.block_orders(qualstats.CONDITIONS, 6, s)) for s in range(20)}
    assert len(sequences) > 1
    assert qualstats.default_seed("D2", 1) != qualstats.default_seed("D2", 2)
    assert qualstats.default_seed("D2", 1) != qualstats.default_seed("D1", 1)
    assert len(qualstats.block_orders(qualstats.CONDITIONS, 12, seed)) == 12


def test_fieller_interval_is_null_when_the_denominator_is_not_clearly_nonzero():
    rng = random.Random(51)
    num = [rng.gauss(100, 20) for _ in range(6)]
    den = [rng.gauss(0, 50) for _ in range(6)]
    assert qualstats.fieller_ci(num, den) is None


def test_fieller_interval_brackets_the_ratio_when_the_denominator_is_clear():
    rng = random.Random(52)
    den = [rng.gauss(1000, 30) for _ in range(6)]
    num = [d * 0.9 + rng.gauss(0, 20) for d in den]
    low, high = qualstats.fieller_ci(num, den)
    ratio = fmean(num) / fmean(den)
    assert low < ratio < high
    assert high - low < 0.2


def test_analyze_reports_no_interval_for_an_unbounded_recovery():
    gaps = [5.0, -4.0, 3.0, -6.0, 2.0, -1.0]
    blocks = [{"clean": 1000.0, "faulted": 1000.0 + g, "fixed": 1000.0 + g / 2} for g in gaps]
    out = analyze(blocks, "minimize", 3.0)
    assert out["recovery_fieller_ci"] is None
    assert out["signal_ok"] is False


def test_sign_flip_p_is_exact():
    assert qualstats.sign_flip_p([1.0] * 6) == pytest.approx(1 / 64)
    assert qualstats.sign_flip_p([-1.0] * 6) == pytest.approx(1.0)
    assert qualstats.sign_flip_p([2.0, -1.0]) == pytest.approx(0.5)
    assert qualstats.sign_flip_p([1.0] * 21) is None


def test_carryover_counts_clean_runs_after_a_faulted_run_across_block_boundaries():
    order = [("clean", 1), ("faulted", 2), ("clean", 3), ("fixed", 4), ("faulted", 5), ("clean", 6), ("fixed", 7)]
    runs = [{"condition": c, "value": float(v)} for c, v in order]
    out = qualstats.carryover(runs)
    assert out["after_faulted"] == {"n": 2, "mean": 4.5}
    assert out["other"] == {"n": 1, "mean": 1.0}


def test_nonpositive_values_are_refused():
    blocks = simulate_blocks(random.Random(61), 6, 0.3, 0.9)
    blocks[2]["clean"] = 0.0
    with pytest.raises(ValueError):
        analyze(blocks, "minimize", 3.0)


def test_zero_variance_does_not_crash():
    blocks = [{"clean": 1000.0, "faulted": 2000.0, "fixed": 1100.0}] * 6
    out = analyze(blocks, "minimize", 3.0)
    assert out["signal_ok"] is True and out["fix_ok"] is True
    assert out["recovery"] == pytest.approx(0.9)
