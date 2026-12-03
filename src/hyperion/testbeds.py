"""Which testbed produced a result, and the per-testbed files under testbeds/ (docs/testbed-id-proposal.md)."""

import importlib
import re
import sys
from pathlib import Path
from typing import Any

from hyperion.models import Task

# Loaded this way so that this module adds no import-untyped finding where the yaml stubs are not installed (the other yaml users have the same one).
yaml: Any = importlib.import_module("yaml")

ID_PATTERN = re.compile(r"^[a-z0-9]+-[0-9]+$")
SCRIPTED = "scripted"
REPLAY = "replay"
NOT_A_TESTBED = frozenset({SCRIPTED, REPLAY})
DEFAULT_ID = "madhav-1"
REFERENCE_ID = "madhav-1"
DEFAULT_NOISE_FLOOR_PCT = 3.0

_dir = Path("testbeds")
_warned: set[tuple[str, str]] = set()


class Refused(ValueError):
    pass


class StockMissing(Refused):
    pass


def use_dir(path: Path | None) -> None:
    global _dir
    if path is not None:
        _dir = path


def current_dir() -> Path:
    return _dir


def check_id(text: object) -> str:
    if not isinstance(text, str) or not ID_PATTERN.match(text):
        raise ValueError(f"testbed_id must look like madhav-1 or najam-1 (lowercase letters or digits, a dash, a number), got {text!r}")
    return text


def is_real(testbed_id: str) -> bool:
    return testbed_id not in NOT_A_TESTBED


def testbed_id_of(backend: Any) -> str:
    # Test doubles written before the id existed have none; they are scripted.
    return str(getattr(backend, "testbed_id", SCRIPTED))


def stock_path(testbed_id: str, testbeds_dir: Path | None = None) -> Path:
    # scripted and replay runs are not a testbed; they use the reference testbed's stock so tests need no file of their own.
    owner = testbed_id if is_real(testbed_id) else REFERENCE_ID
    return (testbeds_dir or _dir) / owner / "stock.yaml"


def missing_stock_message(testbed_id: str, testbeds_dir: Path | None = None) -> str:
    return (
        f"reset_to_stock needs {stock_path(testbed_id, testbeds_dir)}, the stock profile captured on testbed {testbed_id}, and it is missing. "
        f"Run `hyperion capture-stock` on {testbed_id} before any reset, commit its output as that file, and try again. "
        "It never falls back to another testbed's stock."
    )


def require_stock(testbed_id: str, testbeds_dir: Path | None = None) -> Path:
    path = stock_path(testbed_id, testbeds_dir)
    if not path.is_file():
        raise StockMissing(missing_stock_message(testbed_id, testbeds_dir))
    return path


def refuse_if_stock_missing(testbed_id: str, tuners: list[str], testbeds_dir: Path | None = None) -> None:
    if "reset_to_stock" in tuners:
        require_stock(testbed_id, testbeds_dir)


def noise_floors(testbed_id: str, testbeds_dir: Path | None = None) -> dict[str, float]:
    path = (testbeds_dir or _dir) / testbed_id / "noise-floors.yaml"
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise TypeError(f"{path}: expected a mapping of scenario id to a noise floor entry")
    out: dict[str, float] = {}
    for scenario_id, entry in raw.items():
        value = entry.get("noise_floor_pct") if isinstance(entry, dict) else None
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            raise ValueError(f"{path}: {scenario_id} needs a positive noise_floor_pct")
        out[str(scenario_id)] = float(value)
    return out


def noise_floor(task: Task, testbed_id: str, testbeds_dir: Path | None = None) -> float:
    """The scenario file's value if it sets one (a person chose it), else this testbed's measured value, else 3.0 with a warning."""
    if "noise_floor_pct" in task.model_fields_set:
        return task.noise_floor_pct
    if not is_real(testbed_id):
        return task.noise_floor_pct
    found = noise_floors(testbed_id, testbeds_dir).get(task.scenario_id)
    if found is not None:
        return found
    key = (testbed_id, task.scenario_id)
    if key not in _warned:
        _warned.add(key)
        print(
            f"warning: no noise floor for scenario {task.scenario_id} on testbed {testbed_id} "
            f"(testbeds/{testbed_id}/noise-floors.yaml); using {DEFAULT_NOISE_FLOOR_PCT}",
            file=sys.stderr,
        )
    return DEFAULT_NOISE_FLOOR_PCT


def resolve_task(task: Task, testbed_id: str, testbeds_dir: Path | None = None) -> Task:
    floor = noise_floor(task, testbed_id, testbeds_dir)
    if floor == task.noise_floor_pct:
        return task
    return task.model_copy(update={"noise_floor_pct": floor})


def legacy_sessions(testbeds_dir: Path | None = None) -> dict[str, str]:
    path = (testbeds_dir or _dir) / "legacy.yaml"
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise TypeError(f"{path}: expected a mapping of results session directory to testbed id")
    return {str(k): check_id(v) for k, v in raw.items()}


def assumed_id(path: Path, testbeds_dir: Path | None = None) -> str:
    """The testbed of a record that has no testbed_id: a legacy.yaml entry for a directory on its path, else madhav-1."""
    sessions = legacy_sessions(testbeds_dir)
    for part in reversed(path.parts):
        if part in sessions:
            return sessions[part]
    return DEFAULT_ID
