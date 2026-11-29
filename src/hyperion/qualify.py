from collections.abc import Callable
from statistics import fmean
from typing import Any

from hyperion import qualstats
from hyperion.backend import Backend
from hyperion.catalog import Catalog
from hyperion.gate import check_value
from hyperion.guard import harm_pct
from hyperion.models import Change, KnobSpec, metric_value
from hyperion.scenario import Scenario
from hyperion.state import EpisodeState

MIN_SIGNAL_TO_NOISE = 3.0
MIN_RECOVERY = 0.75
MIN_BLOCKS = 6
MAX_BLOCKS = qualstats.MAX_DF + 1
DROPPED_WINDOWS = 1
DEFAULT_WINDOWS = 24


def _run_mean(backend: Backend, scenario: Scenario, windows: int) -> float:
    goal = scenario.task.goal
    measured = [metric_value(backend.measure_window(), goal.tenant, goal.metric) for _ in range(windows + DROPPED_WINDOWS)]
    vals = [v for v in measured[DROPPED_WINDOWS:] if v is not None]
    if not vals:
        raise ValueError(f"no {goal.tenant}.{goal.metric} values in {windows} windows")
    return fmean(vals)


def _round(x: float | None, digits: int) -> float | None:
    return None if x is None else round(x, digits)


def qualify(
    scenario: Scenario,
    clean: Scenario,
    catalog: Catalog,
    backend_for: Callable[[Scenario], Backend],
    runs: int = MIN_BLOCKS,
    windows: int = DEFAULT_WINDOWS,
    settle: Callable[[], None] = lambda: None,
    attempt: int = 1,
    seed: int | None = None,
) -> dict[str, Any]:
    if runs < MIN_BLOCKS:
        raise ValueError(f"--runs counts blocks and must be at least {MIN_BLOCKS}, got {runs}: fewer blocks cannot give a trustworthy noise estimate")
    if runs > MAX_BLOCKS:
        raise ValueError(f"--runs must be at most {MAX_BLOCKS} blocks, got {runs}")
    goal = scenario.task.goal
    state = EpisodeState(scenario.task)
    fix = [Change(**f) for f in scenario.reference_fix]
    problems = []
    knobs: dict[str, KnobSpec] = {}
    for c in fix:
        spec = catalog.get(c.knob)
        if spec is None:
            problems.append(f"unknown knob {c.knob}")
            continue
        knobs[c.knob] = spec
        problems.extend(check_value(spec, c, state))
    has_fix = bool(fix) and not problems
    conditions = list(qualstats.CONDITIONS if has_fix else qualstats.CONDITIONS[:2])
    used_seed = qualstats.default_seed(scenario.task.scenario_id, attempt) if seed is None else seed
    orders = qualstats.block_orders(conditions, runs, used_seed)

    def one_run(condition: str) -> float:
        if condition == "clean":
            backend, source = backend_for(clean), clean
        else:
            backend, source = backend_for(scenario), scenario
        if condition == "fixed":
            for c in fix:
                backend.write_knob(knobs[c.knob], c.target, c.value)
        settle()
        return _run_mean(backend, source, windows)

    log: list[dict[str, Any]] = []
    blocks: list[dict[str, float]] = []
    for b, order in enumerate(orders, start=1):
        block: dict[str, float] = {}
        for position, condition in enumerate(order, start=1):
            value = one_run(condition)
            block[condition] = value
            log.append({"block": b, "position": position, "condition": condition, "value": round(value, 2)})
        blocks.append(block)

    stats = qualstats.analyze(blocks, goal.direction, scenario.task.noise_floor_pct, MIN_SIGNAL_TO_NOISE, MIN_RECOVERY)
    clean_values = [b["clean"] for b in blocks]
    base = fmean(clean_values)
    faulted = fmean(b["faulted"] for b in blocks)
    fixed = fmean(b["fixed"] for b in blocks) if has_fix else None
    loss = harm_pct(faulted, base, goal.direction)
    expects_loss = scenario.kind in ("diagnose", "tradeoff")
    perm = stats["permutation_p"]
    interval = stats["recovery_fieller_ci"]
    return {
        "scenario_id": scenario.task.scenario_id,
        "goal": f"{goal.tenant}.{goal.metric} ({goal.direction})",
        "clean_mean": round(base, 2),
        "clean_run_means": [round(m, 2) for m in clean_values],
        "faulted_mean": round(faulted, 2),
        "fixed_mean": _round(fixed, 2),
        "loss_pct": round(loss, 2),
        "recovery": _round(stats["recovery"], 3),
        "reference_fix_problems": problems,
        "qualified": bool(stats["signal_ok"] and stats["fix_ok"]) if expects_loss else None,
        "rule": (
            f"screening rule: the one-sided 95% lower bound of the mean log loss is at least {MIN_SIGNAL_TO_NOISE} x the estimated noise "
            f"(the larger of the sample SD of the clean runs' log values and log(1 + {scenario.task.noise_floor_pct}%)); "
            f"see docs/decisions.md entry 7 for its operating characteristics. "
            f"recovery: a one-sided 95% t-test that the mean per-block contrast (faulted - fixed) - {MIN_RECOVERY} x (faulted - clean) "
            f"is above zero. Both must pass"
        ),
        "design": {
            "blocks": runs,
            "seed": used_seed,
            "attempt": attempt,
            "conditions": conditions,
            "orders": [list(o) for o in orders],
            "windows": windows,
            "dropped_windows": DROPPED_WINDOWS,
        },
        "runs": log,
        "signal_ok": stats["signal_ok"],
        "fix_ok": stats["fix_ok"],
        "signal_threshold_log": round(stats["signal_threshold"], 4),
        "noise_log_sd": round(stats["noise_log_sd"], 4),
        "noise_log_sd_pct": round(stats["noise_log_sd"] * 100, 2),
        "noise_sd_ci": [round(x, 4) for x in stats["noise_sd_ci"]],
        "loss_log_mean": round(stats["loss_log_mean"], 4),
        "loss_lcb": round(stats["loss_lcb"], 4),
        "recovery_contrast_mean": _round(stats["recovery_contrast_mean"], 2),
        "recovery_contrast_lcb": _round(stats["recovery_contrast_lcb"], 2),
        "recovery_fieller_ci": None if interval is None else [round(x, 3) for x in interval],
        "permutation_p": {"loss": _round(perm["loss"], 4), "recovery": _round(perm["recovery"], 4)},
        "carryover": {
            k: {"n": v["n"], "mean": _round(v["mean"], 2)} for k, v in qualstats.carryover(log).items()
        },
    }
