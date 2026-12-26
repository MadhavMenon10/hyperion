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
from hyperion.models import Change, HostMetrics, TenantMetrics, WindowMetrics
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


def test_a_scenario_without_a_loss_to_find_has_no_fixed_segment_and_takes_the_do_nothing_verdict():
    scenario = load_scenario(N1)
    start_reset, inject = scripted_within_reset(scenario, load_catalog(), scripted_backend)
    out = qualify_within_reset(scenario, load_catalog(), start_reset, inject, windows=4, settle_windows=1)
    assert out["design"]["segments"] == ["clean", "settle_faulted", "faulted", "settle_clean_end", "clean_end"]
    assert isinstance(out["qualified"], bool) and out["fixed_mean"] is None and out["kind_rule"].startswith("do_nothing, healthy")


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


DRIFT_PER_WINDOW = math.log(1.04) / 108


def run_with_undo(levels, drift, undo_result=True):
    scenario, start_reset, inject, made = driver(levels, drift=drift)
    calls = []

    def undo(backend):
        backend.log.append(("undo",))
        calls.append(backend)
        return undo_result() if callable(undo_result) else undo_result

    out = qualify_within_reset(scenario, load_catalog(), start_reset, inject, undo=undo)
    return out, made, calls


def test_the_detrend_removes_rising_drift_from_the_recovery():
    levels = {"2": 1000.0, "1": 1300.0, "3": 1030.0}
    raw, _, _ = run_with_undo(levels, DRIFT_PER_WINDOW, undo_result=False)
    fixed, _, _ = run_with_undo(levels, DRIFT_PER_WINDOW)
    assert raw["detrended"] is False and raw["recovery"] == pytest.approx(0.82, abs=0.01)
    assert fixed["detrended"] is True and fixed["recovery"] == pytest.approx(0.9, abs=0.001)
    assert fixed["drift_log_mean"] == pytest.approx(math.log(1.04), abs=1e-4)


def test_a_seventy_percent_fix_under_falling_drift_passes_only_without_the_detrend():
    levels = {"2": 1000.0, "1": 1300.0, "3": 1090.0}
    raw, _, _ = run_with_undo(levels, -DRIFT_PER_WINDOW, undo_result=False)
    fixed, _, _ = run_with_undo(levels, -DRIFT_PER_WINDOW)
    assert raw["fix_ok"] is True and raw["recovery"] > 0.75
    assert fixed["fix_ok"] is False and fixed["recovery"] == pytest.approx(0.7, abs=0.001)


def test_the_undo_runs_once_per_reset_after_the_fixed_segment_and_before_the_restore():
    _, made, calls = run_with_undo(LEVELS, 0.0)
    assert len(calls) == 6
    for be in made:
        events = [e[0] for e in be.log if e[0] in ("inject", "write", "undo")]
        assert events == ["inject", "write", "undo", "write"]


def test_without_an_undo_step_the_output_says_it_was_not_detrended():
    out, _ = run(windows=4, settle_windows=1)
    assert out["detrended"] is False and "no undo step" in out["detrend_note"]
    assert out["design"]["undo_ran"] == [False] * 6


def test_an_undo_that_runs_in_only_some_resets_is_not_detrended():
    flags = iter([True, True, False, True, True, True])
    out, _, _ = run_with_undo(LEVELS, DRIFT_PER_WINDOW, undo_result=lambda: next(flags))
    assert out["detrended"] is False and "5 of 6" in out["detrend_note"]


def test_segment_positions_are_the_mean_window_numbers_and_are_saved():
    out, _ = run(windows=4, settle_windows=2)
    first = out["design"]["segment_positions"][0]
    assert first == {"clean": 23.5, "faulted": 29.5, "fixed": 35.5, "clean_end": 41.5}


def test_the_statistics_detrend_each_reset_by_its_own_clean_to_clean_end_slope():
    resets, positions = [], []
    for slope in (0.001, -0.002, 0.0005, 0.0, 0.0015, -0.001):
        p = {"clean": 10.0, "faulted": 40.0, "fixed": 70.0, "clean_end": 100.0}
        at = lambda seg, base, slope=slope, p=p: base * math.exp(slope * (p[seg] - p["clean"]))
        resets.append({"clean": 100.0, "faulted": at("faulted", 150.0), "fixed": at("fixed", 105.0), "clean_end": at("clean_end", 100.0)})
        positions.append(p)
    out = qualstats.analyze_within_reset(resets, "minimize", 0.0, positions=positions)
    assert out["detrended"] is True
    assert out["loss_log_mean"] == pytest.approx(math.log(1.5))
    assert out["recovery"] == pytest.approx(0.9)


def test_run_undo_runs_the_scenarios_undo_script_only_when_it_exists(tmp_path):
    from hyperion.backend.kvm import TestbedConfig
    from hyperion.testbed import run_undo, undo_script

    bed = TestbedConfig(testbed_id="madhav-1", domains={"t1": "t1"}, vcpus={"t1": 2}, metrics_file=tmp_path / "m", repo_dir=tmp_path, warmup_s=0)
    ran = []

    class Rec:
        def __init__(self, allowed):
            self.allowed = allowed

        def run(self, argv, timeout=30.0):
            assert argv[0] in self.allowed
            ran.append(Path(argv[0]).relative_to(tmp_path).as_posix())
            return ""

    d4 = load_scenario(ROOT / "scenarios" / "d4.yaml")
    assert undo_script(d4) == "scripts/injectors/undo/d4.sh"
    assert run_undo(bed, d4, Rec) == [] and ran == []
    (tmp_path / "scripts" / "injectors" / "undo").mkdir(parents=True)
    (tmp_path / "scripts" / "injectors" / "undo" / "d4.sh").write_text("#!/bin/sh\n")
    assert len(run_undo(bed, d4, Rec)) == 1 and ran == ["scripts/injectors/undo/d4.sh"]
    assert undo_script(d4.model_copy(update={"injector": None})) is None


def test_every_undo_script_matches_an_injector_and_parses():
    import subprocess

    undo_dir = ROOT / "scripts" / "injectors" / "undo"
    scripts = sorted(undo_dir.glob("*.sh"))
    needed = {
        Path(sc.injector).name
        for sc in (load_scenario(f) for f in sorted((ROOT / "scenarios").glob("*.yaml")))
        if sc.kind == "diagnose" and sc.injector and (ROOT / sc.injector).is_file()
    }
    assert needed <= {p.name for p in scripts}, sorted(needed - {p.name for p in scripts})
    for p in scripts:
        assert (ROOT / "scripts" / "injectors" / p.name).is_file()
        assert 'source "$(dirname "$0")/../../testbed/common.sh"' in p.read_text()
        subprocess.run(["bash", "-n", str(p)], check=True)


def test_within_reset_output_carries_the_testbed_id():
    scenario, start_reset, inject, _ = driver(LEVELS)

    def on_najam():
        be = start_reset()
        be.testbed_id = "najam-1"
        return be

    out = qualify_within_reset(scenario, load_catalog(), on_najam, inject, windows=4, settle_windows=1)
    assert out["testbed_id"] == "najam-1"
    scripted, _ = run(windows=4, settle_windows=1)
    assert scripted["testbed_id"] == "scripted"


def test_resets_from_two_testbeds_are_refused():
    scenario, start_reset, inject, _ = driver(LEVELS)
    ids = iter(["madhav-1", "najam-1"] * 3)

    def mixed():
        be = start_reset()
        be.testbed_id = next(ids)
        return be

    with pytest.raises(ValueError, match="different testbeds"):
        qualify_within_reset(scenario, load_catalog(), mixed, inject, windows=4, settle_windows=1)


def test_within_reset_uses_the_testbeds_noise_floor(tmp_path, monkeypatch):
    import yaml

    from hyperion import testbeds

    scenario, start_reset, inject, _ = driver(LEVELS)
    task = scenario.task.model_copy()
    task.model_fields_set.discard("noise_floor_pct")
    scenario = scenario.model_copy(update={"task": task})
    (tmp_path / "najam-1").mkdir()
    (tmp_path / "najam-1" / "noise-floors.yaml").write_text(
        yaml.safe_dump({scenario.task.scenario_id: {"noise_floor_pct": 7.5, "runs": 6, "windows": 24, "date": "2026-12-03"}}), encoding="utf-8"
    )
    monkeypatch.setattr(testbeds, "_dir", tmp_path)

    def on_najam():
        be = start_reset()
        be.testbed_id = "najam-1"
        return be

    out = qualify_within_reset(scenario, load_catalog(), on_najam, inject, windows=4, settle_windows=1)
    assert "log(1 + 7.5%)" in out["rule"]


def _kind_run(scenario, levels, inject_value=None, improve_fix=None, sigma=0.0, seed=0, undo=False):
    rng = random.Random(seed)

    def start_reset():
        return ResetBackend(scenario.task.goal, levels, "2", 1.0, lambda: math.exp(rng.gauss(0.0, sigma)))

    def inject(backend):
        if inject_value is not None:
            backend.value = inject_value

    def undo_step(backend):
        if undo:
            backend.value = "2"
        return undo

    return qualify_within_reset(scenario, load_catalog(), start_reset, inject, undo=undo_step, improve_fix=improve_fix)


def _improve():
    return load_scenario(D2).model_copy(update={"kind": "improve", "true_cause": "none", "reference_fix": []})


def test_improve_qualifies_when_the_expert_fix_beats_the_segment_before_it_by_more_than_the_noise():
    better = [Change(knob="vcpu_pin", target="t2", value="3")]
    out = _kind_run(_improve(), {"2": 1000.0, "3": 800.0}, improve_fix=better, sigma=0.01)
    assert out["fix_source"] == "expert profile" and out["kind"] == "improve"
    assert out["improve_ok"] is True and out["qualified"] is True
    assert "fixed" in out["design"]["segments"] and out["gain_lcb"] > 0


def test_improve_fails_when_the_expert_fix_changes_nothing_and_skips_values_the_gate_refuses():
    fix = [Change(knob="vcpu_pin", target="t2", value="3"), Change(knob="vcpu_pin", target="t2", value="0")]
    out = _kind_run(_improve(), {"2": 1000.0, "3": 1000.0}, improve_fix=fix, sigma=0.01)
    assert out["qualified"] is False and out["improve_ok"] is False
    assert len(out["fix_skipped"]) == 1 and "vcpu_pin on t2" in out["fix_skipped"][0]


def test_improve_without_any_fix_cannot_qualify():
    out = _kind_run(_improve(), {"2": 1000.0}, sigma=0.01)
    assert out["qualified"] is False and out["improve_ok"] is None and "fixed" not in out["design"]["segments"]


def test_healthy_do_nothing_qualifies_only_when_the_clean_segments_are_stable():
    n1 = load_scenario(N1)
    quiet = _kind_run(n1, {"2": 1000.0}, sigma=0.002)
    assert quiet["qualified"] is True and quiet["loss_ucb"] < quiet["signal_threshold_log"]
    noisy = _kind_run(n1, {"2": 1000.0}, sigma=0.6, seed=3)
    assert noisy["noise_log_sd"] > math.log1p(0.03) and noisy["qualified"] is False


def test_healthy_do_nothing_fails_when_its_scenario_segment_does_harm_even_on_a_quiet_box():
    n1 = load_scenario(N1)
    harmful = _kind_run(n1, {"2": 1000.0, "1": 1100.0}, inject_value="1", sigma=0.002, undo=True)
    assert harmful["noise_log_sd"] <= math.log1p(0.03)
    assert harmful["loss_ucb"] >= harmful["signal_threshold_log"] and harmful["qualified"] is False


def test_healthy_do_nothing_still_qualifies_when_its_scenario_segment_changes_nothing_harmful():
    n1 = load_scenario(N1)
    harmless = _kind_run(n1, {"2": 1000.0, "1": 1000.0}, inject_value="1", sigma=0.002, undo=True)
    assert harmless["qualified"] is True and harmless["signal_ok"] is False


def test_the_no_harm_bound_mirrors_the_signal_bound_around_the_mean_loss():
    resets = [{"clean": 1000.0, "faulted": 1000.0 * f, "clean_end": 1000.0 * e} for f, e in ((1.01, 1.0), (1.03, 1.01), (0.99, 0.99), (1.02, 1.0), (1.0, 1.01), (1.04, 1.0))]
    stats = qualstats.analyze_within_reset(resets, "minimize", 3.0, 3.0, 0.75)
    assert stats["loss_ucb"] - stats["loss_log_mean"] == pytest.approx(stats["loss_log_mean"] - stats["loss_lcb"])
    assert stats["no_harm_ok"] is (stats["loss_ucb"] < stats["signal_threshold"])


def test_do_nothing_outside_tuning_qualifies_on_the_signal_test_alone():
    n2 = load_scenario(N1).model_copy(update={"true_cause": "outside_tuning"})
    out = _kind_run(n2, {"2": 1000.0, "1": 2000.0}, inject_value="1", sigma=0.01, undo=True)
    assert out["signal_ok"] is True and out["qualified"] is True and out["fix_ok"] is False
    flat = _kind_run(n2, {"2": 1000.0, "1": 1000.0}, inject_value="1", sigma=0.01, undo=True)
    assert flat["qualified"] is False


def test_diagnose_verdict_is_unchanged_by_the_kind_rules():
    out, _ = run(resets=6, sigma=0.01)
    assert out["qualified"] is (out["signal_ok"] and out["fix_ok"]) and out["kind_rule"].startswith("diagnose")


def test_a_window_with_cache_misses_fails_qualification():
    scenario, start_reset, inject, _ = driver(LEVELS)

    def leaky_reset():
        be = start_reset()
        real = be.measure_window

        def measure():
            w = real()
            if be.number % 5 == 0:
                w.tenants[scenario.task.goal.tenant].misses = 3
            return w

        be.measure_window = measure
        return be

    out = qualify_within_reset(scenario, load_catalog(), leaky_reset, inject, windows=3, settle_windows=1)
    clean, _ = run(windows=3, settle_windows=1)
    assert clean["qualified"] and clean["miss_windows"] == 0
    assert not out["qualified"] and out["miss_windows"] >= 1 and "cache misses" in out["kind_rule"]


def test_a_fix_that_harms_a_neighbour_beyond_the_guard_does_not_qualify():
    from hyperion.models import WindowMetrics
    from hyperion.qualify import fix_fairness

    scenario = load_scenario(D2)

    def rows(p99, neighbour):
        return [WindowMetrics.model_validate({"window": i, "host": {}, "tenants": {"t1": {"p99_us": p99}, "t2": {"throughput": neighbour}}}) for i in range(6)]

    fair = fix_fairness(scenario, [(rows(200, 90), rows(100, 88))] * 6)
    assert fair["fair"] is True and fair["guard_trips"] == 0
    unfair = fix_fairness(scenario, [(rows(200, 90), rows(100, 50))] * 6)
    assert unfair["fair"] is False and unfair["guard_trips"] == 6 and unfair["over_fairness_limit"] == ["t2.throughput"]
    limited = fix_fairness(scenario, [(rows(200, 90), rows(100, 77))] * 6)
    assert limited["guard_trips"] == 0 and limited["fair"] is False
