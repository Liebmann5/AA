"""AA's scrollbars: one quiet look for every scrolling area in the GUI.

The default Tk scrollbars (ttk's clam theme, and the classic Tk scrollbar
inside ``ScrolledText``) draw raised arrow buttons and a heavy bevelled
thumb. AA's windows use one flat, slim style instead — a light trough, a
grey thumb that darkens under the pointer and while dragged, no arrow
buttons (the wheel, the keyboard and dragging still scroll). Nothing else
about AA's look changes.

The style is built from the clam theme's own trough and thumb elements,
copied under AA's names, so it looks the same whichever ttk theme is active
(clam, vista, aqua, default) — a plain colour change would be ignored by
themes that draw scrollbars natively. If the copy is not possible, the
theme's standard scrollbar is used: a look never stops a window opening.

Use ``styled_scrollbar(parent, ...)`` for a ttk scrollbar, and
``ScrolledText`` from here instead of ``tkinter.scrolledtext`` (same
interface).

``ScrollableFrame`` is the one scrolling container for a view whose content
can be taller (or wider) than the window — a form on a 1366x768 laptop, or a
window the person made smaller. Put the content in ``.body``; keep the
view's action buttons OUTSIDE it, in a bar packed first with
``side=tk.BOTTOM``, so they are never the part that gets cut off. The bars
appear only when the content does not fit. It scrolls with the wheel (all
three platforms' events, only the area under the pointer), with Page Up /
Page Down, and follows the keyboard: tabbing to a field that is out of view
scrolls it into view.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import scrolledtext, ttk
from typing import Any, Literal

VERTICAL_STYLE = "AA.Vertical.TScrollbar"
HORIZONTAL_STYLE = "AA.Horizontal.TScrollbar"

#: Colours: trough, thumb, thumb under the pointer, thumb while dragged.
TROUGH = "#EEEEEE"
THUMB = "#C2C2C2"
THUMB_ACTIVE = "#A0A0A0"
THUMB_PRESSED = "#808080"
#: Width of a vertical bar (height of a horizontal one), in pixels.
THICKNESS = 11


def ensure_scrollbar_style(widget: tk.Misc) -> str | None:
    """Register AA's scrollbar styles on ``widget``'s Tk interpreter.

    Returns the vertical style name, or None when the style could not be
    built (the theme's own scrollbar is then used). Idempotent.
    """
    try:
        style = ttk.Style(widget)
        names = set(style.element_names())
        if "AA.Vscrollbar.trough" not in names:
            for orient, ttk_name in (("V", "Vertical"), ("H", "Horizontal")):
                for part in ("trough", "thumb"):
                    style.element_create(f"AA.{orient}scrollbar.{part}", "from", "clam",
                                         f"{ttk_name}.Scrollbar.{part}")
        # Tk's layout spec is nested lists and dicts; typeshed's _Layout
        # cannot express "children", hence Any.
        vertical: Any = [("AA.Vscrollbar.trough", {"sticky": "ns", "children": [
            ("AA.Vscrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})]
        horizontal: Any = [("AA.Hscrollbar.trough", {"sticky": "we", "children": [
            ("AA.Hscrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})]
        style.layout(VERTICAL_STYLE, vertical)
        style.layout(HORIZONTAL_STYLE, horizontal)
        for name in (VERTICAL_STYLE, HORIZONTAL_STYLE):
            style.configure(name, troughcolor=TROUGH, background=THUMB,
                            bordercolor=TROUGH, lightcolor=THUMB, darkcolor=THUMB,
                            gripcount=0, gripsize=0, relief="flat", borderwidth=0,
                            width=THICKNESS, arrowsize=THICKNESS)
            style.map(name,
                      background=[("pressed", THUMB_PRESSED), ("active", THUMB_ACTIVE)],
                      lightcolor=[("pressed", THUMB_PRESSED), ("active", THUMB_ACTIVE)],
                      darkcolor=[("pressed", THUMB_PRESSED), ("active", THUMB_ACTIVE)])
        return VERTICAL_STYLE
    except tk.TclError:
        return None


def styled_scrollbar(parent: tk.Misc, orient: Literal["horizontal", "vertical"] = "vertical",
                     **kw: Any) -> ttk.Scrollbar:
    """A ttk scrollbar in AA's style (the theme's own if the style fails)."""
    if ensure_scrollbar_style(parent) is not None:
        kw.setdefault("style", VERTICAL_STYLE if orient == tk.VERTICAL else HORIZONTAL_STYLE)
    return ttk.Scrollbar(parent, orient=orient, **kw)


class ScrolledText(scrolledtext.ScrolledText):
    """``tkinter.scrolledtext.ScrolledText`` with AA's scrollbar.

    Same interface: a Text widget whose geometry methods place the frame
    holding it and its scrollbar.
    """

    def __init__(self, master: tk.Misc | None = None, **kw: Any) -> None:
        super().__init__(master, **kw)
        old = self.vbar
        bar = styled_scrollbar(self.frame, "vertical", command=self.yview)
        old.destroy()
        # ScrolledText routes pack() to its frame, so the Text is re-packed
        # through tk.Text's own method (as the standard library does) to sit
        # left of the new bar.
        tk.Text.pack_forget(self)
        bar.pack(side=tk.RIGHT, fill=tk.Y)
        tk.Text.pack(self, side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.vbar = bar  # type: ignore[assignment]
        self.configure(yscrollcommand=bar.set)


#: Widgets that scroll themselves: the wheel over them is theirs.
_SELF_SCROLLING = (tk.Text, tk.Listbox, ttk.Treeview)
#: Widgets whose VALUE the wheel changes (Tk's class bindings). Inside a
#: scroll area the wheel scrolls the page instead and never changes an
#: answer the person did not touch; clicks and keys still choose.
_WHEEL_GUARDED = (ttk.Combobox, ttk.Spinbox, tk.Spinbox)
_GUARD_TAG = "AAScrollWheelGuard"


class ScrollableFrame(ttk.Frame):
    """A frame whose ``body`` scrolls when it does not fit (see module doc)."""

    def __init__(self, master: tk.Misc, *, padding: Any = 0, **kw: Any) -> None:
        super().__init__(master, **kw)
        self._aa_scrollable = True
        background = ""
        try:
            background = str(ttk.Style(self).lookup("TFrame", "background"))
        except tk.TclError:
            pass
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        if background:
            self.canvas.configure(background=background)
        self._vbar = styled_scrollbar(self, "vertical", command=self.canvas.yview)
        self._hbar = styled_scrollbar(self, "horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self._vbar.set, xscrollcommand=self._hbar.set)
        self.body = ttk.Frame(self.canvas, padding=padding)
        self._window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self._vbar.grid(row=0, column=1, sticky="ns")
        self._hbar.grid(row=1, column=0, sticky="ew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        _install_guard(self)
        self.body.bind("<Configure>", self._sync, add="+")
        self.canvas.bind("<Configure>", self._sync, add="+")
        _install_dispatch(self.winfo_toplevel())

    def _sync(self, _event: Any = None) -> None:
        """Fit the body to the canvas, set the scroll region, show the bars
        only when the content does not fit.

        Only the body's WIDTH is set (to fill the canvas); its height stays
        its own, so content added or removed later changes the body's size
        and brings another <Configure> here.
        """
        try:
            cw, ch = self.canvas.winfo_width(), self.canvas.winfo_height()
            rw, rh = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
            self.canvas.itemconfigure(self._window, width=max(cw, rw))
            self.canvas.configure(scrollregion=(0, 0, max(cw, rw), max(ch, rh)))
            for bar, overflow in ((self._vbar, rh > ch), (self._hbar, rw > cw)):
                if overflow:
                    bar.grid()
                else:
                    bar.grid_remove()
            if rh <= ch:
                self.canvas.yview_moveto(0)
            if rw <= cw:
                self.canvas.xview_moveto(0)
        except tk.TclError:
            pass  # the window is closing

    def overflows(self) -> bool:
        """Is the body taller than the visible area?"""
        return self.body.winfo_reqheight() > self.canvas.winfo_height()

    def scroll_units(self, units: int) -> None:
        if self.overflows():
            self.canvas.yview_scroll(units, "units")

    def scroll_pages(self, pages: int) -> None:
        if self.overflows():
            self.canvas.yview_scroll(pages, "pages")

    def show(self, widget: tk.Misc) -> None:
        """Scroll so ``widget`` (inside the body) is in view."""
        try:
            self.update_idletasks()
            total_h = max(int(float(self.canvas.cget("scrollregion").split()[3])), 1)
            total_w = max(int(float(self.canvas.cget("scrollregion").split()[2])), 1)
            y = widget.winfo_rooty() - self.body.winfo_rooty()
            x = widget.winfo_rootx() - self.body.winfo_rootx()
            h, w = widget.winfo_height(), widget.winfo_width()
            top, view_h = self.canvas.canvasy(0), self.canvas.winfo_height()
            left, view_w = self.canvas.canvasx(0), self.canvas.winfo_width()
            if y < top:
                self.canvas.yview_moveto(y / total_h)
            elif y + h > top + view_h:
                self.canvas.yview_moveto((y + h - view_h) / total_h)
            if x < left:
                self.canvas.xview_moveto(x / total_w)
            elif x + w > left + view_w:
                self.canvas.xview_moveto((x + w - view_w) / total_w)
        except (tk.TclError, ValueError, IndexError):
            pass


def _owner(widget: Any, *, wheel: bool = True) -> "ScrollableFrame | None":
    """The nearest ScrollableFrame holding ``widget`` in its body. For the
    wheel, None when a self-scrolling widget comes first (its wheel)."""
    w = widget
    while w is not None and not isinstance(w, str):
        if wheel and isinstance(w, _SELF_SCROLLING):
            return None
        if getattr(w, "_aa_scrollable", False):
            return w
        w = getattr(w, "master", None)
    return None


def _wheel_units(event: Any) -> int:
    if getattr(event, "num", None) == 4:
        return -1
    if getattr(event, "num", None) == 5:
        return 1
    delta = int(getattr(event, "delta", 0) or 0)
    if abs(delta) >= 120:          # Windows: multiples of 120
        return -int(delta / 120)
    return -1 if delta > 0 else 1 if delta < 0 else 0  # macOS: small deltas


def _install_guard(widget: tk.Misc) -> None:
    """The wheel over a guarded value widget scrolls its area, then stops,
    so the widget's own binding never changes the value (one class binding
    per Tk interpreter)."""
    if getattr(widget.winfo_toplevel(), "_aa_scroll_guard", False):
        return
    setattr(widget.winfo_toplevel(), "_aa_scroll_guard", True)

    def guard(event: Any) -> str:
        frame = _owner(event.widget)
        units = _wheel_units(event)
        if frame is not None and units:
            frame.scroll_units(units)
        return "break"

    for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        widget.bind_class(_GUARD_TAG, sequence, guard)


def _install_dispatch(toplevel: tk.Misc) -> None:
    """One set of handlers per window, on its toplevel's binding tag (every
    widget in the window carries it), finding the area to scroll from the
    pointer (wheel) or the focus (keys)."""
    if getattr(toplevel, "_aa_scroll_dispatch", False):
        return
    setattr(toplevel, "_aa_scroll_dispatch", True)

    def on_wheel(event: Any) -> str | None:
        try:
            under = toplevel.winfo_containing(event.x_root, event.y_root)
        except (tk.TclError, KeyError):
            return None
        frame = _owner(under)
        if frame is None:
            return None
        units = _wheel_units(event)
        if units:
            frame.scroll_units(units)
        return "break"

    def on_page(event: Any, pages: int) -> str | None:
        frame = _owner(event.widget)
        if frame is None:
            return None
        frame.scroll_pages(pages)
        return None

    def on_focus(event: Any) -> None:
        # X11 also sends FocusIn to the focused widget's containers (detail
        # NotifyVirtual), after the widget's own: act only for the widget
        # that holds the focus, or a container would scroll back to the top.
        widget = event.widget
        frame = _owner(widget, wheel=False)
        if frame is None or widget in (frame, frame.body, frame.canvas):
            return

        def follow() -> None:
            try:
                if widget.focus_get() is widget:
                    frame.show(widget)
            except (tk.TclError, KeyError):
                pass

        frame.after_idle(follow)

    for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        toplevel.bind(sequence, on_wheel, add="+")
    toplevel.bind("<Prior>", lambda e: on_page(e, -1), add="+")
    toplevel.bind("<Next>", lambda e: on_page(e, 1), add="+")
    toplevel.bind("<FocusIn>", on_focus, add="+")

    def on_map(event: Any) -> None:
        # Every widget is mapped before anyone can wheel over it, whenever
        # it was added: guard value widgets inside a scroll area then.
        widget = event.widget
        if isinstance(widget, _WHEEL_GUARDED) and _owner(widget) is not None:
            tags = widget.bindtags()
            if _GUARD_TAG not in tags:
                widget.bindtags((_GUARD_TAG, *tags))

    toplevel.bind("<Map>", on_map, add="+")


__all__ = ["HORIZONTAL_STYLE", "VERTICAL_STYLE", "ScrollableFrame", "ScrolledText",
           "ensure_scrollbar_style", "styled_scrollbar"]
