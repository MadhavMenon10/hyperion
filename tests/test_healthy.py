import json
from pathlib import Path

from hyperion import healthy
from hyperion.backend.scripted import ScriptedBackend
from hyperion.catalog import load_catalog
from hyperion.episode import Episode
from hyperion.harness import EpisodeConfig
from hyperion.llm import ScriptedLlm
from hyperion.scenario import load_scenario

ROOT = Path(__file__).resolve().parents[1]
TESTBEDS = ROOT / "testbeds"

QUALIFIED_CLEAN = {
    ("najam-1", ()): [1093.17, 1073.33, 1087.67, 1075.09, 1073.31, 1098.54],
    ("najam-1", ("fio",)): [34.28],
}


def test_every_real_testbed_has_a_default_reference_from_680_measured_windows():
    for tb in ("najam-1", "madhav-1"):
        data = json.loads((TESTBEDS / tb / "healthy.json").read_text())
        assert data["testbed_id"] == tb and data["decision"] == 31
        prof = data["profiles"]["default"]
        assert prof["windows"] == 680 and prof["scenario_id"] == "N1"
        assert set(prof["metrics"]) >= {"t1", "t2", "t3", "host"}
        assert data["provenance"]["default"]["sha256"]


def test_the_reference_matches_the_clean_levels_measured_in_qualification():
    for (tb, workloads), cleans in QUALIFIED_CLEAN.items():
        ref = healthy.load(tb, workloads, TESTBEDS)
        metric = "wr_p999_us" if workloads else "p99_us"
        lo, hi = ref["t1"][metric]["range_of_12_window_means"]
        for clean in cleans:
            assert lo <= clean <= hi or abs(clean - ref["t1"][metric]["mean"]) / clean < 0.02, (tb, workloads, lo, hi, clean)


def test_d5_and_d9_faults_sit_far_outside_the_reference_but_d10_does_not():
    plain = healthy.load("najam-1", (), TESTBEDS)["t1"]["p99_us"]["range_of_12_window_means"]
    fio = healthy.load("najam-1", ("fio",), TESTBEDS)["t1"]["wr_p999_us"]["range_of_12_window_means"]
    assert 2700.64 > 2 * plain[1] and 1921.01 > 1.5 * plain[1]
    assert fio[0] <= 44.59 <= fio[1]


def test_there_is_no_reference_for_scripted_backends_or_unknown_workloads():
    assert healthy.load("scripted", (), TESTBEDS) is None
    assert healthy.load(None, (), TESTBEDS) is None
    assert healthy.load("najam-1", ("kvhigh",), TESTBEDS) is None
    assert healthy.load("najam-1", ("kvlarge",), TESTBEDS)["t1"]["p99_us"]["mean"] > 0
    assert healthy.load("madhav-1", ("fio",), TESTBEDS) is None


def test_build_profile_counts_only_the_measured_windows(tmp_path):
    rec = tmp_path / "x.jsonl"
    rows = [{"op": "meta", "testbed_id": "t"}]
    rows += [{"op": "window", "data": {"window": i, "tenants": {"t1": {"p99_us": 1000.0 + i}}, "host": {"runq": 1.0}}} for i in range(10)]
    rec.write_text("\n".join(json.dumps(r) for r in rows))
    rec.with_suffix(".json").write_text(json.dumps({"scenario_id": "N1", "idle_windows": {"count": 5, "first": 3, "last": 7}}))
    prof = healthy.build_profile(rec)
    assert prof["windows"] == 5
    p99 = healthy.summarize([r["data"] for r in rows[4:9]], block=2)["t1"]["p99_us"]
    assert p99 == {"mean": 1005.0, "range_of_12_window_means": [1003.5, 1005.5], "single_window_range": [1003.0, 1007.0]}
    assert prof["metrics"]["t1"]["p99_us"]["mean"] == 1005.0


SCRIPTED = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"


def episode_on(testbed_id):
    scenario = load_scenario(SCRIPTED)
    backend = ScriptedBackend(scenario.system)
    backend.testbed_id = testbed_id
    ep = Episode(scenario.task, backend, load_catalog(), ScriptedLlm([]), ScriptedLlm([]), EpisodeConfig(baseline_windows=3), None)
    ep.setup()
    return ep


def test_the_agent_sees_the_reference_in_its_brief_and_in_every_snapshot(monkeypatch):
    monkeypatch.setattr(healthy, "current_dir", lambda: TESTBEDS)
    ep = episode_on("najam-1")
    assert ep.healthy and ep.healthy["t1"]["p99_us"]["mean"] > 0 and "idle" in ep.healthy["note"]
    brief = json.loads(ep._opening().split("\n", 1)[1])
    assert brief["healthy_reference"] == ep.healthy
    out, is_error = ep.toolbox.dispatch("snapshot_metrics", {})
    assert not is_error and out["result"]["healthy_reference"] == ep.healthy
    assert len(json.dumps(out)) < 20000


def test_without_a_reference_the_snapshot_is_unchanged():
    ep = episode_on("scripted")
    assert ep.healthy is None
    out, _ = ep.toolbox.dispatch("snapshot_metrics", {})
    assert "healthy_reference" not in out["result"]


def test_one_shot_llm_gets_the_same_reference(monkeypatch):
    from hyperion.tuners import OneShotLlm

    monkeypatch.setattr(healthy, "current_dir", lambda: TESTBEDS)
    scenario = load_scenario(SCRIPTED)
    backend = ScriptedBackend(scenario.system)
    backend.testbed_id = "najam-1"
    tuner = OneShotLlm(scenario.task, backend, load_catalog(), EpisodeConfig(baseline_windows=3), llm=ScriptedLlm([]))
    tuner.setup()
    assert tuner._brief(None)["healthy_reference"] == healthy.load("najam-1", (), TESTBEDS)
