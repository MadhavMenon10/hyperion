import json
from pathlib import Path

import pytest
from test_skip_post_reset import NumberedBackend

from hyperion.backend.replay import ReplayBackend
from hyperion.catalog import load_catalog
from hyperion.cli import _config, _parser, main
from hyperion.harness import Harness
from hyperion.noise import noise_study
from hyperion.scenario import load_scenario
from hyperion.skip import STUCK_AFTER_EXTRA_WINDOWS, skip_post_reset
from hyperion.snapshot import snapshot_evidence

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
N1 = ROOT / "examples" / "scenarios" / "n1_healthy.yaml"


def spiked(sc):
    return NumberedBackend(spike_until=20)


def test_the_helper_returns_the_first_window_above_the_skip_and_counts_what_it_measured():
    backend = NumberedBackend()
    assert skip_post_reset(backend, 20).window == 21 and backend.measured == 21
    assert skip_post_reset(NumberedBackend(), 0).window == 1
    late = NumberedBackend(first=7)
    assert skip_post_reset(late, 20).window == 21 and late.measured == 15


def test_the_helper_gives_up_after_the_skip_plus_50_windows_with_the_same_error():
    stuck = NumberedBackend(step=0)
    with pytest.raises(ValueError, match="never passed window 20"):
        skip_post_reset(stuck, 20)
    assert stuck.measured == 20 + STUCK_AFTER_EXTRA_WINDOWS == 70


def test_noise_study_leaves_out_the_post_reset_spike_in_every_run():
    out = noise_study(load_scenario(N1), spiked, runs=3, windows=4)
    assert out["skip_windows"] == 20 and out["measured_window_numbers"] == [[21, 24]] * 3
    assert out["goal_noise"]["mean"] == 1000.0 and out["windows_per_run"] == 4


def test_noise_study_with_skip_0_brings_the_spike_back():
    out = noise_study(load_scenario(N1), spiked, runs=3, windows=24, skip_windows=0)
    assert out["skip_windows"] == 0 and out["measured_window_numbers"] == [[1, 24]] * 3
    assert out["goal_noise"]["mean"] > 5000.0


def test_noise_study_skips_after_each_reset_by_window_number():
    made = []

    def backend_for(sc):
        made.append(NumberedBackend(first=7, spike_until=20))
        return made[-1]

    out = noise_study(load_scenario(N1), backend_for, runs=3, windows=5)
    assert out["measured_window_numbers"] == [[21, 25]] * 3 and len(made) == 3
    assert all(b.measured == (21 - 7 + 1) + 4 for b in made)


def test_noise_study_validates_the_skip_and_the_window_count():
    with pytest.raises(ValueError, match="--skip-windows must be 0 or more, got -1"):
        noise_study(load_scenario(N1), spiked, runs=3, windows=4, skip_windows=-1)
    with pytest.raises(ValueError, match="at least 1 window"):
        noise_study(load_scenario(N1), spiked, runs=3, windows=0)


def test_snapshot_evidence_counts_windows_after_the_skip_and_records_the_skipped_ones_under_a_meta_header(tmp_path):
    sc = load_scenario(D2)
    out = tmp_path / "snap.jsonl"
    summary = snapshot_evidence(NumberedBackend(spike_until=20), load_catalog(), sc, out, windows=12)
    assert (summary["windows"], summary["skip_windows"], summary["skip_source"], summary["first_measured_window"]) == (12, 20, "default", 21)
    lines = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert lines[0] == {"op": "meta", "skip_windows": 20, "source": "default", "scenario_id": "D2", "testbed_id": "scripted"}
    numbers = [r["data"]["window"] for r in lines if r["op"] == "window"]
    assert numbers == list(range(1, 33))
    assert len(ReplayBackend(out).windows) == 32


def test_a_replayed_snapshot_gets_its_baseline_without_the_spike_from_the_meta_header(tmp_path):
    sc = load_scenario(D2)
    out = tmp_path / "snap.jsonl"
    snapshot_evidence(NumberedBackend(spike_until=20), load_catalog(), sc, out, windows=12)
    args = _parser().parse_args(["run", "--scenario", "a.yaml", "--backend", "replay", "--replay-file", str(out)])
    config = _config(args)
    assert (config.skip_windows, config.skip_source) == (20, "recording")
    h = Harness(sc.task, ReplayBackend(out), load_catalog(), config)
    h.setup()
    assert [w.window for w in h.baseline] == list(range(21, 33))
    assert h.baseline_summary()["t1"]["p99_us"] == 1000.0


def test_snapshot_evidence_with_skip_0_starts_at_window_1_and_says_so(tmp_path):
    sc = load_scenario(D2)
    out = tmp_path / "snap0.jsonl"
    summary = snapshot_evidence(NumberedBackend(spike_until=20), load_catalog(), sc, out, windows=12, skip_windows=0, skip_source="flag")
    assert (summary["skip_windows"], summary["skip_source"], summary["first_measured_window"], summary["windows"]) == (0, "flag", 1, 12)
    assert json.loads(out.read_text(encoding="utf-8").splitlines()[0]) == {"op": "meta", "skip_windows": 0, "source": "flag", "scenario_id": "D2", "testbed_id": "scripted"}
    args = _parser().parse_args(["run", "--scenario", "a.yaml", "--backend", "replay", "--replay-file", str(out)])
    assert _config(args).skip_windows == 0


def test_snapshot_evidence_validates_the_skip_and_the_window_count(tmp_path):
    sc = load_scenario(D2)
    with pytest.raises(ValueError, match="--skip-windows must be 0 or more, got -2"):
        snapshot_evidence(NumberedBackend(), load_catalog(), sc, tmp_path / "x.jsonl", skip_windows=-2)
    with pytest.raises(ValueError, match="at least 1 window"):
        snapshot_evidence(NumberedBackend(), load_catalog(), sc, tmp_path / "x.jsonl", windows=0)
    assert not (tmp_path / "x.jsonl").exists()


def test_the_commands_take_skip_windows_and_record_whether_it_was_a_flag(tmp_path, capsys):
    out = tmp_path / "s.jsonl"
    assert main(["snapshot-evidence", "--scenario", str(D2), "--windows", "3", "--out", str(out)]) == 0
    default = json.loads(capsys.readouterr().out)
    assert (default["skip_windows"], default["skip_source"], default["first_measured_window"]) == (20, "default", 21)
    assert main(["snapshot-evidence", "--scenario", str(D2), "--windows", "3", "--skip-windows", "4", "--out", str(out)]) == 0
    flagged = json.loads(capsys.readouterr().out)
    assert (flagged["skip_windows"], flagged["skip_source"], flagged["first_measured_window"]) == (4, "flag", 5)
    noise = tmp_path / "n.json"
    assert main(["noise", "--scenario", str(N1), "--runs", "2", "--windows", "3", "--skip-windows", "2", "--out", str(noise)]) == 0
    capsys.readouterr()
    assert json.loads(noise.read_text(encoding="utf-8"))["skip_windows"] == 2
    with pytest.raises(SystemExit, match="--skip-windows must be 0 or more"):
        main(["noise", "--scenario", str(N1), "--runs", "2", "--windows", "3", "--skip-windows", "-1"])
    with pytest.raises(SystemExit, match="--skip-windows must be 0 or more"):
        main(["snapshot-evidence", "--scenario", str(D2), "--skip-windows", "-1", "--out", str(out)])
