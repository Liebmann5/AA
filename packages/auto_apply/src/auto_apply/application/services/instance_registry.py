"""The instance registry — how uninstall tells whether AA is running.

Not a lock. A single lock file would go stale on SIGKILL and would forbid
the legitimate case of two AA processes; the registry is a DIRECTORY with
one small JSON record per live instance, written at session build and
removed at clean exit (the atexit hook in composition_root). Liveness is
not the file's presence but the process behind it: the pid must exist AND
its start time must match what the record claims (the PID-reuse guard).

Host resolution is injected from `PlatformInspector.hostname()` via
`composition_root`, keeping `application/` free of direct `socket` imports.
"""

from __future__ import annotations

import json
import os
import platform
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import psutil

_START_TOLERANCE_SECONDS = 5.0
_default_host_resolver: Callable[[], str] | None = None


def set_default_host_resolver(resolver: Callable[[], str] | None) -> None:
    """Register the host-name resolver wired by `composition_root`."""
    global _default_host_resolver  # noqa: PLW0603
    _default_host_resolver = resolver


def _fallback_host() -> str:
    return (
        os.environ.get("COMPUTERNAME")
        or os.environ.get("HOSTNAME")
        or platform.node()
        or "unknown"
    )


@dataclass(frozen=True)
class InstanceRecord:
    """One live AA process."""

    pid: int
    started_at: float
    host: str


def pid_alive(pid: int, started_at: float) -> bool:
    """True when pid exists AND was started when the record claims."""
    if pid <= 0 or not psutil.pid_exists(pid):
        return False
    try:
        created = psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False
    return abs(created - started_at) <= _START_TOLERANCE_SECONDS


class InstanceRegistry:
    """One record per live AA instance inside the data root."""

    def __init__(
        self,
        directory: Path,
        *,
        host_resolver: Callable[[], str] | None = None,
    ) -> None:
        self._dir = directory
        self._host_resolver = host_resolver

    def register(self) -> Path:
        """Record this process. Creates the directory lazily — never at import."""
        self._dir.mkdir(parents=True, exist_ok=True)
        resolver = self._host_resolver or _default_host_resolver or _fallback_host
        payload = {
            "pid": os.getpid(),
            "started_at": psutil.Process().create_time(),
            "host": resolver(),
        }
        target = self._dir / f"{payload['pid']}.instance.json"
        target.write_bytes(json.dumps(payload, sort_keys=True).encode("utf-8"))
        return target

    def unregister(self, pid: int | None = None) -> None:
        """Remove this process's record. Idempotent."""
        try:
            (self._dir / f"{pid or os.getpid()}.instance.json").unlink()
        except FileNotFoundError:
            pass

    def alive(self) -> list[InstanceRecord]:
        """Live instances, sweeping records whose process is gone."""
        if not self._dir.exists():
            return []
        found: list[InstanceRecord] = []
        for file in sorted(self._dir.glob("*.instance.json")):
            try:
                record = json.loads(file.read_bytes().decode("utf-8"))
                pid = int(record["pid"])
                started = float(record["started_at"])
            except (OSError, ValueError, KeyError, TypeError):
                file.unlink(missing_ok=True)
                continue
            if pid_alive(pid, started):
                found.append(
                    InstanceRecord(
                        pid=pid,
                        started_at=started,
                        host=str(record.get("host", "")),
                    )
                )
            else:
                file.unlink(missing_ok=True)
        return found
