from pathlib import Path

import pytest

from hyperion.backend.replay import RecordingBackend, ReplayBackend
from hyperion.catalog import load_catalog
from hyperion.cli import _config, _parser, _skip_windows
from hyperion.harness import EpisodeConfig, Harness
from hyperion.models import HostMetrics, TenantMetrics, WindowMetrics
from hyperion.scenario import load_scenario, scripted_backend

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"


class NumberedBackend:
    def __init__(self, first=1, step=1, spike_until=0, level=1000.0):
        self.number = first - step
        self.step = step
        self.spike_until = spike_until
        self.level = level
        self.measured = 0

    def measure_window(self):
        self.measured += 1
        self.number += self.step
        value = self.level * (10.0 if self.number <= self.spike_until else 1.0)
        return WindowMetrics(
            window=self.number,
            tenants={"t1": TenantMetrics(p99_us=value, rps=2500.0), "t2": TenantMetrics(throughput=100.0), "t3": TenantMetrics(cpu_pct=1.0)},
            host=HostMetrics(runq=1.0),
        )


def harness(backend, **cfg):
    task = load_scenario(D2).task
    return Harness(task, backend, load_catalog(), EpisodeConfig(**cfg))


def test_the_default_skip_is_20_windows():
    assert EpisodeConfig().skip_windows == 20
    args = _parser().parse_args(["run", "--scenario", "a.yaml", "--backend", "kvm"])
    assert args.skip_windows is None and _config(args).skip_windows == 20
    assert _parser().parse_args(["bench", "--scenarios", "a.yaml", "--tuners", "do_nothing"]).skip_windows is None
    assert _config(_parser().parse_args(["run", "--scenario", "a.yaml", "--skip-windows", "7"])).skip_windows == 7


def test_the_baseline_is_windows_21_to_32_after_a_reset():
    backend = NumberedBackend()
    h = harness(backend, baseline_windows=12)
    h.setup()
    assert [w.window for w in h.baseline] == list(range(21, 33))
    assert backend.measured == 32


def test_the_skipped_windows_are_not_in_the_baseline_or_the_history():
    backend = NumberedBackend()
    h = harness(backend, baseline_windows=6)
    h.setup()
    assert [w.window for w in h.history] == [w.window for w in h.baseline] == [21, 22, 23, 24, 25, 26]


def test_the_skip_goes_by_window_number_when_the_first_window_seen_is_7():
    backend = NumberedBackend(first=7)
    h = harness(backend, baseline_windows=12)
    h.setup()
    assert [w.window for w in h.baseline] == list(range(21, 33))
    assert backend.measured == (21 - 7 + 1) + 11


@pytest.mark.parametrize("skip,first", [(0, 1), (10, 11), (30, 31)])
def test_the_skip_is_a_setting(skip, first):
    backend = NumberedBackend()
    h = harness(backend, baseline_windows=4, skip_windows=skip)
    h.setup()
    assert [w.window for w in h.baseline] == list(range(first, first + 4))


def test_the_post_reset_spike_is_not_in_the_baseline():
    h = harness(NumberedBackend(spike_until=20), baseline_windows=12)
    h.setup()
    assert h.baseline_summary()["t1"]["p99_us"] == 1000.0
    unskipped = harness(NumberedBackend(spike_until=20), baseline_windows=12, skip_windows=0)
    unskipped.setup()
    assert unskipped.baseline_summary()["t1"]["p99_us"] > 5000.0


def test_a_backend_whose_windows_never_pass_the_skip_is_an_error():
    with pytest.raises(ValueError, match="never passed window 20"):
        harness(NumberedBackend(step=0), baseline_windows=6).setup()
    with pytest.raises(ValueError, match="skip_windows"):
        harness(NumberedBackend(), skip_windows=-1).setup()


def test_the_scripted_backend_episode_starts_its_baseline_at_window_21_when_the_skip_is_20():
    sc = load_scenario(D2)
    backend = scripted_backend(sc)
    h = Harness(sc.task, backend, load_catalog(), EpisodeConfig(baseline_windows=6, stable_windows=6))
    h.setup()
    assert [w.window for w in h.baseline] == [21, 22, 23, 24, 25, 26] and backend.window == 26


def parse(*argv):
    return _parser().parse_args(["run", "--scenario", "a.yaml", *argv])


def record(path, first, last, skip=0, baseline_windows=12):
    backend = NumberedBackend(first=first)
    rec = RecordingBackend(backend, path)
    h = Harness(load_scenario(D2).task, rec, load_catalog(), EpisodeConfig(baseline_windows=baseline_windows, skip_windows=skip))
    h.setup()
    while backend.number < last:
        rec.measure_window()
    return [w.window for w in h.baseline]


def test_scripted_defaults_to_skip_0_and_kvm_to_20():
    assert _skip_windows(parse()) == (0, "default")
    assert _skip_windows(parse("--backend", "scripted")) == (0, "default")
    assert _skip_windows(parse("--backend", "kvm")) == (20, "default")
    assert _config(parse()).skip_windows == 0


def test_a_12_window_recording_from_windows_7_to_18_replays_with_skip_0_and_warns(tmp_path, capsys):
    path = tmp_path / "old.jsonl"
    original = record(path, 7, 18)
    assert original == list(range(7, 19))
    args = parse("--backend", "replay", "--replay-file", str(path))
    assert _skip_windows(args) == (0, "recording")
    err = capsys.readouterr().err
    assert str(path) in err and "predates the post-reset skip" in err and "highest is 18" in err
    cfg = _config(args)
    h = Harness(load_scenario(D2).task, ReplayBackend(path), load_catalog(), cfg)
    h.setup()
    assert [w.window for w in h.baseline] == original


def test_a_recording_with_windows_7_to_45_replays_with_skip_20_and_the_same_baseline(tmp_path, capsys):
    path = tmp_path / "new.jsonl"
    original = record(path, 7, 45, skip=20)
    assert original == list(range(21, 33))
    args = parse("--backend", "replay", "--replay-file", str(path))
    assert _skip_windows(args) == (20, "recording")
    assert capsys.readouterr().err == ""
    h = Harness(load_scenario(D2).task, ReplayBackend(path), load_catalog(), _config(args))
    h.setup()
    assert [w.window for w in h.baseline] == original


def test_an_explicit_flag_wins_for_every_backend(tmp_path, capsys):
    old, new = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
    record(old, 7, 18)
    record(new, 7, 45, skip=20)
    assert _skip_windows(parse("--backend", "replay", "--replay-file", str(new), "--skip-windows", "0")) == (0, "flag")
    assert _skip_windows(parse("--backend", "replay", "--replay-file", str(old), "--skip-windows", "20")) == (20, "flag")
    assert _skip_windows(parse("--backend", "scripted", "--skip-windows", "20")) == (20, "flag")
    assert _skip_windows(parse("--backend", "kvm", "--skip-windows", "0")) == (0, "flag")
    assert capsys.readouterr().err == ""


def test_replay_without_a_file_is_the_usual_error():
    with pytest.raises(SystemExit, match="needs --replay-file"):
        _skip_windows(parse("--backend", "replay"))


def test_the_baseline_audit_event_records_the_skip_and_its_source():
    h = harness(NumberedBackend(), baseline_windows=3, skip_windows=5, skip_source="flag")
    h.setup()
    event = next(e for e in h.audit.events if e["event"] == "baseline")
    assert event["data"]["skip_windows"] == 5 and event["data"]["skip_source"] == "flag"
    default = harness(NumberedBackend(), baseline_windows=3)
    default.setup()
    event = next(e for e in default.audit.events if e["event"] == "baseline")
    assert event["data"]["skip_windows"] == 20 and event["data"]["skip_source"] == "default"
