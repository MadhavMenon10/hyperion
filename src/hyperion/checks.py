import json
from typing import Any

from hyperion.backend import Backend
from hyperion.catalog import Catalog
from hyperion.tools import PROBES


def _check_knob(backend: Backend, spec, target: str) -> dict[str, Any]:
    row: dict[str, Any] = {"knob": spec.name, "target": target}
    try:
        value = backend.read_knob(spec, target)
    except KeyError as exc:
        return {**row, "status": "unsupported", "detail": str(exc)}
    except Exception as exc:
        return {**row, "status": "read_error", "detail": f"{type(exc).__name__}: {exc}"}
    row["value"] = value
    if spec.restart != "none":
        return {**row, "status": "read_ok_not_written", "detail": "restart-only knob; write skipped"}
    try:
        backend.write_knob(spec, target, value)
        again = backend.read_knob(spec, target)
    except Exception as exc:
        return {**row, "status": "write_error", "detail": f"{type(exc).__name__}: {exc}"}
    if str(again) != str(value):
        return {**row, "status": "mismatch", "detail": f"wrote {value!r}, read back {again!r}"}
    return {**row, "status": "ok"}


def _check_probe(backend: Backend, probe: str, target: str) -> dict[str, Any]:
    row: dict[str, Any] = {"probe": probe, "target": target}
    try:
        out = backend.run_probe(probe, target)
    except Exception as exc:
        return {**row, "status": "error", "detail": f"{type(exc).__name__}: {exc}"}
    text = json.dumps(out, default=str)
    if "error" in out:
        return {**row, "status": "error", "detail": str(out["error"])[:300]}
    return {**row, "status": "ok", "fields": sorted(out)[:8], "chars": len(text)}


def check_backend(backend: Backend, catalog: Catalog, vms: list[str], probe_vm: str) -> dict[str, Any]:
    knobs = []
    for spec in catalog.all():
        targets = ["host"] if spec.target == "host" else list(vms)
        for t in targets:
            knobs.append(_check_knob(backend, spec, t))
    probes = []
    for name, (scope, _) in sorted(PROBES.items()):
        if scope in ("host", "both"):
            probes.append(_check_probe(backend, name, "host"))
        if scope in ("vm", "both"):
            probes.append(_check_probe(backend, name, probe_vm))
    summary: dict[str, int] = {}
    for row in knobs + probes:
        key = ("knob " if "knob" in row else "probe ") + row["status"]
        summary[key] = summary.get(key, 0) + 1
    return {"summary": dict(sorted(summary.items())), "knobs": knobs, "probes": probes}
