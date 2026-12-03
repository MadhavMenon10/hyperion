import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hyperion.backend import Backend
from hyperion.backend.replay import RecordingBackend
from hyperion.backend.system import BackendError
from hyperion.catalog import Catalog
from hyperion.episode import Episode
from hyperion.grader import grade, summarize
from hyperion.harness import EpisodeConfig, HeldOutRefused, heldout_refusal
from hyperion.llm import LlmClient
from hyperion.scenario import Scenario
from hyperion.testbeds import DEFAULT_ID, Refused, refuse_if_stock_missing
from hyperion.tuners import LLM_TUNERS, TUNERS, OneShotLlm, SearchTuner

LlmFactory = Callable[[str, str, Path], LlmClient]
BackendFactory = Callable[[Scenario], Backend]


@dataclass
class BenchPlan:
    scenarios: list[Scenario]
    tuners: list[str]
    repeats: int
    out_dir: Path
    config: EpisodeConfig
    backend_factory: BackendFactory
    llm_factory: LlmFactory | None = None
    max_total_usd: float = 10.0
    record_backend: bool = False
    testbed_id: str | None = None


def refuse_heldout_plan(scenarios: list[Scenario], tuners: list[str], config: EpisodeConfig) -> None:
    if not any(t in LLM_TUNERS for t in tuners):
        return
    for scenario in scenarios:
        message = heldout_refusal(scenario.task.scenario_id, scenario.split, config.final)
        if message:
            raise HeldOutRefused(message)


def refuse_unusable_plan(testbed_id: str | None, tuners: list[str], out_dir: Path) -> None:
    if testbed_id is None:
        return
    refuse_if_stock_missing(testbed_id, tuners)
    existing = out_dir / "results.jsonl"
    if not existing.is_file():
        return
    found = set()
    for line in existing.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            found.add((row.get("grade") or {}).get("testbed_id") or (row.get("result") or {}).get("testbed_id") or DEFAULT_ID)
    others = sorted(str(i) for i in found if i != testbed_id)
    if others:
        raise Refused(f"refusing to append to {existing}: it holds results from testbed {', '.join(others)} and this run is on {testbed_id}. Use another --out directory")


def order_for(tuners: list[str], repeat: int) -> list[str]:
    k = repeat % len(tuners)
    return tuners[k:] + tuners[:k]


def build_tuner(name: str, scenario: Scenario, backend: Backend, catalog: Catalog, plan: BenchPlan, run_dir: Path, run_id: str, repeat: int):
    if name in LLM_TUNERS and plan.llm_factory is None:
        raise ValueError(f"tuner {name} needs an LLM; pass one")
    if name == "hyperion":
        engineer = plan.llm_factory("engineer", scenario.task.scenario_id, run_dir)
        reviewer = plan.llm_factory("reviewer", scenario.task.scenario_id, run_dir)
        return Episode(scenario.task, backend, catalog, engineer, reviewer, plan.config, run_dir, run_id)
    cls = TUNERS[name]
    if cls is OneShotLlm:
        llm = plan.llm_factory("one_shot", scenario.task.scenario_id, run_dir)
        tuner = cls(scenario.task, backend, catalog, plan.config, run_dir, run_id, llm=llm)
    else:
        tuner = cls(scenario.task, backend, catalog, plan.config, run_dir, run_id)
    if isinstance(tuner, SearchTuner):
        tuner.seed = repeat
    return tuner


def setup_failure(tuner: str, scenario: Scenario, error: str) -> dict[str, Any]:
    return {
        "scenario_id": scenario.task.scenario_id,
        "tuner": tuner,
        "workloads": list(scenario.workloads),
        "status": "error",
        "error": f"setup: {error}",
        "report": None,
        "experiments": [],
        "committed_changes": [],
        "score": None,
        "budget": {},
    }


def run_bench(plan: BenchPlan, catalog: Catalog, log: Callable[[str], None] = print) -> dict[str, Any]:
    unknown = [t for t in plan.tuners if t not in TUNERS and t != "hyperion"]
    if unknown:
        raise ValueError(f"unknown tuners: {unknown}")
    refuse_heldout_plan(plan.scenarios, plan.tuners, plan.config)
    refuse_unusable_plan(plan.testbed_id, plan.tuners, plan.out_dir)
    plan.out_dir.mkdir(parents=True, exist_ok=True)
    results_path = plan.out_dir / "results.jsonl"
    grades = []
    spent = 0.0
    skipped: list[str] = []
    per_run_cap = plan.config.limits.max_usd
    for repeat in range(plan.repeats):
        for scenario in plan.scenarios:
            for name in order_for(plan.tuners, repeat):
                run_id = f"{scenario.task.scenario_id}-{name}-r{repeat}"
                if name in LLM_TUNERS and spent + per_run_cap > plan.max_total_usd:
                    skipped.append(run_id)
                    log(f"{run_id}: skipped, total spend ${spent:.2f} plus a ${per_run_cap:.2f} run would pass ${plan.max_total_usd:.2f}")
                    continue
                run_dir = plan.out_dir / run_id
                run_dir.mkdir(parents=True, exist_ok=True)
                try:
                    backend = plan.backend_factory(scenario)
                except BackendError as exc:
                    result = setup_failure(name, scenario, str(exc))
                    log(f"{run_id}: setup failed, listed for re-run: {exc}")
                else:
                    if plan.record_backend:
                        backend = RecordingBackend(backend, run_dir / "backend.jsonl")
                    tuner = build_tuner(name, scenario, backend, catalog, plan, run_dir, run_id, repeat)
                    result = tuner.run()
                g = grade(result, scenario)
                g["repeat"] = repeat
                grades.append(g)
                spent += g["usd"] or 0.0
                with results_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"run_id": run_id, "grade": g, "result": result}, default=str) + "\n")
                log(f"{run_id}: status={g['status']} effect={g['goal_effect_pct']} cause_ok={g['diagnosis_correct']}")
    summary = summarize(grades)
    ids = sorted({g["testbed_id"] for g in grades if g.get("testbed_id")})
    report = {"testbed_id": ids[0] if len(ids) == 1 else (ids or plan.testbed_id), "tuners": summary, "total_usd": round(spent, 4), "skipped_for_budget": skipped}
    (plan.out_dir / "summary.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return {"grades": grades, "summary": summary, "total_usd": spent, "skipped": skipped}
