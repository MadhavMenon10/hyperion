import json
from pathlib import Path

import pytest

from hyperion.backend.replay import RecordingBackend, ReplayBackend, recorded_skip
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


def record(directory, first, last, skip=0, baseline_windows=12, audit=True):
    directory.mkdir(parents=True, exist_ok=True)
    backend = NumberedBackend(first=first)
    rec = RecordingBackend(backend, directory / "backend.jsonl")
    h = Harness(load_scenario(D2).task, rec, load_catalog(), EpisodeConfig(baseline_windows=baseline_windows, skip_windows=skip), directory if audit else None)
    h.setup()
    while backend.number < last:
        rec.measure_window()
    return directory / "backend.jsonl", [w.window for w in h.baseline]


def write_audit(directory, **baseline_data):
    line = {"ts": 1.0, "episode": "x", "event": "baseline", "data": {"means": {}, **baseline_data}}
    (directory / "audit.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")


def with_meta(path, **meta):
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text(json.dumps({"op": "meta", **meta}) + "\n" + "\n".join(lines) + "\n", encoding="utf-8")


def replay_baseline(path, args):
    h = Harness(load_scenario(D2).task, ReplayBackend(path), load_catalog(), _config(args))
    h.setup()
    return [w.window for w in h.baseline]


def test_scripted_defaults_to_skip_0_and_kvm_to_20():
    assert _skip_windows(parse()) == (0, "default")
    assert _skip_windows(parse("--backend", "scripted")) == (0, "default")
    assert _skip_windows(parse("--backend", "kvm")) == (20, "default")
    assert _config(parse()).skip_windows == 0


def test_an_old_style_episode_with_windows_7_to_38_replays_with_skip_0_and_its_own_baseline(tmp_path, capsys):
    path, original = record(tmp_path / "old", 7, 38, skip=0)
    write_audit(path.parent)
    assert original == list(range(7, 19))
    args = parse("--backend", "replay", "--replay-file", str(path))
    assert _skip_windows(args) == (0, "legacy")
    err = capsys.readouterr().err
    assert str(path) in err and "predates the post-reset skip" in err
    assert replay_baseline(path, args) == original


def test_an_old_style_episode_without_an_audit_file_is_legacy_too(tmp_path, capsys):
    path, original = record(tmp_path / "bare", 7, 38, skip=0, audit=False)
    args = parse("--backend", "replay", "--replay-file", str(path))
    assert _skip_windows(args) == (0, "legacy") and "predates" in capsys.readouterr().err
    assert replay_baseline(path, args) == original


def test_a_post_15_episode_replays_with_the_skip_its_audit_recorded_and_the_same_baseline(tmp_path, capsys):
    path, original = record(tmp_path / "new", 7, 45, skip=20)
    assert original == list(range(21, 33))
    args = parse("--backend", "replay", "--replay-file", str(path))
    assert _skip_windows(args) == (20, "audit")
    assert capsys.readouterr().err == ""
    assert replay_baseline(path, args) == original


def test_the_skip_is_never_inferred_from_window_numbers(tmp_path):
    path, _ = record(tmp_path / "long", 1, 80, skip=0)
    write_audit(path.parent)
    assert max(w.window for w in ReplayBackend(path).windows) == 80
    assert _skip_windows(parse("--backend", "replay", "--replay-file", str(path))) == (0, "legacy")


def test_a_meta_header_gives_the_skip_and_wins_over_the_audit(tmp_path, capsys):
    path, _ = record(tmp_path / "meta", 7, 45, skip=20)
    with_meta(path, skip_windows=13, source="flag")
    args = parse("--backend", "replay", "--replay-file", str(path))
    assert _skip_windows(args) == (13, "recording")
    assert capsys.readouterr().err == ""
    assert replay_baseline(path, args)[0] == 14


def test_a_meta_header_after_the_first_window_does_not_count(tmp_path):
    path, _ = record(tmp_path / "late", 7, 20, skip=0, audit=False)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": "meta", "skip_windows": 9}) + "\n")
    assert _skip_windows(parse("--backend", "replay", "--replay-file", str(path))) == (0, "legacy")


@pytest.mark.parametrize("bad", [-1, "20", 2.5, True, None])
def test_a_malformed_recorded_skip_is_not_used(tmp_path, bad):
    path, _ = record(tmp_path / "bad", 7, 20, skip=0, audit=False)
    with_meta(path, skip_windows=bad)
    assert recorded_skip(path) is None


def test_the_replay_backend_ignores_the_meta_record(tmp_path):
    path, _ = record(tmp_path / "ign", 7, 30, skip=0, audit=False)
    plain = ReplayBackend(path)
    with_meta(path, skip_windows=20, source="default", extra="anything")
    with_header = ReplayBackend(path)
    assert [w.window for w in with_header.windows] == [w.window for w in plain.windows]
    assert with_header.measure_window().window == 7 and with_header.probes == plain.probes and with_header.values == plain.values


def test_an_explicit_flag_overrides_the_meta_header_the_audit_and_the_legacy_default(tmp_path, capsys):
    audited, _ = record(tmp_path / "a", 7, 45, skip=20)
    headed, _ = record(tmp_path / "h", 7, 45, skip=0, audit=False)
    with_meta(headed, skip_windows=13)
    legacy, _ = record(tmp_path / "l", 7, 20, skip=0, audit=False)
    for path in (audited, headed, legacy):
        assert _skip_windows(parse("--backend", "replay", "--replay-file", str(path), "--skip-windows", "5")) == (5, "flag")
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
