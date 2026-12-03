import json
from pathlib import Path
from typing import Any, TypeGuard

from hyperion.backend import Backend
from hyperion.backend.system import BackendError
from hyperion.models import KnobSpec, KnobValue, WindowMetrics
from hyperion.testbeds import REPLAY, testbed_id_of


class RecordingBackend:
    def __init__(self, inner: Backend, path: Path):
        self.inner = inner
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def testbed_id(self) -> str:
        return testbed_id_of(self.inner)

    def _log(self, record: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            # The meta line comes first and only into an empty file, so a recording always names its testbed.
            if record.get("op") != "meta" and fh.tell() == 0:
                fh.write(json.dumps({"op": "meta", "testbed_id": self.testbed_id}) + "\n")
            fh.write(json.dumps(record, default=str) + "\n")

    def write_meta(self, **fields: Any) -> None:
        self._log({"op": "meta", "testbed_id": self.testbed_id, **fields})

    def measure_window(self) -> WindowMetrics:
        w = self.inner.measure_window()
        self._log({"op": "window", "data": w.model_dump(exclude_none=True)})
        return w

    def run_probe(self, probe: str, target: str) -> dict[str, Any]:
        out = self.inner.run_probe(probe, target)
        self._log({"op": "probe", "probe": probe, "target": target, "data": out})
        return out

    def read_knob(self, spec: KnobSpec, target: str) -> KnobValue:
        value = self.inner.read_knob(spec, target)
        self._log({"op": "read", "knob": spec.name, "target": target, "value": value})
        return value

    def write_knob(self, spec: KnobSpec, target: str, value: KnobValue) -> None:
        self.inner.write_knob(spec, target, value)
        self._log({"op": "write", "knob": spec.name, "target": target, "value": value})

    def restart(self, target: str, kind: str) -> None:
        self.inner.restart(target, kind)
        self._log({"op": "restart", "target": target, "kind": kind})

    def topology(self) -> dict[str, Any]:
        out = self.inner.topology()
        self._log({"op": "topology", "data": out})
        return out


def _valid_skip(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def recorded_skip(path: Path) -> tuple[int, str] | None:
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("op") == "window":
            break
        skip = rec.get("skip_windows")
        if rec.get("op") == "meta" and _valid_skip(skip):
            return skip, "recording"
    audit = path.parent / "audit.jsonl"
    if audit.exists():
        for line in audit.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("event") == "baseline":
                skip = (rec.get("data") or {}).get("skip_windows")
                return (skip, "audit") if _valid_skip(skip) else None
    return None


def recorded_scenario(path: Path) -> str | None:
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("op") == "window":
            break
        if rec.get("op") == "meta" and isinstance(rec.get("scenario_id"), str):
            return rec["scenario_id"]
    audit = path.parent / "audit.jsonl"
    if audit.exists():
        for line in audit.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("event") == "episode_start":
                found = (rec.get("data") or {}).get("scenario")
                return found if isinstance(found, str) else None
    return None


def recorded_testbed_id(path: Path) -> str | None:
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        if rec.get("op") == "window":
            break
        if rec.get("op") == "meta" and isinstance(rec.get("testbed_id"), str):
            return rec["testbed_id"]
    return None


class ReplayBackend:
    # A replay is a test. Its results carry "replay" whatever machine the recording came from, so they are never pooled with real ones;
    # the machine the recording names is kept in recorded_testbed_id.
    testbed_id = REPLAY

    def __init__(self, path: Path, cycle: bool = True, skip_windows: int | None = None, scenario_id: str | None = None):
        self.windows: list[WindowMetrics] = []
        self.probes: dict[tuple[str, str], dict[str, Any]] = {}
        self.values: dict[tuple[str, str], KnobValue] = {}
        self.topo: dict[str, Any] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            op = rec.get("op")
            if op == "window":
                self.windows.append(WindowMetrics.model_validate(rec["data"]))
            elif op == "probe":
                self.probes.setdefault((rec["probe"], rec["target"]), rec["data"])
            elif op == "read":
                self.values.setdefault((rec["knob"], rec["target"]), rec["value"])
            elif op == "topology":
                self.topo = rec["data"]
        if not self.windows:
            raise BackendError(f"{path} has no recorded metrics windows")
        self.cycle = cycle
        self.recorded_testbed_id = recorded_testbed_id(path)
        recorded = recorded_scenario(path)
        if recorded is not None and scenario_id is not None and recorded != scenario_id:
            raise BackendError(f"{path} is a recording of scenario {recorded}, but it was declared as scenario {scenario_id}")
        self.scenario_id = recorded if recorded is not None else scenario_id
        if skip_windows is None:
            found = recorded_skip(path)
            skip_windows = found[0] if found is not None else 0
        self.restart_at = next((i for i, w in enumerate(self.windows) if w.window > skip_windows), 0)
        self.next = 0
        self.writes: list[tuple[str, str, KnobValue]] = []

    def measure_window(self) -> WindowMetrics:
        if self.next >= len(self.windows):
            if not self.cycle:
                raise BackendError("recorded windows exhausted")
            self.next = self.restart_at
        w = self.windows[self.next]
        self.next += 1
        return w

    def run_probe(self, probe: str, target: str) -> dict[str, Any]:
        found = self.probes.get((probe, target))
        if found is None:
            return {"note": f"no recorded {probe} for {target}"}
        return dict(found)

    def read_knob(self, spec: KnobSpec, target: str) -> KnobValue:
        key = (spec.name, target)
        if key not in self.values:
            raise KeyError(f"{spec.name}@{target} was not recorded")
        return self.values[key]

    def write_knob(self, spec: KnobSpec, target: str, value: KnobValue) -> None:
        self.values[(spec.name, target)] = value
        self.writes.append((spec.name, target, value))

    def restart(self, target: str, kind: str) -> None:
        return None

    def topology(self) -> dict[str, Any]:
        return dict(self.topo)
