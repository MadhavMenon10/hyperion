from pathlib import Path

from hyperion.analysis import analyze, geomean_pct, goal_type, paired_ci, to_markdown
from hyperion.scenario import load_scenario

ROOT = Path(__file__).resolve().parents[1]


def catalog_scenarios(heldout=()):
    out = {}
    for path in sorted((ROOT / "scenarios").glob("*.yaml")):
        sc = load_scenario(path)
        sc.split = "heldout" if sc.task.scenario_id in heldout else "dev"
        out[sc.task.scenario_id] = sc
    return out


def g(tuner, sid, effect, kind="diagnose", correct=None, false_action=False, reverts=0):
    return {"tuner": tuner, "scenario_id": sid, "goal_effect_pct": effect, "kind": kind, "diagnosis_correct": correct, "false_action": false_action, "guard_reverts": reverts, "fair": True, "usd": 0.1}


def strong_agent_grades():
    rows = []
    plan = {"D2": "latency", "D12": "throughput", "G3": "efficiency"}
    for sid in plan:
        kind = "improve" if sid.startswith("G") else "diagnose"
        rows += [g("hyperion", sid, 40, kind, True if kind == "diagnose" else None), g("bayes_opt", sid, 10, kind, reverts=1), g("random_search", sid, 2, kind), g("one_shot_llm", sid, 5, kind, False if kind == "diagnose" else None)]
    rows += [g("hyperion", "N1", 0, "do_nothing"), g("bayes_opt", "N1", -5, "do_nothing", false_action=True, reverts=2), g("one_shot_llm", "N1", 0, "do_nothing")]
    return rows


def test_goal_types():
    sc = catalog_scenarios()
    assert goal_type(sc["D2"]) == "latency" and goal_type(sc["D12"]) == "throughput" and goal_type(sc["G3"]) == "efficiency"


def test_all_four_criteria_pass_for_a_clearly_better_agent():
    report = analyze(strong_agent_grades(), catalog_scenarios(heldout=("D2", "D12", "G3", "N1")))
    assert report["scope"] == "heldout"
    assert {k: v["status"] for k, v in report["criteria"].items()} == {
        "1_finds_the_cause": "pass", "2_fixes_more": "pass", "3_knows_when_to_stop": "pass", "4_loop_matters": "pass"}
    assert report["overall"] == "pass"
    assert "| hyperion |" in to_markdown(report)


def test_dev_scenarios_are_excluded_once_a_split_exists():
    rows = strong_agent_grades() + [g("hyperion", "D1", -50, "diagnose", False)]
    report = analyze(rows, catalog_scenarios(heldout=("D2", "D12", "G3", "N1")))
    assert "D1" not in report["scenarios"]


def test_false_actions_fail_criterion_three():
    rows = strong_agent_grades()
    rows += [g("hyperion", "N4", 0, "do_nothing", false_action=True), g("hyperion", "N2", 0, "do_nothing", false_action=True)]
    report = analyze(rows, catalog_scenarios(heldout=("D2", "D12", "G3", "N1", "N2", "N4")))
    assert report["criteria"]["3_knows_when_to_stop"]["status"] == "fail"


def test_missing_tuners_are_not_evaluable():
    rows = [r for r in strong_agent_grades() if r["tuner"] != "one_shot_llm"]
    report = analyze(rows, catalog_scenarios())
    assert report["criteria"]["1_finds_the_cause"]["status"] == "not_evaluable"
    assert report["overall"] == "not_evaluable"
    assert report["scope"].startswith("all")


def test_geomean_and_paired_ci():
    assert geomean_pct([]) is None
    assert geomean_pct([0.0, 0.0]) == 0.0
    ci = paired_ci({"a": 0.4, "b": 0.3, "c": 0.5}, {"a": 0.1, "b": 0.0, "c": 0.2})
    assert ci["ci_low_pct"] > 0 and ci["scenarios"] == 3
    assert paired_ci({"a": 1.0}, {"a": 0.0}) is None
