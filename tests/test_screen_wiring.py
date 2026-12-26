import json
from pathlib import Path

import pytest

from hyperion import cli
from hyperion.backend.scripted import Condition, Effect, ScriptedBackend
from hyperion.budget import Limits
from hyperion.catalog import load_catalog
from hyperion.episode import Episode, EpisodeConfig
from hyperion.gate import check_screen
from hyperion.grader import grade
from hyperion.llm import ScriptedLlm
from hyperion.models import Change
from hyperion.prompts import (
    ENGINEER_SYSTEM,
    REVIEWER_SYSTEM,
    engineer_system,
    reviewer_system,
)
from hyperion.runner import experiment_windows, screen_cost, screen_windows
from hyperion.scenario import load_scenario
from hyperion.screening import design
from hyperion.state import EpisodeState
from hyperion.tools import INPUTS, TOOL_DEFS

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"

CANDS = [
    {"knob": "vcpu_pin", "target": "t2", "value": "3", "hypothesis_id": "H1"},
    {"knob": "vm_dirty_ratio", "target": "t1", "value": "15", "hypothesis_id": "H1"},
    {"knob": "vm_dirty_ratio", "target": "t3", "value": "15", "hypothesis_id": "H1"},
    {"knob": "cgroup_cpu_weight", "target": "t3", "value": "150", "hypothesis_id": "H1"},
]


RECORD_HYPOTHESIS_V0 = "Add a hypothesis, or update one by passing its id. Pass an empty hypothesis_id to add a new one."
RECORD_HYPOTHESIS_NOW = "Add a hypothesis by passing an empty hypothesis_id (its id is returned), or update an existing one by passing its id."


# Workload metrics added for D8/D10/G2 (#34): live tool schemas build their metric
# enums from TENANT_METRICS, so they extend the frozen v0 fixture; patch the same
# values in here, the way RECORD_HYPOTHESIS handles the merged-hypothesis sentence.
NEW_METRICS = ("batch_ops_s", "net_gbps", "wr_mbps", "wr_p50_us", "wr_p99_us", "wr_p999_us")


from hyperion.prompts import CAUSE_CLASSES_TEXT, ENGINEER_BASE, WORKING_METHOD_STEPS

SNAPSHOT_V0 = "metrics, with the episode baseline means."
SNAPSHOT_NOW = "metrics, with the episode baseline means and, when there is one, this testbed's healthy reference. misses counts memcached requests that found no value, so the cache lost data."
HEALTHY_EDITS = (
    (
        "Start with snapshot_metrics. Note which metrics look abnormal, for which tenant or the host, and how they compare with the goal.",
        WORKING_METHOD_STEPS[0],
    ),
    (
        "- The right answer is sometimes to change nothing: the system may be healthy, or the cause may be outside what tuning can fix. Saying so is a correct result.",
        ENGINEER_BASE[ENGINEER_BASE.index("- The episode starts after"):ENGINEER_BASE.index("- Finish by calling")].rstrip("\n"),
    ),
    (
        "Cause classes: cpu, memory, interrupts, network, disk, virtualization, application, none (nothing is wrong), outside_tuning (something is wrong but tuning cannot fix it).",
        CAUSE_CLASSES_TEXT,
    ),
    (
        "mark the hypothesis refuted and move on. Never repeat a refuted change.",
        "mark the hypothesis refuted and move on. Stopped by the guard because a neighbor lost too much: the hypothesis is not refuted; read what the goal did and try a fairer version. If none is possible, report cannot_fix with the cause you found. Never repeat a refuted change.",
    ),
    (
        "Never end without submit_report.",
        "Set culprit_knob to the knob whose setting, or the thing it controls, is at fault, even if you could not fix it; the cause class is that knob's cause_class. Never end without submit_report.",
    ),
)
CULPRIT_KNOB = {
    "type": "string",
    "description": "The catalog knob whose setting, or the thing it controls, is at fault, even if you could not fix it. Empty if there is none.",
}


def v0_prompt_with_healthy_reference(v0: str) -> str:
    for old, new in HEALTHY_EDITS:
        assert v0.count(old) == 1, old
        v0 = v0.replace(old, new)
    return v0


def _extend_metric_enums(node):
    if isinstance(node, dict):
        if node.get("type") == "string" and "enum" in node and {"cpu_pct", "p99_us"} & set(node["enum"]):
            node["enum"] = sorted(set(node["enum"]) | set(NEW_METRICS))
        for value in node.values():
            _extend_metric_enums(value)
    elif isinstance(node, list):
        for value in node:
            _extend_metric_enums(value)


THREAD_PLACEMENT_V0 = "thread_placement (host): Which host CPUs each VM's vCPU, emulator and vhost threads ran on, with CPU sibling pairs."
THREAD_PLACEMENT_NOW = (
    "thread_placement (host): Per VM: the host CPUs its vCPU threads ran on, the CPUs its emulator threads may use, and each vhost "
    "(network helper) thread's allowed CPUs, last CPU and CPU use; with CPU sibling pairs.; host_top_threads (host): The host threads "
    "using the most CPU over the probe interval, including kernel threads, with the VM that owns each one."
)


def v0_tool_defs():
    text = (ROOT / "scripts" / "lumen" / "fixtures" / "tool_defs_v0.json").read_text(encoding="utf-8")
    for old in (RECORD_HYPOTHESIS_V0, SNAPSHOT_V0, THREAD_PLACEMENT_V0):
        assert old in text
    text = text.replace(RECORD_HYPOTHESIS_V0, RECORD_HYPOTHESIS_NOW).replace(SNAPSHOT_V0, SNAPSHOT_NOW).replace(THREAD_PLACEMENT_V0, THREAD_PLACEMENT_NOW)
    data = json.loads(text)
    _extend_metric_enums(data)
    probe = next(t for t in data if t["name"] == "run_probe")["input_schema"]["properties"]["probe"]
    probe["enum"] = sorted([*probe["enum"], "host_top_threads"])
    report = next(t for t in data if t["name"] == "submit_report")["input_schema"]
    report["properties"]["culprit_knob"] = CULPRIT_KNOB
    report["required"] = ["decision", "cause_class", "culprit_knob", "summary", "evidence_ids"]
    return data


def tu(i, name, inp):
    return {"type": "tool_use", "id": f"toolu_s{i}", "name": name, "input": inp}


def turn(*blocks, stop="tool_use"):
    return {"content": list(blocks), "stop_reason": stop}


def verdict(decision):
    return turn({"type": "tool_use", "id": "r", "name": "submit_review", "input": {"decision": decision, "reasons": "ok", "requested_probe": ""}})


def screen_args(candidates=None, evidence=None, rationale="screen"):
    return {"candidates": candidates or CANDS, "evidence_ids": evidence if evidence is not None else ["E1"], "rationale": rationale}


def harm(knob, target, value, tenant, metric, factor):
    return Effect(when=[Condition(knob=knob, target=target, value=value)], then={f"{tenant}.{metric}": factor})


def make(engineer=(), reviewer=(), limits=None, mutate=None, tmp_path=None, screening=True, start=True, block_windows=3):
    scenario = load_scenario(SCENARIO)
    if mutate:
        mutate(scenario)
    backend = ScriptedBackend(scenario.system)
    config = EpisodeConfig(baseline_windows=6, block_windows=block_windows, stable_windows=6, limits=limits or Limits(), screening=screening)
    ep = Episode(scenario.task, backend, load_catalog(), ScriptedLlm(list(engineer)), ScriptedLlm(list(reviewer)), config, tmp_path)
    if start:
        ep.governor.start()
        ep.setup()
        ep.toolbox.dispatch("snapshot_metrics", {})
        ep.toolbox.dispatch("record_hypothesis", {"hypothesis_id": "", "statement": "s", "cause_class": "cpu", "status": "open", "evidence_ids": ["E1"]})
    return ep, backend, scenario


def values_of(backend):
    return dict(backend.values)


def events(tmp_path, name=None):
    rows = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    return [r for r in rows if name is None or r["event"] == name]


def test_a_screen_then_a_confirmation_commits_the_top_candidate(tmp_path):
    engineer = [
        turn(tu(1, "snapshot_metrics", {})),
        turn(tu(2, "record_hypothesis", {"hypothesis_id": "", "statement": "s", "cause_class": "cpu", "status": "open", "evidence_ids": ["E1"]})),
        turn(tu(3, "screen_changes", screen_args())),
        turn(tu(4, "propose_experiment", {
            "changes": [{"knob": "vcpu_pin", "target": "t2", "value": "3"}],
            "hypothesis_id": "H1",
            "evidence_ids": ["E1"],
            "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "improve"},
            "rationale": "confirm",
        })),
        turn(tu(5, "commit", {"experiment_id": "X1"})),
        turn(tu(6, "submit_report", {"decision": "fixed", "cause_class": "cpu", "summary": "done", "evidence_ids": ["E1"]})),
    ]
    ep, backend, scenario = make(engineer, [verdict("approve"), verdict("approve")], tmp_path=tmp_path, start=False)
    result = ep.run()
    assert result["status"] == "reported"
    screen = ep.state.screens["S1"]
    assert screen.status == "measured"
    assert screen.result.candidates[0].label == "worth_confirming"
    assert screen.result.ranking[0] == 0
    assert result["experiments"][0]["status"] == "committed"
    assert [c["knob"] for c in result["committed_changes"]] == ["vcpu_pin"]
    assert result["score"]["goal_vs_baseline"]["outcome"] == "improved"
    assert result["restored_on_exit"] == ["vcpu_pin@t2"] and backend.values[("vcpu_pin", "t2")] == "2"
    assert result["screens"]["count"] == 1 and result["screens"]["windows"] == screen.windows_used
    g = grade(result, scenario)
    assert g["experiments"] == 1 and g["screens"] == 1 and g["screen_windows"] == screen.windows_used
    assert g["prediction_accuracy"] == 1.0
    assert result["budget"]["experiments"] == 5 + 1


def test_commit_on_a_screen_id_is_refused(tmp_path):
    ep, _, _ = make([], [verdict("approve")], tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert not is_error and out["screen_id"] == "S1"
    out, is_error = ep.toolbox.dispatch("commit", {"experiment_id": "S1"})
    assert is_error and out["error"] == "screens can't be committed; confirm a candidate with propose_experiment"
    assert not ep.state.committed_changes()


def test_the_tool_returns_the_ranking_the_note_and_the_budget(tmp_path):
    ep, _, _ = make([], [verdict("approve")], tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert not is_error and out["status"] == "measured"
    assert [c["knob"] for c in out["candidates"]] == [c["knob"] for c in CANDS]
    assert out["ranking"][0] == {"knob": "vcpu_pin", "target": "t2", "label": "worth_confirming"}
    assert out["windows_used"] > 0 and out["guard_trips"] == 0 and out["runs"] == 16
    assert out["note"].endswith("only a confirmed propose_experiment counts.")
    assert out["experiments_left"] == 6 - 5


def test_a_screen_is_reviewed_once(tmp_path):
    ep, _, _ = make([], [verdict("approve"), verdict("approve")], tmp_path=tmp_path)
    ep.toolbox.dispatch("screen_changes", screen_args())
    assert len(ep.reviewer.llm.calls) == 1
    packet = ep.reviewer.screen_packet(ep.state.screens["S1"], ep.state)
    assert packet["runs"] == 16 and packet["most_changes_in_one_run"] >= 2
    assert packet["candidates"][0]["current"] == "2"
    assert "commits nothing" in REVIEWER_SYSTEM


def test_a_reviewer_rejection_costs_nothing_and_changes_nothing(tmp_path):
    ep, backend, _ = make([], [verdict("reject")], tmp_path=tmp_path)
    before = values_of(backend)
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert not is_error and out["status"] == "rejected_by_reviewer"
    assert ep.governor.experiments == 0
    assert backend.writes == [] and values_of(backend) == before


def test_a_screen_is_charged_by_the_windows_it_measures(tmp_path):
    ep, _, _ = make([], [verdict("approve")], limits=Limits(max_experiments=12), tmp_path=tmp_path)
    assert screen_windows(16, 3) == 3 + 16 * 3 + 3 and experiment_windows(3) == 12
    ep.toolbox.dispatch("screen_changes", screen_args())
    assert ep.governor.experiments == 5 and ep.governor.experiments_left() == 7


def test_the_cost_at_24_window_experiments_is_three(tmp_path):
    ep, _, _ = make([], [verdict("approve")], limits=Limits(max_experiments=12), tmp_path=tmp_path, block_windows=6)
    assert experiment_windows(6) == 24
    ep.toolbox.dispatch("screen_changes", screen_args())
    assert ep.governor.experiments == 3


@pytest.mark.parametrize("block,cost", [(3, 5), (4, 4), (5, 3), (6, 3), (9, 2)])
def test_the_cost_comes_from_the_config(block, cost):
    assert screen_cost(16, block) == cost


def test_a_screen_the_budget_cannot_cover_is_refused_before_anything_is_applied(tmp_path):
    ep, backend, _ = make([], [verdict("approve")], limits=Limits(max_experiments=4), tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert is_error and out["error"] == "a screen costs 5 experiments with the current experiment length; 4 left"
    assert not ep.reviewer.llm.calls and backend.writes == [] and ep.governor.experiments == 0


def test_the_description_states_the_cost_from_the_config(tmp_path):
    v0 = v0_tool_defs()
    for block, cost in ((3, 5), (6, 3)):
        ep, _, _ = make([], [], tmp_path=tmp_path, block_windows=block)
        defs = ep.toolbox.definitions()
        text = next(t for t in defs if t["name"] == "screen_changes")["description"]
        assert f"Costs {cost} experiments with the current experiment length." in text
        expected = json.loads(json.dumps(v0).replace("Costs 2 experiments.", f"Costs {cost} experiments with the current experiment length."))
        assert defs == expected


def test_a_gate_refusal_does_not_use_the_budget_or_the_reviewer(tmp_path):
    ep, backend, _ = make([], [verdict("approve")], tmp_path=tmp_path)
    cands = CANDS[:3] + [{"knob": "memcached_threads", "target": "t1", "value": "2", "hypothesis_id": "H1"}]
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args(cands))
    assert not is_error and out["status"] == "rejected_by_safety_gate"
    assert any("restart-only knobs can't be screened; use schedule_restart" in r for r in out["reasons"])
    assert ep.governor.experiments == 0 and not ep.reviewer.llm.calls and backend.writes == []


@pytest.mark.parametrize("count", [1, 2, 7])
def test_a_wrong_candidate_count_is_refused(tmp_path, count):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    cands = [{"knob": "vm_dirty_ratio", "target": t, "value": "15", "hypothesis_id": "H1"} for t in ("t1", "t2", "t3")]
    cands = (cands * 3)[:count]
    if count == 7:
        cands = [{"knob": "vcpu_pin", "target": t, "value": v, "hypothesis_id": "H1"} for t, v in (("t1", "1"), ("t2", "2"), ("t3", "3"))] + [
            {"knob": "vm_dirty_ratio", "target": t, "value": "15", "hypothesis_id": "H1"} for t in ("t1", "t2", "t3")
        ] + [{"knob": "cgroup_cpu_weight", "target": "t1", "value": "150", "hypothesis_id": "H1"}]
    if count in (1, 2):
        cands = [{"knob": "vm_dirty_ratio", "target": t, "value": "15", "hypothesis_id": "H1"} for t in ("t1", "t2", "t3")][:count]
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args(cands))
    assert not is_error and out["status"] == "rejected_by_safety_gate"
    assert out["reasons"] == [f"a screen needs 3 to 6 candidates, got {count}"]
    assert not ep.reviewer.llm.calls


def test_duplicate_candidates_are_invalid_input(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    cands = CANDS[:3] + [dict(CANDS[1], value="12")]
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args(cands))
    assert is_error and out["error"] == "invalid input"
    assert "vm_dirty_ratio" in json.dumps(out["details"], default=str)


def test_unknown_hypothesis_and_evidence_are_refused(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    cands = [dict(c, hypothesis_id="H9") for c in CANDS[:3]]
    out, _ = ep.toolbox.dispatch("screen_changes", screen_args(cands, evidence=["E99"]))
    assert out["status"] == "rejected_by_safety_gate"
    assert any(r.startswith("unknown hypothesis id: H9. Recorded ids: H1") for r in out["reasons"]) and any(r.startswith("unknown evidence ids: ['E99']. Valid ids: E1") for r in out["reasons"])
    out, _ = ep.toolbox.dispatch("screen_changes", screen_args(CANDS[:3], evidence=[]))
    assert out["reasons"] == ["cite at least one evidence id"]


def test_a_value_out_of_range_or_a_big_step_is_refused(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    cands = CANDS[:2] + [{"knob": "vm_dirty_ratio", "target": "t3", "value": "95", "hypothesis_id": "H1"}]
    out, _ = ep.toolbox.dispatch("screen_changes", screen_args(cands))
    assert out["status"] == "rejected_by_safety_gate"
    assert any("vm_dirty_ratio" in r for r in out["reasons"])


def test_a_bad_combination_in_one_run_is_refused_though_each_candidate_passes_alone():
    scenario = load_scenario(SCENARIO)
    state = EpisodeState(scenario.task)
    catalog = load_catalog()
    current = {("emulator_pin", "t1"): "1-3", ("vm_dirty_ratio", "t1"): 20}
    cands = [
        Change(knob="emulator_pin", target="t1", value="1"),
        Change(knob="vhost_pin", target="t1", value="2-3"),
        Change(knob="vm_dirty_ratio", target="t1", value=15),
    ]
    state.add_evidence("snapshot_metrics", {}, {})
    state.upsert_hypothesis("s", "cpu", "open", ["E1"])
    rows = design(3, 1).rows
    result = check_screen(cands, ["H1"] * 3, ["E1"], rows, catalog, state, current)
    assert not result.ok
    assert any(r.startswith("run with emulator_pin@t1, vhost_pin@t1") and "must stay inside its emulator_pin" in r for r in result.reasons)
    single = check_screen(cands[1:], ["H1"] * 2, ["E1"], [], catalog, state, current)
    assert single.reasons == ["a screen needs 3 to 6 candidates, got 2"]


def test_every_row_is_checked_with_no_change_cap():
    scenario = load_scenario(SCENARIO)
    state = EpisodeState(scenario.task)
    state.add_evidence("snapshot_metrics", {}, {})
    state.upsert_hypothesis("s", "cpu", "open", ["E1"])
    cands = [Change(knob="vm_dirty_ratio", target=t, value=15) for t in ("t1", "t2", "t3")] + [
        Change(knob="cgroup_cpu_weight", target=t, value=150) for t in ("t1", "t2", "t3")
    ]
    current = {("vm_dirty_ratio", t): 20 for t in ("t1", "t2", "t3")} | {("cgroup_cpu_weight", t): 100 for t in ("t1", "t2", "t3")}
    rows = design(6, 1).rows
    assert max(sum(r) for r in rows) > 3
    assert check_screen(cands, ["H1"] * 6, ["E1"], rows, load_catalog(), state, current).ok


def test_a_guard_trip_censors_one_run_and_the_screen_continues(tmp_path):
    def mutate(scenario):
        scenario.system.effects.append(harm("vm_dirty_ratio", "t1", 15, "t2", "throughput", 0.5))

    ep, backend, _ = make([], [verdict("approve")], mutate=mutate, tmp_path=tmp_path)
    before = values_of(backend)
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert not is_error and out["status"] == "measured"
    screen = ep.state.screens["S1"]
    on = sum(1 for r in screen.rows if r[1] == 1)
    assert out["guard_trips"] == on and out["censored_runs"] == on
    reverts = events(tmp_path, "guard_revert")
    assert len(reverts) == on and all(e["data"]["screen"] == "S1" and "run" in e["data"] for e in reverts)
    assert screen.result.candidates[1].censored_runs == on
    assert values_of(backend) == before


def test_a_screen_stops_when_more_than_half_the_runs_trip(tmp_path):
    def mutate(scenario):
        scenario.system.effects.append(harm("vm_dirty_ratio", "t1", 15, "t2", "throughput", 0.5))
        scenario.system.effects.append(harm("vm_dirty_ratio", "t3", 15, "t2", "throughput", 0.5))

    ep, backend, _ = make([], [verdict("approve")], mutate=mutate, tmp_path=tmp_path)
    before = values_of(backend)
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert not is_error and out["status"] == "stopped_by_guard"
    assert out["guard_trips"] * 2 > 16
    assert out["runs"] < 16
    assert ep.state.screens["S1"].status == "stopped_by_guard"
    assert values_of(backend) == before
    assert len(events(tmp_path, "screen_run")) == out["runs"]


def test_everything_is_restored_after_a_success(tmp_path):
    ep, backend, _ = make([], [verdict("approve")], tmp_path=tmp_path)
    before = values_of(backend)
    out, _ = ep.toolbox.dispatch("screen_changes", screen_args())
    assert out["status"] == "measured"
    assert values_of(backend) == before
    assert backend.writes
    assert out["settled"] in (True, False)


def test_everything_is_restored_after_an_exception_and_the_tool_says_so(tmp_path):
    ep, backend, _ = make([], [verdict("approve")], tmp_path=tmp_path)
    before = values_of(backend)
    real = backend.measure_window
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 12:
            raise RuntimeError("backend went away")
        return real()

    backend.measure_window = flaky
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert is_error and "The system is back on its previous settings." in out["error"]
    assert "S1 failed and was rolled back: RuntimeError: backend went away" in out["error"]
    assert values_of(backend) == before
    assert ep.state.screens["S1"].status == "rejected"
    errors = events(tmp_path, "screen_error")
    assert len(errors) == 1 and errors[0]["data"]["restored"] is True


def test_the_audit_log_has_the_screen_events(tmp_path):
    ep, _, _ = make([], [verdict("approve")], tmp_path=tmp_path)
    ep.toolbox.dispatch("screen_changes", screen_args())
    start = events(tmp_path, "screen_start")
    assert len(start) == 1
    data = start[0]["data"]
    assert data["screen"] == "S1" and len(data["candidates"]) == 4 and len(data["rows"]) == 16 and data["seed"] == 1
    runs = events(tmp_path, "screen_run")
    assert len(runs) == 16
    assert all(set(r["data"]) == {"screen", "run", "row", "windows", "censored"} for r in runs)
    assert [r["data"]["row"] for r in runs] == data["rows"]
    assert all(len(r["data"]["windows"]) == 3 for r in runs)
    result = events(tmp_path, "screen_result")
    assert len(result) == 1 and result[0]["data"]["result"]["ranking"][0] == 0
    assert [e["event"] for e in events(tmp_path) if e["event"] in ("screen_start", "screen_result")] == ["screen_start", "screen_result"]


def test_the_design_seed_is_recorded_and_changes_per_screen(tmp_path):
    ep, _, _ = make([], [verdict("approve"), verdict("approve")], limits=Limits(max_experiments=12), tmp_path=tmp_path)
    ep.toolbox.dispatch("screen_changes", screen_args())
    ep.toolbox.dispatch("screen_changes", screen_args())
    assert [e["data"]["seed"] for e in events(tmp_path, "screen_start")] == [1, 2]
    assert ep.state.screens["S1"].rows != ep.state.screens["S2"].rows


def test_no_screening_removes_the_tool_and_step_five(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path, screening=False)
    assert "screen_changes" not in [t["name"] for t in ep.toolbox.definitions()]
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert is_error and out["error"].startswith("unknown tool 'screen_changes'. Valid tools: ")
    assert "screen" not in out["error"].split("Valid tools:")[1].lower()
    assert "screen" not in ep.system.lower()
    assert "screen" not in json.dumps(ep.toolbox.definitions()).lower()
    steps = ep.system.split("Working method, step by step:")[1].split("Rules:")[0].strip().splitlines()
    assert [s.split(".")[0] for s in steps] == ["1", "2", "3", "4", "5", "6", "7", "8"]
    assert steps[4].startswith("5. Test one hypothesis per experiment")
    assert steps[-1].startswith("8. Call submit_report")


def test_screening_keeps_the_tool_and_all_nine_steps(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    assert "screen_changes" in [t["name"] for t in ep.toolbox.definitions()]
    steps = ep.system.split("Working method, step by step:")[1].split("Rules:")[0].strip().splitlines()
    assert len(steps) == 9 and steps[4].startswith("5. When you have 3 to 6 candidate changes")


def test_episode_start_records_whether_screening_was_on(tmp_path):
    for flag in (True, False):
        out = tmp_path / str(flag)
        out.mkdir()
        ep, _, _ = make([turn(tu(1, "submit_report", {"decision": "no_action", "cause_class": "none", "summary": "s", "evidence_ids": []}))], [], tmp_path=out, screening=flag, start=False)
        ep.run()
        assert events(out, "episode_start")[0]["data"]["screening"] is flag


def test_the_cli_flag_turns_screening_off():
    on = cli._parser().parse_args(["run", "--scenario", "x.yaml"])
    off = cli._parser().parse_args(["run", "--scenario", "x.yaml", "--no-screening"])
    assert cli._config(on).screening is True and cli._config(off).screening is False
    bench = cli._parser().parse_args(["bench", "--scenarios", "x.yaml", "--tuners", "hyperion", "--no-screening"])
    assert cli._config(bench).screening is False


def test_the_tool_definition_matches_the_input_model():
    tool = next(t for t in TOOL_DEFS if t["name"] == "screen_changes")
    assert tool["description"] == (
        "Test 3 to 6 candidate changes together in one measured design. Each candidate's effect is estimated separately. "
        "Costs 2 experiments. A screen cannot be committed: confirm the best candidate with propose_experiment."
    )
    assert set(tool["input_schema"]["properties"]) == {"candidates", "evidence_ids", "rationale"}
    item = tool["input_schema"]["properties"]["candidates"]["items"]
    assert set(item["properties"]) == {"knob", "target", "value", "hypothesis_id"}
    assert "screen_changes" in INPUTS


def test_the_working_method_appears_exactly_once_between_the_bullets_and_the_rules():
    text = ENGINEER_SYSTEM
    assert text.count("Working method, step by step:") == 1
    assert text.index("How to work:") < text.index("Working method, step by step:") < text.index("\nRules:")
    assert engineer_system(False).count("Working method, step by step:") == 1
    assert text == engineer_system(True)


def test_the_status_line_comes_after_every_tool_result_with_the_counts(tmp_path):
    engineer = [
        turn(tu(1, "snapshot_metrics", {}), tu(2, "read_config", {"knobs": ["vcpu_pin"], "target": "t2", "include_topology": False})),
        turn(tu(3, "submit_report", {"decision": "no_action", "cause_class": "none", "summary": "s", "evidence_ids": ["E1"]})),
    ]
    ep, _, _ = make(engineer, [], tmp_path=tmp_path, start=False)
    ep.run()
    user_turns = [m for m in ep.messages if m["role"] == "user" and isinstance(m["content"], list)]
    assert len(user_turns) == 2
    first = user_turns[0]["content"]
    assert [b["type"] for b in first] == ["tool_result", "tool_result", "text"]
    assert first[2]["text"] == "Budget used: experiments 0 of 6, model calls 1 of 80, tool calls 2 of 150, time 0 of 1800 s."
    assert user_turns[1]["content"][-1]["text"].startswith("Budget used: experiments 0 of 6, model calls 2 of 80, tool calls 3 of 150")
    texts = [e["data"]["text"] for e in events(tmp_path, "budget_status")]
    assert texts[0] == first[2]["text"] and len(texts) == 2


@pytest.mark.parametrize(
    "experiments,calls,low",
    [(0, 0, False), (4, 71, False), (5, 71, True), (4, 72, True), (6, 80, True), (3, 10, False)],
)
def test_the_low_budget_wording_appears_at_exactly_the_thresholds(tmp_path, experiments, calls, low):
    ep, _, _ = make([], [], tmp_path=tmp_path, start=False)
    ep.governor.experiments = experiments
    ep.governor.llm_calls = calls
    text = ep._budget_status()
    assert text.endswith("Running low: finish your current step, then call submit_report.") is low
    assert text.startswith(f"Budget used: experiments {experiments} of 6, model calls {calls} of 80, tool calls 0 of 150, time 0 of 1800 s.")


def test_the_opening_brief_lists_every_limit(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    brief = json.loads(ep._opening().split("New episode.\n", 1)[1])
    limits = brief["limits"]
    assert limits["experiments"] == 6 and limits["model_calls"] == 80 and limits["tool_calls"] == 150 and limits["time_seconds"] == 1800


def run_experiment(ep):
    return ep.toolbox.dispatch(
        "propose_experiment",
        {
            "changes": [{"knob": "vcpu_pin", "target": "t2", "value": "3"}],
            "hypothesis_id": "H1",
            "evidence_ids": ["E1"],
            "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "improve"},
            "rationale": "test",
        },
    )


def hypothesis(evidence):
    return {"hypothesis_id": "", "statement": "s", "cause_class": "cpu", "status": "open", "evidence_ids": evidence}


def test_measured_experiment_and_screen_ids_count_as_evidence_everywhere(tmp_path):
    ep, _, _ = make([], [verdict("approve")] * 5, limits=Limits(max_experiments=20), tmp_path=tmp_path)
    out, _ = run_experiment(ep)
    assert out["status"] == "measured"
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args(evidence=["E1", "X1"]))
    assert not is_error and out["screen_id"] == "S1" and out["status"] == "measured"
    out, is_error = ep.toolbox.dispatch("record_hypothesis", hypothesis(["E1", "X1", "S1"]))
    assert not is_error and out["hypothesis_id"] == "H2"
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args(evidence=["S1"]))
    assert not is_error and out["status"] == "measured"
    args = {
        "changes": [{"knob": "vm_dirty_ratio", "target": "t1", "value": "15"}],
        "hypothesis_id": "H2",
        "evidence_ids": ["X1", "S1"],
        "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "no_change"},
        "rationale": "test",
    }
    out, is_error = ep.toolbox.dispatch("propose_experiment", args)
    assert not is_error and out["status"] in ("measured", "guard_reverted")
    out, is_error = ep.toolbox.dispatch(
        "submit_report", {"decision": "fixed", "cause_class": "cpu", "summary": "s", "evidence_ids": ["X1", "S1"]}
    )
    assert not is_error


def test_the_reviewer_sees_what_a_cited_experiment_and_screen_showed(tmp_path):
    ep, _, _ = make([], [verdict("approve")] * 2, tmp_path=tmp_path)
    run_experiment(ep)
    ep.toolbox.dispatch("screen_changes", screen_args(evidence=["X1"]))
    packet = ep.reviewer.screen_packet(ep.state.screens["S1"], ep.state)
    assert packet["evidence"]["X1"]["kind"] == "experiment" and packet["evidence"]["X1"]["verdict"]["outcome"]
    ep.state.screens["S1"].evidence_ids = ["S1"]
    packet = ep.reviewer.screen_packet(ep.state.screens["S1"], ep.state)
    assert packet["evidence"]["S1"]["kind"] == "screen"


def test_an_unknown_id_error_lists_the_valid_ids(tmp_path):
    ep, _, _ = make([], [verdict("approve")] * 2, tmp_path=tmp_path)
    run_experiment(ep)
    expected = "unknown evidence ids: ['E99']. Valid ids: E1, X1"
    out, is_error = ep.toolbox.dispatch("record_hypothesis", hypothesis(["E99"]))
    assert is_error and out["error"] == expected
    out, is_error = ep.toolbox.dispatch("submit_report", {"decision": "fixed", "cause_class": "cpu", "summary": "s", "evidence_ids": ["E99"]})
    assert is_error and out["error"] == expected
    out, _ = ep.toolbox.dispatch("screen_changes", screen_args(evidence=["E99"]))
    assert expected in out["reasons"]
    args = {
        "changes": [{"knob": "vm_dirty_ratio", "target": "t1", "value": "15"}],
        "hypothesis_id": "H1",
        "evidence_ids": ["E99"],
        "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "no_change"},
        "rationale": "test",
    }
    out, _ = ep.toolbox.dispatch("propose_experiment", args)
    assert expected in out["reasons"]


def test_an_experiment_that_was_not_measured_or_a_screen_not_run_cannot_be_cited(tmp_path):
    ep, _, _ = make([], [verdict("reject"), verdict("reject")], tmp_path=tmp_path)
    out, _ = run_experiment(ep)
    assert out["status"] == "rejected_by_reviewer"
    ep.toolbox.dispatch("screen_changes", screen_args())
    out, is_error = ep.toolbox.dispatch("record_hypothesis", hypothesis(["X1", "S1"]))
    assert is_error and out["error"] == "unknown evidence ids: ['X1', 'S1']. Valid ids: E1"


def test_the_ablation_prompt_has_no_mention_of_screening_anywhere():
    assert "screen" not in engineer_system(False).lower()
    assert "Change the system only through propose_experiment (or schedule_restart for knobs that need a restart). Each experiment tests one hypothesis" in engineer_system(False)
    assert "Test one hypothesis per experiment, and predict" in engineer_system(False)
    assert "screen" not in reviewer_system(False).lower()


def test_a_probe_name_called_as_a_tool_points_to_run_probe(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch("thread_placement", {"target": "host"})
    assert is_error
    assert out["error"] == "'thread_placement' is a probe, not a tool. Call run_probe with probe='thread_placement' and a target."


def test_an_unknown_tool_error_lists_the_valid_tools(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    out, is_error = ep.toolbox.dispatch("do_magic", {})
    assert is_error and out["error"].startswith("unknown tool 'do_magic'. Valid tools: snapshot_metrics, ")
    assert "screen_changes" in out["error"] and "submit_report" in out["error"]
    off, _, _ = make([], [], tmp_path=tmp_path, screening=False)
    out, _ = off.toolbox.dispatch("do_magic", {})
    assert "screen" not in out["error"].lower()
    assert "submit_report" in out["error"]


def test_the_screening_prompt_is_the_measured_v0_and_the_tools_differ_from_v0_only_in_the_merged_hypothesis_sentence(tmp_path):
    fixtures = ROOT / "scripts" / "lumen" / "fixtures"
    v0 = (fixtures / "engineer_prompt_v0.txt").read_text(encoding="utf-8")
    assert engineer_system(True) == v0_prompt_with_healthy_reference(v0)
    assert TOOL_DEFS == v0_tool_defs()


def test_the_reviewer_prompt_only_mentions_screens_when_screening_is_on(tmp_path):
    assert "A screen tests several candidate changes" in reviewer_system(True)
    assert reviewer_system(True) == REVIEWER_SYSTEM
    on, _, _ = make([], [], tmp_path=tmp_path)
    off, _, _ = make([], [], tmp_path=tmp_path, screening=False)
    assert on.reviewer.system == REVIEWER_SYSTEM
    assert "screen" not in off.reviewer.system.lower()


def spike(backend, tenant, metric, factor, at):
    measure = backend.measure_window
    calls = [0]

    def wrapped():
        w = measure()
        index = calls[0]
        calls[0] += 1
        if index not in at:
            return w
        data = w.tenants[tenant]
        edited = data.model_copy(update={metric: getattr(data, metric) * factor})
        return w.model_copy(update={"tenants": {**w.tenants, tenant: edited}})

    backend.measure_window = wrapped


def measured_at(*positions):
    from hyperion.skip import FRESH_DISCARD

    return {p + 2 * FRESH_DISCARD for p in positions}


def screen_with_spikes(tmp_path, at, tenant="t2", metric="throughput", factor=0.3, mutate=None):
    ep, backend, _ = make([], [verdict("approve")], mutate=mutate, tmp_path=tmp_path)
    spike(backend, tenant, metric, factor, at)
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert not is_error
    return out


def test_one_bad_window_in_a_screen_run_does_not_censor_it(tmp_path):
    out = screen_with_spikes(tmp_path, measured_at(4))
    assert out["guard_trips"] == 0 and out["censored_runs"] == 0 and out["runs"] == 16
    assert not events(tmp_path, "guard_revert")


def test_two_bad_windows_in_a_row_censor_a_screen_run(tmp_path):
    out = screen_with_spikes(tmp_path, measured_at(4, 5))
    assert out["guard_trips"] == 1 and out["censored_runs"] == 1
    reverts = events(tmp_path, "guard_revert")
    assert len(reverts) == 1 and reverts[0]["data"]["run"] == 0 and reverts[0]["data"]["harmed"] == ["t2.throughput"]


def test_an_idle_tenants_spike_does_not_censor_a_screen_run(tmp_path):
    def mutate(scenario):
        scenario.system.tenants["t3"]["throughput"] = 0.2

    out = screen_with_spikes(tmp_path, measured_at(4, 5), tenant="t3", factor=0.05, mutate=mutate)
    assert out["guard_trips"] == 0 and out["censored_runs"] == 0
    assert not events(tmp_path, "guard_revert")


def test_a_bad_window_ending_one_run_and_one_starting_the_next_do_not_combine(tmp_path):
    out = screen_with_spikes(tmp_path, measured_at(5, 6))
    assert out["guard_trips"] == 0 and out["censored_runs"] == 0 and out["runs"] == 16
    assert not events(tmp_path, "guard_revert")


def test_screen_changes_without_a_runner_is_a_tool_error_not_an_assertion(tmp_path):
    ep, _, _ = make([], [verdict("approve")], tmp_path=tmp_path)
    ep.runner = None
    out, is_error = ep.toolbox.dispatch("screen_changes", screen_args())
    assert is_error and "runner" in out["error"]
    assert ep.governor.experiments_left() == 6 and "S1" not in ep.state.screens


def test_a_screen_ignores_the_windows_discarded_after_a_change(tmp_path):
    out = screen_with_spikes(tmp_path, measured_at(1, 2) | measured_at(3))
    assert out["guard_trips"] == 0 and out["censored_runs"] == 0 and out["runs"] == 16
    fresh = events(tmp_path, "fresh_windows")
    assert len(fresh) == 1 and fresh[0]["data"]["owner"] == "S1" and fresh[0]["data"]["discarded"] >= 2


def test_snapshot_metrics_shows_the_engineer_the_miss_count(tmp_path):
    ep, backend, _ = make([], [verdict("approve")], tmp_path=tmp_path)
    real = backend.measure_window

    def measure():
        w = real()
        w.tenants["t1"].misses = 7
        return w

    backend.measure_window = measure
    out, is_error = ep.toolbox.dispatch("snapshot_metrics", {})
    assert not is_error
    window = out["result"]["window"]
    assert window["tenants"]["t1"]["misses"] == 7 and "p99_us" in window["tenants"]["t1"]


def _cpus(text):
    out = set()
    for part in str(text).split(","):
        lo, _, hi = part.partition("-")
        out.update(range(int(lo), int(hi or lo) + 1))
    return out


def test_pin_changes_apply_and_revert_without_leaving_vhost_outside_its_emulator_set(tmp_path):
    def mutate(scenario):
        scenario.system.knobs["vhost_pin"] = {"t1": "1-3", "t2": "1-3", "t3": "1,3"}

    ep, backend, _ = make([], [verdict("approve")], mutate=mutate, tmp_path=tmp_path)
    real = backend.write_knob

    def kernel_like(spec, target, value):
        if spec.name == "vhost_pin" and not _cpus(value) <= _cpus(backend.values.get(("emulator_pin", target), "1-3")):
            raise RuntimeError("taskset: failed to set pid affinity: Invalid argument")
        real(spec, target, value)

    backend.write_knob = kernel_like
    out, is_error = ep.toolbox.dispatch("propose_experiment", {
        "changes": [{"knob": "vhost_pin", "target": "t3", "value": "2"}, {"knob": "emulator_pin", "target": "t3", "value": "2"}],
        "hypothesis_id": "H1",
        "evidence_ids": ["E1"],
        "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "improve"},
        "rationale": "move t3's helper threads off t1's CPUs",
    })
    assert not is_error, out
    assert not events(tmp_path, "experiment_error")
    pins = [(k, v) for k, t, v in backend.writes if t == "t3" and k in ("emulator_pin", "vhost_pin")]
    assert pins[:2] == [("emulator_pin", "2"), ("vhost_pin", "2")]
    assert ("emulator_pin", "1-3") in pins and pins.index(("emulator_pin", "1-3")) < pins.index(("vhost_pin", "1,3"))


def test_a_change_to_the_value_a_knob_already_has_is_refused_before_review(tmp_path):
    ep, _, _ = make([], [], tmp_path=tmp_path)
    out, _ = ep.toolbox.dispatch("propose_experiment", {
        "changes": [{"knob": "halt_poll_ns", "target": "host", "value": "200000"}],
        "hypothesis_id": "H1",
        "evidence_ids": ["E1"],
        "prediction": {"tenant": "t1", "metric": "p99_us", "expected": "improve"},
        "rationale": "no-op",
    })
    assert any("is already 200000, so this change would do nothing" in r for r in out["reasons"])
    assert not events(tmp_path, "review")


def test_the_brief_lists_the_current_configuration_and_flags_deviations_from_healthy(tmp_path, monkeypatch):
    from hyperion import healthy

    ep, _, _ = make([], [], tmp_path=tmp_path, start=False)
    ep.governor.start()
    ep.setup()
    ep.healthy = {"note": "n", "t1": {"p99_us": {"mean": 500.0, "range_of_12_window_means": [450.0, 550.0], "single_window_range": [400.0, 600.0]}}}
    brief = json.loads(ep._opening().split("\n", 1)[1])
    assert brief["current_config"]["halt_poll_ns@host"] == 200000
    flags = brief["outside_healthy_range"]
    assert flags and flags[0]["metric"] == "t1.p99_us" and flags[0]["healthy_mean"] == 500.0
    assert healthy.outside({"t1": {"p99_us": 500.0}}, ep.healthy) == []
