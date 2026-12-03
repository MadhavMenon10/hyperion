import json
import math
import random
import statistics
from pathlib import Path

import pytest

from hyperion import qualstats
from hyperion.backend.kvm import FileMetricsSource
from hyperion.catalog import load_catalog
from hyperion.cli import _parser, main
from hyperion.models import HostMetrics, TenantMetrics, WindowMetrics
from hyperion.qualify import qualify_within_reset, scripted_within_reset
from hyperion.scenario import load_scenario, scripted_backend

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
N1 = ROOT / "examples" / "scenarios" / "n1_healthy.yaml"
SEGMENTS = ["clean", "settle_faulted", "faulted", "settle_fixed", "fixed", "settle_clean_end", "clean_end"]


class ResetBackend:
    def __init__(self, goal, levels, start_value, factor, noise, drift=0.0, log=None):
        self.goal = goal
        self.levels = levels
        self.value = start_value
        self.factor = factor
        self.noise = noise
        self.drift = drift
        self.number = 0
        self.log = log if log is not None else []

    def read_knob(self, spec, target):
        self.log.append(("read", spec.name, target, self.value))
        return self.value

    def write_knob(self, spec, target, value):
        self.log.append(("write", spec.name, target, value))
        self.value = value

    def restart(self, target, kind):
        self.log.append(("restart", target, kind))

    def measure_window(self):
        self.number += 1
        level = self.levels[self.value] * self.factor * math.exp(self.drift * self.number) * self.noise()
        return WindowMetrics(window=self.number, tenants={self.goal.tenant: TenantMetrics(**{self.goal.metric: level})}, host=HostMetrics())


def driver(levels, reset_sd=0.0, sigma=0.0, drift=0.0, seed=0, scenario_path=D2):
    rng = random.Random(seed)
    scenario = load_scenario(scenario_path)
    made = []

    def start_reset():
        be = ResetBackend(scenario.task.goal, levels, "2", math.exp(rng.gauss(0.0, reset_sd)), lambda: math.exp(rng.gauss(0.0, sigma)), drift)
        made.append(be)
        return be

    def inject(backend):
        backend.log.append(("inject",))
        backend.value = "1"

    return scenario, start_reset, inject, made


LEVELS = {"2": 1000.0, "1": 2000.0, "3": 1000.0}


def run(levels=LEVELS, **kw):
    driver_kw = {k: kw.pop(k) for k in ("reset_sd", "sigma", "drift", "seed") if k in kw}
    scenario, start_reset, inject, made = driver(levels, **driver_kw)
    out = qualify_within_reset(scenario, load_catalog(), start_reset, inject, **kw)
    return out, made


def test_fewer_than_four_resets_are_refused_with_a_message_that_names_the_flag():
    with pytest.raises(ValueError, match="--resets"):
        run(resets=3)


def test_every_reset_measures_clean_faulted_fixed_and_clean_again_in_that_order():
    out, made = run(windows=5, settle_windows=2)
    assert len(made) == 6
    assert out["design"]["segments"] == SEGMENTS
    by_reset = {}
    for r in out["runs"]:
        by_reset.setdefault(r["reset"], []).append(r)
    for rows in by_reset.values():
        assert [r["segment"] for r in rows] == SEGMENTS
        assert [r["condition"] for r in rows] == ["clean", "settle", "faulted", "settle", "fixed", "settle", "clean"]
        assert [len(r["windows"]) for r in rows] == [5, 2, 5, 2, 5, 2, 5]
        assert rows[0]["window_numbers"] == [22, 26] and rows[-1]["window_numbers"] == [43, 47]
        assert all(r["value"] is None for r in rows if r["condition"] == "settle")


def test_the_clean_value_is_read_before_injection_and_written_back_before_the_final_clean_segment():
    _, made = run(windows=3, settle_windows=1)
    for be in made:
        events = [e for e in be.log if e[0] in ("read", "inject", "write")]
        assert events == [("read", "vcpu_pin", "t2", "2"), ("inject",), ("write", "vcpu_pin", "t2", "3"), ("write", "vcpu_pin", "t2", "2")]


def test_a_clear_fault_with_a_good_fix_qualifies_and_reports_every_key():
    out, _ = run(sigma=0.02, seed=3)
    assert out["qualified"] is True and out["signal_ok"] and out["fix_ok"]
    assert out["loss_pct"] == pytest.approx(100.0, abs=5.0)
    assert out["recovery"] == pytest.approx(1.0, abs=0.05)
    for key in ("noise_log_sd", "noise_sd_ci", "loss_lcb", "signal_threshold_log", "drift_log_mean", "drift_log_ci", "recovery_fieller_ci", "permutation_p", "clean_reset_means"):
        assert key in out
    assert out["design"]["design"] == "within_reset" and out["design"]["resets"] == 6


def test_reset_to_reset_shifts_do_not_enter_the_noise_or_block_qualification():
    out, _ = run(reset_sd=0.33, sigma=0.01, seed=5)
    spread = statistics.stdev(math.log(m) for m in out["clean_reset_means"])
    assert spread > 0.15
    assert out["noise_log_sd"] < 0.03
    assert out["qualified"] is True


def test_a_fix_that_recovers_only_half_does_not_qualify():
    out, _ = run(levels={"2": 1000.0, "1": 2000.0, "3": 1500.0}, sigma=0.01, seed=7)
    assert out["signal_ok"] is True and out["fix_ok"] is False and out["qualified"] is False
    assert out["recovery"] == pytest.approx(0.5, abs=0.05)


def test_a_fault_inside_the_noise_does_not_qualify():
    out, _ = run(levels={"2": 1000.0, "1": 1030.0, "3": 1000.0}, sigma=0.03, seed=11)
    assert out["signal_ok"] is False and out["qualified"] is False


def test_drift_inside_a_reset_is_reported_and_counted_as_noise():
    out, _ = run(drift=0.0004, windows=24, settle_windows=12)
    clean_end_gap = 0.0004 * (24 + 12 + 24 + 12 + 24 + 12)
    assert out["drift_log_mean"] == pytest.approx(clean_end_gap, rel=0.01)
    assert out["noise_log_sd"] == pytest.approx(clean_end_gap / math.sqrt(2), rel=0.01)


def test_the_backlog_is_dropped_before_every_settle_segment_and_recorded():
    scenario, start_reset, inject, _ = driver(LEVELS)
    calls = []

    def drop(backend):
        calls.append(backend)
        return 4

    out = qualify_within_reset(scenario, load_catalog(), start_reset, inject, drop, windows=3, settle_windows=1)
    assert len(calls) == 6 * 3
    assert [r["backlog_dropped"] for r in out["runs"][:7]] == [0, 4, 0, 4, 0, 4, 0]


def test_a_restart_knob_is_restarted_after_the_fix_and_after_the_restore():
    d12 = load_scenario(ROOT / "scenarios" / "d12.yaml")
    fix = d12.reference_fix[0]
    log = []

    def start_reset():
        return ResetBackend(d12.task.goal, {"clean": 2500.0, "bad": 1200.0, fix["value"]: 2500.0}, "clean", 1.0, lambda: 1.0, log=log)

    def inject(backend):
        backend.value = "bad"

    out = qualify_within_reset(d12, load_catalog(), start_reset, inject, windows=3, settle_windows=1)
    restarts = [e for e in log if e[0] == "restart"]
    assert restarts == [("restart", "t1", "service")] * 12
    assert out["fix_ok"] is True


def test_a_scenario_without_a_loss_to_find_has_no_fixed_segment_and_no_verdict():
    scenario = load_scenario(N1)
    start_reset, inject = scripted_within_reset(scenario, load_catalog(), scripted_backend)
    out = qualify_within_reset(scenario, load_catalog(), start_reset, inject, windows=4, settle_windows=1)
    assert out["design"]["segments"] == ["clean", "settle_faulted", "faulted", "settle_clean_end", "clean_end"]
    assert out["qualified"] is None and out["fixed_mean"] is None


def test_the_saved_output_is_json_and_every_segment_window_loads():
    out, _ = run(windows=5, settle_windows=2)
    again = json.loads(json.dumps(out))
    loaded = [WindowMetrics.model_validate(w) for r in again["runs"] for w in r["windows"]]
    assert len(loaded) == 6 * (4 * 5 + 3 * 2)
    lo, hi = again["design"]["measured_window_numbers"]
    assert all(lo <= w.window <= hi for w in loaded)
    assert again["design"]["skip_windows"] == 20 and again["design"]["dropped_windows"] == 1
    conditions = {r["condition"] for r in again["runs"]}
    assert conditions == {"clean", "faulted", "fixed", "settle"}


def test_the_scripted_cli_defaults_to_the_within_reset_design(capsys):
    args = _parser().parse_args(["qualify", "--scenario", str(D2), "--clean", str(N1)])
    assert args.design == "within" and args.resets == 6 and args.settle_windows == 12 and args.windows == 24
    assert main(["qualify", "--scenario", str(D2), "--clean", str(N1), "--windows", "4", "--settle-windows", "1"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["design"]["design"] == "within_reset" and out["qualified"] is True


def test_the_across_design_is_still_available(capsys):
    assert main(["qualify", "--design", "across", "--scenario", str(D2), "--clean", str(N1), "--windows", "4"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert "blocks" in out["design"]


def test_dropping_the_backlog_skips_whole_windows_and_keeps_a_half_written_one(tmp_path):
    path = tmp_path / "metrics.jsonl"
    path.write_text("")
    source = FileMetricsSource(path, timeout_s=0.0, sleep=lambda s: None)
    line = lambda n: json.dumps(WindowMetrics(window=n, tenants={}, host=HostMetrics()).model_dump()) + "\n"
    third = line(3)
    path.write_text(line(1) + line(2) + third[:10])
    assert source.drop_backlog() == 2
    with path.open("a") as fh:
        fh.write(third[10:] + line(4))
    assert source.next_window().window == 3
    assert source.next_window().window == 4


def test_the_within_reset_noise_is_the_sd_of_one_clean_segment_from_the_two_per_reset():
    resets = [{"clean": 100.0, "faulted": 200.0, "fixed": 100.0, "clean_end": 100.0 * math.exp(d)} for d in (0.02, -0.02, 0.02, -0.02)]
    out = qualstats.analyze_within_reset(resets, "minimize", 0.0)
    assert out["noise_log_sd"] == pytest.approx(0.02 / math.sqrt(2))
    assert out["drift_log_mean"] == pytest.approx(0.0)


def test_maximize_goals_count_a_drop_as_the_loss():
    resets = [{"clean": 100.0, "faulted": 50.0, "fixed": 100.0, "clean_end": 100.0 * math.exp(d)} for d in (0.01, -0.01, 0.0, 0.005, -0.005, 0.0)]
    out = qualstats.analyze_within_reset(resets, "maximize", 2.0)
    assert out["loss_log_mean"] == pytest.approx(math.log(2), abs=0.01)
    assert out["signal_ok"] is True and out["fix_ok"] is True


class LeftoverLoadBackend(ResetBackend):
    loaded = False

    def measure_window(self):
        window = super().measure_window()
        if self.loaded and self.value == "2":
            tenant = window.tenants[self.goal.tenant]
            window.tenants[self.goal.tenant] = tenant.model_copy(update={self.goal.metric: 1300.0})
        return window


def test_a_load_the_restore_leaves_behind_cannot_shrink_the_gap_the_fix_must_close():
    scenario = load_scenario(D2)

    def start_reset():
        return LeftoverLoadBackend(scenario.task.goal, {"2": 1000.0, "1": 2000.0, "3": 1300.0}, "2", 1.0, lambda: 1.0)

    def inject(backend):
        backend.loaded = True
        backend.value = "1"

    out = qualify_within_reset(scenario, load_catalog(), start_reset, inject, windows=3, settle_windows=1)
    assert out["recovery"] == pytest.approx(0.7)
    assert out["fix_ok"] is False and out["qualified"] is False
    assert out["drift_log_mean"] == pytest.approx(math.log(1.3), abs=1e-4)
