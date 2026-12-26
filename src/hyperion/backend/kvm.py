import json
import re
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from hyperion.backend.probes import run_probe
from hyperion.backend.system import (
    BackendError,
    FileIO,
    GuestAgent,
    LocalFiles,
    LocalRunner,
    Runner,
    check_path,
)
from hyperion.models import KnobSpec, KnobValue, WindowMetrics
from hyperion.testbeds import check_id

HOST_FILES = {
    "halt_poll_ns": ("/sys/module/kvm/parameters/halt_poll_ns", "int"),
    "ksm_run": ("/sys/kernel/mm/ksm/run", "onoff"),
    "ksm_pages_to_scan": ("/sys/kernel/mm/ksm/pages_to_scan", "int"),
    "ksm_sleep_millisecs": ("/sys/kernel/mm/ksm/sleep_millisecs", "int"),
    "host_thp_enabled": ("/sys/kernel/mm/transparent_hugepage/enabled", "bracket"),
    "host_thp_defrag": ("/sys/kernel/mm/transparent_hugepage/defrag", "bracket"),
    "host_sched_base_slice_ns": ("/sys/kernel/debug/sched/base_slice_ns", "int"),
    "host_sched_migration_cost_ns": ("/sys/kernel/debug/sched/migration_cost_ns", "int"),
    "host_swappiness": ("/proc/sys/vm/swappiness", "int"),
}
GUEST_FILES = {
    "sched_latency_ns": ("/sys/kernel/debug/sched/latency_ns", "int"),
    "sched_min_granularity_ns": ("/sys/kernel/debug/sched/min_granularity_ns", "int"),
    "sched_wakeup_granularity_ns": ("/sys/kernel/debug/sched/wakeup_granularity_ns", "int"),
    "sched_migration_cost_ns": ("/sys/kernel/debug/sched/migration_cost_ns", "int"),
    "net_busy_poll": ("/proc/sys/net/core/busy_poll", "int"),
    "net_busy_read": ("/proc/sys/net/core/busy_read", "int"),
    "net_rmem_max": ("/proc/sys/net/core/rmem_max", "int"),
    "net_wmem_max": ("/proc/sys/net/core/wmem_max", "int"),
    "net_somaxconn": ("/proc/sys/net/core/somaxconn", "int"),
    "net_netdev_max_backlog": ("/proc/sys/net/core/netdev_max_backlog", "int"),
    "tcp_autocorking": ("/proc/sys/net/ipv4/tcp_autocorking", "onoff"),
    "vm_dirty_ratio": ("/proc/sys/vm/dirty_ratio", "int"),
    "vm_dirty_background_ratio": ("/proc/sys/vm/dirty_background_ratio", "int"),
    "vm_dirty_expire_centisecs": ("/proc/sys/vm/dirty_expire_centisecs", "int"),
    "guest_swappiness": ("/proc/sys/vm/swappiness", "int"),
    "guest_thp_enabled": ("/sys/kernel/mm/transparent_hugepage/enabled", "bracket"),
}
MEMCACHED_CONF = "/etc/memcached.conf"
MEMCACHED_FLAGS = {"memcached_threads": "-t", "memcached_max_conns": "-c"}
UNSUPPORTED = {"hugepage_backing", "guest_cpu_isolation"}
KSM_UNMERGE = "2"
HOST_EXECUTABLES = ("/usr/bin/virsh", "/usr/bin/taskset", "/usr/bin/perf", "/usr/bin/lscpu", "/usr/bin/dmesg", "/usr/bin/systemctl")
LOADGEN_TAIL_BYTES = 65536
MEMCACHED_DEFAULTS = {"-t": 4, "-c": 1024}
CGROUP_PERIOD_US = 100000


class TestbedConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    testbed_id: str
    domains: dict[str, str]
    vcpus: dict[str, int]
    metrics_file: Path
    window_timeout_s: float = 20.0
    virsh: str = "/usr/bin/virsh"
    probe_interval_s: float = 1.0
    host_cpus: int = 4
    repo_dir: Path = Path("/opt/hyperion")
    reset_script: str = "scripts/testbed/reset.sh"
    warmup_s: float = 30.0
    loadgen_tenant: str = "t1"
    loadgen_unit: str = "hyperion-loadgen"
    loadgen_file: Path = Path("/var/lib/hyperion-loadgen/loadgen.jsonl")
    loadgen_ready_timeout_s: float = 180.0
    notes: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)

    @field_validator("testbed_id")
    @classmethod
    def _id_has_the_agreed_form(cls, value: str) -> str:
        return check_id(value)


TESTBED_ID_FILE = Path("/etc/hyperion/testbed_id")
_warned_missing_id_file: set[Path] = set()


def load_testbed(path: Path) -> TestbedConfig:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "testbed_id" not in raw:
        raise ValueError(
            f"{path} has no testbed_id. Add a line `testbed_id: madhav-1` (or `najam-1`, whichever machine this is) to it, "
            f"and write the same id to {TESTBED_ID_FILE}; docs/testbed-setup.md says how."
        )
    return TestbedConfig.model_validate(raw)


def check_testbed_id_file(config: TestbedConfig, path: Path) -> None:
    if not path.exists():
        if path not in _warned_missing_id_file:
            _warned_missing_id_file.add(path)
            print(f"warning: {path} does not exist, so the testbed id {config.testbed_id} in testbed.yaml cannot be cross-checked; write it there", file=sys.stderr)
        return
    found = path.read_text(encoding="utf-8").strip()
    if found != config.testbed_id:
        raise BackendError(
            f"testbed.yaml says this is testbed {config.testbed_id}, but {path} says {found}. One of them is wrong (an AMI launched from another testbed carries its file with it); "
            "fix whichever is wrong, then start again"
        )


class MetricsTimeout(BackendError):
    pass


class FileMetricsSource:
    def __init__(self, path: Path, timeout_s: float, sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.path = path
        self.timeout_s = timeout_s
        self.sleep = sleep
        self.clock = clock
        self.offset = path.stat().st_size if path.exists() else 0
        self.pending = ""

    def next_window(self) -> WindowMetrics:
        deadline = self.clock() + self.timeout_s
        while True:
            if self.path.exists():
                with self.path.open("r", encoding="utf-8") as fh:
                    fh.seek(self.offset)
                    chunk = fh.read()
                    self.offset = fh.tell()
                self.pending += chunk
            if "\n" in self.pending:
                line, self.pending = self.pending.split("\n", 1)
                if line.strip():
                    return WindowMetrics.model_validate(json.loads(line))
                continue
            if self.clock() > deadline:
                raise MetricsTimeout(f"no new metrics window in {self.path} within {self.timeout_s}s")
            self.sleep(0.2)

    def drop_backlog(self) -> int:
        chunk = ""
        if self.path.exists():
            with self.path.open("r", encoding="utf-8") as fh:
                fh.seek(self.offset)
                chunk = fh.read()
                self.offset = fh.tell()
        lines = (self.pending + chunk).split("\n")
        self.pending = lines[-1]
        return sum(1 for line in lines[:-1] if line.strip())


def last_window_end(path: Path) -> int | None:
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - LOADGEN_TAIL_BYTES))
            chunk = fh.read()
    except OSError:
        return None
    for line in reversed(chunk.split(b"\n")[1:-1] if size > LOADGEN_TAIL_BYTES else chunk.split(b"\n")[:-1]):
        try:
            end = json.loads(line).get("window_end")
        except (ValueError, AttributeError):
            continue
        if isinstance(end, int) and not isinstance(end, bool):
            return end
    return None


class NullMetrics:
    def next_window(self) -> WindowMetrics:
        raise BackendError("this backend instance does not read metrics")


def parse_bracket(text: str) -> str:
    m = re.search(r"\[([^\]]+)\]", text)
    if not m:
        raise BackendError(f"cannot parse selection from {text.strip()!r}")
    return m.group(1)


def mask_to_cpuset(mask: str) -> str:
    bits = int(mask.replace(",", "").strip(), 16)
    cpus = [i for i in range(bits.bit_length()) if bits >> i & 1]
    return ",".join(str(c) for c in cpus)


def expand_cpuset(cpuset: str) -> list[int]:
    cpus: set[int] = set()
    for part in cpuset.split(","):
        first, _, last = part.partition("-")
        cpus.update(range(int(first), int(last or first) + 1))
    return sorted(cpus)


def merge_cpusets(cpusets: Iterable[str]) -> str:
    different = sorted(set(cpusets))
    if len(different) == 1:
        return different[0]
    return ",".join(str(c) for c in sorted({c for text in different for c in expand_cpuset(text)}))


def parse_affinity_list(text: str) -> str:
    m = re.search(r"list:\s*([\d,\-]+)", text)
    if not m:
        raise BackendError(f"cannot parse affinity from {text.strip()!r}")
    return m.group(1)


class KvmBackend:
    def __init__(
        self,
        config: TestbedConfig,
        runner: Runner | None = None,
        files: FileIO | None = None,
        metrics: FileMetricsSource | None = None,
        sleep: Callable[[float], None] = time.sleep,
        testbed_id_file: Path = TESTBED_ID_FILE,
    ):
        check_testbed_id_file(config, testbed_id_file)
        self.config = config
        self.runner = runner or LocalRunner(HOST_EXECUTABLES)
        self.files = files or LocalFiles()
        self.metrics = metrics or FileMetricsSource(config.metrics_file, config.window_timeout_s)
        self.sleep = sleep
        self.wall: Callable[[], float] = time.time
        self.agent = GuestAgent(self.runner, config.virsh, sleep=sleep)
        self.original_pins: dict[tuple[str, str], tuple[str, dict[str, str]]] = {}

    @property
    def testbed_id(self) -> str:
        return self.config.testbed_id

    def _domain(self, target: str) -> str:
        if target not in self.config.domains:
            raise BackendError(f"unknown VM {target!r}")
        return self.config.domains[target]

    def _virsh(self, *args: str) -> str:
        return self.runner.run([self.config.virsh, *args])

    def _qemu_pid(self, target: str) -> int:
        dom = self._domain(target)
        text = self.files.read(check_path(f"/run/libvirt/qemu/{dom}.pid", ("/run/libvirt/qemu/",)))
        return int(text.strip())

    def _cgroup_dir(self, target: str) -> str:
        pid = self._qemu_pid(target)
        for line in self.files.read(f"/proc/{pid}/cgroup").splitlines():
            if line.startswith("0::"):
                rel = line[3:].strip()
                cut = rel.find(".scope")
                if cut < 0:
                    break
                return check_path("/sys/fs/cgroup" + rel[: cut + len(".scope")], ("/sys/fs/cgroup/machine.slice/",))
        raise BackendError(f"no cgroup v2 scope for {target}")

    def _vhost_pids(self, target: str) -> list[int]:
        pid = self._qemu_pid(target)
        tids = []
        for tid in self.files.listdir(f"/proc/{pid}/task/"):
            if not tid.isdigit():
                continue
            try:
                comm = self.files.read(f"/proc/{pid}/task/{tid}/comm").strip()
            except OSError:
                continue
            if comm.startswith("vhost-"):
                tids.append(int(tid))
        return tids

    def measure_window(self) -> WindowMetrics:
        return self.metrics.next_window()

    def read_knob(self, spec: KnobSpec, target: str) -> KnobValue:
        name = spec.name
        if name in UNSUPPORTED:
            raise KeyError(f"{name} is not supported by the KVM backend yet")
        if name in HOST_FILES:
            path, kind = HOST_FILES[name]
            return self._decode(self.files.read(path), kind)
        if name in GUEST_FILES:
            path, kind = GUEST_FILES[name]
            return self._decode(self.agent.read_file(self._domain(target), path), kind)
        if name == "vcpu_pin":
            return merge_cpusets(self._pins(name, target).values())
        if name == "emulator_pin":
            m = re.search(r"\*:\s*([\d,\-]+)", self._virsh("emulatorpin", self._domain(target), "--live"))
            if not m:
                raise BackendError(f"cannot parse emulatorpin for {target}")
            return m.group(1)
        if name == "vhost_pin":
            pins = self._pins(name, target)
            if not pins:
                raise KeyError(f"no vhost threads for {target}")
            return merge_cpusets(pins.values())
        if name == "cgroup_cpu_weight":
            return int(self.files.read(self._cgroup_dir(target) + "/cpu.weight").strip())
        if name == "cgroup_cpu_max_pct":
            quota, period = self.files.read(self._cgroup_dir(target) + "/cpu.max").split()
            if quota == "max":
                return 100
            return round(int(quota) / int(period) / self.config.vcpus[target] * 100)
        if name == "vm_memory_mib":
            m = re.search(r"^actual\s+(\d+)", self._virsh("dommemstat", self._domain(target)), re.M)
            if not m:
                raise BackendError(f"cannot parse dommemstat for {target}")
            return int(m.group(1)) // 1024
        if name == "host_irq_affinity":
            return mask_to_cpuset(self.files.read("/proc/irq/default_smp_affinity"))
        if name == "guest_irq_affinity":
            return mask_to_cpuset(self.agent.read_file(self._domain(target), "/proc/irq/default_smp_affinity"))
        if name == "cpuidle_governor":
            return self.agent.read_file(self._domain(target), "/sys/devices/system/cpu/cpuidle/current_governor_ro").strip()
        if name in MEMCACHED_FLAGS:
            conf = self.agent.read_file(self._domain(target), MEMCACHED_CONF)
            m = re.search(rf"^{MEMCACHED_FLAGS[name]}\s+(\d+)\s*$", conf, re.M)
            if not m:
                return MEMCACHED_DEFAULTS[MEMCACHED_FLAGS[name]]
            return int(m.group(1))
        raise KeyError(f"{name} has no KVM backend mapping")

    def _pins(self, name: str, target: str) -> dict[str, str]:
        if name == "vcpu_pin":
            rows = re.findall(r"^\s*(\d+)\s+([\d,\-]+)\s*$", self._virsh("vcpupin", self._domain(target), "--live"), re.M)
            if not rows:
                raise BackendError(f"cannot parse vcpupin for {target}")
            return dict(rows)
        if name == "vhost_pin":
            return {str(pid): parse_affinity_list(self.runner.run(["/usr/bin/taskset", "-pc", str(pid)])) for pid in self._vhost_pids(target)}
        pins = {}
        for entry in self.files.listdir("/proc/irq/"):
            if entry.isdigit():
                try:
                    pins[entry] = self.files.read(f"/proc/irq/{entry}/smp_affinity_list").strip()
                except OSError:
                    continue
        return pins

    def _pin_one(self, name: str, target: str, unit: str, cpuset: str) -> None:
        if name == "vcpu_pin":
            self._virsh("vcpupin", self._domain(target), unit, cpuset, "--live")
        elif name == "vhost_pin":
            self.runner.run(["/usr/bin/taskset", "-pc", cpuset, unit])
        else:
            try:
                self.files.write(f"/proc/irq/{unit}/smp_affinity_list", cpuset)
            except OSError:
                return

    def _write_pins(self, spec: KnobSpec, target: str, value: str) -> None:
        key = (spec.name, target)
        if key not in self.original_pins:
            self.original_pins[key] = (str(self.read_knob(spec, target)), self._pins(spec.name, target))
        first, pins = self.original_pins[key]
        if spec.name == "host_irq_affinity":
            self.files.write("/proc/irq/default_smp_affinity", f"{sum(1 << c for c in expand_cpuset(value)):x}")
        for unit, original in pins.items():
            self._pin_one(spec.name, target, unit, original if value == first else value)

    def write_knob(self, spec: KnobSpec, target: str, value: KnobValue) -> None:
        name = spec.name
        if name in UNSUPPORTED:
            raise BackendError(f"{name} is not supported by the KVM backend yet")
        if name == "ksm_run" and value == "off":
            self.files.write(HOST_FILES[name][0], KSM_UNMERGE)
            return
        if name in HOST_FILES:
            path, kind = HOST_FILES[name]
            self.files.write(path, self._encode(value, kind))
            return
        if name in GUEST_FILES:
            path, kind = GUEST_FILES[name]
            self.agent.write_file(self._domain(target), path, self._encode(value, kind))
            return
        if name in ("vcpu_pin", "vhost_pin", "host_irq_affinity"):
            self._write_pins(spec, target, str(value))
            return
        if name == "emulator_pin":
            self._virsh("emulatorpin", self._domain(target), str(value), "--live")
            return
        if name == "cgroup_cpu_weight":
            self.files.write(self._cgroup_dir(target) + "/cpu.weight", str(int(value)))
            return
        if name == "cgroup_cpu_max_pct":
            pct = int(value)
            quota = "max" if pct >= 100 else str(pct * self.config.vcpus[target] * CGROUP_PERIOD_US // 100)
            self.files.write(self._cgroup_dir(target) + "/cpu.max", f"{quota} {CGROUP_PERIOD_US}")
            return
        if name == "vm_memory_mib":
            self._virsh("setmem", self._domain(target), f"{int(value) * 1024}", "--live")
            return
        if name == "guest_irq_affinity":
            self.agent.exec(self._domain(target), ["/usr/local/sbin/hyperion-irq-affinity", str(value)])
            return
        if name == "cpuidle_governor":
            self.agent.write_file(self._domain(target), "/sys/devices/system/cpu/cpuidle/current_governor", str(value))
            return
        if name in MEMCACHED_FLAGS:
            self._write_memcached(target, MEMCACHED_FLAGS[name], int(value))
            return
        raise BackendError(f"{name} has no KVM backend mapping")

    def _write_memcached(self, target: str, flag: str, value: int) -> None:
        dom = self._domain(target)
        conf = self.agent.read_file(dom, MEMCACHED_CONF)
        line = f"{flag} {value}"
        pattern = re.compile(rf"^{flag}\s+\d+\s*$", re.M)
        conf = pattern.sub(line, conf) if pattern.search(conf) else conf.rstrip("\n") + "\n" + line + "\n"
        self.agent.write_file(dom, MEMCACHED_CONF, conf)

    @staticmethod
    def _decode(text: str, kind: str) -> KnobValue:
        if kind == "int":
            return int(text.strip())
        if kind == "onoff":
            return "on" if text.strip() == "1" else "off"
        return parse_bracket(text)

    @staticmethod
    def _encode(value: KnobValue, kind: str) -> str:
        if kind == "int":
            return str(int(value))
        if kind == "onoff":
            return "1" if value == "on" else "0"
        return str(value)

    def restart(self, target: str, kind: str) -> None:
        if kind == "service":
            self.agent.exec(self._domain(target), ["/usr/bin/systemctl", "restart", "memcached"])
            if target == self.config.loadgen_tenant:
                self._restart_loadgen()
            return
        raise BackendError(f"{kind} restarts are not supported by the KVM backend yet")

    def _restart_loadgen(self) -> None:
        self.runner.run(["/usr/bin/systemctl", "restart", self.config.loadgen_unit], timeout=60.0)
        started = int(self.wall())
        deadline = self.wall() + self.config.loadgen_ready_timeout_s
        while True:
            end = last_window_end(self.config.loadgen_file)
            if end is not None and end > started:
                return
            if self.wall() > deadline:
                raise BackendError(
                    f"{self.config.loadgen_unit} wrote no window within {self.config.loadgen_ready_timeout_s}s of its restart; its keys may not be loaded"
                )
            self.sleep(1.0)

    def topology(self) -> dict[str, Any]:
        rows = re.findall(r"^(\d+),(\d+)\s*$", self.runner.run(["/usr/bin/lscpu", "-p=CPU,CORE"]), re.M)
        cores: dict[str, list[int]] = {}
        for cpu, core in rows:
            cores.setdefault(core, []).append(int(cpu))
        pins = {}
        for t in sorted(self.config.domains):
            try:
                pins[t] = self.read_knob(KnobSpec(name="vcpu_pin", layer="host", kind="cpuset", target="vm", risk="low", description=""), t)
            except (BackendError, KeyError) as exc:
                pins[t] = f"unavailable: {exc}"
        return {"host_cpus": self.config.host_cpus, "sibling_groups": sorted(cores.values()), "vcpu_pins": pins}

    def run_probe(self, probe: str, target: str) -> dict[str, Any]:
        return run_probe(self, probe, target)
