"""Parity pins: packages/auto_apply/pyproject.toml is the ONE source of truth
for supported Python versions, and every consumer + uv.lock must agree with it.

Consumers pinned here:
  1. packages/auto_apply/pyproject.toml  — requires-python floor & classifiers
  2. pyproject.toml (workspace root)     — [tool.black] target-version,
                                           [tool.ruff] target-version,
                                           [tool.mypy] python_version
  3. packages/auto_apply/pyproject.toml  — [tool.black] target-version
  4. .github/workflows/ci.yml            — strategy.matrix.python
  5. .github/workflows/release.yml       — python-version
  6. packages/auto_apply/install_pins.txt — PYTHON_VERSION
  7. packages/auto_apply/install.{sh,ps1} — python find ">=floor"
  8. application/services/install/python_choice.py — reads the declared list,
     never hardcodes a second copy
  9. application/services/install/engine.py extra_support() vs uv.lock wheel
     coverage across every (extra, OS/arch, supported minor) cell.

Standard library + pyyaml + packaging only; runs on the Python 3.10 floor.
"""
from __future__ import annotations

import pathlib
import re

import pytest

yaml = pytest.importorskip("yaml")
markers_mod = pytest.importorskip("packaging.markers")

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
_PKG_DIR = _REPO_ROOT / "packages" / "auto_apply"
_PKG_PYPROJECT = _PKG_DIR / "pyproject.toml"
_ROOT_PYPROJECT = _REPO_ROOT / "pyproject.toml"
_CI_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
_RELEASE_WORKFLOW = _REPO_ROOT / ".github" / "workflows" / "release.yml"
_INSTALL_PINS = _PKG_DIR / "install_pins.txt"
_INSTALL_SH = _PKG_DIR / "install.sh"
_INSTALL_PS1 = _PKG_DIR / "install.ps1"
_UV_LOCK = _REPO_ROOT / "uv.lock"
_PYTHON_CHOICE_SRC = (
    _PKG_DIR / "src" / "auto_apply" / "application" / "services" / "install" / "python_choice.py"
)

_CLASSIFIER_PY = re.compile(r'"Programming Language :: Python :: 3\.(\d+)"')
_REQUIRES_PY = re.compile(r'^requires-python\s*=\s*">=(\d+)\.(\d+)"', re.MULTILINE)
_BLACK_TARGETS = re.compile(r'^target-version\s*=\s*\[([^\]]+)\]', re.MULTILINE)
_RUFF_TARGET = re.compile(r'^target-version\s*=\s*"(py3\d+)"', re.MULTILINE)


def _declared_minors() -> tuple[tuple[int, int], ...]:
    text = _PKG_PYPROJECT.read_text(encoding="utf-8")
    minors = sorted({(3, int(m)) for m in _CLASSIFIER_PY.findall(text)})
    assert minors, "no Python 3.x classifiers found in packages/auto_apply/pyproject.toml"
    return tuple(minors)


def _declared_floor() -> tuple[int, int]:
    text = _PKG_PYPROJECT.read_text(encoding="utf-8")
    m = _REQUIRES_PY.search(text)
    assert m is not None, "requires-python >=X.Y not found in packages/auto_apply/pyproject.toml"
    return (int(m.group(1)), int(m.group(2)))


def _section_text(path: pathlib.Path, header: str) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    start = None
    for i, line in enumerate(lines):
        if line.strip() == header:
            start = i + 1
            break
    assert start is not None, f"{header} not found in {path}"
    end = len(lines)
    for j in range(start, len(lines)):
        if lines[j].strip().startswith("["):
            end = j
            break
    return "\n".join(lines[start:end])


def _py_tags(minors: tuple[tuple[int, int], ...]) -> list[str]:
    return [f"py{maj}{mn}" for maj, mn in minors]


def test_requires_python_floor_matches_lowest_classifier() -> None:
    """GUARD: requires-python floor and lowest classifier must name the same minor."""
    minors = _declared_minors()
    floor = _declared_floor()
    assert floor == minors[0], (
        f"requires-python floor is {floor[0]}.{floor[1]} but lowest classifier is "
        f"{minors[0][0]}.{minors[0][1]}"
    )


def test_classifiers_cover_contiguous_range_from_floor_to_ceiling() -> None:
    """TEETH: supported minors must form a contiguous range from 3.10 through 3.15."""
    minors = _declared_minors()
    expected = tuple((3, m) for m in range(minors[0][1], minors[-1][1] + 1))
    assert minors == expected, f"gap in Python classifiers: {minors} != {expected}"
    assert minors[-1] >= (3, 15), (
        f"classifiers stop at {minors[-1][0]}.{minors[-1][1]}; expected at least 3.15"
    )


def test_ci_matrix_matches_declared_supported_minors() -> None:
    """TEETH: ci.yml must test every declared supported Python minor (no silent gaps)."""
    data = yaml.safe_load(_CI_WORKFLOW.read_text(encoding="utf-8"))
    gates = data["jobs"]["gates"]
    ci_pythons = [str(v) for v in gates["strategy"]["matrix"]["python"]]
    expected = [f"{maj}.{mn}" for maj, mn in _declared_minors()]
    assert ci_pythons == expected, (
        f"ci.yml matrix python={ci_pythons} disagrees with packages/auto_apply/pyproject.toml "
        f"classifiers={expected}"
    )


def test_black_targets_in_both_pyprojects_match_declared_minors() -> None:
    """TEETH: [tool.black] target-version in both pyproject.toml files must match."""
    expected = _py_tags(_declared_minors())
    for label, path in (("root pyproject.toml", _ROOT_PYPROJECT), ("package pyproject.toml", _PKG_PYPROJECT)):
        sec = _section_text(path, "[tool.black]")
        m = _BLACK_TARGETS.search(sec)
        assert m is not None, f"target-version missing in {label} [tool.black]"
        found = re.findall(r'"(py\d+)"', m.group(1))
        assert found == expected, f"{label} [tool.black] target-version={found} != {expected}"


def test_ruff_target_version_in_root_pyproject_matches_floor() -> None:
    """TEETH: root pyproject.toml has no [project] table, so [tool.ruff] must declare
    target-version explicitly to hold the Python floor when ruff runs from the root."""
    floor = _declared_floor()
    expected = f"py{floor[0]}{floor[1]}"
    sec = _section_text(_ROOT_PYPROJECT, "[tool.ruff]")
    m = _RUFF_TARGET.search(sec)
    assert m is not None, (
        "root pyproject.toml [tool.ruff] sets no target-version — ruff run from the "
        "workspace root silently permits newer-Python syntax"
    )
    assert m.group(1) == expected, f"root [tool.ruff] target-version={m.group(1)!r} != {expected!r}"


def test_python_choice_reads_declared_supported_minors_with_no_hardcoded_copy() -> None:
    """TEETH: python_choice.py must derive its supported minors from pyproject.toml,
    never carry a second hardcoded CI_PROVEN_MINORS tuple."""
    from auto_apply.application.services.install.python_choice import (
        CI_PROVEN_MINORS,
        MIN_VERSION,
        supported_python_minors,
    )

    declared = _declared_minors()
    assert supported_python_minors() == declared
    assert tuple(sorted(CI_PROVEN_MINORS)) == declared
    assert MIN_VERSION == _declared_floor()
    src = _PYTHON_CHOICE_SRC.read_text(encoding="utf-8")
    assert not re.search(r"CI_PROVEN_MINORS[^=\n]*=\s*\(\s*\(3,\s*12\)", src), (
        "python_choice.py still hardcodes CI_PROVEN_MINORS instead of reading pyproject.toml"
    )


def test_install_pins_and_release_workflow_use_supported_non_eol_minor() -> None:
    """GUARD: install_pins.txt PYTHON_VERSION and release.yml python-version must
    stay on supported, non-EOL Python minors."""
    from auto_apply.application.services.install.bootstrap_pins import load_pins
    from auto_apply.application.services.install.python_choice import EOL_MINORS

    non_eol = set(_declared_minors()) - set(EOL_MINORS)
    pins = load_pins(_INSTALL_PINS)
    pin_parts = tuple(int(p) for p in pins["PYTHON_VERSION"].split(".")[:2])
    assert pin_parts in non_eol, (
        f"install_pins.txt PYTHON_VERSION={pins['PYTHON_VERSION']!r} is not in "
        f"supported non-EOL minors {sorted(non_eol)}"
    )

    rel = yaml.safe_load(_RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    for job_name in ("replay", "build"):
        steps = rel["jobs"][job_name]["steps"]
        versions = [
            str(s["with"]["python-version"])
            for s in steps
            if isinstance(s.get("with"), dict) and "python-version" in s["with"]
        ]
        assert versions, f"release.yml job {job_name!r} specifies no python-version"
        for ver in versions:
            pair = tuple(int(p) for p in ver.split(".")[:2])
            assert pair in non_eol, (
                f"release.yml job {job_name!r} uses Python {ver!r}, not in {sorted(non_eol)}"
            )


def test_bootstrap_scripts_floor_matches_requires_python() -> None:
    """GUARD: install.sh and install.ps1 python find floor matches requires-python."""
    floor = _declared_floor()
    needle = f">={floor[0]}.{floor[1]}"
    for script in (_INSTALL_SH, _INSTALL_PS1):
        text = script.read_text(encoding="ascii")
        assert needle in text, f"{script.name} does not check python find {needle!r}"


# ── uv.lock vs extra_support parity pin ─────────────────────────────────────

# Pure-Python sdists that need no C/Rust compiler to install.
_PURE_PYTHON_SDISTS = frozenset({"srt", "undetected-chromedriver"})


def _parse_uv_lock() -> dict[str, list[dict]]:
    text = _UV_LOCK.read_text(encoding="utf-8")
    blocks = re.split(r"(?m)^\[\[package\]\]\s*$", text)[1:]
    by_name: dict[str, list[dict]] = {}

    def _parse_deps(sec: str) -> list[tuple[str, str | None, str | None, str | None]]:
        out: list[tuple[str, str | None, str | None, str | None]] = []
        for line in sec.splitlines():
            s = line.strip()
            if not s.startswith("{"):
                continue
            dn = re.search(r'name\s*=\s*"([^"]+)"', s)
            dv = re.search(r'version\s*=\s*"([^"]+)"', s)
            dm = re.search(r'marker\s*=\s*"([^"]+)"', s)
            de = re.search(r'extra\s*=\s*"([^"]+)"', s)
            if dn:
                out.append((
                    dn.group(1),
                    dv.group(1) if dv else None,
                    dm.group(1) if dm else None,
                    de.group(1) if de else None,
                ))
        return out

    for b in blocks:
        mn = re.search(r'^name = "([^"]+)"', b, re.M)
        mv = re.search(r'^version = "([^"]+)"', b, re.M)
        if not mn or not mv:
            continue
        md = re.search(r"^dependencies = \[(.*?)\n\]", b, re.M | re.S)
        deps = _parse_deps(md.group(1)) if md else []
        opt: dict[str, list[tuple[str, str | None, str | None, str | None]]] = {}
        mo = re.search(r"^\[package\.optional-dependencies\]\s*\n(.*?)(?=\n\[|\Z)", b, re.M | re.S)
        if mo:
            for om in re.finditer(r"^([A-Za-z0-9_-]+)\s*=\s*\[(.*?)\n\]", mo.group(1), re.M | re.S):
                opt[om.group(1)] = _parse_deps(om.group(2))
        wheels = re.findall(r'url = "[^"]+/([^"]+\.whl)"', b)
        by_name.setdefault(mn.group(1), []).append({
            "name": mn.group(1),
            "version": mv.group(1),
            "deps": deps,
            "opt": opt,
            "wheels": wheels,
        })
    return by_name


def _wheel_matches(whl: str, minor: int, plat: str, macos_ver: tuple[int, int] | None) -> bool:
    parts = whl[:-4].split("-")
    pytag, abitag, plattag = parts[-3], parts[-2], parts[-1]
    cp = f"cp3{minor}"
    py_ok = False
    for tag in pytag.split("."):
        if tag in ("py3", "cp3", cp, f"py3{minor}"):
            py_ok = True
        elif tag.startswith("cp3") and abitag == "abi3":
            try:
                if int(tag[3:]) <= minor:
                    py_ok = True
            except ValueError:
                pass
    if not py_ok:
        return False
    if plattag == "any":
        return True
    if plat == "win_amd64":
        return "win_amd64" in plattag
    if plat == "linux_x86_64":
        return ("manylinux" in plattag or "linux_x86_64" in plattag) and "x86_64" in plattag
    if plat in ("macos_arm64", "macos_x86_64"):
        arch_ok = (
            ("arm64" in plattag or "universal2" in plattag)
            if plat == "macos_arm64"
            else ("x86_64" in plattag or "universal2" in plattag)
        )
        if not ("macosx" in plattag and arch_ok):
            return False
        if macos_ver is not None:
            m = re.search(r"macosx_(\d+)_(\d+)_", plattag)
            if m and (int(m.group(1)), int(m.group(2))) > macos_ver:
                return False
        return True
    return False


def _closure_missing_compiled_wheels(
    by_name: dict[str, list[dict]],
    start_deps: list[tuple[str, str | None, str | None, str | None]],
    minor: int,
    plat: str,
    macos_ver: tuple[int, int] | None,
) -> list[str]:
    env_map = {
        "win_amd64": {"sys_platform": "win32", "os_name": "nt", "platform_system": "Windows", "platform_machine": "AMD64"},
        "linux_x86_64": {"sys_platform": "linux", "os_name": "posix", "platform_system": "Linux", "platform_machine": "x86_64"},
        "macos_arm64": {"sys_platform": "darwin", "os_name": "posix", "platform_system": "Darwin", "platform_machine": "arm64"},
        "macos_x86_64": {"sys_platform": "darwin", "os_name": "posix", "platform_system": "Darwin", "platform_machine": "x86_64"},
    }
    env = dict(
        env_map[plat],
        python_full_version=f"3.{minor}.0",
        python_version=f"3.{minor}",
        implementation_name="cpython",
        platform_python_implementation="CPython",
    )
    visited: dict[tuple[str, str], dict] = {}
    queue = list(start_deps)
    while queue:
        dn, dv, dm, de = queue.pop(0)
        if dm and not markers_mod.Marker(dm).evaluate(env):
            continue
        if dn == "auto-apply":
            continue
        cands = by_name.get(dn, [])
        chosen = next((c for c in cands if dv and c["version"] == dv), None)
        if chosen is None and cands:
            chosen = cands[0]
        if chosen is None:
            continue
        key = (chosen["name"], chosen["version"])
        if key not in visited:
            visited[key] = chosen
            queue.extend(chosen["deps"])
        if de and de in chosen["opt"]:
            queue.extend(chosen["opt"][de])
    missing = []
    for (pn, pv), pinfo in sorted(visited.items()):
        if pn in _PURE_PYTHON_SDISTS:
            continue
        if not any(_wheel_matches(w, minor, plat, macos_ver) for w in pinfo["wheels"]):
            missing.append(f"{pn}=={pv}")
    return missing


def test_extra_support_matches_uv_lock_wheel_coverage() -> None:
    """TEETH: uv.lock wheel coverage for core (must be 100% across all supported
    minors) and every optional extra must agree with extra_support() on every
    (OS/arch, supported Python minor) cell."""
    from auto_apply.application.services.install.engine import EXTRA_ORDER, extra_support

    by_name = _parse_uv_lock()
    root_pkg = by_name["auto-apply"][0]
    minors = _declared_minors()

    targets = (
        ("win_amd64", "win32", "AMD64", None),
        ("linux_x86_64", "linux", "x86_64", None),
        ("macos_arm64", "darwin", "arm64", (14, 0)),
        ("macos_arm64", "darwin", "arm64", (13, 5)),
        ("macos_x86_64", "darwin", "x86_64", (14, 0)),
    )

    # 1. Core must have prebuilt wheels on every (platform, supported minor).
    core_gaps: list[str] = []
    for plat, _, _, macos_ver in targets:
        for maj, mn in minors:
            missing = _closure_missing_compiled_wheels(by_name, root_pkg["deps"], mn, plat, macos_ver)
            if missing:
                core_gaps.append(f"core {plat} macos={macos_ver} 3.{mn}: {missing}")
    assert not core_gaps, "Core dependencies lack prebuilt wheels in uv.lock:\n  " + "\n  ".join(core_gaps)

    # 2. Every extra x platform x supported minor must agree with extra_support().
    disagreements: list[str] = []
    for plat, system, machine, macos_ver in targets:
        for maj, mn in minors:
            table = extra_support(system, machine, macos_ver, python_version=(maj, mn))
            for extra in EXTRA_ORDER:
                missing = _closure_missing_compiled_wheels(
                    by_name, root_pkg["opt"][extra], mn, plat, macos_ver
                )
                lock_ok = not missing
                # Runtime-known break: undetected-chromedriver 3.5.5 imports distutils (removed 3.12).
                runtime_ok = not (extra == "stealth" and (maj, mn) >= (3, 12))
                expected_ok = lock_ok and runtime_ok
                actual_ok, reason = table[extra]
                if actual_ok != expected_ok:
                    disagreements.append(
                        f"{extra} on {plat} (macos={macos_ver}) Python {maj}.{mn}: "
                        f"extra_support={actual_ok} ({reason!r}) vs lock/runtime={expected_ok} (missing={missing})"
                    )
                if not actual_ok and not reason.strip():
                    disagreements.append(
                        f"{extra} on {plat} Python {maj}.{mn}: refused with empty reason"
                    )
    assert not disagreements, (
        "extra_support() disagrees with uv.lock wheel coverage:\n  "
        + "\n  ".join(disagreements)
    )
