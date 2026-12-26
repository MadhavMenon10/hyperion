import base64
import json
import os

import pytest

from hyperion.backend.kvm import (
    FileMetricsSource,
    KvmBackend,
    MetricsTimeout,
    last_window_end,
    mask_to_cpuset,
    parse_bracket,
)
from hyperion.backend.kvm import TestbedConfig as BedConfig
from hyperion.backend.system import (
    GUEST_READ_ROOTS,
    HOST_READ_ROOTS,
    HOST_WRITE_ROOTS,
    BackendError,
    CommandError,
    LocalRunner,
    PathDenied,
    _exec_allowed,
    check_path,
)


class FakeFiles:
    def __init__(self, data=None, fail=()):
        self.data = dict(data or {})
        self.fail = set(fail)
        self.writes = []

    def read(self, path):
        if path not in self.data:
            raise FileNotFoundError(path)
        return self.data[path]

    def write(self, path, text):
        check_path(path, HOST_WRITE_ROOTS)
        if path in self.fail:
            raise OSError(5, "Input/output error")
        self.data[path] = text
        self.writes.append((path, text))

    def listdir(self, path):
        prefix = path.rstrip("/") + "/"
        return sorted({p[len(prefix):].split("/")[0] for p in self.data if p.startswith(prefix)})


class FakeHost:
    def __init__(self):
        self.guest = {"t1": {}, "t2": {}, "t3": {}}
        self.exec_out = {}
        self.virsh = {}
        self.calls = []
        self.handles = {}
        self.pids = {}

    def run(self, argv, timeout=30.0):
        self.calls.append(argv)
        if argv[1] == "qemu-agent-command":
            return json.dumps({"return": self._agent(argv[2], json.loads(argv[3]))})
        key = tuple(argv[1:])
        for k, v in self.virsh.items():
            if key[: len(k)] == k:
                return v
        if argv[0] == "/usr/bin/pgrep":
            return "4242\n"
        return ""

    def _agent(self, dom, payload):
        cmd, args = payload["execute"], payload.get("arguments", {})
        fs = self.guest[dom]
        if cmd == "guest-file-open":
            h = len(self.handles) + 1
            self.handles[h] = (args["path"], args["mode"])
            return h
        if cmd == "guest-file-read":
            path, _ = self.handles[args["handle"]]
            return {"buf-b64": base64.b64encode(fs[path].encode()).decode(), "eof": True}
        if cmd == "guest-file-write":
            path, _ = self.handles[args["handle"]]
            fs[path] = base64.b64decode(args["buf-b64"]).decode()
            return {"count": len(fs[path])}
        if cmd == "guest-file-close":
            return {}
        if cmd == "guest-exec":
            pid = len(self.pids) + 100
            self.pids[pid] = tuple([args["path"], *args["arg"]])
            return {"pid": pid}
        if cmd == "guest-exec-status":
            out = self.exec_out.get(self.pids[args["pid"]], "")
            return {"exited": True, "exitcode": 0, "out-data": base64.b64encode(out.encode()).decode()}
        raise AssertionError(cmd)


class FakeMetrics:
    def next_window(self):
        raise AssertionError("not used")


CGROUP = "/sys/fs/cgroup/machine.slice/machine-qemu\\x2d1\\x2dt1.scope"


def backend(files=None):
    cfg = BedConfig(testbed_id="madhav-1", domains={"t1": "dom-t1", "t2": "dom-t2", "t3": "dom-t3"}, vcpus={"t1": 2, "t2": 1, "t3": 1}, metrics_file="/tmp/none.jsonl", probe_interval_s=1.0)
    host = FakeHost()
    host.guest = {"dom-t1": {}, "dom-t2": {}, "dom-t3": {}}
    base = {
        "/run/libvirt/qemu/dom-t1.pid": "1234\n",
        "/proc/1234/cgroup": "0::/machine.slice/machine-qemu\\x2d1\\x2dt1.scope/libvirt/emulator\n",
        "/sys/kernel/mm/ksm/run": "0\n",
        "/sys/kernel/mm/transparent_hugepage/enabled": "always [madvise] never\n",
        "/sys/module/kvm/parameters/halt_poll_ns": "200000\n",
        CGROUP + "/cpu.max": "max 100000\n",
        CGROUP + "/cpu.weight": "100\n",
    }
    base.update(files or {})
    fs = FakeFiles(base)
    return KvmBackend(cfg, runner=host, files=fs, metrics=FakeMetrics(), sleep=lambda s: None), host, fs


def test_check_path_blocks_traversal_and_outside_paths():
    assert check_path("/proc/sys/vm/swappiness", HOST_WRITE_ROOTS)
    for bad in ["/proc/sys/vm/../../../etc/shadow", "/etc/shadow", "relative/path", "/sys/kernel/mm/ksm\x00/run", "/sys/firmware/efi/x"]:
        with pytest.raises(PathDenied):
            check_path(bad, HOST_WRITE_ROOTS)
    assert check_path("/etc/memcached.conf", GUEST_READ_ROOTS)
    with pytest.raises(PathDenied):
        check_path("/etc/memcached.conf.d/x", GUEST_READ_ROOTS)


def test_guest_exec_allowlist():
    assert _exec_allowed(["/usr/bin/systemctl", "restart", "memcached"])
    assert not _exec_allowed(["/usr/bin/systemctl", "restart", "memcached", "--now"])
    assert not _exec_allowed(["/usr/bin/systemctl", "stop", "memcached"])
    assert not _exec_allowed(["/bin/sh", "-c", "id"])
    assert _exec_allowed(["/usr/local/sbin/hyperion-irq-affinity", "0-1"])
    assert not _exec_allowed(["/usr/local/sbin/hyperion-irq-affinity", "0;reboot"])
    assert not _exec_allowed(["/usr/local/sbin/hyperion-irq-affinity", "0", "1"])
    assert _exec_allowed(["/usr/sbin/swapoff", "-a"])
    assert not _exec_allowed(["/usr/sbin/swapoff", "/dev/sda"])


def test_local_runner_refuses_unlisted_executables():
    with pytest.raises(CommandError):
        LocalRunner(("/usr/bin/virsh",)).run(["/bin/sh", "-c", "echo hi"])
    with pytest.raises(CommandError):
        LocalRunner(("/usr/bin/virsh",)).run([])


def test_host_file_knobs(catalog):
    be, _, fs = backend()
    assert be.read_knob(catalog.get("ksm_run"), "host") == "off"
    assert be.read_knob(catalog.get("host_thp_enabled"), "host") == "madvise"
    be.write_knob(catalog.get("ksm_run"), "host", "on")
    be.write_knob(catalog.get("halt_poll_ns"), "host", 50000)
    assert fs.data["/sys/kernel/mm/ksm/run"] == "1"
    assert fs.data["/sys/module/kvm/parameters/halt_poll_ns"] == "50000"


def test_vcpu_pin_uses_virsh_per_vcpu(catalog):
    be, host, _ = backend()
    host.virsh[("vcpupin", "dom-t1", "--live")] = "VCPU   CPU Affinity\n----------------------\n 0      1-2\n 1      1-2\n"
    assert be.read_knob(catalog.get("vcpu_pin"), "t1") == "1-2"
    be.write_knob(catalog.get("vcpu_pin"), "t1", "2-3")
    sets = [c for c in host.calls if c[1] == "vcpupin" and len(c) == 6]
    assert sets == [["/usr/bin/virsh", "vcpupin", "dom-t1", "0", "2-3", "--live"], ["/usr/bin/virsh", "vcpupin", "dom-t1", "1", "2-3", "--live"]]


def test_cgroup_cpu_max(catalog):
    be, _, fs = backend()
    spec = catalog.get("cgroup_cpu_max_pct")
    assert be.read_knob(spec, "t1") == 100
    be.write_knob(spec, "t1", 50)
    assert fs.data[CGROUP + "/cpu.max"] == "100000 100000"
    assert be.read_knob(spec, "t1") == 50
    be.write_knob(spec, "t1", 100)
    assert fs.data[CGROUP + "/cpu.max"] == "max 100000"


def test_cgroup_path_must_stay_in_machine_slice(catalog):
    be, _, _ = backend({"/proc/1234/cgroup": "0::/user.slice/evil.scope\n"})
    with pytest.raises(PathDenied):
        be.read_knob(catalog.get("cgroup_cpu_weight"), "t1")


def test_guest_knobs_go_through_agent_files(catalog):
    be, host, _ = backend()
    host.guest["dom-t1"]["/proc/sys/net/core/busy_poll"] = "0\n"
    assert be.read_knob(catalog.get("net_busy_poll"), "t1") == 0
    be.write_knob(catalog.get("net_busy_poll"), "t1", 50)
    assert host.guest["dom-t1"]["/proc/sys/net/core/busy_poll"] == "50"
    be.write_knob(catalog.get("tcp_autocorking"), "t1", "off")
    assert host.guest["dom-t1"]["/proc/sys/net/ipv4/tcp_autocorking"] == "0"


def test_memcached_conf_rewrite_and_restart(catalog, tmp_path):
    be, host, path = loadgen_backend(tmp_path)
    host.guest["dom-t1"]["/etc/memcached.conf"] = "-m 64\n-t 1\n-p 11211\n"
    assert be.read_knob(catalog.get("memcached_threads"), "t1") == 1
    be.write_knob(catalog.get("memcached_threads"), "t1", 3)
    be.write_knob(catalog.get("memcached_max_conns"), "t1", 2048)
    conf = host.guest["dom-t1"]["/etc/memcached.conf"]
    assert "-t 3" in conf and "-t 1" not in conf and "-c 2048" in conf
    loadgen_writes_after_restart(be, host, path, after_sleeps=1)
    be.restart("t1", "service")
    assert ("/usr/bin/systemctl", "restart", "memcached") in host.pids.values()


def loadgen_writes_after_restart(be, host, path, after_sleeps, start=1000.0):
    clock = {"now": start, "sleeps": 0}
    be.wall = lambda: clock["now"]

    def sleep(seconds):
        clock["now"] += seconds
        clock["sleeps"] += 1
        if clock["sleeps"] == after_sleeps:
            with path.open("a") as fh:
                fh.write(json.dumps({"window_end": int(clock["now"]), "p99_us": 50.0, "misses": 0}) + "\n")

    be.sleep = sleep
    return clock


def loadgen_backend(tmp_path, timeout=180.0):
    be, host, _ = backend()
    host.guest["dom-t1"]["/etc/memcached.conf"] = "-m 64\n-t 1\n-p 11211\n"
    path = tmp_path / "loadgen.jsonl"
    path.write_text(json.dumps({"window_end": 900, "p99_us": 40.0}) + "\n")
    be.config.loadgen_file = path
    be.config.loadgen_ready_timeout_s = timeout
    return be, host, path


def test_a_memcached_restart_restarts_the_load_generator_and_waits_for_a_fresh_window(tmp_path):
    be, host, path = loadgen_backend(tmp_path)
    clock = loadgen_writes_after_restart(be, host, path, after_sleeps=12)
    be.restart("t1", "service")
    guest = list(host.pids.values())
    host_calls = [c for c in host.calls if c[0] == "/usr/bin/systemctl"]
    assert ("/usr/bin/systemctl", "restart", "memcached") in guest
    assert host_calls == [["/usr/bin/systemctl", "restart", "hyperion-loadgen"]]
    assert clock["sleeps"] == 12
    assert last_window_end(path) > 1000


def test_a_restart_of_another_tenants_memcached_leaves_the_load_generator_alone(tmp_path):
    be, host, path = loadgen_backend(tmp_path)
    loadgen_writes_after_restart(be, host, path, after_sleeps=1)
    be.restart("t2", "service")
    assert not [c for c in host.calls if c[0] == "/usr/bin/systemctl"]


def test_a_load_generator_that_never_writes_again_is_an_error(tmp_path):
    be, host, path = loadgen_backend(tmp_path, timeout=30.0)
    loadgen_writes_after_restart(be, host, path, after_sleeps=10**6)
    with pytest.raises(BackendError, match="wrote no window"):
        be.restart("t1", "service")


def test_last_window_end_skips_a_partial_line_and_reads_past_the_tail_window(tmp_path):
    path = tmp_path / "lg.jsonl"
    assert last_window_end(path) is None
    big = json.dumps({"window_end": 5, "hist": "x" * 70000})
    path.write_text(big + "\n" + json.dumps({"window_end": 7}) + "\n" + '{"window_end": 9, "p99')
    assert last_window_end(path) == 7
    path.write_text("not json\n")
    assert last_window_end(path) is None


def test_unsupported_knobs(catalog):
    be, _, _ = backend()
    with pytest.raises(KeyError):
        be.read_knob(catalog.get("hugepage_backing"), "t1")
    with pytest.raises(BackendError):
        be.restart("t1", "vm")


def test_host_irq_affinity_skips_unmovable(catalog):
    files = {"/proc/irq/default_smp_affinity": "f\n", "/proc/irq/24/smp_affinity_list": "0-3", "/proc/irq/25/smp_affinity_list": "0-3", "/proc/irq/0/smp_affinity_list": "0-3"}
    be, _, fs = backend(files)
    fs.fail = {"/proc/irq/0/smp_affinity_list"}
    assert be.read_knob(catalog.get("host_irq_affinity"), "host") == "0,1,2,3"
    be.write_knob(catalog.get("host_irq_affinity"), "host", "0")
    assert fs.data["/proc/irq/default_smp_affinity"] == "1"
    assert fs.data["/proc/irq/24/smp_affinity_list"] == "0"
    assert fs.data["/proc/irq/0/smp_affinity_list"] == "0-3"


def test_probe_runqueue_and_interrupts():
    be, _, fs = backend()
    reads = iter([
        "version 15\ncpu0 0 0 0 0 0 0 100 1000000 5\ncpu1 0 0 0 0 0 0 100 2000000 5\n",
        "version 15\ncpu0 0 0 0 0 0 0 100 3000000 5\ncpu1 0 0 0 0 0 0 100 12000000 5\n",
        "           CPU0       CPU1\n 24:        10        20   PCI-MSI eth0\n 25:         5         5   PCI-MSI vda\n",
        "           CPU0       CPU1\n 24:        10       120   PCI-MSI eth0\n 25:         5         7   PCI-MSI vda\n",
    ])
    be.files.read = lambda path: next(reads)
    rq = be.run_probe("runqueue_delay", "host")
    assert rq["wait_ms_per_cpu"] == {"0": 2.0, "1": 10.0}
    irq = be.run_probe("interrupts_per_cpu", "host")
    assert irq["per_cpu"] == {"0": 0, "1": 102}
    assert irq["top_sources"][0]["irq"] == "24"


def test_probe_process_list_from_guest():
    be, host, _ = backend()
    host.exec_out[("/usr/bin/ps", "-eo", "comm,pcpu,pid", "--sort=-pcpu")] = "COMMAND %CPU PID\nmemcached 70.0 812\nstray job 12.5 900\n"
    out = be.run_probe("process_list", "t1")
    assert out["top"][0] == {"name": "memcached", "cpu_pct": 70.0, "pid": 812}
    assert out["top"][1]["name"] == "stray job"
    with pytest.raises(BackendError):
        be.run_probe("process_list", "host")


def test_parsers():
    assert parse_bracket("always defer [madvise] never") == "madvise"
    assert mask_to_cpuset("00000005") == "0,2"


def test_metrics_tail_reads_only_new_windows(tmp_path):
    path = tmp_path / "m.jsonl"
    path.write_text(json.dumps({"window": 1, "tenants": {}, "host": {}}) + "\n")
    ticks = iter([0.0, 0.1, 0.2, 100.0])
    src = FileMetricsSource(path, timeout_s=5, sleep=lambda s: None, clock=lambda: next(ticks))
    with path.open("a") as fh:
        fh.write(json.dumps({"window": 2, "tenants": {"t1": {"p99_us": 800}}, "host": {"runq": 1.0}}) + "\n")
    w = src.next_window()
    assert w.window == 2 and w.tenants["t1"].p99_us == 800
    with pytest.raises(MetricsTimeout):
        src.next_window()


def test_vhost_threads_found_by_thread_name(catalog):
    be, host, fs = backend({"/proc/1234/task/1234/comm": "qemu-system-x86\n", "/proc/1234/task/1240/comm": "vhost-1234\n", "/proc/1234/task/1241/comm": "CPU 0/KVM\n"})
    assert be._vhost_pids("t1") == [1240]
    host.virsh[("-pc", "1240")] = "pid 1240's current affinity list: 1-3\n"
    be.write_knob(catalog.get("vhost_pin"), "t1", "2")
    assert ["/usr/bin/taskset", "-pc", "2", "1240"] in host.calls


def test_memcached_conn_limit_defaults_when_absent(catalog):
    be, host, _ = backend()
    host.guest["dom-t1"]["/etc/memcached.conf"] = "-m 64\n-t 4\n"
    assert be.read_knob(catalog.get("memcached_max_conns"), "t1") == 1024


def test_topology_uses_parsable_lscpu_output():
    be, host, _ = backend()
    host.virsh = {("-p=CPU,CORE",): "# CPU,Core\n0,0\n1,1\n2,0\n3,1\n"}
    host.run_orig = host.run

    def run(argv, timeout=30.0):
        if argv[0] == "/usr/bin/lscpu":
            host.calls.append(argv)
            return "# The following is the parsable format\n# CPU,Core\n0,0\n1,1\n2,0\n3,1\n"
        return host.run_orig(argv, timeout)

    be.runner.run = run
    topo = be.topology()
    assert ["/usr/bin/lscpu", "-p=CPU,CORE"] in host.calls
    assert topo["sibling_groups"] == [[0, 2], [1, 3]]


def test_ksm_off_unmerges_pages_and_reads_back_as_off(catalog):
    be, _, fs = backend({"/sys/kernel/mm/ksm/run": "1\n"})
    be.write_knob(catalog.get("ksm_run"), "host", "off")
    assert fs.data["/sys/kernel/mm/ksm/run"] == "2"
    assert be.read_knob(catalog.get("ksm_run"), "host") == "off"
    be.write_knob(catalog.get("ksm_run"), "host", "on")
    assert fs.data["/sys/kernel/mm/ksm/run"] == "1"


def test_growing_balloon_leaves_guest_swap_alone(catalog):
    be, host, _ = backend()
    host.virsh = {("dommemstat", "dom-t1"): "actual 524288\n"}
    be.write_knob(catalog.get("vm_memory_mib"), "t1", 1024)
    assert not any(cmd[0] in ("/usr/sbin/swapoff", "/usr/sbin/swapon") for cmd in host.pids.values())


def test_shrinking_balloon_leaves_swap_alone(catalog):
    be, host, _ = backend()
    host.virsh = {("dommemstat", "dom-t1"): "actual 4194304\n"}
    be.write_knob(catalog.get("vm_memory_mib"), "t1", 3072)
    assert ("/usr/sbin/swapoff", "-a") not in host.pids.values()


def _stat(pid, comm, ticks, cpu):
    fields = ["S"] + ["0"] * 10 + [str(ticks), "0"] + ["0"] * 23 + [str(cpu)] + ["0"] * 10
    return f"{pid} ({comm}) " + " ".join(fields) + "\n"


def test_host_top_threads_ranks_threads_by_cpu_and_names_the_owning_vm():
    files = {
        "/proc/1234/task/1234/stat": _stat(1234, "qemu-system-x86", 100, 1),
        "/proc/1250/stat": _stat(1250, "vhost-1234", 90000, 3),
        "/proc/1234/task/1250/stat": _stat(1250, "vhost-1234", 100, 3),
        "/proc/77/task/77/stat": _stat(77, "ksmd", 100, 2),
    }
    be, _, fs = backend(files)
    calls = {"n": 0}
    plain = fs.listdir
    fs.listdir = lambda path: plain(check_path(path, HOST_READ_ROOTS))

    def sleep(_):
        calls["n"] += 1
        fs.data["/proc/77/task/77/stat"] = _stat(77, "ksmd", 100 + os.sysconf("SC_CLK_TCK") // 2, 2)
        fs.data["/proc/1250/stat"] = _stat(1250, "vhost-1234", 90000 + os.sysconf("SC_CLK_TCK"), 1)
        fs.data["/proc/1234/task/1250/stat"] = _stat(1250, "vhost-1234", 100 + os.sysconf("SC_CLK_TCK") // 5, 1)

    be.sleep = sleep
    out = be.run_probe("host_top_threads", "host")
    top = out["top_threads"]
    assert [r["name"] for r in top] == ["ksmd", "vhost-1234"]
    assert top[0]["owner"] == "host" and top[0]["cpu_pct"] == 50.0
    assert top[1]["owner"] == "t1" and top[1]["last_cpu"] == 1
    with pytest.raises(BackendError):
        be.run_probe("host_top_threads", "t1")


def test_thread_placement_reports_emulator_and_vhost_threads():
    files = {
        "/proc/1234/task/1234/comm": "qemu-system-x86\n",
        "/proc/1234/task/1250/comm": "vhost-1234\n",
        "/proc/1234/task/1250/stat": _stat(1250, "vhost-1234", 100, 3),
        "/proc/1234/task/1250/status": "Name:\tvhost-1234\nCpus_allowed_list:\t1,3\n",
    }
    be, host, fs = backend(files)
    host.virsh = {("vcpuinfo", "dom-t1"): "VCPU: 0\nCPU: 1\nVCPU: 1\nCPU: 3\n", ("emulatorpin", "dom-t1"): "emulator: CPU Affinity\n----------------------------------\n       *: 1-3\n"}

    def sleep(_):
        fs.data["/proc/1250/stat"] = _stat(1250, "vhost-1234", 90000 + os.sysconf("SC_CLK_TCK"), 1)
        fs.data["/proc/1234/task/1250/stat"] = _stat(1250, "vhost-1234", 100 + os.sysconf("SC_CLK_TCK") // 4, 1)

    be.sleep = sleep
    be.topology = lambda: {"host_cpus": 4}
    out = be.run_probe("thread_placement", "host")
    assert out["t1"]["vcpu_threads_on_cpus"] == [1, 3]
    assert out["t1"]["emulator_threads_allowed_cpus"] == "1-3"
    assert out["t1"]["vhost_threads"] == [{"tid": 1250, "name": "vhost-1234", "allowed_cpus": "1,3", "last_cpu": 1, "cpu_pct": 25.0}]
    assert out["t2"]["vhost_threads"] == []


def vcpu_table(*pins):
    return "VCPU   CPU Affinity\n----------------------\n" + "".join(f" {i}      {p}\n" for i, p in enumerate(pins))


def test_mixed_vcpu_pins_are_read_whole_and_restored_one_by_one(catalog):
    be, host, _ = backend()
    host.virsh[("vcpupin", "dom-t1", "--live")] = vcpu_table("1", "3")
    spec = catalog.get("vcpu_pin")
    before = be.read_knob(spec, "t1")
    assert before == "1,3"
    be.write_knob(spec, "t1", "2")
    host.calls.clear()
    be.write_knob(spec, "t1", before)
    assert [c[3:5] for c in host.calls if len(c) == 6] == [["0", "1"], ["1", "3"]]


def test_restoring_host_irqs_puts_every_irq_back_where_it_was(catalog):
    files = {"/proc/irq/default_smp_affinity": "f\n", "/proc/irq/24/smp_affinity_list": "1\n", "/proc/irq/25/smp_affinity_list": "0-3\n"}
    be, _, fs = backend(files)
    spec = catalog.get("host_irq_affinity")
    before = be.read_knob(spec, "host")
    be.write_knob(spec, "host", "0")
    assert fs.data["/proc/irq/24/smp_affinity_list"] == fs.data["/proc/irq/25/smp_affinity_list"] == "0"
    be.write_knob(spec, "host", before)
    assert fs.data["/proc/irq/24/smp_affinity_list"] == "1" and fs.data["/proc/irq/25/smp_affinity_list"] == "0-3"
    assert fs.data["/proc/irq/default_smp_affinity"] == "f"


def test_pinning_vhost_threads_that_do_not_exist_is_an_error(catalog):
    be, _, _ = backend({"/proc/1234/task/1234/comm": "qemu-system-x86\n"})
    with pytest.raises(KeyError):
        be.write_knob(catalog.get("vhost_pin"), "t1", "2")


def test_a_short_guest_write_is_an_error(catalog, monkeypatch):
    be, host, _ = backend()
    agent = host._agent
    monkeypatch.setattr(host, "_agent", lambda dom, payload: {"count": 1} if payload["execute"] == "guest-file-write" else agent(dom, payload))
    with pytest.raises(CommandError, match="wrote 1 of"):
        be.write_knob(catalog.get("net_somaxconn"), "t1", 8192)
