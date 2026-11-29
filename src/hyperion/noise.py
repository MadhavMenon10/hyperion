from collections.abc import Callable
from statistics import fmean, pstdev
from typing import Any

from hyperion.backend import Backend
from hyperion.models import HOST_METRICS, TENANT_METRICS, metric_value
from hyperion.scenario import Scenario

MIN_FLOOR_PCT = 1.0


def noise_study(scenario: Scenario, backend_for: Callable[[Scenario], Backend], runs: int = 10, windows: int = 24) -> dict[str, Any]:
    if runs < 2:
        raise ValueError("a noise study needs at least 2 runs")
    names = [*sorted(scenario.task.tenants), "host"]
    per_run: dict[str, list[float]] = {}
    for _ in range(runs):
        be = backend_for(scenario)
        ws = [be.measure_window() for _ in range(windows)]
        for name in names:
            for metric in HOST_METRICS if name == "host" else TENANT_METRICS:
                vals = [v for v in (metric_value(w, name, metric) for w in ws) if v is not None]
                if vals:
                    per_run.setdefault(f"{name}.{metric}", []).append(fmean(vals))
    rows = {}
    for key, means in sorted(per_run.items()):
        if len(means) < 2:
            continue
        mu = fmean(means)
        cv = pstdev(means) / abs(mu) * 100 if mu else 0.0
        rows[key] = {"mean": round(mu, 3), "cv_pct": round(cv, 2), "suggested_noise_floor_pct": round(max(MIN_FLOOR_PCT, 2 * cv), 2)}
    goal = scenario.task.goal
    goal_key = f"{goal.tenant}.{goal.metric}"
    return {
        "scenario_id": scenario.task.scenario_id,
        "runs": runs,
        "windows_per_run": windows,
        "goal_metric": goal_key,
        "goal_noise": rows.get(goal_key),
        "metrics": rows,
        "rule": "suggested floor = max(1%, 2 x run-to-run coefficient of variation)",
    }
