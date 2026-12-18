import json
import subprocess
from pathlib import Path

import pytest

from hyperion.backend.kvm import KvmBackend, NullMetrics
from hyperion.backend.kvm import TestbedConfig as BedConfig
from hyperion.backend.system import BackendError
from hyperion.catalog import load_catalog
from hyperion.collector import (
    Collector,
    LoadgenTail,
    cpu_times,
    host_busy_pct,
    procs_running,
)
from hyperion.models import WindowMetrics
from hyperion.qualify import qualify
from hyperion.scenario import load_scenario, scripted_backend
from hyperion.testbed import INJECTOR, prepare, script_path

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
N1 = ROOT / "examples" / "scenarios" / "n1_healthy.yaml"

STAT_A = "cpu  100 0 50 800 10 0 0 40 0 0\ncpu0 1 1 1 1 1 1 1 1 0 0\nprocs_running 3\n"
STAT_B = "cpu  200 0 100 1500 20 0 0 140 0 0\ncpu0 1 1 1 1 1 1 1 1 0 0\nprocs_running 5\n"


def test_stat_parsing():
    a, b = cpu_times(STAT_A), cpu_times(STAT_B)
    assert procs_running(STAT_B) == 5
    assert host_busy_pct(a, b) == pytest.approx(150 / 960 * 100, rel=1e-3)
    with pytest.raises(BackendError):
        cpu_times("nothing here")


def test_loadgen_tail_reads_complete_lines_only(tmp_path):
    path = tmp_path / "lg.jsonl"
    path.write_text(json.dumps({"p99_us": 1}) + "\n")
    tail = LoadgenTail(path)
    assert tail.latest() is None
    with path.open("a") as fh:
        fh.write(json.dumps({"p99_us": 900, "rps": 20000}) + "\n" + '{"p99_us": 9')
    assert tail.latest()["p99_us"] == 900
    with path.open("a") as fh:
        fh.write("50}\n")
    assert tail.latest()["p99_us"] == 950
    path.write_text(json.dumps({"p99_us": 5}) + "\n")
    assert tail.latest()["p99_us"] == 5


class HostFiles:
    def __init__(self):
        self.tick = 0

    def read(self, path):
        t = self.tick
        if path == "/proc/stat":
            return STAT_A if t == 0 else STAT_B
        if path.endswith(".pid"):
            return {"t1": "11", "t2": "22", "t3": "33"}[path.split("/")[-1][:-4]]
        if path.endswith("/cgroup"):
            pid = path.split("/")[2]
            return f"0::/machine.slice/machine-qemu-{pid}.scope/libvirt/emulator\n"
        if path.endswith("cpu.stat"):
            return f"usage_usec {1_000_000 + t * 5_000_000}\nnr_throttled 0\n"
        if path.endswith("/comm"):
            return "CPU 0/KVM\n" if path.split("/")[-2].endswith("1") else "qemu-system-x86\n"
        if path.endswith("/schedstat"):
            return f"100 {t * 1_000_000_000} 5\n"
        raise FileNotFoundError(path)

    def listdir(self, path):
        return ["101", "102"]


def test_collector_uses_host_side_counters(tmp_path):
    cfg = BedConfig(testbed_id="madhav-1", domains={"t1": "t1", "t2": "t2", "t3": "t3"}, vcpus={"t1": 2, "t2": 1, "t3": 1}, metrics_file=tmp_path / "m.jsonl")
    files = HostFiles()
    be = KvmBackend(cfg, runner=object(), files=files, metrics=NullMetrics(), sleep=lambda s: None)
    lg = tmp_path / "lg.jsonl"
    lg.write_text("")
    tail = LoadgenTail(lg)
    with lg.open("a") as fh:
        fh.write(json.dumps({"p50_us": 100, "p99_us": 900, "p999_us": 2000, "rps": 20000}) + "\n")
    clock = iter([0.0, 0.0, 5.0])

    def sleep(s):
        files.tick = 1

    col = Collector(be, {"t1": tail}, sleep=sleep, clock=lambda: next(clock))
    col.run(cfg.metrics_file, windows=1)
    w = json.loads(cfg.metrics_file.read_text().strip())
    assert w["tenants"]["t1"]["p99_us"] == 900 and w["tenants"]["t1"]["rps"] == 20000
    assert w["tenants"]["t1"]["cpu_pct"] == 50.0 and w["tenants"]["t1"]["steal_pct"] == 10.0
    assert w["tenants"]["t2"]["cpu_pct"] == 100.0 and w["tenants"]["t2"]["throughput"] == 100.0
    assert "throughput" not in w["tenants"]["t1"]
    assert w["host"]["runq"] == 5.0


def test_script_paths_are_confined(tmp_path):
    (tmp_path / "scripts" / "injectors").mkdir(parents=True)
    assert script_path(tmp_path, "scripts/injectors/d2.sh", INJECTOR).endswith("scripts/injectors/d2.sh")
    for bad in ["scripts/injectors/../../etc/x.sh", "/bin/sh", "scripts/injectors/d2.sh; rm -rf /", "scripts/testbed/reset.sh"]:
        with pytest.raises(BackendError):
            script_path(tmp_path, bad, INJECTOR)


def test_prepare_runs_reset_then_injector(tmp_path):
    cfg = BedConfig(testbed_id="madhav-1", domains={"t1": "t1"}, vcpus={"t1": 2}, metrics_file=tmp_path / "m", repo_dir=tmp_path, warmup_s=7)
    scenario = load_scenario(ROOT / "scenarios" / "d2.yaml")
    ran, slept = [], []

    class Rec:
        def __init__(self, allowed):
            self.allowed = allowed

        def run(self, argv, timeout=30.0):
            assert tuple(argv) == self.allowed
            ran.append(argv[0])
            return ""

    steps = prepare(cfg, scenario, runner_for=Rec, sleep=slept.append)
    assert [Path(s).name for s in ran] == ["reset.sh", "d2.sh"] and steps == ran
    assert slept == [7]


NOT_YET_INJECTABLE = {"D8": "needs a network throughput workload", "S1": "Shift, on the cut list", "S2": "Shift, on the cut list"}


def test_every_scenario_has_an_injector_or_a_reason():
    missing = []
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        sc = load_scenario(path)
        exists = (ROOT / sc.injector).exists()
        if not exists and sc.task.scenario_id not in NOT_YET_INJECTABLE:
            missing.append(sc.task.scenario_id)
        if exists:
            assert sc.task.scenario_id not in NOT_YET_INJECTABLE, f"{sc.task.scenario_id} now has an injector; drop it from the list"
    assert missing == []
    assert (ROOT / "scripts" / "testbed" / "reset.sh").exists()


def test_qualify_scripted_d2():
    out = qualify(load_scenario(D2), load_scenario(N1), load_catalog(), scripted_backend, runs=6, windows=6)
    assert out["qualified"] is True
    assert out["loss_pct"] > 100 and out["recovery"] == pytest.approx(1.0, abs=0.05)


def test_qualify_rejects_placeholder_fix():
    d3 = load_scenario(ROOT / "scenarios" / "d3.yaml")
    d3.system = load_scenario(D2).system
    d3.reference_fix = [{"knob": "vcpu_pin", "target": "t2", "value": "non-sibling CPU from the recorded map"}]
    out = qualify(d3, load_scenario(N1), load_catalog(), scripted_backend, runs=6, windows=4)
    assert out["reference_fix_problems"] and out["qualified"] is False


def test_capture_profile_round_trips_through_resolve(task):
    from hyperion.capture import capture_profile
    from hyperion.space import resolve_profile

    backend = scripted_backend(load_scenario(D2))
    values, skipped = capture_profile(backend, load_catalog(), ["t1", "t2", "t3"])
    assert values["halt_poll_ns"] == 200000
    assert values["vcpu_pin"] == {"by_target": {"t1": "1-2", "t2": "2", "t3": "3"}}
    assert values["cgroup_cpu_weight"] == 100
    assert any(s.startswith("memcached_threads") for s in skipped)
    resolved = resolve_profile(values, load_catalog(), task)
    assert resolved[("vcpu_pin", "t2")] == "2"
    assert resolved[("cgroup_cpu_weight", "t3")] == 100


def test_check_backend_reports_each_knob_and_probe():
    from hyperion.checks import check_backend

    backend = scripted_backend(load_scenario(D2))
    before = dict(backend.values)
    report = check_backend(backend, load_catalog(), ["t1", "t2", "t3"], "t1")
    by_name = {(r["knob"], r["target"]): r["status"] for r in report["knobs"]}
    assert by_name[("vcpu_pin", "t2")] == "ok"
    assert by_name[("memcached_threads", "t1")] == "read_ok_not_written"
    assert by_name[("ksm_pages_to_scan", "host")] == "unsupported"
    assert backend.values == before
    probes = {(r["probe"], r["target"]) for r in report["probes"]}
    assert ("process_list", "t1") in probes and ("process_list", "host") not in probes
    assert ("thread_placement", "host") in probes and ("thread_placement", "t1") not in probes
    assert report["summary"]["knob ok"] > 5


def test_record_then_replay_an_episode(tmp_path):
    from hyperion.backend.replay import RecordingBackend, ReplayBackend
    from hyperion.episode import Episode
    from hyperion.harness import EpisodeConfig
    from hyperion.llm import ScriptedLlm

    scripts = ROOT / "examples" / "scripts"
    sc = load_scenario(D2)
    cfg = EpisodeConfig(baseline_windows=6, stable_windows=6)
    rec = RecordingBackend(scripted_backend(sc), tmp_path / "backend.jsonl")
    first = Episode(sc.task, rec, load_catalog(), ScriptedLlm.from_jsonl(scripts / "d2_engineer.jsonl"), ScriptedLlm.from_jsonl(scripts / "d2_reviewer.jsonl"), cfg, tmp_path / "a").run()
    assert first["status"] == "reported"
    replay = ReplayBackend(tmp_path / "backend.jsonl", scenario_id="D2")
    assert len(replay.windows) > 20 and ("thread_placement", "host") in replay.probes
    second = Episode(sc.task, replay, load_catalog(), ScriptedLlm.from_jsonl(scripts / "d2_engineer.jsonl"), ScriptedLlm.from_jsonl(scripts / "d2_reviewer.jsonl"), cfg, tmp_path / "b").run()
    assert second["status"] == "reported"
    assert second["report"]["cause_class"] == "cpu"
    assert replay.values[("vcpu_pin", "t2")] == "2"


def test_replay_needs_windows(tmp_path):
    from hyperion.backend.replay import ReplayBackend

    path = tmp_path / "empty.jsonl"
    path.write_text('{"op": "read", "knob": "halt_poll_ns", "target": "host", "value": 1}\n')
    with pytest.raises(BackendError):
        ReplayBackend(path)


def test_noise_study_reports_goal_floor():
    from hyperion.noise import noise_study

    out = noise_study(load_scenario(N1), scripted_backend, runs=3, windows=4)
    assert out["goal_metric"] == "t1.p99_us"
    assert out["goal_noise"]["suggested_noise_floor_pct"] >= 1.0
    assert "t2.throughput" in out["metrics"]
    with pytest.raises(ValueError):
        noise_study(load_scenario(N1), scripted_backend, runs=1)


def test_decoys_are_inside_catalog_ranges_and_differ_from_stock(catalog):
    from hyperion.space import load_profile

    decoys = {"ksm_pages_to_scan": 150, "ksm_sleep_millisecs": 30, "host_swappiness": 50, "vm_dirty_expire_centisecs": 2500, "net_netdev_max_backlog": 2000, "guest_swappiness": 50, "sched_migration_cost_ns": 400000}
    stock = load_profile("stock", "madhav-1")["values"]
    script = (ROOT / "scripts" / "testbed" / "decoys.sh").read_text()
    for knob, value in decoys.items():
        spec = catalog.get(knob)
        assert spec.minimum <= value <= spec.maximum
        assert stock[knob] != value
        assert str(value) in script


def test_snapshot_evidence_replays(tmp_path):
    from hyperion.backend.replay import ReplayBackend
    from hyperion.snapshot import snapshot_evidence

    sc = load_scenario(D2)
    out = tmp_path / "snap.jsonl"
    summary = snapshot_evidence(scripted_backend(sc), load_catalog(), sc, out, windows=5)
    assert summary["windows"] == 5 and summary["probes"] == 40 and summary["probe_errors"] == 0
    assert summary["skip_windows"] == 20 and summary["first_measured_window"] == 21
    replay = ReplayBackend(out)
    assert len(replay.windows) == 25
    assert ("process_list", "t1") in replay.probes and ("thread_placement", "host") in replay.probes
    assert replay.values[("vcpu_pin", "t2")] == "2"
    assert "run_probe" not in out.read_text()


def test_results_push_never_targets_main():
    text = (ROOT / "scripts" / "push_results.sh").read_text()
    assert 'git push -q origin "results/$name"' in text
    assert "origin main" not in text.replace("git fetch -q origin main", "").replace("origin/main", "")
    assert "PRIVATE KEY" in (ROOT / "scripts" / "testbed" / "collect_results.sh").read_text()


def test_memory_ceiling_blocks_oversized_balloon(catalog, task):
    from hyperion.gate import check_changes_safety
    from hyperion.models import Change
    from hyperion.space import candidates
    from hyperion.state import EpisodeState

    task.tenants["t2"].max_memory_mib = 2048
    state = EpisodeState(task)
    reasons, _ = check_changes_safety([Change(knob="vm_memory_mib", target="t2", value=3072)], catalog, state, {}, enforce_step=False)
    assert any("maximum of 2048" in r for r in reasons)
    assert max(candidates(catalog.get("vm_memory_mib"), "t2", 2048, task)) == 2048


def test_scenarios_carry_memory_ceilings_and_new_layout_fixes():
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        sc = load_scenario(path)
        assert {t: s.max_memory_mib for t, s in sc.task.tenants.items()} == {"t1": 4096, "t2": 2048, "t3": 2048}
    assert load_scenario(ROOT / "scenarios" / "d2.yaml").reference_fix == [{"knob": "vcpu_pin", "target": "t2", "value": "2"}]
    assert load_scenario(ROOT / "scenarios" / "tr1.yaml").reference_fix == [
        {"knob": "vcpu_pin", "target": "t2", "value": "2"},
        {"knob": "emulator_pin", "target": "t2", "value": "2"},
    ]


class RestartFake:
    def __init__(self, threads=4, broken=False):
        self.conf = threads
        self.running = threads
        self.broken = broken
        self.restarts = 0

    def read_knob(self, spec, target):
        return self.conf

    def write_knob(self, spec, target, value):
        self.conf = value

    def restart(self, target, kind):
        self.restarts += 1
        if not self.broken:
            self.running = self.conf

    def run_probe(self, probe, target):
        return {"memcached": {"threads": str(self.running)}}


def test_restart_test_changes_verifies_and_restores():
    from hyperion.catalog import load_catalog
    from hyperion.checks import restart_test

    fake = RestartFake()
    row = restart_test(fake, load_catalog(), "t1", "memcached_threads", 2, sleep=lambda s: None)
    assert row["status"] == "ok"
    assert row["changed"]["service_threads"] == 2 and row["restored"]["service_threads"] == 4
    assert fake.conf == 4 and fake.restarts == 2


def test_restart_test_catches_a_service_that_ignores_the_new_value():
    from hyperion.catalog import load_catalog
    from hyperion.checks import restart_test

    row = restart_test(RestartFake(broken=True), load_catalog(), "t1", "memcached_threads", 2, sleep=lambda s: None)
    assert row["status"] == "failed" and "runs 4 threads, expected 2" in row["detail"]


def test_restart_test_keeps_the_probe_error_and_says_to_reset():
    from hyperion.catalog import load_catalog
    from hyperion.checks import restart_test

    class Silent(RestartFake):
        def run_probe(self, probe, target):
            raise RuntimeError("guest agent timed out")

    row = restart_test(Silent(), load_catalog(), "t1", "memcached_threads", 2, tries=2, sleep=lambda s: None)
    assert row["status"] == "failed"
    assert "guest agent timed out" in row["detail"] and "run scripts/testbed/reset.sh" in row["detail"]


def test_restart_test_refuses_live_knobs_and_out_of_range_values():
    from hyperion.catalog import load_catalog
    from hyperion.checks import restart_test

    assert restart_test(RestartFake(), load_catalog(), "t1", "net_busy_poll", 50)["status"] == "error"
    assert restart_test(RestartFake(), load_catalog(), "t1", "memcached_threads", 99)["status"] == "error"


def test_results_leave_the_host_without_git_credentials():
    text = (ROOT / "scripts" / "testbed" / "collect_results.sh").read_text()
    for word in ("git push", "git commit", "git fetch", "git clone", "ssh", "GIT_SSH"):
        assert word not in text
    assert "tar -C" in text
    push = (ROOT / "scripts" / "push_results.sh").read_text()
    assert "sha256" in push and "gitleaks dir" in push and "outside" in push


def _push_env(tmp_path, gitleaks_exit):
    import os

    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "gitleaks").write_text(f"#!/bin/sh\nexit {gitleaks_exit}\n")
    (stub / "gitleaks").chmod(0o755)
    env = dict(os.environ)
    env.update({
        "PATH": f"{stub}:{env['PATH']}",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
    })
    return env


def _push_setup(tmp_path):
    import hashlib
    import subprocess
    import tarfile

    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    env = _push_env(tmp_path, 0)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, env=env)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True, env=env, capture_output=True)
    (work / "docs").mkdir()
    (work / "docs" / "a.txt").write_text("x\n")
    subprocess.run(["git", "-C", str(work), "checkout", "-q", "-b", "main"], env=env, capture_output=True)
    subprocess.run(["git", "-C", str(work), "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", str(work), "commit", "-q", "-m", "init"], check=True, env=env)
    subprocess.run(["git", "-C", str(work), "push", "-q", "origin", "main"], check=True, env=env, capture_output=True)
    src = tmp_path / "pack" / "session9-test"
    (src / "raw").mkdir(parents=True)
    (src / "raw" / "x.txt").write_text("rate 2500\n")
    (src / "code-version.json").write_text('{"commit": "abcdef0123456789", "dirty": false}\n')
    tarball = tmp_path / "hyperion-results-session9-test.tar.gz"
    with tarfile.open(tarball, "w:gz") as tf:
        tf.add(src, arcname="session9-test")
    return origin, work, tarball, hashlib.sha256(tarball.read_bytes()).hexdigest()


def _git(work, *args):
    import subprocess

    return subprocess.run(["git", "-C", str(work), *args], capture_output=True, text=True).stdout.strip()


def test_push_results_pushes_only_the_results_branch(tmp_path):
    import subprocess

    origin, work, tarball, sha = _push_setup(tmp_path)
    rel = "../../" + tarball.name
    r = subprocess.run(["bash", str(ROOT / "scripts" / "push_results.sh"), rel, sha], cwd=work / "docs", env=_push_env(tmp_path, 0), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "results/session9-test" in _git(origin, "branch")
    assert _git(origin, "log", "-1", "--format=%s", "main") == "init"
    assert "(code abcdef0)" in _git(origin, "log", "-1", "--format=%s", "results/session9-test")
    assert _git(work, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert _git(work, "status", "--porcelain") == ""


def test_push_results_cleans_up_after_a_failed_scan(tmp_path):
    import subprocess

    origin, work, tarball, sha = _push_setup(tmp_path)
    script = str(ROOT / "scripts" / "push_results.sh")
    r = subprocess.run(["bash", script, str(tarball), sha], cwd=work, env=_push_env(tmp_path, 1), capture_output=True, text=True)
    assert r.returncode != 0 and "nothing left behind" in r.stderr
    assert _git(work, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert _git(work, "status", "--porcelain") == ""
    assert "results/" not in _git(work, "branch") and "results/" not in _git(origin, "branch")
    again = subprocess.run(["bash", script, str(tarball), sha], cwd=work, env=_push_env(tmp_path, 0), capture_output=True, text=True)
    assert again.returncode == 0, again.stderr


def test_push_results_refuses_a_wrong_checksum(tmp_path):
    import subprocess

    origin, work, tarball, _ = _push_setup(tmp_path)
    r = subprocess.run(["bash", str(ROOT / "scripts" / "push_results.sh"), str(tarball), "0" * 64], cwd=work, env=_push_env(tmp_path, 0), capture_output=True, text=True)
    assert r.returncode != 0 and "does not match" in r.stderr
    assert "results/" not in _git(origin, "branch")


def test_results_record_the_code_that_produced_them():
    text = (ROOT / "scripts" / "testbed" / "collect_results.sh").read_text()
    assert 'rev-parse HEAD' in text and "code-version.json" in text and "dirty" in text


def test_collector_carries_the_loadgen_histogram_into_the_metrics_file(tmp_path):
    from hyperion import latency_hist as lh

    cfg = BedConfig(testbed_id="madhav-1", domains={"t1": "t1", "t2": "t2", "t3": "t3"}, vcpus={"t1": 2, "t2": 1, "t3": 1}, metrics_file=tmp_path / "m.jsonl")
    files = HostFiles()
    be = KvmBackend(cfg, runner=object(), files=files, metrics=NullMetrics(), sleep=lambda s: None)
    lg = tmp_path / "lg.jsonl"
    lg.write_text("")
    tail = LoadgenTail(lg)
    hist = lh.from_values([500.0, 600.0, 700.0, 9000.0])
    line = {"p50_us": 600, "p99_us": 9000, "p999_us": 9000, "rps": 2500, "hist": json.loads(hist.model_dump_json())}
    with lg.open("a") as fh:
        fh.write(json.dumps(line) + "\n")
    clock = iter([0.0, 0.0, 5.0])
    col = Collector(be, {"t1": tail}, sleep=lambda s: setattr(files, "tick", 1), clock=lambda: next(clock))
    col.run(cfg.metrics_file, windows=1)
    raw = json.loads(cfg.metrics_file.read_text().strip())
    assert raw["tenants"]["t1"]["p99_us"] == 9000 and "latency_hist" in raw
    assert "latency_hist" not in raw["tenants"]["t1"]
    back = WindowMetrics.model_validate(raw)
    assert back.latency_hist.counts == hist.counts


def test_calibration_recording_skips_the_start_and_brackets_the_idle_stretch(tmp_path, catalog):
    import json

    from hyperion.backend.replay import ReplayBackend
    from hyperion.record_calibration import record_calibration

    sc = load_scenario(D2)
    backend = scripted_backend(sc)
    before = dict(backend.values)
    out = tmp_path / "calib-d2.jsonl"
    summary = record_calibration(backend, catalog, sc, out, idle_windows=10, aa_pieces=4, block_windows=2, skip_windows=5, baseline_windows=3)
    assert backend.values == before
    assert summary["skipped_windows"] == {"count": 5, "first": 1, "last": 5}
    assert summary["baseline_windows"] == {"count": 3, "first": 6, "last": 8}
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    windows = [r["data"]["window"] for r in rows if r["op"] == "window"]
    assert min(windows) == 6 and len(windows) == 3 + 10 + 4 * 8
    first_piece = summary["aa_pieces"][0]["windows"]["old"]
    assert min(first_piece) == summary["baseline_windows"]["last"] + 1
    writes = [r for r in rows if r["op"] == "write"]
    reads = {(r["knob"], r["target"]): r["value"] for r in rows if r["op"] == "read"}
    assert len(writes) == 8 and all(w["value"] == reads[(w["knob"], w["target"])] for w in writes)
    early = [p for p in summary["aa_pieces"] if p["when"] == "early"]
    late = [p for p in summary["aa_pieces"] if p["when"] == "late"]
    assert len(early) == 2 and len(late) == 2
    assert max(early[-1]["windows"]["old"]) < summary["idle_windows"]["first"] < summary["idle_windows"]["last"] < min(late[0]["windows"]["old"])
    for piece in summary["aa_pieces"]:
        assert len(piece["windows"]["old"]) == 4 and len(piece["windows"]["new"]) == 4
        assert piece["current_verdict"]["outcome"] in ("improved", "no_change", "worse")
    assert len(ReplayBackend(out).windows) == 45


def test_calibration_recording_refuses_negative_sizes_and_has_the_agreed_defaults(tmp_path, catalog):
    from hyperion.cli import _parser
    from hyperion.record_calibration import record_calibration

    sc = load_scenario(D2)
    with pytest.raises(ValueError):
        record_calibration(scripted_backend(sc), catalog, sc, tmp_path / "x.jsonl", skip_windows=-1)
    args = _parser().parse_args(["record-calibration", "--scenario", "a.yaml", "--out", "b.jsonl"])
    assert (args.skip_windows, args.baseline_windows, args.idle_windows, args.aa_pieces) == (20, 12, 500, 6)


def test_results_bring_back_calibration_files_and_the_metrics_file():
    text = (ROOT / "scripts" / "testbed" / "collect_results.sh").read_text()
    assert '"$STATE_DIR"/calibration/*.jsonl' in text and '"$STATE_DIR/metrics.jsonl"' in text


def test_results_bring_back_the_bench_grades_summary_and_transcripts():
    text = (ROOT / "scripts" / "testbed" / "collect_results.sh").read_text()
    assert '"$STATE_DIR"/runs/results.jsonl' in text and '"$STATE_DIR"/runs/summary.json' in text
    assert '"$run"*_transcript.jsonl' in text
    assert text.index('tar -C') < text.index('mv "$STATE_DIR/runs" "$STATE_DIR/runs-packed-$name-')


def test_reset_sets_guest_clocks_and_logs_how_far_behind_they_were():
    reset = (ROOT / "scripts" / "testbed" / "reset.sh").read_text()
    common = (ROOT / "scripts" / "testbed" / "common.sh").read_text()
    assert 'sync_guest_clock "$vm"' in reset
    assert reset.index("wait_for_guest") < reset.index("sync_guest_clock")
    assert 'virsh domtime "$vm" --now' in common and "clock-offsets.txt" in common
    line = next(x for x in common.splitlines() if 'guest="$(virsh domtime' in x)
    assert line.rstrip().endswith('|| true)"')


def test_d1_cap_binds_without_overloading_t1_at_the_standard_load():
    text = (ROOT / "scripts" / "injectors" / "d1.sh").read_text()
    quota = int(text.split('D1_QUOTA_US:-')[1].split("}")[0])
    period = int(text.split('echo "$quota_us ')[1].split('"')[0])
    assert 0.23 < quota / period <= 0.24


def test_overhead_disk_rows_force_writes_to_disk_on_both_sides():
    text = (ROOT / "scripts" / "testbed" / "measure_overhead.sh").read_text()
    args = text.split("fio_args=(")[1].split(")")[0]
    assert "--fsync=1" in args and "--direct=1" in args and "page cache" not in text


def test_reset_stops_guest_timers_before_setting_the_clock_and_logs_state():
    reset = (ROOT / "scripts" / "testbed" / "reset.sh").read_text()
    common = (ROOT / "scripts" / "testbed" / "common.sh").read_text()
    assert reset.index("wait_for_guest") < reset.index("quiet_guest_timers") < reset.index("sync_guest_clock")
    assert reset.index("sync_guest_clock") < reset.index("log_guest_jobs \"$vm\" after_clock_sync")
    assert reset.index("after_clock_sync") < reset.index("log_guest_jobs \"$vm\" before_load") < reset.index("start_loadgen")
    assert "guest_quiet.sh" in common and "guest-timers.txt" in common
    assert "systemctl list-jobs" in common and "guest-jobs.txt" in common
    assert "--unit=hyperion-statelog" in reset and "hyperion-statelog" in reset.split("snapshot-revert")[0]


def test_state_log_records_testbed_steal_and_t1_thread_placement():
    text = (ROOT / "scripts" / "testbed" / "state_log.sh").read_text()
    assert "/proc/stat" in text and "l1_steal_pct=" in text and "vcpu=" in text and "vhost=" in text
    assert "state-log.txt" in text


def test_state_log_steal_arithmetic():
    import subprocess

    prog = (ROOT / "scripts" / "testbed" / "state_log.sh").read_text()
    awk = prog.split('steal="$(awk -v a="$prev" -v b="$now" \'')[1].split("\')\"")[0]
    out = subprocess.run(["awk", "-v", "a=100 10000", "-v", "b=150 11000", awk], capture_output=True, text=True).stdout
    assert out == "5.00"


def _state_log_awk(start, end):
    prog = (ROOT / "scripts" / "testbed" / "state_log.sh").read_text()
    return start + prog.split("awk '" + start, 1)[1].split(end, 1)[0]


def test_state_log_records_t1_huge_pages_and_free_2m_blocks_every_minute():
    text = (ROOT / "scripts" / "testbed" / "state_log.sh").read_text()
    assert "smaps_rollup" in text and "/proc/buddyinfo" in text
    assert "(( n % 12 == 0 ))" in text and "$(t1_memory)" in text


def test_state_log_t1_memory_parses_smaps_rollup(tmp_path):
    import subprocess

    rollup = tmp_path / "smaps_rollup"
    rollup.write_text("55d0-7ffe ---p 00000000 00:00 0 [rollup]\nRss:             4300000 kB\nAnonymous:       4200000 kB\nAnonHugePages:   2097152 kB\n")
    awk = _state_log_awk("/^Rss:/", "' \"/proc/")
    out = subprocess.run(["awk", awk, str(rollup)], capture_output=True, text=True, check=True).stdout
    assert out == "t1_rss_kb=4300000 t1_huge_kb=2097152"


def test_state_log_counts_free_2m_blocks_outside_dma(tmp_path):
    import subprocess

    buddy = tmp_path / "buddyinfo"
    buddy.write_text(
        "Node 0, zone      DMA      1      1      1      0      2      1      1      0      1      1      3\n"
        "Node 0, zone    DMA32    100     80     60     40     20     10      5      4      3      7      2\n"
        "Node 0, zone   Normal    900    500    300    200    100     50     20     10      5     11      6\n"
    )
    awk = _state_log_awk('$3 == "zone"', "' /proc/buddyinfo")
    out = subprocess.run(["awk", awk, str(buddy)], capture_output=True, text=True, check=True).stdout
    assert out == " host_free_2m_blocks=34\n"


GUEST_TOOLS = ("bash", "sh", "cat", "grep", "sed", "mv", "awk", "tr", "timeout", "date", "mkdir")


def _only_tools(tmp_path):
    import shutil

    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    for name in GUEST_TOOLS:
        found = shutil.which(name)
        assert found, f"{name} is needed to run the testbed scripts in tests"
        link = tools / name
        if not link.exists():
            link.symlink_to(found)
    return tools


def _guest_quiet(tmp_path, active_timers, active_units, snap=True, snap_ok=True, stop_fails=()):
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    state = tmp_path / "active"
    state.write_text("\n".join(active_timers + active_units) + "\n")
    triggers = {t: t.replace(".timer", ".service") for t in active_timers}
    (bin_dir / "sudo").write_text('#!/bin/sh\necho "sudo $*" >> "$CALLS"\nexec "$@"\n')
    (bin_dir / "systemctl").write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '  list-units) grep "\\.timer$" "$STATE" | sed "s/$/ loaded active waiting x/" ;;\n'
        '  show) case "$5" in ' + " ".join(f"{t}) echo {u} ;;" for t, u in triggers.items()) + " *) echo ;; esac ;;\n"
        '  is-active) grep -qx "$3" "$STATE" ;;\n'
        '  stop) case "$2" in ' + " ".join(f"{u}) exit 1 ;;" for u in stop_fails) + ' *) grep -vx "$2" "$STATE" > "$STATE.new"; mv "$STATE.new" "$STATE" ;; esac ;;\n'
        "esac\n"
    )
    if snap:
        (bin_dir / "snap").write_text("#!/bin/sh\n" + ("exit 0\n" if snap_ok else "exit 1\n"))
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{_only_tools(tmp_path)}", "CALLS": str(calls), "STATE": str(state)}
    out = subprocess.run(["bash", str(ROOT / "scripts" / "testbed" / "guest_quiet.sh")], env=env, capture_output=True, text=True, check=True)
    return out.stdout.strip(), calls.read_text() if calls.exists() else ""


def test_guest_quiet_stops_every_active_timer_and_the_service_it_started(tmp_path):
    timers = ["apt-daily-upgrade.timer", "fwupd-refresh.timer", "snapd.snap-repair.timer", "systemd-tmpfiles-clean.timer"]
    out, calls = _guest_quiet(tmp_path, timers, ["apt-daily-upgrade.service", "unattended-upgrades.service"])
    for t in timers:
        assert f"sudo systemctl stop {t}" in calls
    assert "sudo systemctl stop apt-daily-upgrade.service" in calls
    assert "sudo systemctl stop unattended-upgrades.service" in calls
    assert "sudo snap refresh --hold" in calls
    assert "snap-refresh-held" in out and out.endswith("| failed: none | timers_still_active: none")


def test_guest_quiet_reports_none_and_a_failed_snap_hold(tmp_path):
    out, _ = _guest_quiet(tmp_path, [], [], snap_ok=False)
    assert out == "stopped: none | failed: snap-refresh-hold | timers_still_active: none"


def test_guest_quiet_without_snap(tmp_path):
    out, calls = _guest_quiet(tmp_path, ["man-db.timer"], [], snap=False)
    assert out == "stopped: man-db.timer | failed: none | timers_still_active: none"
    assert "snap" not in calls


def test_guest_quiet_reports_a_timer_it_could_not_stop(tmp_path):
    out, _ = _guest_quiet(tmp_path, ["fwupd-refresh.timer", "man-db.timer"], [], snap=False, stop_fails=("fwupd-refresh.timer",))
    assert out == "stopped: man-db.timer | failed: fwupd-refresh.timer | timers_still_active: fwupd-refresh.timer"


def _run_common(tmp_path, body, gssh):
    import subprocess

    script = tmp_path / "run.sh"
    script.write_text(
        f'source "{ROOT / "scripts" / "testbed" / "common.sh"}"\n'
        f'STATE_DIR="{tmp_path / "state"}"\nREPO_DIR="{ROOT}"\n'
        f"gssh() {{ {gssh}; }}\n{body}\n"
    )
    subprocess.run(["bash", str(script)], env={"PATH": str(_only_tools(tmp_path))}, check=True, capture_output=True, text=True)
    return tmp_path / "state" / "raw"


def test_log_guest_jobs_writes_the_queue_or_none(tmp_path):
    raw = _run_common(
        tmp_path,
        "log_guest_jobs t1 after_clock_sync\nQUEUE=''\nlog_guest_jobs t2 before_load",
        'if [ "$1" = t1 ]; then echo "12 apt-daily-upgrade.service start running;"; else printf "%s" "${QUEUE-}"; fi',
    )
    lines = (raw / "guest-jobs.txt").read_text().splitlines()
    assert lines[0].endswith("t1 after_clock_sync jobs: 12 apt-daily-upgrade.service start running;")
    assert lines[1].endswith("t2 before_load jobs: none")


def test_log_guest_jobs_records_an_unreachable_guest(tmp_path):
    raw = _run_common(tmp_path, "log_guest_jobs t3 after_clock_sync", "return 255")
    assert (raw / "guest-jobs.txt").read_text().strip().endswith("t3 after_clock_sync jobs: unknown")


def test_quiet_guest_timers_pipes_the_script_and_logs_its_line(tmp_path):
    raw = _run_common(tmp_path, "quiet_guest_timers t1", 'grep -q "snap refresh --hold" && echo "stopped: man-db.timer | failed: none | timers_still_active: none"')
    assert (raw / "guest-timers.txt").read_text().strip().endswith("t1 stopped: man-db.timer | failed: none | timers_still_active: none")


def _queue(tmp_path, *args, outcomes):
    import subprocess

    repo, state = tmp_path / "repo", tmp_path / "state"
    (repo / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    (repo / "scenarios").mkdir(exist_ok=True)
    for sid in ("d1", "d2", "d9", "d12"):
        (repo / "scenarios" / f"{sid}.yaml").write_text("x\n")
    cases = "\n".join(f"  {sid}) {body};;" for sid, body in outcomes.items())
    stub = repo / ".venv" / "bin" / "hyperion"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'echo "$@" >> "$CALLS"\n'
        's=""; prev=""; for a in "$@"; do [ "$prev" = --scenario ] && s="$a"; prev="$a"; done\n'
        'id=$(basename "$s" .yaml)\n'
        f'case "$id" in\n{cases}\nesac\n'
    )
    stub.chmod(0o755)
    (tmp_path / "testbed.yaml").write_text("testbed_id: madhav-1\ndomains: {}\n")
    env = {
        **__import__("os").environ,
        "STATE_DIR_OVERRIDE": str(state),
        "REPO_DIR_OVERRIDE": str(repo),
        "CALLS": str(tmp_path / "calls"),
        "TESTBED_YAML_OVERRIDE": str(tmp_path / "testbed.yaml"),
    }
    r = subprocess.run(["bash", str(ROOT / "scripts" / "testbed" / "qualify_queue.sh"), *args], env=env, capture_output=True, text=True, check=False)
    progress = (state / "raw" / "qualify-progress.txt").read_text() if (state / "raw" / "qualify-progress.txt").exists() else ""
    calls = (tmp_path / "calls").read_text() if (tmp_path / "calls").exists() else ""
    return r, state, progress, calls


QUALIFIED = """echo '{"scenario_id":"X","qualified":true,"loss_pct":150,"noise_log_sd_pct":8,"recovery":0.9,"signal_ok":true,"fix_ok":true}'"""
FAILED = """echo '{"scenario_id":"X","qualified":false,"loss_pct":12,"noise_log_sd_pct":21,"recovery":0.4,"signal_ok":false,"fix_ok":false}'; exit 1"""
CRASHED = "echo 'reset.sh timed out' >&2; exit 1"


def test_qualify_queue_runs_each_scenario_and_records_results_failures_and_crashes(tmp_path):
    r, state, progress, calls = _queue(tmp_path, "8", "1", "d2", "d1", "d9", outcomes={"d2": QUALIFIED, "d1": FAILED, "d9": CRASHED})
    assert r.returncode == 0
    assert (state / "qualify-madhav-1-D2-attempt1.json").exists() and (state / "qualify-madhav-1-D1-attempt1.json").exists()
    assert not (state / "qualify-madhav-1-D9-attempt1.json").exists() and (state / "raw" / "qualify-madhav-1-D9-attempt1-partial.txt").exists()
    assert "reset.sh timed out" in (state / "raw" / "qualify-madhav-1-D9-attempt1-stderr.txt").read_text()
    assert '"qualified":true' in progress and '"qualified":false' in progress and "D9 rc=1" in progress and "no result" in progress
    assert progress.strip().endswith("queue done")
    assert "--skip-windows 8" in calls and "--attempt 1" in calls and "--clean scenarios/n1.yaml" in calls and "--scenario scenarios/d1.yaml" in calls


def test_qualify_queue_never_reruns_an_attempt(tmp_path):
    _queue(tmp_path, "20", "1", "d2", "d9", outcomes={"d2": QUALIFIED, "d9": CRASHED})
    (tmp_path / "calls").unlink()
    _, _, progress, calls = _queue(tmp_path, "20", "1", "d2", "d9", outcomes={"d2": QUALIFIED, "d9": QUALIFIED})
    assert calls == ""
    assert "D2 already done, not re-run" in progress and "D9 attempted before without a result, not re-run" in progress


def test_qualify_queue_skips_a_missing_scenario_and_refuses_bad_arguments(tmp_path):
    _, _, progress, calls = _queue(tmp_path, "20", "1", "d8", outcomes={})
    assert "D8 has no scenario file, skipped" in progress and calls == ""
    for args in (("20", "1"), ("x", "1", "d2"), ("20", "0", "d2")):
        r, _, _, _ = _queue(tmp_path, *args, outcomes={})
        assert r.returncode == 2 and "usage" in r.stderr


def test_qualify_queue_counts_an_interrupted_run_as_its_attempt(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "qualify-madhav-1-D2-attempt1.json.tmp").write_text('{"scenario_id": "D2", "runs": [')
    _, _, progress, calls = _queue(tmp_path, "20", "1", "d2", "d1", outcomes={"d2": QUALIFIED, "d1": QUALIFIED})
    assert "--scenario scenarios/d2.yaml" not in calls and "--scenario scenarios/d1.yaml" in calls
    assert not (state / "qualify-madhav-1-D2-attempt1.json.tmp").exists() and not (state / "qualify-madhav-1-D2-attempt1.json").exists()
    assert (state / "raw" / "qualify-madhav-1-D2-attempt1-partial.txt").read_text().startswith('{"scenario_id": "D2"')
    assert "D2 was interrupted in an earlier run" in progress


def test_d10_sets_the_byte_dirty_limits_that_its_ratio_fix_replaces():
    import re

    text = (ROOT / "scripts" / "injectors" / "d10.sh").read_text()
    injected = dict(re.findall(r"(vm\.dirty_[a-z_]+)=(\d+)", text))
    assert injected == {"vm.dirty_bytes": "8388608", "vm.dirty_background_bytes": "4194304"}
    sc = load_scenario(ROOT / "scenarios" / "d10.yaml")
    fixed = {f["knob"]: f["value"] for f in sc.reference_fix}
    assert fixed == {"vm_dirty_ratio": 10, "vm_dirty_background_ratio": 5}
    assert all(f["target"] == "t1" for f in sc.reference_fix) and "gssh t1" in text
    assert "reset.sh" not in text and "sleep" not in text and "fio " not in text


def test_d10_fix_passes_the_gate_from_the_zero_ratios_the_fault_leaves():
    from hyperion.gate import check_step

    catalog = load_catalog()
    sc = load_scenario(ROOT / "scenarios" / "d10.yaml")
    for f in sc.reference_fix:
        assert check_step(catalog.get(f["knob"]), 0, f["value"]) == []


def _collect_one(tmp_path, line):
    cfg = BedConfig(testbed_id="madhav-1", domains={"t1": "t1", "t2": "t2", "t3": "t3"}, vcpus={"t1": 2, "t2": 1, "t3": 1}, metrics_file=tmp_path / "m.jsonl")
    files = HostFiles()
    be = KvmBackend(cfg, runner=object(), files=files, metrics=NullMetrics(), sleep=lambda s: None)
    lg = tmp_path / "lg.jsonl"
    lg.write_text("")
    tail = LoadgenTail(lg)
    with lg.open("a") as fh:
        fh.write(json.dumps(line) + "\n")
    clock = iter([0.0, 0.0, 5.0])
    col = Collector(be, {"t1": tail}, sleep=lambda s: setattr(files, "tick", 1), clock=lambda: next(clock))
    col.run(cfg.metrics_file, windows=1)
    return WindowMetrics.model_validate(json.loads(cfg.metrics_file.read_text().strip()))


def test_collector_carries_the_loadgen_miss_count(tmp_path):
    w = _collect_one(tmp_path, {"p50_us": 300, "p99_us": 800, "rps": 2500, "misses": 12500})
    assert w.tenants["t1"].misses == 12500 and w.tenants["t1"].p99_us == 800


def test_collector_rejects_a_bad_miss_count(tmp_path):
    w = _collect_one(tmp_path, {"p50_us": 300, "p99_us": 800, "rps": 2500, "misses": -1})
    assert w.tenants["t1"].misses is None and w.tenants["t1"].p99_us is None


def test_collect_results_packs_episodes_inside_bench_folders(tmp_path):
    text = (ROOT / "scripts" / "testbed" / "collect_results.sh").read_text()
    start = text.index("# bench --out puts each bench in its own folder")
    snippet = text[start:text.index("\ndone\n", start) + len("\ndone\n")]
    runs = tmp_path / "runs" / "bench-1"
    for ep in ("D2-hyperion-r0", "D2-do_nothing-r0"):
        (runs / ep).mkdir(parents=True)
        (runs / ep / "result.json").write_text("{}")
        (runs / ep / "audit.jsonl").write_text("x")
    (runs / "D2-hyperion-r0" / "engineer_transcript.jsonl").write_text("t")
    (runs / "results.jsonl").write_text("{}")
    (runs / "summary.json").write_text("{}")
    dest = tmp_path / "dest"
    (dest / "episodes").mkdir(parents=True)
    subprocess.run(["bash", "-c", "set -euo pipefail\n" + snippet],
                   env={"PATH": "/usr/bin:/bin", "STATE_DIR": str(tmp_path), "dest": str(dest)}, check=True)
    got = sorted(str(p.relative_to(dest / "episodes")) for p in (dest / "episodes").rglob("*") if p.is_file())
    assert got == ["bench-1/D2-do_nothing-r0/audit.jsonl", "bench-1/D2-do_nothing-r0/result.json",
                   "bench-1/D2-hyperion-r0/audit.jsonl", "bench-1/D2-hyperion-r0/engineer_transcript.jsonl",
                   "bench-1/D2-hyperion-r0/result.json", "bench-1/results.jsonl", "bench-1/summary.json"]
