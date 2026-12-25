"""Driven port for OS process execution (`ProcessRunnerPort`).

Isolates subprocess invocation and detached child-process spawning from
application-layer install and uninstall services so tests run hermetically
and application modules import zero `subprocess` symbols directly.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ProcessRunnerPort(Protocol):
    """Driven contract for synchronous and detached child-process execution."""

    def run(self, cmd: list[str], **kwargs: Any) -> Any:
        """Run *cmd* synchronously and return a result carrying `returncode`,
        `stdout`, and `stderr`."""
        ...

    def launch_detached(self, cmd: list[str], **kwargs: Any) -> Any:
        """Spawn *cmd* detached from the current process tree and return."""
        ...


__all__ = ["ProcessRunnerPort"]
