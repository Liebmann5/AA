"""Secondary OS adapter for exclusive file locking and Windows OneDrive registry roots."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import IO

from auto_apply.domain.ports.file_lock_port import FileLockPort

_ONEDRIVE_ACCOUNTS_KEY = r"Software\Microsoft\OneDrive\Accounts"


class OSFileLockAdapter(FileLockPort):
    """Platform-native exclusive file lock (`msvcrt` on Windows, `fcntl` on POSIX)."""

    def is_supported(self) -> bool:
        try:
            if sys.platform == "win32":
                import msvcrt  # noqa: F401, PLC0415
            else:
                import fcntl  # noqa: F401, PLC0415
        except ImportError:
            return False
        return True

    def try_lock(self, fh: IO[bytes]) -> None:
        if sys.platform == "win32":
            import msvcrt  # noqa: PLC0415

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl  # noqa: PLC0415

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def unlock(self, fh: IO[bytes]) -> None:
        if sys.platform == "win32":
            import msvcrt  # noqa: PLC0415

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl  # noqa: PLC0415

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def windows_onedrive_registry_roots() -> list[Path]:
    """Return each OneDrive account's `UserFolder` recorded in `HKCU` on Windows."""
    if sys.platform != "win32":
        return []
    try:
        import winreg  # noqa: PLC0415
    except ImportError:
        return []
    roots: list[Path] = []
    try:
        accounts = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _ONEDRIVE_ACCOUNTS_KEY)
    except OSError:
        return roots
    with accounts:
        index = 0
        while True:
            try:
                name = winreg.EnumKey(accounts, index)
            except OSError:
                break
            index += 1
            try:
                with winreg.OpenKey(accounts, name) as account:
                    folder, _kind = winreg.QueryValueEx(account, "UserFolder")
            except OSError:
                continue
            if isinstance(folder, str) and folder.strip():
                roots.append(Path(folder.strip()))
    return roots


__all__ = ["OSFileLockAdapter", "windows_onedrive_registry_roots"]
