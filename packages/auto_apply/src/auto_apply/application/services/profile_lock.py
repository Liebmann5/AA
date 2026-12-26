"""One profile, one submitting process; and where the data actually lives.

Phase 0 (P0-3), AA_ENGINE_MATH.md §2 "One profile, one process" and §10.

OS file-descriptor locking (`msvcrt` / `fcntl`) and Windows OneDrive registry
inspection (`winreg`) live in `adapters/secondary/os/file_lock_adapter.py`
behind `FileLockPort` and an injected registry-roots callable so this
application-layer module imports zero platform-locking or registry modules.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from auto_apply.domain.ports.file_lock_port import FileLockPort

logger = logging.getLogger(__name__)

__all__ = [
    "ALLOW_SYNCED_ENV_VAR",
    "HELD",
    "STORAGE",
    "UNSUPPORTED",
    "ProfileLock",
    "detect_sync_root",
    "lock_supported",
    "set_default_lock_backend",
    "synced_override",
]

ALLOW_SYNCED_ENV_VAR = "AA_ALLOW_SYNCED_PROFILE"

_ONEDRIVE_VARS = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")

HELD = "held"
UNSUPPORTED = "unsupported"
STORAGE = "storage"

_HELD_ERRNOS = frozenset(
    {errno.EAGAIN, errno.EWOULDBLOCK}
    | (
        {errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)}
        if sys.platform == "win32"
        else set()
    )
)

_default_lock_adapter: FileLockPort | None = None
_default_registry_roots_reader: Callable[[], list[Path]] | None = None


def set_default_lock_backend(
    lock_adapter: FileLockPort | None,
    registry_roots_reader: Callable[[], list[Path]] | None = None,
) -> None:
    """Register the OS file-lock adapter and OneDrive registry-roots reader."""
    global _default_lock_adapter, _default_registry_roots_reader  # noqa: PLW0603
    _default_lock_adapter = lock_adapter
    _default_registry_roots_reader = registry_roots_reader


def lock_supported() -> bool:
    """Return True when an OS-level exclusive lock adapter is available."""
    if _default_lock_adapter is None:
        return False
    return _default_lock_adapter.is_supported()


class ProfileLock:
    """An exclusive, process-lifetime lock for one profile's submissions."""

    def __init__(
        self,
        path: Path,
        *,
        lock_adapter: FileLockPort | None = None,
    ) -> None:
        self._path = Path(path)
        self._explicit_adapter = lock_adapter
        self._active_adapter: FileLockPort | None = None
        self._fh: IO[bytes] | None = None
        self._refusal: str | None = None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def held(self) -> bool:
        return self._fh is not None

    @property
    def refusal(self) -> str | None:
        """Why the last `acquire` failed: `HELD`, `UNSUPPORTED` or `STORAGE`;
        `None` when it succeeded or was never tried."""
        return self._refusal

    def acquire(self) -> bool:
        """Take the lock without waiting. True when this object holds it."""
        if self._fh is not None:
            return True
        if self._explicit_adapter is not None:
            adapter = self._explicit_adapter
            supported = adapter.is_supported()
        else:
            adapter = _default_lock_adapter  # type: ignore[assignment]
            supported = lock_supported() and adapter is not None
        if not supported or adapter is None:
            logger.warning("profile lock: no OS lock on this platform; submission refused")
            self._refusal = UNSUPPORTED
            return False
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(self._path, "a+b")  # noqa: SIM115 — held for the process
        except OSError as exc:
            logger.warning(
                "profile lock: cannot open the lock file (%s, errno %s)",
                type(exc).__name__,
                exc.errno,
            )
            self._refusal = STORAGE
            return False
        try:
            adapter.try_lock(fh)
        except OSError as exc:
            fh.close()
            self._refusal = HELD if exc.errno in _HELD_ERRNOS else STORAGE
            if self._refusal == STORAGE:
                logger.warning(
                    "profile lock: cannot lock the lock file (%s, errno %s)",
                    type(exc).__name__,
                    exc.errno,
                )
            return False
        self._fh = fh
        self._active_adapter = adapter
        self._refusal = None
        return True

    def release(self) -> None:
        """Release the lock (the OS also releases it when the process ends)."""
        fh, self._fh = self._fh, None
        adapter, self._active_adapter = self._active_adapter, None
        if fh is None:
            return
        try:
            if adapter is not None:
                adapter.unlock(fh)
        except OSError:
            pass
        finally:
            fh.close()


def synced_override(storage_cfg: Any, *, allow_env_overrides: bool = True) -> bool:
    """Has the person opted in to submitting from a synced folder?"""
    if allow_env_overrides and str(os.environ.get(ALLOW_SYNCED_ENV_VAR, "")).strip().lower() in (
        "1",
        "true",
        "yes",
    ):
        return True
    if isinstance(storage_cfg, dict):
        return storage_cfg.get("allow_synced_profile") is True
    return False


def _dropbox_roots(env: dict[str, str], home: Path) -> list[Path]:
    candidates: list[Path] = []
    for var in ("APPDATA", "LOCALAPPDATA"):
        base = env.get(var)
        if base:
            candidates.append(Path(base) / "Dropbox" / "info.json")
    candidates.append(home / ".dropbox" / "info.json")
    roots: list[Path] = []
    for info in candidates:
        try:
            data = json.loads(info.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for account in data.values():
            if isinstance(account, dict) and isinstance(account.get("path"), str):
                roots.append(Path(account["path"]))
    return roots


def _onedrive_registry_roots() -> list[Path]:
    """Each OneDrive account's `UserFolder` as OneDrive records it on Windows."""
    if sys.platform != "win32" or _default_registry_roots_reader is None:
        return []
    return list(_default_registry_roots_reader())


def _google_drive_roots(home: Path) -> list[Path]:
    roots = [home / "My Drive"]
    if sys.platform == "win32":
        roots.append(Path("G:\\My Drive"))
    return [r for r in roots if _exists(r)]


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _within(path: Path, root: Path) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(str(path)))
        r = os.path.normcase(os.path.abspath(str(root)))
    except (OSError, ValueError):
        return False
    if not r:
        return False
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def detect_sync_root(
    path: Path,
    *,
    env: dict[str, str] | None = None,
    home: Path | None = None,
    registry_roots_reader: Callable[[], list[Path]] | None = None,
) -> str | None:
    """The documented sync root `path` lies in, as `"<vendor>: <root>"`,
    or `None` when none was detected (which never means "not synced")."""
    env = dict(os.environ) if env is None else env
    try:
        home = Path.home() if home is None else home
    except (OSError, RuntimeError):
        home = Path(".")
    found: list[tuple[str, Path]] = []
    upper = {k.upper(): v for k, v in env.items()}
    for var in _ONEDRIVE_VARS:
        val = upper.get(var.upper())
        if val:
            found.append(("OneDrive", Path(val)))
    reg_roots = (
        list(registry_roots_reader())
        if registry_roots_reader is not None
        else _onedrive_registry_roots()
    )
    found.extend(("OneDrive", r) for r in reg_roots)
    found.extend(("Dropbox", r) for r in _dropbox_roots(env, home))
    found.extend(("Google Drive", r) for r in _google_drive_roots(home))
    for vendor, root in found:
        if _within(path, root):
            return f"{vendor}: {root}"
    return None
