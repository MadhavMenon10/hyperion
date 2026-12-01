import json
from pathlib import Path

from hyperion.backend.replay import RecordingBackend, ReplayBackend
from hyperion.backend.scripted import ScriptedBackend
from hyperion.catalog import load_catalog
from hyperion.cli import main
from hyperion.episode import Episode, EpisodeConfig
from hyperion.llm import ScriptedLlm
from hyperion.scenario import load_scenario
from hyperion.snapshot import snapshot_evidence

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
N1 = ROOT / "examples" / "scenarios" / "n1_healthy.yaml"


def snapshot(tmp_path, windows=12, skip=20):
    scenario = load_scenario(D2)
    out = tmp_path / "snap.jsonl"
    snapshot_evidence(ScriptedBackend(scenario.system), load_catalog(), scenario, out, windows, skip, "flag")
    return scenario, out


def episode_on(scenario, backend, skip=20):
    config = EpisodeConfig(baseline_windows=12, skip_windows=skip, skip_source="flag")
    ep = Episode(scenario.task, backend, load_catalog(), ScriptedLlm([]), ScriptedLlm([]), config)
    ep.setup()
    return ep


def numbers(backend, count):
    return [backend.measure_window().window for _ in range(count)]


def test_the_windows_after_the_baseline_never_come_from_the_post_reset_spike(tmp_path):
    scenario, out = snapshot(tmp_path)
    backend = ReplayBackend(out)
    ep = episode_on(scenario, backend)
    assert [w.window for w in ep.baseline] == list(range(21, 33))
    assert numbers(backend, 24) == list(range(21, 33)) * 2


def test_a_second_and_third_wrap_restart_at_the_same_place(tmp_path):
    scenario, out = snapshot(tmp_path)
    backend = ReplayBackend(out)
    episode_on(scenario, backend)
    served = numbers(backend, 12 * 3 + 5)
    assert min(served) == 21 and served == (list(range(21, 33)) * 3 + [21, 22, 23, 24, 25])


def test_an_explicit_skip_decides_where_the_wrap_restarts(tmp_path):
    scenario, out = snapshot(tmp_path)
    backend = ReplayBackend(out, skip_windows=25)
    for _ in range(32):
        backend.measure_window()
    assert numbers(backend, 3) == [26, 27, 28]


def test_a_recording_with_no_recorded_skip_still_wraps_to_its_first_window(tmp_path):
    scenario = load_scenario(D2)
    path = tmp_path / "old.jsonl"
    backend = RecordingBackend(ScriptedBackend(scenario.system), path)
    for _ in range(4):
        backend.measure_window()
    replay = ReplayBackend(path)
    assert numbers(replay, 6) == [1, 2, 3, 4, 1, 2]


def test_a_recording_that_never_gets_past_the_skip_wraps_to_its_first_window(tmp_path):
    scenario = load_scenario(D2)
    path = tmp_path / "short.jsonl"
    backend = RecordingBackend(ScriptedBackend(scenario.system), path)
    backend.write_meta(skip_windows=20)
    for _ in range(5):
        backend.measure_window()
    assert numbers(ReplayBackend(path), 7) == [1, 2, 3, 4, 5, 1, 2]


def test_noise_skips_nothing_by_default_on_the_scripted_backend_and_20_on_kvm_defaults(tmp_path, capsys):
    result = tmp_path / "noise.json"
    assert main(["noise", "--scenario", str(N1), "--runs", "2", "--windows", "3", "--out", str(result)]) == 0
    capsys.readouterr()
    data = json.loads(result.read_text(encoding="utf-8"))
    assert data["skip_windows"] == 0
    assert data["measured_window_numbers"][0][0] == 1
    assert main(["noise", "--scenario", str(N1), "--runs", "2", "--windows", "3", "--skip-windows", "20", "--out", str(result)]) == 0
    capsys.readouterr()
    data = json.loads(result.read_text(encoding="utf-8"))
    assert data["skip_windows"] == 20 and data["measured_window_numbers"][0][0] == 21
