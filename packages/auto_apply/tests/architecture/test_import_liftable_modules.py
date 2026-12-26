"""Architecture pin: import-level liftability of stdlib-only units.

What this pin proves (and what it does not):
- Proves import-level liftability: every module or package listed in
  ``IMPORT_LIFTABLE_MODULES`` imports only Python's standard library and
  modules within its own unit, never reads AutoApply configuration or
  ``os.environ``, and defines no mutable module-level global state.
- Does NOT prove full standalone packaging, runtime completeness outside
  AutoApply, or domain-free semantics; those require their own behavioural
  and packaging tests when a unit is extracted into a standalone distribution.
"""

from __future__ import annotations

import ast
import pathlib
import sys
from typing import NamedTuple

_PKG_ROOT = pathlib.Path(__file__).resolve().parents[2]
_SRC_ROOT = _PKG_ROOT / "src"
_TESTS_ROOT = _PKG_ROOT / "tests"

# Canonical inventory of verified stdlib-only import-liftable units.
IMPORT_LIFTABLE_MODULES: tuple[str, ...] = (
    "pagecomp",
    "auto_apply.domain.language",
    "auto_apply.domain.options",
    "auto_apply.domain.retry",
    "auto_apply.domain.models.math_dom",
    "auto_apply.domain.services.convex_hull",
    "auto_apply.domain.services.entropy",
    "auto_apply.domain.services.person_time",
    "auto_apply.domain.services.salary_extraction",
    "auto_apply.domain.services.site_restriction",
    "auto_apply.domain.services.route_arrival",
    "auto_apply.domain.services.navigation_landing",
)

_STDLIB_TOP_LEVEL: frozenset[str] = frozenset(sys.stdlib_module_names) | {"__future__"}

_ALLOWED_LOWERCASE_MODULE_NAMES: frozenset[str] = frozenset({
    "__all__",
    "__version__",
    "logger",
})

_MUTABLE_CALL_NAMES: frozenset[str] = frozenset({
    "dict",
    "list",
    "set",
    "bytearray",
    "defaultdict",
    " deque",
    "deque",
    "Counter",
    "OrderedDict",
})


class LiftabilityViolation(NamedTuple):
    unit: str
    file: str
    line: int
    reason: str


def _resolve_unit_files(unit: str, src_root: pathlib.Path = _SRC_ROOT) -> list[pathlib.Path]:
    rel = pathlib.Path(*unit.split("."))
    pkg_dir = src_root / rel
    mod_file = src_root / f"{rel.as_posix()}.py"
    if pkg_dir.is_dir():
        return sorted(p for p in pkg_dir.rglob("*.py") if "__pycache__" not in p.parts)
    if mod_file.is_file():
        return [mod_file]
    return []


def _module_name_for_path(path: pathlib.Path, src_root: pathlib.Path = _SRC_ROOT) -> str:
    rel = path.relative_to(src_root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _is_within_unit(imported: str, unit: str) -> bool:
    return imported == unit or imported.startswith(f"{unit}.")


def _is_stdlib_import(imported: str) -> bool:
    top = imported.split(".", 1)[0]
    return top in _STDLIB_TOP_LEVEL


def _resolve_relative_import(current_module: str, is_package_init: bool, level: int, module: str | None) -> str:
    parts = current_module.split(".")
    base_parts = parts if is_package_init else parts[:-1]
    ascend = max(0, level - 1)
    if ascend > len(base_parts):
        return module or ""
    prefix = base_parts[: len(base_parts) - ascend]
    if module:
        prefix.extend(module.split("."))
    return ".".join(prefix)


def _is_obviously_mutable_expr(expr: ast.expr | None) -> bool:
    if expr is None:
        return False
    if isinstance(expr, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
        return True
    if isinstance(expr, ast.Call):
        fn = expr.func
        if isinstance(fn, ast.Name) and fn.id in _MUTABLE_CALL_NAMES:
            return True
        if isinstance(fn, ast.Attribute) and fn.attr in _MUTABLE_CALL_NAMES:
            return True
    return False


def _is_upper_constant_name(name: str) -> bool:
    stripped = name.lstrip("_")
    return bool(stripped) and stripped == stripped.upper() and any(ch.isalpha() for ch in stripped)


def _is_type_alias_annotation(annotation: ast.expr | None) -> bool:
    if annotation is None:
        return False
    if isinstance(annotation, ast.Name) and annotation.id == "TypeAlias":
        return True
    if isinstance(annotation, ast.Attribute) and annotation.attr == "TypeAlias":
        return True
    return False


_MUTATING_METHODS: frozenset[str] = frozenset({
    "append",
    "clear",
    "discard",
    "extend",
    "insert",
    "pop",
    "popitem",
    "remove",
    "setdefault",
    "update",
    "add",
})


def _docstring_constant_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                ids.add(id(node.body[0].value))
    return ids


def _mutated_names_in_functions(tree: ast.Module) -> set[str]:
    mutated: set[str] = set()
    for stmt in tree.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for node in ast.walk(stmt):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
                if isinstance(node.value, ast.Name):
                    mutated.add(node.value.id)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr in _MUTATING_METHODS
                    and isinstance(node.func.value, ast.Name)
                ):
                    mutated.add(node.func.value.id)
    return mutated


def scan_source_for_import_liftability(
    source: str,
    *,
    unit: str,
    current_module: str,
    is_package_init: bool,
    file_label: str,
) -> list[LiftabilityViolation]:
    """Scan one Python module's AST for import-level liftability violations."""
    violations: list[LiftabilityViolation] = []
    tree = ast.parse(source, filename=file_label)
    doc_ids = _docstring_constant_ids(tree)
    mutated_in_funcs = _mutated_names_in_functions(tree)

    if not is_package_init and ast.get_docstring(tree) is None:
        violations.append(
            LiftabilityViolation(
                unit=unit,
                file=file_label,
                line=1,
                reason="missing module docstring on non-__init__ liftable module",
            )
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if not (_is_stdlib_import(name) or _is_within_unit(name, unit)):
                    violations.append(
                        LiftabilityViolation(
                            unit=unit,
                            file=file_label,
                            line=node.lineno,
                            reason=f"forbidden external import '{name}'",
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                target = _resolve_relative_import(
                    current_module, is_package_init, node.level, node.module
                )
            else:
                target = node.module or ""
            if not (_is_stdlib_import(target) or _is_within_unit(target, unit)):
                violations.append(
                    LiftabilityViolation(
                        unit=unit,
                        file=file_label,
                        line=node.lineno,
                        reason=f"forbidden external from-import '{target}'",
                    )
                )
        elif isinstance(node, ast.Global):
            violations.append(
                LiftabilityViolation(
                    unit=unit,
                    file=file_label,
                    line=node.lineno,
                    reason=f"global statement forbidden in liftable module ({node.names})",
                )
            )
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "os" and node.attr in {"environ", "getenv"}:
                violations.append(
                    LiftabilityViolation(
                        unit=unit,
                        file=file_label,
                        line=node.lineno,
                        reason=f"direct os.{node.attr} read forbidden in liftable module",
                    )
                )
            elif isinstance(node.value, ast.Name) and node.value.id == "sys" and node.attr == "modules":
                violations.append(
                    LiftabilityViolation(
                        unit=unit,
                        file=file_label,
                        line=node.lineno,
                        reason="sys.modules touch forbidden in liftable module",
                    )
                )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in doc_ids:
                continue
            if "runtime_defaults.yaml" in node.value or "auto_apply.domain.config" in node.value:
                violations.append(
                    LiftabilityViolation(
                        unit=unit,
                        file=file_label,
                        line=node.lineno,
                        reason=f"configuration coupling literal {node.value!r} forbidden",
                    )
                )

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name):
                    name = tgt.id
                    if name in _ALLOWED_LOWERCASE_MODULE_NAMES:
                        continue
                    is_const = _is_upper_constant_name(name)
                    if _is_obviously_mutable_expr(stmt.value) and (
                        not is_const or name in mutated_in_funcs
                    ):
                        violations.append(
                            LiftabilityViolation(
                                unit=unit,
                                file=file_label,
                                line=stmt.lineno,
                                reason=f"mutable module-level global state '{name}' forbidden",
                            )
                        )
                    elif not is_const and not name[:1].isupper():
                        violations.append(
                            LiftabilityViolation(
                                unit=unit,
                                file=file_label,
                                line=stmt.lineno,
                                reason=f"lowercase module-level state binding '{name}' forbidden",
                            )
                        )
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            name = stmt.target.id
            if name in _ALLOWED_LOWERCASE_MODULE_NAMES or _is_type_alias_annotation(stmt.annotation):
                continue
            is_const = _is_upper_constant_name(name)
            if _is_obviously_mutable_expr(stmt.value) and (
                not is_const or name in mutated_in_funcs
            ):
                violations.append(
                    LiftabilityViolation(
                        unit=unit,
                        file=file_label,
                        line=stmt.lineno,
                        reason=f"mutable module-level global state '{name}' forbidden",
                    )
                )
            elif not is_const and not name[:1].isupper():
                violations.append(
                    LiftabilityViolation(
                        unit=unit,
                        file=file_label,
                        line=stmt.lineno,
                        reason=f"lowercase module-level annotated binding '{name}' forbidden",
                    )
                )

    return violations


def test_import_liftable_modules_depend_only_on_stdlib_and_self_without_config_or_global_state() -> None:
    """RATCHET / TEETH: every declared import-liftable unit exists, has test
    references, imports only stdlib and itself, reads no AA config/env, and
    defines no mutable module-level global state.
    """
    missing_units: list[str] = []
    violations: list[LiftabilityViolation] = []

    all_test_sources = "\n".join(
        p.read_text(encoding="utf-8", errors="replace")
        for p in sorted(_TESTS_ROOT.rglob("*.py"))
        if p.resolve() != pathlib.Path(__file__).resolve()
    )
    untested_units: list[str] = []

    for unit in IMPORT_LIFTABLE_MODULES:
        files = _resolve_unit_files(unit)
        if not files:
            missing_units.append(unit)
            continue
        leaf = unit.rsplit(".", 1)[-1]
        if unit not in all_test_sources and leaf not in all_test_sources:
            untested_units.append(unit)
        for path in files:
            mod_name = _module_name_for_path(path)
            is_init = path.name == "__init__.py"
            rel_label = path.relative_to(_SRC_ROOT).as_posix()
            violations.extend(
                scan_source_for_import_liftability(
                    path.read_text(encoding="utf-8"),
                    unit=unit,
                    current_module=mod_name,
                    is_package_init=is_init,
                    file_label=rel_label,
                )
            )

    assert not missing_units, f"Declared import-liftable units do not exist on disk: {missing_units}"
    assert not untested_units, f"Declared import-liftable units have no test coverage: {untested_units}"
    assert not violations, (
        "Import-liftable module purity violations detected:\n  "
        + "\n  ".join(f"{v.file}:{v.line} [{v.unit}] {v.reason}" for v in violations)
    )


def test_import_liftable_scanner_catches_external_import_config_and_mutable_global_violations() -> None:
    """GUARD: prove the AST liftability scanner rejects third-party imports,
    sibling AA imports outside the unit, os.environ reads, and mutable globals.
    """
    bad_source = '''"""Synthetic impure module."""
import os
import pydantic
from auto_apply.domain import config

cache_state = {}

def read_flag() -> str:
    global cache_state
    return os.environ.get("AA_DATA_DIR", "")
'''
    found = scan_source_for_import_liftability(
        bad_source,
        unit="auto_apply.domain.options",
        current_module="auto_apply.domain.options.bad",
        is_package_init=False,
        file_label="auto_apply/domain/options/bad.py",
    )
    reasons = "\n".join(v.reason for v in found)
    assert "pydantic" in reasons
    assert "auto_apply.domain" in reasons
    assert "os.environ" in reasons
    assert "cache_state" in reasons
    assert "global statement" in reasons
