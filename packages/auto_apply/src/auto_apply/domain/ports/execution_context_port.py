"""Port contract for probing execution-context facts without guessing."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from auto_apply.domain.models.execution_context import ExecutionContextSnapshot


class ExecutionContextProbePort(Protocol):
    """Driven port measuring OS, container/VM, display, media, and binary facts."""

    def probe(
        self,
        *,
        data_dir: Path | None = None,
        is_portable_flag: bool = False,
    ) -> ExecutionContextSnapshot:
        """Probe execution-context facts, returning 'unknown' when indeterminate."""
        ...


__all__ = ("ExecutionContextProbePort",)
