import base64
import json
import os
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any, Protocol

HOST_WRITE_ROOTS = (
    "/sys/module/kvm/parameters/",
    "/sys/kernel/mm/ksm/",
    "/sys/kernel/mm/transparent_hugepage/",
    "/sys/kernel/debug/sched/",
    "/proc/sys/vm/",
    "/proc/irq/",
    "/sys/fs/cgroup/machine.slice/",
)
HOST_READ_ROOTS = HOST_WRITE_ROOTS + (
    "/proc/",
    "/sys/devices/system/cpu/",
    "/run/libvirt/qemu/",
)
GUEST_WRITE_ROOTS = (
    "/sys/kernel/debug/sched/",
    "/proc/sys/net/core/",
    "/proc/sys/net/ipv4/",
    "/proc/sys/vm/",
    "/sys/kernel/mm/transparent_hugepage/",
    "/sys/devices/system/cpu/cpuidle/",
    "/etc/memcached.conf",
)
GUEST_READ_ROOTS = GUEST_WRITE_ROOTS + ("/proc/",)
CPUSET_ARG = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")
GUEST_EXEC_ALLOW: tuple[tuple[tuple[str, ...], re.Pattern | None], ...] = (
    (("/usr/bin/ps", "-eo", "comm,pcpu,pid", "--sort=-pcpu"), None),
    (("/usr/bin/systemctl", "restart", "memcached"), None),
    (("/usr/share/memcached/scripts/memcached-tool", "127.0.0.1:11211", "stats"), None),
    (("/usr/bin/dmesg", "--level=err,warn"), None),
    (("/usr/sbin/swapoff", "-a"), None),
    (("/usr/sbin/swapon", "-a"), None),
    (("/usr/local/sbin/hyperion-irq-affinity",), CPUSET_ARG),
)


class BackendError(Exception):
    pass


class CommandError(BackendError):
    pass


class PathDenied(BackendError):
    pass


def check_path(path: str, roots: tuple[str, ...]) -> str:
    p = PurePosixPath(path)
    if not p.is_absolute() or ".." in p.parts or "\x00" in path:
        raise PathDenied(f"path not allowed: {path!r}")
    text = str(p)
    for root in roots:
        if root.endswith("/") and text.startswith(root):
            return text
        if not root.endswith("/") and text == root:
            return text
    raise PathDenied(f"path outside the allowlist: {path!r}")


def check_dir(path: str, roots: tuple[str, ...]) -> str:
    # check_path normalises "/proc/" to "/proc", which never starts with the root "/proc/". Listing a directory
    # root itself is allowed; everything else follows check_path.
    p = PurePosixPath(path)
    if p.is_absolute() and ".." not in p.parts and "\x00" not in path and f"{p}/" in roots:
        return str(p)
    return check_path(path, roots)


class Runner(Protocol):
    def run(self, argv: list[str], timeout: float = 30.0) -> str: ...


class FileIO(Protocol):
    def read(self, path: str) -> str: ...

    def write(self, path: str, text: str) -> None: ...

    def listdir(self, path: str) -> list[str]: ...


class LocalRunner:
    def __init__(self, allowed: tuple[str, ...]):
        self.allowed = allowed

    def run(self, argv: list[str], timeout: float = 30.0) -> str:
        if not argv or argv[0] not in self.allowed:
            raise CommandError(f"executable not allowed: {argv[:1]}")
        env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, env=env)
        except subprocess.TimeoutExpired as exc:
            raise CommandError(f"{argv[0]} timed out after {timeout}s") from exc
        if proc.returncode != 0:
            raise CommandError(f"{argv[0]} exited {proc.returncode}: {proc.stderr.strip()[:300]}")
        return proc.stdout


class LocalFiles:
    def read(self, path: str) -> str:
        with open(check_path(path, HOST_READ_ROOTS), encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def write(self, path: str, text: str) -> None:
        checked = check_path(path, HOST_WRITE_ROOTS)
        check_path(os.path.realpath(checked), HOST_WRITE_ROOTS)
        with open(checked, "w", encoding="utf-8") as fh:
            fh.write(text)

    def listdir(self, path: str) -> list[str]:
        return sorted(os.listdir(check_dir(path, HOST_READ_ROOTS)))


class GuestAgent:
    def __init__(self, runner: Runner, virsh: str, sleep: Callable[[float], None] = time.sleep, polls: int = 50):
        self.runner = runner
        self.virsh = virsh
        self.sleep = sleep
        self.polls = polls

    def command(self, domain: str, execute: str, arguments: dict[str, Any] | None = None) -> Any:
        payload: dict[str, Any] = {"execute": execute}
        if arguments is not None:
            payload["arguments"] = arguments
        out = self.runner.run([self.virsh, "qemu-agent-command", domain, json.dumps(payload)], timeout=30)
        try:
            return json.loads(out)["return"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise CommandError(f"bad guest agent reply for {execute}") from exc

    def read_file(self, domain: str, path: str, limit: int = 262144) -> str:
        check_path(path, GUEST_READ_ROOTS)
        handle = self.command(domain, "guest-file-open", {"path": path, "mode": "r"})
        try:
            data = self.command(domain, "guest-file-read", {"handle": handle, "count": limit})
        finally:
            self.command(domain, "guest-file-close", {"handle": handle})
        return base64.b64decode(data.get("buf-b64", "")).decode("utf-8", errors="replace")

    def write_file(self, domain: str, path: str, text: str) -> None:
        check_path(path, GUEST_WRITE_ROOTS)
        handle = self.command(domain, "guest-file-open", {"path": path, "mode": "w"})
        try:
            self.command(domain, "guest-file-write", {"handle": handle, "buf-b64": base64.b64encode(text.encode()).decode()})
        finally:
            self.command(domain, "guest-file-close", {"handle": handle})

    def exec(self, domain: str, argv: list[str], timeout_polls: int | None = None) -> str:
        if not _exec_allowed(argv):
            raise CommandError(f"guest command not allowed: {argv}")
        pid = self.command(domain, "guest-exec", {"path": argv[0], "arg": argv[1:], "capture-output": True})["pid"]
        for _ in range(timeout_polls or self.polls):
            status = self.command(domain, "guest-exec-status", {"pid": pid})
            if status.get("exited"):
                if status.get("exitcode", 0) != 0:
                    raise CommandError(f"guest {argv[0]} exited {status.get('exitcode')}")
                return base64.b64decode(status.get("out-data", "")).decode("utf-8", errors="replace")
            self.sleep(0.2)
        raise CommandError(f"guest {argv[0]} did not finish")


def _exec_allowed(argv: list[str]) -> bool:
    for prefix, arg_pattern in GUEST_EXEC_ALLOW:
        if tuple(argv[: len(prefix)]) != prefix:
            continue
        rest = argv[len(prefix):]
        if arg_pattern is None:
            return not rest
        return len(rest) == 1 and bool(arg_pattern.match(rest[0]))
    return False
