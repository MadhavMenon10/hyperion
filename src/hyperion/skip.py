from typing import Any

from hyperion.backend import Backend
from hyperion.models import WindowMetrics

DEFAULT_SKIP_WINDOWS = 20
FRESH_DISCARD = 2
STUCK_AFTER_EXTRA_WINDOWS = 50


def skip_post_reset(backend: Backend, skip_windows: int) -> WindowMetrics:
    for _ in range(skip_windows + STUCK_AFTER_EXTRA_WINDOWS):
        window = backend.measure_window()
        if window.window > skip_windows:
            return window
    raise ValueError(f"the backend's windows never passed window {skip_windows}")


def drop_stale(backend: Backend) -> int:
    source: Any = backend
    while source is not None:
        drop = getattr(getattr(source, "metrics", None), "drop_backlog", None)
        if callable(drop):
            return int(drop())
        source = getattr(source, "inner", None)
    return 0


def start_fresh(backend: Backend, discard: int | None = None) -> tuple[int, int]:
    count = FRESH_DISCARD if discard is None else discard
    dropped = drop_stale(backend)
    for _ in range(count):
        backend.measure_window()
    return dropped, count
