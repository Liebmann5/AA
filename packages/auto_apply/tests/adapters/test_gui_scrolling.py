"""Short screens: the onboarding form and the session wizard scroll, and their
action buttons are never the part that gets cut off (gui/scrolling.py).

Builds real windows on the session's one Tk root (conftest.tk_root);
AA's own window is checked in a separate Python process, as AA runs it (see
_ONBOARDING_CHECK). Skipped only where there is no screen (headless CI) —
any other Tk failure fails the test. Every pin was run against the tree before ScrollableFrame
existed and failed there:
the onboarding form needed 865 px in a 700 px window and its Create button was
never drawn, and the session wizard's Start button vanished below 703 px.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

tk = pytest.importorskip("tkinter")
from tkinter import ttk  # noqa: E402

from auto_apply.adapters.primary.gui import scrolling  # noqa: E402
from auto_apply.adapters.primary.gui.wizard import SessionConfigWizard  # noqa: E402


def _window(tk_root: Any, size: str = "400x300") -> Any:
    win = tk.Toplevel(tk_root)
    win.geometry(size)
    return win


def _walk(widget: Any) -> Iterator[Any]:
    for child in widget.winfo_children():
        yield child
        yield from _walk(child)


def _button(root: Any, text: str) -> Any:
    return next(w for w in _walk(root)
                if isinstance(w, ttk.Button) and text in str(w.cget("text")))


def _settle(root: Any, seconds: float = 0.3) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.01)


def _visible(root: Any, widget: Any) -> bool:
    root.update_idletasks()
    root.update()
    if not widget.winfo_ismapped() or widget.winfo_height() <= 1:
        return False
    y = widget.winfo_rooty() - root.winfo_rooty()
    x = widget.winfo_rootx() - root.winfo_rootx()
    return (y >= 0 and y + widget.winfo_height() <= root.winfo_height()
            and x + widget.winfo_width() <= root.winfo_width())


def _offers(n: int) -> tuple[Any, ...]:
    """Platforms as the wizard reads them (name, eligible)."""
    return tuple(SimpleNamespace(name=f"platform{i}", eligible=True) for i in range(n))


#: Runs in its own Python process: AA builds exactly one Tk root per process
#: (main.py), and on Windows a Tk start after AA's root was destroyed fails
#: under pytest's default output capture ("couldn't read file init.tcl: No
#: error") while passing with -s and outside pytest. A separate process is
#: how AA really runs; any Tk failure there still fails this test.
_ONBOARDING_CHECK = r"""
import json, sys, time
from pathlib import Path
from tkinter import ttk
from auto_apply.adapters.primary.gui import scrolling
from auto_apply.adapters.primary.gui.app import AutoApplyApp

class Repo:
    storage_dir = Path(".")
    def list_profiles(self): return []
    def check_plaintext_export_allowed(self): return None
    def __getattr__(self, n): return lambda *a, **k: None

class Services:
    profile_repo = Repo()
    def __getattr__(self, n): return lambda *a, **k: None

def walk(w):
    for c in w.winfo_children():
        yield c; yield from walk(c)

def settle(w, s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        w.update(); time.sleep(0.01)

app = AutoApplyApp(Services())
settle(app, 0.6)                       # the deferred bootstrap shows onboarding
out = {}
for size in ("900x700", "800x600"):
    app.geometry(size); settle(app, 0.3)
    b = next(w for w in walk(app) if isinstance(w, ttk.Button)
             and "Create Profile" in str(w.cget("text")))
    y = b.winfo_rooty() - app.winfo_rooty(); x = b.winfo_rootx() - app.winfo_rootx()
    f = next((w for w in walk(app) if isinstance(w, scrolling.ScrollableFrame)), None)
    visible = (bool(b.winfo_ismapped()) and b.winfo_height() > 1 and y >= 0
               and y + b.winfo_height() <= app.winfo_height()
               and x + b.winfo_width() <= app.winfo_width())
    overflows, bottom = False, 0.0
    if f is not None:
        overflows = f.overflows()
        f.canvas.yview_moveto(1.0); app.update()
        bottom = round(f.canvas.yview()[1], 3)
    out[size] = {"visible": visible, "overflows": overflows, "bottom": bottom}
app.destroy()
print("RESULT " + json.dumps(out))
"""


def test_onboarding_create_button_is_visible_and_the_form_scrolls(require_display: None) -> None:
    """TEETH: before the fix the Create button was packed below an 865 px
    form in a 700 px window — never drawn, so a first-time user on a
    1366x768 laptop could not create a profile at all."""
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    done = subprocess.run([sys.executable, "-c", _ONBOARDING_CHECK], capture_output=True,
                          text=True, timeout=180, env=env)
    lines = [ln for ln in done.stdout.splitlines() if ln.startswith("RESULT ")]
    assert done.returncode == 0 and lines, done.stderr[-2000:]
    for size, got in json.loads(lines[-1][len("RESULT "):]).items():
        assert got["visible"], f"{size}: the Create button is not visible"
        assert got["overflows"], f"{size}: the form should scroll here"
        assert got["bottom"] == pytest.approx(1.0), f"{size}: the bottom is not reachable"


@pytest.mark.parametrize("size", ["800x600", "900x420"])
def test_session_wizard_start_button_survives_a_short_window(tk_root: Any, size: str) -> None:
    """TEETH: before the fix, with seven platforms the panel needed 703 px
    and Start was packed last, so the window's 600 px minimum hid it."""
    win = _window(tk_root, size)
    try:
        wizard = SessionConfigWizard(win, on_complete=lambda r: None,
                                     platforms_vocabulary=_offers(7),
                                     preview_factory=lambda r: "")
        wizard.pack(fill=tk.BOTH, expand=True)
        _settle(win)
        assert _visible(win, _button(wizard, "Start Session"))
    finally:
        win.destroy()


def _tall_frame(win: Any, rows: int = 40) -> tuple[Any, list[Any]]:
    frame = scrolling.ScrollableFrame(win, padding=10)
    frame.pack(fill=tk.BOTH, expand=True)
    entries = [ttk.Entry(frame.body) for _ in range(rows)]
    for entry in entries:
        entry.pack(pady=4)
    _settle(win)
    return frame, entries


def test_tabbing_to_a_field_out_of_view_scrolls_it_into_view(tk_root: Any) -> None:
    """TEETH: X11 sends FocusIn to the focused field's containers after the
    field's own; reacting to those scrolled back to the top, so Tab moved
    the focus to a field the person could not see."""
    root = _window(tk_root)
    try:
        frame, entries = _tall_frame(root)
        root.focus_force()
        entries[-1].focus_force()
        _settle(root)
        if root.focus_get() is not entries[-1]:
            pytest.skip("the window manager would not give the test window focus")
        for container in (frame.body, frame.canvas):   # X11's NotifyVirtual order
            container.event_generate("<FocusIn>")
        _settle(root)
        assert _visible(root, entries[-1])
    finally:
        root.destroy()


def test_the_wheel_over_a_dropdown_scrolls_the_page_and_keeps_the_answer(tk_root: Any) -> None:
    """TEETH: Tk's combobox binding changes the selection on the wheel, so
    scrolling a form past a dropdown silently changed a setting (such as
    which answers AA may send unseen)."""
    root = _window(tk_root)
    try:
        frame, _ = _tall_frame(root)
        combo = ttk.Combobox(frame.body, values=["first", "second", "third"],
                             state="readonly")
        combo.current(0)
        combo.pack(before=frame.body.winfo_children()[0])
        _settle(root)
        top = frame.canvas.canvasy(0)
        combo.event_generate("<MouseWheel>", delta=-120, x=5, y=5,
                             rootx=combo.winfo_rootx() + 5, rooty=combo.winfo_rooty() + 5)
        root.update()
        assert combo.get() == "first"
        assert frame.canvas.canvasy(0) > top
    finally:
        root.destroy()


def test_no_scrollbar_when_the_content_fits(tk_root: Any) -> None:
    root = _window(tk_root, "400x600")
    try:
        frame = scrolling.ScrollableFrame(root)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame.body, text="short").pack()
        _settle(root)
        assert not frame.overflows()
        assert not frame._vbar.winfo_ismapped()
        assert not frame._hbar.winfo_ismapped()
    finally:
        root.destroy()


def test_windows_wheel_deltas_scroll_by_their_size() -> None:
    class E:
        def __init__(self, delta: int = 0, num: int | None = None) -> None:
            self.delta, self.num = delta, num

    assert scrolling._wheel_units(E(120)) == -1
    assert scrolling._wheel_units(E(-240)) == 2
    assert scrolling._wheel_units(E(3)) == -1          # macOS
    assert scrolling._wheel_units(E(num=4)) == -1      # X11 up
    assert scrolling._wheel_units(E(num=5)) == 1


def test_content_added_later_extends_the_scroll_range(tk_root: Any) -> None:
    """TEETH: with the body's height pinned to the first layout, rows added
    afterwards (a section shown when the person changes a choice) were never
    measured: no scrollbar, and the new rows could not be reached."""
    root = _window(tk_root)
    try:
        frame = scrolling.ScrollableFrame(root)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame.body, text="short").pack()
        _settle(root)
        assert not frame.overflows()
        last = None
        for _ in range(40):
            last = ttk.Entry(frame.body)
            last.pack(pady=4)
        _settle(root)
        assert frame.overflows()
        assert frame._vbar.winfo_ismapped()
        frame.canvas.yview_moveto(1.0)
        root.update()
        assert _visible(root, last)
    finally:
        root.destroy()
