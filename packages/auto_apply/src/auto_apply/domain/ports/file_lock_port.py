"""Driven port for exclusive OS file locking (`FileLockPort`).

Isolates platform-specific locking primitives (`msvcrt` on Windows, `fcntl` on
POSIX) behind a narrow domain contract consumed by `ProfileLock` and future
store migration locks.
"""

from __future__ import annotations

from typing import IO, Protocol, runtime_checkable


@runtime_checkable
class FileLockPort(Protocol):
    """Non-blocking exclusive OS file-descriptor lock contract."""

    def is_supported(self) -> bool:
        """Return True when the current platform provides an OS-level lock."""
        ...

    def try_lock(self, fh: IO[bytes]) -> None:
        """Acquire a non-blocking exclusive lock on *fh*, or raise `OSError`."""
        ...

    def unlock(self, fh: IO[bytes]) -> None:
        """Release the exclusive lock held on *fh*."""
        ...


__all__ = ["FileLockPort"]
