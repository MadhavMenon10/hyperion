import os
import re
from typing import Any

from hyperion.backend.system import BackendError, CommandError

MEMINFO_KEYS = ("MemTotal", "MemFree", "MemAvailable", "AnonHugePages", "HugePages_Total", "HugePages_Free", "SwapTotal", "SwapFree")
VMSTAT_KEYS = ("compact_stall", "compact_fail", "thp_fault_alloc", "thp_collapse_alloc", "nr_dirty", "nr_writeback", "pswpin", "pswpout")
MEMCACHED_KEYS = ("curr_connections", "total_connections", "rejected_connections", "listen_disabled_num", "conn_yields", "threads", "cmd_get", "get_hits", "evictions")
DISK_PREFIXES = ("vd", "sd", "nvme", "xvd")


def _kv(text: str) -> dict[str, int]:
    out = {}
    for line in text.splitlines():
        parts = line.replace(":", " ").split()
        if len(parts) >= 2 and parts[1].lstrip("-").isdigit():
            out[parts[0]] = int(parts[1])
    return out


def _schedstat(text: str) -> dict[str, int]:
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0].startswith("cpu") and parts[0][3:].isdigit() and len(parts) > 8:
            out[parts[0][3:]] = int(parts[8])
    return out


def _interrupts(text: str) -> tuple[list[str], dict[str, list[int]], dict[str, str]]:
    lines = text.splitlines()
    cpus = [c[3:] for c in lines[0].split()] if lines else []
    counts: dict[str, list[int]] = {}
    names: dict[str, str] = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        irq, rest = line.split(":", 1)
        fields = rest.split()
        vals = []
        for f in fields[: len(cpus)]:
            if not f.isdigit():
                break
            vals.append(int(f))
        if len(vals) == len(cpus):
            counts[irq.strip()] = vals
            names[irq.strip()] = " ".join(fields[len(cpus):])[:60]
    return cpus, counts, names


def _netdev(text: str) -> dict[str, list[int]]:
    out = {}
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        iface, rest = line.split(":", 1)
        nums = [int(x) for x in rest.split()]
        if len(nums) >= 12:
            out[iface.strip()] = [nums[1], nums[3], nums[9], nums[11]]
    return out


def _snmp_field(text: str, section: str, field: str) -> int | None:
    rows = [line.split() for line in text.splitlines() if line.startswith(section + ":")]
    for i in range(0, len(rows) - 1, 2):
        head, vals = rows[i], rows[i + 1]
        if field in head:
            return int(vals[head.index(field)])
    return None


def _diskstats(text: str) -> dict[str, list[int]]:
    out = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 14 or not parts[2].startswith(DISK_PREFIXES):
            continue
        name = parts[2]
        whole = name.endswith("n1") if name.startswith("nvme") else not name[-1].isdigit()
        if whole:
            out[name] = [int(parts[3]), int(parts[7]), int(parts[12])]
    return out


VM_ONLY = {"process_list", "app_stats"}
HOST_ONLY = {"cgroup_cpu_stats", "thread_placement", "host_top_threads"}
TOP_THREADS = 15


def _thread_stat(text: str) -> tuple[int, int, str]:
    rest = text[text.rindex(")") + 2:].split()
    return int(rest[11]) + int(rest[12]), int(rest[36]), text[text.index("(") + 1:text.rindex(")")]


def _all_threads(read, listdir) -> dict[tuple[int, int], tuple[int, int, str]]:
    out = {}
    for pid in listdir("/proc/"):
        if not pid.isdigit():
            continue
        try:
            tids = listdir(f"/proc/{pid}/task/")
        except OSError:
            continue
        for tid in tids:
            if not tid.isdigit():
                continue
            try:
                out[(int(pid), int(tid))] = _thread_stat(read(f"/proc/{pid}/task/{tid}/stat"))
            except (OSError, ValueError, IndexError):
                continue
    return out


def _exists(read, path: str) -> bool:
    try:
        read(path)
    except OSError:
        return False
    return True


def _cpu_pct(before: int, after: int, interval: float) -> float:
    return round((after - before) / os.sysconf("SC_CLK_TCK") / interval * 100, 1)


def run_probe(be, probe: str, target: str) -> dict[str, Any]:
    host = target == "host"
    if host and probe in VM_ONLY:
        raise BackendError(f"{probe} needs a VM target")
    if not host and probe in HOST_ONLY:
        raise BackendError(f"{probe} needs the host target")
    if host:
        read = be.files.read
    else:
        dom = be._domain(target)

        def read(path: str) -> str:
            return be.agent.read_file(dom, path)

    interval = be.config.probe_interval_s

    def twice(path: str) -> tuple[str, str]:
        first = read(path)
        be.sleep(interval)
        return first, read(path)

    if probe == "perf_counters":
        argv = ["/usr/bin/perf", "stat", "-x", ",", "-o", "/dev/stdout", "-e", "cycles,instructions"]
        argv += ["-a"] if host else ["-p", str(be._qemu_pid(target))]
        out = be.runner.run(argv + ["--", "sleep", str(interval)], timeout=interval + 15)
        vals = {}
        for line in out.splitlines():
            parts = line.split(",")
            if len(parts) > 2 and parts[0].strip().isdigit():
                vals[parts[2].split(":")[0]] = int(parts[0])
        if "cycles" in vals and vals.get("cycles"):
            vals["ipc"] = round(vals.get("instructions", 0) / vals["cycles"], 3)
        return {"scope": "host" if host else f"{target} qemu threads", "counters": vals}
    if probe == "runqueue_delay":
        a, b = (_schedstat(t) for t in twice("/proc/schedstat"))
        return {"wait_ms_per_cpu": {c: round((b[c] - a.get(c, 0)) / 1e6 / interval, 3) for c in sorted(b, key=int)}}
    if probe == "interrupts_per_cpu":
        (cpus, a, names), (_, b, _) = (_interrupts(t) for t in twice("/proc/interrupts"))
        per_cpu = [0] * len(cpus)
        deltas = []
        for irq, vals in b.items():
            prev = a.get(irq, [0] * len(vals))
            d = [x - y for x, y in zip(vals, prev, strict=False)]
            for i, v in enumerate(d):
                per_cpu[i] += v
            deltas.append((sum(d), irq, d))
        deltas.sort(reverse=True)
        top = [{"irq": irq, "name": names.get(irq, ""), "per_cpu": d} for total, irq, d in deltas[:6] if total > 0]
        return {"per_cpu": dict(zip(cpus, per_cpu, strict=False)), "top_sources": top, "interval_s": interval}
    if probe == "memory_stats":
        info = _kv(read("/proc/meminfo"))
        vm = _kv(read("/proc/vmstat"))
        out: dict[str, Any] = {"meminfo_kb": {k: info[k] for k in MEMINFO_KEYS if k in info}, "vmstat": {k: vm[k] for k in VMSTAT_KEYS if k in vm}}
        if host:
            out["ksm"] = {k: int(read(f"/sys/kernel/mm/ksm/{k}").strip()) for k in ("pages_sharing", "pages_shared", "full_scans")}
        return out
    if probe == "swap_stats":
        a, b = (_kv(t) for t in twice("/proc/vmstat"))
        info = _kv(read("/proc/meminfo"))
        return {
            "swap_total_kb": info.get("SwapTotal"),
            "swap_free_kb": info.get("SwapFree"),
            "pswpin_per_s": (b.get("pswpin", 0) - a.get("pswpin", 0)) / interval,
            "pswpout_per_s": (b.get("pswpout", 0) - a.get("pswpout", 0)) / interval,
        }
    if probe == "cgroup_cpu_stats":
        out = {}
        for t in sorted(be.config.domains):
            base = be._cgroup_dir(t)
            stat = _kv(be.files.read(base + "/cpu.stat"))
            out[t] = {
                "usage_usec": stat.get("usage_usec"),
                "nr_throttled": stat.get("nr_throttled"),
                "throttled_usec": stat.get("throttled_usec"),
                "cpu_max": be.files.read(base + "/cpu.max").strip(),
                "cpu_weight": be.files.read(base + "/cpu.weight").strip(),
            }
        return out
    if probe == "thread_placement":
        out = {}
        helpers: dict[str, list[str]] = {}
        for t in sorted(be.config.domains):
            info = be.runner.run([be.config.virsh, "vcpuinfo", be.config.domains[t]])
            on = [int(x) for x in re.findall(r"^CPU:\s+(\d+)", info, re.M)]
            out[t] = {"vcpu_threads_on_cpus": on}
            try:
                m = re.search(r"\*:\s*([\d,\-]+)", be._virsh("emulatorpin", be.config.domains[t], "--live"))
                out[t]["emulator_threads_allowed_cpus"] = m.group(1) if m else "unknown"
            except (BackendError, OSError) as exc:
                out[t]["emulator_threads_allowed_cpus"] = f"unavailable: {exc}"
            try:
                helpers[t] = [f"/proc/{be._qemu_pid(t)}/task/{tid}" for tid in be._vhost_pids(t)]
            except (BackendError, OSError, ValueError):
                helpers[t] = []
        first = {task: read(f"{task}/stat") for tasks in helpers.values() for task in tasks if _exists(read, f"{task}/stat")}
        be.sleep(interval)
        for t, tasks in helpers.items():
            vhost_rows: list[dict[str, Any]] = []
            for task in tasks:
                if task not in first or not _exists(read, f"{task}/stat"):
                    continue
                t0, _, comm = _thread_stat(first[task])
                t1, last, _ = _thread_stat(read(f"{task}/stat"))
                allowed = next((line.split(":", 1)[1].strip() for line in read(f"{task}/status").splitlines() if line.startswith("Cpus_allowed_list:")), "unknown")
                vhost_rows.append({"tid": int(task.rsplit("/", 1)[1]), "name": comm, "allowed_cpus": allowed, "last_cpu": last, "cpu_pct": _cpu_pct(t0, t1, interval)})
            out[t]["vhost_threads"] = vhost_rows
        out["topology"] = be.topology()
        return out
    if probe == "host_top_threads":
        owners = {}
        for t in sorted(be.config.domains):
            try:
                owners[be._qemu_pid(t)] = t
            except (BackendError, OSError, ValueError):
                continue
        first_seen = _all_threads(read, be.files.listdir)
        be.sleep(interval)
        second_seen = _all_threads(read, be.files.listdir)
        top_rows: list[dict[str, Any]] = []
        for key, (ticks, last, comm) in second_seen.items():
            if key not in first_seen:
                continue
            pct = _cpu_pct(first_seen[key][0], ticks, interval)
            if pct > 0:
                top_rows.append({"name": comm, "pid": key[0], "tid": key[1], "owner": owners.get(key[0], "host"), "cpu_pct": pct, "last_cpu": last})
        top_rows.sort(key=lambda r: -float(r["cpu_pct"]))
        return {"interval_s": interval, "top_threads": top_rows[:TOP_THREADS]}
    if probe == "network_stats":
        a, b = (_netdev(t) for t in twice("/proc/net/dev"))
        rates = {i: {"rx_pkts_s": (v[0] - a.get(i, v)[0]) / interval, "rx_drop": v[1] - a.get(i, v)[1], "tx_pkts_s": (v[2] - a.get(i, v)[2]) / interval, "tx_drop": v[3] - a.get(i, v)[3]} for i, v in b.items() if i != "lo"}
        snmp = read("/proc/net/snmp")
        netstat = read("/proc/net/netstat")
        return {"interfaces": rates, "tcp_retrans_segs": _snmp_field(snmp, "Tcp", "RetransSegs"), "listen_overflows": _snmp_field(netstat, "TcpExt", "ListenOverflows")}
    if probe == "disk_stats":
        a, b = (_diskstats(t) for t in twice("/proc/diskstats"))
        vm = _kv(read("/proc/vmstat"))
        devs = {d: {"reads_s": (v[0] - a.get(d, v)[0]) / interval, "writes_s": (v[1] - a.get(d, v)[1]) / interval, "io_ms": v[2] - a.get(d, v)[2]} for d, v in b.items()}
        return {"devices": devs, "nr_dirty": vm.get("nr_dirty"), "nr_writeback": vm.get("nr_writeback")}
    if probe == "process_list":
        out = be.agent.exec(dom, ["/usr/bin/ps", "-eo", "comm,pcpu,pid", "--sort=-pcpu"])
        rows = [line.split() for line in out.splitlines()[1:16]]
        return {"top": [{"name": " ".join(r[:-2]), "cpu_pct": float(r[-2]), "pid": int(r[-1])} for r in rows if len(r) >= 3]}
    if probe == "app_stats":
        out = be.agent.exec(dom, ["/usr/share/memcached/scripts/memcached-tool", "127.0.0.1:11211", "stats"])
        stats = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] in MEMCACHED_KEYS:
                stats[parts[0]] = parts[1]
        return {"memcached": stats}
    if probe == "kernel_log":
        argv = ["/usr/bin/dmesg", "--level=err,warn"]
        try:
            out = be.runner.run(argv) if host else be.agent.exec(dom, argv)
        except CommandError as exc:
            return {"error": str(exc)}
        return {"lines": out.splitlines()[-50:]}
    raise BackendError(f"unknown probe {probe!r}")
