import random
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from hyperion.models import (
    HostMetrics,
    KnobSpec,
    KnobValue,
    TenantMetrics,
    WindowMetrics,
)


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    knob: str
    target: str
    value: KnobValue
    negate: bool = False


class Effect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    when: list[Condition]
    then: dict[str, float]


class ScriptedSystem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    knobs: dict[str, dict[str, KnobValue]]
    tenants: dict[str, dict[str, float]]
    host: dict[str, float]
    noise_pct: float = 1.0
    effects: list[Effect] = Field(default_factory=list)
    probes: dict[str, dict[str, dict[str, Any]]] = Field(default_factory=dict)
    topology: dict[str, Any] = Field(default_factory=dict)
    seed: int = 7


class ScriptedBackend:
    testbed_id = "scripted"

    def __init__(self, system: ScriptedSystem):
        self.system = system
        self.values: dict[tuple[str, str], KnobValue] = {}
        for knob, per_target in system.knobs.items():
            for target, value in per_target.items():
                self.values[(knob, target)] = value
        self.rng = random.Random(system.seed)
        self.window = 0
        self.writes: list[tuple[str, str, KnobValue]] = []
        self.restarts: list[tuple[str, str]] = []

    def _holds(self, cond: Condition) -> bool:
        match = self.values.get((cond.knob, cond.target)) == cond.value
        return not match if cond.negate else match

    def _multipliers(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for eff in self.system.effects:
            if all(self._holds(c) for c in eff.when):
                for key, factor in eff.then.items():
                    out[key] = out.get(key, 1.0) * factor
        return out

    def _noisy(self, value: float) -> float:
        return value * (1.0 + self.rng.gauss(0.0, self.system.noise_pct / 100.0))

    def measure_window(self) -> WindowMetrics:
        mult = self._multipliers()
        tenants = {}
        for name, metrics in self.system.tenants.items():
            vals = {m: self._noisy(v * mult.get(f"{name}.{m}", 1.0)) for m, v in metrics.items()}
            tenants[name] = TenantMetrics(**vals)
        host = {m: self._noisy(v * mult.get(f"host.{m}", 1.0)) for m, v in self.system.host.items()}
        self.window += 1
        return WindowMetrics(window=self.window, tenants=tenants, host=HostMetrics(**host))

    def run_probe(self, probe: str, target: str) -> dict[str, Any]:
        found = self.system.probes.get(probe, {}).get(target)
        if found is None:
            return {"note": f"no {probe} data for {target}"}
        return dict(found)

    def read_knob(self, spec: KnobSpec, target: str) -> KnobValue:
        key = (spec.name, target)
        if key not in self.values:
            raise KeyError(f"{spec.name} has no value for {target} on this backend")
        return self.values[key]

    def write_knob(self, spec: KnobSpec, target: str, value: KnobValue) -> None:
        self.values[(spec.name, target)] = value
        self.writes.append((spec.name, target, value))

    def restart(self, target: str, kind: str) -> None:
        self.restarts.append((target, kind))

    def topology(self) -> dict[str, Any]:
        return dict(self.system.topology)
