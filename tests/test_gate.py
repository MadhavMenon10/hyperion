import pytest

from hyperion.gate import check_change_set, check_step, parse_cpuset
from hyperion.models import Change, ChangeSet, Prediction


def make(changes, hypothesis="H1", evidence=("E1",)):
    return ChangeSet(
        changes=[Change(**c) for c in changes],
        hypothesis_id=hypothesis,
        evidence_ids=list(evidence),
        prediction=Prediction(tenant="t1", metric="p99_us", expected="improve"),
        rationale="test",
    )


def test_valid_pin_passes(catalog, state):
    cs = make([{"knob": "vcpu_pin", "target": "t1", "value": "1-2"}])
    assert check_change_set(cs, catalog, state, {}).ok


def test_unknown_knob_refused(catalog, state):
    cs = make([{"knob": "cpu_online", "target": "host", "value": "0"}])
    res = check_change_set(cs, catalog, state, {})
    assert not res.ok
    assert any("denied" in r for r in res.reasons)


def test_knob_outside_catalog_refused(catalog, state):
    cs = make([{"knob": "kernel_panic_on_oops", "target": "host", "value": 1}])
    res = check_change_set(cs, catalog, state, {})
    assert any("not in the knob catalog" in r for r in res.reasons)


def test_reserved_cpu_refused(catalog, state):
    cs = make([{"knob": "vcpu_pin", "target": "t1", "value": "0-1"}])
    res = check_change_set(cs, catalog, state, {})
    assert any("reserved" in r for r in res.reasons)


def test_irq_affinity_may_use_cpu0(catalog, state):
    cs = make([{"knob": "host_irq_affinity", "target": "host", "value": "0"}])
    assert check_change_set(cs, catalog, state, {}).ok


def test_nonexistent_cpu_refused(catalog, state):
    cs = make([{"knob": "vcpu_pin", "target": "t1", "value": "3-7"}])
    res = check_change_set(cs, catalog, state, {})
    assert any("do not exist" in r for r in res.reasons)


def test_guest_cpuset_uses_guest_vcpus(catalog, state):
    ok = make([{"knob": "guest_irq_affinity", "target": "t1", "value": "0"}])
    bad = make([{"knob": "guest_irq_affinity", "target": "t2", "value": "1"}])
    assert check_change_set(ok, catalog, state, {}).ok
    assert not check_change_set(bad, catalog, state, {}).ok


def test_range_and_type(catalog, state):
    out = make([{"knob": "halt_poll_ns", "target": "host", "value": 900000}])
    typ = make([{"knob": "halt_poll_ns", "target": "host", "value": "fast"}])
    assert not check_change_set(out, catalog, state, {}).ok
    assert not check_change_set(typ, catalog, state, {}).ok


def test_enum_choice(catalog, state):
    cs = make([{"knob": "host_thp_enabled", "target": "host", "value": "sometimes"}])
    assert not check_change_set(cs, catalog, state, {}).ok


def test_step_limit(catalog, state):
    current = {("vm_dirty_ratio", "t1"): 20}
    big = make([{"knob": "vm_dirty_ratio", "target": "t1", "value": 60}])
    small = make([{"knob": "vm_dirty_ratio", "target": "t1", "value": 28}])
    assert not check_change_set(big, catalog, state, current).ok
    assert check_change_set(small, catalog, state, current).ok


def test_step_from_zero_uses_absolute_limit(catalog):
    spec = catalog.get("halt_poll_ns")
    assert check_step(spec, 0, 50000) == []
    assert check_step(spec, 0, 400000) != []


def test_wrong_target_kind(catalog, state):
    host_on_vm = make([{"knob": "halt_poll_ns", "target": "t1", "value": 1000}])
    vm_unknown = make([{"knob": "vcpu_pin", "target": "t9", "value": "1"}])
    assert not check_change_set(host_on_vm, catalog, state, {}).ok
    assert not check_change_set(vm_unknown, catalog, state, {}).ok


def test_too_many_changes(catalog, state):
    cs = make([
        {"knob": "net_busy_poll", "target": "t1", "value": 10},
        {"knob": "net_busy_read", "target": "t1", "value": 10},
        {"knob": "vm_dirty_ratio", "target": "t1", "value": 10},
        {"knob": "guest_swappiness", "target": "t1", "value": 10},
    ])
    assert not check_change_set(cs, catalog, state, {}).ok


def test_duplicate_change(catalog, state):
    cs = make([
        {"knob": "net_busy_poll", "target": "t1", "value": 10},
        {"knob": "net_busy_poll", "target": "t1", "value": 20},
    ])
    assert not check_change_set(cs, catalog, state, {}).ok


def test_evidence_and_hypothesis_must_exist(catalog, state):
    cs = make([{"knob": "net_busy_poll", "target": "t1", "value": 10}], hypothesis="H9", evidence=("E7",))
    res = check_change_set(cs, catalog, state, {})
    assert any("evidence" in r for r in res.reasons)
    assert any("hypothesis" in r for r in res.reasons)


def test_layer_restriction(catalog, state):
    state.task.allowed_layers = ["guest"]
    cs = make([{"knob": "halt_poll_ns", "target": "host", "value": 1000}])
    assert not check_change_set(cs, catalog, state, {}).ok


def test_restart_knobs_need_restart_path(catalog, state):
    cs = make([{"knob": "hugepage_backing", "target": "t1", "value": "on"}])
    assert not check_change_set(cs, catalog, state, {}).ok
    assert check_change_set(cs, catalog, state, {}, allow_restart=True).ok
    live = make([{"knob": "net_busy_poll", "target": "t1", "value": 10}])
    assert not check_change_set(live, catalog, state, {}, allow_restart=True).ok


@pytest.mark.parametrize("text,expected", [("1", [1]), ("1-3", [1, 2, 3]), ("1,3", [1, 3]), (" 2 , 1 ", [1, 2])])
def test_parse_cpuset(text, expected):
    assert parse_cpuset(text) == expected


@pytest.mark.parametrize("text", ["", "a", "3-1", "-1"])
def test_parse_cpuset_rejects(text):
    with pytest.raises(ValueError):
        parse_cpuset(text)


def test_vhost_pin_outside_emulator_pin_refused(catalog, state):
    current = {("emulator_pin", "t2"): "3", ("vhost_pin", "t2"): "3"}
    res = check_change_set(make([{"knob": "vhost_pin", "target": "t2", "value": "2"}]), catalog, state, current)
    assert any("inside its emulator_pin" in r for r in res.reasons)


def test_vhost_pin_allowed_when_emulator_pin_widens_with_it(catalog, state):
    current = {("emulator_pin", "t2"): "3", ("vhost_pin", "t2"): "3"}
    cs = make([{"knob": "emulator_pin", "target": "t2", "value": "2-3"}, {"knob": "vhost_pin", "target": "t2", "value": "2"}])
    assert check_change_set(cs, catalog, state, current).ok


def test_narrowing_emulator_pin_below_vhost_pin_refused(catalog, state):
    current = {("emulator_pin", "t2"): "1-3", ("vhost_pin", "t2"): "1"}
    res = check_change_set(make([{"knob": "emulator_pin", "target": "t2", "value": "2"}]), catalog, state, current)
    assert any("inside its emulator_pin" in r for r in res.reasons)


def test_change_cap_applies_to_every_caller(catalog, state):
    from hyperion.gate import check_changes_safety

    changes = [Change(knob="net_busy_poll", target=t, value=25) for t in ("t1", "t2", "t3")]
    changes.append(Change(knob="halt_poll_ns", target="host", value=100000))
    reasons, _ = check_changes_safety(changes, catalog, state, {})
    assert any("1 to 3 knobs, got 4" in r for r in reasons)
