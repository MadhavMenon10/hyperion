import json
import math
import random
from pathlib import Path
from statistics import fmean
from typing import Any

from hyperion.scenario import Scenario

DIAGNOSIS_TARGET = 0.70
DO_NOTHING_TARGET = 0.80
AGENT = "hyperion"
LATENCY = ("p50_us", "p99_us", "p999_us")
THROUGHPUT = ("rps", "throughput")


def goal_type(scenario: Scenario) -> str:
    goal = scenario.task.goal
    if goal.metric in LATENCY:
        return "latency"
    if goal.metric in THROUGHPUT:
        return "throughput"
    return "efficiency"


def load_grades(paths: list[Path]) -> list[dict[str, Any]]:
    grades = []
    for p in paths:
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                grades.append(json.loads(line)["grade"])
    return grades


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


def paired_ci(a: dict[str, float], b: dict[str, float], rounds: int = 2000, seed: int = 0) -> dict[str, Any] | None:
    common = sorted(set(a) & set(b))
    if len(common) < 2:
        return None
    diffs = [a[s] - b[s] for s in common]
    rng = random.Random(seed)
    boots = sorted(fmean(diffs[rng.randrange(len(diffs))] for _ in diffs) for _ in range(rounds))
    to_pct = lambda x: round((math.exp(x) - 1.0) * 100.0, 2)
    return {"scenarios": len(common), "diff_pct": to_pct(fmean(diffs)), "ci_low_pct": to_pct(boots[int(0.025 * rounds)]), "ci_high_pct": to_pct(boots[int(0.975 * rounds)])}


def _rate(rows: list[dict[str, Any]], key: str) -> float | None:
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(fmean(1.0 if v else 0.0 for v in vals), 3) if vals else None


def analyze(grades: list[dict[str, Any]], scenarios: dict[str, Scenario]) -> dict[str, Any]:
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
            "usd": round(sum(r.get("usd") or 0.0 for r in mine), 4),
        }

    def need(*names: str) -> list[str]:
        return [n for n in names if n not in per_tuner]

    criteria = {}
    miss = need(AGENT, "one_shot_llm")
    acc_a = per_tuner.get(AGENT, {}).get("diagnosis_accuracy")
    acc_o = per_tuner.get("one_shot_llm", {}).get("diagnosis_accuracy")
    if miss or acc_a is None or acc_o is None:
        criteria["1_finds_the_cause"] = {"status": "not_evaluable", "missing": miss or ["diagnose-scenario runs"]}
    else:
        ok = acc_a >= DIAGNOSIS_TARGET and acc_a > acc_o
        criteria["1_finds_the_cause"] = {"status": "pass" if ok else "fail", "hyperion": acc_a, "one_shot_llm": acc_o, "target": DIAGNOSIS_TARGET}

    miss = need(AGENT, "bayes_opt", "random_search")
    if miss:
        criteria["2_fixes_more"] = {"status": "not_evaluable", "missing": miss}
    else:
        g = {t: per_tuner[t]["geomean_goal_effect_pct"] for t in (AGENT, "bayes_opt", "random_search")}
        wins = {}
        for typ in ("latency", "throughput", "efficiency"):
            sids = [s for s in tuning[AGENT] if goal_type(scenarios[s]) == typ and s in tuning.get("bayes_opt", {})]
            wins[typ] = [s for s in sids if tuning[AGENT][s] > tuning["bayes_opt"][s]]
        beats = all(g[AGENT] is not None and g[b] is not None and g[AGENT] > g[b] for b in ("bayes_opt", "random_search"))
        ok = beats and all(wins[t] for t in wins)
        criteria["2_fixes_more"] = {
            "status": "pass" if ok else "fail",
            "geomean_goal_effect_pct": g,
            "wins_over_bayes_by_goal_type": wins,
            "ci_vs_bayes": paired_ci(tuning[AGENT], tuning.get("bayes_opt", {})),
            "ci_vs_random": paired_ci(tuning[AGENT], tuning.get("random_search", {})),
        }

    miss = need(AGENT, "bayes_opt")
    keep = per_tuner.get(AGENT, {}).get("kept_no_change_rate")
    if miss or keep is None:
        criteria["3_knows_when_to_stop"] = {"status": "not_evaluable", "missing": miss or ["do-nothing runs"]}
    else:
        ga, gb = per_tuner[AGENT]["guard_reverts"], per_tuner["bayes_opt"]["guard_reverts"]
        ok = keep >= DO_NOTHING_TARGET and ga < gb
        criteria["3_knows_when_to_stop"] = {"status": "pass" if ok else "fail", "kept_no_change_rate": keep, "target": DO_NOTHING_TARGET, "guard_reverts": {AGENT: ga, "bayes_opt": gb}}

    miss = need(AGENT, "one_shot_llm")
    if miss:
        criteria["4_loop_matters"] = {"status": "not_evaluable", "missing": miss}
    else:
        a, o = per_tuner[AGENT]["geomean_goal_effect_pct"], per_tuner["one_shot_llm"]["geomean_goal_effect_pct"]
        ok = a is not None and o is not None and a > o
        criteria["4_loop_matters"] = {"status": "pass" if ok else "fail", "hyperion": a, "one_shot_llm": o, "ci": paired_ci(tuning[AGENT], tuning.get("one_shot_llm", {}))}

    verdicts = [c["status"] for c in criteria.values()]
    overall = "pass" if all(v == "pass" for v in verdicts) else ("not_evaluable" if "not_evaluable" in verdicts else "fail")
    return {"scope": scope, "scenarios": sorted({r["scenario_id"] for r in rows}), "tuners": per_tuner, "criteria": criteria, "overall": overall}


def to_markdown(report: dict[str, Any]) -> str:
    lines = [f"# Hyperion results ({report['scope']})", "", f"Overall: **{report['overall']}**", "", "## Success criteria", "", "| Criterion | Status | Details |", "| --- | --- | --- |"]
    for name, c in report["criteria"].items():
        details = {k: v for k, v in c.items() if k != "status"}
        lines.append(f"| {name} | {c['status']} | `{json.dumps(details, default=str)}` |")
    lines += ["", "## Tuners", "", "| Tuner | Runs | Geomean goal effect % | Diagnosis accuracy | Kept no change (do-nothing) | Guard reverts | Unfair runs | USD |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for t, r in report["tuners"].items():
        lines.append(f"| {t} | {r['runs']} | {r['geomean_goal_effect_pct']} | {r['diagnosis_accuracy']} | {r['kept_no_change_rate']} | {r['guard_reverts']} | {r['unfair_runs']} | {r['usd']} |")
    lines += ["", f"Scenarios: {', '.join(report['scenarios'])}"]
    return "\n".join(lines) + "\n"
