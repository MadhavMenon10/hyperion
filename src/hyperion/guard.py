from dataclasses import dataclass
from statistics import fmean, median

from hyperion.models import Task, WindowMetrics, metric_value

# Decision 15: idleness floor for the throughput proxy, which is in cpu_pct units.
# Real workload metrics (batch_ops_s, net_gbps, wr_mbps) only need to be recorded
# above zero — a ~0.5 Gbps iperf3 neighbor is still a real workload.
ACTIVE_FLOOR = 5.0
LATENCY_METRICS = ("p50_us", "p99_us", "p999_us", "wr_p99_us", "wr_p999_us")
WORKLOAD_METRICS = ("batch_ops_s", "net_gbps", "wr_mbps")
WINDOWS_IN_A_ROW = 2
NET_ACTIVE_FLOOR_MBPS = 50.0


@dataclass(frozen=True)
class Watch:
    tenant: str
    metric: str
    direction: str


def watches_for(task: Task, baseline: list[WindowMetrics]) -> list[Watch]:
    found = [Watch(task.goal.tenant, task.goal.metric, task.goal.direction)]
    for c in task.constraints:
        w = Watch(c.tenant, c.metric, c.direction)
        if w not in found:
            found.append(w)
    if task.goal.metric in LATENCY_METRICS and _recorded(baseline, task.goal.tenant, "rps"):
        w = Watch(task.goal.tenant, "rps", "maximize")
        if w not in found:
            found.append(w)
    if task.goal.metric in LATENCY_METRICS and _recorded(baseline, task.goal.tenant, "wr_mbps"):
        w = Watch(task.goal.tenant, "wr_mbps", "maximize")
        if w not in found:
            found.append(w)
    for name in sorted(task.tenants):
        if name == task.goal.tenant:
            continue
        picked = None
        candidates = WORKLOAD_METRICS + ("vnet_mbps", "throughput", "rps")
        for metric in candidates:
            values = [v for m in baseline if (v := metric_value(m, name, metric)) is not None]
            if baseline and len(values) == len(baseline):
                med = median(values)
                if metric == "vnet_mbps":
                    if med >= NET_ACTIVE_FLOOR_MBPS:
                        picked = Watch(name, metric, "maximize")
                        break
                    continue
                # The cpu_pct proxy keeps Decision 15's idle floor; real workload
                # metrics count as active at any recorded value above zero.
                active = med >= ACTIVE_FLOOR if metric == "throughput" else med > 0.0
                if active:
                    picked = Watch(name, metric, "maximize")
                break
        if picked is not None and picked not in found:
            found.append(picked)
    return found


def _recorded(baseline: list[WindowMetrics], tenant: str, metric: str) -> bool:
    return bool(baseline) and all(metric_value(w, tenant, metric) is not None for w in baseline)


def baseline_means(baseline: list[WindowMetrics], watches: list[Watch]) -> dict[Watch, float]:
    means = {}
    for w in watches:
        values = [metric_value(m, w.tenant, w.metric) for m in baseline]
        values = [v for v in values if v is not None]
        if values:
            means[w] = fmean(values)
    return means


def harm_pct(value: float, base: float, direction: str) -> float:
    if base == 0:
        return 0.0
    change = (value - base) / abs(base) * 100.0
    return change if direction == "minimize" else -change


def check_window(
    window: WindowMetrics,
    means: dict[Watch, float],
    max_harm_pct: float,
    streak: dict[Watch, tuple[int, int]] | None = None,
    in_a_row: int = 1,
    miss_floor: dict[str, float] | None = None,
) -> list[str]:
    runs = {} if streak is None else streak
    floor = miss_floor or {}
    harmed = [f"{name}.misses" for name, t in sorted(window.tenants.items()) if t.misses and t.misses > floor.get(name, 0.0)]
    for w, base in means.items():
        value = metric_value(window, w.tenant, w.metric)
        if value is None or harm_pct(value, base, w.direction) <= max_harm_pct:
            runs.pop(w, None)
            continue
        last, count = runs.get(w, (None, 0))
        count = count + 1 if last == window.window - 1 else 1
        runs[w] = (window.window, count)
        if count >= in_a_row:
            harmed.append(f"{w.tenant}.{w.metric}")
    return harmed


def miss_floor(control: list[WindowMetrics]) -> dict[str, float]:
    floor: dict[str, float] = {}
    for w in control:
        for name, t in w.tenants.items():
            if t.misses:
                floor[name] = max(floor.get(name, 0.0), float(t.misses))
    return floor
