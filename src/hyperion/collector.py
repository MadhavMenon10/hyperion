import json
import logging
import math
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

from hyperion.backend.system import BackendError
from hyperion.guard import WORKLOAD_METRICS
from hyperion.models import TENANT_METRICS, HostMetrics, TenantMetrics, WindowMetrics

STAT_FIELDS = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")
VCPU_THREAD = re.compile(r"^CPU \d+/KVM$")

# The /run/hyperion tails are untrusted input: a workload record line is capped,
# metric values must be finite and non-negative, and a guest timestamp may sit
# at most a few seconds ahead of the host clock (clock skew, not time travel).
MAX_LINE_CHARS = 1_048_576
MAX_FUTURE_TS_S = 5.0
# --tail files (t3's iperf3) gain a line about every 5.2 s; same bound as GuestTail.
HOST_TAIL_MAX_AGE_S = 12.0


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


def _valid_record(rec: Any) -> bool:
    if not isinstance(rec, dict):
        return False
    misses = rec.get("misses")
    if misses is not None and (isinstance(misses, bool) or not isinstance(misses, int) or misses < 0):
        return False
    for key, value in rec.items():
        if key not in TENANT_METRICS:
            continue
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
            return False
    return True


def _consume(text: str, offset: int, last: dict[str, Any] | None) -> tuple[int, dict[str, Any] | None]:
    if len(text.encode("utf-8")) < offset:
        offset = 0
    chunk = text[offset:]
    cut = chunk.rfind("\n")
    if cut < 0:
        # No complete line yet. Skip a pathological never-terminated line so it
        # can't pin the tail forever.
        if len(chunk) > MAX_LINE_CHARS:
            return offset + len(chunk.encode("utf-8")), last
        return offset, last
    if cut > MAX_LINE_CHARS:
        # The newest complete line alone blows past the cap; drop it.
        return offset + len(chunk[: cut + 1].encode("utf-8")), last
    offset += len(chunk[: cut + 1].encode("utf-8"))
    lines = [line for line in chunk[: cut + 1].splitlines() if line.strip()]
    if not lines:
        return offset, last
    try:
        rec = json.loads(lines[-1])
    except json.JSONDecodeError:
        return offset, last
    return offset, rec if _valid_record(rec) else None


def _fresh(rec: dict[str, Any] | None, max_age_s: float) -> dict[str, Any] | None:
    """`rec` if its `ts` is a finite number no older than `max_age_s` and not
    more than MAX_FUTURE_TS_S ahead of this host's clock, else None."""
    ts = None if rec is None else rec.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, int | float) or not math.isfinite(ts):
        return None
    skew = time.time() - ts
    if skew > max_age_s or skew < -MAX_FUTURE_TS_S:
        return None
    return rec


class LoadgenTail:
    """Follows the host-side loadgen JSONL tail with a bounded read window.

    `offset` is an absolute byte position into the file and every read is in
    bytes. Each poll reads at most `read_bytes` ending at EOF, so the tail
    keeps updating once the file outgrows the window: newer lines displace
    older ones and are picked up on the next poll. When the read window
    skips ahead of `offset`, the first line of the chunk is cut mid-line by
    the window and is dropped.

    With `max_age_s` set, `latest()` returns a record only while its `ts` is
    fresh, so a writer that stopped (iperf3 killed by an injector or a
    restore) reads as no record instead of repeating its last value. Without
    it (the loadgen tail) the last valid record is returned as before.
    """

    def __init__(self, path: Path, read_bytes: int = 65536, max_age_s: float | None = None):
        self.path = path
        self.read_bytes = read_bytes
        self.max_age_s = max_age_s
        # A fresh tail skips history while the file fits the read window and
        # catches up to the newest record once it outgrows it.
        size = path.stat().st_size if path.exists() else 0
        self.offset = 0 if size > read_bytes else size
        self.last: dict[str, Any] | None = None

    def latest(self) -> dict[str, Any] | None:
        rec = self._read()
        return rec if self.max_age_s is None else _fresh(rec, self.max_age_s)

    def _read(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return self.last
        try:
            size = self.path.stat().st_size
        except OSError:
            return self.last
        if size < self.offset:
            self.offset = 0
        start = max(self.offset, size - self.read_bytes)
        try:
            with self.path.open("rb") as fh:
                fh.seek(start)
                chunk = fh.read()
        except OSError:
            return self.last
        if start > self.offset:
            # The read window skipped unconsumed bytes; the first line of the
            # chunk is cut mid-line by the window.
            nl = chunk.find(b"\n")
            if nl < 0:
                self.offset = size
                return self.last
            chunk = chunk[nl + 1 :]
        cut = chunk.rfind(b"\n")
        if cut < 0:
            # No complete line yet; a pathological never-terminated line must
            # not pin the tail forever.
            if size - start > MAX_LINE_CHARS:
                self.offset = size
            return self.last
        self.offset = size - (len(chunk) - (cut + 1))
        lines = [line for line in chunk[: cut + 1].splitlines() if line.strip()]
        if not lines:
            return self.last
        try:
            rec = json.loads(lines[-1])
        except json.JSONDecodeError:
            return self.last
        if _valid_record(rec):
            self.last = rec
        else:
            self.last = None
        return self.last


class GuestTail:
    """Follows a guest-side /run/hyperion "latest" workload file.

    The guest workload loops overwrite a single line (temp file + rename), so
    each poll re-reads the bounded file and keeps the last complete valid
    line. There is no offset bookkeeping: a replaced file can only yield its
    new line or nothing. Freshness comes from the `ts` staleness check in
    `latest()`.
    """

    def __init__(self, agent, domain: str, path: str, limit: int = 65536, max_age_s: float = 12.0):
        self.agent = agent
        self.domain = domain
        self.path = path
        self.limit = limit
        self.max_age_s = max_age_s
        self.last: dict[str, Any] | None = None
        self._warned_missing = False

    def latest(self) -> dict[str, Any] | None:
        try:
            text = self.agent.read_file(self.domain, self.path, limit=self.limit)
        except BackendError:
            # The guest file not existing yet (workloads not started, guest
            # agent hiccup) means "no record this window", not "die". Log the
            # first outage only; the ts staleness check still gates freshness.
            if not self._warned_missing:
                logger.warning("guest tail %s:%s unreadable; no record until it appears", self.domain, self.path)
                self._warned_missing = True
            return None
        self._warned_missing = False
        _, self.last = _consume(text, 0, self.last)
        return _fresh(self.last, self.max_age_s)


class Collector:
    def __init__(
        self,
        backend,
        tails: Mapping[str, TailReader | Sequence[TailReader]],
        latency_tenant: str = "t1",
        window_s: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.be = backend
        # Several tails may feed one tenant (e.g. t1 keeps its host loadgen
        # p50/p99/hist AND a guest fio wr_* tail); their fields merge.
        self.tails: dict[str, list[TailReader]] = {
            t: list(r) if isinstance(r, Sequence) else [r] for t, r in tails.items()
        }
        self.latency_tenant = latency_tenant
        self.window_s = window_s
        self.sleep = sleep
        self.clock = clock
        self.window = 0
        self.ifaces: dict[str, list[str]] = {}

    def _vnets(self, target: str) -> list[str]:
        if target not in self.ifaces:
            names = []
            try:
                out = self.be.runner.run([self.be.config.virsh, "domiflist", self.be.config.domains[target]])
            except (BackendError, OSError, AttributeError):
                out = ""
            for line in out.splitlines()[2:]:
                parts = line.split()
                if parts and parts[0].startswith("vnet"):
                    names.append(parts[0])
            self.ifaces[target] = names
        return self.ifaces[target]

    def _net_bytes(self, target: str) -> int | None:
        names = self._vnets(target)
        if not names:
            return None
        total = 0
        try:
            for name in names:
                base = f"/sys/class/net/{name}/statistics/"
                total += int(self.be.files.read(base + "rx_bytes")) + int(self.be.files.read(base + "tx_bytes"))
        except (OSError, ValueError):
            self.ifaces.pop(target, None)
            return None
        return total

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
        net = {t: self._net_bytes(t) for t in sorted(self.be.config.domains)}
        stat = self.be.files.read("/proc/stat")
        return {"at": self.clock(), "host": cpu_times(stat), "runq": procs_running(stat), "vms": vms, "net": net}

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
            na, nb = before.get("net", {}).get(t), after.get("net", {}).get(t)
            if na is not None and nb is not None and nb >= na:
                row["vnet_mbps"] = round((nb - na) * 8 / 1e6 / elapsed, 2)
            tenants[t] = row
        latency_hist = None
        for tenant, readers in self.tails.items():
            if tenant not in tenants:
                continue
            for tail in readers:
                rec = tail.latest()
                if rec is None:
                    continue
                hist = rec.get("hist")
                clean = {k: v for k, v in rec.items() if k in TENANT_METRICS and isinstance(v, int | float)}
                if isinstance(rec.get("misses"), int) and not isinstance(rec.get("misses"), bool):
                    clean["misses"] = rec["misses"]
                tenants[tenant].update(clean)
                if hist is not None and tenant == self.latency_tenant:
                    latency_hist = hist
        for name, row in tenants.items():
            if name != self.latency_tenant and "cpu_pct" in row and not any(m in row for m in WORKLOAD_METRICS):
                row["throughput"] = row["cpu_pct"]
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
