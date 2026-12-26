from collections.abc import Callable
from statistics import fmean
from typing import Any

from hyperion import latency_hist, qualstats
from hyperion.backend import Backend
from hyperion.catalog import Catalog
from hyperion.gate import check_value
from hyperion.guard import (
    WINDOWS_IN_A_ROW,
    Watch,
    baseline_means,
    check_window,
    harm_pct,
    miss_floor,
    watches_for,
)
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
    clean_arm = clean.model_copy(update={"workloads": list(scenario.workloads)})

    def one_run(condition: str) -> list[WindowMetrics]:
        if condition == "clean":
            backend = backend_for(clean_arm)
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
    miss_windows = sum(1 for r in records for w in r["windows"] if any(t.misses for t in w.tenants.values()))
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
        "qualified": bool(stats["signal_ok"] and stats["fix_ok"] and not miss_windows) if expects_loss else None,
        "miss_windows": miss_windows,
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
            "workloads": list(scenario.workloads),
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


MIN_RESETS = 4
DEFAULT_RESETS = 6
DEFAULT_SETTLE_WINDOWS = 12


def _apply(backend: Backend, knobs: dict[str, KnobSpec], changes: list[Change]) -> None:
    for c in changes:
        backend.write_knob(knobs[c.knob], c.target, c.value)
    for target, kind in sorted({(c.target, knobs[c.knob].restart) for c in changes if knobs[c.knob].restart != "none"}):
        backend.restart(target, kind)


def _segment_value(windows: list[WindowMetrics], goal: Goal, statistic: str) -> float:
    quantile = latency_hist.QUANTILES.get(goal.metric)
    if statistic == "request_percentile" and quantile is not None:
        value = latency_hist.percentile(latency_hist.merge(w.latency_hist for w in windows if w.latency_hist is not None), quantile)
        if value is not None:
            return value
    found = [v for v in (metric_value(w, goal.tenant, goal.metric) for w in windows) if v is not None]
    if not found:
        raise ValueError(f"no {goal.tenant}.{goal.metric} values in a segment's {len(windows)} measured windows")
    return fmean(found)


def qualify_within_reset(
    scenario: Scenario,
    catalog: Catalog,
    start_reset: Callable[[], Backend],
    inject: Callable[[Backend], None],
    drop_backlog: Callable[[Backend], int] = lambda backend: 0,
    undo: Callable[[Backend], bool] = lambda backend: False,
    resets: int = DEFAULT_RESETS,
    windows: int = DEFAULT_WINDOWS,
    settle_windows: int = DEFAULT_SETTLE_WINDOWS,
    attempt: int = 1,
    skip_windows: int = DEFAULT_SKIP_WINDOWS,
    improve_fix: list[Change] | None = None,
) -> dict[str, Any]:
    if resets < MIN_RESETS:
        raise ValueError(f"--resets must be at least {MIN_RESETS}, got {resets}: fewer resets cannot give a trustworthy noise estimate")
    if resets > qualstats.MAX_DF:
        raise ValueError(f"--resets must be at most {qualstats.MAX_DF}, got {resets}")
    if windows < 2 or settle_windows < 0 or skip_windows < 0:
        raise ValueError(f"need at least 2 windows per segment and no negative settle or skip, got windows {windows}, settle {settle_windows}, skip {skip_windows}")
    goal = scenario.task.goal
    state = EpisodeState(scenario.task)
    fix = [Change(**f) for f in scenario.reference_fix]
    fix_source = "reference_fix"
    skipped: list[str] = []
    if scenario.kind == "improve" and not fix and improve_fix:
        fix_source = "expert profile"
        for c in improve_fix:
            spec = catalog.get(c.knob)
            reasons = [f"unknown knob {c.knob}"] if spec is None else check_value(spec, c, state)
            if reasons:
                skipped.extend(f"{c.knob} on {c.target}: {r}" for r in reasons)
            else:
                fix.append(c)
    problems: list[str] = []
    knobs: dict[str, KnobSpec] = {}
    for c in fix:
        spec = catalog.get(c.knob)
        if spec is None:
            problems.append(f"unknown knob {c.knob}")
            continue
        knobs[c.knob] = spec
        problems.extend(check_value(spec, c, state))
    has_fix = bool(fix) and not problems

    plan = [("clean", "clean", 0), ("settle_faulted", "settle", settle_windows), ("faulted", "faulted", 0)]
    if has_fix:
        plan += [("settle_fixed", "settle", settle_windows), ("fixed", "fixed", 0)]
    plan += [("settle_clean_end", "settle", settle_windows), ("clean_end", "clean", 0)]

    records: list[dict[str, Any]] = []
    restored: list[list[dict[str, Any]]] = []
    undone: list[bool] = []
    seen_ids: set[str] = set()
    for r in range(1, resets + 1):
        backend = start_reset()
        seen_ids.add(testbed_id_of(backend))
        skip_post_reset(backend, skip_windows)
        clean_values: list[Change] = []
        for segment, condition, count in plan:
            if segment == "settle_faulted":
                clean_values = [Change(knob=c.knob, target=c.target, value=backend.read_knob(knobs[c.knob], c.target)) for c in fix if c.knob in knobs]
                inject(backend)
            elif segment == "settle_fixed":
                _apply(backend, knobs, fix)
            elif segment == "settle_clean_end":
                undone.append(undo(backend))
                _apply(backend, knobs, clean_values)
                restored.append([c.model_dump() for c in clean_values])
            dropped = drop_backlog(backend) if condition == "settle" else 0
            measured = [backend.measure_window() for _ in range(count or windows)]
            records.append({"reset": r, "segment": segment, "condition": condition, "backlog_dropped": dropped, "windows": measured})

    scored = [x for x in records if x["condition"] != "settle"]
    _, statistic = _run_values([x["windows"] for x in scored], goal)
    per_reset: list[dict[str, float]] = [{} for _ in range(resets)]
    positions: list[dict[str, float]] = [{} for _ in range(resets)]
    log: list[dict[str, Any]] = []
    for x in records:
        value = None if x["condition"] == "settle" else _segment_value(x["windows"], goal, statistic)
        if value is not None:
            per_reset[x["reset"] - 1][x["segment"]] = value
            positions[x["reset"] - 1][x["segment"]] = fmean(w.window for w in x["windows"])
        log.append({
            "reset": x["reset"],
            "segment": x["segment"],
            "condition": x["condition"],
            "value": _round(value, 2),
            "backlog_dropped": x["backlog_dropped"],
            "window_numbers": [x["windows"][0].window, x["windows"][-1].window] if x["windows"] else None,
            "windows": [w.model_dump(exclude_none=True) for w in x["windows"]],
        })

    if len(seen_ids) != 1:
        raise ValueError(f"the resets of one qualification came from different testbeds: {sorted(seen_ids)}")
    (testbed_id,) = seen_ids
    floor_pct = noise_floor(scenario.task, testbed_id)
    detrend = bool(undone) and all(undone)
    stats = qualstats.analyze_within_reset(
        per_reset, goal.direction, floor_pct, MIN_SIGNAL_TO_NOISE, MIN_RECOVERY, positions if detrend else None,
    )
    if detrend:
        detrend_note = "each reset detrended by its own clean to clean_end change, over the segments' mean window numbers"
    elif not any(undone):
        detrend_note = "not detrended: this scenario has no undo step, so clean_end may hold the injector's load and cannot measure drift"
    else:
        detrend_note = f"not detrended: the undo step ran in only {sum(undone)} of {len(undone)} resets"
    reference = [p["clean"] for p in per_reset]
    base = fmean(reference)
    faulted = fmean(p["faulted"] for p in per_reset)
    fixed = fmean(p["fixed"] for p in per_reset) if has_fix else None
    gain = qualstats.gain_within_reset(per_reset, goal.direction, stats["noise_used"], MIN_SIGNAL_TO_NOISE) if has_fix else None
    qualified, kind_rule = _kind_verdict(scenario, stats, gain, has_fix)
    miss_windows = sum(1 for x in scored for w in x["windows"] if any(t.misses for t in w.tenants.values()))
    if miss_windows:
        qualified = False
        kind_rule = f"{kind_rule}; not qualified: {miss_windows} measured window(s) had cache misses, so the latency is not a real measurement"
    fairness = None
    if has_fix:
        by_segment = {(x["reset"], x["segment"]): x["windows"] for x in records}
        fairness = fix_fairness(scenario, [(by_segment[r, "faulted"], by_segment[r, "fixed"]) for r in range(1, resets + 1)])
        if not fairness["fair"]:
            qualified = False
            kind_rule = (
                f"{kind_rule}; not qualified: the fix itself breaks the fairness rules every tuner is held to (guard stopped it in "
                f"{fairness['guard_trips']} of {resets} resets, over the limit on average: {', '.join(fairness['over_fairness_limit']) or 'none'}), so no tuner could commit it"
            )
    perm = stats["permutation_p"]
    interval = stats["recovery_fieller_ci"]
    numbers = [w.window for x in records for w in x["windows"]]
    return {
        "scenario_id": scenario.task.scenario_id,
        "testbed_id": testbed_id,
        "goal": f"{goal.tenant}.{goal.metric} ({goal.direction})",
        "clean_mean": round(base, 2),
        "clean_reset_means": [round(m, 2) for m in reference],
        "faulted_mean": round(faulted, 2),
        "fixed_mean": _round(fixed, 2),
        "loss_pct": round(harm_pct(faulted, base, goal.direction), 2),
        "recovery": _round(stats["recovery"], 3),
        "reference_fix_problems": problems,
        "kind": scenario.kind,
        "fix_source": fix_source,
        "fix_skipped": skipped,
        "qualified": qualified,
        "kind_rule": kind_rule,
        "miss_windows": miss_windows,
        "fix_fairness": fairness,
        "gain_log_mean": None if gain is None else round(gain["gain_log_mean"], 4),
        "gain_lcb": None if gain is None else round(gain["gain_lcb"], 4),
        "improve_ok": None if gain is None else gain["improve_ok"],
        "rule": (
            f"within-reset design (docs/decisions.md entry 7): every reset measures clean, faulted, fixed and a final clean segment, and only "
            f"per-reset differences are pooled over {resets} resets. screening rule: the one-sided 95% lower bound of the mean per-reset log loss "
            f"against the reset's first clean segment is at least {MIN_SIGNAL_TO_NOISE} x the noise "
            f"(the larger of the within-reset SD between the two clean segments and log(1 + {floor_pct}%)). "
            f"recovery: a one-sided 95% t-test that the mean per-reset contrast (faulted - fixed) - {MIN_RECOVERY} x (faulted - clean) "
            f"is above zero. Both must pass. The final clean segment restores only the reference-fix knobs and feeds the noise and the drift, not the reference"
        ),
        "statistic": statistic,
        "design": {
            "design": "within_reset",
            "resets": resets,
            "attempt": attempt,
            "workloads": list(scenario.workloads),
            "segments": [s for s, _, _ in plan],
            "windows": windows,
            "settle_windows": settle_windows,
            "skip_windows": skip_windows,
            "dropped_windows": DROPPED_WINDOWS,
            "measured_window_numbers": [min(numbers), max(numbers)] if numbers else None,
            "clean_end_restores": restored,
            "undo_ran": undone,
            "segment_positions": [{k: round(v, 2) for k, v in p.items()} for p in positions],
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
        "loss_ucb": round(stats["loss_ucb"], 4),
        "detrended": stats["detrended"],
        "detrend_note": detrend_note,
        "drift_log_mean": round(stats["drift_log_mean"], 4),
        "drift_log_ci": [round(x, 4) for x in stats["drift_log_ci"]],
        "recovery_contrast_mean": _round(stats["recovery_contrast_mean"], 2),
        "recovery_contrast_lcb": _round(stats["recovery_contrast_lcb"], 2),
        "recovery_fieller_ci": None if interval is None else [round(x, 3) for x in interval],
        "permutation_p": {"loss": _round(perm["loss"], 4), "recovery": _round(perm["recovery"], 4)},
    }


def fix_fairness(scenario: Scenario, pairs: list[tuple[list[WindowMetrics], list[WindowMetrics]]]) -> dict[str, Any]:
    task = scenario.task
    goal = f"{task.goal.tenant}.{task.goal.metric}"
    trips = 0
    losses: dict[str, list[float]] = {}
    for faulted, fixed in pairs:
        watches = watches_for(task, faulted)
        before, after = baseline_means(faulted, watches), baseline_means(fixed, watches)
        streak: dict[Watch, tuple[int, int]] = {}
        floor = miss_floor(faulted)
        hits = [check_window(w, before, task.guard_max_harm_pct, streak, WINDOWS_IN_A_ROW, floor) for w in fixed]
        trips += any(hits)
        for w in before:
            name = f"{w.tenant}.{w.metric}"
            if name != goal and w in after:
                losses.setdefault(name, []).append(harm_pct(after[w], before[w], w.direction))
    mean_loss = {name: round(fmean(v), 2) for name, v in sorted(losses.items())}
    unfair = [name for name, loss in mean_loss.items() if loss > task.fairness_max_loss_pct]
    return {"fair": 2 * trips <= len(pairs) and not unfair, "guard_trips": trips, "resets": len(pairs), "mean_loss_pct": mean_loss, "over_fairness_limit": unfair}


def _kind_verdict(scenario: Scenario, stats: dict[str, Any], gain: dict[str, Any] | None, has_fix: bool) -> tuple[bool, str]:
    if scenario.kind in ("diagnose", "tradeoff"):
        return bool(stats["signal_ok"] and stats["fix_ok"]), "diagnose and tradeoff (decision 7): the signal test and the recovery test must both pass"
    if scenario.kind == "improve":
        rule = (
            f"improve (decision 22): the fix is the scenario's reference_fix, or the expert profile when it has none. The one-sided 95% "
            f"lower bound of the mean per-reset log gain, fixed against the faulted segment just before it, must be at least "
            f"{MIN_SIGNAL_TO_NOISE} x the noise used by the signal test"
        )
        return bool(has_fix and gain is not None and gain["improve_ok"]), rule
    if scenario.true_cause == "none":
        rule = (
            f"do_nothing, healthy (decision 22): the within-reset noise must be at most the testbed floor, so a harmful change would show, "
            f"and the one-sided 95% upper bound of the mean per-reset log loss (scenario segment against clean) must be below "
            f"{MIN_SIGNAL_TO_NOISE} x the noise used by the signal test, so the scenario itself does no detectable harm"
        )
        return bool(stats["noise_log_sd"] <= stats["noise_floor_log"] and stats["no_harm_ok"]), rule
    rule = "do_nothing, outside tuning (decision 22): the signal test alone; there is no fix test, since by design no setting fixes it"
    return bool(stats["signal_ok"]), rule


def scripted_within_reset(scenario: Scenario, catalog: Catalog, start: Callable[[Scenario], Backend]) -> tuple[Callable[[], Backend], Callable[[Backend], None]]:
    fix = [Change(**f) for f in scenario.reference_fix]
    knobs = {c.knob: spec for c in fix if (spec := catalog.get(c.knob)) is not None}
    fix = [c for c in fix if c.knob in knobs]
    faulted: list[Change] = []

    def start_reset() -> Backend:
        backend = start(scenario)
        faulted[:] = [Change(knob=c.knob, target=c.target, value=backend.read_knob(knobs[c.knob], c.target)) for c in fix]
        _apply(backend, knobs, fix)
        return backend

    def inject(backend: Backend) -> None:
        _apply(backend, knobs, faulted)

    return start_reset, inject
