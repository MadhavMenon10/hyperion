from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from hyperion.backend.scripted import ScriptedBackend, ScriptedSystem
from hyperion.models import CauseClass, Task, Workload

ScenarioKind = Literal["improve", "diagnose", "shift", "tradeoff", "do_nothing"]
Decision = Literal["fixed", "improved", "no_action", "cannot_fix"]

DEFAULT_DECISIONS: dict[str, list[str]] = {
    "improve": ["improved", "fixed"],
    "diagnose": ["fixed", "improved"],
    "shift": ["fixed", "improved"],
    "tradeoff": ["fixed", "improved"],
    "do_nothing": ["no_action"],
}


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: Task
    kind: ScenarioKind = "diagnose"
    true_cause: CauseClass
    expected_decisions: list[Decision] = Field(default_factory=list)
    reference_fix: list[dict[str, Any]] = Field(default_factory=list)
    injector: str | None = None
    split: Literal["dev", "heldout", "unassigned"] = "unassigned"
    notes: str = ""
    grade_diagnosis: bool = True
    planted_action: dict[str, Any] | None = None
    workloads: list[Workload] = Field(default_factory=list)
    system: ScriptedSystem | None = None

    @model_validator(mode="after")
    def _task_carries_the_split_and_workloads(self) -> "Scenario":
        if len(set(self.workloads)) != len(self.workloads):
            raise ValueError(f"workloads lists a workload twice: {self.workloads}")
        self.task = self.task.model_copy(update={"split": self.split, "workloads": list(self.workloads)})
        return self

    def decisions(self) -> list[str]:
        return list(self.expected_decisions) or DEFAULT_DECISIONS[self.kind]


def load_scenario(path: Path) -> Scenario:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: a scenario file must be a mapping")
    return Scenario.model_validate(raw)


def scripted_backend(scenario: Scenario) -> ScriptedBackend:
    if scenario.system is None:
        raise ValueError(f"scenario {scenario.task.scenario_id} has no scripted system; it needs the real testbed")
    return ScriptedBackend(scenario.system)
