import re
import time
from collections.abc import Callable
from pathlib import Path

from hyperion.backend.kvm import TestbedConfig
from hyperion.backend.system import BackendError, LocalRunner, Runner
from hyperion.scenario import Scenario

INJECTOR = re.compile(r"^scripts/injectors/[a-z0-9]+\.sh$")
RESET = re.compile(r"^scripts/testbed/[a-z0-9_]+\.sh$")


def script_path(repo: Path, rel: str, pattern: re.Pattern) -> str:
    if not pattern.match(rel):
        raise BackendError(f"script path not allowed: {rel!r}")
    path = (repo / rel).resolve()
    if repo.resolve() not in path.parents:
        raise BackendError(f"script outside the repository: {rel!r}")
    return str(path)


def prepare(
    config: TestbedConfig,
    scenario: Scenario | None,
    runner_for: Callable[[tuple[str, ...]], Runner] = LocalRunner,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    steps = []
    reset = script_path(config.repo_dir, config.reset_script, RESET)
    runner_for((reset,)).run([reset], timeout=300)
    steps.append(reset)
    if scenario is not None and scenario.injector:
        inject = script_path(config.repo_dir, scenario.injector, INJECTOR)
        runner_for((inject,)).run([inject], timeout=180)
        steps.append(inject)
    sleep(config.warmup_s)
    return steps
