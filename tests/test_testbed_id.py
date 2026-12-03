"""The testbed id on every result, and the per-testbed files (docs/testbed-id-proposal.md, step 2)."""

import json
from pathlib import Path

import pytest
import yaml

from hyperion import testbeds
from hyperion.analysis import MixedTestbeds, analyze, load_grades, to_markdown
from hyperion.backend.kvm import KvmBackend, NullMetrics, load_testbed
from hyperion.backend.kvm import TestbedConfig as BedConfig
from hyperion.backend.replay import RecordingBackend, ReplayBackend
from hyperion.backend.scripted import ScriptedBackend
from hyperion.backend.system import BackendError
from hyperion.bench import BenchPlan, run_bench
from hyperion.catalog import load_catalog
from hyperion.cli import main
from hyperion.grader import grade
from hyperion.harness import EpisodeConfig
from hyperion.noise import noise_study
from hyperion.qualify import qualify
from hyperion.record_calibration import record_calibration
from hyperion.scenario import load_scenario, scripted_backend
from hyperion.snapshot import snapshot_evidence
from hyperion.space import load_profile
from hyperion.tuners import DoNothing, ResetToStock

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
N1 = ROOT / "examples" / "scenarios" / "n1_healthy.yaml"
SCRIPTS = ROOT / "scripts" / "testbed"


class Najam(ScriptedBackend):
    testbed_id = "najam-1"


class Madhav(ScriptedBackend):
    testbed_id = "madhav-1"


@pytest.fixture(autouse=True)
def fresh_state():
    testbeds._warned.clear()
    testbeds.use_dir(Path("testbeds"))
    yield
    testbeds._warned.clear()
    testbeds.use_dir(Path("testbeds"))


def config():
    cfg = EpisodeConfig(baseline_windows=6, block_windows=3, stable_windows=6)
    cfg.limits.max_experiments = 3
    return cfg


def backend_for(cls):
    return lambda sc: cls(sc.system)


def run_tuner(cls, backend_cls, path=D2, tmp_path=None):
    sc = load_scenario(path)
    tuner = cls(sc.task, backend_cls(sc.system), load_catalog(), config(), tmp_path, None)
    return tuner.run(), sc


def grade_row(scenario_id, tuner, testbed_id, **extra):
    row = {
        "scenario_id": scenario_id,
        "tuner": tuner,
        "kind": "diagnose",
        "goal_effect_pct": 10.0,
        "diagnosis_correct": True,
        "false_action": False,
        "guard_reverts": 0,
        "fair": True,
        "usd": 0.1,
    }
    if testbed_id is not None:
        row["testbed_id"] = testbed_id
    return {**row, **extra}


def write_results(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"run_id": "x", "grade": r, "result": {}}) + "\n" for r in rows), encoding="utf-8")
    return path


def scenarios():
    return {"D2": load_scenario(D2), "N1": load_scenario(N1)}


# ---- the field and the id format ------------------------------------------------------------------------------


@pytest.mark.parametrize("good", ["madhav-1", "najam-1", "x9-12"])
def test_the_two_ids_and_the_agreed_format_pass(good):
    assert testbeds.check_id(good) == good


@pytest.mark.parametrize("bad", ["madhav", "Madhav-1", "najam_1", "najam-1-2", "-1", "najam-", "scripted", "replay", "", None, 3])
def test_other_ids_are_refused(bad):
    with pytest.raises(ValueError):
        testbeds.check_id(bad)


def test_a_testbed_yaml_without_a_testbed_id_is_refused_naming_the_file_and_the_fix(tmp_path):
    f = tmp_path / "testbed.yaml"
    f.write_text("domains: {t1: t1}\nvcpus: {t1: 2}\nmetrics_file: /tmp/m\n", encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        load_testbed(f)
    assert str(f) in str(exc.value) and "testbed_id: madhav-1" in str(exc.value) and "/etc/hyperion/testbed_id" in str(exc.value)


def test_a_testbed_yaml_with_a_malformed_id_is_refused(tmp_path):
    f = tmp_path / "testbed.yaml"
    f.write_text("testbed_id: Madhav_1\ndomains: {t1: t1}\nvcpus: {t1: 2}\nmetrics_file: /tmp/m\n", encoding="utf-8")
    with pytest.raises(ValueError, match="testbed_id"):
        load_testbed(f)


def test_a_testbed_yaml_with_the_id_loads(tmp_path):
    f = tmp_path / "testbed.yaml"
    f.write_text("testbed_id: najam-1\ndomains: {t1: t1}\nvcpus: {t1: 2}\nmetrics_file: /tmp/m\n", encoding="utf-8")
    assert load_testbed(f).testbed_id == "najam-1"


def bed(tmp_path, testbed_id="najam-1"):
    return BedConfig(testbed_id=testbed_id, domains={"t1": "t1"}, vcpus={"t1": 2}, metrics_file=tmp_path / "m.jsonl")


def test_the_kvm_backend_reports_the_id_from_its_config(tmp_path):
    id_file = tmp_path / "testbed_id"
    id_file.write_text("najam-1\n", encoding="utf-8")
    assert KvmBackend(bed(tmp_path), metrics=NullMetrics(), testbed_id_file=id_file).testbed_id == "najam-1"


def test_the_kvm_backend_refuses_to_start_when_the_id_file_disagrees(tmp_path):
    id_file = tmp_path / "testbed_id"
    id_file.write_text("madhav-1\n", encoding="utf-8")
    with pytest.raises(BackendError) as exc:
        KvmBackend(bed(tmp_path, "najam-1"), metrics=NullMetrics(), testbed_id_file=id_file)
    assert "najam-1" in str(exc.value) and "madhav-1" in str(exc.value) and str(id_file) in str(exc.value)


def test_a_missing_id_file_only_warns_once(tmp_path, capsys):
    id_file = tmp_path / "absent"
    KvmBackend(bed(tmp_path), metrics=NullMetrics(), testbed_id_file=id_file)
    KvmBackend(bed(tmp_path), metrics=NullMetrics(), testbed_id_file=id_file)
    err = capsys.readouterr().err
    assert err.count("warning") == 1 and str(id_file) in err and "najam-1" in err


def test_scripted_and_replay_backends_have_their_own_ids(tmp_path):
    sc = load_scenario(D2)
    assert scripted_backend(sc).testbed_id == "scripted"
    rec = tmp_path / "backend.jsonl"
    recording = RecordingBackend(scripted_backend(sc), rec)
    recording.measure_window()
    assert ReplayBackend(rec).testbed_id == "replay"


# ---- writers --------------------------------------------------------------------------------------------------


def test_the_result_the_grade_and_the_audit_start_event_carry_the_backends_id(tmp_path):
    result, sc = run_tuner(DoNothing, Najam, tmp_path=tmp_path)
    assert result["testbed_id"] == "najam-1"
    assert grade(result, sc)["testbed_id"] == "najam-1"
    assert json.loads((tmp_path / "result.json").read_text())["testbed_id"] == "najam-1"


def test_the_llm_episode_audit_start_event_carries_the_id(tmp_path):
    from hyperion.episode import Episode
    from hyperion.llm import ScriptedLlm

    scripts = ROOT / "examples" / "scripts"
    sc = load_scenario(D2)
    ep = Episode(
        sc.task,
        Najam(sc.system),
        load_catalog(),
        ScriptedLlm.from_jsonl(scripts / "d2_engineer.jsonl"),
        ScriptedLlm.from_jsonl(scripts / "d2_reviewer.jsonl"),
        EpisodeConfig(baseline_windows=6, stable_windows=6),
        tmp_path,
    )
    ep.run()
    starts = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines() if '"episode_start"' in x]
    assert starts[0]["data"]["testbed_id"] == "najam-1"


def test_bench_results_and_summary_carry_the_id(tmp_path):
    sc = load_scenario(D2)
    plan = BenchPlan([sc], ["do_nothing"], 1, tmp_path, config(), backend_for(Najam))
    run_bench(plan, load_catalog(), log=lambda s: None)
    row = json.loads((tmp_path / "results.jsonl").read_text().splitlines()[0])
    assert row["grade"]["testbed_id"] == "najam-1" and row["result"]["testbed_id"] == "najam-1"
    assert json.loads((tmp_path / "summary.json").read_text())["testbed_id"] == "najam-1"


def test_noise_and_qualify_outputs_carry_the_id():
    sc = load_scenario(N1)
    assert noise_study(sc, backend_for(Najam), runs=2, windows=4, skip_windows=0)["testbed_id"] == "najam-1"
    out = qualify(load_scenario(D2), load_scenario(N1), load_catalog(), backend_for(Najam), runs=6, windows=6, skip_windows=0)
    assert out["testbed_id"] == "najam-1"


def test_snapshot_and_calibration_summaries_and_recordings_carry_the_id(tmp_path):
    sc = load_scenario(D2)
    out = tmp_path / "snap.jsonl"
    summary = snapshot_evidence(Najam(sc.system), load_catalog(), sc, out, windows=3, skip_windows=0)
    assert summary["testbed_id"] == "najam-1"
    assert json.loads(out.read_text().splitlines()[0])["testbed_id"] == "najam-1"
    cal = tmp_path / "cal.jsonl"
    summary = record_calibration(Najam(sc.system), load_catalog(), sc, cal, idle_windows=2, aa_pieces=2, skip_windows=0, baseline_windows=2)
    assert summary["testbed_id"] == "najam-1"
    first = json.loads(cal.read_text().splitlines()[0])
    assert first == {"op": "meta", "testbed_id": "najam-1"}


def test_a_backend_recording_starts_with_a_meta_line_naming_the_id_and_only_into_an_empty_file(tmp_path):
    sc = load_scenario(D2)
    path = tmp_path / "backend.jsonl"
    rec = RecordingBackend(Najam(sc.system), path)
    rec.measure_window()
    rec.measure_window()
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert lines[0] == {"op": "meta", "testbed_id": "najam-1"}
    assert [x["op"] for x in lines] == ["meta", "window", "window"]
    path2 = tmp_path / "other.jsonl"
    rec2 = RecordingBackend(Najam(sc.system), path2)
    rec2.write_meta(skip_windows=5, source="flag")
    rec2.measure_window()
    lines2 = [json.loads(x) for x in path2.read_text().splitlines()]
    assert lines2[0] == {"op": "meta", "testbed_id": "najam-1", "skip_windows": 5, "source": "flag"}
    assert [x["op"] for x in lines2] == ["meta", "window"]


def test_a_recording_with_an_id_replays_and_reports_replay_and_keeps_the_recorded_id(tmp_path):
    sc = load_scenario(D2)
    path = tmp_path / "backend.jsonl"
    rec = RecordingBackend(Najam(sc.system), path)
    rec.measure_window()
    replay = ReplayBackend(path)
    assert replay.testbed_id == "replay" and replay.recorded_testbed_id == "najam-1"
    assert replay.measure_window().window == 1


def test_an_old_recording_without_the_id_still_replays_and_reports_replay(tmp_path):
    sc = load_scenario(D2)
    inner = scripted_backend(sc)
    path = tmp_path / "old.jsonl"
    w = inner.measure_window()
    path.write_text(json.dumps({"op": "meta", "skip_windows": 0, "source": "flag", "scenario_id": "D2"}) + "\n" + json.dumps({"op": "window", "data": w.model_dump(exclude_none=True)}) + "\n")
    replay = ReplayBackend(path)
    assert replay.testbed_id == "replay" and replay.recorded_testbed_id is None
    assert replay.measure_window().window == w.window


def test_capture_stock_output_carries_the_id(tmp_path, monkeypatch):
    from hyperion import cli

    monkeypatch.setattr(cli, "KvmBackend", lambda config, metrics=None: object())
    monkeypatch.setattr(cli, "capture_profile", lambda backend, catalog, vms: ({"swappiness": 60}, []))
    f = tmp_path / "testbed.yaml"
    f.write_text("testbed_id: najam-1\ndomains: {t1: t1}\nvcpus: {t1: 2}\nmetrics_file: /tmp/m\n", encoding="utf-8")
    out = tmp_path / "stock.yaml"
    assert main(["capture-stock", "--testbed", str(f), "--out", str(out)]) == 0
    stock = yaml.safe_load(out.read_text())["stock"]
    assert stock["testbed_id"] == "najam-1" and stock["values"] == {"swappiness": 60} and "source" in stock


def test_check_backend_output_carries_the_id(tmp_path, monkeypatch):
    from hyperion import cli

    class Fake:
        testbed_id = "najam-1"

    monkeypatch.setattr(cli, "KvmBackend", lambda config, metrics=None: Fake())
    monkeypatch.setattr(cli, "check_backend", lambda *a, **k: {"summary": {}, "knobs": [], "probes": []})
    f = tmp_path / "testbed.yaml"
    f.write_text("testbed_id: najam-1\ndomains: {t1: t1}\nvcpus: {t1: 2}\nmetrics_file: /tmp/m\n", encoding="utf-8")
    out = tmp_path / "check.json"
    assert main(["check-backend", "--testbed", str(f), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["testbed_id"] == "najam-1"


# ---- analyze --------------------------------------------------------------------------------------------------


def test_a_scenario_whose_records_mix_testbeds_is_refused_naming_both_ids_and_the_files(tmp_path, capsys):
    a = write_results(tmp_path / "a" / "results.jsonl", [grade_row("D2", "hyperion", "madhav-1")])
    b = write_results(tmp_path / "b" / "results.jsonl", [grade_row("D2", "hyperion", "najam-1")])
    code = main(["analyze", "--results", str(a), str(b), "--scenarios", str(ROOT / "examples" / "scenarios")])
    err = capsys.readouterr().err
    assert code == 2
    assert "madhav-1" in err and "najam-1" in err and str(a) in err and str(b) in err and "D2" in err


def test_a_mix_between_arms_of_one_scenario_is_refused_too(tmp_path):
    a = write_results(tmp_path / "a.jsonl", [grade_row("D2", "hyperion", "madhav-1"), grade_row("D2", "one_shot_llm", "madhav-1")])
    b = write_results(tmp_path / "b.jsonl", [grade_row("D2", "bayes_opt", "najam-1")])
    with pytest.raises(MixedTestbeds) as exc:
        analyze(load_grades([a, b]), scenarios())
    assert "madhav-1" in str(exc.value) and "najam-1" in str(exc.value) and str(a) in str(exc.value) and str(b) in str(exc.value)


def test_two_scenarios_each_on_one_different_testbed_are_pooled_and_reported_separately(tmp_path):
    a = write_results(tmp_path / "a.jsonl", [grade_row("D2", "hyperion", "madhav-1"), grade_row("D2", "one_shot_llm", "madhav-1", goal_effect_pct=2.0)])
    b = write_results(tmp_path / "b.jsonl", [grade_row("N1", "hyperion", "najam-1", kind="do_nothing", goal_effect_pct=None, diagnosis_correct=None, false_action=False)])
    report = analyze(load_grades([a, b]), scenarios())
    assert report["testbed_ids"] == ["madhav-1", "najam-1"]
    assert report["scenarios"] == ["D2", "N1"] and report["tuners"]["hyperion"]["runs"] == 2
    assert set(report["by_testbed"]) == {"madhav-1", "najam-1"}
    assert report["by_testbed"]["madhav-1"]["scenarios"] == ["D2"] and report["by_testbed"]["najam-1"]["scenarios"] == ["N1"]
    text = to_markdown(report)
    assert "Testbeds: madhav-1, najam-1" in text and "Testbed madhav-1 alone" in text and "Testbed najam-1 alone" in text


def test_the_testbed_id_option_filters_a_mixed_input_to_one_testbed(tmp_path, capsys):
    rows = [grade_row("D2", "hyperion", "madhav-1"), grade_row("D2", "hyperion", "najam-1")]
    f = write_results(tmp_path / "r.jsonl", rows)
    assert main(["analyze", "--results", str(f), "--scenarios", str(ROOT / "examples" / "scenarios")]) == 2
    capsys.readouterr()
    out = tmp_path / "report.md"
    assert main(["analyze", "--results", str(f), "--testbed-id", "najam-1", "--scenarios", str(ROOT / "examples" / "scenarios"), "--out", str(out)]) == 0
    report = json.loads(out.with_suffix(".json").read_text())
    assert report["testbed_ids"] == ["najam-1"] and report["tuners"]["hyperion"]["runs"] == 1 and report["filtered_to_testbed"] == "najam-1"


@pytest.mark.parametrize("fake", ["scripted", "replay"])
def test_scripted_and_replay_results_are_never_pooled_with_real_ones(tmp_path, fake):
    a = write_results(tmp_path / "a.jsonl", [grade_row("D2", "hyperion", "madhav-1")])
    b = write_results(tmp_path / "b.jsonl", [grade_row("N1", "hyperion", fake, kind="do_nothing")])
    with pytest.raises(MixedTestbeds) as exc:
        analyze(load_grades([a, b]), scenarios())
    assert fake in str(exc.value) and "madhav-1" in str(exc.value) and str(b) in str(exc.value)


def test_scripted_results_alone_still_analyze(tmp_path):
    a = write_results(tmp_path / "a.jsonl", [grade_row("D2", "hyperion", "scripted")])
    assert analyze(load_grades([a]), scenarios())["testbed_ids"] == ["scripted"]


def test_a_record_without_the_field_reads_as_madhav_1_and_warns_naming_the_file(tmp_path, capsys):
    f = write_results(tmp_path / "old.jsonl", [grade_row("D2", "hyperion", None), grade_row("D2", "one_shot_llm", None)])
    grades = load_grades([f])
    assert {g["testbed_id"] for g in grades} == {"madhav-1"}
    err = capsys.readouterr().err
    assert err.count("warning") == 1 and str(f) in err and "madhav-1" in err


def test_a_record_that_has_the_field_is_never_overridden(tmp_path, capsys):
    d = tmp_path / "bed"
    d.mkdir()
    (d / "legacy.yaml").write_text("sess4: najam-1\n")
    f = write_results(tmp_path / "results" / "sess4" / "results.jsonl", [grade_row("D2", "hyperion", "madhav-1")])
    assert load_grades([f], d)[0]["testbed_id"] == "madhav-1"
    assert capsys.readouterr().err == ""


def test_a_legacy_entry_wins_over_the_default(tmp_path, capsys):
    d = tmp_path / "bed"
    d.mkdir()
    (d / "legacy.yaml").write_text("sess4: najam-1\n")
    f = write_results(tmp_path / "results" / "sess4" / "results.jsonl", [grade_row("D2", "hyperion", None)])
    g = write_results(tmp_path / "results" / "sess2" / "results.jsonl", [grade_row("N1", "hyperion", None, kind="do_nothing")])
    assert load_grades([f], d)[0]["testbed_id"] == "najam-1"
    assert load_grades([g], d)[0]["testbed_id"] == "madhav-1"
    assert "najam-1" in capsys.readouterr().err


def test_the_shipped_legacy_file_is_empty():
    assert testbeds.legacy_sessions(ROOT / "testbeds") == {}
    assert (ROOT / "testbeds" / "legacy.yaml").read_text().strip().startswith("#")


# ---- stock profiles -------------------------------------------------------------------------------------------


def stock_dir(tmp_path, testbed_id, value, extra=None):
    d = tmp_path / "bed"
    (d / testbed_id).mkdir(parents=True)
    entry = {"source": "test", "values": {"cgroup_cpu_weight": value}, **(extra or {})}
    (d / testbed_id / "stock.yaml").write_text(yaml.safe_dump({"stock": entry}), encoding="utf-8")
    return d


def test_the_shipped_madhav_stock_is_the_old_package_stock_and_the_package_keeps_only_expert():
    shipped = yaml.safe_load((ROOT / "testbeds" / "madhav-1" / "stock.yaml").read_text())
    assert set(shipped) == {"stock"} and shipped["stock"]["values"]["cpuidle_governor"] == "haltpoll"
    assert "Nov 27 2026" in shipped["stock"]["source"]
    package = yaml.safe_load((ROOT / "src" / "hyperion" / "data" / "profiles.yaml").read_text())
    assert set(package) == {"expert"}
    assert load_profile("expert")["values"]
    najam = yaml.safe_load((ROOT / "testbeds" / "najam-1" / "stock.yaml").read_text())["stock"]["values"]
    assert {k: v for k, v in najam.items() if k != "vhost_pin"} == shipped["stock"]["values"]


DECOYS = {
    "ksm_pages_to_scan": 150,
    "ksm_sleep_millisecs": 30,
    "host_swappiness": 50,
    "guest_swappiness": 50,
    "vm_dirty_expire_centisecs": 2500,
    "net_netdev_max_backlog": 2000,
    "sched_migration_cost_ns": 400000,
}


def test_no_shipped_stock_holds_the_decoys():
    # A stock captured after any reset holds what decoys.sh sets, and reset_to_stock would then restore the decoys.
    text = (ROOT / "scripts" / "testbed" / "decoys.sh").read_text()
    for value in DECOYS.values():
        assert str(value) in text
    for path in sorted((ROOT / "testbeds").glob("*/stock.yaml")):
        values = yaml.safe_load(path.read_text())["stock"]["values"]
        held = {k: v for k, v in DECOYS.items() if values.get(k) == v}
        assert not held, f"{path} holds decoy values {held}: capture stock before the first reset"


def test_stock_comes_from_the_testbeds_own_file(tmp_path):
    d = stock_dir(tmp_path, "najam-1", 777)
    assert load_profile("stock", "najam-1", d)["values"] == {"cgroup_cpu_weight": 777}


def test_a_missing_stock_file_is_an_error_and_never_falls_back_to_another_testbed_or_the_package(tmp_path):
    d = stock_dir(tmp_path, "madhav-1", 100)
    with pytest.raises(testbeds.StockMissing) as exc:
        load_profile("stock", "najam-1", d)
    assert "najam-1" in str(exc.value) and "capture-stock" in str(exc.value)
    with pytest.raises(ValueError):
        load_profile("stock")


def test_a_stock_file_captured_on_another_testbed_is_refused(tmp_path):
    d = stock_dir(tmp_path, "najam-1", 5, {"testbed_id": "madhav-1"})
    with pytest.raises(testbeds.StockMissing, match="madhav-1"):
        load_profile("stock", "najam-1", d)


def test_reset_to_stock_on_najam_1_applies_najam_1s_stock_not_madhavs(tmp_path):
    d = stock_dir(tmp_path, "najam-1", 777)
    testbeds.use_dir(d)
    sc = load_scenario(N1)
    backend = Najam(sc.system)
    result = ResetToStock(sc.task, backend, load_catalog(), config(), None, None).run()
    assert result["status"] == "reported" and result["testbed_id"] == "najam-1"
    assert result["profile"] == "stock"
    assert result["applied"]
    assert [w for w in backend.writes[:3]] == [("cgroup_cpu_weight", t, 777) for t in ("t1", "t2", "t3")]


def test_reset_to_stock_on_najam_1_without_its_file_errors_and_applies_nothing(tmp_path):
    testbeds.use_dir(stock_dir(tmp_path, "madhav-1", 100))
    sc = load_scenario(N1)
    backend = Najam(sc.system)
    before = dict(backend.values)
    result = ResetToStock(sc.task, backend, load_catalog(), config(), None, None).run()
    assert result["status"] == "error" and "najam-1" in result["error"] and "capture-stock" in result["error"]
    assert backend.values == before and backend.writes == []


def test_a_scripted_run_uses_the_reference_stock_so_tests_need_no_file(tmp_path):
    testbeds.use_dir(ROOT / "testbeds")
    sc = load_scenario(N1)
    result = ResetToStock(sc.task, scripted_backend(sc), load_catalog(), config(), None, None).run()
    assert result["status"] == "reported" and result["testbed_id"] == "scripted"


def test_bench_refuses_to_start_reset_to_stock_when_the_testbeds_stock_is_missing(tmp_path):
    testbeds.use_dir(stock_dir(tmp_path, "madhav-1", 100))
    sc = load_scenario(N1)
    plan = BenchPlan([sc], ["reset_to_stock"], 1, tmp_path / "out", config(), backend_for(Najam), testbed_id="najam-1")
    with pytest.raises(testbeds.Refused, match="najam-1"):
        run_bench(plan, load_catalog(), log=lambda s: None)
    assert not (tmp_path / "out").exists()


def test_the_run_command_refuses_with_status_2_and_the_message(tmp_path, capsys, monkeypatch):
    from hyperion import cli

    f = tmp_path / "testbed.yaml"
    f.write_text("testbed_id: najam-1\ndomains: {t1: t1}\nvcpus: {t1: 2}\nmetrics_file: /tmp/m\n", encoding="utf-8")
    monkeypatch.setattr(cli, "prepare", lambda *a, **k: [])
    code = main(["run", "--scenario", str(N1), "--tuner", "reset_to_stock", "--backend", "kvm", "--testbed", str(f), "--testbeds-dir", str(stock_dir(tmp_path, "madhav-1", 1)), "--out", str(tmp_path / "runs")])
    assert code == 2 and "najam-1" in capsys.readouterr().err
    assert not (tmp_path / "runs").exists()


def test_bench_refuses_to_append_to_another_testbeds_results(tmp_path):
    out = tmp_path / "out"
    write_results(out / "results.jsonl", [grade_row("D2", "do_nothing", "madhav-1")])
    sc = load_scenario(N1)
    plan = BenchPlan([sc], ["do_nothing"], 1, out, config(), backend_for(Najam), testbed_id="najam-1")
    with pytest.raises(testbeds.Refused, match="madhav-1"):
        run_bench(plan, load_catalog(), log=lambda s: None)
    assert len((out / "results.jsonl").read_text().splitlines()) == 1


def test_bench_appends_to_its_own_testbeds_results(tmp_path):
    out = tmp_path / "out"
    write_results(out / "results.jsonl", [grade_row("D2", "do_nothing", "najam-1")])
    plan = BenchPlan([load_scenario(N1)], ["do_nothing"], 1, out, config(), backend_for(Najam), testbed_id="najam-1")
    run_bench(plan, load_catalog(), log=lambda s: None)
    assert len((out / "results.jsonl").read_text().splitlines()) == 2


# ---- noise floors ---------------------------------------------------------------------------------------------


def floors_dir(tmp_path, testbed_id, scenario_id, floor):
    d = tmp_path / "floors"
    (d / testbed_id).mkdir(parents=True)
    (d / testbed_id / "noise-floors.yaml").write_text(
        yaml.safe_dump({scenario_id: {"noise_floor_pct": floor, "runs": 10, "windows": 24, "date": "2026-12-02"}}), encoding="utf-8"
    )
    return d


def test_the_harness_uses_the_testbeds_noise_floor(tmp_path):
    testbeds.use_dir(floors_dir(tmp_path, "najam-1", "D2", 7.5))
    sc = load_scenario(D2)
    tuner = DoNothing(sc.task, Najam(sc.system), load_catalog(), config(), None, None)
    assert tuner.task.noise_floor_pct == 7.5 and tuner.state.task.noise_floor_pct == 7.5
    other = DoNothing(sc.task, Madhav(sc.system), load_catalog(), config(), None, None)
    assert other.task.noise_floor_pct == 3.0


def test_qualify_uses_the_testbeds_noise_floor(tmp_path):
    testbeds.use_dir(floors_dir(tmp_path, "najam-1", "D2", 7.5))
    out = qualify(load_scenario(D2), load_scenario(N1), load_catalog(), backend_for(Najam), runs=6, windows=6, skip_windows=0)
    assert "log(1 + 7.5%)" in out["rule"]


def test_a_missing_floor_falls_back_to_3_and_warns_once_per_testbed_and_scenario(tmp_path, capsys):
    testbeds.use_dir(tmp_path)
    sc = load_scenario(D2)
    for _ in range(3):
        assert testbeds.noise_floor(sc.task, "najam-1") == 3.0
    err = capsys.readouterr().err
    assert err.count("warning") == 1 and "najam-1" in err and "D2" in err
    testbeds.noise_floor(sc.task, "madhav-1")
    testbeds.noise_floor(load_scenario(N1).task, "najam-1")
    assert capsys.readouterr().err.count("warning") == 2


def test_a_floor_set_in_the_scenario_file_beats_the_testbed_entry(tmp_path):
    testbeds.use_dir(floors_dir(tmp_path, "najam-1", "D2", 7.5))
    raw = yaml.safe_load(D2.read_text())
    raw["task"]["noise_floor_pct"] = 4.25
    f = tmp_path / "d2.yaml"
    f.write_text(yaml.safe_dump(raw))
    assert testbeds.noise_floor(load_scenario(f).task, "najam-1") == 4.25


def test_scripted_runs_do_not_warn_about_noise_floors(tmp_path, capsys):
    testbeds.use_dir(tmp_path)
    sc = load_scenario(D2)
    assert testbeds.noise_floor(sc.task, "scripted") == 3.0
    assert capsys.readouterr().err == ""


# ---- scripts --------------------------------------------------------------------------------------------------


def test_setup_host_requires_a_testbed_id_and_writes_the_file():
    text = (SCRIPTS / "setup_host.sh").read_text()
    assert 'TESTBED_ID' in text and "^[a-z0-9]+-[0-9]+$" in text
    assert 'echo "$TESTBED_ID" > "$CONF_DIR/testbed_id"' in text
    assert text.index("TESTBED_ID") < text.index("host_install_packages") if "host_install_packages" in text else text.index("TESTBED_ID") < text.index("apt-get")


def test_make_vms_writes_the_id_into_the_testbed_file_from_the_id_file():
    text = (SCRIPTS / "make_vms.sh").read_text()
    assert 'testbed_id="$(cat "$CONF_DIR/testbed_id")"' in text and "testbed_id: $testbed_id" in text


def test_collect_results_puts_the_id_in_code_version_json():
    text = (SCRIPTS / "collect_results.sh").read_text()
    assert "--arg testbed_id" in text and "testbed_id: $testbed_id" in text


def test_the_qualify_queue_names_files_by_testbed_scenario_and_attempt():
    text = (SCRIPTS / "qualify_queue.sh").read_text()
    assert 'qualify-$testbed-$id-attempt$attempt.json' in text


def test_rerun_and_unscored_lists_name_the_testbed_per_record(tmp_path):
    rows = [
        grade_row("D2", "hyperion", "madhav-1", goal_effect_pct=None),
        grade_row("N1", "hyperion", "najam-1", kind="do_nothing", infra_failure=True),
    ]
    f = write_results(tmp_path / "r.jsonl", rows)
    report = analyze(load_grades([f]), scenarios())
    mine = report["tuners"]["hyperion"]
    assert mine["unscored_runs"] == ["D2"] and mine["rerun_runs"] == ["N1"]
    assert mine["unscored_run_records"] == [{"scenario_id": "D2", "testbed_id": "madhav-1"}]
    assert mine["rerun_run_records"] == [{"scenario_id": "N1", "testbed_id": "najam-1"}]
    text = to_markdown(report)
    assert "D2 on madhav-1" in text and "N1 on najam-1" in text
