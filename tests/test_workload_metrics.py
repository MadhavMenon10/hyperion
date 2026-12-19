import json
import time
from pathlib import Path

from hyperion.analysis import goal_type
from hyperion.backend.kvm import KvmBackend, NullMetrics
from hyperion.backend.kvm import TestbedConfig as BedConfig
from hyperion.catalog import load_catalog
from hyperion.collector import MAX_LINE_CHARS, Collector, GuestTail, LoadgenTail
from hyperion.guard import watches_for
from hyperion.harness import SUMMARY_METRICS, EpisodeConfig, Harness
from hyperion.models import (
    TENANT_METRICS,
    HostMetrics,
    Task,
    TenantMetrics,
    WindowMetrics,
)
from hyperion.scenario import load_scenario

ROOT = Path(__file__).resolve().parents[1]

STAT_A = "cpu  100 0 50 800 10 0 0 40 0 0\ncpu0 1 1 1 1 1 1 1 1 0 0\nprocs_running 3\n"
STAT_B = "cpu  200 0 100 1500 20 0 0 140 0 0\ncpu0 1 1 1 1 1 1 1 1 0 0\nprocs_running 5\n"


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


class FakeTail:
    def __init__(self, records: list[dict]):
        self.records = records
        self.i = 0

    def latest(self):
        rec = self.records[min(self.i, len(self.records) - 1)]
        self.i += 1
        return rec


class FakeAgent:
    def __init__(self, text: str):
        self.text = text
        self.reads: list[tuple[str, str, int]] = []

    def read_file(self, domain: str, path: str, limit: int = 262144) -> str:
        self.reads.append((domain, path, limit))
        return self.text


def _collector(tmp_path: Path, tails: dict) -> Collector:
    cfg = BedConfig(
        testbed_id="madhav-1",
        domains={"t1": "t1", "t2": "t2", "t3": "t3"},
        vcpus={"t1": 2, "t2": 1, "t3": 1},
        metrics_file=tmp_path / "m.jsonl",
    )
    files = HostFiles()

    def sleep(s):
        files.tick = 1

    clock = iter([0.0, 0.0, 5.0, 5.0, 10.0, 10.0])
    backend = KvmBackend(cfg, runner=object(), files=files, metrics=NullMetrics(), sleep=sleep)
    return Collector(backend, tails, sleep=sleep, clock=lambda: next(clock))


def test_new_fields_validate_and_are_queryable():
    m = TenantMetrics(cpu_pct=10.0, net_gbps=0.94, batch_ops_s=5832.4, wr_mbps=210.5, wr_p50_us=310.0, wr_p99_us=1200.0)
    assert m.net_gbps == 0.94 and m.wr_p99_us == 1200.0
    for name in ("net_gbps", "batch_ops_s", "wr_mbps", "wr_p50_us", "wr_p99_us", "wr_p999_us"):
        assert name in TENANT_METRICS


def test_guest_tail_takes_last_complete_line():
    fresh = time.time()
    agent = FakeAgent(f'{{"wr_mbps": 1.0, "ts": {fresh}}}\n{{"wr_mbps": 2.0, "ts": {fresh}}}\n{{"wr_mbps"')
    tail = GuestTail(agent, "t1", "/run/hyperion/workload.jsonl")
    assert tail.latest() == {"wr_mbps": 2.0, "ts": fresh}
    agent.text = f'{{"wr_mbps": 1.0, "ts": {fresh}}}\n{{"wr_mbps": 2.0, "ts": {fresh}}}\n{{"wr_mbps": 3.0, "ts": {fresh}}}\n'
    assert tail.latest() == {"wr_mbps": 3.0, "ts": fresh}
    assert agent.reads[-1][:2] == ("t1", "/run/hyperion/workload.jsonl")


def test_guest_tail_rotates_when_file_shrinks():
    fresh = time.time()
    agent = FakeAgent(f'{{"batch_ops_s": 900.0, "ts": {fresh}}}\n')
    tail = GuestTail(agent, "t2", "/run/hyperion/workload.jsonl")
    assert tail.latest() == {"batch_ops_s": 900.0, "ts": fresh}
    agent.text = f'{{"batch_ops_s": 1.0, "ts": {fresh}}}\n'
    assert tail.latest() == {"batch_ops_s": 1.0, "ts": fresh}


def test_guest_tail_reads_replaced_file_regardless_of_line_length():
    now = time.time()
    agent = FakeAgent(f'{{"batch_ops_s": 1234.56, "ts": {now}}}\n')
    tail = GuestTail(agent, "t2", "/run/hyperion/workload.jsonl")
    assert tail.latest() == {"batch_ops_s": 1234.56, "ts": now}
    agent.text = f'{{"batch_ops_s": 1240.11, "ts": {now}}}\n'
    assert tail.latest() == {"batch_ops_s": 1240.11, "ts": now}
    agent.text = f'{{"batch_ops_s": 12876.51, "ts": {now}}}\n'
    assert tail.latest() == {"batch_ops_s": 12876.51, "ts": now}
    agent.text = f'{{"batch_ops_s": 999.12, "ts": {now}}}\n'
    assert tail.latest() == {"batch_ops_s": 999.12, "ts": now}


def test_guest_tail_treats_stale_or_missing_ts_as_missing():
    now = time.time()
    stale_agent = FakeAgent(f'{{"batch_ops_s": 900.0, "ts": {now - 30}}}\n')
    tail = GuestTail(stale_agent, "t2", "/run/hyperion/workload.jsonl")
    assert tail.latest() is None
    nots_agent = FakeAgent('{"batch_ops_s": 900.0}\n')
    tail = GuestTail(nots_agent, "t2", "/run/hyperion/workload.jsonl")
    assert tail.latest() is None
    fresh_agent = FakeAgent(f'{{"batch_ops_s": 900.0, "ts": {now}}}\n')
    tail = GuestTail(fresh_agent, "t2", "/run/hyperion/workload.jsonl", max_age_s=0.5)
    assert tail.latest() == {"batch_ops_s": 900.0, "ts": now}


def test_collector_merges_per_tenant_tails(tmp_path):
    tails = {
        "t1": FakeTail([{"p50_us": 100, "p99_us": 900, "p999_us": 2000, "rps": 20000}]),
        "t2": FakeTail([{"batch_ops_s": 5832.4}]),
        "t3": FakeTail([{"net_gbps": 0.94}]),
    }
    w = _collector(tmp_path, tails).step()
    assert w.tenants["t1"].p99_us == 900 and w.tenants["t1"].rps == 20000
    assert w.tenants["t2"].batch_ops_s == 5832.4
    assert w.tenants["t3"].net_gbps == 0.94
    assert w.tenants["t2"].throughput is None
    assert w.tenants["t1"].net_gbps is None


def test_collector_drops_unknown_and_bool_tail_fields(tmp_path):
    tails = {"t3": FakeTail([{"net_gbps": 0.9, "oops": 1.0, "flag": True}])}
    w = _collector(tmp_path, tails).step()
    assert w.tenants["t3"].net_gbps == 0.9


def test_memcached_hist_still_lands_on_latency_tenant(tmp_path):
    hist = {"v": 1, "counts": {"5": 100}}
    tails = {
        "t1": FakeTail([{"p50_us": 100, "p99_us": 900, "rps": 20000, "hist": hist}]),
        "t3": FakeTail([{"net_gbps": 0.94}]),
    }
    w = _collector(tmp_path, tails).step()
    assert w.latency_hist is not None and w.latency_hist.counts == {5: 100}


def test_scenario_goal_metrics_updated():
    d10 = load_scenario(ROOT / "scenarios" / "d10.yaml")
    g2 = load_scenario(ROOT / "scenarios" / "g2.yaml")
    assert d10.task.goal.metric == "wr_p999_us"
    assert g2.task.goal.metric == "batch_ops_s"


def test_window_metrics_deserializes_old_recordings():
    old = json.dumps({"window": 1, "tenants": {"t1": {"p99_us": 900, "rps": 20000, "cpu_pct": 50.0}}, "host": {"runq": 5.0}})
    w = WindowMetrics.model_validate(json.loads(old))
    assert w.tenants["t1"].net_gbps is None and w.tenants["t1"].wr_p99_us is None


def test_goal_types_classify_new_metrics():
    d10 = load_scenario(ROOT / "scenarios" / "d10.yaml")
    g2 = load_scenario(ROOT / "scenarios" / "g2.yaml")
    assert goal_type(d10) == "latency"
    assert goal_type(g2) == "throughput"


def _task() -> Task:
    return Task(
        scenario_id="x",
        description="x",
        tenants={"t1": {"vcpus": 2, "role": "app"}, "t2": {"vcpus": 1, "role": "batch"}, "t3": {"vcpus": 1, "role": "batch"}},
        goal={"tenant": "t1", "metric": "p99_us", "direction": "minimize"},
    )


def _windows(rows: dict[str, dict[str, float]], n: int = 2) -> list[WindowMetrics]:
    out = []
    for i in range(n):
        tenants = {t: TenantMetrics(**{k: v + i for k, v in m.items()}) for t, m in rows.items()}
        out.append(WindowMetrics(window=i + 1, tenants=tenants, host=HostMetrics(runq=0.0, cpu_pct=0.0)))
    return out


def test_guard_prefers_real_workload_metric_over_cpu_proxy():
    base = _windows({"t1": {"p99_us": 900.0, "rps": 20000.0}, "t2": {"cpu_pct": 50.0, "batch_ops_s": 5832.0}, "t3": {"cpu_pct": 30.0, "net_gbps": 6.0}})
    watches = watches_for(_task(), base)
    assert ("t2", "batch_ops_s") in {(w.tenant, w.metric) for w in watches}
    assert ("t3", "net_gbps") in {(w.tenant, w.metric) for w in watches}


def test_guard_keeps_cpu_proxy_when_no_workload_metric():
    base = _windows({"t1": {"p99_us": 900.0, "rps": 20000.0}, "t2": {"cpu_pct": 50.0, "throughput": 50.0}, "t3": {"cpu_pct": 30.0}})
    watches = watches_for(_task(), base)
    by_tenant = {w.tenant: w.metric for w in watches}
    assert by_tenant["t2"] == "throughput"
    assert "t3" not in by_tenant


def test_guard_idle_floor_still_applies_to_cpu_proxy():
    base = _windows({"t1": {"p99_us": 900.0, "rps": 20000.0}, "t2": {"cpu_pct": 3.0, "throughput": 3.0}})
    watches = watches_for(_task(), base)
    assert "t2" not in {w.tenant for w in watches}


def test_guard_watches_low_bandwidth_neighbor_with_real_metric():
    # A ~0.5 Gbps iperf3 neighbor sits far below Decision 15's cpu_pct idle
    # floor, but net_gbps is a real workload metric, not the proxy.
    base = _windows({"t1": {"p99_us": 900.0, "rps": 20000.0}, "t3": {"cpu_pct": 30.0, "net_gbps": 0.5}})
    watches = watches_for(_task(), base)
    assert ("t3", "net_gbps") in {(w.tenant, w.metric) for w in watches}


def test_guard_watches_wr_mbps_liveness_for_latency_goal():
    base = _windows({"t1": {"p99_us": 900.0, "wr_mbps": 210.0}, "t2": {"cpu_pct": 50.0, "throughput": 50.0}})
    watches = watches_for(_task(), base)
    assert ("t1", "wr_mbps") in {(w.tenant, w.metric) for w in watches}


def test_guard_watches_wr_mbps_for_d10_wr_p999_goal():
    d10 = load_scenario(ROOT / "scenarios" / "d10.yaml")
    base = _windows({"t1": {"p99_us": 900.0, "wr_p999_us": 60.0, "wr_mbps": 4.0}, "t2": {"cpu_pct": 50.0, "throughput": 50.0}})
    watched = {(w.tenant, w.metric) for w in watches_for(d10.task, base)}
    assert ("t1", "wr_p999_us") in watched and ("t1", "wr_mbps") in watched


def test_guest_tail_rejects_future_dated_ts():
    now = time.time()
    far = FakeAgent(json.dumps({"wr_mbps": 1.0, "ts": now + 30}) + "\n")
    tail = GuestTail(far, "t2", "/run/hyperion/workload.jsonl")
    assert tail.latest() is None
    near = FakeAgent(json.dumps({"wr_mbps": 1.0, "ts": now + 2}) + "\n")
    tail = GuestTail(near, "t2", "/run/hyperion/workload.jsonl")
    assert tail.latest() == {"wr_mbps": 1.0, "ts": now + 2}


def test_guest_tail_rejects_negative_and_non_finite_values():
    now = time.time()
    neg = FakeAgent(json.dumps({"wr_mbps": -5.0, "ts": now}) + "\n")
    assert GuestTail(neg, "t2", "/run/hyperion/workload.jsonl").latest() is None
    inf = FakeAgent(json.dumps({"wr_mbps": float("inf"), "ts": now}) + "\n")
    assert GuestTail(inf, "t2", "/run/hyperion/workload.jsonl").latest() is None


def test_guest_tail_skips_malformed_and_oversized_lines():
    now = time.time()
    good = json.dumps({"wr_mbps": 1.0, "ts": now}) + "\n"
    # A partial write in progress must not disturb the last complete record.
    agent = FakeAgent(good + '{"wr_mbps": brok')
    tail = GuestTail(agent, "t2", "/run/hyperion/workload.jsonl")
    assert tail.latest() == {"wr_mbps": 1.0, "ts": now}
    # A completed malformed line is skipped and the next good line wins.
    newer = json.dumps({"wr_mbps": 2.0, "ts": now}) + "\n"
    agent.text = good + '{"wr_mbps": broken}\n' + newer
    assert tail.latest() == {"wr_mbps": 2.0, "ts": now}
    # A never-terminated oversized line is skipped and cannot pin the tail.
    agent.text = "y" * (MAX_LINE_CHARS + 16)
    assert tail.latest() == {"wr_mbps": 2.0, "ts": now}
    assert tail.latest() == {"wr_mbps": 2.0, "ts": now}


def test_loadgen_tail_reads_only_the_tail_of_large_files(tmp_path):
    path = tmp_path / "loadgen.jsonl"
    path.write_text("x" * 100_000 + "\n" + '{"wr_mbps": 5.0}\n', encoding="utf-8")
    tail = LoadgenTail(path, read_bytes=1024)
    assert tail.latest() == {"wr_mbps": 5.0}


def test_loadgen_tail_keeps_updating_past_read_window(tmp_path):
    path = tmp_path / "loadgen.jsonl"
    path.write_text("", encoding="utf-8")
    tail = LoadgenTail(path)
    for i in range(1, 41):
        line = json.dumps({"p99_us": float(i), "rps": 100.0, "pad": "x" * 3200, "ts": float(i)})
        assert len((line + "\n").encode("utf-8")) > 3200
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        rec = tail.latest()
        assert rec is not None and rec["ts"] == float(i) and rec["p99_us"] == float(i)
    assert path.stat().st_size > 65536


def test_loadgen_tail_drops_partial_first_line_after_window_skip(tmp_path):
    path = tmp_path / "loadgen.jsonl"
    path.write_text("", encoding="utf-8")
    tail = LoadgenTail(path, read_bytes=256)
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"p99_us": 1.0}\n')
    assert tail.latest() == {"p99_us": 1.0}
    big = json.dumps({"p99_us": 2.0, "pad": "y" * 300})
    with path.open("a", encoding="utf-8") as fh:
        fh.write(big[:200])
    assert tail.latest() == {"p99_us": 1.0}
    with path.open("a", encoding="utf-8") as fh:
        fh.write(big[200:] + "\n" + '{"p99_us": 3.0}\n')
    rec = tail.latest()
    assert rec == {"p99_us": 3.0}
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"p99_us": 4.0}\n')
    assert tail.latest() == {"p99_us": 4.0}


def test_collector_writes_cpu_proxy_when_no_real_metric(tmp_path):
    tails = {
        "t1": FakeTail([{"p99_us": 900, "rps": 20000}]),
        "t2": FakeTail([None]),
        "t3": FakeTail([{"net_gbps": 0.94}]),
    }
    w = _collector(tmp_path, tails).step()
    assert w.tenants["t2"].throughput == w.tenants["t2"].cpu_pct
    assert w.tenants["t2"].throughput is not None
    assert w.tenants["t3"].throughput is None
    assert w.tenants["t1"].throughput is None
    assert w.tenants["t1"].cpu_pct is not None


def test_guest_tail_missing_file_means_no_record():
    from hyperion.backend.system import CommandError

    class MissingAgent:
        def read_file(self, domain, path, limit=262144):
            raise CommandError(f"guest file not found: {path}")

    tail = GuestTail(MissingAgent(), "t1", "/run/hyperion/workload.jsonl")
    assert tail.latest() is None
    assert tail.latest() is None  # repeat polls still don't raise


def test_collector_merges_loadgen_and_guest_tail_on_one_tenant(tmp_path):
    # --guest-tail t1=... must add wr_* to t1's record, not replace the host
    # loadgen tail that carries p50/p99/hist.
    hist = {"v": 1, "counts": {"5": 100}}
    tails = {
        "t1": [
            FakeTail([{"p50_us": 100, "p99_us": 900, "hist": hist}]),
            FakeTail([{"wr_mbps": 210.5, "wr_p99_us": 1200.0, "wr_p999_us": 4200.0}]),
        ],
        "t2": FakeTail([{"batch_ops_s": 400.0}]),
    }
    w = _collector(tmp_path, tails).step()
    t1 = w.tenants["t1"]
    assert t1.p99_us == 900 and t1.wr_p99_us == 1200.0 and t1.wr_p999_us == 4200.0
    assert w.latency_hist is not None and w.latency_hist.counts == {5: 100}
    assert w.tenants["t2"].batch_ops_s == 400.0


def test_host_tail_with_max_age_drops_a_writer_that_stopped(tmp_path, monkeypatch):
    # t3's iperf3 appends a line every ~5.2 s; once it stops (an injector or a
    # restore killed it) the tail must read as no record, not repeat net_gbps.
    path = tmp_path / "iperf3.jsonl"
    path.write_text("", encoding="utf-8")
    clock = [1_000_000.0]
    monkeypatch.setattr("hyperion.collector.time.time", lambda: clock[0])
    tail = LoadgenTail(path, max_age_s=12.0)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"net_gbps": 0.49, "ts": clock[0]}) + "\n")
    assert tail.latest() == {"net_gbps": 0.49, "ts": clock[0]}
    clock[0] += 10
    assert tail.latest() == {"net_gbps": 0.49, "ts": clock[0] - 10}
    clock[0] += 5
    assert tail.latest() is None
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"net_gbps": 0.48, "ts": clock[0]}) + "\n")
    assert tail.latest() == {"net_gbps": 0.48, "ts": clock[0]}


def test_host_tail_with_max_age_needs_a_ts_and_rejects_future_ones(tmp_path):
    path = tmp_path / "iperf3.jsonl"
    path.write_text("", encoding="utf-8")
    tail = LoadgenTail(path, max_age_s=12.0)
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"net_gbps": 0.49}\n')
    assert tail.latest() is None
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"net_gbps": 0.49, "ts": time.time() + 60}) + "\n")
    assert tail.latest() is None


def test_loadgen_tail_without_max_age_keeps_its_last_record(tmp_path):
    path = tmp_path / "loadgen.jsonl"
    path.write_text("", encoding="utf-8")
    tail = LoadgenTail(path)
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"p99_us": 900.0, "ts": 1.0}\n')
    assert tail.latest() == {"p99_us": 900.0, "ts": 1.0}
    assert tail.latest() == {"p99_us": 900.0, "ts": 1.0}


def test_collect_gives_tail_files_a_max_age_and_the_loadgen_file_none(tmp_path, monkeypatch):
    from hyperion import cli
    from hyperion.collector import HOST_TAIL_MAX_AGE_S

    seen = {}

    class FakeCollector:
        def __init__(self, backend, tails, latency_tenant):
            seen.update(tails)

        def run(self, path, windows):
            pass

    class FakeBed:
        def __init__(self):
            self.domains = {"t1": "t1", "t2": "t2", "t3": "t3"}
            self.metrics_file = tmp_path / "metrics.jsonl"

    monkeypatch.setattr(cli, "Collector", FakeCollector)
    monkeypatch.setattr(cli, "load_testbed", lambda path: FakeBed())
    monkeypatch.setattr(cli, "KvmBackend", lambda bed, metrics: None)
    args = cli._parser().parse_args(
        ["collect", "--testbed", "x.yaml", "--loadgen-file", str(tmp_path / "lg.jsonl"), "--tail", f"t3={tmp_path / 'ip.jsonl'}"]
    )
    assert cli.cmd_collect(args) == 0
    assert seen["t1"][0].max_age_s is None
    assert seen["t3"][0].max_age_s == HOST_TAIL_MAX_AGE_S


class WorkloadWindows:
    def __init__(self):
        self.number = 0

    def measure_window(self):
        self.number += 1
        return WindowMetrics(
            window=self.number,
            tenants={
                "t1": TenantMetrics(p99_us=1000.0, rps=2500.0, wr_mbps=4.0, wr_p99_us=26.0, wr_p999_us=60.0),
                "t2": TenantMetrics(throughput=100.0, batch_ops_s=420.0),
                "t3": TenantMetrics(cpu_pct=1.0),
            },
            host=HostMetrics(runq=1.0),
        )


def test_baseline_means_include_the_workload_metrics_the_goals_use():
    task = load_scenario(ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml").task
    h = Harness(task, WorkloadWindows(), load_catalog(), EpisodeConfig(baseline_windows=4, skip_windows=0))
    h.setup()
    means = h.baseline_summary()
    assert means["t1"]["wr_p999_us"] == 60.0 and means["t1"]["wr_p99_us"] == 26.0 and means["t1"]["wr_mbps"] == 4.0
    assert means["t2"]["batch_ops_s"] == 420.0
    assert "net_gbps" not in means["t3"]
    goals = {load_scenario(f).task.goal.metric for f in sorted((ROOT / "scenarios").glob("*.yaml"))}
    assert goals <= set(SUMMARY_METRICS)


def test_collector_measures_each_vms_network_traffic_from_its_host_interface(tmp_path):
    col = _collector(tmp_path, {"t1": FakeTail([{"p99_us": 900, "rps": 2500}])})
    files = col.be.files
    real = files.read

    def read(path):
        if path.startswith("/sys/class/net/vnet2/statistics/"):
            return "0\n" if files.tick == 0 else str(625_000_000 if path.endswith("rx_bytes") else 0) + "\n"
        return real(path)

    files.read = read

    class Runner:
        def run(self, argv, timeout=30.0):
            dom = argv[-1]
            name = {"t1": "vnet0", "t2": "vnet1", "t3": "vnet2"}[dom]
            return f" Interface   Type      Source    Model    MAC\n----------------------------\n {name}       network   default   virtio   52:54:00:00:00:0{dom[-1]}\n"

    col.be.runner = Runner()
    w = col.step()
    assert w.tenants["t3"].vnet_mbps == 1000.0
    assert w.tenants["t1"].vnet_mbps is None


def test_a_network_busy_neighbor_is_guarded_on_its_traffic_and_a_quiet_one_on_cpu(task):
    from hyperion.guard import watches_for
    from hyperion.models import HostMetrics, WindowMetrics

    def w(i):
        return WindowMetrics(window=i, host=HostMetrics(runq=1.0, cpu_pct=20.0), tenants={
            "t1": TenantMetrics(p99_us=1000.0, rps=2500.0, cpu_pct=10.0),
            "t2": TenantMetrics(cpu_pct=95.0, throughput=95.0, vnet_mbps=0.01),
            "t3": TenantMetrics(cpu_pct=40.0, throughput=40.0, vnet_mbps=900.0),
        })

    got = {(x.tenant, x.metric) for x in watches_for(task, [w(i) for i in range(6)])}
    assert ("t3", "vnet_mbps") in got and ("t2", "throughput") in got
