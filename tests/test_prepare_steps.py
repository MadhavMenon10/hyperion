import re
from pathlib import Path

import pytest

from hyperion.backend.kvm import TestbedConfig as BedConfig
from hyperion.backend.system import BackendError
from hyperion.bench import BenchPlan, run_bench
from hyperion.catalog import load_catalog
from hyperion.harness import EpisodeConfig
from hyperion.scenario import load_scenario, scripted_backend
from hyperion.testbed import prepare
from hyperion.tuners import DoNothing

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
CATALOG_DIR = ROOT / "scenarios"


def config(experiments=6):
    cfg = EpisodeConfig(baseline_windows=6, block_windows=3, stable_windows=6)
    cfg.limits.max_experiments = experiments
    return cfg


def make(cls, path=D2):
    sc = load_scenario(path)
    backend = scripted_backend(sc)
    return cls(sc.task, backend, load_catalog(), config(), None, None), backend, sc


def _bed(tmp_path, warmup=7):
    return BedConfig(testbed_id="madhav-1", domains={"t1": "t1"}, vcpus={"t1": 2}, metrics_file=tmp_path / "m", repo_dir=tmp_path, warmup_s=warmup)


def _recorder(ran, fail_on=None):
    class Rec:
        def __init__(self, allowed):
            self.allowed = allowed

        def run(self, argv, timeout=30.0):
            assert argv[0] in self.allowed
            ran.append([Path(argv[0]).name, *argv[1:]])
            if fail_on and Path(argv[0]).name == fail_on:
                raise BackendError("metric batch_ops_s missing after 60 s")
            return ""

    return Rec


def test_prepare_starts_the_scenario_workloads_after_the_reset_and_before_the_injector(tmp_path):
    ran, slept = [], []
    g2 = load_scenario(ROOT / "scenarios" / "g2.yaml")
    steps = prepare(_bed(tmp_path), g2, runner_for=_recorder(ran), sleep=slept.append)
    assert ran == [["reset.sh"], ["start_workloads.sh", "stressng"], ["g2.sh"]] and slept == [7]
    assert [Path(s).name for s in steps] == ["reset.sh", "start_workloads.sh", "g2.sh"]


def test_prepare_skips_the_workload_step_when_the_scenario_lists_none(tmp_path):
    ran = []
    prepare(_bed(tmp_path), load_scenario(ROOT / "scenarios" / "d2.yaml"), runner_for=_recorder(ran), sleep=lambda s: None)
    assert ran == [["reset.sh"], ["d2.sh"]]


def test_a_failed_workload_check_is_a_workloads_failure_and_nothing_is_injected(tmp_path):
    from hyperion.testbed import WorkloadsFailed

    ran = []
    with pytest.raises(WorkloadsFailed, match="stressng failed their start check"):
        prepare(_bed(tmp_path), load_scenario(ROOT / "scenarios" / "g2.yaml"), runner_for=_recorder(ran, fail_on="start_workloads.sh"), sleep=lambda s: None)
    assert ran == [["reset.sh"], ["start_workloads.sh", "stressng"]]


def test_within_one_reset_the_clean_layout_and_the_scenario_workloads_come_before_the_fault(tmp_path):
    from hyperion.testbed import begin_reset, inject_in_reset

    ran, slept = [], []
    d10 = load_scenario(ROOT / "scenarios" / "d10.yaml").model_copy(update={"injector": "scripts/injectors/d2.sh"})
    n1 = load_scenario(ROOT / "scenarios" / "n1.yaml")
    begin_reset(_bed(tmp_path), d10, n1, runner_for=_recorder(ran), sleep=slept.append)
    assert ran == [["reset.sh"], ["n1.sh"], ["start_workloads.sh", "fio"]] and slept == [7]
    inject_in_reset(_bed(tmp_path), d10, runner_for=_recorder(ran), sleep=slept.append)
    assert ran[-1] == ["d2.sh"] and slept == [7, 7]
    assert sum(1 for r in ran if r[0] == "reset.sh") == 1


def test_the_reset_steps_never_restart_the_collector():
    text = (ROOT / "src" / "hyperion" / "testbed.py").read_text()
    assert "collector" not in text and "systemctl" not in text


def test_no_injector_starts_a_workload_its_scenario_lists():
    tools = {"fio": "fio ", "stressng": "stress-ng", "iperf3": "iperf3", "kvlarge": "start_loadgen", "kvhigh": "start_loadgen"}
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        sc = load_scenario(path)
        if not sc.workloads or not (ROOT / sc.injector).exists():
            continue
        text = (ROOT / sc.injector).read_text()
        for w in sc.workloads:
            assert tools[w] not in text, f"{sc.task.scenario_id}'s injector starts {w}, which its workloads already start"


def test_scenario_workloads_are_validated_and_reach_the_task_but_not_its_dump():
    import yaml as _yaml

    from hyperion.scenario import Scenario

    raw = _yaml.safe_load((ROOT / "scenarios" / "g2.yaml").read_text())
    sc = Scenario.model_validate(raw)
    assert sc.workloads == ["stressng"] and sc.task.workloads == ["stressng"] and "workloads" not in sc.task.model_dump()
    assert Scenario.model_validate({**raw, "workloads": []}).task.workloads == []
    for bad in (["memcached"], ["fio", "fio"]):
        with pytest.raises(ValueError):
            Scenario.model_validate({**raw, "workloads": bad})
    plain = Scenario.model_validate({k: v for k, v in raw.items() if k != "workloads"})
    assert plain.workloads == []


def test_bench_lists_a_setup_failure_for_rerun_and_carries_on(tmp_path):
    sc = load_scenario(D2)
    calls = []

    def factory(scenario):
        calls.append(1)
        if len(calls) == 1:
            raise BackendError("workloads stressng failed their start check: metric missing")
        return scripted_backend(scenario)

    plan = BenchPlan([sc], ["do_nothing", "random_search"], 1, tmp_path, config(), factory)
    out = run_bench(plan, load_catalog())
    first, second = out["grades"]
    assert first["status"] == "error" and first["goal_effect_pct"] is None
    assert second["status"] == "reported"
    lines = (tmp_path / "results.jsonl").read_text().splitlines()
    assert "setup: workloads stressng failed" in lines[0]


def test_an_episode_result_records_the_scenario_workloads():
    tuner, _, _ = make(DoNothing)
    assert tuner.run()["workloads"] == []
    g2 = load_scenario(CATALOG_DIR / "g2.yaml")
    assert g2.task.workloads == ["stressng"]


def test_every_workload_type_has_a_start_case_in_start_workloads():
    from typing import get_args

    from hyperion.models import Workload

    text = (ROOT / "scripts" / "testbed" / "start_workloads.sh").read_text()
    for w in get_args(Workload):
        assert f"        {w}) " in text, f"start_workloads.sh has no case for {w}"


def test_d6_reaches_memcached_with_a_latency_goal_and_a_large_working_set():
    d6 = load_scenario(ROOT / "scenarios" / "d6.yaml")
    assert d6.workloads == ["kvlarge"] and d6.task.goal.metric == "p99_us" and d6.task.goal.direction == "minimize"
    injector = (ROOT / d6.injector).read_text()
    assert "stress-ng" not in injector and "setmem t1" in injector
    workloads = (ROOT / "scripts" / "testbed" / "workloads.sh").read_text()
    keys = int(workloads.split('KV_LARGE_KEYS:-')[1].split('}')[0])
    size = int(workloads.split('KV_LARGE_VALUE_BYTES:-')[1].split('}')[0])
    balloon = int(injector.split('D6_BALLOON_MIB:-')[1].split('}')[0])
    working_set_mib = keys * size / 2**20
    assert 512 <= working_set_mib <= 800 and balloon < working_set_mib


def test_every_injector_that_restarts_memcached_reloads_the_load_generator_after_it():
    for path in sorted((ROOT / "scripts" / "injectors").rglob("*.sh")):
        text = path.read_text()
        if "restart memcached" not in text:
            continue
        after = text.split("restart memcached", 1)[1]
        assert "systemctl restart hyperion-loadgen" in after, f"{path.name} restarts memcached but not the load generator"
        assert "LOADGEN_OUT" in after, f"{path.name} does not wait for a window after the reload"


def test_every_workload_that_starts_the_load_generator_loads_its_address_first():
    text = (ROOT / "scripts" / "testbed" / "workloads.sh").read_text()
    starters = re.findall(r"^(start_\w+)\(\) \{\n(.*?)^\}", text, re.DOTALL | re.MULTILINE)
    using = [(name, body) for name, body in starters if "start_loadgen" in body]
    assert {name for name, _ in using} >= {"start_kvlarge", "start_kvhigh"}
    for name, body in using:
        assert 'source "$CONF_DIR/workload.env"' in body.split("start_loadgen")[0], f"{name} uses T1_IP before loading workload.env"
