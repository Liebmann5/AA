"""Short screens: the onboarding form and the session wizard scroll, and their
action buttons are never the part that gets cut off (gui/scrolling.py).

Builds real windows; skipped where there is no display (headless CI). Every
pin was run against the tree before ScrollableFrame existed and failed there:
the onboarding form needed 865 px in a 700 px window and its Create button was
never drawn, and the session wizard's Start button vanished below 703 px.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

tk = pytest.importorskip("tkinter")
from tkinter import ttk  # noqa: E402

from auto_apply.adapters.primary.gui import scrolling  # noqa: E402
from auto_apply.adapters.primary.gui.app import AutoApplyApp  # noqa: E402
from auto_apply.adapters.primary.gui.wizard import SessionConfigWizard  # noqa: E402


def _tk() -> Any:
    try:
        return tk.Tk()
    except tk.TclError:
        pytest.skip("no display")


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


class _NoProfiles:
    def list_profiles(self) -> list[str]:
        return []

    def __getattr__(self, name: str) -> Any:
        return lambda *a, **k: None


def _offers(n: int) -> tuple[Any, ...]:
    """Platforms as the wizard reads them (name, eligible)."""
    return tuple(SimpleNamespace(name=f"platform{i}", eligible=True) for i in range(n))


@pytest.mark.parametrize("size", ["900x700", "800x600"])
def test_onboarding_create_button_is_visible_and_the_form_scrolls(size: str) -> None:
    """TEETH: before the fix the Create button was packed below an 865 px
    form in a 700 px window — never drawn, so a first-time user on a
    1366x768 laptop could not create a profile at all."""
    app = AutoApplyApp(lambda p: None, lambda p, profile_repo=None: None, _NoProfiles())
    try:
        app.geometry(size)
        _settle(app, 0.6)                    # the deferred bootstrap shows onboarding
        button = _button(app, "Create Profile")
        assert _visible(app, button)
        frame = next(w for w in _walk(app) if isinstance(w, scrolling.ScrollableFrame))
        assert frame.overflows()
        frame.canvas.yview_moveto(1.0)
        app.update()
        assert frame.canvas.yview()[1] == pytest.approx(1.0)   # the bottom is reachable
    finally:
        app.destroy()


@pytest.mark.parametrize("size", ["800x600", "900x420"])
def test_session_wizard_start_button_survives_a_short_window(size: str) -> None:
    """TEETH: before the fix, with seven platforms the panel needed 703 px
    and Start was packed last, so the window's 600 px minimum hid it."""
    root = _tk()
    try:
        wizard = SessionConfigWizard(root, on_complete=lambda r: None,
                                     platforms_vocabulary=_offers(7),
                                     preview_factory=lambda r: "")
        wizard.pack(fill=tk.BOTH, expand=True)
        root.geometry(size)
        _settle(root)
        assert _visible(root, _button(wizard, "Start Session"))
    finally:
        root.destroy()


def _tall_frame(root: Any, rows: int = 40) -> tuple[Any, list[Any]]:
    root.geometry("400x300")
    frame = scrolling.ScrollableFrame(root, padding=10)
    frame.pack(fill=tk.BOTH, expand=True)
    entries = [ttk.Entry(frame.body) for _ in range(rows)]
    for entry in entries:
        entry.pack(pady=4)
    _settle(root)
    return frame, entries


def test_tabbing_to_a_field_out_of_view_scrolls_it_into_view() -> None:
    """TEETH: X11 sends FocusIn to the focused field's containers after the
    field's own; reacting to those scrolled back to the top, so Tab moved
    the focus to a field the person could not see."""
    root = _tk()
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


def test_the_wheel_over_a_dropdown_scrolls_the_page_and_keeps_the_answer() -> None:
    """TEETH: Tk's combobox binding changes the selection on the wheel, so
    scrolling a form past a dropdown silently changed a setting (such as
    which answers AA may send unseen)."""
    root = _tk()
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


def test_no_scrollbar_when_the_content_fits() -> None:
    root = _tk()
    try:
        root.geometry("400x600")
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


def test_content_added_later_extends_the_scroll_range() -> None:
    """TEETH: with the body's height pinned to the first layout, rows added
    afterwards (a section shown when the person changes a choice) were never
    measured: no scrollbar, and the new rows could not be reached."""
    root = _tk()
    try:
        root.geometry("400x300")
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
