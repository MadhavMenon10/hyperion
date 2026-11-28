from importlib import resources
from typing import Any

import yaml

from hyperion.catalog import Catalog
from hyperion.models import KnobSpec, KnobValue, Task


def load_profile(name: str) -> dict[str, Any]:
    text = resources.files("hyperion").joinpath("data/profiles.yaml").read_text(encoding="utf-8")
    profiles = yaml.safe_load(text)
    if name not in profiles:
        raise KeyError(f"unknown profile {name!r}; have {sorted(profiles)}")
    return profiles[name]


def resolve_profile(values: dict[str, Any], catalog: Catalog, task: Task) -> dict[tuple[str, str], KnobValue]:
    out: dict[tuple[str, str], KnobValue] = {}
    for knob, raw in values.items():
        spec = catalog.get(knob)
        if spec is None:
            raise KeyError(f"profile names unknown knob {knob!r}")
        if spec.layer not in task.allowed_layers:
            continue
        targets = ["host"] if spec.target == "host" else sorted(task.tenants)
        for target in targets:
            value = raw
            if isinstance(raw, dict) and "by_target" in raw:
                value = raw["by_target"].get(target)
                if value is None:
                    continue
            elif isinstance(raw, dict):
                vcpus = task.tenants[target].vcpus if target in task.tenants else 0
                value = raw["by_vcpus"].get(vcpus)
                if value is None:
                    continue
            out[(knob, target)] = value
    return out


def _cpusets(lo: int, hi: int) -> list[str]:
    sets = []
    for i in range(lo, hi + 1):
        for j in range(i, hi + 1):
            sets.append(str(i) if i == j else f"{i}-{j}")
    return sets


def candidates(spec: KnobSpec, target: str, current: KnobValue, task: Task) -> list[KnobValue]:
    if spec.kind == "enum":
        return list(spec.choices)
    if spec.kind == "cpuset":
        if spec.guest_cpus:
            return _cpusets(0, task.tenants[target].vcpus - 1)
        lo = 0 if spec.allow_reserved_cpu else max(task.reserved_cpus) + 1
        return _cpusets(lo, task.host_cpus - 1)
    if not isinstance(current, int):
        return [current]
    step = 0
    if spec.max_step_pct is not None:
        step = int(abs(current) * spec.max_step_pct / 100)
    if spec.max_step_abs is not None:
        step = max(step, spec.max_step_abs)
    values = {current, current - step, current + step, current - step // 2, current + step // 2}
    top = spec.maximum
    tenant = task.tenants.get(target)
    if spec.name == "vm_memory_mib" and tenant and tenant.max_memory_mib:
        top = min(top, tenant.max_memory_mib)
    return sorted(v for v in values if spec.minimum <= v <= top)


def search_space(catalog: Catalog, task: Task, read_current) -> dict[tuple[str, str], list[KnobValue]]:
    space: dict[tuple[str, str], list[KnobValue]] = {}
    for spec in catalog.all():
        if spec.restart != "none" or spec.layer not in task.allowed_layers:
            continue
        targets = ["host"] if spec.target == "host" else sorted(task.tenants)
        for target in targets:
            try:
                current = read_current(spec.name, target)
            except KeyError:
                continue
            options = candidates(spec, target, current, task)
            if current not in options:
                options = [current, *options]
            if len(options) > 1:
                space[(spec.name, target)] = options
    return space
