from pathlib import Path
from typing import Any

from hyperion.backend import Backend
from hyperion.backend.replay import RecordingBackend
from hyperion.catalog import Catalog
from hyperion.scenario import Scenario
from hyperion.tools import PROBES


def snapshot_evidence(backend: Backend, catalog: Catalog, scenario: Scenario, out: Path, windows: int = 12) -> dict[str, Any]:
    if out.exists():
        out.unlink()
    rec = RecordingBackend(backend, out)
    vms = sorted(scenario.task.tenants)
    counts = {"windows": 0, "probes": 0, "probe_errors": 0, "knobs": 0, "knob_errors": 0}
    for _ in range(windows):
        rec.measure_window()
        counts["windows"] += 1
    for name, (scope, _) in sorted(PROBES.items()):
        targets = (["host"] if scope in ("host", "both") else []) + (vms if scope in ("vm", "both") else [])
        for t in targets:
            try:
                rec.run_probe(name, t)
                counts["probes"] += 1
            except Exception:
                counts["probe_errors"] += 1
    for spec in catalog.all():
        for t in ["host"] if spec.target == "host" else vms:
            try:
                rec.read_knob(spec, t)
                counts["knobs"] += 1
            except Exception:
                counts["knob_errors"] += 1
    try:
        rec.topology()
    except Exception:
        counts["topology_error"] = 1
    return {"scenario_id": scenario.task.scenario_id, "out": str(out), "bytes": out.stat().st_size, **counts}
