from pathlib import Path

import pytest

from hyperion import verdictstats as vs
from hyperion.catalog import load_catalog
from hyperion.harness import EpisodeConfig
from hyperion.models import Change, ChangeSet, Goal, Prediction, Verdict, WindowMetrics
from hyperion.scenario import load_scenario, scripted_backend
from hyperion.skip import FRESH_DISCARD
from hyperion.tuners import DoNothing

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
GOAL = Goal(tenant="t1", metric="p99_us", direction="minimize")
LAYOUT = [("old", 3), ("new", 6), ("old", 3), ("new", 3), ("old", 6), ("new", 3)]


def windows(values):
    return [WindowMetrics.model_validate({"window": i, "host": {}, "tenants": {"t1": {"p99_us": v}}}) for i, v in enumerate(values)]


def segments(old, new, layout=LAYOUT):
    pools = {"old": iter(old), "new": iter(new)}
    return vs.split_layout(windows([next(pools[arm]) for arm, n in layout for _ in range(n)]), layout)


def test_rank_shift_runs_from_minus_one_to_one_and_follows_the_goal_direction():
    assert vs.rank_shift([10, 11], [1, 2], "minimize") == 1
    assert vs.rank_shift([10, 11], [1, 2], "maximize") == -1
    assert vs.rank_shift([5, 5], [5, 5], "minimize") == 0
    with pytest.raises(ValueError):
        vs.rank_shift([], [1], "minimize")


def test_a_real_fix_is_improved_even_when_the_fault_stalls_some_windows():
    old = [100, 104, 900, 98, 101, 103, 850, 99, 102, 100, 97, 105]
    new = [60 + i * 0.5 for i in range(12)]
    ranked = vs.judge_rank(segments(old, new), GOAL, 3.0, mirrored=True)
    assert ranked.outcome == "improved" and ranked.rule == "rank" and ranked.rank_shift == 1.0
    wide = vs.judge(segments(old, new)[:3], GOAL, 3.0, windows(old))
    assert wide.outcome == "no_change"


def test_one_stalled_window_in_the_old_arm_is_not_an_improvement():
    old = [100, 101, 99, 102, 98, 100, 2000, 101, 99, 100, 102, 98]
    new = [100, 99, 101, 98, 102, 100, 99, 101, 100, 98, 102, 100]
    v = vs.judge_rank(segments(old, new), GOAL, 3.0, mirrored=True)
    assert v.effect_pct > 50 and v.outcome == "no_change"
    assert v.ci_low_pct < 3 < v.ci_high_pct


def test_the_floor_and_the_mirrored_round_are_both_required():
    small = segments([100.0 + i / 10 for i in range(12)], [98.0 + i / 10 for i in range(12)])
    assert vs.judge_rank(small, GOAL, 3.0, mirrored=True).outcome == "no_change"
    big = segments([100.0] * 12, [50.0] * 12)
    assert vs.judge_rank(big, GOAL, 3.0, mirrored=False).outcome == "no_change"
    assert vs.judge_rank(big, GOAL, 3.0, mirrored=True).outcome == "improved"
    assert vs.judge_rank(segments([50.0] * 12, [100.0] * 12), GOAL, 3.0, mirrored=True).outcome == "worse"


def test_a_linear_drift_cancels_over_the_two_mirrored_rounds():
    drift = vs.split_layout(windows([100.0 + 2 * i for i in range(24)]), LAYOUT)
    v = vs.judge_rank(drift, GOAL, 3.0, mirrored=True)
    assert v.effect_pct == 0 and v.outcome == "no_change"


def test_missing_goal_values_are_refused():
    with pytest.raises(ValueError, match="need at least two windows"):
        vs.judge_rank(vs.split_layout(windows([None] * 24), LAYOUT), GOAL, 3.0, mirrored=True)


def test_verdicts_saved_before_the_rank_rule_still_load():
    old = {"outcome": "no_change", "effect_pct": 1, "ci_low_pct": 0, "ci_high_pct": 2, "windows_per_arm": 6, "fairness_ok": True}
    v = Verdict.model_validate(old)
    assert v.rule == "interval" and v.rank_shift is None


def ranked_tuner(rule="rank"):
    sc = load_scenario(D2)
    backend = scripted_backend(sc)
    cfg = EpisodeConfig(baseline_windows=6, block_windows=3, stable_windows=6, verdict_rule=rule)
    tuner = DoNothing(sc.task, backend, load_catalog(), cfg, None, None)
    tuner.governor.start()
    tuner.setup()
    return tuner, backend


def run_change(tuner, knob, target, value):
    cs = ChangeSet(
        changes=[Change(knob=knob, target=target, value=value)],
        hypothesis_id="h", evidence_ids=[], prediction=Prediction(tenant="t1", metric="p99_us", expected="improve"), rationale="r",
    )
    exp = tuner.state.new_experiment(cs)
    exp.verdict = tuner.runner.run(exp)
    exp.status = "measured"
    return exp


def test_a_real_fix_runs_both_rounds_and_ends_on_the_old_settings():
    tuner, backend = ranked_tuner()
    before = backend.values[("vcpu_pin", "t2")]
    exp = run_change(tuner, "vcpu_pin", "t2", "3")
    assert exp.verdict.outcome == "improved" and exp.verdict.windows_per_arm == 12
    assert exp.verdict.settled is True and backend.values[("vcpu_pin", "t2")] == before
    fresh = [e["data"] for e in tuner.audit.events if e["event"] == "fresh_windows"]
    assert fresh[-1]["discarded"] == 7 * FRESH_DISCARD


def test_a_change_that_does_nothing_stops_after_the_first_round():
    tuner, _ = ranked_tuner()
    exp = run_change(tuner, "net_busy_poll", "t1", 25)
    assert exp.verdict.outcome == "no_change" and exp.verdict.windows_per_arm == 6 and exp.verdict.rule == "rank"
    assert [e for e in tuner.audit.events if e["event"] == "stopped_after_first_round"]


def test_the_default_rule_is_unchanged():
    tuner, _ = ranked_tuner("interval")
    exp = run_change(tuner, "vcpu_pin", "t2", "3")
    assert EpisodeConfig().verdict_rule == "interval"
    assert exp.verdict.rule == "interval" and exp.verdict.windows_per_arm == 6


def test_scoring_uses_both_mirrored_rounds_and_leaves_the_fix_in_place():
    tuner, backend = ranked_tuner()
    tuner.commit(run_change(tuner, "vcpu_pin", "t2", "3"))
    score = tuner.score()
    assert score["goal_vs_baseline"]["outcome"] == "improved" and score["goal_vs_baseline"]["rule"] == "rank"
    assert score["goal_vs_baseline"]["windows_per_arm"] == 12
    assert backend.values[("vcpu_pin", "t2")] == "3"
