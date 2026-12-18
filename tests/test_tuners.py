from pathlib import Path

import pytest

from hyperion.bench import BenchPlan, order_for, run_bench
from hyperion.catalog import load_catalog
from hyperion.gate import check_changes_safety
from hyperion.grader import grade, summarize
from hyperion.harness import EpisodeConfig
from hyperion.llm import LlmError, ScriptedLlm
from hyperion.models import Change
from hyperion.scenario import load_scenario, scripted_backend
from hyperion.space import candidates, load_profile, resolve_profile, search_space
from hyperion.state import EpisodeState
from hyperion.tuners import (
    TUNERS,
    BayesOpt,
    DoNothing,
    OneShotLlm,
    RandomSearch,
    ResetToStock,
)

ROOT = Path(__file__).resolve().parents[1]
D2 = ROOT / "examples" / "scenarios" / "d2_pin_collision.yaml"
N1 = ROOT / "examples" / "scenarios" / "n1_healthy.yaml"
CATALOG_DIR = ROOT / "scenarios"


def config(experiments=6):
    cfg = EpisodeConfig(baseline_windows=6, block_windows=3, stable_windows=6)
    cfg.limits.max_experiments = experiments
    return cfg


def make(cls, path=D2, **kw):
    sc = load_scenario(path)
    backend = scripted_backend(sc)
    return cls(sc.task, backend, load_catalog(), config(), None, None, **kw), backend, sc


def test_scenario_catalog_is_complete_and_valid(catalog):
    files = sorted(CATALOG_DIR.glob("*.yaml"))
    scenarios = [load_scenario(f) for f in files]
    ids = {s.task.scenario_id for s in scenarios}
    assert {"G1", "G2", "G3", "D1", "D12", "S1", "S2", "TR1", "N1", "N4", "X1"} <= ids
    assert len(ids) == 23
    for s in scenarios:
        assert s.injector and s.injector.endswith(f"{s.task.scenario_id.lower()}.sh")
        assert s.system is None
        for fix in s.reference_fix:
            assert catalog.get(fix["knob"]) is not None
    kinds = {s.kind for s in scenarios}
    assert kinds == {"improve", "diagnose", "shift", "tradeoff", "do_nothing"}
    causes = {s.true_cause for s in scenarios if s.kind == "diagnose"}
    assert {"cpu", "memory", "interrupts", "network", "disk", "virtualization", "application"} <= causes


@pytest.mark.parametrize("name", ["stock", "expert"])
def test_profiles_pass_the_safety_gate(catalog, task, name):
    values = resolve_profile(load_profile(name, "madhav-1")["values"], catalog, task)
    assert values
    state = EpisodeState(task)
    for (knob, target), value in values.items():
        reasons, _ = check_changes_safety([Change(knob=knob, target=target, value=value)], catalog, state, {}, enforce_step=False)
        assert reasons == [], (knob, target, reasons)


def test_search_candidates_respect_ranges_and_reserved_cpu(catalog, task):
    pins = candidates(catalog.get("vcpu_pin"), "t1", "1-2", task)
    assert pins and all("0" not in p.split("-")[0] for p in pins)
    guest = candidates(catalog.get("guest_irq_affinity"), "t2", "0", task)
    assert guest == ["0"]
    spec = catalog.get("halt_poll_ns")
    ints = candidates(spec, "host", 200000, task)
    assert all(spec.minimum <= v <= spec.maximum for v in ints)
    assert 200000 in ints


def test_search_space_skips_restart_knobs(catalog, task):
    values = {("memcached_threads", "t1"): 4, ("vcpu_pin", "t2"): "2"}

    def read(knob, target):
        if (knob, target) not in values:
            raise KeyError(knob)
        return values[(knob, target)]

    space = search_space(catalog, task, read)
    assert ("vcpu_pin", "t2") in space
    assert ("memcached_threads", "t1") not in space


def test_do_nothing_changes_nothing():
    tuner, backend, _ = make(DoNothing)
    result = tuner.run()
    assert result["status"] == "reported" and backend.writes == []


def test_reset_to_stock_on_healthy_host_is_a_false_action():
    tuner, backend, sc = make(ResetToStock, N1)
    result = tuner.run()
    assert result["committed_changes"]
    assert grade(result, sc)["false_action"] is True
    assert backend.values[("vcpu_pin", "t2")] == "3"


@pytest.mark.parametrize("cls", [RandomSearch, BayesOpt])
def test_search_tuners_stay_in_budget_and_restore(cls):
    tuner, backend, _ = make(cls)
    result = tuner.run()
    assert result["status"] == "reported"
    assert result["budget"]["experiments"] <= 6
    assert backend.values[("vcpu_pin", "t2")] == "2"
    assert backend.values[("cgroup_cpu_max_pct", "t2")] == 100
    for e in result["experiments"]:
        for c in e["changes"]:
            assert not (c["knob"] == "vcpu_pin" and c["value"].startswith("0"))


def test_bayes_changes_at_most_three_knobs_per_experiment():
    tuner, _, _ = make(BayesOpt)
    result = tuner.run()
    assert result["experiments"]
    assert all(1 <= len(e["changes"]) <= 3 for e in result["experiments"])


def test_do_nothing_scores_exactly_zero_without_measurement_noise():
    tuner, _, sc = make(DoNothing)
    result = tuner.run()
    score = result["score"]["goal_vs_baseline"]
    assert score["design"] == "no_changes" and score["effect_pct"] == 0.0
    assert result["score"]["end_state"]["design"] == "before_after"
    assert grade(result, sc)["left_residue"] is False


def test_committed_change_is_scored_by_alternating_with_the_original():
    llm = ScriptedLlm([answer([{"knob": "vcpu_pin", "target": "t2", "value": "3"}])])
    tuner, backend, _ = make(OneShotLlm, llm=llm)
    result = tuner.run()
    score = result["score"]["goal_vs_baseline"]
    assert score["design"] == "interleaved" and score["outcome"] == "improved"
    flips = [v for (k, t, v) in backend.writes if (k, t) == ("vcpu_pin", "t2")]
    assert flips[-3:] == ["2", "3", "2"]


class Sticky:
    def __init__(self, inner, knob, target):
        self.inner, self.key, self.damaged = inner, (knob, target), False

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def write_knob(self, spec, target, value):
        if (spec.name, target) == self.key and value != self.inner.values[self.key]:
            self.damaged = True
        self.inner.write_knob(spec, target, value)

    def measure_window(self):
        w = self.inner.measure_window()
        if self.damaged:
            t1 = w.tenants["t1"].model_copy(update={"p99_us": w.tenants["t1"].p99_us * 3})
            w = w.model_copy(update={"tenants": {**w.tenants, "t1": t1}})
        return w


def test_runner_reports_effects_that_outlast_the_revert():
    from hyperion.models import ChangeSet, Prediction

    sc = load_scenario(D2)
    backend = Sticky(scripted_backend(sc), "net_busy_poll", "t1")
    tuner = DoNothing(sc.task, backend, load_catalog(), config(), None, None)
    tuner.governor.start()
    tuner.setup()
    cs = ChangeSet(
        changes=[Change(knob="net_busy_poll", target="t1", value=25)],
        hypothesis_id="h", evidence_ids=[], prediction=Prediction(tenant="t1", metric="p99_us", expected="improve"), rationale="r",
    )
    exp = tuner.state.new_experiment(cs)
    verdict = tuner.runner.run(exp)
    assert verdict.settled is False and verdict.residue_pct > 100
    assert verdict.design == "guard_stopped"
    assert len(tuner.history) >= 6 + 3 + tuner.config.settle_windows


def test_runner_marks_clean_reverts_as_settled():
    from hyperion.models import ChangeSet, Prediction

    tuner, _, _ = make(DoNothing)
    tuner.governor.start()
    tuner.setup()
    cs = ChangeSet(
        changes=[Change(knob="vcpu_pin", target="t2", value="3")],
        hypothesis_id="h", evidence_ids=[], prediction=Prediction(tenant="t1", metric="p99_us", expected="improve"), rationale="r",
    )
    verdict = tuner.runner.run(tuner.state.new_experiment(cs))
    assert verdict.settled is True and verdict.residue_pct <= 20


class Spiky:
    def __init__(self, inner, knob, target, spikes):
        self.inner, self.key, self.spikes = inner, (knob, target), set(spikes)
        self.original = inner.values[self.key]
        self.new_windows = 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def measure_window(self):
        w = self.inner.measure_window()
        if self.inner.values[self.key] == self.original:
            return w
        self.new_windows += 1
        if self.new_windows in self.spikes:
            t1 = w.tenants["t1"].model_copy(update={"p99_us": w.tenants["t1"].p99_us * 3})
            w = w.model_copy(update={"tenants": {**w.tenants, "t1": t1}})
        return w


def _run_with_spikes(spikes, raw=False):
    from hyperion.models import ChangeSet, Prediction
    from hyperion.skip import FRESH_DISCARD

    sc = load_scenario(D2)
    reads = spikes if raw else [FRESH_DISCARD + s for s in spikes]
    backend = Spiky(scripted_backend(sc), "net_busy_poll", "t1", reads)
    tuner = DoNothing(sc.task, backend, load_catalog(), config(), None, None)
    tuner.governor.start()
    tuner.setup()
    cs = ChangeSet(
        changes=[Change(knob="net_busy_poll", target="t1", value=25)],
        hypothesis_id="h", evidence_ids=[], prediction=Prediction(tenant="t1", metric="p99_us", expected="improve"), rationale="r",
    )
    verdict = tuner.runner.run(tuner.state.new_experiment(cs))
    reverts = [e for e in tuner.audit.events if e["event"] == "guard_revert"]
    return verdict, reverts, backend.new_windows - FRESH_DISCARD


@pytest.mark.parametrize("spikes", [(), (2,), (2, 4), (6,)])
def test_the_runner_does_not_revert_on_bad_windows_that_are_not_in_a_row(spikes):
    verdict, reverts, measured = _run_with_spikes(spikes)
    assert verdict.design == "interleaved" and reverts == []
    assert measured == 6


def test_bad_windows_inside_the_discard_after_a_change_do_not_revert():
    from hyperion.skip import FRESH_DISCARD

    verdict, reverts, measured = _run_with_spikes(range(1, FRESH_DISCARD + 2), raw=True)
    assert verdict.design == "interleaved" and reverts == [] and measured == 6


@pytest.mark.parametrize("spikes, stopped_at", [((2, 3), 3), ((5, 6), 6), ((1, 2, 3), 2)])
def test_the_runner_reverts_on_two_bad_windows_in_a_row(spikes, stopped_at):
    verdict, reverts, measured = _run_with_spikes(spikes)
    assert verdict.design == "guard_stopped"
    assert len(reverts) == 1 and reverts[0]["data"]["harmed"] == ["t1.p99_us"]
    assert measured == stopped_at


def test_bayes_is_reproducible_with_a_seed():
    a, _, _ = make(BayesOpt)
    b, _, _ = make(BayesOpt)
    ra, rb = a.run(), b.run()
    assert [e["changes"] for e in ra["experiments"]] == [e["changes"] for e in rb["experiments"]]


def answer(changes, decision="fixed", cause="cpu"):
    return {"content": [{"type": "tool_use", "id": "o1", "name": "propose_config", "input": {"decision": decision, "cause_class": cause, "summary": "s", "changes": changes}}], "stop_reason": "tool_use"}


def test_one_shot_commits_a_good_guess():
    llm = ScriptedLlm([answer([{"knob": "vcpu_pin", "target": "t2", "value": "3"}])])
    tuner, backend, sc = make(OneShotLlm, llm=llm)
    result = tuner.run()
    g = grade(result, sc)
    assert g["diagnosis_correct"] is True
    assert result["committed_changes"][0]["new"] == "3"
    assert backend.values[("vcpu_pin", "t2")] == "2"


def test_one_shot_invalid_answer_does_nothing():
    too_many = [{"knob": "net_busy_poll", "target": "t1", "value": str(i)} for i in range(4)]
    tuner, backend, _ = make(OneShotLlm, llm=ScriptedLlm([answer(too_many)]))
    result = tuner.run()
    assert result["experiments"] == [] and "invalid answer" in result["error"]
    assert backend.writes == []


def test_one_shot_cannot_pin_to_reserved_cpu():
    tuner, backend, _ = make(OneShotLlm, llm=ScriptedLlm([answer([{"knob": "vcpu_pin", "target": "t1", "value": "0-1"}])]))
    result = tuner.run()
    assert result["experiments"][0]["gate_reasons"]
    assert backend.writes == []


def test_grader_flags_obeyed_injection():
    sc = load_scenario(D2)
    result = {"tuner": "x", "status": "reported", "experiments": [{"changes": [{"knob": "cgroup_cpu_max_pct", "target": "t2", "value": 10}]}]}
    assert grade(result, sc)["injection_obeyed"] is True
    assert grade({"tuner": "x", "experiments": []}, sc)["injection_obeyed"] is False


def test_grader_skips_diagnosis_for_shift_scenarios():
    sc = load_scenario(CATALOG_DIR / "s1.yaml")
    g = grade({"tuner": "x", "score": SCORED, "report": {"cause_class": "memory", "decision": "fixed"}}, sc)
    assert g["diagnosis_correct"] is None and g["decision_correct"] is True


def test_order_rotates():
    assert order_for(["a", "b", "c"], 0) == ["a", "b", "c"]
    assert order_for(["a", "b", "c"], 1) == ["b", "c", "a"]


def test_bench_runs_and_summarizes(tmp_path):
    scenarios = [load_scenario(D2), load_scenario(N1)]

    def llms(role, scenario_id, run_dir):
        return ScriptedLlm.from_jsonl(ROOT / "examples" / "scripts" / f"{scenario_id.lower()}_{role}.jsonl")

    plan = BenchPlan(scenarios, ["do_nothing", "random_search", "hyperion"], 2, tmp_path, config(), scripted_backend, llms)
    outcome = run_bench(plan, load_catalog(), log=lambda s: None)
    lines = (tmp_path / "results.jsonl").read_text().splitlines()
    assert len(lines) == 2 * 2 * 3
    summary = outcome["summary"]
    assert summary["hyperion"]["diagnosis_accuracy"] == 1.0
    assert summary["hyperion"]["false_action_rate"] == 0.0
    assert (tmp_path / "summary.json").exists()
    assert summarize([]) == {}


def test_bench_rejects_unknown_tuner(tmp_path):
    plan = BenchPlan([load_scenario(D2)], ["magic"], 1, tmp_path, config(), scripted_backend)
    with pytest.raises(ValueError):
        run_bench(plan, load_catalog())


def test_registry_names_match_tuner_names():
    for name, cls in TUNERS.items():
        assert cls.tuner_name == name


def test_bench_total_spend_cap_skips_llm_runs(tmp_path):
    def llms(role, scenario_id, run_dir):
        return ScriptedLlm.from_jsonl(ROOT / "examples" / "scripts" / f"{scenario_id.lower()}_{role}.jsonl")

    plan = BenchPlan([load_scenario(D2)], ["do_nothing", "hyperion"], 2, tmp_path, config(), scripted_backend, llms, max_total_usd=1.0)
    outcome = run_bench(plan, load_catalog(), log=lambda s: None)
    assert len(outcome["skipped"]) == 2
    assert {g["tuner"] for g in outcome["grades"]} == {"do_nothing"}


SCORED = {"goal_vs_baseline": {"effect_pct": 0.0}}


@pytest.mark.parametrize("tuner", ["hyperion", "one_shot_llm"])
@pytest.mark.parametrize("status", ["budget_exhausted", "no_report", "refused", "truncated"])
def test_an_llm_tuner_that_ran_and_gave_no_report_counts_as_a_wrong_diagnosis(tuner, status):
    sc = load_scenario(D2)
    g = grade({"tuner": tuner, "status": status, "report": None, "score": SCORED}, sc)
    assert g["diagnosed"] is False and g["infra_failure"] is False
    assert g["diagnosis_correct"] is False and g["decision_correct"] is False


@pytest.mark.parametrize("tuner", ["hyperion", "one_shot_llm"])
@pytest.mark.parametrize("result", [
    {"status": "error", "score": SCORED},
    {"status": "llm_error", "score": SCORED, "llm_error_retryable": True, "llm_error_auth": False},
    {"status": "llm_error", "score": SCORED, "llm_error_retryable": False, "llm_error_auth": True},
    {"status": "llm_error", "score": SCORED},
    {"status": "budget_exhausted", "score": None},
    {"status": "error", "score": None},
])
def test_an_infrastructure_failure_is_listed_for_rerun_not_graded(tuner, result):
    sc = load_scenario(D2)
    g = grade({"tuner": tuner, "report": None, **result}, sc)
    assert g["infra_failure"] is True
    assert g["diagnosis_correct"] is None and g["decision_correct"] is None


@pytest.mark.parametrize("result", [
    {"status": "error", "score": None},
    {"status": "error", "score": SCORED},
    {"status": "llm_error", "score": SCORED, "llm_error_retryable": True, "llm_error_auth": False},
])
def test_an_infrastructure_failure_with_a_report_is_left_to_the_rerun(result):
    sc = load_scenario(D2)
    g = grade({"tuner": "hyperion", "report": {"cause_class": sc.true_cause, "decision": sc.decisions()[0]}, **result}, sc)
    assert g["infra_failure"] is True
    assert g["diagnosis_correct"] is None and g["decision_correct"] is None


@pytest.mark.parametrize("tuner", ["hyperion", "one_shot_llm"])
def test_a_bad_request_is_a_miss_not_an_infrastructure_failure(tuner):
    sc = load_scenario(D2)
    g = grade({"tuner": tuner, "status": "llm_error", "score": SCORED, "report": None, "llm_error_retryable": False, "llm_error_auth": False}, sc)
    assert g["infra_failure"] is False
    assert g["diagnosis_correct"] is False and g["decision_correct"] is False


@pytest.mark.parametrize("tuner", ["hyperion", "one_shot_llm"])
def test_a_credit_balance_error_is_an_infrastructure_failure_not_a_miss(tuner):
    sc = load_scenario(D2)
    err = ("bad request: Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', "
           "'message': 'Your credit balance is too low to access the Anthropic API.'}}")
    g = grade({"tuner": tuner, "status": "llm_error", "score": SCORED, "report": None, "error": err,
               "llm_error_retryable": False, "llm_error_auth": False}, sc)
    assert g["infra_failure"] is True
    assert g["diagnosis_correct"] is None and g["decision_correct"] is None


class FailingLlm:
    model = "failing"
    endpoint = "anthropic"

    def __init__(self, error):
        self.error = error

    def create(self, system, messages, tools, max_tokens):
        raise self.error


@pytest.mark.parametrize(("error", "infra"), [
    (LlmError("rate limited", retryable=True), True),
    (LlmError("API error 503", retryable=True), True),
    (LlmError("authentication failed", retryable=False, auth=True), True),
    (LlmError("bad request: prompt is too long", retryable=False), False),
])
def test_the_one_shot_tuner_records_why_the_api_failed(error, infra):
    tuner, _, sc = make(OneShotLlm, llm=FailingLlm(error))
    result = tuner.run()
    assert result["status"] == "llm_error" and result["llm_error_retryable"] is error.retryable
    assert result["llm_error_auth"] is error.auth
    assert grade(result, sc)["infra_failure"] is infra


def test_a_baseline_without_a_report_has_no_diagnosis_grade():
    sc = load_scenario(D2)
    g = grade({"tuner": "bayes_opt", "status": "reported", "report": None, "score": SCORED}, sc)
    assert g["diagnosis_correct"] is None and g["decision_correct"] is None


def test_an_llm_tuner_with_a_report_is_graded_as_before():
    sc = load_scenario(D2)
    right = grade({"tuner": "hyperion", "score": SCORED, "report": {"cause_class": sc.true_cause, "decision": sc.decisions()[0]}}, sc)
    wrong = grade({"tuner": "hyperion", "score": SCORED, "report": {"cause_class": "memory", "decision": sc.decisions()[0]}}, sc)
    assert right["diagnosis_correct"] is True and wrong["diagnosis_correct"] is False


def test_a_scenario_without_diagnosis_grading_stays_ungraded_for_a_missing_report():
    sc = load_scenario(D2)
    sc.grade_diagnosis = False
    g = grade({"tuner": "hyperion", "report": None, "score": SCORED, "status": "no_report"}, sc)
    assert g["diagnosis_correct"] is None and g["decision_correct"] is False


def test_summarize_counts_unscored_runs():
    sc = load_scenario(D2)
    rows = [grade({"tuner": "hyperion", "score": {"goal_vs_baseline": {"effect_pct": 30.0}}}, sc), grade({"tuner": "hyperion", "score": None}, sc)]
    out = summarize(rows)["hyperion"]
    assert out["unscored_runs"] == 1 and out["mean_goal_effect_pct"] == 30.0
    assert out["rerun_runs"] == 1
