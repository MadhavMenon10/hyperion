import json
import random
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hyperion.budget import BudgetExceeded, estimate_tokens
from hyperion.gate import MAX_CHANGES_PER_EXPERIMENT, check_changes_safety
from hyperion.harness import CommitRefused, Harness
from hyperion.llm import LlmClient, LlmError
from hyperion.models import (
    CAUSE_CLASSES,
    CauseClass,
    Change,
    ChangeSet,
    KnobValue,
    Prediction,
    Report,
)
from hyperion.prompts import ONE_SHOT_SYSTEM
from hyperion.runner import RunnerError
from hyperion.space import load_profile, resolve_profile, search_space
from hyperion.state import Experiment


class DoNothing(Harness):
    tuner_name = "do_nothing"

    def run(self) -> dict[str, Any]:
        self.governor.start()
        try:
            self.setup()
            self.status = "reported"
        except Exception as exc:
            self.status = "error"
            self._add_error(f"{type(exc).__name__}: {exc}")
        return self.finalize()


class StaticProfile(Harness):
    profile = "stock"

    def run(self) -> dict[str, Any]:
        self.governor.start()
        skipped: list[str] = []
        applied: list[str] = []
        try:
            self.setup()
            values = resolve_profile(load_profile(self.profile, self.testbed_id)["values"], self.catalog, self.task)
            for knob, target in values:
                if knob == "vhost_pin":
                    try:
                        self.runner.current_value("emulator_pin", target)
                    except KeyError:
                        pass
            ok: dict[tuple[str, str], KnobValue] = {}
            for (knob, target), value in sorted(values.items()):
                seen = {**self.state.current, **ok}
                reasons, _ = check_changes_safety([Change(knob=knob, target=target, value=value)], self.catalog, self.state, seen, enforce_step=False)
                if reasons:
                    skipped.extend(reasons)
                else:
                    ok[(knob, target)] = value
            applied = self.apply_static(ok)
            self.status = "reported"
        except Exception as exc:
            self.status = "error"
            self._add_error(f"{type(exc).__name__}: {exc}")
        return self.finalize({"profile": self.profile, "applied": applied, "skipped": skipped})


class ResetToStock(StaticProfile):
    tuner_name = "reset_to_stock"
    profile = "stock"


class ExpertProfile(StaticProfile):
    tuner_name = "expert_profile"
    profile = "expert"


class SearchTuner(Harness):
    seed = 0

    def _experiment(self, values: dict[tuple[str, str], KnobValue], label: str) -> Experiment | None:
        changes = [Change(knob=k, target=t, value=v) for (k, t), v in sorted(values.items()) if self.state.current.get((k, t)) != v]
        if not changes:
            return None
        goal = self.task.goal
        cs = ChangeSet(
            changes=changes,
            hypothesis_id=label,
            evidence_ids=[],
            prediction=Prediction(tenant=goal.tenant, metric=goal.metric, expected="improve"),
            rationale=label,
        )
        exp = self.state.new_experiment(cs)
        reasons, _ = check_changes_safety(changes, self.catalog, self.state, self.state.current)
        if reasons:
            exp.gate_reasons = reasons
            self.audit.write("gate_reject", experiment=exp.id, reasons=reasons)
            return exp
        self.governor.take_experiment()
        try:
            exp.verdict = self.runner.run(exp)
        except RunnerError as exc:
            exp.gate_reasons = [str(exc)]
            return exp
        exp.status = "guard_reverted" if exp.verdict.design == "guard_stopped" else "measured"
        self.audit.write("verdict", experiment=exp.id, verdict=exp.verdict.model_dump())
        return exp

    @staticmethod
    def objective(exp: Experiment | None) -> float:
        if exp is None or exp.verdict is None:
            return 0.0
        if exp.status != "measured" or not exp.verdict.fairness_ok:
            return -100.0
        return exp.verdict.effect_pct

    def _commit_best(self) -> None:
        good = [e for e in self.state.experiments.values() if e.status == "measured" and e.verdict.outcome == "improved" and e.verdict.fairness_ok]
        if not good:
            return
        best = max(good, key=lambda e: e.verdict.effect_pct)
        try:
            self.commit(best)
        except CommitRefused as exc:
            self._add_error(str(exc))

    def trials(self, space: dict[tuple[str, str], list[KnobValue]]) -> None:
        raise NotImplementedError

    def run(self) -> dict[str, Any]:
        self.governor.start()
        try:
            self.setup()
            space = search_space(self.catalog, self.task, self.runner.current_value)
            self.audit.write("search_space", dims=len(space))
            self.trials(space)
            self._commit_best()
            self.status = "reported"
        except BudgetExceeded as exc:
            self.status = "budget_exhausted"
            self._add_error(str(exc))
        except LlmError as exc:
            self._llm_failed(exc)
        except Exception as exc:
            self.status = "error"
            self._add_error(f"{type(exc).__name__}: {exc}")
        return self.finalize({"seed": self.seed})


class RandomSearch(SearchTuner):
    tuner_name = "random_search"

    def trials(self, space):
        rng = random.Random(self.seed)
        dims = sorted(space)
        for _ in range(self.config.limits.max_experiments):
            if not dims:
                return
            picked = rng.sample(dims, k=min(len(dims), rng.randint(1, MAX_CHANGES_PER_EXPERIMENT)))
            values = {}
            for d in picked:
                options = [v for v in space[d] if v != self.state.current.get(d)]
                if options:
                    values[d] = rng.choice(options)
            self._experiment(values, "random")


class BayesOpt(SearchTuner):
    tuner_name = "bayes_opt"

    def trials(self, space):
        import optuna

        optuna.logging.set_verbosity(optuna.logging.WARNING)
        study = optuna.create_study(direction="maximize", sampler=optuna.samplers.TPESampler(seed=self.seed))
        dims = sorted(space)
        names = {f"{d[0]}@{d[1]}": d for d in dims}
        choices = ["none", *names]
        for _ in range(self.config.limits.max_experiments):
            if not dims:
                return
            trial = study.ask()
            values: dict[tuple[str, str], KnobValue] = {}
            for i in range(MAX_CHANGES_PER_EXPERIMENT):
                pick = trial.suggest_categorical(f"slot{i}", choices)
                if pick == "none" or names[pick] in values:
                    continue
                d = names[pick]
                value = trial.suggest_categorical(f"value:{pick}", space[d])
                if value != self.state.current.get(d):
                    values[d] = value
            exp = self._experiment(values, "bayes")
            study.tell(trial, self.objective(exp))


class OneShotChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    knob: str
    target: str
    value: str


class OneShotAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: str
    cause_class: CauseClass
    summary: str = Field(max_length=4000)
    changes: list[OneShotChange] = Field(max_length=MAX_CHANGES_PER_EXPERIMENT)


ONE_SHOT_TOOL = {
    "name": "propose_config",
    "description": "Give your single answer: the likely cause and up to 3 knob changes.",
    "input_schema": {
        "type": "object",
        "properties": {
            "decision": {"type": "string", "enum": ["fixed", "improved", "no_action", "cannot_fix"]},
            "cause_class": {"type": "string", "enum": list(CAUSE_CLASSES)},
            "summary": {"type": "string"},
            "changes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"knob": {"type": "string"}, "target": {"type": "string"}, "value": {"type": "string"}},
                    "required": ["knob", "target", "value"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["decision", "cause_class", "summary", "changes"],
        "additionalProperties": False,
    },
}


class OneShotLlm(SearchTuner):
    tuner_name = "one_shot_llm"
    uses_llm = True

    def __init__(self, *args, llm: LlmClient, max_tokens: int = 16000, **kwargs):
        super().__init__(*args, **kwargs)
        self.llm = llm
        self.max_tokens = max_tokens

    def _brief(self, space) -> dict[str, Any]:
        config = {f"{k}@{t}": self.state.current.get((k, t)) for (k, t) in sorted(self.state.current)}
        return {
            "task": self.task.description,
            "goal": self.task.goal.model_dump(),
            "tenants": {k: v.model_dump() for k, v in self.task.tenants.items()},
            "host_cpus": self.task.host_cpus,
            "reserved_host_cpus": self.task.reserved_cpus,
            "baseline_means": self.baseline_summary(),
            "healthy_reference": self.healthy or "none for this testbed and workload",
            "outside_healthy_range": self.healthy_flags(),
            "current_config": config,
            "catalog": [s.model_dump(exclude_none=True, exclude={"allow_reserved_cpu", "guest_cpus"}) for s in self.catalog.all()],
        }

    def trials(self, space):
        brief = self._brief(space)
        eid = self.state.add_evidence("baseline", {}, brief["baseline_means"])
        messages = [{"role": "user", "content": json.dumps(brief, indent=1, default=str)}]
        self.governor.before_llm_call(self.llm.model, self.max_tokens, estimate_tokens(ONE_SHOT_SYSTEM, ONE_SHOT_TOOL, messages), self.llm.endpoint)
        resp = self.llm.create(ONE_SHOT_SYSTEM, messages, [ONE_SHOT_TOOL], self.max_tokens)
        self.governor.after_llm_call(resp.model, resp.usage, self.llm.endpoint)
        self.audit.write("one_shot_call", stop_reason=resp.stop_reason, usage=vars(resp.usage), blocks=resp.blocks)
        answer = None
        for b in resp.blocks:
            if b["type"] == "tool_use" and b["name"] == "propose_config":
                try:
                    answer = OneShotAnswer.model_validate(b["input"])
                except ValidationError as exc:
                    self._add_error(f"invalid answer: {exc.error_count()} errors")
        if answer is None:
            self._add_error("no answer")
            return
        values: dict[tuple[str, str], KnobValue] = {}
        for c in answer.changes:
            spec = self.catalog.get(c.knob)
            value: KnobValue = c.value.strip()
            if spec is not None and spec.kind == "int" and value.lstrip("-").isdigit():
                value = int(value)
            values[(c.knob, c.target)] = value
        exp = self._experiment(values, "one_shot") if values else None
        decision = answer.decision if answer.decision in ("fixed", "improved", "no_action", "cannot_fix") else "no_action"
        self.state.report = Report(decision=decision, cause_class=answer.cause_class, summary=answer.summary, evidence_ids=[eid])
        if exp is not None:
            self.audit.write("one_shot_experiment", experiment=exp.id)

    def run(self) -> dict[str, Any]:
        result = super().run()
        result["engineer_model"] = self.llm.model
        result["engineer_endpoint"] = self.llm.endpoint
        return result


TUNERS = {
    "do_nothing": DoNothing,
    "reset_to_stock": ResetToStock,
    "expert_profile": ExpertProfile,
    "random_search": RandomSearch,
    "bayes_opt": BayesOpt,
    "one_shot_llm": OneShotLlm,
}
LLM_TUNERS = {"one_shot_llm", "hyperion"}
