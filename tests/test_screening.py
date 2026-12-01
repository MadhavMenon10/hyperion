import itertools
import math
import random

import pytest

from hyperion.guard import Watch
from hyperion.models import Goal, ScreenRun, WindowMetrics
from hyperion.screening import NOTE, analyse, design, signed_rows

MINIMIZE_P99 = Goal(tenant="t1", metric="p99_us", direction="minimize")
MAXIMIZE_RPS = Goal(tenant="t1", metric="rps", direction="maximize")
WATCHES = [Watch("t1", "p99_us", "minimize"), Watch("t2", "throughput", "maximize")]


def column(rows, c):
    return [r[c] for r in rows]


@pytest.mark.parametrize("k", [3, 4, 5, 6])
def test_every_main_effect_column_is_balanced(k):
    for c in range(k):
        assert sum(column(signed_rows(k), c)) == 0


@pytest.mark.parametrize("k", [3, 4, 5, 6])
def test_main_effect_columns_are_pairwise_orthogonal(k):
    rows = signed_rows(k)
    for a, b in itertools.combinations(range(k), 2):
        assert sum(x * y for x, y in zip(column(rows, a), column(rows, b), strict=True)) == 0


@pytest.mark.parametrize("k", [3, 4, 5, 6])
def test_no_main_effect_column_equals_a_two_factor_interaction(k):
    rows = signed_rows(k)
    for c in range(k):
        main = column(rows, c)
        for a, b in itertools.combinations(range(k), 2):
            interaction = [r[a] * r[b] for r in rows]
            assert main != interaction
            assert main != [-v for v in interaction]


@pytest.mark.parametrize("k,runs", [(3, 16), (4, 16), (5, 16), (6, 16)])
def test_design_sizes_and_values(k, runs):
    d = design(k, 7)
    assert len(d.rows) == runs
    assert all(len(r) == k and set(r) <= {0, 1} for r in d.rows)
    assert d.seed == 7


@pytest.mark.parametrize("k", [3, 4, 5, 6])
def test_the_same_seed_gives_the_same_order_and_another_seed_another(k):
    assert design(k, 1).rows == design(k, 1).rows
    assert design(k, 1).rows != design(k, 2).rows
    assert sorted(design(k, 1).rows) == sorted(design(k, 2).rows)


@pytest.mark.parametrize("k", [2, 7, 0, -1])
def test_a_candidate_count_outside_three_to_six_raises(k):
    with pytest.raises(ValueError):
        design(k, 1)


def make_window(n, t1, t2):
    return WindowMetrics.model_validate(
        {"window": n, "tenants": {"t1": t1, "t2": t2}, "host": {}}
    )


def synth(k, effects=None, drift=0.0, sigma=0.04, seed=3, interaction=None, side=None, goal_metric="p99_us", censor=(), garbage=()):
    rng = random.Random(seed)
    effects = effects or {}
    side = side or {}
    counter = iter(range(1, 10_000))

    def windows(row, count):
        out = []
        for _ in range(count):
            n = next(counter)
            on = sum(effects.get(c, 0.0) for c in range(k) if row[c])
            if interaction and all(row[c] for c in interaction[0]):
                on += interaction[1]
            log_goal = math.log(1000.0) + on + drift * n + rng.gauss(0, sigma)
            log_t2 = math.log(50.0) + sum(side.get(c, 0.0) for c in range(k) if row[c]) + rng.gauss(0, sigma)
            goal = math.exp(log_goal)
            t1 = {goal_metric: goal}
            out.append(make_window(n, t1, {"throughput": math.exp(log_t2)}))
        return out

    baseline = windows([0] * k, 4)
    runs = []
    for i, row in enumerate(design(k, seed).rows):
        runs.append(ScreenRun(row=row, windows=windows(row, 3), censored=i in censor))
    for i in garbage:
        runs[i] = ScreenRun(
            row=runs[i].row,
            windows=[make_window(w.window, {goal_metric: 9e9}, {"throughput": 1e-3}) for w in runs[i].windows],
            censored=runs[i].censored,
        )
    return baseline, runs


def by_index(result):
    return {c.index: c for c in result.candidates}


def test_a_known_single_effect_is_recovered_with_the_right_sign_and_size():
    baseline, runs = synth(4, {0: math.log(0.53)})
    result = analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0)
    c = by_index(result)
    assert c[0].label == "worth_confirming"
    assert c[0].effect_pct == pytest.approx(47.0, abs=6.0)
    assert c[0].ci_low_pct < c[0].effect_pct < c[0].ci_high_pct
    assert all(abs(c[i].effect_pct) < 8.0 for i in (1, 2, 3))
    assert result.ranking[0] == 0


def test_a_helpful_and_a_harmful_candidate_that_cancel_are_both_found():
    cancel = {0: math.log(0.53), 1: -math.log(0.53)}
    baseline, runs = synth(4, cancel)
    result = analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0)
    c = by_index(result)
    assert c[0].label == "worth_confirming" and c[0].effect_pct > 35
    assert c[1].label == "looks_harmful" and c[1].effect_pct < -35
    assert result.ranking[0] == 0 and result.ranking[-1] == 1


def test_a_pure_two_candidate_interaction_shows_in_both_main_effects():
    baseline, runs = synth(4, interaction=((0, 1), math.log(0.5)))
    c = by_index(analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0))
    assert c[0].label == "worth_confirming" and c[1].label == "worth_confirming"
    assert abs(c[2].effect_pct) < 10.0 and abs(c[3].effect_pct) < 10.0


def test_a_linear_drift_is_absorbed_by_the_trend_term():
    baseline, runs = synth(4, {0: math.log(0.6)}, drift=0.01, sigma=0.01)
    c = by_index(analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0))
    assert c[0].effect_pct == pytest.approx(40.0, abs=5.0)
    assert all(abs(c[i].effect_pct) < 5.0 for i in (1, 2, 3))


def test_a_censored_run_is_excluded_even_if_its_windows_are_extreme():
    baseline, runs = synth(4, {0: math.log(0.53)}, censor=(2,), garbage=(2,))
    result = analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0)
    c = by_index(result)
    assert result.censored_runs == 1
    assert c[0].effect_pct == pytest.approx(47.0, abs=6.0)
    assert sum(x.censored_runs for x in result.candidates) == sum(runs[2].row)
    clean_baseline, clean_runs = synth(4, {0: math.log(0.53)}, censor=(2,))
    assert analyse(clean_baseline, clean_runs, MINIMIZE_P99, WATCHES, 20.0).windows_analysed == result.windows_analysed


def test_a_candidate_whose_runs_were_all_censored_is_not_estimable():
    baseline, runs = synth(3, {0: math.log(0.53)})
    censor = tuple(i for i, r in enumerate(runs) if r.row[2] == 1)
    baseline, runs = synth(3, {0: math.log(0.53)}, censor=censor)
    c = by_index(analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0))
    assert c[2].label == "not_estimable" and "censored" in c[2].reason
    assert c[2].effect_pct is None and c[2].z is None
    assert c[2].censored_runs == len(censor)
    assert c[0].label == "worth_confirming"


def test_a_non_goal_tenant_harmed_by_one_candidate_flags_that_candidate():
    baseline, runs = synth(4, {0: math.log(0.53)}, side={1: math.log(0.6)})
    c = by_index(analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0))
    assert c[1].harms_other_tenants
    assert any(e.tenant == "t2" and e.metric == "throughput" and e.flagged and e.effect_pct < -30 for e in c[1].side_effects)
    assert not c[0].harms_other_tenants and not c[2].harms_other_tenants


def test_a_small_harm_inside_the_fairness_limit_is_not_flagged():
    baseline, runs = synth(4, side={1: math.log(0.9)})
    c = by_index(analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0))
    assert not c[1].harms_other_tenants


def test_a_maximize_goal_gets_the_sign_right():
    baseline, runs = synth(4, {0: math.log(1.3), 1: math.log(0.7)}, goal_metric="rps")
    c = by_index(analyse(baseline, runs, MAXIMIZE_RPS, [Watch("t1", "rps", "maximize")], 20.0))
    assert c[0].label == "worth_confirming" and c[0].effect_pct == pytest.approx(30.0, abs=6.0)
    assert c[1].label == "looks_harmful" and c[1].effect_pct == pytest.approx(-30.0, abs=6.0)


def test_a_minimize_goal_gets_the_sign_right():
    baseline, runs = synth(4, {0: math.log(1.3), 1: math.log(0.7)})
    c = by_index(analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0))
    assert c[0].label == "looks_harmful" and c[0].effect_pct == pytest.approx(-30.0, abs=6.0)
    assert c[1].label == "worth_confirming" and c[1].effect_pct == pytest.approx(30.0, abs=6.0)


def test_the_note_is_always_included_and_the_washout_window_is_dropped():
    baseline, runs = synth(4)
    result = analyse(baseline, runs, MINIMIZE_P99, WATCHES, 20.0)
    assert result.note == NOTE
    assert result.windows_analysed == (len(baseline) - 1) + sum(len(r.windows) - 1 for r in runs)
    assert result.runs == 16


def test_the_simulation_uses_the_same_designs_as_the_engine():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "screening"))
    import sim

    for k in (3, 4, 5, 6):
        engine = {tuple((x + 1) // 2 for x in row) for row in signed_rows(k)}
        assert {tuple(r) for r in sim.design_matrix(k)} == engine
        assert len(sim.design_matrix(k)) == len(design(k, 0).rows)
