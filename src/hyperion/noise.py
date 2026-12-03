from collections.abc import Callable
from statistics import fmean, pstdev
from typing import Any

from hyperion.backend import Backend
from hyperion.models import HOST_METRICS, TENANT_METRICS, metric_value
from hyperion.scenario import Scenario
from hyperion.skip import DEFAULT_SKIP_WINDOWS, skip_post_reset
from hyperion.testbeds import testbed_id_of

MIN_FLOOR_PCT = 1.0


def noise_study(
    scenario: Scenario,
    backend_for: Callable[[Scenario], Backend],
    runs: int = 10,
    windows: int = 24,
    skip_windows: int = DEFAULT_SKIP_WINDOWS,
) -> dict[str, Any]:
    if runs < 2:
        raise ValueError("a noise study needs at least 2 runs")
    if windows < 1:
        raise ValueError(f"a noise study needs at least 1 window per run, got {windows}")
    if skip_windows < 0:
        raise ValueError(f"--skip-windows must be 0 or more, got {skip_windows}")
    names = [*sorted(scenario.task.tenants), "host"]
    per_run: dict[str, list[float]] = {}
    measured_ranges: list[list[int]] = []
    testbed_id = None
    for _ in range(runs):
        be = backend_for(scenario)
        testbed_id = testbed_id_of(be)
        ws = [skip_post_reset(be, skip_windows)]
        ws += [be.measure_window() for _ in range(windows - 1)]
        measured_ranges.append([ws[0].window, ws[-1].window])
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
        "testbed_id": testbed_id,
        "runs": runs,
        "windows_per_run": windows,
        "skip_windows": skip_windows,
        "measured_window_numbers": measured_ranges,
        "goal_metric": goal_key,
        "goal_noise": rows.get(goal_key),
        "metrics": rows,
        "rule": "suggested floor = max(1%, 2 x run-to-run coefficient of variation)",
    }
