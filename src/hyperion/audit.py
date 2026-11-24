import json
import re
import time
from pathlib import Path
from typing import Any

SECRET_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bASIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(aws_secret_access_key|api[_-]?key|password|passwd|secret|token)(\s*[=:]\s*)([^\s,;\"']+)"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{12,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
)


def redact(text: str) -> str:
    for i, pat in enumerate(SECRET_PATTERNS):
        if i == 3:
            text = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", text)
        else:
            text = pat.sub("[REDACTED]", text)
    return text


def _scrub(obj: Any) -> Any:
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {str(k): _scrub(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_scrub(v) for v in obj]
    return obj


class AuditLog:
    def __init__(self, path: Path | None, episode_id: str):
        self.path = path
        self.episode_id = episode_id
        self.events: list[dict[str, Any]] = []
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, **data: Any) -> dict[str, Any]:
        record = {"ts": round(time.time(), 3), "episode": self.episode_id, "event": event, "data": data}
        record = _scrub(json.loads(json.dumps(record, default=str)))
        self.events.append(record)
        if self.path is not None:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, sort_keys=True) + "\n")
        return record
