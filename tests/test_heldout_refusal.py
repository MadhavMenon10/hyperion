import json
from pathlib import Path

import pytest
import yaml

from hyperion import cli
from hyperion.backend.replay import ReplayBackend
from hyperion.backend.scripted import ScriptedBackend
from hyperion.backend.system import BackendError
from hyperion.bench import BenchPlan, build_tuner, run_bench
from hyperion.catalog import load_catalog
from hyperion.episode import Episode
from hyperion.harness import EpisodeConfig, HeldOutRefused
from hyperion.llm import ScriptedLlm
from hyperion.noise import noise_study
from hyperion.scenario import Scenario, scripted_backend
from hyperion.snapshot import snapshot_evidence
from hyperion.tuners import DoNothing, OneShotLlm

MESSAGE = "refusing to run held-out scenario {} without --final: held-out scenarios are off limits until the Gate 2 freeze"


def raw(split, scenario_id="HX"):
    return {
        "task": {
            "scenario_id": scenario_id,
            "description": "keep t1 p99 low",
            "goal": {"tenant": "t1", "metric": "p99_us", "direction": "minimize"},
            "tenants": {"t1": {"vcpus": 2, "role": "kv", "max_memory_mib": 4096}},
        },
        "true_cause": "cpu",
        "split": split,
        "system": {
            "knobs": {"vcpu_pin": {"t1": "1-2"}},
            "tenants": {"t1": {"p99_us": 1800, "rps": 50000, "p50_us": 150, "p999_us": 4200, "cpu_pct": 70, "steal_pct": 1}},
            "host": {"runq": 2.0, "ipc": 0.8, "cpu_pct": 50},
        },
    }


def scenario(split, scenario_id="HX") -> Scenario:
    return Scenario.model_validate(raw(split, scenario_id))


def scenario_file(tmp_path, split, scenario_id="HX") -> Path:
    path = tmp_path / f"{scenario_id}_{split}.yaml"
    path.write_text(yaml.safe_dump(raw(split, scenario_id)), encoding="utf-8")
    return path


def episode(sc, final=False, backend=None):
    config = EpisodeConfig(final=final)
    return Episode(sc.task, backend or ScriptedBackend(sc.system), load_catalog(), ScriptedLlm([]), ScriptedLlm([]), config)


def one_shot(sc, final=False):
    return OneShotLlm(sc.task, ScriptedBackend(sc.system), load_catalog(), EpisodeConfig(final=final), llm=ScriptedLlm([]))


def plan(scenarios, tuners, tmp_path, final=False):
    return BenchPlan(scenarios, tuners, 1, tmp_path / "bench", EpisodeConfig(final=final), scripted_backend, lambda role, sid, d: ScriptedLlm([]))


def test_the_split_reaches_the_task_and_stays_out_of_what_the_model_sees():
    sc = scenario("heldout")
    assert sc.task.split == "heldout"
    assert "split" not in sc.task.model_dump()
    assert scenario("dev").task.split == "dev"


def test_the_engineer_agent_is_refused_on_a_heldout_scenario_without_final():
    sc = scenario("heldout")
    with pytest.raises(HeldOutRefused) as exc:
        episode(sc)
    assert str(exc.value) == MESSAGE.format("HX")
    assert episode(sc, final=True).task.scenario_id == "HX"


def test_the_one_shot_llm_is_refused_on_a_heldout_scenario_without_final():
    sc = scenario("heldout")
    with pytest.raises(HeldOutRefused, match="held-out scenarios are off limits until the Gate 2 freeze"):
        one_shot(sc)
    assert one_shot(sc, final=True).tuner_name == "one_shot_llm"


@pytest.mark.parametrize("name", ["hyperion", "one_shot_llm"])
def test_build_tuner_refuses_llm_tuners_on_heldout(name, tmp_path):
    sc = scenario("heldout")
    p = plan([sc], [name], tmp_path)
    with pytest.raises(HeldOutRefused):
        build_tuner(name, sc, ScriptedBackend(sc.system), load_catalog(), p, tmp_path, "r", 0)
    p_final = plan([sc], [name], tmp_path, final=True)
    assert build_tuner(name, sc, ScriptedBackend(sc.system), load_catalog(), p_final, tmp_path, "r", 0) is not None


def test_a_bench_with_an_llm_tuner_is_refused_before_anything_runs(tmp_path):
    p = plan([scenario("dev", "DV"), scenario("heldout")], ["do_nothing", "hyperion"], tmp_path)
    with pytest.raises(HeldOutRefused, match="HX"):
        run_bench(p, load_catalog(), log=lambda _: None)
    assert not p.out_dir.exists()


def test_a_bench_of_non_llm_tuners_runs_on_a_heldout_scenario_without_final(tmp_path):
    p = plan([scenario("heldout")], ["do_nothing", "reset_to_stock"], tmp_path)
    out = run_bench(p, load_catalog(), log=lambda _: None)
    assert len(out["grades"]) == 2


def test_a_dev_scenario_is_never_refused(tmp_path):
    sc = scenario("dev", "DV")
    assert episode(sc).task.scenario_id == "DV"
    assert one_shot(sc).tuner_name == "one_shot_llm"
    run_bench(plan([sc], ["do_nothing"], tmp_path), load_catalog(), log=lambda _: None)
    assert scenario("unassigned").task.split == "unassigned"
    assert episode(scenario("unassigned")) is not None


def test_final_is_not_needed_for_a_non_llm_tuner(tmp_path):
    sc = scenario("heldout")
    tuner = DoNothing(sc.task, ScriptedBackend(sc.system), load_catalog(), EpisodeConfig(), tmp_path, "r")
    assert tuner.tuner_name == "do_nothing"


def test_noise_and_snapshot_evidence_run_on_a_heldout_scenario(tmp_path):
    sc = scenario("heldout")
    out = noise_study(sc, scripted_backend, 2, 3, 0)
    assert out
    summary = snapshot_evidence(ScriptedBackend(sc.system), load_catalog(), sc, tmp_path / "snap.jsonl", 6, 0, "flag")
    assert summary["scenario_id"] == "HX"


def test_the_cli_refuses_llm_runs_of_a_heldout_scenario_and_final_passes_the_check(tmp_path, capsys):
    path = scenario_file(tmp_path, "heldout")
    base = ["--scenario", str(path), "--out", str(tmp_path / "runs")]
    for tuner in ("hyperion", "one_shot_llm"):
        assert cli.main(["run", *base, "--tuner", tuner]) == 2
        assert MESSAGE.format("HX") in capsys.readouterr().err
        with pytest.raises(SystemExit, match="missing scripted transcript"):
            cli.main(["run", *base, "--tuner", tuner, "--final", "--script-dir", str(tmp_path)])


def test_the_cli_bench_refuses_llm_tuners_on_heldout_and_allows_the_rest(tmp_path, capsys):
    path = scenario_file(tmp_path, "heldout")
    base = ["bench", "--scenarios", str(path), "--out", str(tmp_path / "runs"), "--repeats", "1"]
    assert cli.main([*base, "--tuners", "do_nothing", "hyperion"]) == 2
    assert "HX" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()
    with pytest.raises(SystemExit, match="missing scripted transcript"):
        cli.main([*base, "--tuners", "hyperion", "--final", "--script-dir", str(tmp_path)])
    assert cli.main([*base, "--tuners", "do_nothing", "random_search"]) == 0


def test_the_cli_runs_a_non_llm_tuner_and_a_dev_scenario_without_final(tmp_path):
    held = scenario_file(tmp_path, "heldout")
    dev = scenario_file(tmp_path, "dev", "DV")
    out = ["--out", str(tmp_path / "runs")]
    assert cli.main(["run", "--scenario", str(held), "--tuner", "do_nothing", *out]) in (0, 1)
    with pytest.raises(SystemExit, match="missing scripted transcript"):
        cli.main(["run", "--scenario", str(dev), "--tuner", "hyperion", *out, "--script-dir", str(tmp_path)])


def record(tmp_path, split, scenario_id):
    sc = scenario(split, scenario_id)
    out = tmp_path / f"{scenario_id}.jsonl"
    snapshot_evidence(ScriptedBackend(sc.system), load_catalog(), sc, out, 6, 0, "flag")
    return out


def test_replaying_a_heldout_recording_with_an_llm_tuner_is_refused(tmp_path):
    out = record(tmp_path, "heldout", "HX")
    replay = ReplayBackend(out)
    assert replay.scenario_id == "HX"
    with pytest.raises(HeldOutRefused, match="held-out scenario HX without --final"):
        episode(scenario("heldout"), backend=replay)
    assert episode(scenario("heldout"), final=True, backend=ReplayBackend(out)) is not None


def test_a_heldout_recording_cannot_be_replayed_under_a_dev_scenario(tmp_path):
    out = record(tmp_path, "heldout", "HX")
    with pytest.raises(HeldOutRefused, match="recording of scenario HX as scenario DV"):
        episode(scenario("dev", "DV"), backend=ReplayBackend(out))
    with pytest.raises(HeldOutRefused, match="recording of scenario HX as scenario DV"):
        episode(scenario("dev", "DV"), final=True, backend=ReplayBackend(out))


def test_the_scenario_of_a_recorded_run_comes_from_its_audit_when_the_recording_has_no_meta(tmp_path):
    out = tmp_path / "backend.jsonl"
    src = record(tmp_path, "heldout", "HX")
    out.write_text("\n".join(line for line in src.read_text().splitlines() if '"op": "meta"' not in line) + "\n", encoding="utf-8")
    assert ReplayBackend(out).scenario_id is None
    (tmp_path / "audit.jsonl").write_text(json.dumps({"event": "episode_start", "data": {"scenario": "HX"}}) + "\n", encoding="utf-8")
    assert ReplayBackend(out).scenario_id == "HX"
    with pytest.raises(HeldOutRefused):
        episode(scenario("dev", "DV"), backend=ReplayBackend(out))


def test_replaying_a_dev_recording_with_its_own_dev_scenario_is_allowed(tmp_path):
    out = record(tmp_path, "dev", "DV")
    assert episode(scenario("dev", "DV"), backend=ReplayBackend(out)) is not None


def old_recording(tmp_path, split="dev", scenario_id="DV"):
    out = tmp_path / "old.jsonl"
    src = record(tmp_path, split, scenario_id)
    out.write_text("\n".join(line for line in src.read_text().splitlines() if '"op": "meta"' not in line) + "\n", encoding="utf-8")
    assert not (tmp_path / "audit.jsonl").exists()
    return out


def test_an_old_format_recording_is_refused_for_an_llm_tuner_unless_its_scenario_is_declared(tmp_path):
    out = old_recording(tmp_path)
    replay = ReplayBackend(out)
    assert replay.scenario_id is None
    with pytest.raises(HeldOutRefused, match="can't be determined.*--recording-scenario <ID>"):
        episode(scenario("dev", "DV"), backend=replay)
    with pytest.raises(HeldOutRefused, match="can't be determined"):
        episode(scenario("dev", "DV"), final=True, backend=replay)


def test_an_old_recording_declared_as_a_heldout_id_is_refused(tmp_path):
    out = old_recording(tmp_path, "heldout", "HX")
    with pytest.raises(HeldOutRefused, match="held-out scenario HX without --final"):
        episode(scenario("heldout"), backend=ReplayBackend(out, scenario_id="HX"))
    with pytest.raises(HeldOutRefused, match="recording of scenario HX as scenario DV"):
        episode(scenario("dev", "DV"), backend=ReplayBackend(out, scenario_id="HX"))


def test_an_old_recording_declared_as_the_matching_dev_id_runs(tmp_path):
    out = old_recording(tmp_path)
    assert episode(scenario("dev", "DV"), backend=ReplayBackend(out, scenario_id="DV")) is not None
    with pytest.raises(HeldOutRefused, match="recording of scenario DV as scenario DW"):
        episode(scenario("dev", "DW"), backend=ReplayBackend(out, scenario_id="DV"))


def test_a_declared_id_that_contradicts_the_recording_is_an_error(tmp_path):
    out = record(tmp_path, "heldout", "HX")
    with pytest.raises(BackendError, match="recording of scenario HX, but it was declared as scenario DV"):
        ReplayBackend(out, scenario_id="DV")


def test_a_non_llm_tuner_does_not_need_the_recording_declared(tmp_path):
    out = old_recording(tmp_path)
    sc = scenario("dev", "DV")
    assert DoNothing(sc.task, ReplayBackend(out), load_catalog(), EpisodeConfig(), tmp_path, "r") is not None


def test_the_cli_passes_the_declared_scenario_to_the_replay_backend(tmp_path, capsys):
    out = old_recording(tmp_path)
    held = scenario_file(tmp_path, "dev", "DV")
    base = ["run", "--scenario", str(held), "--out", str(tmp_path / "runs"), "--backend", "replay", "--replay-file", str(out), "--skip-windows", "0", "--script-dir", str(tmp_path)]
    for role in ("engineer", "reviewer"):
        (tmp_path / f"dv_{role}.jsonl").write_text("", encoding="utf-8")
    assert cli.main([*base, "--tuner", "hyperion"]) == 2
    assert "--recording-scenario <ID>" in capsys.readouterr().err
    assert cli.main([*base, "--tuner", "hyperion", "--recording-scenario", "HX"]) == 2
    assert "recording of scenario HX as scenario DV" in capsys.readouterr().err
    code = cli.main([*base, "--tuner", "hyperion", "--recording-scenario", "DV"])
    assert code in (0, 1) and "refusing" not in capsys.readouterr().err
