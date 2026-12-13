import json
from pathlib import Path

import pytest

from hyperion.backend.kvm import FileMetricsSource
from hyperion.backend.replay import RecordingBackend
from hyperion.catalog import load_catalog
from hyperion.harness import EpisodeConfig
from hyperion.models import Change, ChangeSet, Prediction
from hyperion.scenario import load_scenario, scripted_backend
from hyperion.skip import FRESH_DISCARD, drop_stale
from hyperion.tuners import DoNothing

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"


class Backlog:
    def __init__(self, owner):
        self.owner = owner

    def drop_backlog(self):
        n = len(self.owner.queue)
        self.owner.queue.clear()
        return n


LATENCY = ("p50_us", "p99_us", "p999_us")


class Lagged:
    def __init__(self, inner, drops=True, latency_lag=False):
        self.inner = inner
        self.queue = []
        self.in_progress = None
        self.reads = 0
        self.latency_lag = latency_lag
        self.last_latency = None
        if drops:
            self.metrics = Backlog(self)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def tick(self, n=1):
        for _ in range(n):
            w = self.in_progress or self.inner.measure_window()
            self.in_progress = None
            if self.latency_lag:
                t1 = w.tenants["t1"]
                own = {m: getattr(t1, m) for m in LATENCY}
                if self.last_latency is not None:
                    t1 = t1.model_copy(update=self.last_latency)
                    w = w.model_copy(update={"tenants": {**w.tenants, "t1": t1}})
                self.last_latency = own
            self.queue.append(w)

    def measure_window(self):
        self.reads += 1
        if not self.queue:
            self.tick()
        return self.queue.pop(0)

    def write_knob(self, spec, target, value):
        if self.in_progress is None:
            self.in_progress = self.inner.measure_window()
        self.inner.write_knob(spec, target, value)


def tuner_for(backend):
    sc = load_scenario(D2)
    cfg = EpisodeConfig(baseline_windows=6, block_windows=3, stable_windows=6)
    tuner = DoNothing(sc.task, backend, load_catalog(), cfg, None, None)
    tuner.governor.start()
    tuner.setup()
    return tuner


def the_fix(tuner):
    cs = ChangeSet(
        changes=[Change(knob="vcpu_pin", target="t2", value="3")],
        hypothesis_id="h", evidence_ids=[], prediction=Prediction(tenant="t1", metric="p99_us", expected="improve"), rationale="r",
    )
    return tuner.state.new_experiment(cs)


def quiet_d2():
    sc = load_scenario(D2)
    sc.system.noise_pct = 0.0
    return scripted_backend(sc)


def run_fix_after_thinking(drops, thinking_windows):
    backend = Lagged(scripted_backend(load_scenario(D2)), drops=drops)
    tuner = tuner_for(backend)
    backend.tick(thinking_windows)
    verdict = tuner.runner.run(the_fix(tuner))
    fresh = [e["data"] for e in tuner.audit.events if e["event"] == "fresh_windows"]
    return verdict, fresh


def test_without_dropping_stale_windows_the_real_fix_measures_as_no_change():
    verdict, _ = run_fix_after_thinking(drops=False, thinking_windows=20)
    assert verdict.outcome == "no_change"


@pytest.mark.parametrize("thinking_windows", [0, 1, 20, 60])
def test_the_real_fix_is_measured_however_long_the_agent_thought(thinking_windows):
    verdict, fresh = run_fix_after_thinking(drops=True, thinking_windows=thinking_windows)
    assert verdict.outcome == "improved"
    assert 50 < verdict.effect_pct < 60
    assert fresh == [{"owner": "X1", "dropped": thinking_windows, "discarded": 3 * FRESH_DISCARD}]


def test_a_straddling_window_is_never_counted_in_either_arm():
    backend = Lagged(scripted_backend(load_scenario(D2)))
    tuner = tuner_for(backend)
    before = backend.reads
    verdict = tuner.runner.run(the_fix(tuner))
    assert verdict.windows_per_arm == 6
    assert backend.reads - before == 12 + 3 * FRESH_DISCARD


def measured_p99(discard, monkeypatch):
    monkeypatch.setattr("hyperion.skip.FRESH_DISCARD", discard)
    backend = Lagged(quiet_d2(), latency_lag=True)
    tuner = tuner_for(backend)
    backend.tick(5)
    tuner.runner.run(the_fix(tuner))
    return [round(w.tenants["t1"].p99_us, 3) for w in tuner.history[-12:]]


def test_latency_from_a_source_that_lags_one_window_is_clean_after_two_discards(monkeypatch):
    p99 = measured_p99(2, monkeypatch)
    old, new = p99[0], p99[3]
    assert new < old * 0.5
    assert p99 == [old] * 3 + [new] * 6 + [old] * 3


def test_one_discard_lets_a_lagging_latency_source_leak_the_old_setting(monkeypatch):
    p99 = measured_p99(1, monkeypatch)
    old = p99[0]
    assert p99[3] == old and p99[9] != old


def test_snapshot_style_reads_skip_the_backlog(tmp_path):
    path = tmp_path / "metrics.jsonl"
    source = FileMetricsSource(path, timeout_s=1)

    class Kvm:
        metrics = source

        def measure_window(self):
            return source.next_window()

    sc = scripted_backend(load_scenario(D2))
    with path.open("a") as fh:
        for _ in range(5):
            fh.write(json.dumps(sc.measure_window().model_dump(exclude_none=True)) + "\n")
    wrapped = RecordingBackend(Kvm(), tmp_path / "rec.jsonl")
    assert drop_stale(wrapped) == 5
    assert drop_stale(wrapped) == 0
    with path.open("a") as fh:
        fh.write(json.dumps(sc.measure_window().model_dump(exclude_none=True)) + "\n")
    assert wrapped.measure_window().window == 6


def test_backends_without_a_metrics_file_drop_nothing():
    assert drop_stale(scripted_backend(load_scenario(D2))) == 0
