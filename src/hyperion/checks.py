import json
import time
from collections.abc import Callable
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


def _app_threads(backend: Backend, vm: str, tries: int, sleep: Callable[[float], None]) -> tuple[int | None, str | None]:
    last = None
    for _ in range(tries):
        try:
            out = backend.run_probe("app_stats", vm)
            last = str(out["error"]) if "error" in out else None
        except Exception as exc:
            out = {}
            last = f"{type(exc).__name__}: {exc}"
        threads = (out.get("memcached") or {}).get("threads")
        if threads is not None:
            return int(threads), None
        sleep(2.0)
    return None, last


def _set_and_restart(backend: Backend, spec, vm: str, value, tries: int, sleep) -> dict[str, Any]:
    backend.write_knob(spec, vm, value)
    backend.restart(vm, spec.restart)
    threads, error = _app_threads(backend, vm, tries, sleep)
    read = backend.read_knob(spec, vm)
    row = {"value": value, "read_back": read, "service_threads": threads}
    if error:
        row["probe_error"] = error
    return row


def restart_test(
    backend: Backend,
    catalog: Catalog,
    vm: str,
    knob: str,
    value: int,
    tries: int = 15,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    spec = catalog.get(knob)
    row: dict[str, Any] = {"knob": knob, "target": vm}
    if spec is None or spec.restart == "none":
        return {**row, "status": "error", "detail": "not a restart-only knob"}
    if not (spec.minimum is None or spec.minimum <= value) or not (spec.maximum is None or value <= spec.maximum):
        return {**row, "status": "error", "detail": f"{value} is outside {spec.minimum}..{spec.maximum}"}
    try:
        old = backend.read_knob(spec, vm)
    except Exception as exc:
        return {**row, "status": "read_error", "detail": f"{type(exc).__name__}: {exc}"}
    row["old"] = old
    problems = []
    try:
        row["changed"] = _set_and_restart(backend, spec, vm, value, tries, sleep)
    except Exception as exc:
        problems.append(f"change failed: {type(exc).__name__}: {exc}")
    try:
        row["restored"] = _set_and_restart(backend, spec, vm, old, tries, sleep)
    except Exception as exc:
        problems.append(f"restore failed: {type(exc).__name__}: {exc}")
    for phase, want in (("changed", value), ("restored", old)):
        got = row.get(phase)
        if got is None:
            continue
        if str(got["read_back"]) != str(want):
            problems.append(f"{phase}: config reads {got['read_back']!r}, expected {want!r}")
        if got["service_threads"] is None:
            why = f" (last probe error: {got['probe_error']})" if got.get("probe_error") else ""
            problems.append(f"{phase}: memcached did not answer after the restart{why}")
        elif knob == "memcached_threads" and got["service_threads"] != int(want):
            problems.append(f"{phase}: memcached runs {got['service_threads']} threads, expected {want}")
    restored = row.get("restored")
    if restored is None or str(restored["read_back"]) != str(old) or restored["service_threads"] is None:
        problems.append(f"memcached on {vm} may still use the test value; run scripts/testbed/reset.sh before anything else")
    row["status"] = "ok" if not problems else "failed"
    if problems:
        row["detail"] = "; ".join(problems)
    return row
