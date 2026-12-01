"""Adapters-layer shared fixtures."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from typing import Any

import pytest


def _display_missing() -> bool:
    """True only where there is genuinely no screen: a Linux/BSD session
    with neither an X11 nor a Wayland display (headless CI). Windows and
    macOS always have one."""
    if sys.platform in ("win32", "darwin"):
        return False
    return not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


@pytest.fixture()
def require_display() -> None:
    """Skip a test that needs real windows when there is no screen.

    Only a missing screen skips. Any other failure to start Tk is a real
    error and fails the test with Tk's own message — it is never relabelled
    "no display" (that once hid intermittent Tk start failures on Windows).
    """
    pytest.importorskip("tkinter")
    if _display_missing():
        pytest.skip("no display (no DISPLAY or WAYLAND_DISPLAY)")


@pytest.fixture(scope="session")
def tk_root() -> Iterator[Any]:
    """The one hidden Tk root of the whole test session; tests build their
    windows as Toplevels on it and destroy them.

    AA builds exactly one Tk root per process (main.py), and so do the tests.
    On Windows, starting a second Tcl/Tk interpreter in a process after an
    earlier one was destroyed fails intermittently under pytest's output
    capture: "Can't find a usable tk.tcl ... couldn't read file
    .../tk.tcl: no such file or directory" for a file that is there
    (2026-11-30: 1 run in 5 with one root per module and a fresh root per
    settings test). One interpreter per session never starts a second.
    """
    tk = pytest.importorskip("tkinter")
    if _display_missing():
        pytest.skip("no display (no DISPLAY or WAYLAND_DISPLAY)")
    root = tk.Tk()
    root.withdraw()
    yield root
    root.destroy()
