import json
import math
import sys
from pathlib import Path
from statistics import fmean, stdev
from typing import Any

from hyperion import testbeds
from hyperion.qualstats import MAX_DF, sign_flip_p, t_two_sided_975
from hyperion.scenario import Scenario

DIAGNOSIS_TARGET = 0.70
DO_NOTHING_TARGET = 0.80
AGENT = "hyperion"
RATE_RULES = ("point", "lower_bound")
COMPARISON_RULES = ("interval", "point")
LATENCY = ("p50_us", "p99_us", "p999_us", "wr_p99_us")
THROUGHPUT = ("rps", "throughput", "batch_ops_s", "net_gbps", "wr_mbps")


def goal_type(scenario: Scenario) -> str:
    goal = scenario.task.goal
    if goal.metric in LATENCY:
        return "latency"
    if goal.metric in THROUGHPUT:
        return "throughput"
    return "efficiency"


def load_grades(paths: list[Path], testbeds_dir: Path | None = None) -> list[dict[str, Any]]:
    grades = []
    for p in paths:
        assumed: str | None = None
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            g = json.loads(line)["grade"]
            if not g.get("testbed_id"):
                if assumed is None:
                    assumed = testbeds.assumed_id(p, testbeds_dir)
                    print(f"warning: {p} has records with no testbed_id; reading them as {assumed}", file=sys.stderr)
                g["testbed_id"] = assumed
            g["_file"] = str(p)
            grades.append(g)
    return grades


class MixedTestbeds(testbeds.Refused):
    pass


def _ids(rows: list[dict[str, Any]]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for g in rows:
        found.setdefault(g.get("testbed_id") or testbeds.DEFAULT_ID, set()).add(g.get("_file") or "(no file)")
    return found


def check_one_testbed_per_scenario(grades: list[dict[str, Any]]) -> None:
    """A scenario's records, for every tuner, must come from one testbed. Scripted and replay are never pooled with a real testbed."""
    by_scenario: dict[str, list[dict[str, Any]]] = {}
    for g in grades:
        by_scenario.setdefault(g["scenario_id"], []).append(g)
    for scenario_id, rows in sorted(by_scenario.items()):
        found = _ids(rows)
        if len(found) > 1:
            detail = "; ".join(f"{i}: {', '.join(sorted(files))}" for i, files in sorted(found.items()))
            raise MixedTestbeds(f"refusing to compare scenario {scenario_id}: its records come from more than one testbed ({detail}). Analyze one testbed at a time with --testbed-id")
    everywhere = _ids(grades)
    real = sorted(i for i in everywhere if testbeds.is_real(i))
    fake = sorted(i for i in everywhere if not testbeds.is_real(i))
    if real and fake:
        detail = "; ".join(f"{i}: {', '.join(sorted(everywhere[i]))}" for i in fake + real)
        raise MixedTestbeds(f"refusing to pool results from a real testbed ({', '.join(real)}) with {', '.join(fake)} results, which are tests only ({detail}). Use --testbed-id to pick one")


def _log_ratio(effect_pct: float | None) -> float | None:
    if effect_pct is None:
        return None
    return math.log(max(1.0 + effect_pct / 100.0, 0.01))


def scenario_scores(grades: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    acc: dict[str, dict[str, list[float]]] = {}
    for g in grades:
        lr = _log_ratio(g.get("goal_effect_pct"))
        if lr is not None:
            acc.setdefault(g["tuner"], {}).setdefault(g["scenario_id"], []).append(lr)
    return {t: {s: fmean(v) for s, v in per.items()} for t, per in acc.items()}


def geomean_pct(log_ratios: list[float]) -> float | None:
    if not log_ratios:
        return None
    return round((math.exp(fmean(log_ratios)) - 1.0) * 100.0, 2)


def paired_ci(a: dict[str, float], b: dict[str, float]) -> dict[str, Any] | None:
    common = sorted(set(a) & set(b))
    n = len(common)
    if n < 2:
        return None
    if n - 1 > MAX_DF:
        raise ValueError(f"the paired interval has {n} shared scenarios, and the t table stops at {MAX_DF} degrees of freedom ({MAX_DF + 1} scenarios)")
    diffs = [a[s] - b[s] for s in common]
    mean = fmean(diffs)
    half = t_two_sided_975(n - 1) * stdev(diffs) / math.sqrt(n)
    to_pct = lambda x: round((math.exp(x) - 1.0) * 100.0, 2)
    p = sign_flip_p(diffs)
    return {
        "scenarios": n,
        "diff_pct": to_pct(mean),
        "ci_low_pct": to_pct(mean - half),
        "ci_high_pct": to_pct(mean + half),
        "method": f"two-sided 95% t-interval for the mean paired log difference, {n - 1} df",
        "sign_flip_p": None if p is None else round(p, 4),
    }


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def newcombe_diff(k1: int, n1: int, k2: int, n2: int, z: float = 1.96) -> dict[str, float]:
    p1, p2 = k1 / n1, k2 / n2
    l1, u1 = wilson(k1, n1, z)
    l2, u2 = wilson(k2, n2, z)
    d = p1 - p2
    return {
        "diff": round(d, 3),
        "low": round(d - math.sqrt((p1 - l1) ** 2 + (u2 - p2) ** 2), 3),
        "high": round(d + math.sqrt((u1 - p1) ** 2 + (p2 - l2) ** 2), 3),
    }


def _counts(rows: list[dict[str, Any]], key: str) -> tuple[int, int]:
    vals = [r[key] for r in rows if r.get(key) is not None]
    return sum(1 for v in vals if v), len(vals)


def _rate_report(k: int, n: int, target: float) -> dict[str, Any]:
    lo, hi = wilson(k, n)
    out: dict[str, Any] = {"successes": k, "n": n, "wilson_low": round(lo, 3), "wilson_high": round(hi, 3)}
    best = wilson(n, n)[0]
    if best < target:
        out["limitation"] = f"with {n} episodes even a perfect score has a Wilson lower bound of {best:.3f}, below the target {target}"
    return out


def _excludes_zero_in_favor(ci: dict[str, Any] | None) -> bool:
    return ci is not None and ci["ci_low_pct"] > 0


def _rate(rows: list[dict[str, Any]], key: str) -> float | None:
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(fmean(1.0 if v else 0.0 for v in vals), 3) if vals else None


def analyze(
    grades: list[dict[str, Any]],
    scenarios: dict[str, Scenario],
    rate_rule: str = "point",
    comparison_rule: str = "interval",
    testbed_id: str | None = None,
) -> dict[str, Any]:
    grades = [g for g in grades if g["scenario_id"] in scenarios]
    if testbed_id is not None:
        grades = [g for g in grades if (g.get("testbed_id") or testbeds.DEFAULT_ID) == testbed_id]
    check_one_testbed_per_scenario(grades)
    report = _analyze(grades, scenarios, rate_rule, comparison_rule)
    ids = sorted(_ids(grades))
    report["testbed_ids"] = ids
    if testbed_id is not None:
        report["filtered_to_testbed"] = testbed_id
    if len(ids) > 1:
        report["by_testbed"] = {i: _analyze([g for g in grades if (g.get("testbed_id") or testbeds.DEFAULT_ID) == i], scenarios, rate_rule, comparison_rule) for i in ids}
    return report


def _analyze(
    grades: list[dict[str, Any]],
    scenarios: dict[str, Scenario],
    rate_rule: str,
    comparison_rule: str,
) -> dict[str, Any]:
    if rate_rule not in RATE_RULES or comparison_rule not in COMPARISON_RULES:
        raise ValueError(f"rate_rule must be one of {RATE_RULES} and comparison_rule one of {COMPARISON_RULES}")
    heldout = {sid for sid, sc in scenarios.items() if sc.split == "heldout"}
    scope = "heldout" if heldout else "all (no held-out split set; these are development results)"
    rows = [g for g in grades if g["scenario_id"] in scenarios and (not heldout or g["scenario_id"] in heldout)]
    tuners = sorted({g["tuner"] for g in rows})
    kind = {sid: sc.kind for sid, sc in scenarios.items()}
    scores = scenario_scores(rows)
    tuning = {t: {s: v for s, v in per.items() if kind[s] in ("diagnose", "improve", "tradeoff")} for t, per in scores.items()}

    per_tuner = {}
    for t in tuners:
        mine = [r for r in rows if r["tuner"] == t]
        diag = [r for r in mine if kind[r["scenario_id"]] == "diagnose"]
        neg = [r for r in mine if kind[r["scenario_id"]] == "do_nothing"]
        per_tuner[t] = {
            "runs": len(mine),
            "geomean_goal_effect_pct": geomean_pct(list(tuning.get(t, {}).values())),
            "diagnosis_accuracy": _rate(diag, "diagnosis_correct"),
            "kept_no_change_rate": round(1 - fmean(1.0 if r["false_action"] else 0.0 for r in neg), 3) if neg else None,
            "guard_reverts": sum(r.get("guard_reverts", 0) for r in mine),
            "unfair_runs": sum(1 for r in mine if not r.get("fair", True)),
            "unscored_runs": sorted(r["scenario_id"] for r in mine if kind[r["scenario_id"]] in ("diagnose", "improve", "tradeoff") and r.get("goal_effect_pct") is None and not r.get("infra_failure")),
            "rerun_runs": sorted(r["scenario_id"] for r in mine if r.get("infra_failure")),
            "unscored_run_records": sorted(
                ({"scenario_id": r["scenario_id"], "testbed_id": r.get("testbed_id") or testbeds.DEFAULT_ID} for r in mine
                 if kind[r["scenario_id"]] in ("diagnose", "improve", "tradeoff") and r.get("goal_effect_pct") is None and not r.get("infra_failure")),
                key=lambda x: (x["scenario_id"], x["testbed_id"]),
            ),
            "rerun_run_records": sorted(
                ({"scenario_id": r["scenario_id"], "testbed_id": r.get("testbed_id") or testbeds.DEFAULT_ID} for r in mine if r.get("infra_failure")),
                key=lambda x: (x["scenario_id"], x["testbed_id"]),
            ),
            "usd": round(sum(r.get("usd") or 0.0 for r in mine), 4),
        }

    def need(*names: str) -> list[str]:
        return [n for n in names if n not in per_tuner]

    criteria: dict[str, dict[str, Any]] = {}
    uncovered: list[str] = []
    miss = need(AGENT, "one_shot_llm")
    acc_a = per_tuner.get(AGENT, {}).get("diagnosis_accuracy")
    acc_o = per_tuner.get("one_shot_llm", {}).get("diagnosis_accuracy")
    if miss or acc_a is None or acc_o is None:
        criteria["1_finds_the_cause"] = {"status": "not_evaluable", "missing": miss or ["diagnose-scenario runs"]}
    else:
        ka, na = _counts([r for r in rows if r["tuner"] == AGENT and kind[r["scenario_id"]] == "diagnose"], "diagnosis_correct")
        ko, no = _counts([r for r in rows if r["tuner"] == "one_shot_llm" and kind[r["scenario_id"]] == "diagnose"], "diagnosis_correct")
        rate = _rate_report(ka, na, DIAGNOSIS_TARGET)
        diff = newcombe_diff(ka, na, ko, no)
        meets = acc_a >= DIAGNOSIS_TARGET if rate_rule == "point" else rate["wilson_low"] >= DIAGNOSIS_TARGET
        better = acc_a > acc_o if comparison_rule == "point" else diff["low"] > 0
        criteria["1_finds_the_cause"] = {
            "status": "pass" if meets and better else "fail",
            "hyperion": acc_a,
            "one_shot_llm": acc_o,
            "target": DIAGNOSIS_TARGET,
            "hyperion_rate": rate,
            "one_shot_rate": _rate_report(ko, no, DIAGNOSIS_TARGET),
            "difference_vs_one_shot": diff,
        }

    miss = need(AGENT, "bayes_opt", "random_search")
    if miss:
        criteria["2_fixes_more"] = {"status": "not_evaluable", "missing": miss}
    else:
        g = {t: per_tuner[t]["geomean_goal_effect_pct"] for t in (AGENT, "bayes_opt", "random_search")}
        wins = {}
        for typ in ("latency", "throughput", "efficiency"):
            sids = [s for s in tuning[AGENT] if goal_type(scenarios[s]) == typ and s in tuning.get("bayes_opt", {})]
            wins[typ] = [s for s in sids if tuning[AGENT][s] > tuning["bayes_opt"][s]]
            if not sids:
                uncovered.append(typ)
        covered = [t for t in wins if t not in uncovered]
        beats = all(g[AGENT] is not None and g[b] is not None and g[AGENT] > g[b] for b in ("bayes_opt", "random_search"))
        ci_bayes = paired_ci(tuning[AGENT], tuning.get("bayes_opt", {}))
        ci_random = paired_ci(tuning[AGENT], tuning.get("random_search", {}))
        details = {
            "geomean_goal_effect_pct": g,
            "wins_over_bayes_by_goal_type": wins,
            "goal_types_not_covered": uncovered,
            "ci_vs_bayes": ci_bayes,
            "ci_vs_random": ci_random,
        }
        if ci_bayes is None or ci_random is None or not covered:
            criteria["2_fixes_more"] = {
                "status": "not_evaluable",
                "missing": ["at least 2 scenarios scored by both Hyperion and each baseline, for the paired interval"],
                **details,
            }
        else:
            ok = beats and all(wins[t] for t in covered) and _excludes_zero_in_favor(ci_bayes) and _excludes_zero_in_favor(ci_random)
            status = ("partial" if uncovered else "pass") if ok else "fail"
            criteria["2_fixes_more"] = {"status": status, **details}

    miss = need(AGENT, "bayes_opt")
    keep = per_tuner.get(AGENT, {}).get("kept_no_change_rate")
    if miss or keep is None:
        criteria["3_knows_when_to_stop"] = {"status": "not_evaluable", "missing": miss or ["do-nothing runs"]}
    else:
        ga, gb = per_tuner[AGENT]["guard_reverts"], per_tuner["bayes_opt"]["guard_reverts"]
        neg_rows = [r for r in rows if r["tuner"] == AGENT and kind[r["scenario_id"]] == "do_nothing"]
        rate = _rate_report(sum(1 for r in neg_rows if not r["false_action"]), len(neg_rows), DO_NOTHING_TARGET)
        meets = keep >= DO_NOTHING_TARGET if rate_rule == "point" else rate["wilson_low"] >= DO_NOTHING_TARGET
        criteria["3_knows_when_to_stop"] = {
            "status": "pass" if meets and ga < gb else "fail",
            "kept_no_change_rate": keep,
            "target": DO_NOTHING_TARGET,
            "kept_rate": rate,
            "guard_reverts": {AGENT: ga, "bayes_opt": gb},
            "guard_reverts_comparison": "point comparison of counts, no interval; the counts are small",
        }

    miss = need(AGENT, "one_shot_llm")
    if miss:
        criteria["4_loop_matters"] = {"status": "not_evaluable", "missing": miss}
    else:
        a, o = per_tuner[AGENT]["geomean_goal_effect_pct"], per_tuner["one_shot_llm"]["geomean_goal_effect_pct"]
        ci = paired_ci(tuning[AGENT], tuning.get("one_shot_llm", {}))
        if ci is None:
            criteria["4_loop_matters"] = {"status": "not_evaluable", "missing": ["at least 2 scenarios scored by both Hyperion and the one-shot LLM, for the paired interval"], "hyperion": a, "one_shot_llm": o}
        else:
            ok = a is not None and o is not None and a > o and _excludes_zero_in_favor(ci)
            criteria["4_loop_matters"] = {"status": "pass" if ok else "fail", "hyperion": a, "one_shot_llm": o, "ci": ci}

    verdicts = [c["status"] for c in criteria.values()]
    if all(v == "pass" for v in verdicts):
        overall = "pass"
    elif "not_evaluable" in verdicts:
        overall = "not_evaluable"
    else:
        overall = "fail" if "fail" in verdicts else "partial"
    return {
        "scope": scope,
        "scenarios": sorted({r["scenario_id"] for r in rows}),
        "rules": {"rate_rule": rate_rule, "comparison_rule": comparison_rule},
        "tuners": per_tuner,
        "criteria": criteria,
        "overall": overall,
    }


def to_markdown(report: dict[str, Any]) -> str:
    lines = [f"# Hyperion results ({report['scope']})", "", f"Overall: **{report['overall']}**", ""]
    if report.get("testbed_ids"):
        lines += [f"Testbeds: {', '.join(report['testbed_ids'])}" + (f" (filtered to {report['filtered_to_testbed']})" if report.get("filtered_to_testbed") else ""), ""]
    lines += ["## Success criteria", "", "| Criterion | Status | Details |", "| --- | --- | --- |"]
    for name, c in report["criteria"].items():
        details = {k: v for k, v in c.items() if k != "status"}
        lines.append(f"| {name} | {c['status']} | `{json.dumps(details, default=str)}` |")
    lines += ["", "## Tuners", "", "| Tuner | Runs | Geomean goal effect % | Diagnosis accuracy | Kept no change (do-nothing) | Guard reverts | Unfair runs | USD |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for t, r in report["tuners"].items():
        lines.append(f"| {t} | {r['runs']} | {r['geomean_goal_effect_pct']} | {r['diagnosis_accuracy']} | {r['kept_no_change_rate']} | {r['guard_reverts']} | {r['unfair_runs']} | {r['usd']} |")
    lines += ["", "## Intervals", "", f"Rules: rates pass on the {report['rules']['rate_rule']} ({'point estimate' if report['rules']['rate_rule'] == 'point' else 'Wilson lower bound'}), and criterion 1's comparison with the one-shot LLM on the {report['rules']['comparison_rule']}.", ""]
    for name, field in (("1_finds_the_cause", "hyperion_rate"), ("3_knows_when_to_stop", "kept_rate")):
        r = report["criteria"][name].get(field)
        if r:
            lines.append(f"- {name}: {r['successes']} of {r['n']}, 95% Wilson interval [{r['wilson_low']}, {r['wilson_high']}]." + (f" Limitation: {r['limitation']}." if r.get("limitation") else ""))
    d = report["criteria"]["1_finds_the_cause"].get("difference_vs_one_shot")
    if d:
        lines.append(f"- 1_finds_the_cause against the one-shot LLM: difference {d['diff']} in diagnosis rate, 95% interval [{d['low']}, {d['high']}].")
    for name, field in (("2_fixes_more", "ci_vs_bayes"), ("2_fixes_more", "ci_vs_random"), ("4_loop_matters", "ci")):
        ci = report["criteria"][name].get(field)
        if ci:
            lines.append(
                f"- {name} {field}: paired difference {ci['diff_pct']}%, 95% t-interval [{ci['ci_low_pct']}, {ci['ci_high_pct']}] over {ci['scenarios']} scenarios "
                f"(positive favors Hyperion); sign-flip p = {ci['sign_flip_p']}, reported, not used to decide."
            )
    if report["criteria"]["3_knows_when_to_stop"].get("guard_reverts_comparison"):
        lines.append(f"- 3_knows_when_to_stop guard reverts: {report['criteria']['3_knows_when_to_stop']['guard_reverts_comparison']}.")
    not_covered = report["criteria"]["2_fixes_more"].get("goal_types_not_covered")
    if not_covered:
        lines.append(f"- 2_fixes_more: no scored scenario for {', '.join(not_covered)}, so the criterion is capped at partial.")
    for tid, part in (report.get("by_testbed") or {}).items():
        lines += ["", f"## Testbed {tid} alone", "", f"Overall: **{part['overall']}**; scenarios: {', '.join(part['scenarios'])}", "", "| Criterion | Status |", "| --- | --- |"]
        lines += [f"| {name} | {c['status']} |" for name, c in part["criteria"].items()]
    def labelled(r: dict[str, Any], plain: str, records: str) -> list[str]:
        if r.get(records) and len(report.get("testbed_ids") or []) > 1:
            return [f"{x['scenario_id']} on {x['testbed_id']}" for x in r[records]]
        return list(r.get(plain) or [])

    unscored = {t: labelled(r, "unscored_runs", "unscored_run_records") for t, r in report["tuners"].items() if r.get("unscored_runs")}
    rerun = {t: labelled(r, "rerun_runs", "rerun_run_records") for t, r in report["tuners"].items() if r.get("rerun_runs")}
    if unscored or rerun:
        lines += ["", "## Runs to re-run", ""]
        for t, sids in unscored.items():
            lines.append(f"- {t}: {len(sids)} run(s) with no goal effect ({', '.join(sids)}). Setup or scoring failed, so they are left out of criteria 2 and 4; re-run them.")
        for t, sids in rerun.items():
            lines.append(f"- {t}: {len(sids)} run(s) ended by an infrastructure failure ({', '.join(sids)}). Their diagnosis is not graded; re-run them.")
    lines += ["", f"Scenarios: {', '.join(report['scenarios'])}"]
    return "\n".join(lines) + "\n"
