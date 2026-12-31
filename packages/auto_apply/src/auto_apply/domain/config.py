"""Lazy, side-effect-free runtime path resolution for AutoApply.

Importing this module performs zero directory creation, zero environment-variable
reads, and zero environment-variable mutations. During application startup,
``main.py`` calls :func:`begin_startup_bootstrap` before loading mandatory OS
policy and :func:`configure_runtime_paths` immediately after policy and trust
tier are decided, so ``allow_environment_overrides`` governs path resolution and
any premature dynamic path read raises :class:`RuntimePathsNotConfiguredError`.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from auto_apply.domain.options.models import PolicyLockConflictError

IS_FROZEN: bool = bool(getattr(sys, "frozen", False))
"""True when running as a PyInstaller-compiled executable."""

CREATION_MARKER_NAME: str = ".aa_created_root"


def get_app_root() -> Path:
    """Return the directory that owns the running AutoApply code."""
    if IS_FROZEN:
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


APP_ROOT: Path = get_app_root()


class RuntimePathsNotConfiguredError(RuntimeError):
    """Raised when a dynamic path is read during startup before policy bootstrap."""


def _default_environ() -> Mapping[str, str]:
    return os.environ


def _resolve_portable_root() -> Path | None:
    """Walk up at most 6 levels from APP_ROOT looking for a PORTABLE marker."""
    search = APP_ROOT
    for _ in range(6):
        try:
            os.lstat(search / "PORTABLE")
            return search
        except OSError:
            pass
        parent = search.parent
        if parent == search:
            break
        search = parent
    return None


def _paths_refer_to_same_location(left: Path, right: Path) -> bool:
    """Return True when *left* and *right* resolve to the same filesystem path."""
    try:
        left_res = str(left.resolve())
    except OSError:
        left_res = os.path.abspath(str(left))
    try:
        right_res = str(right.resolve())
    except OSError:
        right_res = os.path.abspath(str(right))
    if os.name == "nt":
        return os.path.normcase(left_res) == os.path.normcase(right_res)
    return left_res == right_res


def _parse_install_manifest(candidate_root: Path) -> tuple[Path, Path, str | None] | None:
    manifest_file = candidate_root / "install.json"
    try:
        if not manifest_file.is_file():
            return None
        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        return None
    inst = raw.get("install_root")
    data = raw.get("data_root")
    proj = raw.get("project_dir")
    inst_path = Path(inst) if isinstance(inst, str) and inst.strip() else candidate_root
    data_path = Path(data) if isinstance(data, str) and data.strip() else inst_path / "data"
    proj_str = proj if isinstance(proj, str) and proj.strip() else None
    return inst_path, data_path, proj_str


def discover_trusted_managed_install(
    trusted_roots: Sequence[Path] | None = None,
    *,
    default_user_install_root: Path | None = None,
) -> tuple[Path, Path] | None:
    """Locate a managed install's (install_root, data_root) from trusted install.json."""
    if trusted_roots is not None:
        for root in trusted_roots:
            parsed = _parse_install_manifest(root)
            if parsed is not None:
                return parsed[0], parsed[1]
        return None

    seen: set[Path] = set()
    candidates: list[Path] = []
    for anchor in (Path(sys.executable), APP_ROOT):
        try:
            cur = anchor.resolve()
        except OSError:
            cur = anchor
        if cur.is_file():
            cur = cur.parent
        for _ in range(7):
            if cur not in seen:
                seen.add(cur)
                candidates.append(cur)
            if cur.parent == cur:
                break
            cur = cur.parent

    for cand in candidates:
        parsed = _parse_install_manifest(cand)
        if parsed is not None:
            return parsed[0], parsed[1]

    if default_user_install_root is not None and not IS_FROZEN:
        parsed_home = _parse_install_manifest(default_user_install_root)
        if parsed_home is not None:
            inst_root, data_root, proj_str = parsed_home
            try:
                repo_checkout_root = APP_ROOT.parents[3].resolve()
            except Exception:
                repo_checkout_root = None
            if (default_user_install_root / "app").is_dir():
                return inst_root, data_root
            if (
                proj_str is not None
                and repo_checkout_root is not None
                and Path(proj_str).resolve() == repo_checkout_root
            ):
                return inst_root, data_root

    return None


@dataclass(frozen=True)
class RuntimePaths:
    """Immutable snapshot of all resolved AutoApply runtime data and cache paths."""

    user_data_dir: Path
    managed_root: Path | None
    run_mode: str
    install_root: Path
    profiles_dir: Path
    log_dir: Path
    db_path: Path
    checkpoints_dir: Path
    screenshots_dir: Path
    reports_dir: Path
    research_dir: Path
    research_db_path: Path
    provenance_key_path: Path
    research_salt_path: Path
    page_copies_dir: Path
    browser_profile_dir: Path
    temp_dir: Path
    gecko_profile_root_dir: Path
    selenium_cache_dir: Path
    gpt4all_models_dir: Path
    footprint_ledger_path: Path
    instances_dir: Path
    journals_dir: Path
    research_hold_path: Path

    @classmethod
    def resolve(
        cls,
        *,
        environ: Mapping[str, str] | None = None,
        allow_environment_overrides: bool = True,
        is_portable_flag: bool = False,
        trusted_install_manifest_roots: Sequence[Path] | None = None,
        default_user_install_root: Path | None = None,
        fail_on_unverifiable_managed_root: bool = False,
        policy_source: str = "mandatory_policy",
    ) -> RuntimePaths:
        env = environ if environ is not None else _default_environ()
        portable_marker_root = _resolve_portable_root()
        trusted_managed = discover_trusted_managed_install(
            trusted_install_manifest_roots,
            default_user_install_root=(
                default_user_install_root if not allow_environment_overrides else None
            ),
        )

        managed_root: Path | None = None
        run_mode: str

        if allow_environment_overrides and is_portable_flag:
            user_data_dir = Path.cwd() / "data"
            run_mode = "portable-source"
        elif allow_environment_overrides and env.get("AA_DATA_DIR"):
            user_data_dir = Path(env["AA_DATA_DIR"])
            raw_mr = env.get("AA_MANAGED_ROOT")
            if raw_mr:
                managed_root = Path(raw_mr)
                run_mode = "managed"
            else:
                run_mode = "env-override"
        elif IS_FROZEN:
            user_data_dir = APP_ROOT / "data"
            run_mode = "portable-frozen"
        elif portable_marker_root is not None:
            user_data_dir = portable_marker_root / "data"
            run_mode = "portable-source"
        elif allow_environment_overrides and env.get("AA_MANAGED_ROOT"):
            managed_root = Path(env["AA_MANAGED_ROOT"])
            user_data_dir = managed_root / "data"
            run_mode = "managed"
        elif trusted_managed is not None:
            managed_root, user_data_dir = trusted_managed
            run_mode = "managed"
        else:
            user_data_dir = APP_ROOT.parent.parent / "dev_data"
            run_mode = "development"

        if not allow_environment_overrides and fail_on_unverifiable_managed_root:
            untrusted_data_raw = env.get("AA_DATA_DIR", "").strip()
            if untrusted_data_raw:
                requested_data = Path(untrusted_data_raw)
                if not _paths_refer_to_same_location(requested_data, user_data_dir):
                    portable_hint = requested_data.parent / "PORTABLE"
                    raise PolicyLockConflictError(
                        flag="AA_DATA_DIR",
                        policy_key="allow_environment_overrides",
                        locked_value=False,
                        policy_source=policy_source,
                        detail=(
                            "Refusing run: active policy lock allow_environment_overrides=False "
                            f"({policy_source}) ignores AA_DATA_DIR='{untrusted_data_raw}', and "
                            f"AutoApply would otherwise open a different data folder "
                            f"('{user_data_dir}'). Refusing so profiles, daily limits, and "
                            "application history cannot appear empty. If running from a USB "
                            f"flash drive or portable folder, create an empty marker file at "
                            f"'{portable_hint}' (or run the packaged portable executable); "
                            f"otherwise unset AA_DATA_DIR to use '{user_data_dir}'."
                        ),
                    )
            untrusted_mr = env.get("AA_MANAGED_ROOT", "").strip()
            if untrusted_mr:
                requested_mr = Path(untrusted_mr)
                mr_matches = (
                    managed_root is not None
                    and _paths_refer_to_same_location(requested_mr, managed_root)
                ) or _paths_refer_to_same_location(requested_mr / "data", user_data_dir)
                if not mr_matches:
                    raise PolicyLockConflictError(
                        flag="AA_MANAGED_ROOT",
                        policy_key="allow_environment_overrides",
                        locked_value=False,
                        policy_source=policy_source,
                        detail=(
                            "Refusing run: active policy lock allow_environment_overrides=False "
                            f"({policy_source}) ignores AA_MANAGED_ROOT='{untrusted_mr}', and "
                            "that managed install cannot be verified from the running "
                            "executable's directory (AutoApply would otherwise open "
                            f"'{user_data_dir}'). Run from an installation whose Python runtime "
                            "resides inside the managed root, deploy a system install, or "
                            "unset AA_MANAGED_ROOT."
                        ),
                    )

        if IS_FROZEN:
            install_root = APP_ROOT
        elif managed_root is not None:
            install_root = managed_root
        else:
            install_root = Path(__file__).resolve().parents[3]

        browser_override = (
            env.get("AA_BROWSER_PROFILE_DIR") if allow_environment_overrides else None
        )
        temp_override = env.get("AA_TEMP_DIR") if allow_environment_overrides else None
        gecko_override = (
            env.get("AA_GECKO_PROFILE_ROOT") if allow_environment_overrides else None
        )
        gpt4all_override = (
            env.get("GPT4ALL_MODELS_DIR") if allow_environment_overrides else None
        )

        research_dir = user_data_dir / "research"
        return cls(
            user_data_dir=user_data_dir,
            managed_root=managed_root,
            run_mode=run_mode,
            install_root=install_root,
            profiles_dir=user_data_dir / "profiles",
            log_dir=user_data_dir / "logs",
            db_path=user_data_dir / "aa_data.db",
            checkpoints_dir=user_data_dir / "checkpoints",
            screenshots_dir=user_data_dir / "screenshots",
            reports_dir=user_data_dir / "reports",
            research_dir=research_dir,
            research_db_path=research_dir / "research_signals.db",
            provenance_key_path=user_data_dir / "provenance_key.pem",
            research_salt_path=user_data_dir / "research_salt.txt",
            page_copies_dir=research_dir / "page_copies",
            browser_profile_dir=(
                Path(browser_override)
                if browser_override
                else user_data_dir / "cache" / "chromium_profile"
            ),
            temp_dir=Path(temp_override) if temp_override else user_data_dir / "tmp",
            gecko_profile_root_dir=(
                Path(gecko_override)
                if gecko_override
                else user_data_dir / "cache" / "gecko_profile_root"
            ),
            selenium_cache_dir=user_data_dir / "cache" / "selenium",
            gpt4all_models_dir=(
                Path(gpt4all_override)
                if gpt4all_override
                else user_data_dir / "cache" / "gpt4all"
            ),
            footprint_ledger_path=user_data_dir / "footprint_ledger.jsonl",
            instances_dir=user_data_dir / "instances",
            journals_dir=user_data_dir / "journals",
            research_hold_path=user_data_dir / "research_retention.json",
        )


_DYNAMIC_ATTR_MAP: dict[str, str] = {
    "USER_DATA_DIR": "user_data_dir",
    "PROFILES_DIR": "profiles_dir",
    "LOG_DIR": "log_dir",
    "DB_PATH": "db_path",
    "CHECKPOINTS_DIR": "checkpoints_dir",
    "SCREENSHOTS_DIR": "screenshots_dir",
    "REPORTS_DIR": "reports_dir",
    "RESEARCH_DIR": "research_dir",
    "RESEARCH_DB_PATH": "research_db_path",
    "PROVENANCE_KEY_PATH": "provenance_key_path",
    "RESEARCH_SALT_PATH": "research_salt_path",
    "PAGE_COPIES_DIR": "page_copies_dir",
    "BROWSER_PROFILE_DIR": "browser_profile_dir",
    "TEMP_DIR": "temp_dir",
    "GECKO_PROFILE_ROOT_DIR": "gecko_profile_root_dir",
    "SELENIUM_CACHE_DIR": "selenium_cache_dir",
    "GPT4ALL_MODELS_DIR": "gpt4all_models_dir",
    "FOOTPRINT_LEDGER_PATH": "footprint_ledger_path",
    "INSTANCES_DIR": "instances_dir",
    "JOURNALS_DIR": "journals_dir",
    "RESEARCH_HOLD_PATH": "research_hold_path",
}

DYNAMIC_PATH_NAMES: tuple[str, ...] = tuple(_DYNAMIC_ATTR_MAP.keys())

_BOOTSTRAP_IN_PROGRESS: bool = False
_ACTIVE_PATHS: RuntimePaths | None = None


def begin_startup_bootstrap() -> None:
    """Arm the pre-policy guard so premature dynamic path reads fail loudly."""
    global _BOOTSTRAP_IN_PROGRESS, _ACTIVE_PATHS
    _ACTIVE_PATHS = None
    _BOOTSTRAP_IN_PROGRESS = True


def configure_runtime_paths(
    *,
    environ: Mapping[str, str] | None = None,
    allow_environment_overrides: bool = True,
    is_portable_flag: bool = False,
    trusted_install_manifest_roots: Sequence[Path] | None = None,
    default_user_install_root: Path | None = None,
    fail_on_unverifiable_managed_root: bool = False,
    policy_source: str = "mandatory_policy",
) -> RuntimePaths:
    """Resolve and freeze RuntimePaths once policy and trust tier are known."""
    global _BOOTSTRAP_IN_PROGRESS, _ACTIVE_PATHS
    resolved = RuntimePaths.resolve(
        environ=environ,
        allow_environment_overrides=allow_environment_overrides,
        is_portable_flag=is_portable_flag,
        trusted_install_manifest_roots=trusted_install_manifest_roots,
        default_user_install_root=default_user_install_root,
        fail_on_unverifiable_managed_root=fail_on_unverifiable_managed_root,
        policy_source=policy_source,
    )
    _ACTIVE_PATHS = resolved
    _BOOTSTRAP_IN_PROGRESS = False
    return resolved


def reset_runtime_paths() -> None:
    """Clear frozen RuntimePaths and any monkeypatched module-level path overrides."""
    global _BOOTSTRAP_IN_PROGRESS, _ACTIVE_PATHS
    _ACTIVE_PATHS = None
    _BOOTSTRAP_IN_PROGRESS = False
    mod_dict = globals()
    for attr_name in _DYNAMIC_ATTR_MAP:
        mod_dict.pop(attr_name, None)


def get_runtime_paths() -> RuntimePaths:
    """Return active RuntimePaths (frozen after bootstrap, or live-resolved in tests)."""
    if _BOOTSTRAP_IN_PROGRESS and _ACTIVE_PATHS is None:
        raise RuntimePathsNotConfiguredError(
            "Dynamic runtime path accessed during startup before mandatory OS policy "
            "and trust tier were resolved."
        )
    if _ACTIVE_PATHS is not None:
        return _ACTIVE_PATHS
    return RuntimePaths.resolve()


def _determine_user_data_dir() -> Path:
    """Resolve USER_DATA_DIR using the active or live RuntimePaths authority."""
    return get_runtime_paths().user_data_dir


def _read_path_attr(attr_name: str) -> Path:
    override = globals().get(attr_name)
    if isinstance(override, Path):
        return override
    field_name = _DYNAMIC_ATTR_MAP[attr_name]
    return getattr(get_runtime_paths(), field_name)


def __getattr__(name: str) -> Any:
    if name in _DYNAMIC_ATTR_MAP:
        return _read_path_attr(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def ensure_creation_marker(root: Path) -> None:
    """Write the creation tombstone IF (and only if) this call creates *root*."""
    if root.exists():
        return
    root.mkdir(parents=True, exist_ok=True)
    (root / CREATION_MARKER_NAME).write_text(
        json.dumps(
            {
                "created_by": "auto_apply",
                "created_at": datetime.now(timezone.utc).isoformat(),
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )


def ensure_data_dirs() -> None:
    """Explicitly create the runtime data directory hierarchy (never at import time)."""
    user_data = _read_path_attr("USER_DATA_DIR")
    ensure_creation_marker(user_data)
    for directory in (
        user_data,
        _read_path_attr("PROFILES_DIR"),
        _read_path_attr("LOG_DIR"),
        _read_path_attr("CHECKPOINTS_DIR"),
        _read_path_attr("SCREENSHOTS_DIR"),
        _read_path_attr("REPORTS_DIR"),
        _read_path_attr("RESEARCH_DIR"),
        _read_path_attr("BROWSER_PROFILE_DIR"),
        _read_path_attr("TEMP_DIR"),
    ):
        directory.mkdir(parents=True, exist_ok=True)


def get_run_mode() -> str:
    """Return a human-readable identifier of the current run mode."""
    return get_runtime_paths().run_mode


def get_install_root() -> Path:
    """Return the installation root directory for the current run mode."""
    return get_runtime_paths().install_root


if TYPE_CHECKING:
    USER_DATA_DIR: Path
    PROFILES_DIR: Path
    LOG_DIR: Path
    DB_PATH: Path
    CHECKPOINTS_DIR: Path
    SCREENSHOTS_DIR: Path
    REPORTS_DIR: Path
    RESEARCH_DIR: Path
    RESEARCH_DB_PATH: Path
    PROVENANCE_KEY_PATH: Path
    RESEARCH_SALT_PATH: Path
    PAGE_COPIES_DIR: Path
    BROWSER_PROFILE_DIR: Path
    TEMP_DIR: Path
    GECKO_PROFILE_ROOT_DIR: Path
    SELENIUM_CACHE_DIR: Path
    GPT4ALL_MODELS_DIR: Path
    FOOTPRINT_LEDGER_PATH: Path
    INSTANCES_DIR: Path
    JOURNALS_DIR: Path
    RESEARCH_HOLD_PATH: Path
