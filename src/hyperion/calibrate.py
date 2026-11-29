from pathlib import Path
from typing import Any

from hyperion.backend import Backend
from hyperion.backend.replay import RecordingBackend
from hyperion.catalog import Catalog
from hyperion.models import metric_value
from hyperion.scenario import Scenario
from hyperion.stats import judge

AA_KNOBS = (("vcpu_pin", "t2"), ("halt_poll_ns", "host"), ("net_busy_poll", "t1"))
AA_ARMS = ("old", "new", "new", "old")


def calibrate(
    backend: Backend,
    catalog: Catalog,
    scenario: Scenario,
    out: Path,
    idle_windows: int = 264,
    aa_pieces: int = 4,
    block_windows: int = 3,
    knobs: tuple[tuple[str, str], ...] = AA_KNOBS,
) -> dict[str, Any]:
    if idle_windows < 0 or aa_pieces < 0 or block_windows < 1:
        raise ValueError("idle windows and A/A pieces must be 0 or more, and blocks at least 1 window")
    if out.exists():
        out.unlink()
    rec = RecordingBackend(backend, out)
    goal = scenario.task.goal
    idle = [rec.measure_window().window for _ in range(idle_windows)]
    pieces = []
    for i in range(aa_pieces):
        knob, target = knobs[i % len(knobs)]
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
            verdict = judge(series["old"], series["new"], goal.direction, scenario.task.noise_floor_pct).model_dump()
        pieces.append({"piece": i + 1, "knob": knob, "target": target, "value": value, "windows": arms, "current_verdict": verdict})
    return {
        "scenario_id": scenario.task.scenario_id,
        "goal": f"{goal.tenant}.{goal.metric} ({goal.direction})",
        "out": str(out),
        "idle_windows": {"count": len(idle), "first": idle[0] if idle else None, "last": idle[-1] if idle else None},
        "aa_pieces": pieces,
        "aa_improved": sum(1 for p in pieces if p["current_verdict"] and p["current_verdict"]["outcome"] == "improved"),
        "aa_worse": sum(1 for p in pieces if p["current_verdict"] and p["current_verdict"]["outcome"] == "worse"),
    }
