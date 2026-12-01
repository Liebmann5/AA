"""The tests build one Tk root per process, as AA does (conftest.tk_root).

TEETH: on Windows a second Tcl/Tk interpreter in one process, started after
an earlier one was destroyed, fails intermittently under pytest's output
capture ("Can't find a usable tk.tcl"). Before this pin the settings-editor
tests started a fresh root per test; this source check fails on that. Code
that must build its own root (AA's window) runs in a separate process from a
string, which this check does not count.
"""

from __future__ import annotations

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parents[1]
ALLOWED = {TESTS / "adapters" / "conftest.py"}


def _builds_a_tk_root(node: ast.Call) -> bool:
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    return name == "Tk"


def test_only_the_shared_fixture_builds_a_tk_root() -> None:
    offenders = []
    for path in sorted(TESTS.rglob("*.py")):
        if path in ALLOWED:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        offenders += [f"{path.relative_to(TESTS)}:{n.lineno}"
                      for n in ast.walk(tree)
                      if isinstance(n, ast.Call) and _builds_a_tk_root(n)]
    assert not offenders, ("build windows on conftest.tk_root, not a new Tk(): "
                           + ", ".join(offenders))
