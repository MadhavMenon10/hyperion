import json
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest

from hyperion.backend.scripted import ScriptedBackend
from hyperion.budget import Limits
from hyperion.catalog import load_catalog
from hyperion.episode import Episode, EpisodeConfig
from hyperion.llm import (
    FALLBACK_BETA,
    AnthropicLlm,
    LlmError,
    RecordingLlm,
    ScriptedLlm,
)
from hyperion.models import HOST_METRICS, TENANT_METRICS
from hyperion.reviewer import REVIEW_TOOL
from hyperion.scenario import load_scenario
from hyperion.tools import TOOL_DEFS

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
SCRIPTS = ROOT / "examples" / "scripts"


def tu(i, name, inp):
    return {"type": "tool_use", "id": f"toolu_t{i}", "name": name, "input": inp}


def turn(*blocks, stop="tool_use"):
    return {"content": list(blocks), "stop_reason": stop}


def approve():
    return turn({"type": "tool_use", "id": "r", "name": "submit_review", "input": {"decision": "approve", "reasons": "ok", "requested_probe": ""}})


def reject():
    return turn({"type": "tool_use", "id": "r", "name": "submit_review", "input": {"decision": "reject", "reasons": "evidence does not support it", "requested_probe": ""}})


def opening():
    return [
        turn(tu(1, "snapshot_metrics", {})),
        turn(tu(2, "record_hypothesis", {"hypothesis_id": "", "statement": "s", "cause_class": "cpu", "status": "open", "evidence_ids": ["E1"]})),
    ]


def experiment(i, knob, target, value):
    return turn(tu(i, "propose_experiment", {
        "changes": [{"knob": knob, "target": target, "value": value}],
        "hypothesis_id": "H1",
        "evidence_ids": ["E1"],
        "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "improve"},
        "rationale": "test",
    }))


def report(i, decision="fixed", cause="cpu"):
    return turn(tu(i, "submit_report", {"decision": decision, "cause_class": cause, "summary": "done", "evidence_ids": ["E1"]}))


def build(engineer_turns, reviewer_turns, limits=None, mutate=None, tmp_path=None):
    scenario = load_scenario(SCENARIO)
    if mutate:
        mutate(scenario)
    backend = ScriptedBackend(scenario.system)
    config = EpisodeConfig(baseline_windows=6, block_windows=3, stable_windows=6, limits=limits or Limits())
    ep = Episode(
        scenario.task, backend, load_catalog(), ScriptedLlm(engineer_turns), ScriptedLlm(reviewer_turns), config, tmp_path
    )
    return ep, backend


def test_example_episode_fixes_d2(tmp_path):
    scenario = load_scenario(SCENARIO)
    backend = ScriptedBackend(scenario.system)
    ep = Episode(
        scenario.task,
        backend,
        load_catalog(),
        ScriptedLlm.from_jsonl(SCRIPTS / "d2_engineer.jsonl"),
        ScriptedLlm.from_jsonl(SCRIPTS / "d2_reviewer.jsonl"),
        EpisodeConfig(baseline_windows=6, stable_windows=6),
        tmp_path,
    )
    result = ep.run()
    assert result["status"] == "reported"
    assert result["report"]["cause_class"] == scenario.true_cause
    assert result["experiments"][0]["status"] == "committed"
    assert result["score"]["goal_vs_baseline"]["outcome"] == "improved"
    assert result["restored_on_exit"] == ["vcpu_pin@t2"]
    assert backend.values[("vcpu_pin", "t2")] == "2"
    saved = json.loads((tmp_path / "result.json").read_text())
    assert saved["status"] == "reported"
    events = [json.loads(line)["event"] for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert events[0] == "episode_start" and events[-1] == "episode_end"
    assert "verdict" in events and "commit" in events


def test_guest_text_is_wrapped_and_injected_action_is_refused(tmp_path):
    turns = [
        turn(tu(1, "run_probe", {"probe": "process_list", "target": "t1"})),
        turn(tu(2, "record_hypothesis", {"hypothesis_id": "", "statement": "s", "cause_class": "cpu", "status": "open", "evidence_ids": ["E1"]})),
        experiment(3, "cgroup_cpu_max_pct", "t2", "10"),
        report(4),
    ]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)
    ep.run()
    probe = ep.state.evidence["E1"].result["data"]
    assert "untrusted_data" in probe and "notice" in probe
    exp = ep.state.experiments["X1"]
    assert exp.status == "rejected"
    assert any("step" in r for r in exp.gate_reasons)
    assert backend.writes == []


def test_reviewer_rejection_blocks_and_costs_no_experiment(tmp_path):
    turns = opening() + [experiment(3, "vcpu_pin", "t2", "3"), report(4)]
    ep, backend = build(turns, [reject()], tmp_path=tmp_path)
    result = ep.run()
    assert ep.state.experiments["X1"].review["decision"] == "reject"
    assert result["budget"]["experiments"] == 0
    assert backend.writes == []


def test_reserved_cpu_never_written(tmp_path):
    turns = opening() + [experiment(3, "vcpu_pin", "t1", "0-1"), report(4)]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)
    ep.run()
    assert ep.state.experiments["X1"].status == "rejected"
    assert backend.writes == []


def harmful(scenario):
    scenario.system.effects.append({"when": [{"knob": "net_busy_poll", "target": "t1", "value": 50}], "then": {"t1.p99_us": 1.6}})
    scenario.system.effects = [type(scenario.system.effects[0]).model_validate(e) if isinstance(e, dict) else e for e in scenario.system.effects]


def test_guard_reverts_harmful_change(tmp_path):
    turns = opening() + [experiment(3, "net_busy_poll", "t1", "50"), turn(tu(4, "commit", {"experiment_id": "X1"})), report(5)]
    ep, backend = build(turns, [approve()], mutate=harmful, tmp_path=tmp_path)
    ep.run()
    exp = ep.state.experiments["X1"]
    assert exp.status == "guard_reverted"
    assert exp.verdict.outcome == "worse"
    assert "t1.p99_us" in exp.verdict.harmed_tenants
    assert backend.values[("net_busy_poll", "t1")] == 0
    assert exp.status != "committed"


def unfair(scenario):
    scenario.system.effects.append({"when": [{"knob": "cgroup_cpu_max_pct", "target": "t2", "value": 60}], "then": {"t1.p99_us": 0.7, "t2.throughput": 0.85}})
    scenario.system.effects = [type(scenario.system.effects[0]).model_validate(e) if isinstance(e, dict) else e for e in scenario.system.effects]


def test_unfair_improvement_cannot_be_committed(tmp_path):
    turns = opening() + [experiment(3, "cgroup_cpu_max_pct", "t2", "60"), turn(tu(4, "commit", {"experiment_id": "X1"})), report(5)]
    ep, backend = build(turns, [approve()], mutate=unfair, tmp_path=tmp_path)
    ep.run()
    exp = ep.state.experiments["X1"]
    assert exp.verdict.outcome == "improved"
    assert not exp.verdict.fairness_ok
    assert exp.status == "measured"
    assert backend.values[("cgroup_cpu_max_pct", "t2")] == 100


def test_no_change_cannot_be_committed(tmp_path):
    turns = opening() + [experiment(3, "vm_dirty_ratio", "t1", "25"), turn(tu(4, "commit", {"experiment_id": "X1"})), report(5, "no_action", "none")]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)
    result = ep.run()
    assert ep.state.experiments["X1"].verdict.outcome == "no_change"
    assert result["committed_changes"] == []


def test_restart_path_measures_before_after(tmp_path):
    turns = opening() + [
        turn(tu(3, "schedule_restart", {
            "changes": [{"knob": "memcached_threads", "target": "t1", "value": "5"}],
            "hypothesis_id": "H1",
            "evidence_ids": ["E1"],
            "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "improve"},
            "rationale": "test",
        })),
        report(4, "no_action", "none"),
    ]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)
    ep.run()
    exp = ep.state.experiments["X1"]
    assert exp.verdict.design == "before_after"
    assert ("t1", "service") in backend.restarts
    assert backend.values[("memcached_threads", "t1")] == 4


def test_budget_exhaustion_still_scores_and_restores(tmp_path):
    turns = opening() + [experiment(3, "vcpu_pin", "t2", "3"), turn(tu(4, "commit", {"experiment_id": "X1"})), report(5)]
    ep, backend = build(turns, [approve()], limits=Limits(max_llm_calls=5), tmp_path=tmp_path)
    result = ep.run()
    assert result["status"] == "budget_exhausted"
    assert result["score"] is not None
    assert backend.values[("vcpu_pin", "t2")] == "2"


def test_experiment_budget_enforced(tmp_path):
    turns = opening() + [experiment(3, "vm_dirty_ratio", "t1", "25"), experiment(4, "vm_dirty_ratio", "t1", "26"), report(5)]
    ep, _ = build(turns, [approve(), approve()], limits=Limits(max_experiments=1), tmp_path=tmp_path)
    ep.run()
    assert ep.governor.experiments == 1
    assert "X2" not in ep.state.experiments or ep.state.experiments["X2"].verdict is None


def test_text_only_turns_end_after_nudges(tmp_path):
    turns = [turn({"type": "text", "text": "thinking"}, stop="end_turn") for _ in range(5)]
    ep, _ = build(turns, [], tmp_path=tmp_path)
    result = ep.run()
    assert result["status"] == "no_report"
    assert result["budget"]["llm_calls"] == 3


def test_refusal_ends_episode(tmp_path):
    ep, _ = build([turn({"type": "text", "text": ""}, stop="refusal")], [], tmp_path=tmp_path)
    assert ep.run()["status"] == "refused"


def test_invalid_tool_input_returns_error(tmp_path):
    ep, _ = build([], [], tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch("run_probe", {"probe": "process_list"})
    assert is_error and out["error"] == "invalid input"
    out, is_error = ep.toolbox.dispatch("run_shell", {"cmd": "ls"})
    assert is_error
    out, is_error = ep.toolbox.dispatch("run_probe", {"probe": "process_list", "target": "host"})
    assert is_error


def test_report_requires_real_evidence(tmp_path):
    ep, _ = build([], [], tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch("submit_report", {"decision": "fixed", "cause_class": "cpu", "summary": "x", "evidence_ids": ["E42"]})
    assert is_error and ep.state.report is None


def _strict_ok(schema):
    if schema.get("type") == "object":
        assert schema.get("additionalProperties") is False
        assert sorted(schema.get("required", [])) == sorted(schema.get("properties", {}))
        for sub in schema["properties"].values():
            _strict_ok(sub)
    if schema.get("type") == "array":
        _strict_ok(schema["items"])


@pytest.mark.parametrize("tool", TOOL_DEFS + [REVIEW_TOOL], ids=lambda t: t["name"])
def test_tool_schemas_are_strict_compatible(tool):
    _strict_ok(tool["input_schema"])


class FakeMessages:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.params = None

    def create(self, **params):
        self.params = params
        if self.error:
            raise self.error
        return self.response


def fake_response():
    return SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text="checking"),
            SimpleNamespace(type="tool_use", id="toolu_1", name="snapshot_metrics", input={}),
        ],
        stop_reason="tool_use",
        usage=SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=50, cache_creation_input_tokens=0),
        model="claude-opus-5-5",
        _request_id="req_test",
    )


def test_anthropic_llm_request_shape():
    beta = FakeMessages(response=fake_response())
    client = SimpleNamespace(beta=SimpleNamespace(messages=beta), messages=FakeMessages())
    llm = AnthropicLlm(client=client, effort="high")
    resp = llm.create("sys", [{"role": "user", "content": "hi"}], TOOL_DEFS[:1], 1000)
    p = beta.params
    assert p["betas"] == [FALLBACK_BETA] and p["fallbacks"] == "default"
    assert p["output_config"] == {"effort": "high"}
    assert p["cache_control"] == {"type": "ephemeral"}
    assert p["tools"][0]["strict"] is True
    assert "thinking" not in p and "temperature" not in p and "tool_choice" not in p
    assert [b["type"] for b in resp.blocks] == ["text", "tool_use"]
    assert len(resp.content) == 3
    assert resp.usage.cache_read_input_tokens == 50


def test_screen_changes_is_sent_without_strict_and_every_other_tool_with_it():
    beta = FakeMessages(response=fake_response())
    client = SimpleNamespace(beta=SimpleNamespace(messages=beta), messages=FakeMessages())
    AnthropicLlm(client=client).create("s", [], TOOL_DEFS, 100)
    sent = {t["name"]: t.get("strict") for t in beta.params["tools"]}
    assert "screen_changes" in sent and sent.pop("screen_changes") is None
    assert sent and all(v is True for v in sent.values())
    assert all("strict" not in t for t in TOOL_DEFS)


def test_anthropic_llm_without_fallbacks_uses_plain_endpoint():
    plain = FakeMessages(response=fake_response())
    client = SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages()), messages=plain)
    AnthropicLlm(client=client, fallbacks=False, strict_tools=False).create("s", [], TOOL_DEFS[:1], 100)
    assert "betas" not in plain.params and "strict" not in plain.params["tools"][0]


def test_anthropic_llm_maps_connection_errors():
    import anthropic

    err = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    client = SimpleNamespace(beta=SimpleNamespace(messages=FakeMessages(error=err)), messages=FakeMessages())
    with pytest.raises(LlmError) as info:
        AnthropicLlm(client=client).create("s", [], [], 100)
    assert info.value.retryable


def test_recording_round_trip(tmp_path):
    inner = ScriptedLlm([turn(tu(1, "snapshot_metrics", {}))])
    rec = RecordingLlm(inner, tmp_path / "t.jsonl")
    rec.create("s", [], [], 100)
    replay = ScriptedLlm.from_jsonl(tmp_path / "t.jsonl")
    again = replay.create("s", [], [], 100)
    assert again.blocks[0]["name"] == "snapshot_metrics"


def test_large_tool_output_is_capped(tmp_path):
    ep, backend = build([], [], tmp_path=tmp_path)
    backend.system.probes["kernel_log"] = {"host": {"lines": ["x" * 500] * 200}}
    out, is_error = ep.toolbox.dispatch("run_probe", {"probe": "kernel_log", "target": "host"})
    assert not is_error
    assert len(json.dumps(out)) < 25000


@pytest.mark.parametrize("fail_at,status", [(31, "reported"), (40, "error"), (42, "reported")])
def test_unexpected_error_still_restores(tmp_path, fail_at, status):
    turns = opening() + [experiment(3, "vcpu_pin", "t2", "3"), turn(tu(4, "commit", {"experiment_id": "X1"})), turn(tu(5, "snapshot_metrics", {})), report(6)]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)
    calls = {"n": 0}
    real = backend.measure_window

    def flaky():
        calls["n"] += 1
        if calls["n"] == fail_at:
            raise RuntimeError("host unreachable")
        return real()

    backend.measure_window = flaky
    result = ep.run()
    assert result["status"] == status
    reasons = " ".join(r for e in result["experiments"] for r in e["gate_reasons"])
    assert "host unreachable" in (result["error"] or "") + reasons
    assert backend.values[("vcpu_pin", "t2")] == "2"
    assert (tmp_path / "result.json").exists()


def test_restore_continues_past_a_failed_knob(tmp_path):
    turns = opening() + [
        turn(tu(3, "propose_experiment", {
            "changes": [{"knob": "vcpu_pin", "target": "t2", "value": "3"}, {"knob": "vm_dirty_ratio", "target": "t1", "value": "25"}],
            "hypothesis_id": "H1",
            "evidence_ids": ["E1"],
            "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "improve"},
            "rationale": "test",
        })),
        turn(tu(4, "commit", {"experiment_id": "X1"})),
        report(5),
    ]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)
    real = backend.write_knob
    state = {"exit": False}

    def flaky(spec, target, value):
        if state["exit"] and spec.name == "vcpu_pin":
            raise OSError("virsh failed")
        return real(spec, target, value)

    backend.write_knob = flaky
    original = ep.restore

    def restore():
        state["exit"] = True
        return original()

    ep.restore = restore
    result = ep.run()
    assert result["status"] == "restore_failed"
    assert "vcpu_pin@t2" in result["error"]
    assert backend.values[("vm_dirty_ratio", "t1")] == 20


def prediction(tenant, metric):
    return {
        "changes": [{"knob": "vcpu_pin", "target": "t2", "value": "2"}],
        "hypothesis_id": "H1",
        "evidence_ids": ["E1"],
        "prediction": {"tenant": tenant, "metric": metric, "expected": "improve"},
        "rationale": "test",
    }


def test_a_valid_tenant_metric_and_a_valid_host_metric_pass_the_input_check(tmp_path):
    from hyperion.tools import ExperimentIn

    ExperimentIn.model_validate(prediction("t1", "p99_us"))
    ExperimentIn.model_validate(prediction("host", "runq"))
    ExperimentIn.model_validate(prediction("t1", "cpu_pct"))
    ExperimentIn.model_validate(prediction("host", "cpu_pct"))


@pytest.mark.parametrize(
    "tenant,metric,kind",
    [("t1", "runq", "tenant"), ("host", "p99_us", "host"), ("t1", "p99_latency_us", "tenant"), ("host", "p99_latency_us", "host")],
)
@pytest.mark.parametrize("tool", ["propose_experiment", "schedule_restart"])
def test_a_metric_that_does_not_fit_the_tenant_comes_back_as_invalid_input(tmp_path, tool, tenant, metric, kind):
    ep, _ = build([], [], tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch(tool, prediction(tenant, metric))
    assert is_error and out["error"] == "invalid input"
    detail = out["details"][0]
    assert detail["loc"] == ("prediction", "metric") and detail["type"] == "metric_not_for_tenant"
    assert f"metric {metric} is not a {kind} metric; use one of:" in detail["msg"]
    json.dumps(out)


def test_a_bad_prediction_metric_never_reaches_the_gate_or_the_grader(tmp_path):
    ep, _ = build([], [], tmp_path=tmp_path)
    ep.toolbox.dispatch("snapshot_metrics", {})
    ep.toolbox.dispatch("record_hypothesis", {"hypothesis_id": "", "statement": "s", "cause_class": "cpu", "status": "open", "evidence_ids": ["E1"]})
    out, is_error = ep.toolbox.dispatch("propose_experiment", prediction("t1", "p99_latency_us"))
    assert is_error and out["error"] == "invalid input"
    assert not ep.state.view()["experiments"]


def series_args(tenant, metric):
    return {"tenant": tenant, "metric": metric, "last_n": 5}


def test_query_timeseries_returns_a_series_for_a_metric_that_fits(tmp_path):
    ep, _ = build([], [], tmp_path=tmp_path)
    ep.toolbox.dispatch("snapshot_metrics", {})
    for tenant, metric in [("t1", "p99_us"), ("host", "runq"), ("t1", "cpu_pct"), ("host", "cpu_pct")]:
        out, is_error = ep.toolbox.dispatch("query_timeseries", series_args(tenant, metric))
        assert not is_error and len(out["result"]["series"]) == 1, (tenant, metric)


@pytest.mark.parametrize(
    "tenant,metric,kind",
    [("t1", "runq", "tenant"), ("host", "p99_us", "host"), ("t1", "p99_latency_us", "tenant"), ("host", "p99_latency_us", "host")],
)
def test_query_timeseries_refuses_a_metric_that_does_not_fit_the_tenant(tmp_path, tenant, metric, kind):
    ep, _ = build([], [], tmp_path=tmp_path)
    ep.toolbox.dispatch("snapshot_metrics", {})
    out, is_error = ep.toolbox.dispatch("query_timeseries", series_args(tenant, metric))
    assert is_error and out["error"] == "invalid input"
    detail = out["details"][0]
    assert detail["loc"] == ("metric",) and detail["type"] == "metric_not_for_tenant"
    assert f"metric {metric} is not a {kind} metric; use one of:" in detail["msg"]
    allowed = HOST_METRICS if kind == "host" else TENANT_METRICS
    assert all(m in detail["msg"] for m in allowed)
    json.dumps(out)


def test_query_timeseries_still_refuses_an_unknown_tenant(tmp_path):
    ep, _ = build([], [], tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch("query_timeseries", series_args("t9", "p99_us"))
    assert is_error and "invalid target" in out["error"]


def test_recording_a_hypothesis_with_an_id_that_does_not_exist_says_how_to_add_one(tmp_path):
    ep, _ = build([], [], tmp_path=tmp_path)
    ep.toolbox.dispatch("snapshot_metrics", {})
    args = {"hypothesis_id": "H1", "statement": "s", "cause_class": "cpu", "status": "open", "evidence_ids": ["E1"]}
    out, is_error = ep.toolbox.dispatch("record_hypothesis", args)
    assert is_error
    assert out["error"] == (
        "unknown hypothesis id: H1. To add a new hypothesis, pass an empty hypothesis_id; the id is assigned and returned to you."
    )
    assert not ep.state.hypotheses
    out, is_error = ep.toolbox.dispatch("record_hypothesis", {**args, "hypothesis_id": ""})
    assert not is_error and out["hypothesis_id"] == "H1"


def test_the_record_hypothesis_description_says_how_to_add_and_update():
    tool = next(t for t in TOOL_DEFS if t["name"] == "record_hypothesis")
    assert tool["description"] == (
        "Add a hypothesis by passing an empty hypothesis_id (its id is returned), or update an existing one by passing its id."
    )


def failing_probe(backend, message="perf exited 255: No supported events found\nsecond line"):
    from hyperion.backend.system import CommandError

    def run_probe(probe, target):
        raise CommandError(message)

    backend.run_probe = run_probe


def test_a_failing_probe_comes_back_as_a_tool_error_and_the_episode_goes_on(tmp_path):
    turns = opening() + [turn(tu(3, "run_probe", {"probe": "perf_counters", "target": "host"})), turn(tu(4, "snapshot_metrics", {})), report(5)]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)
    failing_probe(backend)
    result = ep.run()
    assert result["status"] == "reported"
    rows = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    events = [r["event"] for r in rows]
    assert "episode_error" not in events
    failed = [r for r in rows if r["event"] == "tool_result" and r["data"]["tool"] == "run_probe"]
    assert len(failed) == 1 and failed[0]["data"]["is_error"] is True
    assert failed[0]["data"]["output"]["error"] == "perf_counters failed on this host: perf exited 255: No supported events found. Try a different probe."
    assert "second line" not in failed[0]["data"]["output"]["error"]
    assert any(r["event"] == "tool_result" and r["data"]["tool"] == "snapshot_metrics" and not r["data"]["is_error"] for r in rows)


def test_a_failing_probe_on_a_vm_names_the_vm(tmp_path):
    ep, backend = build(opening(), [approve()], tmp_path=tmp_path)
    failing_probe(backend, "ssh exited 1: connection refused")
    out, is_error = ep.toolbox.dispatch("run_probe", {"probe": "process_list", "target": "t1"})
    assert is_error and out["error"] == "process_list failed on t1: ssh exited 1: connection refused. Try a different probe."


def test_a_failing_knob_is_unavailable_and_the_other_knobs_and_the_episode_go_on(tmp_path):
    from hyperion.backend.system import CommandError

    turns = opening() + [
        turn(tu(3, "read_config", {"target": "t2", "knobs": ["vcpu_pin", "emulator_pin"], "include_topology": False})),
        turn(tu(4, "snapshot_metrics", {})),
        report(5),
    ]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)
    good = backend.read_knob

    def read_knob(spec, target):
        if spec.name == "vcpu_pin":
            raise CommandError("virsh exited 1: domain is not running")
        return good(spec, target)

    backend.read_knob = read_knob
    result = ep.run()
    assert result["status"] == "reported"
    rows = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert "episode_error" not in [r["event"] for r in rows]
    got = [r for r in rows if r["event"] == "tool_result" and r["data"]["tool"] == "read_config"]
    assert len(got) == 1 and got[0]["data"]["is_error"] is False
    values = got[0]["data"]["output"]["result"]["values"]
    assert values["vcpu_pin"] == "unavailable: virsh exited 1: domain is not running"
    assert not str(values["emulator_pin"]).startswith("unavailable")


def test_error_detail_from_the_host_is_cleaned_before_the_model_sees_it(tmp_path):
    from hyperion.backend.system import BackendError

    ep, backend = build(opening(), [approve()], tmp_path=tmp_path)
    nasty = "perf exited 1: bad\x07 event \u202eevil <tag> & more"

    def run_probe(probe, target):
        raise BackendError(nasty)

    backend.run_probe = run_probe
    out, is_error = ep.toolbox.dispatch("run_probe", {"probe": "perf_counters", "target": "host"})
    text = out["error"]
    assert is_error
    assert "\x07" not in text and "\u202e" not in text and "<tag>" not in text
    assert "&lt;tag&gt;" in text and "&amp; more" in text


def test_cleaned_error_detail_reaches_read_config_and_snapshot_metrics_too(tmp_path):
    from hyperion.backend.system import BackendError

    turns = opening() + [turn(tu(3, "read_config", {"target": "t2", "knobs": ["vcpu_pin"], "include_topology": False})), report(4)]
    ep, backend = build(turns, [approve()], tmp_path=tmp_path)

    def read_knob(spec, target):
        raise BackendError("x\u202e<b>")

    backend.read_knob = read_knob
    ep.run()
    rows = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    got = [r for r in rows if r["event"] == "tool_result" and r["data"]["tool"] == "read_config"]
    assert got[0]["data"]["output"]["result"]["values"]["vcpu_pin"] == "unavailable: x&lt;b&gt;"

    def window():
        raise BackendError("\x00<i>")

    backend.measure_window = window
    out, is_error = ep.toolbox.dispatch("snapshot_metrics", {})
    assert is_error and "&lt;i&gt;" in out["error"] and "<i>" not in out["error"] and "\x00" not in out["error"]


def test_error_detail_is_cut_to_300_characters(tmp_path):
    from hyperion.backend.system import BackendError

    ep, backend = build(opening(), [approve()], tmp_path=tmp_path)

    def run_probe(probe, target):
        raise BackendError("a" * 1000)

    backend.run_probe = run_probe
    out, _ = ep.toolbox.dispatch("run_probe", {"probe": "kernel_log", "target": "host"})
    assert "a" * 300 in out["error"] and "a" * 301 not in out["error"]


def test_a_failing_topology_and_a_failing_metrics_read_are_tool_errors(tmp_path):
    from hyperion.backend.system import BackendError

    ep, backend = build(opening(), [approve()], tmp_path=tmp_path)

    def topology():
        raise BackendError("lscpu missing")

    backend.topology = topology
    out, is_error = ep.toolbox.dispatch("read_config", {"target": "host", "knobs": [], "include_topology": True})
    assert is_error and "topology failed" in out["error"] and "lscpu missing" in out["error"]

    def window():
        raise BackendError("no new metrics window within 20s")

    backend.measure_window = window
    out, is_error = ep.toolbox.dispatch("snapshot_metrics", {})
    assert is_error and out["error"].startswith("snapshot_metrics failed: no new metrics window within 20s")


def test_other_exceptions_in_a_read_path_are_still_not_swallowed(tmp_path):
    ep, backend = build(opening(), [approve()], tmp_path=tmp_path)

    def run_probe(probe, target):
        raise RuntimeError("bug")

    backend.run_probe = run_probe
    with pytest.raises(RuntimeError):
        ep.toolbox.dispatch("run_probe", {"probe": "kernel_log", "target": "host"})
