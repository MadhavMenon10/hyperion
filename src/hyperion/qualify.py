from collections.abc import Callable
from statistics import fmean
from typing import Any

from hyperion import latency_hist, qualstats
from hyperion.backend import Backend
from hyperion.catalog import Catalog
from hyperion.gate import check_value
from hyperion.guard import harm_pct
from hyperion.models import Change, Goal, KnobSpec, WindowMetrics, metric_value
from hyperion.scenario import Scenario
from hyperion.skip import DEFAULT_SKIP_WINDOWS, skip_post_reset
from hyperion.state import EpisodeState
from hyperion.testbeds import noise_floor, testbed_id_of

MIN_SIGNAL_TO_NOISE = 3.0
MIN_RECOVERY = 0.75
MIN_BLOCKS = 6
MAX_BLOCKS = qualstats.MAX_DF + 1
DROPPED_WINDOWS = 1
DEFAULT_WINDOWS = 24


def _measure_run(backend: Backend, windows: int, skip_windows: int) -> list[WindowMetrics]:
    skip_post_reset(backend, skip_windows)
    return [backend.measure_window() for _ in range(windows)]


def _run_values(runs: list[list[WindowMetrics]], goal: Goal) -> tuple[list[float], str]:
    quantile = latency_hist.QUANTILES.get(goal.metric)
    every = [w for run in runs for w in run]
    use_hist = quantile is not None and all(w.latency_hist is not None and latency_hist.total(w.latency_hist) > 0 for w in every)
    values: list[float] = []
    for run in runs:
        if use_hist and quantile is not None:
            found = latency_hist.percentile(latency_hist.merge(w.latency_hist for w in run if w.latency_hist is not None), quantile)
        else:
            found = fmean(v for v in (metric_value(w, goal.tenant, goal.metric) for w in run) if v is not None) if any(metric_value(w, goal.tenant, goal.metric) is not None for w in run) else None
        if found is None:
            raise ValueError(f"no {goal.tenant}.{goal.metric} values in a run's {len(run)} measured windows")
        values.append(found)
    return values, "request_percentile" if use_hist else "window_mean"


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
    skip_windows: int = DEFAULT_SKIP_WINDOWS,
) -> dict[str, Any]:
    if runs < MIN_BLOCKS:
        raise ValueError(f"--runs counts blocks and must be at least {MIN_BLOCKS}, got {runs}: fewer blocks cannot give a trustworthy noise estimate")
    if runs > MAX_BLOCKS:
        raise ValueError(f"--runs must be at most {MAX_BLOCKS} blocks, got {runs}")
    if skip_windows < 0:
        raise ValueError(f"--skip-windows must be 0 or more, got {skip_windows}")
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

    seen_ids: set[str] = set()

    def one_run(condition: str) -> list[WindowMetrics]:
        if condition == "clean":
            backend = backend_for(clean)
        else:
            backend = backend_for(scenario)
        seen_ids.add(testbed_id_of(backend))
        if condition == "fixed":
            for c in fix:
                backend.write_knob(knobs[c.knob], c.target, c.value)
            for target, kind in sorted({(c.target, knobs[c.knob].restart) for c in fix if knobs[c.knob].restart != "none"}):
                backend.restart(target, kind)
        settle()
        return _measure_run(backend, windows, skip_windows)

    records: list[dict[str, Any]] = []
    for b, order in enumerate(orders, start=1):
        for position, condition in enumerate(order, start=1):
            records.append({"block": b, "position": position, "condition": condition, "windows": one_run(condition)})
    values, statistic = _run_values([r["windows"] for r in records], goal)
    blocks: list[dict[str, float]] = [{} for _ in orders]
    log: list[dict[str, Any]] = []
    for r, value in zip(records, values, strict=True):
        blocks[r["block"] - 1][r["condition"]] = value
        log.append({
            "block": r["block"],
            "position": r["position"],
            "condition": r["condition"],
            "value": round(value, 2),
            "windows": [w.model_dump(exclude_none=True) for w in r["windows"]],
        })

    if len(seen_ids) != 1:
        raise ValueError(f"the runs of one qualification came from different testbeds: {sorted(seen_ids)}")
    (testbed_id,) = seen_ids
    floor_pct = noise_floor(scenario.task, testbed_id)
    stats = qualstats.analyze(blocks, goal.direction, floor_pct, MIN_SIGNAL_TO_NOISE, MIN_RECOVERY)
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
        "testbed_id": testbed_id,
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
            f"(the larger of the sample SD of the clean runs' log values and log(1 + {floor_pct}%)); "
            f"see docs/decisions.md entry 7 for its operating characteristics. "
            f"recovery: a one-sided 95% t-test that the mean per-block contrast (faulted - fixed) - {MIN_RECOVERY} x (faulted - clean) "
            f"is above zero. Both must pass"
        ),
        "statistic": statistic,
        "design": {
            "blocks": runs,
            "seed": used_seed,
            "attempt": attempt,
            "conditions": conditions,
            "orders": [list(o) for o in orders],
            "windows": windows,
            "skip_windows": skip_windows,
            "dropped_windows": DROPPED_WINDOWS,
            "measured_window_numbers": [skip_windows + DROPPED_WINDOWS + 1, skip_windows + DROPPED_WINDOWS + windows],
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
            k: {"n": v["n"], "mean": _round(v["mean"], 2)}
            for k, v in qualstats.carryover([{"condition": r["condition"], "value": r["value"]} for r in log]).items()
        },
    }
