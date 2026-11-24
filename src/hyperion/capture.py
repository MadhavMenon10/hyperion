from typing import Any

from hyperion.backend import Backend
from hyperion.backend.system import BackendError
from hyperion.catalog import Catalog


def capture_profile(backend: Backend, catalog: Catalog, vms: list[str]) -> tuple[dict[str, Any], list[str]]:
    values: dict[str, Any] = {}
    skipped: list[str] = []
    for spec in catalog.all():
        if spec.restart != "none":
            skipped.append(f"{spec.name}: restart-only, not captured")
            continue
        targets = ["host"] if spec.target == "host" else list(vms)
        found: dict[str, Any] = {}
        for t in targets:
            try:
                found[t] = backend.read_knob(spec, t)
            except (KeyError, BackendError, OSError, ValueError) as exc:
                skipped.append(f"{spec.name}@{t}: {type(exc).__name__}: {exc}")
        if not found:
            continue
        if spec.target == "host":
            values[spec.name] = found["host"]
        elif len(set(map(str, found.values()))) == 1 and len(found) == len(targets):
            values[spec.name] = next(iter(found.values()))
        else:
            values[spec.name] = {"by_target": found}
    return values, skipped
