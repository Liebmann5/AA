"""Which Python AA's environment is built on — the host's, or AA's own.

AA accommodates the computer it lands on (ENGINEERING_PHILOSOPHY principle
1): a suitable Python that is already installed is used as found, recorded
as pre-existing and never touched by uninstall. AA downloads its own
(uv-managed, inside the AA root, tkinter bundled) only when the computer has
no suitable one — and only with the consent the install plan already asked
for.

"Suitable" is feature detection, not a version guess: each candidate is RUN
once with a tiny probe and must report CPython >= 3.10 on this machine's
architecture with working ssl and sqlite3. A candidate without tkinter can
still run AA (the CLI needs no GUI toolkit), so it is chosen only when no
better option exists, and the report says what that costs.

Order of preference, first match wins:
  1. what the person asked for (--python managed | --python PATH);
  2. the Python an earlier install chose, while it still passes the probe
     (a repair never silently switches interpreters);
  3. a host Python with working tkinter — preferring the fewest dropped
     requested extras first, then newest supported non-EOL minor, then
     supported EOL (3.10, with a plain warning), then a newer untested minor
     (with a plain warning). When no host Python supports all requested extras
     and AA's own Python supports more of them, AA's own Python wins (unless
     offline); when no available Python supports every requested extra, the
     report states plainly which extras each choice would lose;
  4. AA's own Python, already present in the root;
  5. AA's own Python, downloaded (refused when offline);
  6. offline only: a host Python without tkinter, CLI-only, said plainly.

The supported Python minors come from one single source of truth:
packages/auto_apply/pyproject.toml's classifiers (with importlib.metadata
fallback for wheel-only installs). tests/infrastructure/test_python_support_parity.py
enforces parity across pyproject.toml, ci.yml, black/ruff/mypy, install_pins.txt,
and this module.

macOS: /usr/bin/python3 is a stub until Apple's Command Line Tools are
installed, and merely running it opens a system install dialog. Without
the tools, host discovery is skipped entirely (uv is asked for managed
Pythons only), so AA never triggers that dialog.

Pure decision + one injected runner: the pins run without a real Python.
"""
from __future__ import annotations

import importlib.metadata
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_PKG_PYPROJECT = Path(__file__).resolve().parents[5] / "pyproject.toml"
_CLASSIFIER_PY = re.compile(r"Programming Language :: Python :: 3\.(\d+)")

#: Supported minors that have reached upstream end-of-life (kept supported for
#: worst-case long-lived hosts such as Ubuntu 22.04 LTS, with a plain warning).
EOL_MINORS: tuple[tuple[int, int], ...] = ((3, 10),)


def supported_python_minors(pyproject_path: Path = _PKG_PYPROJECT) -> tuple[tuple[int, int], ...]:
    """Read supported (major, minor) pairs from the single source of truth:
    packages/auto_apply/pyproject.toml classifiers, falling back to installed
    package metadata when running from a wheel without the source manifest."""
    classifiers: list[str] = []
    if pyproject_path.is_file():
        classifiers = pyproject_path.read_text(encoding="utf-8").splitlines()
    else:
        try:
            classifiers = list(importlib.metadata.metadata("auto_apply").get_all("Classifier") or [])
        except importlib.metadata.PackageNotFoundError:
            classifiers = []
    minors = sorted({(3, int(m)) for line in classifiers for m in _CLASSIFIER_PY.findall(line)})
    if not minors:
        raise RuntimeError(
            "could not determine supported Python versions from "
            f"{pyproject_path} or auto_apply package metadata"
        )
    return tuple(minors)


#: Minors CI exercises on all three operating systems (derived from pyproject.toml,
#: newest first for display/preference clarity).
CI_PROVEN_MINORS: tuple[tuple[int, int], ...] = tuple(reversed(supported_python_minors()))
MIN_VERSION: tuple[int, int] = supported_python_minors()[0]

#: Run inside each candidate. Prints one JSON line; never raises.
#: Verifies tkinter.Tcl() (no display needed) so a broken Tcl install without
#: init.tcl is not misreported as GUI-capable.
PROBE_SOURCE = (
    "import json,platform,sys\n"
    "r={'v':list(sys.version_info[:3]),'impl':platform.python_implementation(),"
    "'bits':64 if sys.maxsize>2**32 else 32}\n"
    "for m in ('ssl','sqlite3'):\n"
    "    try:\n"
    "        __import__(m);r[m]=True\n"
    "    except Exception:\n"
    "        r[m]=False\n"
    "try:\n"
    "    import tkinter;tkinter.Tcl().eval('info patchlevel');r['tkinter']=True\n"
    "except Exception:\n"
    "    r['tkinter']=False\n"
    "print(json.dumps(r))\n"
)


@dataclass(frozen=True)
class Candidate:
    path: Path
    version: tuple[int, int, int]
    has_tk: bool
    managed: bool  # inside the AA root's python/ folder


@dataclass(frozen=True)
class PythonChoice:
    kind: str  # "host" | "managed"
    path: Path | None  # host: the interpreter; managed: None (uv resolves it)
    version: str  # "3.12.15"
    has_tk: bool
    download: bool  # managed and not yet present
    notes: tuple[str, ...] = ()

    @property
    def origin(self) -> str:
        return "aa" if self.kind == "managed" else "preexisting"


class PythonChoiceError(RuntimeError):
    """No usable Python, said in plain words."""


def macos_tools_present(runner: Callable[..., Any]) -> bool:
    """True when Apple's developer tools are installed (xcode-select -p
    prints a directory that exists). xcode-select -p itself never prompts."""
    try:
        result = runner(["xcode-select", "-p"])
    except (OSError, ValueError):
        return False
    out = str(getattr(result, "stdout", "") or "").strip()
    return getattr(result, "returncode", 1) == 0 and bool(out) and Path(out).exists()


def _probe(runner: Callable[..., Any], path: Path) -> dict | None:
    try:
        # -I: ignore the person's environment and site-packages; -B: never
        # write bytecode into that Python's own folders.
        result = runner([str(path), "-I", "-B", "-c", PROBE_SOURCE], timeout=60)
    except Exception:  # noqa: BLE001 — a probe must not crash the install
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    for raw_line in str(getattr(result, "stdout", "") or "").splitlines():
        line = raw_line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                return None
            return data if isinstance(data, dict) else None
    return None


def _in_a_venv(path: Path) -> bool:
    """An interpreter inside some virtual environment is never a base: it
    disappears when that environment is deleted."""
    return (path.parent / "pyvenv.cfg").exists() or (path.parent.parent / "pyvenv.cfg").exists()


def _within(path: Path, root: Path) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(root))
        return True
    except ValueError:
        return False


def discover(
    *,
    uv: Path,
    uv_env: dict[str, str],
    runner: Callable[..., Any],
    managed_dir: Path,
    host_discovery: bool,
    expected_bits: int = 64,
) -> list[Candidate]:
    """Every installed CPython uv can see, probed. Host Pythons are listed
    only when host_discovery is True (see the macOS note above)."""
    env = dict(uv_env)
    if not host_discovery:
        env["UV_PYTHON_PREFERENCE"] = "only-managed"
    # uv prints a path relative to its working directory when the path lies
    # beneath it (measured 2026-10-10) - so run it from a known directory and
    # resolve every path against that same directory.
    cwd = managed_dir.parent if managed_dir.parent.is_dir() else Path(os.getcwd())
    try:
        result = runner(
            [str(uv), "python", "list", "--only-installed", "--output-format", "json"],
            env=env,
            cwd=str(cwd),
        )
        rows = json.loads(str(getattr(result, "stdout", "") or "[]") or "[]")
    except Exception:  # noqa: BLE001 — discovery failing means "none found"
        return []
    if not isinstance(rows, list):
        return []
    seen: set[str] = set()
    out: list[Candidate] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("implementation") != "cpython":
            continue
        if row.get("variant", "default") != "default":
            continue  # free-threaded and debug builds are untested
        raw = row.get("path")
        if not raw:
            continue
        path = Path(str(raw))
        if not path.is_absolute():
            path = Path(os.path.abspath(cwd / path))
        key = os.path.normcase(os.path.realpath(path))
        if key in seen or _in_a_venv(path):
            continue
        seen.add(key)
        data = _probe(runner, path)
        if data is None or data.get("impl") != "CPython":
            continue
        version = tuple(int(x) for x in data.get("v", [0, 0, 0])[:3])
        if len(version) != 3 or version[:2] < MIN_VERSION:
            continue
        if not (data.get("ssl") and data.get("sqlite3")):
            continue
        if int(data.get("bits", 0)) != expected_bits:
            continue
        out.append(
            Candidate(
                path=path,
                version=(version[0], version[1], version[2]),
                has_tk=bool(data.get("tkinter")),
                managed=_within(path, managed_dir),
            )
        )
    return out


def _rank(c: Candidate, lost_count: int = 0) -> tuple[int, int, int, tuple[int, int, int]]:
    minor = c.version[:2]
    if minor in CI_PROVEN_MINORS:
        tier = 1 if minor in EOL_MINORS else 2
    else:
        tier = 0
    return (1 if c.has_tk else 0, -lost_count, tier, c.version)


def _vtext(v: tuple[int, int, int]) -> str:
    return ".".join(str(p) for p in v)


def _minor_of_version(version_text: str) -> tuple[int, int] | None:
    try:
        major, minor, *_ = (int(p) for p in version_text.split("."))
        return (major, minor)
    except ValueError:
        return None


def _lost_extras(
    minor: tuple[int, int] | None,
    requested_extras: tuple[str, ...],
    extra_checker: Callable[[tuple[int, int]], dict[str, tuple[bool, str]]] | None,
) -> tuple[str, ...]:
    if not requested_extras or extra_checker is None or minor is None:
        return ()
    table = extra_checker(minor)
    return tuple(name for name in requested_extras if name in table and not table[name][0])


def _supported_range_text() -> str:
    ordered = sorted(CI_PROVEN_MINORS)
    lo = f"{ordered[0][0]}.{ordered[0][1]}"
    hi = f"{ordered[-1][0]}.{ordered[-1][1]}"
    return lo if lo == hi else f"{lo}-{hi}"


def choose(
    candidates: list[Candidate],
    *,
    pinned_version: str,
    requested: str | None,
    previous: str | None,
    offline: bool,
    host_discovery: bool,
    managed_present: bool = False,
    requested_extras: tuple[str, ...] = (),
    extra_checker: Callable[[tuple[int, int]], dict[str, tuple[bool, str]]] | None = None,
) -> PythonChoice:
    """The decision. Pure: same inputs, same answer."""
    def _lost(minor: tuple[int, int] | None) -> tuple[str, ...]:
        return _lost_extras(minor, requested_extras, extra_checker)

    pinned_minor = _minor_of_version(pinned_version)
    hosts = sorted(
        (c for c in candidates if not c.managed),
        key=lambda c: _rank(c, len(_lost(c.version[:2]))),
        reverse=True,
    )
    managed = [c for c in candidates if c.managed]
    managed_here = managed_present or any(_vtext(c.version) == pinned_version for c in managed)
    managed_available = managed_here or not offline
    notes: list[str] = []
    if not host_discovery:
        notes.append(
            "Pythons already on this Mac were not checked: Apple's Command Line "
            "Tools are not installed, and checking /usr/bin/python3 would open "
            "Apple's install dialog. AutoApply uses its own Python instead."
        )

    def _tradeoff_note(chosen_label: str, chosen_minor: tuple[int, int] | None) -> str | None:
        chosen_lost = _lost(chosen_minor)
        if not chosen_lost:
            return None
        alts: list[str] = []
        seen_minors: set[tuple[int, int]] = set()
        if chosen_minor is not None:
            seen_minors.add(chosen_minor)
        for h in hosts:
            if not h.has_tk or h.version[:2] in seen_minors:
                continue
            seen_minors.add(h.version[:2])
            h_lost = _lost(h.version[:2])
            if h_lost != chosen_lost:
                lost_text = ", ".join(h_lost) if h_lost else "none"
                alts.append(f"Python {_vtext(h.version)} would lose {lost_text}")
        if managed_available and pinned_minor is not None and pinned_minor not in seen_minors:
            m_lost = _lost(pinned_minor)
            if m_lost != chosen_lost:
                lost_text = ", ".join(m_lost) if m_lost else "none"
                alts.append(f"AutoApply's Python {pinned_version} would lose {lost_text}")
        if alts:
            return (
                f"No available Python supports every requested extra: {chosen_label} loses "
                f"{', '.join(chosen_lost)}; {'; '.join(alts)}."
            )
        return (
            f"No available Python supports every requested extra: {chosen_label} cannot "
            f"install {', '.join(chosen_lost)} (AutoApply core works without it)."
        )

    def _managed(extra_notes: tuple[str, ...] = ()) -> PythonChoice:
        n = list(notes)
        n.extend(extra_notes)
        if managed_here:
            return PythonChoice("managed", None, pinned_version, True, False, tuple(n))
        if offline:
            raise PythonChoiceError(
                f"offline, and AutoApply's own Python {pinned_version} is not in the "
                "AA folder yet — run the installer once with a network connection"
            )
        return PythonChoice("managed", None, pinned_version, True, True, tuple(n))

    def _host(c: Candidate, why: str = "", extra_notes: tuple[str, ...] = ()) -> PythonChoice:
        n = list(notes)
        if why:
            n.append(why)
        n.extend(extra_notes)
        minor = c.version[:2]
        if minor in EOL_MINORS:
            n.append(
                f"Python {_vtext(c.version)} reached upstream end-of-life in October 2026 "
                "and no longer receives upstream security fixes (some Linux distributions "
                "such as Ubuntu 22.04 LTS still backport fixes). AutoApply still supports "
                "and tests 3.10; pass --python managed to use AutoApply's newer Python instead."
            )
        elif minor not in CI_PROVEN_MINORS:
            n.append(
                f"Python {_vtext(c.version)} is newer than the versions AutoApply's "
                f"tests run on ({_supported_range_text()}); it is allowed and expected "
                "to work, though some optional extras may lack prebuilt wheels. "
                "Pass --python managed if installation fails."
            )
        if not c.has_tk:
            n.append(
                "This Python has no tkinter, so the window (GUI) cannot open; "
                "the terminal mode (--cli) works fully."
            )
        return PythonChoice("host", c.path, _vtext(c.version), c.has_tk, False, tuple(n))

    # 1. what the person asked for
    if requested:
        if requested.lower() == "managed":
            t_note = _tradeoff_note(f"AutoApply's Python {pinned_version}", pinned_minor)
            return _managed((t_note,) if t_note else ())
        wanted = os.path.normcase(os.path.realpath(requested))
        for c in candidates:
            if os.path.normcase(os.path.realpath(c.path)) == wanted:
                if c.managed:
                    t_note = _tradeoff_note(f"AutoApply's Python {pinned_version}", pinned_minor)
                    return _managed((t_note,) if t_note else ())
                t_note = _tradeoff_note(f"Python {_vtext(c.version)}", c.version[:2])
                return _host(c, "Using the Python you chose.", (t_note,) if t_note else ())
        raise PythonChoiceError(
            f"the Python you chose ({requested}) is not usable: AutoApply needs "
            f"CPython {MIN_VERSION[0]}.{MIN_VERSION[1]} or newer, 64-bit, with ssl and sqlite3"
        )
    # 2. a repair keeps what the last install chose, while it still works
    if previous == "managed" and managed_available:
        t_note = _tradeoff_note(f"AutoApply's Python {pinned_version}", pinned_minor)
        return _managed((t_note,) if t_note else ())
    if previous and previous != "managed":
        prev = os.path.normcase(os.path.realpath(previous))
        for c in candidates:
            if os.path.normcase(os.path.realpath(c.path)) == prev:
                if c.managed:
                    t_note = _tradeoff_note(f"AutoApply's Python {pinned_version}", pinned_minor)
                    return _managed((t_note,) if t_note else ())
                t_note = _tradeoff_note(f"Python {_vtext(c.version)}", c.version[:2])
                return _host(c, extra_notes=(t_note,) if t_note else ())
    # 3. a host Python with tkinter (extra-aware: fewest dropped requested extras wins)
    if hosts and hosts[0].has_tk:
        best = hosts[0]
        best_lost = _lost(best.version[:2])
        managed_lost = _lost(pinned_minor)
        if best_lost and managed_available and len(managed_lost) < len(best_lost):
            why_managed = (
                f"The Python on this computer ({best.path}, {_vtext(best.version)}) "
                f"cannot install requested extra(s): {', '.join(best_lost)}; "
                f"AutoApply uses its own Python {pinned_version} instead so those extras work."
            )
            extra_n: list[str] = [why_managed]
            t_note = _tradeoff_note(f"AutoApply's Python {pinned_version}", pinned_minor)
            if t_note:
                extra_n.append(t_note)
            return _managed(tuple(extra_n))
        host_extra_notes: list[str] = []
        if not best_lost:
            skipped_newer = [
                h
                for h in hosts[1:]
                if h.has_tk and h.version > best.version and _lost(h.version[:2])
            ]
            if skipped_newer:
                newest_skipped = max(skipped_newer, key=lambda h: h.version)
                s_lost = _lost(newest_skipped.version[:2])
                host_extra_notes.append(
                    f"Using Python {_vtext(best.version)} instead of newer "
                    f"{_vtext(newest_skipped.version)} because "
                    f"{newest_skipped.version[0]}.{newest_skipped.version[1]} does not "
                    f"support requested extra(s): {', '.join(s_lost)}."
                )
        else:
            t_note = _tradeoff_note(f"Python {_vtext(best.version)}", best.version[:2])
            if t_note:
                host_extra_notes.append(t_note)
        return _host(
            best,
            f"Using the Python already on this computer ({best.path}); nothing to download.",
            tuple(host_extra_notes),
        )
    # 4./5. AA's own Python
    if managed_available:
        if hosts:
            notes.append(
                f"The Python on this computer ({hosts[0].path}) has no tkinter, so "
                "AutoApply uses its own Python, which includes it."
            )
        t_note = _tradeoff_note(f"AutoApply's Python {pinned_version}", pinned_minor)
        return _managed((t_note,) if t_note else ())
    # 6. offline: a host Python without tkinter beats nothing
    if hosts:
        t_note = _tradeoff_note(f"Python {_vtext(hosts[0].version)}", hosts[0].version[:2])
        return _host(hosts[0], extra_notes=(t_note,) if t_note else ())
    raise PythonChoiceError(
        "offline, and there is no usable Python on this computer or in the AA folder"
    )
