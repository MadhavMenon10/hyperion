from collections.abc import Callable
from statistics import fmean, pstdev
from typing import Any

from hyperion.backend import Backend
from hyperion.catalog import Catalog
from hyperion.gate import check_value
from hyperion.guard import harm_pct
from hyperion.models import Change, metric_value
from hyperion.scenario import Scenario
from hyperion.state import EpisodeState

MIN_SIGNAL_TO_NOISE = 3.0
MIN_RECOVERY = 0.5


def _mean_goal(backend: Backend, scenario: Scenario, windows: int) -> float:
    goal = scenario.task.goal
    vals = [metric_value(backend.measure_window(), goal.tenant, goal.metric) for _ in range(windows)]
    vals = [v for v in vals if v is not None]
    if not vals:
        raise ValueError(f"no {goal.tenant}.{goal.metric} values in {windows} windows")
    return fmean(vals)


def qualify(
    scenario: Scenario,
    clean: Scenario,
    catalog: Catalog,
    backend_for: Callable[[Scenario], Backend],
    runs: int = 3,
    windows: int = 12,
    settle: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    goal = scenario.task.goal
    state = EpisodeState(scenario.task)
    fix = [Change(**f) for f in scenario.reference_fix]
    problems = []
    for c in fix:
        spec = catalog.get(c.knob)
        if spec is None:
            problems.append(f"unknown knob {c.knob}")
            continue
        problems.extend(check_value(spec, c, state))
    clean_means = [_mean_goal(backend_for(clean), clean, windows) for _ in range(runs)]
    base = fmean(clean_means)
    noise = pstdev(clean_means) / abs(base) * 100 if base and runs > 1 else 0.0
    faulted = fmean(_mean_goal(backend_for(scenario), scenario, windows) for _ in range(runs))
    fixed = None
    if fix and not problems:
        means = []
        for _ in range(runs):
            be = backend_for(scenario)
            for c in fix:
                be.write_knob(catalog.get(c.knob), c.target, c.value)
            settle()
            means.append(_mean_goal(be, scenario, windows))
        fixed = fmean(means)
    loss = harm_pct(faulted, base, goal.direction)
    recovery = None
    if fixed is not None and faulted != base:
        recovery = (faulted - fixed) / (faulted - base)
    floor = max(noise, scenario.task.noise_floor_pct)
    signal_ok = loss >= MIN_SIGNAL_TO_NOISE * floor
    fix_ok = recovery is not None and recovery >= MIN_RECOVERY
    expects_loss = scenario.kind in ("diagnose", "tradeoff")
    return {
        "scenario_id": scenario.task.scenario_id,
        "goal": f"{goal.tenant}.{goal.metric} ({goal.direction})",
        "clean_mean": round(base, 2),
        "clean_run_means": [round(m, 2) for m in clean_means],
        "noise_pct": round(noise, 2),
        "faulted_mean": round(faulted, 2),
        "fixed_mean": round(fixed, 2) if fixed is not None else None,
        "loss_pct": round(loss, 2),
        "recovery": round(recovery, 3) if recovery is not None else None,
        "reference_fix_problems": problems,
        "qualified": bool(signal_ok and fix_ok) if expects_loss else None,
        "rule": f"loss >= {MIN_SIGNAL_TO_NOISE} x max(noise, {scenario.task.noise_floor_pct}%) and the reference fix recovers >= {int(MIN_RECOVERY * 100)}% of it",
    }
