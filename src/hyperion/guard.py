from dataclasses import dataclass
from statistics import fmean

from hyperion.models import Task, WindowMetrics, metric_value


@dataclass(frozen=True)
class Watch:
    tenant: str
    metric: str
    direction: str


def watches_for(task: Task, baseline: list[WindowMetrics]) -> list[Watch]:
    found = [Watch(task.goal.tenant, task.goal.metric, task.goal.direction)]
    for name in sorted(task.tenants):
        if name == task.goal.tenant:
            continue
        for metric in ("throughput", "rps"):
            if all(metric_value(w, name, metric) is not None for w in baseline):
                found.append(Watch(name, metric, "maximize"))
                break
    return found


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


def check_window(window: WindowMetrics, means: dict[Watch, float], max_harm_pct: float) -> list[str]:
    harmed = []
    for w, base in means.items():
        value = metric_value(window, w.tenant, w.metric)
        if value is None:
            continue
        if harm_pct(value, base, w.direction) > max_harm_pct:
            harmed.append(f"{w.tenant}.{w.metric}")
    return harmed
