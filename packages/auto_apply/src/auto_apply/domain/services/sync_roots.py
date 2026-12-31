"""Pure cloud-sync folder detection rules shared across application and OS adapters.

Zero direct environment or Windows registry reads live here: callers pass the
environment mapping, any platform registry roots, and optional filesystem
readers so domain boundaries and hermetic unit tests remain clean.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

__all__ = ["ONEDRIVE_ENV_VARS", "find_sync_root"]

ONEDRIVE_ENV_VARS: tuple[str, ...] = (
    "OneDrive",
    "OneDriveConsumer",
    "OneDriveCommercial",
)


def _default_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _default_read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _dropbox_roots(
    env: Mapping[str, str],
    home: Path,
    read_text_fn: Callable[[Path], str],
) -> list[Path]:
    candidates: list[Path] = []
    for var in ("APPDATA", "LOCALAPPDATA"):
        base = env.get(var)
        if base:
            candidates.append(Path(base) / "Dropbox" / "info.json")
    candidates.append(home / ".dropbox" / "info.json")
    roots: list[Path] = []
    for info in candidates:
        try:
            data = json.loads(read_text_fn(info))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for account in data.values():
            if isinstance(account, dict) and isinstance(account.get("path"), str):
                roots.append(Path(account["path"]))
    return roots


def _safe_call_exists(exists_fn: Callable[[Path], bool], path: Path) -> bool:
    try:
        return bool(exists_fn(path))
    except OSError:
        return False


def _google_drive_roots(
    home: Path,
    exists_fn: Callable[[Path], bool],
) -> list[Path]:
    roots = [home / "My Drive"]
    if sys.platform == "win32":
        roots.append(Path("G:\\My Drive"))
    return [r for r in roots if _safe_call_exists(exists_fn, r)]


def _within(path: Path, root: Path) -> bool:
    try:
        p = os.path.normcase(os.path.abspath(str(path)))
        r = os.path.normcase(os.path.abspath(str(root)))
    except (OSError, ValueError):
        return False
    if not r:
        return False
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def find_sync_root(
    path: Path,
    *,
    env: Mapping[str, str],
    home: Path | None = None,
    registry_roots: Sequence[Path] = (),
    exists_fn: Callable[[Path], bool] | None = None,
    read_text_fn: Callable[[Path], str] | None = None,
) -> str | None:
    """Return ``"<vendor>: <root>"`` when ``path`` lies in a known sync folder, else ``None``."""
    check_exists = exists_fn or _default_exists
    read_text = read_text_fn or _default_read_text
    try:
        resolved_home = Path.home() if home is None else home
    except (OSError, RuntimeError):
        resolved_home = Path(".")

    found: list[tuple[str, Path]] = []
    upper = {k.upper(): v for k, v in env.items()}
    for var in ONEDRIVE_ENV_VARS:
        val = upper.get(var.upper())
        if val:
            found.append(("OneDrive", Path(val)))
    found.extend(("OneDrive", r) for r in registry_roots)
    found.extend(("Dropbox", r) for r in _dropbox_roots(env, resolved_home, read_text))
    found.extend(("Google Drive", r) for r in _google_drive_roots(resolved_home, check_exists))
    for vendor, root in found:
        if _within(path, root):
            return f"{vendor}: {root}"
    return None
