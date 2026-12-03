import re
import time
from collections.abc import Callable
from pathlib import Path

from hyperion.backend.kvm import TestbedConfig
from hyperion.backend.system import BackendError, LocalRunner, Runner
from hyperion.scenario import Scenario

INJECTOR = re.compile(r"^scripts/injectors/[a-z0-9]+\.sh$")
UNDO = re.compile(r"^scripts/injectors/undo/[a-z0-9]+\.sh$")
RESET = re.compile(r"^scripts/testbed/[a-z0-9_]+\.sh$")


def script_path(repo: Path, rel: str, pattern: re.Pattern) -> str:
    if not pattern.match(rel):
        raise BackendError(f"script path not allowed: {rel!r}")
    path = (repo / rel).resolve()
    if repo.resolve() not in path.parents:
        raise BackendError(f"script outside the repository: {rel!r}")
    return str(path)


WORKLOADS_SCRIPT = "scripts/testbed/start_workloads.sh"
WORKLOADS_TIMEOUT_S = 90.0


class WorkloadsFailed(BackendError):
    pass


def run_reset(config: TestbedConfig, runner_for: Callable[[tuple[str, ...]], Runner] = LocalRunner) -> list[str]:
    reset = script_path(config.repo_dir, config.reset_script, RESET)
    runner_for((reset,)).run([reset], timeout=300)
    return [reset]


def start_workloads(config: TestbedConfig, names: list[str], runner_for: Callable[[tuple[str, ...]], Runner] = LocalRunner) -> list[str]:
    if not names:
        return []
    script = script_path(config.repo_dir, WORKLOADS_SCRIPT, RESET)
    argv = [script, *names]
    try:
        runner_for((script,)).run(argv, timeout=WORKLOADS_TIMEOUT_S)
    except BackendError as exc:
        raise WorkloadsFailed(f"workloads {' '.join(names)} failed their start check: {exc}") from exc
    return [script]


def run_injector(config: TestbedConfig, scenario: Scenario | None, runner_for: Callable[[tuple[str, ...]], Runner] = LocalRunner) -> list[str]:
    if scenario is None or not scenario.injector:
        return []
    inject = script_path(config.repo_dir, scenario.injector, INJECTOR)
    runner_for((inject,)).run([inject], timeout=180)
    return [inject]


def prepare(
    config: TestbedConfig,
    scenario: Scenario | None,
    runner_for: Callable[[tuple[str, ...]], Runner] = LocalRunner,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    steps = run_reset(config, runner_for)
    steps += start_workloads(config, list(scenario.workloads) if scenario else [], runner_for)
    steps += run_injector(config, scenario, runner_for)
    sleep(config.warmup_s)
    return steps


def begin_reset(
    config: TestbedConfig,
    scenario: Scenario,
    clean: Scenario,
    runner_for: Callable[[tuple[str, ...]], Runner] = LocalRunner,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    steps = run_reset(config, runner_for)
    steps += run_injector(config, clean, runner_for)
    steps += start_workloads(config, list(scenario.workloads), runner_for)
    sleep(config.warmup_s)
    return steps


def inject_in_reset(
    config: TestbedConfig,
    scenario: Scenario,
    runner_for: Callable[[tuple[str, ...]], Runner] = LocalRunner,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    steps = run_injector(config, scenario, runner_for)
    sleep(config.warmup_s)
    return steps


def undo_script(scenario: Scenario) -> str | None:
    if not scenario.injector or not INJECTOR.match(scenario.injector):
        return None
    return "scripts/injectors/undo/" + scenario.injector.rsplit("/", 1)[1]


def run_undo(config: TestbedConfig, scenario: Scenario, runner_for: Callable[[tuple[str, ...]], Runner] = LocalRunner) -> list[str]:
    rel = undo_script(scenario)
    if rel is None or not (config.repo_dir / rel).is_file():
        return []
    undo = script_path(config.repo_dir, rel, UNDO)
    runner_for((undo,)).run([undo], timeout=180)
    return [undo]
