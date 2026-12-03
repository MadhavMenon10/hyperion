import itertools
import json
import math
import random
from pathlib import Path

import pytest

from hyperion import latency_hist as lh
from hyperion.catalog import load_catalog
from hyperion.models import HostMetrics, LatencyHist, TenantMetrics, WindowMetrics
from hyperion.qualify import qualify
from hyperion.scenario import load_scenario

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
N1 = ROOT / "examples" / "scenarios" / "n1_healthy.yaml"


class FakeBackend:
    def __init__(self, goal, level, noise, drift_factor, first_number=1, step=1, spike_until=0, hist=False):
        self.goal = goal
        self.level = level
        self.noise = noise
        self.drift_factor = drift_factor
        self.number = first_number - step
        self.step = step
        self.spike_until = spike_until
        self.hist = hist
        self.measured = 0
        self.writes = 0

    def write_knob(self, spec, target, value):
        self.writes += 1
        self.level = self.fixed_level

    def measure_window(self):
        self.measured += 1
        self.number += self.step
        value = self.level * self.drift_factor * self.noise()
        if self.number <= self.spike_until:
            value *= 10.0
        tenant = TenantMetrics(**{self.goal.metric: value})
        hist = LatencyHist(counts={lh.bucket_index(value): 12500}) if self.hist else None
        return WindowMetrics(window=self.number, tenants={self.goal.tenant: tenant}, host=HostMetrics(), latency_hist=hist)


def make_factory(clean_level, faulted_level, fixed_level, sigma=0.0, drift=0.0, seed=0, hist_for=None, **backend_kw):
    rng = random.Random(seed)
    made = []

    def factory(scenario):
        index = len(made)
        be = FakeBackend(scenario.task.goal, clean_level if scenario.task.scenario_id == "N1" else faulted_level,
                         lambda: math.exp(rng.gauss(0.0, sigma)), math.exp(drift * index),
                         **{**backend_kw, **({"hist": hist_for(index)} if hist_for else {})})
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


def test_every_run_is_settled_and_measures_the_skipped_window_the_dropped_one_and_the_measured_ones():
    factory = make_factory(1000, 2000, 1100)
    out, settles = run_qualify(factory, runs=6, windows=5)
    assert len(settles) == 18
    assert len(factory.made) == 18
    assert all(be.measured == 20 + 1 + 5 for be in factory.made)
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
    assert len(out["runs"]) == 18 and set(out["runs"][0]) == {"block", "position", "condition", "value", "windows"}
    assert out["statistic"] == "window_mean" and out["design"]["skip_windows"] == 20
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
    assert args.windows == 24 and args.runs == 6 and args.skip_windows == 20
    assert _parser().parse_args(["noise", "--scenario", "a.yaml"]).windows == 24
    assert inspect.signature(qualify).parameters["windows"].default == 24


def numbers(run):
    return [w["window"] for w in run["windows"]]


def test_each_run_measures_windows_22_to_26_with_the_default_skip():
    out, _ = run_qualify(make_factory(1000, 2000, 1100), runs=6, windows=5)
    assert all(numbers(r) == [22, 23, 24, 25, 26] for r in out["runs"])
    assert out["design"]["skip_windows"] == 20 and out["design"]["dropped_windows"] == 1
    assert out["design"]["measured_window_numbers"] == [22, 26]
    out24, _ = run_qualify(make_factory(1000, 2000, 1100), runs=6)
    assert all(numbers(r) == list(range(22, 46)) for r in out24["runs"])
    assert out24["design"]["measured_window_numbers"] == [22, 45]


@pytest.mark.parametrize("skip,first", [(0, 2), (10, 12), (30, 32)])
def test_the_skip_is_a_setting(skip, first):
    factory = make_factory(1000, 2000, 1100)
    out, _ = run_qualify(factory, runs=6, windows=5, skip_windows=skip)
    assert all(numbers(r) == list(range(first, first + 5)) for r in out["runs"])
    assert all(be.measured == skip + 1 + 5 for be in factory.made)
    assert out["design"]["measured_window_numbers"] == [first, first + 4]


def test_the_skip_goes_by_window_number_not_by_how_many_windows_were_measured():
    factory = make_factory(1000, 2000, 1100, first_number=7)
    out, _ = run_qualify(factory, runs=6, windows=5)
    assert all(numbers(r) == [22, 23, 24, 25, 26] for r in out["runs"])
    assert all(be.measured == (21 - 7 + 1) + 5 for be in factory.made)


def test_a_backend_whose_windows_never_pass_the_skip_is_an_error():
    with pytest.raises(ValueError, match="never passed window 20"):
        run_qualify(make_factory(1000, 2000, 1100, first_number=1, step=0), runs=6, windows=5)
    with pytest.raises(ValueError, match="--skip-windows"):
        run_qualify(make_factory(1000, 2000, 1100), runs=6, skip_windows=-1)


def test_the_post_reset_spike_is_left_out_of_every_run_value():
    spiky = make_factory(1000, 2000, 1100, spike_until=21)
    out, _ = run_qualify(spiky, runs=6, windows=5)
    assert {r["condition"]: r["value"] for r in out["runs"]} == {"clean": 1000.0, "faulted": 2000.0, "fixed": 1100.0}
    unskipped, _ = run_qualify(make_factory(1000, 2000, 1100, spike_until=21), runs=6, windows=5, skip_windows=0)
    assert {r["condition"]: r["value"] for r in unskipped["runs"]}["clean"] == 10000.0


def test_latency_goals_use_the_request_percentile_of_the_merged_measured_windows():
    out, _ = run_qualify(make_factory(1000, 2000, 1100, hist_for=lambda i: True, spike_until=21), runs=6, windows=5)
    assert out["statistic"] == "request_percentile"
    by = {r["condition"]: r["value"] for r in out["runs"]}
    assert by["clean"] == pytest.approx(1000, rel=0.01) and by["faulted"] == pytest.approx(2000, rel=0.01) and by["fixed"] == pytest.approx(1100, rel=0.01)
    assert all(w["latency_hist"] for r in out["runs"] for w in r["windows"])
    merged = lh.merge(LatencyHist.model_validate(w["latency_hist"]) for w in out["runs"][0]["windows"])
    assert out["runs"][0]["value"] == round(lh.percentile(merged, 0.99), 2)


def test_one_measured_window_without_a_histogram_puts_every_run_on_the_window_mean():
    out, _ = run_qualify(make_factory(1000, 2000, 1100, hist_for=lambda i: i != 7), runs=6, windows=5)
    assert out["statistic"] == "window_mean"
    assert all(r["value"] in (1000.0, 2000.0, 1100.0) for r in out["runs"])


def test_goals_that_are_not_latency_percentiles_use_the_window_mean_even_with_histograms():
    faulted, clean = load_scenario(D2), load_scenario(N1)
    for sc in (faulted, clean):
        sc.task.goal.metric = "rps"
        sc.task.goal.direction = "maximize"
    out = qualify(faulted, clean, load_catalog(), make_factory(2000, 1000, 1900, hist_for=lambda i: True), settle=lambda: None, runs=6, windows=5)
    assert out["statistic"] == "window_mean"
    assert {r["condition"]: r["value"] for r in out["runs"]} == {"clean": 2000.0, "faulted": 1000.0, "fixed": 1900.0}


def test_the_saved_output_is_json_and_every_run_window_loads():
    out, _ = run_qualify(make_factory(1000, 2000, 1100, hist_for=lambda i: True), runs=6, windows=5)
    again = json.loads(json.dumps(out))
    assert len(again["runs"]) == 18
    loaded = [WindowMetrics.model_validate(w) for r in again["runs"] for w in r["windows"]]
    assert len(loaded) == 18 * 5 and all(w.latency_hist is not None and w.window > 20 for w in loaded)


class RestartBackend(FakeBackend):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.pending = None
        self.restarts = []

    def write_knob(self, spec, target, value):
        self.writes += 1
        self.pending = self.fixed_level

    def restart(self, target, kind):
        self.restarts.append((target, kind))
        if self.pending is not None:
            self.level = self.pending


def test_a_restart_only_reference_fix_is_restarted_in_the_fixed_runs():
    made = []
    d12 = load_scenario(ROOT / "scenarios" / "d12.yaml")

    def factory(scenario):
        clean = scenario.task.scenario_id == "N1"
        be = RestartBackend(d12.task.goal, 2500.0 if clean else 1200.0, lambda: 1.0, 1.0)
        be.fixed_level = 2500.0
        made.append(be)
        return be

    out = qualify(d12, load_scenario(N1), load_catalog(), factory, settle=lambda: None)
    restarted = [be for be in made if be.restarts]
    assert len(restarted) == 6 and all(be.restarts == [("t1", "service")] for be in restarted)
    assert out["recovery"] == 1.0 and out["fix_ok"] is True


def test_a_fix_without_restart_knobs_never_restarts():
    made = []

    def factory(scenario):
        be = RestartBackend(scenario.task.goal, 1000.0 if scenario.task.scenario_id == "N1" else 2000.0, lambda: 1.0, 1.0)
        be.fixed_level = 1000.0
        made.append(be)
        return be

    qualify(load_scenario(D2), load_scenario(N1), load_catalog(), factory, settle=lambda: None)
    assert all(be.restarts == [] for be in made)


def test_the_clean_arm_runs_with_the_scenario_workloads():
    seen = []
    d10 = load_scenario(ROOT / "scenarios" / "d10.yaml")

    def factory(scenario):
        seen.append((scenario.task.scenario_id, list(scenario.workloads)))
        be = FakeBackend(d10.task.goal, 1000.0 if scenario.task.scenario_id == "N1" else 2000.0, lambda: 1.0, 1.0)
        be.fixed_level = 1000.0
        return be

    out = qualify(d10, load_scenario(N1), load_catalog(), factory, settle=lambda: None)
    assert [w for sid, w in seen if sid == "N1"] and all(w == ["fio"] for _, w in seen)
    assert out["design"]["workloads"] == ["fio"]
