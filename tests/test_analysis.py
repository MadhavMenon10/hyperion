import math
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


def diagnosis_rows(tuner, hits, total):
    return [g(tuner, "D2", 20, "diagnose", i < hits) for i in range(total)]


def criterion_one(a_hits, a_total, o_hits, o_total, **rules):
    rows = diagnosis_rows("hyperion", a_hits, a_total) + diagnosis_rows("one_shot_llm", o_hits, o_total)
    return analyze(rows, catalog_scenarios(), **rules)["criteria"]["1_finds_the_cause"]


def mixed_grades():
    plan = {"D2": (60, "diagnose"), "D1": (-30, "diagnose"), "D12": (40, "diagnose"), "G3": (40, "improve")}
    rows = []
    for sid, (effect, kind) in plan.items():
        rows += [g("hyperion", sid, effect, kind, True if kind == "diagnose" else None)]
        rows += [g(t, sid, 10, kind, False if kind == "diagnose" else None) for t in ("bayes_opt", "random_search", "one_shot_llm")]
    return rows


def test_wilson_matches_the_numbers_in_decision_6():
    from hyperion.analysis import wilson

    assert [round(wilson(k, n)[0], 3) for k, n in ((9, 10), (10, 10), (18, 20), (20, 20))] == [0.596, 0.722, 0.699, 0.839]
    assert wilson(0, 10)[0] == 0.0 and wilson(10, 10)[1] == 1.0


def test_paired_ci_is_positive_when_the_first_argument_is_better():
    better = paired_ci({"a": 0.4, "b": 0.5, "c": 0.45}, {"a": 0.1, "b": 0.2, "c": 0.15})
    worse = paired_ci({"a": 0.1, "b": 0.2, "c": 0.15}, {"a": 0.4, "b": 0.5, "c": 0.45})
    assert better["diff_pct"] > 0 and better["ci_low_pct"] > 0
    assert worse["diff_pct"] < 0 and worse["ci_high_pct"] < 0


def test_the_difference_interval_for_two_rates():
    from hyperion.analysis import newcombe_diff

    clear = newcombe_diff(10, 10, 2, 10)
    assert clear["diff"] == 0.8 and clear["low"] > 0
    close = newcombe_diff(9, 10, 5, 10)
    assert close["diff"] == 0.4 and close["low"] <= 0 < close["high"]


def test_criterion_two_fails_when_the_point_estimate_wins_but_the_interval_includes_zero():
    rows = mixed_grades()
    sc = catalog_scenarios()
    scores = {t: {r["scenario_id"]: math.log(1 + r["goal_effect_pct"] / 100) for r in rows if r["tuner"] == t} for t in ("hyperion", "bayes_opt", "random_search")}
    for other in ("bayes_opt", "random_search"):
        ci = paired_ci(scores["hyperion"], scores[other])
        assert ci["diff_pct"] > 0 and ci["ci_low_pct"] <= 0
    c = analyze(rows, sc)["criteria"]["2_fixes_more"]
    assert c["geomean_goal_effect_pct"]["hyperion"] > c["geomean_goal_effect_pct"]["bayes_opt"]
    assert all(c["wins_over_bayes_by_goal_type"].values())
    assert c["status"] == "fail"


def test_criterion_four_fails_when_the_point_estimate_wins_but_the_interval_includes_zero():
    c = analyze(mixed_grades(), catalog_scenarios())["criteria"]["4_loop_matters"]
    assert c["hyperion"] > c["one_shot_llm"] and c["ci"]["ci_low_pct"] <= 0
    assert c["status"] == "fail"


def test_criteria_two_and_four_need_the_interval_to_exist():
    rows = [r for r in strong_agent_grades() if r["scenario_id"] == "D2"]
    rows += [g(t, "N1", 0, "do_nothing") for t in ("hyperion", "bayes_opt", "random_search", "one_shot_llm")]
    report = analyze(rows, catalog_scenarios())
    assert report["criteria"]["2_fixes_more"]["status"] == "not_evaluable"
    assert report["criteria"]["4_loop_matters"]["status"] == "not_evaluable"
    assert "2 scenarios" in report["criteria"]["4_loop_matters"]["missing"][0]


def test_criterion_one_needs_the_difference_interval_by_default():
    c = criterion_one(9, 10, 5, 10)
    assert c["hyperion"] > c["one_shot_llm"] and c["difference_vs_one_shot"]["low"] <= 0
    assert c["status"] == "fail"
    assert criterion_one(9, 10, 5, 10, comparison_rule="point")["status"] == "pass"
    assert criterion_one(10, 10, 0, 10)["status"] == "pass"


def test_criterion_one_rate_rule_point_or_lower_bound():
    point = criterion_one(9, 10, 0, 10)
    assert point["status"] == "pass" and point["hyperion_rate"]["wilson_low"] == 0.596
    assert criterion_one(9, 10, 0, 10, rate_rule="lower_bound")["status"] == "fail"
    assert criterion_one(10, 10, 0, 10, rate_rule="lower_bound")["status"] == "pass"
    assert "limitation" not in point["hyperion_rate"]
    small = criterion_one(5, 5, 0, 5)
    assert small["status"] == "pass" and "below the target 0.7" in small["hyperion_rate"]["limitation"]


def test_criterion_three_reports_the_wilson_interval_and_the_flag_changes_the_rule():
    rows = strong_agent_grades()
    rows = [r for r in rows if r["scenario_id"] != "N1"]
    rows += [g("hyperion", "N1", 0, "do_nothing") for _ in range(9)] + [g("hyperion", "N1", 0, "do_nothing", false_action=True)]
    rows += [g("bayes_opt", "N1", -5, "do_nothing", false_action=True, reverts=2), g("one_shot_llm", "N1", 0, "do_nothing")]
    c = analyze(rows, catalog_scenarios())["criteria"]["3_knows_when_to_stop"]
    assert c["status"] == "pass" and c["kept_no_change_rate"] == 0.9
    assert (c["kept_rate"]["successes"], c["kept_rate"]["n"], c["kept_rate"]["wilson_low"]) == (9, 10, 0.596)
    assert "below the target 0.8" in c["kept_rate"]["limitation"]
    assert analyze(rows, catalog_scenarios(), rate_rule="lower_bound")["criteria"]["3_knows_when_to_stop"]["status"] == "fail"


def test_the_markdown_report_shows_the_intervals():
    report = analyze(strong_agent_grades(), catalog_scenarios(heldout=("D2", "D12", "G3", "N1")))
    text = to_markdown(report)
    assert "## Intervals" in text and "95% Wilson interval" in text and "positive favors Hyperion" in text
    assert "2_fixes_more ci_vs_bayes" in text and "4_loop_matters ci" in text
    assert report["rules"] == {"rate_rule": "point", "comparison_rule": "interval"}


def test_an_unknown_rule_is_refused():
    import pytest

    with pytest.raises(ValueError, match="rate_rule"):
        analyze([], {}, rate_rule="lenient")
    with pytest.raises(ValueError, match="comparison_rule"):
        analyze([], {}, comparison_rule="lenient")
