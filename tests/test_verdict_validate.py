import json
import math
import sys
from pathlib import Path

import numpy as np

from hyperion import latency_hist as lh
from hyperion import verdictstats as vs
from hyperion.backend.replay import RecordingBackend
from hyperion.catalog import load_catalog
from hyperion.models import HostMetrics, LatencyHist, TenantMetrics, WindowMetrics

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import verdict_validate as vv
from test_qualify import make_factory, run_qualify
from test_verdict_stats import FakeInner, hist_windows


def quiet_windows(rng, n, median, start):
    z = (np.log(lh.GROWTH ** np.arange(lh.BUCKETS + 1)) - math.log(median)) / 0.35
    p = np.diff(0.5 * (1.0 + np.array([math.erf(v / math.sqrt(2.0)) for v in z])))
    p /= p.sum()
    out = []
    for i in range(n):
        counts = rng.multinomial(12500, p)
        nz = np.flatnonzero(counts)
        hist = LatencyHist.model_construct(v=1, base_us=1.0, growth=lh.GROWTH, counts={int(j): int(counts[j]) for j in nz})
        out.append(WindowMetrics.model_construct(window=start + i, tenants={"t1": TenantMetrics.model_construct(p99_us=lh.percentile(hist, 0.99), rps=2500.0)}, host=HostMetrics.model_construct(), latency_hist=hist))
    return out


def write_plain(path, windows):
    path.write_text("".join(WindowMetrics(**json.loads(w.model_dump_json(exclude_none=True))).model_dump_json(exclude_none=True) + "\n" for w in windows), encoding="utf-8")


PIECE_B3 = vs.span(vs.layout_for("interleaved_b3"))


def make_recording(tmp_path, rng, idle=12 + 30 * PIECE_B3, skipped=20, baseline=12, early=2, late=2, state="healthy"):
    total = skipped + baseline + (early + late) * 12 + idle
    inner = FakeInner(hist_windows(rng, state, total, start=1))
    for _ in range(skipped):
        inner.measure_window()
    out = tmp_path / "calibration-d2.jsonl"
    rec = RecordingBackend(inner, out)
    spec = load_catalog().get("halt_poll_ns")
    base_numbers = [rec.measure_window().window for _ in range(baseline)]
    pieces, idle_numbers = [], []
    for i in range(early + late):
        if i == early:
            idle_numbers = [rec.measure_window().window for _ in range(idle)]
        value = rec.read_knob(spec, "host")
        numbers = [rec.measure_window().window for _ in range(12)]
        rec.write_knob(spec, "host", value)
        pieces.append({"piece": i + 1, "when": "early" if i < early else "late", "windows": {"old": numbers[:3] + numbers[9:], "new": numbers[3:9]}})
    summary = {
        "skipped_windows": {"count": skipped, "first": 1, "last": skipped},
        "baseline_windows": {"count": baseline, "first": base_numbers[0], "last": base_numbers[-1]},
        "idle_windows": {"count": idle, "first": idle_numbers[0], "last": idle_numbers[-1]},
        "aa_pieces": pieces,
    }
    out.with_suffix(".json").write_text(json.dumps(summary), encoding="utf-8")
    return out


def run(tmp_path, extra=()):
    out = tmp_path / "report.json"
    args = ["--recording", str(tmp_path / "calibration-d2.jsonl"), "--out", str(out), "--pseudo", "400", *extra]
    assert vv.main(args) == 0
    return json.loads(out.read_text())


def test_end_to_end_on_a_recording_in_the_record_calibration_format(tmp_path, capsys):
    rng = np.random.default_rng(21)
    make_recording(tmp_path, rng)
    for i in range(3):
        write_plain(tmp_path / f"faulted{i}.jsonl", hist_windows(rng, "healthy", 20 + 36, start=1))
        write_plain(tmp_path / f"fixed{i}.jsonl", quiet_windows(rng, 20 + 36, 300.0, start=1))
    report = run(tmp_path, ["--faulted", *[str(tmp_path / f"faulted{i}.jsonl") for i in range(3)], "--fixed", *[str(tmp_path / f"fixed{i}.jsonl") for i in range(3)]])
    assert report["statistic"] == "request_percentile" and report["pieces"] == 30
    assert report["rotated_fp"]["tests"] >= 25 and report["rotated_fp"]["rate"] <= 0.25
    assert {r["when"] for r in report["aa"]} == {"early", "late"} and len(report["aa"]) == 4
    assert all(r["start baseline"] is not None and r["preceding windows"] is not None for r in report["aa"])
    assert report["power"]["rate"] >= 0.9
    assert report["faulted_vs_faulted"]["rate"] <= 0.3
    out = capsys.readouterr().out
    assert "rotated folds" in out and "real A/A pieces" in out and "pseudo experiments" in out


def test_a_recording_without_enough_windows_is_reported_not_crashed_on(tmp_path, capsys):
    rng = np.random.default_rng(22)
    write_plain(tmp_path / "calibration-d2.jsonl", hist_windows(rng, "rare_spike", 20 + 18, start=1))
    report = run(tmp_path)
    assert report["pieces"] == 0 and "too few windows" in report["notes"][0]
    assert "spike diagnostics" in capsys.readouterr().out


def real_qualify(tmp_path, name="qualify-d2-a1.json", **kw):
    factory = make_factory(1000, 2000, 1100, sigma=0.08, seed=5, hist_for=lambda index: True)
    out, _ = run_qualify(factory, runs=6, **kw)
    path = tmp_path / name
    path.write_text(json.dumps(out), encoding="utf-8")
    return path, out


def test_a_real_qualify_output_is_read_through_its_design_fields_and_analysis_1_is_marked_unavailable(tmp_path, capsys):
    rng = np.random.default_rng(23)
    make_recording(tmp_path, rng)
    q, out = real_qualify(tmp_path)
    assert out["design"]["skip_windows"] == 20 and out["design"]["measured_window_numbers"] == [22, 45]
    report = run(tmp_path, ["--qualify-json", str(q)])
    info = report["inputs"]["qualify"]
    assert (info["skip_windows"], info["dropped_windows"], info["measured_window_numbers"]) == (20, 1, [22, 45])
    assert info["runs"] == {"faulted": 6, "fixed": 6, "clean": 6}
    assert report["spike_qualify"] == "not available from qualify input (windows 1-21 not saved)"
    assert report["notes"] == []
    assert report["power"]["rate"] >= 0.9
    text = capsys.readouterr().out
    assert "qualify-d2-a1.json: not available from qualify input (windows 1-21 not saved)" in text
    assert "calibration-d2.jsonl: windows 6 to 20 not present" in text


def test_the_saved_qualify_windows_are_not_filtered_again_and_a_disagreeing_skip_is_reported(tmp_path, capsys):
    rng = np.random.default_rng(24)
    make_recording(tmp_path, rng)
    q, _ = real_qualify(tmp_path)
    agreed = run(tmp_path, ["--qualify-json", str(q)])
    disagreed = run(tmp_path, ["--qualify-json", str(q), "--skip-windows", "30"])
    assert disagreed["power"] == agreed["power"]
    assert disagreed["inputs"]["qualify"]["runs"] == agreed["inputs"]["qualify"]["runs"]
    assert any("--skip-windows is 30 but the qualify file was made with design.skip_windows 20" in n for n in disagreed["notes"])
    assert any("not filtered again" in n for n in disagreed["notes"])
    assert "note: --skip-windows is 30" in capsys.readouterr().out


def test_a_qualify_file_made_with_another_skip_is_reported_against_the_default(tmp_path):
    rng = np.random.default_rng(25)
    make_recording(tmp_path, rng)
    q, out = real_qualify(tmp_path, skip_windows=0)
    assert out["design"]["measured_window_numbers"] == [2, 25]
    report = run(tmp_path, ["--qualify-json", str(q)])
    assert report["spike_qualify"] == "not available from qualify input (windows 1-1 not saved)"
    assert any("the default skip is 20 but the qualify file was made with design.skip_windows 0" in n for n in report["notes"])
    assert report["power"]["rate"] >= 0.9


def test_a_qualify_file_without_design_fields_or_windows_does_not_crash(tmp_path):
    rng = np.random.default_rng(26)
    make_recording(tmp_path, rng)
    q = tmp_path / "old-qualify.json"
    q.write_text(json.dumps({"runs": [{"condition": "faulted", "value": 1.0}]}), encoding="utf-8")
    report = run(tmp_path, ["--qualify-json", str(q)])
    assert "the windows before its measured range are not saved" in report["spike_qualify"]
    assert any("no design.skip_windows" in n for n in report["notes"])
    assert "power" not in report


def test_a_run_with_a_gap_in_its_window_numbers_is_cut_to_its_longest_stretch(tmp_path, capsys):
    rng = np.random.default_rng(27)
    make_recording(tmp_path, rng)
    q, out = real_qualify(tmp_path)
    faulted = next(r for r in out["runs"] if r["condition"] == "faulted")
    faulted["windows"] = [w for w in faulted["windows"] if w["window"] != 30]
    q.write_text(json.dumps(out), encoding="utf-8")
    report = run(tmp_path, ["--qualify-json", str(q)])
    assert "1 runs have a gap in their window numbers and were cut to their longest consecutive stretch" in report["notes"]
    assert "power" in report


def test_two_resets_joined_in_one_raw_run_file_are_not_used_across_the_join(tmp_path):
    rng = np.random.default_rng(28)
    make_recording(tmp_path, rng)
    joined = hist_windows(rng, "healthy", 20 + 14, start=1) + hist_windows(rng, "healthy", 20 + 14, start=1)
    write_plain(tmp_path / "joined.jsonl", joined)
    write_plain(tmp_path / "fixed0.jsonl", quiet_windows(rng, 20 + 20, 300.0, start=1))
    report = run(tmp_path, ["--faulted", str(tmp_path / "joined.jsonl"), "--fixed", str(tmp_path / "fixed0.jsonl")])
    assert any("cut to their longest consecutive stretch" in n for n in report["notes"])


def test_the_post_reset_spike_line_reads_windows_6_to_20(tmp_path):
    ws = [WindowMetrics(window=i, tenants={"t1": TenantMetrics(p99_us=1000.0 if i != 17 else 5000.0)}, host=HostMetrics()) for i in range(1, 40)]
    line = vv.spike_line("x", ws, vv.Goal(tenant="t1", metric="p99_us", direction="minimize"))
    assert "5.00x" in line and "window 17" in line


def test_rotated_folds_leave_out_the_neighbours_of_each_fold():
    ratios = [0.1] * 20
    ratios[10] = 5.0
    rate, tests, cal = vv.rotated_fp(ratios, 5)
    assert tests == 20 and rate == 0.05
    assert cal < 16
    assert vv.rotated_fp([0.1] * 3, 5)[0] is None


def test_rotated_folds_leave_out_every_overlapping_neighbour():
    ratios = [0.0] * 30
    ratios[9] = 9.0
    ratios[14] = 5.0
    fp_t, tests_t, _ = vv.rotated_fp(ratios, 5, gap=1)
    fp_t3, tests_t3, _ = vv.rotated_fp(ratios, 5, gap=5)
    assert tests_t == tests_t3 == 30
    assert round(fp_t * 30) == 1
    assert round(fp_t3 * 30) == 2
