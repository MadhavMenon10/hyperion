import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from hyperion.backend.system import BackendError
from hyperion.models import TENANT_METRICS, HostMetrics, TenantMetrics, WindowMetrics

STAT_FIELDS = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")
VCPU_THREAD = re.compile(r"^CPU \d+/KVM$")


def cpu_times(stat_text: str) -> dict[str, int]:
    for line in stat_text.splitlines():
        parts = line.split()
        if parts and parts[0] == "cpu":
            vals = [int(x) for x in parts[1 : 1 + len(STAT_FIELDS)]]
            return dict(zip(STAT_FIELDS, vals, strict=False))
    raise BackendError("no aggregate cpu line in /proc/stat")


def procs_running(stat_text: str) -> int:
    for line in stat_text.splitlines():
        if line.startswith("procs_running"):
            return int(line.split()[1])
    raise BackendError("no procs_running in /proc/stat")


def host_busy_pct(before: dict[str, int], after: dict[str, int]) -> float:
    delta = {k: after[k] - before[k] for k in STAT_FIELDS}
    total = sum(delta.values())
    if total <= 0:
        return 0.0
    return round((total - delta["idle"] - delta["iowait"] - delta["steal"]) / total * 100, 2)


class TailReader(Protocol):
    def latest(self) -> dict[str, Any] | None: ...


def _consume(text: str, offset: int, last: dict[str, Any] | None) -> tuple[int, dict[str, Any] | None]:
    chunk = text[offset:]
    cut = chunk.rfind("\n")
    if cut < 0:
        return offset, None
    offset += len(chunk[: cut + 1].encode("utf-8"))
    lines = [line for line in chunk[: cut + 1].splitlines() if line.strip()]
    if not lines:
        return offset, last
    return offset, json.loads(lines[-1])


class LoadgenTail:
    def __init__(self, path: Path):
        self.path = path
        self.offset = path.stat().st_size if path.exists() else 0
        self.last: dict[str, Any] | None = None

    def latest(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return self.last
        if self.path.stat().st_size < self.offset:
            self.offset = 0
        text = self.path.read_text(encoding="utf-8")
        self.offset, self.last = _consume(text, self.offset, self.last)
        return self.last


class GuestTail:
    def __init__(self, agent, domain: str, path: str, limit: int = 262144, max_age_s: float = 12.0):
        self.agent = agent
        self.domain = domain
        self.path = path
        self.limit = limit
        self.max_age_s = max_age_s
        self.offset = 0
        self.last: dict[str, Any] | None = None

    def latest(self) -> dict[str, Any] | None:
        text = self.agent.read_file(self.domain, self.path, limit=self.limit)
        if len(text.encode("utf-8")) < self.offset:
            self.offset = 0
        self.offset, self.last = _consume(text, self.offset, self.last)
        ts = None if self.last is None else self.last.get("ts")
        if not isinstance(ts, int | float) or time.time() - ts > self.max_age_s:
            return None
        return self.last


class Collector:
    def __init__(
        self,
        backend,
        tails: dict[str, TailReader],
        latency_tenant: str = "t1",
        window_s: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.be = backend
        self.tails = tails
        self.latency_tenant = latency_tenant
        self.window_s = window_s
        self.sleep = sleep
        self.clock = clock
        self.window = 0

    def _vm_counters(self, target: str) -> tuple[int, int]:
        files = self.be.files
        stat = files.read(self.be._cgroup_dir(target) + "/cpu.stat")
        usage_usec = next(int(line.split()[1]) for line in stat.splitlines() if line.startswith("usage_usec"))
        pid = self.be._qemu_pid(target)
        wait_ns = 0
        for tid in files.listdir(f"/proc/{pid}/task/"):
            if not tid.isdigit():
                continue
            if VCPU_THREAD.match(files.read(f"/proc/{pid}/task/{tid}/comm").strip()):
                wait_ns += int(files.read(f"/proc/{pid}/task/{tid}/schedstat").split()[1])
        return usage_usec, wait_ns

    def snapshot(self) -> dict[str, Any]:
        vms = {}
        for t in sorted(self.be.config.domains):
            try:
                vms[t] = self._vm_counters(t)
            except (BackendError, OSError, StopIteration, ValueError, IndexError):
                vms[t] = None
        stat = self.be.files.read("/proc/stat")
        return {"at": self.clock(), "host": cpu_times(stat), "runq": procs_running(stat), "vms": vms}

    def build(self, before: dict[str, Any], after: dict[str, Any]) -> WindowMetrics:
        self.window += 1
        elapsed = max(after["at"] - before["at"], 1e-6)
        tenants = {}
        for t in sorted(self.be.config.domains):
            a, b = before["vms"].get(t), after["vms"].get(t)
            row: dict[str, Any] = {}
            if a and b:
                vcpus = self.be.config.vcpus[t]
                row["cpu_pct"] = round((b[0] - a[0]) / (elapsed * 1e6 * vcpus) * 100, 2)
                row["steal_pct"] = round((b[1] - a[1]) / (elapsed * 1e9 * vcpus) * 100, 2)
            tenants[t] = row
        latency_hist = None
        for tenant, tail in self.tails.items():
            if tenant not in tenants:
                continue
            rec = tail.latest()
            if rec is None:
                continue
            hist = rec.get("hist")
            clean = {k: v for k, v in rec.items() if k in TENANT_METRICS and isinstance(v, int | float)}
            tenants[tenant].update(clean)
            if hist is not None and tenant == self.latency_tenant:
                latency_hist = hist
        return WindowMetrics(
            window=self.window,
            tenants={k: TenantMetrics(**v) for k, v in tenants.items()},
            host=HostMetrics(runq=float(after["runq"]), cpu_pct=host_busy_pct(before["host"], after["host"])),
            latency_hist=latency_hist,
        )

    def step(self) -> WindowMetrics:
        before = self.snapshot()
        remaining = self.window_s - (self.clock() - before["at"])
        if remaining > 0:
            self.sleep(remaining)
        after = self.snapshot()
        return self.build(before, after)

    def run(self, out: Path, windows: int | None = None) -> None:
        out.parent.mkdir(parents=True, exist_ok=True)
        n = 0
        while windows is None or n < windows:
            w = self.step()
            with out.open("a", encoding="utf-8") as fh:
                fh.write(w.model_dump_json(exclude_none=True) + "\n")
            n += 1
