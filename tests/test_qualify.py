import itertools
import math
import random
from pathlib import Path

import pytest

from hyperion.catalog import load_catalog
from hyperion.models import HostMetrics, TenantMetrics, WindowMetrics
from hyperion.qualify import qualify
from hyperion.scenario import load_scenario

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
N1 = ROOT / "examples" / "scenarios" / "n1_healthy.yaml"


class FakeBackend:
    def __init__(self, goal, level, noise, drift_factor):
        self.goal = goal
        self.level = level
        self.noise = noise
        self.drift_factor = drift_factor
        self.measured = 0
        self.writes = 0

    def write_knob(self, spec, target, value):
        self.writes += 1
        self.level = self.fixed_level

    def measure_window(self):
        self.measured += 1
        value = self.level * self.drift_factor * self.noise()
        tenant = TenantMetrics(**{self.goal.metric: value})
        return WindowMetrics(window=self.measured, tenants={self.goal.tenant: tenant}, host=HostMetrics())


def make_factory(clean_level, faulted_level, fixed_level, sigma=0.0, drift=0.0, seed=0):
    rng = random.Random(seed)
    made = []

    def factory(scenario):
        index = len(made)
        be = FakeBackend(scenario.task.goal, clean_level if scenario.task.scenario_id == "N1" else faulted_level,
                         lambda: math.exp(rng.gauss(0.0, sigma)), math.exp(drift * index))
        be.fixed_level = fixed_level
        made.append(be)
        return be

    factory.made = made
    return factory


def run_qualify(factory, **kw):
    calls = []
    out = qualify(load_scenario(D2), load_scenario(N1), load_catalog(), factory, settle=lambda: calls.append(1), **kw)
    return out, calls


def test_fewer_than_six_blocks_are_refused_with_a_message_that_names_the_flag():
    for runs in (1, 3, 5):
        with pytest.raises(ValueError, match="--runs"):
            run_qualify(make_factory(1000, 2000, 1100), runs=runs)
    with pytest.raises(ValueError, match="--runs"):
        run_qualify(make_factory(1000, 2000, 1100), runs=32)


def test_every_run_is_settled_and_measures_one_extra_window_that_is_dropped():
    factory = make_factory(1000, 2000, 1100)
    out, settles = run_qualify(factory, runs=6, windows=5)
    assert len(settles) == 18
    assert len(factory.made) == 18
    assert all(be.measured == 6 for be in factory.made)
    assert sum(be.writes for be in factory.made) == 6
    assert out["design"]["dropped_windows"] == 1


def test_orders_are_recorded_each_used_once_and_follow_the_seed():
    out, _ = run_qualify(make_factory(1000, 2000, 1100), runs=6)
    orders = out["design"]["orders"]
    assert sorted(orders) == sorted([list(p) for p in itertools.permutations(["clean", "faulted", "fixed"])])
    assert [r["condition"] for r in out["runs"]] == [c for o in orders for c in o]
    again, _ = run_qualify(make_factory(1000, 2000, 1100), runs=6)
    assert again["design"]["orders"] == orders and again["design"]["seed"] == out["design"]["seed"]
    other, _ = run_qualify(make_factory(1000, 2000, 1100), runs=6, seed=out["design"]["seed"] + 1)
    assert other["design"]["seed"] != out["design"]["seed"]
    second, _ = run_qualify(make_factory(1000, 2000, 1100), runs=6, attempt=2)
    assert second["design"]["attempt"] == 2 and second["design"]["seed"] != out["design"]["seed"]


def test_drift_across_the_runs_does_not_create_a_loss():
    out, _ = run_qualify(make_factory(1000, 1000, 1000, drift=0.01), runs=6)
    assert abs(out["loss_log_mean"]) < 1e-3
    assert out["signal_ok"] is False and out["qualified"] is False


def test_a_clear_fault_with_a_good_fix_qualifies_and_reports_every_key():
    out, _ = run_qualify(make_factory(1000, 2000, 1100, sigma=0.03, seed=5), runs=6)
    assert out["qualified"] is True and out["signal_ok"] and out["fix_ok"]
    assert out["rule"].startswith("screening rule") and "decisions.md entry 7" in out["rule"]
    assert out["loss_pct"] > 90 and out["recovery"] == pytest.approx(0.9, abs=0.1)
    for key in ("clean_mean", "clean_run_means", "noise_log_sd_pct", "faulted_mean", "fixed_mean", "loss_pct", "recovery", "qualified", "rule",
                "reference_fix_problems", "design", "runs", "noise_log_sd", "noise_sd_ci", "loss_log_mean", "loss_lcb",
                "recovery_contrast_mean", "recovery_contrast_lcb", "recovery_fieller_ci", "permutation_p", "carryover"):
        assert key in out
    assert "noise_pct" not in out
    assert out["noise_log_sd_pct"] == pytest.approx(100 * out["noise_log_sd"], abs=0.01)
    assert set(out["design"]) >= {"blocks", "seed", "attempt", "orders"}
    assert len(out["runs"]) == 18 and set(out["runs"][0]) == {"block", "position", "condition", "value"}
    assert set(out["permutation_p"]) == {"loss", "recovery"}


def test_a_fix_that_recovers_only_half_no_longer_qualifies():
    out, _ = run_qualify(make_factory(1000, 2000, 1500, sigma=0.01, seed=6), runs=6)
    assert out["signal_ok"] is True and out["fix_ok"] is False and out["qualified"] is False


def test_the_output_is_json_serialisable():
    import json

    out, _ = run_qualify(make_factory(1000, 2000, 1100, sigma=0.03, seed=7), runs=6)
    json.dumps(out)


def test_default_windows_are_24_for_qualify_and_noise():
    import inspect

    from hyperion.cli import _parser

    args = _parser().parse_args(["qualify", "--scenario", "a.yaml", "--clean", "b.yaml"])
    assert args.windows == 24 and args.runs == 6
    assert _parser().parse_args(["noise", "--scenario", "a.yaml"]).windows == 24
    assert inspect.signature(qualify).parameters["windows"].default == 24
