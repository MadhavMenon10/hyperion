from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict

from hyperion.backend.scripted import ScriptedBackend, ScriptedSystem
from hyperion.models import CauseClass, Task


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: Task
    true_cause: CauseClass
    reference_fix: list[dict[str, Any]] = []
    system: ScriptedSystem | None = None


def load_scenario(path: Path) -> Scenario:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: a scenario file must be a mapping")
    return Scenario.model_validate(raw)


def scripted_backend(scenario: Scenario) -> ScriptedBackend:
    if scenario.system is None:
        raise ValueError(f"scenario {scenario.task.scenario_id} has no scripted system; it needs the real testbed")
    return ScriptedBackend(scenario.system)
