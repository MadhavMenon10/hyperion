from pathlib import Path
from typing import Any

from hyperion.backend import Backend
from hyperion.backend.replay import RecordingBackend
from hyperion.catalog import Catalog
from hyperion.models import metric_value
from hyperion.scenario import Scenario
from hyperion.stats import judge
from hyperion.testbeds import noise_floor

AA_KNOBS = (("vcpu_pin", "t2"), ("halt_poll_ns", "host"), ("net_busy_poll", "t1"))
AA_ARMS = ("old", "new", "new", "old")


def _aa_piece(rec: RecordingBackend, catalog: Catalog, scenario: Scenario, index: int, when: str, knob: str, target: str, block_windows: int) -> dict[str, Any]:
    goal = scenario.task.goal
    spec = catalog.get(knob)
    value = rec.read_knob(spec, target)
    arms: dict[str, list[int]] = {"old": [], "new": []}
    series: dict[str, list[float]] = {"old": [], "new": []}
    applied = "old"
    for arm in AA_ARMS:
        if arm != applied:
            rec.write_knob(spec, target, value)
            applied = arm
        for _ in range(block_windows):
            w = rec.measure_window()
            arms[arm].append(w.window)
            v = metric_value(w, goal.tenant, goal.metric)
            if v is not None:
                series[arm].append(v)
    verdict = None
    if len(series["old"]) > 1 and len(series["new"]) > 1:
        verdict = judge(series["old"], series["new"], goal.direction, noise_floor(scenario.task, rec.testbed_id)).model_dump()
    return {"piece": index, "when": when, "knob": knob, "target": target, "value": value, "windows": arms, "current_verdict": verdict}


def record_calibration(
    backend: Backend,
    catalog: Catalog,
    scenario: Scenario,
    out: Path,
    idle_windows: int = 500,
    aa_pieces: int = 6,
    block_windows: int = 3,
    skip_windows: int = 20,
    baseline_windows: int = 12,
    knobs: tuple[tuple[str, str], ...] = AA_KNOBS,
) -> dict[str, Any]:
    if min(idle_windows, aa_pieces, skip_windows, baseline_windows) < 0 or block_windows < 1:
        raise ValueError("window and piece counts must be 0 or more, and blocks at least 1 window")
    if out.exists():
        out.unlink()
    skipped = [backend.measure_window().window for _ in range(skip_windows)]
    rec = RecordingBackend(backend, out)
    baseline = [rec.measure_window().window for _ in range(baseline_windows)]
    early = aa_pieces // 2
    pieces = []
    for i in range(aa_pieces):
        if i == early:
            idle = [rec.measure_window().window for _ in range(idle_windows)]
        knob, target = knobs[i % len(knobs)]
        pieces.append(_aa_piece(rec, catalog, scenario, i + 1, "early" if i < early else "late", knob, target, block_windows))
    if aa_pieces == 0:
        idle = [rec.measure_window().window for _ in range(idle_windows)]
    goal = scenario.task.goal

    def span(ws: list[int]) -> dict[str, Any]:
        return {"count": len(ws), "first": ws[0] if ws else None, "last": ws[-1] if ws else None}

    return {
        "scenario_id": scenario.task.scenario_id,
        "testbed_id": rec.testbed_id,
        "goal": f"{goal.tenant}.{goal.metric} ({goal.direction})",
        "out": str(out),
        "skipped_windows": span(skipped),
        "baseline_windows": span(baseline),
        "idle_windows": span(idle),
        "aa_pieces": pieces,
        "aa_improved": sum(1 for p in pieces if p["current_verdict"] and p["current_verdict"]["outcome"] == "improved"),
        "aa_worse": sum(1 for p in pieces if p["current_verdict"] and p["current_verdict"]["outcome"] == "worse"),
    }
