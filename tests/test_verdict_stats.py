import json
import logging
import math
from pathlib import Path

import numpy as np
import pytest
import yaml

from hyperion import latency_hist as lh
from hyperion import verdictstats as vs
from hyperion.backend.replay import RecordingBackend
from hyperion.catalog import load_catalog
from hyperion.cli import main
from hyperion.grader import grade
from hyperion.models import Goal, HostMetrics, LatencyHist, TenantMetrics, WindowMetrics
from hyperion.reading import verdict_reading
from hyperion.scenario import load_scenario
from hyperion.stats import judge as legacy_judge

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
GOAL = Goal(tenant="t1", metric="p99_us", direction="minimize")
FLOOR = 0.0


def window(i, p99, hist=None):
    return WindowMetrics.model_construct(
        window=i, tenants={"t1": TenantMetrics.model_construct(p99_us=p99, rps=2500.0)}, host=HostMetrics.model_construct(), latency_hist=hist
    )


def split(windows, layout):
    segments, cursor = [], 0
    for arm, n in layout:
        segments.append(vs.Segment(arm, list(windows[cursor : cursor + n])))
        cursor += n
    return segments


def ar1_series(rng, n, length, phi, sigma, drift, effect=0.0, new_idx=()):
    x = np.empty((n, length))
    x[:, 0] = rng.normal(size=n) * sigma
    scale = math.sqrt(1 - phi * phi)
    for t in range(1, length):
        x[:, t] = phi * x[:, t - 1] + scale * sigma * rng.normal(size=n)
    y = 100.0 + drift * np.arange(length) + x
    if effect:
        y[:, list(new_idx)] -= effect
    return y


LAYOUT = vs.layout_for("interleaved_b3")
PIECE = vs.span(LAYOUT)
NEW_IDX_24 = [12 + i for i in range(3, 9)]


def verdicts(y, calibration=None, scenario_id=None):
    out = []
    for row in y:
        ws = [window(i, float(v)) for i, v in enumerate(row)]
        out.append(vs.judge(split(ws[12:], LAYOUT), GOAL, FLOOR, ws[:12], calibration=calibration, scenario_id=scenario_id))
    return out


NEW_OLD_OLD_NEW = [("new", 5), ("old", 10), ("new", 5)]


@pytest.mark.parametrize(
    "shape,design,layout,old,new",
    [
        ("interleaved_b3", "interleaved", vs.layout_for("interleaved_b3"), [0, 1, 2, 9, 10, 11], [3, 4, 5, 6, 7, 8]),
        ("interleaved_b5", "interleaved", NEW_OLD_OLD_NEW, list(range(5, 15)), [0, 1, 2, 3, 4, 15, 16, 17, 18, 19]),
        ("before_after_w6", "before_after", vs.layout_for("before_after_w6"), list(range(6)), list(range(6, 12))),
        ("before_after_w10", "before_after", vs.layout_for("before_after_w10"), list(range(10)), list(range(10, 20))),
    ],
)
def test_the_verdict_keeps_every_measured_window_because_the_runner_discards_at_switches(shape, design, layout, old, new):
    segments: list[vs.Segment] = []
    i = 0
    for arm, n in layout:
        for _ in range(n):
            vs.add_window(segments, arm, window(i, 100.0))
            i += 1
    assert vs.WASHOUT == 0
    assert vs.shape_key(design, segments) == shape
    arms = vs.kept(segments)
    assert [w.window for w in arms["old"]] == old
    assert [w.window for w in arms["new"]] == new
    if design == "interleaved":
        assert fmean_of(old) == fmean_of(new)


@pytest.mark.parametrize(
    "shape,old,new",
    [
        ("interleaved_b3", [2, 3, 4, 15, 16, 17], [7, 8, 9, 10, 11, 12]),
        ("before_after_w6", [2, 3, 4, 5, 6, 7], [10, 11, 12, 13, 14, 15]),
    ],
)
def test_calibration_pieces_leave_the_runners_gaps_and_stay_balanced(shape, old, new):
    layout = vs.layout_for(shape)
    gap = vs.SWITCH_GAP
    assert gap == 2 and vs.span(layout) == sum(n for _, n in layout) + gap * len(layout)
    stretch = [window(i, 100.0) for i in range(vs.span(layout))]
    arms = vs.kept(vs.split_layout(stretch, layout, gap))
    assert [w.window for w in arms["old"]] == old
    assert [w.window for w in arms["new"]] == new
    if shape.startswith("interleaved"):
        assert fmean_of(old) == fmean_of(new)


def fmean_of(xs):
    return sum(xs) / len(xs)


def test_adjacent_blocks_of_the_same_arm_form_one_segment():
    segments: list[vs.Segment] = []
    for i, arm in enumerate(["old"] * 3 + ["new"] * 6 + ["old"] * 3):
        vs.add_window(segments, arm, window(i, 1.0))
    assert [(s.arm, len(s.windows)) for s in segments] == [("old", 3), ("new", 6), ("old", 3)]


@pytest.mark.parametrize("phi", [0.6, 0.8])
def test_legacy_judge_says_improved_too_often_with_no_effect(phi):
    rng = np.random.default_rng(31)
    y = ar1_series(rng, 150, 12, phi, 10.0, 0.1)
    hits = [legacy_judge(list(r[[0, 1, 2, 9, 10, 11]]), list(r[3:9]), "minimize", FLOOR).outcome == "improved" for r in y]
    assert np.mean(hits) > 0.08


@pytest.mark.parametrize("phi", [0.6, 0.8])
def test_default_rule_is_conservative_with_no_effect_and_detects_a_large_effect(phi):
    rng = np.random.default_rng(32)
    null = verdicts(ar1_series(rng, 2000, 24, phi, 10.0, 0.1))
    assert np.mean([v.outcome == "improved" for v in null]) <= 0.05
    big = verdicts(ar1_series(rng, 1000, 24, phi, 10.0, 0.1, effect=30.0, new_idx=NEW_IDX_24))
    assert np.mean([v.outcome == "improved" for v in big]) >= 0.5
    assert all(v.calibration == "default" and v.statistic == "window_mean" and v.windows_per_arm == 6 for v in null)


def test_calibrated_rule_holds_its_false_positive_rate_and_detects_three_sigma():
    fp, power = [], []
    for rep in range(20):
        rng = np.random.default_rng(100 + rep)
        stretch = ar1_series(rng, 1, 12 + 39 * PIECE, 0.8, 10.0, 0.1)[0]
        windows = [window(i, float(v)) for i, v in enumerate(stretch)]
        cal = vs.build_calibration("t", GOAL, {"healthy": windows}, ["interleaved_b3"], {"S": "healthy"})
        assert len(cal.data["shapes"]["interleaved_b3"]["states"]["healthy"]["ratios"]) == 39
        fp += [v.outcome == "improved" for v in verdicts(ar1_series(rng, 150, 24, 0.8, 10.0, 0.1), cal, "S")]
        hit = verdicts(ar1_series(rng, 150, 24, 0.8, 10.0, 0.1, effect=30.0, new_idx=NEW_IDX_24), cal, "S")
        power += [v.outcome == "improved" and v.calibration == "testbed" for v in hit]
    assert np.mean(fp) <= 0.05
    assert np.mean(power) >= 0.80


EDGES = lh.GROWTH ** np.arange(lh.BUCKETS + 1)


def lognormal_probs(median, sigma_ln):
    z = (np.log(EDGES) - math.log(median)) / sigma_ln
    p = np.diff(0.5 * (1.0 + np.array([math.erf(v / math.sqrt(2.0)) for v in z])))
    return p / p.sum()


def shifted(p, buckets):
    out = np.zeros_like(p)
    k = round(buckets)
    out[k:] = p[: lh.BUCKETS - k]
    return out / out.sum()


STATE_PARAMS = {
    "healthy": {"median": 600.0, "p_stall": 0.0, "f": 0.015, "k": 8.0},
    "rare_spike": {"median": 766.0, "p_stall": 0.12, "f": 0.015, "k": 8.0},
    "bursty": {"median": 900.0, "p_stall": 0.30, "f": 0.08, "k": 5.0},
}


def hist_windows(rng, state, n, start=0):
    prm = STATE_PARAMS[state]
    base = lognormal_probs(prm["median"], 0.35)
    slow = shifted(base, math.log(prm["k"]) / math.log(lh.GROWTH))
    out = []
    for i in range(n):
        stalled = rng.random() < prm["p_stall"]
        f = min(max(prm["f"] * math.exp(0.7 * rng.normal()), 0.002), 0.3) if stalled else 0.0
        counts = rng.multinomial(12500, (1 - f) * base + f * slow)
        nz = np.flatnonzero(counts)
        hist = LatencyHist.model_construct(v=1, base_us=1.0, growth=lh.GROWTH, counts={int(j): int(counts[j]) for j in nz})
        out.append(window(start + i, lh.percentile(hist, 0.99), hist))
    return out


def test_statistic_is_the_request_percentile_for_latency_goals_and_the_window_mean_otherwise():
    rng = np.random.default_rng(1)
    ws = hist_windows(rng, "healthy", 8)
    arms = {"old": ws[:4], "new": ws[4:]}
    assert vs.choose_statistic(arms, GOAL) == "request_percentile"
    rps = Goal(tenant="t1", metric="rps", direction="maximize")
    assert vs.choose_statistic(arms, rps) == "window_mean"
    merged = lh.merge(w.latency_hist for w in arms["old"])
    assert vs.arm_value(arms["old"], GOAL, "request_percentile") == lh.percentile(merged, 0.99)
    assert vs.arm_value(arms["old"], rps, "window_mean") == 2500.0


def test_one_window_without_a_histogram_switches_both_arms_to_the_window_mean():
    rng = np.random.default_rng(2)
    ws = hist_windows(rng, "healthy", 24)
    ws[17] = window(17, ws[17].tenants["t1"].p99_us)
    v = vs.judge(split(ws[12:], LAYOUT), GOAL, FLOOR, ws[:12])
    assert v.statistic == "window_mean"
    clean = hist_windows(rng, "healthy", 24)
    assert vs.judge(split(clean[12:], LAYOUT), GOAL, FLOOR, clean[:12]).statistic == "request_percentile"


def state_calibration(rng, states, pieces=39):
    stretches = {s: hist_windows(rng, s, 12 + pieces * PIECE) for s in states}
    return vs.build_calibration("t", GOAL, stretches, ["interleaved_b3"], {f"S-{s}": s for s in states})


def test_request_level_rule_per_state_holds_its_false_positive_rate():
    rates = {}
    for state in vs.STATES:
        hits = []
        for rep in range(4):
            rng = np.random.default_rng(500 + rep)
            cal = state_calibration(rng, [state])
            for _ in range(60):
                ws = hist_windows(rng, state, 24)
                v = vs.judge(split(ws[12:], LAYOUT), GOAL, FLOOR, ws[:12], calibration=cal, scenario_id=f"S-{state}")
                assert v.statistic == "request_percentile" and v.calibration == "testbed"
                hits.append(v.outcome == "improved")
        rates[state] = np.mean(hits)
    assert max(rates.values()) <= 0.07, rates


def test_pooling_the_states_into_one_calibration_is_not_valid():
    hits = []
    for rep in range(10):
        rng = np.random.default_rng(900 + rep)
        pooled = []
        for state in vs.STATES:
            stretch = hist_windows(rng, state, 12 + 13 * PIECE)
            pooled += vs.piece_ratios(stretch, GOAL, LAYOUT, "request_percentile")
        data = {"version": 1, "testbed_id": "t", "shapes": {"interleaved_b3": {"washout": vs.WASHOUT, "gap": vs.SWITCH_GAP, "statistic": "request_percentile", "states": {"rare_spike": {"ratios": pooled}}}}, "scenario_states": {"S": "rare_spike"}}
        cal = vs.Calibration(data)
        for _ in range(100):
            ws = hist_windows(rng, "rare_spike", 24)
            v = vs.judge(split(ws[12:], LAYOUT), GOAL, FLOOR, ws[:12], calibration=cal, scenario_id="S")
            hits.append(v.outcome == "improved")
    assert np.mean(hits) >= 0.04


def make_calibration(rng, pieces=39, state="healthy"):
    return state_calibration(rng, [state], pieces)


def test_calibration_file_round_trip(tmp_path):
    rng = np.random.default_rng(3)
    cal = make_calibration(rng)
    path = tmp_path / "calibration.json"
    cal.save(path)
    again = vs.Calibration.load(path)
    assert again.testbed_id == "t"
    assert again.state_of("S-healthy") == "healthy" and again.state_of("other") is None
    assert again.ratios("interleaved_b3", "request_percentile", "S-healthy") == cal.ratios("interleaved_b3", "request_percentile", "S-healthy")
    assert len(again.ratios("interleaved_b3", "request_percentile", "S-healthy")) == 39
    path.write_text(json.dumps({"version": 99}))
    with pytest.raises(ValueError):
        vs.Calibration.load(path)


def test_a_calibration_for_a_different_shape_washout_or_statistic_falls_back_to_the_default_rule(caplog):
    rng = np.random.default_rng(4)
    cal = make_calibration(rng)
    ws = hist_windows(rng, "healthy", 24)
    segs = split(ws[12:], LAYOUT)
    assert vs.judge(segs, GOAL, FLOOR, ws[:12], calibration=cal, scenario_id="S-healthy").calibration == "testbed"
    assert vs.judge(segs, GOAL, FLOOR, ws[:12], calibration=cal, scenario_id="unassigned").calibration == "default"
    other_shape = split(ws[12:], vs.layout_for("before_after_w6"))
    restart = vs.judge(other_shape, GOAL, FLOOR, ws[:12], design="before_after", calibration=cal, scenario_id="S-healthy")
    assert restart.calibration == "default"
    cal.data["shapes"]["interleaved_b3"]["washout"] = 2
    with caplog.at_level(logging.WARNING):
        assert vs.judge(segs, GOAL, FLOOR, ws[:12], calibration=cal, scenario_id="S-healthy").calibration == "default"
    assert "does not match" in caplog.text
    cal.data["shapes"]["interleaved_b3"]["washout"] = vs.WASHOUT
    cal.data["shapes"]["interleaved_b3"]["gap"] = 0
    assert vs.judge(segs, GOAL, FLOOR, ws[:12], calibration=cal, scenario_id="S-healthy").calibration == "default"
    cal.data["shapes"]["interleaved_b3"]["gap"] = vs.SWITCH_GAP
    cal.data["shapes"]["interleaved_b3"]["statistic"] = "window_mean"
    assert vs.judge(segs, GOAL, FLOOR, ws[:12], calibration=cal, scenario_id="S-healthy").calibration == "default"
    cal.data["shapes"]["interleaved_b3"]["statistic"] = "request_percentile"
    cal.data["shapes"]["interleaved_b3"]["states"]["healthy"]["ratios"] = cal.data["shapes"]["interleaved_b3"]["states"]["healthy"]["ratios"][:5]
    assert vs.judge(segs, GOAL, FLOOR, ws[:12], calibration=cal, scenario_id="S-healthy").calibration == "default"


def test_pieces_are_built_like_live_experiments():
    assert PIECE == 18
    ws = [window(i, 100.0 + (i % 7)) for i in range(12 + 5 * PIECE)]
    assert len(vs.piece_ratios(ws, GOAL, LAYOUT, "window_mean")) == 5
    assert len(vs.piece_ratios(ws[: 12 + PIECE - 1], GOAL, LAYOUT, "window_mean")) == 0
    assert len(vs.piece_ratios(ws[: 12 + PIECE], GOAL, LAYOUT, "window_mean")) == 1


def test_stride_thirds_cuts_three_times_the_pieces_and_is_recorded_in_the_calibration():
    ws = [window(i, 100.0 + (i % 7)) for i in range(12 + 5 * PIECE)]
    assert len(vs.piece_ratios(ws, GOAL, LAYOUT, "window_mean", stride_divisor=3)) == 13
    assert vs.overlap_gap(LAYOUT, 1) == 1 and vs.overlap_gap(LAYOUT, 3) == 4
    for bad in (0, PIECE + 1):
        with pytest.raises(ValueError):
            vs.piece_ratios(ws, GOAL, LAYOUT, "window_mean", stride_divisor=bad)
    cal = vs.build_calibration("t", GOAL, {"healthy": ws}, ["interleaved_b3"], {"S": "healthy"}, stride_divisor=3)
    shape = cal.data["shapes"]["interleaved_b3"]
    assert shape["stride_divisor"] == 3 and shape["states"]["healthy"]["pieces"] == 13
    assert vs.build_calibration("t", GOAL, {"healthy": ws}, ["interleaved_b3"], {"S": "healthy"}).data["shapes"]["interleaved_b3"]["states"]["healthy"]["pieces"] == 5


def test_final_runs_are_refused_without_a_complete_calibration():
    scenarios = [("S-healthy", GOAL)]
    assert vs.final_problems(None, scenarios, ["interleaved_b3"], "t")
    rng = np.random.default_rng(5)
    full = make_calibration(rng)
    assert vs.final_problems(full, scenarios, ["interleaved_b3"], "t") == []
    assert any("testbed" in p for p in vs.final_problems(full, scenarios, ["interleaved_b3"], "other-testbed"))
    assert any("no state" in p for p in vs.final_problems(full, [("S9", GOAL)], ["interleaved_b3"], "t"))
    short = make_calibration(rng, pieces=25)
    assert any("final runs need 39" in p for p in vs.final_problems(short, scenarios, ["interleaved_b3"], "t"))
    assert any("b5" in p for p in vs.final_problems(full, scenarios, ["interleaved_b5"], "t"))


def write_scenario(tmp_path, split_value):
    text = D2.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    data["split"] = split_value
    path = tmp_path / f"d2-{split_value}.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_bench_refuses_a_final_run_without_calibration(tmp_path, capsys):
    held = write_scenario(tmp_path, "heldout")
    assert main(["bench", "--scenarios", str(held), "--tuners", "do_nothing", "--final", "--repeats", "1", "--out", str(tmp_path / "o")]) == 2
    assert "refusing a final run" in capsys.readouterr().err
    dev = write_scenario(tmp_path, "dev")
    assert main(["bench", "--scenarios", str(dev), "--tuners", "do_nothing", "--final", "--out", str(tmp_path / "o")]) == 2
    assert "no calibration file" in capsys.readouterr().err


def test_bench_without_final_runs_on_development_scenarios_with_the_default_rule(tmp_path):
    dev = write_scenario(tmp_path, "dev")
    assert main(["bench", "--scenarios", str(dev), "--tuners", "do_nothing", "--repeats", "1", "--out", str(tmp_path / "o")]) == 0


def write_metrics(path, windows):
    path.write_text("".join(w.model_dump_json(exclude_none=True) + "\n" for w in windows), encoding="utf-8")


def test_calibrate_builds_a_file_from_recordings_and_assigns_states(tmp_path, capsys):
    rng = np.random.default_rng(6)
    for state in vs.STATES:
        full = [WindowMetrics(**json.loads(w.model_dump_json(exclude_none=True))) for w in hist_windows(rng, state, 20 + 12 + 39 * PIECE, start=1)]
        write_metrics(tmp_path / f"{state}.jsonl", full)
    for name, state in (("quiet", "healthy"), ("spiky", "rare_spike"), ("bursty", "bursty")):
        runs = []
        for r in range(6):
            write_metrics(tmp_path / f"{name}{r}.jsonl", [WindowMetrics(**json.loads(w.model_dump_json(exclude_none=True))) for w in hist_windows(rng, state, 24, start=1)])
            runs.append(str(tmp_path / f"{name}{r}.jsonl"))
        runs_arg = ",".join(runs)
        (tmp_path / f"{name}.runs").write_text(runs_arg)
    args = ["calibrate", "--out", str(tmp_path / "cal.json"), "--testbed-id", "bed-1"]
    for state in vs.STATES:
        args += ["--state", f"{state}={tmp_path / (state + '.jsonl')}"]
    for name in ("quiet", "spiky", "bursty"):
        args += ["--assign", f"S-{name}={(tmp_path / (name + '.runs')).read_text()}"]
    assert main(args) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["testbed_id"] == "bed-1"
    assert set(summary["shapes"]) == {"interleaved_b3", "before_after_w6"}
    assert summary["scenario_states"] == {"S-quiet": "healthy", "S-spiky": "rare_spike", "S-bursty": "bursty"}
    assert summary["shapes"]["interleaved_b3"]["healthy"]["ratios"] == 39
    assert summary["shapes"]["interleaved_b3"]["healthy"]["false_positive_per_side"] == 0.025
    cal = vs.Calibration.load(tmp_path / "cal.json")
    assert cal.testbed_id == "bed-1" and cal.state_of("S-bursty") == "bursty"
    assert vs.final_problems(cal, [(s, GOAL) for s in ("S-quiet", "S-spiky", "S-bursty")], ["interleaved_b3", "before_after_w6"], "bed-1") == []


def test_calibrate_rejects_a_bad_state_name(tmp_path):
    with pytest.raises(SystemExit):
        main(["calibrate", "--out", str(tmp_path / "c.json"), "--state", "weird=x.jsonl"])


def test_stall_index_and_the_pre_registered_thresholds():
    flat = [100.0] * 24
    assert vs.stall_index([flat, flat]) == 0.0
    spiky = [100.0] * 24
    spiky[5], spiky[9] = 300.0, 250.0
    index = vs.stall_index([spiky])
    assert index == pytest.approx(2 / 23)
    assert vs.assign_state(0.0) == "healthy" and vs.assign_state(0.019) == "healthy"
    assert vs.assign_state(0.02) == "rare_spike" and vs.assign_state(0.149) == "rare_spike"
    assert vs.assign_state(0.15) == "bursty"
    with pytest.raises(ValueError):
        vs.stall_index([[1.0]])


def test_state_assignment_separates_the_three_model_states():
    rng = np.random.default_rng(7)
    got = {}
    for state in vs.STATES:
        runs = [[w.tenants["t1"].p99_us for w in hist_windows(rng, state, 24)] for _ in range(6)]
        got[state] = vs.assign_state(vs.stall_index(runs))
    assert got == {"healthy": "healthy", "rare_spike": "rare_spike", "bursty": "bursty"}


def test_a_guard_stop_is_not_an_inference():
    old = [window(i, 100.0) for i in range(6)]
    new = [window(6, 130.0)]
    v = vs.guard_verdict(old, new, GOAL, ["t1.p99_us"])
    assert v.outcome == "worse" and v.design == "guard_stopped" and v.fairness_ok is False
    assert v.ci_low_pct == v.ci_high_pct == v.effect_pct == -30.0
    assert v.windows_per_arm == 1 and v.harmed_tenants == ["t1.p99_us"]


def test_a_guard_stop_for_a_neighbour_does_not_call_the_goal_worse():
    old = [window(i, 100.0) for i in range(6)]
    v = vs.guard_verdict(old, [window(6, 55.0), window(7, 55.0)], GOAL, ["t2.vnet_mbps"])
    assert v.outcome == "no_change" and v.effect_pct == 45.0 and v.fairness_ok is False and v.design == "guard_stopped"
    text = verdict_reading(v, GOAL)
    assert "got better by 45%" in text and "t2.vnet_mbps" in text and "not evidence against the hypothesis" in text
    hurt = verdict_reading(vs.guard_verdict(old, [window(6, 130.0)], GOAL, ["t1.p99_us"]), GOAL)
    assert "got worse by 30%" in hurt and "not evidence" not in hurt


def test_the_end_of_episode_comparison_reports_an_effect_but_is_never_judged():
    base = [window(i, 100.0) for i in range(12)]
    end = [window(12 + i, 200.0) for i in range(20)]
    v = vs.describe(base, end, GOAL, "before_after", drop_first_of_treatment=1)
    assert v.outcome == "no_change" and v.effect_pct == -100.0 and v.ci_low_pct == v.ci_high_pct
    assert v.windows_per_arm == 12 and v.calibration == "default"


def test_left_residue_comes_from_the_last_experiment_settled_flag_not_the_end_state():
    scenario = load_scenario(D2)

    def result(settled_flags, end_outcome):
        exps = [
            {"verdict": {"outcome": "no_change", "design": "interleaved", "settled": s}, "prediction": {"expected": "no_change"}} for s in settled_flags
        ]
        return {"experiments": exps, "report": {}, "committed_changes": [], "score": {"goal_vs_baseline": {}, "watched": {}, "end_state": {"outcome": end_outcome, "effect_pct": -50.0}}}

    assert grade(result([True, False], "no_change"), scenario)["left_residue"] is True
    assert grade(result([False, True], "worse"), scenario)["left_residue"] is False
    assert grade(result([], "worse"), scenario)["left_residue"] is False


class FakeInner:
    def __init__(self, windows):
        self.windows = list(windows)
        self.written = []

    def measure_window(self):
        return self.windows.pop(0)

    def read_knob(self, spec, target):
        return 200000

    def write_knob(self, spec, target, value):
        self.written.append((spec.name, target, value))


def madhav_recording(tmp_path, rng, idle=12 + 39 * PIECE, skipped=20, early=2, late=2, with_summary=True):
    stream = hist_windows(rng, "healthy", skipped + early * 12 + idle + late * 12, start=1)
    inner = FakeInner(stream)
    for _ in range(skipped):
        inner.measure_window()
    out = tmp_path / "calibration-d2.jsonl"
    rec = RecordingBackend(inner, out)
    spec = load_catalog().get("halt_poll_ns")
    pieces = []
    for i in range(early + late):
        if i == early:
            idle_numbers = [rec.measure_window().window for _ in range(idle)]
        value = rec.read_knob(spec, "host")
        numbers = []
        for _ in range(12):
            numbers.append(rec.measure_window().window)
        rec.write_knob(spec, "host", value)
        pieces.append({"piece": i + 1, "windows": {"old": numbers[:3] + numbers[9:], "new": numbers[3:9]}})
    if with_summary:
        summary = {
            "skipped_windows": {"count": skipped, "first": 1, "last": skipped},
            "idle_windows": {"count": idle, "first": idle_numbers[0], "last": idle_numbers[-1]},
            "aa_pieces": pieces,
        }
        out.with_suffix(".json").write_text(json.dumps(summary), encoding="utf-8")
    return out, idle_numbers


def test_the_builder_reads_madhavs_recording_and_uses_only_the_idle_stretch(tmp_path):
    out, idle_numbers = madhav_recording(tmp_path, np.random.default_rng(8))
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert {r["op"] for r in rows} - {"meta"} == {"window", "read", "write"}
    windows = vs.load_recording(out)
    assert [w.window for w in windows] == idle_numbers
    assert len(windows) == 12 + 39 * PIECE and windows[0].latency_hist is not None
    ratios = vs.piece_ratios(windows, GOAL, LAYOUT, "request_percentile")
    assert len(ratios) == 39


def test_without_a_summary_the_whole_recording_is_used_and_the_skip_is_not_applied_twice(tmp_path):
    out, _ = madhav_recording(tmp_path, np.random.default_rng(9), with_summary=False)
    windows = vs.load_recording(out)
    assert len(windows) == 2 * 12 + (12 + 39 * PIECE) + 2 * 12
    assert windows[0].window == 21
    assert len(vs.load_recording(out, skip_windows=30)) == len(windows) - 10


def test_skip_windows_is_applied_by_window_number_after_every_reset_and_pieces_do_not_span_resets(tmp_path):
    rng = np.random.default_rng(10)
    first = hist_windows(rng, "healthy", 60, start=1)
    second = hist_windows(rng, "healthy", 60, start=1)
    write_metrics(tmp_path / "plain.jsonl", first + second)
    windows = vs.load_recording(tmp_path / "plain.jsonl")
    assert len(windows) == 80 and [w.window for w in windows][:2] == [21, 22]
    assert len(vs.contiguous_runs(windows)) == 2
    assert len(vs.piece_ratios(windows, GOAL, LAYOUT, "request_percentile")) == 2 * ((40 - 12 - PIECE) // PIECE + 1)
    assert len(vs.load_recording(tmp_path / "plain.jsonl", skip_windows=0)) == 120


def test_calibrate_reads_madhavs_format_with_the_skip_option(tmp_path, capsys):
    out, _ = madhav_recording(tmp_path, np.random.default_rng(11))
    base = ["calibrate", "--out", str(tmp_path / "cal.json"), "--testbed-id", "bed-1", "--state", f"healthy={out}", "--shape", "interleaved_b3"]
    assert main(base) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["shapes"]["interleaved_b3"]["healthy"]["ratios"] == 39
    assert vs.Calibration.load(tmp_path / "cal.json").data["skip_windows"] == 20
    assert main(base + ["--skip-windows", "0"]) == 0
    assert json.loads(capsys.readouterr().out)["shapes"]["interleaved_b3"]["healthy"]["ratios"] == 39
    assert vs.Calibration.load(tmp_path / "cal.json").data["skip_windows"] == 0


def test_a_final_run_needs_every_experiment_shape_calibrated():
    assert vs.experiment_shapes(3) == ["interleaved_b3", "before_after_w6"]
    assert vs.experiment_shapes(6) == ["interleaved_b6", "before_after_w12"]
    rng = np.random.default_rng(12)
    cal = make_calibration(rng)
    problems = vs.final_problems(cal, [("S-healthy", GOAL)], vs.experiment_shapes(3), "t")
    assert len(problems) == 1 and "before_after_w6" in problems[0]
    both = vs.build_calibration("t", GOAL, {"healthy": hist_windows(rng, "healthy", 20 + 12 + 39 * PIECE, start=1)[20:]}, vs.experiment_shapes(3), {"S-healthy": "healthy"})
    assert vs.final_problems(both, [("S-healthy", GOAL)], vs.experiment_shapes(3), "t") == []


def test_run_refuses_a_held_out_scenario_without_final_and_checks_the_calibration_with_it(tmp_path, capsys):
    held = write_scenario(tmp_path, "heldout")
    assert main(["run", "--scenario", str(held), "--out", str(tmp_path / "o")]) == 2
    assert "without --final" in capsys.readouterr().err
    assert main(["run", "--scenario", str(held), "--final", "--out", str(tmp_path / "o")]) == 2
    assert "no calibration file" in capsys.readouterr().err
    dev = write_scenario(tmp_path, "dev")
    assert main(["run", "--scenario", str(dev), "--final", "--out", str(tmp_path / "o")]) == 2
    assert "no calibration file" in capsys.readouterr().err
    assert main(["run", "--scenario", str(dev), "--tuner", "do_nothing", "--out", str(tmp_path / "o")]) == 0
