from dataclasses import dataclass, field

from hyperion.catalog import Catalog
from hyperion.models import Change, ChangeSet, KnobSpec, KnobValue
from hyperion.state import EpisodeState

MAX_CHANGES_PER_EXPERIMENT = 3
DENY_WORDS = ("online", "offline", "kill", "pause", "destroy", "partition", "mkfs", "shutdown", "reboot")


@dataclass
class GateResult:
    ok: bool
    reasons: list[str] = field(default_factory=list)


def parse_cpuset(text: str) -> list[int]:
    cpus: set[int] = set()
    if not isinstance(text, str) or not text.strip():
        raise ValueError("cpuset must be a non-empty string such as '1-2' or '1,3'")
    for part in text.split(","):
        part = part.strip()
        if "-" in part:
            lo, hi = part.split("-", 1)
            a, b = int(lo), int(hi)
            if a > b:
                raise ValueError(f"bad cpu range {part}")
            cpus.update(range(a, b + 1))
        else:
            cpus.add(int(part))
    if any(c < 0 for c in cpus):
        raise ValueError("cpu numbers must be non-negative")
    return sorted(cpus)


def check_value(spec: KnobSpec, change: Change, state: EpisodeState) -> list[str]:
    value = change.value
    if spec.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return [f"{spec.name}: value must be an integer"]
        if value < spec.minimum or value > spec.maximum:
            return [f"{spec.name}: {value} outside [{spec.minimum}, {spec.maximum}]"]
        return []
    if spec.kind == "enum":
        if value not in (spec.choices or []):
            return [f"{spec.name}: {value!r} not one of {spec.choices}"]
        return []
    try:
        cpus = parse_cpuset(value)
    except (ValueError, TypeError) as exc:
        return [f"{spec.name}: {exc}"]
    task = state.task
    if spec.guest_cpus:
        tenant = task.tenants.get(change.target)
        limit = tenant.vcpus if tenant else 0
    else:
        limit = task.host_cpus
    bad = [c for c in cpus if c >= limit]
    if bad:
        return [f"{spec.name}: cpus {bad} do not exist (have {limit})"]
    if not spec.allow_reserved_cpu and not spec.guest_cpus:
        reserved = [c for c in cpus if c in task.reserved_cpus]
        if reserved:
            return [f"{spec.name}: cpus {reserved} are reserved for the agent and load generator"]
    return []


def check_step(spec: KnobSpec, old: KnobValue | None, new: KnobValue) -> list[str]:
    if spec.kind != "int" or old is None or not isinstance(old, int) or not isinstance(new, int):
        return []
    delta = abs(new - old)
    if spec.max_step_abs is not None and delta <= spec.max_step_abs:
        return []
    if spec.max_step_pct is not None and old != 0 and delta / abs(old) * 100 <= spec.max_step_pct:
        return []
    return [f"{spec.name}: step {old} -> {new} exceeds the step limit"]


def check_changes_safety(
    changes: list[Change],
    catalog: Catalog,
    state: EpisodeState,
    current_values: dict[tuple[str, str], KnobValue],
    enforce_step: bool = True,
    max_changes: int | None = MAX_CHANGES_PER_EXPERIMENT,
) -> tuple[list[str], set[str]]:
    reasons: list[str] = []
    task = state.task
    if max_changes is not None and (not changes or len(changes) > max_changes):
        reasons.append(f"an experiment must change 1 to {max_changes} knobs, got {len(changes)}")
    seen: set[tuple[str, str]] = set()
    restart_kinds: set[str] = set()
    for change in changes:
        if any(w in change.knob.lower() for w in DENY_WORDS):
            reasons.append(f"{change.knob}: denied action")
            continue
        spec = catalog.get(change.knob)
        if spec is None:
            reasons.append(f"{change.knob}: not in the knob catalog")
            continue
        if spec.layer not in task.allowed_layers:
            reasons.append(f"{spec.name}: layer {spec.layer} is not allowed in this task")
            continue
        if spec.target == "host" and change.target != "host":
            reasons.append(f"{spec.name}: target must be 'host'")
            continue
        if spec.target == "vm" and change.target not in task.tenants:
            reasons.append(f"{spec.name}: unknown VM {change.target!r}")
            continue
        key = (spec.name, change.target)
        if key in seen:
            reasons.append(f"{spec.name}: changed twice for {change.target}")
            continue
        seen.add(key)
        reasons.extend(check_value(spec, change, state))
        tenant = task.tenants.get(change.target)
        if spec.name == "vm_memory_mib" and tenant and tenant.max_memory_mib and isinstance(change.value, int) and change.value > tenant.max_memory_mib:
            reasons.append(f"vm_memory_mib: {change.value} is above {change.target}'s maximum of {tenant.max_memory_mib} MiB")
        if enforce_step:
            reasons.extend(check_step(spec, current_values.get(key), change.value))
        if spec.restart != "none":
            restart_kinds.add(spec.restart)
    reasons.extend(check_vhost_within_emulator(changes, current_values))
    return reasons, restart_kinds


def check_vhost_within_emulator(changes: list[Change], current_values: dict[tuple[str, str], KnobValue]) -> list[str]:
    proposed = {(c.knob, c.target): c.value for c in changes}
    reasons = []
    for c in changes:
        if c.knob not in ("vhost_pin", "emulator_pin"):
            continue
        vhost = proposed.get(("vhost_pin", c.target), current_values.get(("vhost_pin", c.target)))
        emulator = proposed.get(("emulator_pin", c.target), current_values.get(("emulator_pin", c.target)))
        if vhost is None or emulator is None:
            continue
        try:
            outside = sorted(set(parse_cpuset(str(vhost))) - set(parse_cpuset(str(emulator))))
        except ValueError:
            continue
        if outside and (c.knob == "vhost_pin" or ("vhost_pin", c.target) not in proposed):
            reasons.append(
                f"vhost_pin for {c.target} ({vhost}) must stay inside its emulator_pin ({emulator}); "
                f"vhost threads live in the emulator cgroup, so CPUs {outside} would be refused. Change emulator_pin in the same experiment"
            )
    return reasons


def unknown_hypothesis(hid: str, state: EpisodeState) -> str:
    known = ", ".join(sorted(state.hypotheses)) or "none yet"
    return f"unknown hypothesis id: {hid}. Recorded ids: {known}. Call record_hypothesis first and use the id it returns"


def no_op_changes(changes: list[Change], current_values: dict[tuple[str, str], KnobValue]) -> list[str]:
    reasons = []
    for c in changes:
        current = current_values.get((c.knob, c.target))
        if current is not None and str(current) == str(c.value):
            reasons.append(f"{c.knob} on {c.target} is already {current}, so this change would do nothing")
    return reasons


def check_change_set(
    change_set: ChangeSet,
    catalog: Catalog,
    state: EpisodeState,
    current_values: dict[tuple[str, str], KnobValue],
    allow_restart: bool = False,
) -> GateResult:
    reasons: list[str] = []
    task = state.task
    if not change_set.evidence_ids:
        reasons.append("cite at least one evidence id")
    missing = state.missing_evidence(change_set.evidence_ids)
    if missing:
        reasons.append(state.unknown_evidence_message(missing))
    if change_set.hypothesis_id not in state.hypotheses:
        reasons.append(unknown_hypothesis(change_set.hypothesis_id, state))
    pred = change_set.prediction
    if pred.tenant != "host" and pred.tenant not in task.tenants:
        reasons.append(f"prediction names unknown tenant {pred.tenant}")
    safety, restart_kinds = check_changes_safety(change_set.changes, catalog, state, current_values)
    reasons.extend(safety)
    reasons.extend(no_op_changes(change_set.changes, current_values))
    if restart_kinds and not allow_restart:
        reasons.append("restart-only knobs must go through schedule_restart")
    if not restart_kinds and allow_restart:
        reasons.append("schedule_restart is only for restart-only knobs")
    return GateResult(ok=not reasons, reasons=reasons)


MIN_SCREEN_CANDIDATES = 3
MAX_SCREEN_CANDIDATES = 6
RESTART_ONLY_REFUSAL = "restart-only knobs can't be screened; use schedule_restart"


def check_screen(
    candidates: list[Change],
    hypothesis_ids: list[str],
    evidence_ids: list[str],
    rows: list[list[int]],
    catalog: Catalog,
    state: EpisodeState,
    current_values: dict[tuple[str, str], KnobValue],
) -> GateResult:
    reasons: list[str] = []
    if len(candidates) < MIN_SCREEN_CANDIDATES or len(candidates) > MAX_SCREEN_CANDIDATES:
        reasons.append(f"a screen needs {MIN_SCREEN_CANDIDATES} to {MAX_SCREEN_CANDIDATES} candidates, got {len(candidates)}")
        return GateResult(ok=False, reasons=reasons)
    if not evidence_ids:
        reasons.append("cite at least one evidence id")
    missing = state.missing_evidence(evidence_ids)
    if missing:
        reasons.append(state.unknown_evidence_message(missing))
    for hid in dict.fromkeys(hypothesis_ids):
        if hid not in state.hypotheses:
            reasons.append(unknown_hypothesis(hid, state))
    keys = [(c.knob, c.target) for c in candidates]
    for key in dict.fromkeys(k for k in keys if keys.count(k) > 1):
        reasons.append(f"{key[0]}: listed twice for {key[1]}")
    for c in candidates:
        found, restart_kinds = check_changes_safety([c], catalog, state, current_values, max_changes=None)
        reasons.extend(found)
        reasons.extend(no_op_changes([c], current_values))
        if restart_kinds:
            reasons.append(f"{c.knob}: {RESTART_ONLY_REFUSAL}")
    if reasons:
        return GateResult(ok=False, reasons=reasons)
    seen: set[tuple[int, ...]] = set()
    for row in rows:
        if tuple(row) in seen:
            continue
        seen.add(tuple(row))
        on = [c for c, flag in zip(candidates, row, strict=True) if flag]
        if len(on) < 2:
            continue
        found, _ = check_changes_safety(on, catalog, state, current_values, max_changes=None)
        label = ", ".join(f"{c.knob}@{c.target}" for c in on)
        reasons.extend(f"run with {label} on: {r}" for r in found)
    return GateResult(ok=not reasons, reasons=list(dict.fromkeys(reasons)))
