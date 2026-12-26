"""Hexagonal I/O isolation, AppServices driving port, and primary-surface pins.

Pin labels follow the standing classification:
  TEETH — fails against the pre-closure tree for the reason stated in the test.
  GUARD — locks runtime, CLI/GUI, OS-adapter, and NLP/vetting parity across
          the architectural extraction.
"""

from __future__ import annotations

import ast
import importlib.util
import io
import logging
import os
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

_PKG_ROOT = Path(__file__).resolve().parents[2]
_SRC_ROOT = _PKG_ROOT / "src" / "auto_apply"
_PRIMARY_ROOT = _SRC_ROOT / "adapters" / "primary"
_BIBLE_PATH = _PKG_ROOT / "docs" / "AA_ARCHITECTURE_BIBLE.md"

_BANNED_IO_MODULES: frozenset[str] = frozenset(
    {
        "requests",
        "urllib.request",
        "subprocess",
        "socket",
        "spacy",
        "winreg",
        "msvcrt",
        "fcntl",
        "sqlite3",
    }
)

_RETIRED_APPLICATION_MODULES: tuple[str, ...] = (
    "application/services/i18n.py",
    "application/services/accessibility.py",
    "application/services/ui_schema.py",
    "application/services/choice_field.py",
    "application/services/answer_settings.py",
    "application/services/lifecycle_wording.py",
    "application/services/autonomy.py",
    "application/services/uninstall/model.py",
)


def _iter_py_files(directory: Path) -> list[Path]:
    return sorted(
        path
        for path in directory.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def _module_of_file(py_file: Path) -> str:
    rel = py_file.relative_to(_SRC_ROOT)
    parts = list(rel.parts)
    parts[-1] = parts[-1][:-3]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(["auto_apply", *parts])


def _resolve_import_from(py_file: Path, node: ast.ImportFrom) -> str | None:
    if node.level == 0:
        return node.module
    mod = _module_of_file(py_file)
    parts = mod.split(".")
    if py_file.name != "__init__.py":
        parts.pop()
    up = node.level - 1
    if up > len(parts):
        return None
    if up:
        parts = parts[: len(parts) - up]
    if node.module:
        parts.extend(node.module.split("."))
    return ".".join(parts) if parts else None


def _matches_banned(dotted: str) -> str | None:
    for banned in sorted(_BANNED_IO_MODULES):
        if dotted == banned or dotted.startswith(banned + "."):
            return banned
    return None


def _valid_profile_dict(name: str = "arch-check") -> dict[str, Any]:
    return {
        "profile_name": name,
        "personal_info": {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada.lovelace@example.com",
            "phone_number": "312-555-0144",
            "street_address": "100 Analytical Way",
            "city": "Chicago",
            "state": "IL",
            "zip_code": "60601",
        },
        "links": {},
        "career_summary": (
            "Backend engineer building deterministic verification tools and "
            "reliable local-first automation workflows."
        ),
        "search_preferences": {
            "desired_job_titles": ["Backend Engineer"],
            "preferred_locations": ["Chicago, IL"],
            "blocked_companies": ["Globex"],
            "blocked_locations": ["Atlantis"],
            "blocked_job_titles": ["Sales Director"],
        },
        "legal_info": {
            "has_work_authorization": True,
            "requires_sponsorship": False,
        },
    }


def _fake_session_deps() -> tuple[Any, Any]:
    from auto_apply.application.agent.context import SessionStatistics
    from auto_apply.domain.models.session_plan import SessionPlan

    plan = SessionPlan(session_id="arch-session")
    db = MagicMock()
    db.get_queue_stats.return_value = {
        "pending": 0,
        "in_progress": 0,
        "completed": 0,
        "failed": 0,
        "skipped": 0,
        "permanently_failed": 0,
    }
    orchestrator = MagicMock()
    orchestrator.session_plan = plan
    orchestrator.task_queue = db
    orchestrator.context = MagicMock()
    orchestrator.context.session_id = "arch-session"
    orchestrator.context.stats = SessionStatistics()
    orchestrator.state_machine = MagicMock()
    orchestrator.event_bus = MagicMock()
    orchestrator._workflows = {}
    return plan, orchestrator


# ─────────────────────────────────────────────────────────────────────────────
# TEETH PINS
# ─────────────────────────────────────────────────────────────────────────────


def test_domain_and_application_import_zero_direct_io_or_spacy_modules() -> None:
    """TEETH: domain/ and application/ import zero banned I/O or SpaCy modules.

    Direct OS process execution, OS file locks, Windows registry access, raw
    sockets, HTTP clients, sqlite3, and SpaCy belong strictly in secondary
    adapters behind domain ports or injected callables.
    """
    offenders: list[str] = []
    for layer_dir in (_SRC_ROOT / "domain", _SRC_ROOT / "application"):
        for py_file in _iter_py_files(layer_dir):
            rel = py_file.relative_to(_SRC_ROOT).as_posix()
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        hit = _matches_banned(alias.name)
                        if hit is not None:
                            offenders.append(f"{rel}:{node.lineno} import {alias.name} (banned: {hit})")
                elif isinstance(node, ast.ImportFrom):
                    base = _resolve_import_from(py_file, node) or ""
                    hit = _matches_banned(base)
                    if hit is not None:
                        offenders.append(f"{rel}:{node.lineno} from {base} import ... (banned: {hit})")
                        continue
                    for alias in node.names:
                        candidate = f"{base}.{alias.name}" if base else alias.name
                        sub_hit = _matches_banned(candidate)
                        if sub_hit is not None:
                            offenders.append(
                                f"{rel}:{node.lineno} from {base} import {alias.name} (banned: {sub_hit})"
                            )
    assert not offenders, (
        "Direct I/O or third-party NLP imports found inside domain/ or application/:\n  "
        + "\n  ".join(offenders)
    )


def test_primary_adapters_import_only_domain_and_primary_siblings() -> None:
    """TEETH: CLI and GUI adapters import only auto_apply.domain.* and primary siblings.

    Primary surfaces reach application orchestration and wiring exclusively
    through AppServices and UIPort, leaving EXPECTED_REACHES empty and leaving
    zero retired presentation/lifecycle/autonomy modules in application/services/.
    """
    from . import test_safety_pins as safety_pins

    allowed_prefixes = ("auto_apply.domain.", "auto_apply.adapters.primary.")
    violations: list[str] = []
    for py_file in _iter_py_files(_PRIMARY_ROOT):
        rel = py_file.relative_to(_PRIMARY_ROOT).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[str] = []
            lineno = 0
            if isinstance(node, ast.Import):
                lineno = node.lineno
                targets.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                lineno = node.lineno
                resolved = _resolve_import_from(py_file, node)
                if resolved:
                    targets.append(resolved)
            for mod in targets:
                if (mod == "auto_apply" or mod.startswith("auto_apply.")) and not mod.startswith(
                    allowed_prefixes
                ):
                    violations.append(f"{rel}:{lineno} -> {mod}")

    surviving_shims = [
        rel for rel in _RETIRED_APPLICATION_MODULES if (_SRC_ROOT / rel).exists()
    ]

    assert not violations, (
        "Primary adapters import past domain/ or primary siblings:\n  "
        + "\n  ".join(violations)
    )
    assert safety_pins.EXPECTED_REACHES == {}, (
        f"EXPECTED_REACHES must be empty; got {safety_pins.EXPECTED_REACHES}"
    )
    assert safety_pins._reaches() == {}
    assert not surviving_shims, (
        f"Retired application modules still present as shims: {surviving_shims}"
    )


def test_app_services_and_ui_port_are_wired_and_log_ready_line(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH: build_app_services satisfies AppServices, UIPort is wired in primary
    adapters, and building a session logs 'AppServices session controller ready'.
    """
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.ports.app_services_port import AppServices
    from auto_apply.domain.ports.ui_port import UIPort
    from auto_apply.infrastructure import composition_root
    from auto_apply.infrastructure.composition_root import build_app_services

    from . import test_module_reachability as reachability_pins
    from . import test_port_wiring as port_pins

    assert "UIPort" not in port_pins.KNOWN_UNWIRED_PORTS
    assert port_pins.MAX_EXEMPTIONS <= 21
    assert "auto_apply.domain.ports.ui_port" not in reachability_pins.KNOWN_UNREACHABLE

    primary_ui_consumers: list[str] = []
    for py_file in _iter_py_files(_PRIMARY_ROOT):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        if "UIPort" in port_pins._executable_name_uses(tree):
            primary_ui_consumers.append(py_file.relative_to(_PRIMARY_ROOT).as_posix())
    assert primary_ui_consumers, "No primary adapter consumes UIPort in an executable position"

    fake_repo = MagicMock()
    services = build_app_services(profile_repo=fake_repo)
    assert isinstance(services, AppServices)

    _plan, fake_orch = _fake_session_deps()
    monkeypatch.setattr(composition_root, "INSTANCES_DIR", tmp_path / "instances")
    monkeypatch.setattr(composition_root, "JOURNALS_DIR", tmp_path / "journals")
    monkeypatch.setattr(composition_root, "build_orchestrator", lambda *a, **kw: fake_orch)
    monkeypatch.setattr(composition_root, "_register_exit_shutdown", lambda *a, **kw: None)

    profile = UserProfile.model_validate(_valid_profile_dict())
    with caplog.at_level(logging.INFO):
        handle = services.build_session(profile, profile_repo=fake_repo)
    assert isinstance(handle, UIPort)
    assert "AppServices session controller ready" in caplog.text


def test_architecture_bible_recommends_zero_pluggy_integrations() -> None:
    """TEETH: AA_ARCHITECTURE_BIBLE.md contains zero active pluggy integration items."""
    text = _BIBLE_PATH.read_text(encoding="utf-8")
    offending_lines = [
        f"line {idx}: {line.strip()}"
        for idx, line in enumerate(text.splitlines(), start=1)
        if "pluggy" in line.lower()
    ]
    assert not offending_lines, (
        "AA_ARCHITECTURE_BIBLE.md still references pluggy:\n  "
        + "\n  ".join(offending_lines)
    )


def test_browser_fixture_timeout_setup_emits_zero_deprecation_warnings() -> None:
    """TEETH: result_lists/conftest.py sets client_config.timeout without calling
    Selenium's deprecated RemoteConnection.set_timeout().
    """
    conftest_path = _PKG_ROOT / "tests" / "integration" / "result_lists" / "conftest.py"
    spec = importlib.util.spec_from_file_location("_result_lists_conftest_probe", conftest_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    class _ModernExecutor:
        def __init__(self) -> None:
            self.client_config = SimpleNamespace(timeout=120.0)
            self._client_config = self.client_config

        def set_timeout(self, timeout: float) -> None:
            warnings.warn(
                "set_timeout() is deprecated, use client_config.timeout instead",
                DeprecationWarning,
                stacklevel=2,
            )
            self.client_config.timeout = timeout

    class _LegacyExecutor:
        def __init__(self) -> None:
            self.recorded_timeout: float | None = None

        def set_timeout(self, timeout: float) -> None:
            self.recorded_timeout = timeout

    modern_exec = _ModernExecutor()
    page_timeouts: list[float] = []
    modern_driver = SimpleNamespace(
        set_page_load_timeout=lambda t: page_timeouts.append(t),
        command_executor=modern_exec,
    )

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        mod._configure_driver_timeouts(modern_driver)

    dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
    assert not dep_warnings, (
        f"_configure_driver_timeouts emitted DeprecationWarning: {[str(w.message) for w in dep_warnings]}"
    )
    assert modern_exec.client_config.timeout == mod.COMMAND_TIMEOUT_S
    assert page_timeouts == [mod.PAGE_LOAD_TIMEOUT_S]

    legacy_exec = _LegacyExecutor()
    legacy_driver = SimpleNamespace(command_executor=legacy_exec)
    mod._configure_driver_timeouts(legacy_driver)
    assert legacy_exec.recorded_timeout == mod.COMMAND_TIMEOUT_S


# ─────────────────────────────────────────────────────────────────────────────
# GUARD PINS
# ─────────────────────────────────────────────────────────────────────────────


def test_guard_check_config_output_and_resolved_log_ready_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """GUARD: --check-config prints resolved Data directory and Log file lines, and
    AppServices session construction writes 'AppServices session controller ready'
    into that resolved log path.
    """
    from auto_apply import main as main_mod
    from auto_apply.domain import config as domain_config
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.ports.profile_repository_port import ProfileRepositoryPort
    from auto_apply.infrastructure import composition_root
    from auto_apply.infrastructure.composition_root import build_app_services

    data_dir = tmp_path / "data_home"
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(domain_config, "USER_DATA_DIR", data_dir)
    monkeypatch.setattr(domain_config, "LOG_DIR", log_dir)

    profile = UserProfile.model_validate(_valid_profile_dict())

    class _CheckConfigProfileRepo:
        storage_dir: Path = data_dir / "profiles"

        def list_profiles(self) -> list[str]:
            return [profile.profile_name]

        def load_profile(self, _name_or_path: str) -> UserProfile | None:
            return profile

        def save_profile(self, *args: object, **kwargs: object) -> object:
            _ = (args, kwargs)
            return self.storage_dir / f"{profile.profile_name}.json"

        def import_profile(self, source_path: Path) -> Path:
            return self.storage_dir / source_path.name

        def check_plaintext_export_allowed(self) -> None:
            return None

        def export_profile(
            self,
            name: str,
            destination_dir: Path,
            overwrite: bool = False,
        ) -> Path:
            _ = overwrite
            return destination_dir / f"{name}.json"

        def delete_profile(self, name: str) -> bool:
            _ = name
            return False

    fake_repo = _CheckConfigProfileRepo()
    assert isinstance(fake_repo, ProfileRepositoryPort)
    main_mod._print_check_config(fake_repo)
    out = capsys.readouterr().out

    assert "AutoApply — Environment Configuration Check" in out
    assert f" Data directory    : {data_dir.resolve()}" in out
    expected_log_line = f" Log file          : {(log_dir / 'app.log').resolve()}"
    assert expected_log_line in out

    resolved_log_path = Path(
        next(
            ln.split(":", 1)[1].strip()
            for ln in out.splitlines()
            if ln.startswith(" Log file          :")
        )
    )

    _plan, fake_orch = _fake_session_deps()
    monkeypatch.setattr(composition_root, "INSTANCES_DIR", data_dir / "instances")
    monkeypatch.setattr(composition_root, "JOURNALS_DIR", data_dir / "journals")
    monkeypatch.setattr(composition_root, "build_orchestrator", lambda *a, **kw: fake_orch)
    monkeypatch.setattr(composition_root, "_register_exit_shutdown", lambda *a, **kw: None)

    handler = logging.FileHandler(resolved_log_path, encoding="utf-8")
    handler.setLevel(logging.INFO)
    root_logger = logging.getLogger()
    prev_level = root_logger.level
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(handler)
    try:
        services = build_app_services(profile_repo=MagicMock())
        services.build_session(profile, profile_repo=MagicMock())
        handler.flush()
    finally:
        root_logger.removeHandler(handler)
        handler.close()
        root_logger.setLevel(prev_level)

    written = resolved_log_path.read_text(encoding="utf-8")
    assert "AppServices session controller ready" in written


def test_guard_primary_cli_and_gui_flows_operate_through_app_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """GUARD: CLI --print-plan, --search, --research, --verify-research,
    --uninstall --dry-run, and pre-session GUI profile export operate cleanly
    through AppServices with no direct composition_root reach.
    """
    from auto_apply.adapters.primary.cli import (
        lifecycle_screen,
        plan_screen,
        research_consent_screen,
        research_verify,
        search_builder_screen,
    )
    from auto_apply.adapters.secondary.persistence.profile_repository import (
        ProfileRepository,
    )
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.infrastructure import composition_root
    from auto_apply.infrastructure.composition_root import build_app_services

    data_root = tmp_path / "data"
    profiles_dir = data_root / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (data_root / ".aa_created_root").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(composition_root, "USER_DATA_DIR", data_root)
    repo = ProfileRepository(storage_dir=profiles_dir)
    profile = UserProfile.model_validate(_valid_profile_dict("ada_profile"))
    repo.save_profile(profile)

    services = build_app_services(profile_repo=repo)

    # 1. --print-plan
    plan_code = plan_screen.run_print_plan(SimpleNamespace(platforms=None), services)
    plan_out = capsys.readouterr().out
    assert plan_code == 0
    assert plan_out.strip()

    # 2. --search
    search_args = SimpleNamespace(
        search=False,
        search_surface=None,
        search_platform="jobvite",
        search_company=None,
        search_terms="Backend Engineer",
        search_any_of=None,
        search_exclude=None,
        search_in_title=None,
        search_location=None,
        search_option=None,
        search_open=False,
        search_keep=False,
        search_recent=False,
        search_clear_recent=False,
    )
    builder = services.build_query_builder(profile)
    search_code = search_builder_screen.run_search(search_args, builder=builder)
    search_out = capsys.readouterr().out
    assert search_code == 0
    assert 'site:jobs.jobvite.com ("Backend Engineer")' in search_out

    # 3. --research (immediate quit)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "q")
    consent_code = research_consent_screen.run(services.research)
    consent_out = capsys.readouterr().out
    assert consent_code == 0
    assert "Research — current status" in consent_out

    # 4. --verify-research
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    fake_verify_result = SimpleNamespace(
        checks=("index.json hash ok",),
        failures=(),
        fingerprint="a" * 64,
        signed=True,
        notes=(),
        ok=True,
    )
    verify_code = research_verify.run_verify_research(
        bundle_dir,
        verifier=lambda _p: fake_verify_result,
    )
    verify_out = capsys.readouterr().out
    assert verify_code == 0
    assert "Result: OK" in verify_out

    # 5. --uninstall --dry-run
    out_buf, err_buf = io.StringIO(), io.StringIO()
    uninstall_engine = services.build_uninstall_engine()
    uninstall_code = lifecycle_screen.run_uninstall(
        uninstall_engine,
        dry_run=True,
        out=out_buf,
        err=err_buf,
    )
    assert uninstall_code == 0
    assert out_buf.getvalue() == ""
    assert "AutoApply uninstall — plan" in err_buf.getvalue()

    # 6. GUI pre-session export through services.profile_repo (when tkinter exists)
    if importlib.util.find_spec("tkinter") is not None:
        from auto_apply.adapters.primary.gui import app as gui_app

        export_dest = tmp_path / "exported_profiles"
        export_dest.mkdir()
        monkeypatch.setattr(gui_app.filedialog, "askdirectory", lambda **_kw: str(export_dest))
        monkeypatch.setattr(gui_app.messagebox, "askokcancel", lambda *_a, **_kw: True)
        monkeypatch.setattr(gui_app.messagebox, "showinfo", lambda *_a, **_kw: None)

        stand_in = SimpleNamespace(
            profile=profile,
            controller=None,
            _repo=services.profile_repo,
        )
        gui_app.AutoApplyApp._export_profile_dialog(stand_in)  # type: ignore[arg-type]
        assert (export_dest / "ada_profile.json").is_file()


def test_guard_os_process_and_file_lock_adapters_preserve_semantics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GUARD: SubprocessRunnerAdapter and OSFileLockAdapter preserve process-runner,
    detached-finisher, exclusive-lock, and OneDrive sync-root semantics.
    """
    from auto_apply.adapters.secondary.os.file_lock_adapter import OSFileLockAdapter
    from auto_apply.adapters.secondary.os.subprocess_runner import SubprocessRunnerAdapter
    from auto_apply.application.services import profile_lock as pl
    from auto_apply.application.services.uninstall import finisher
    from auto_apply.domain.ports.file_lock_port import FileLockPort
    from auto_apply.domain.ports.process_runner_port import ProcessRunnerPort

    runner = SubprocessRunnerAdapter()
    assert isinstance(runner, ProcessRunnerPort)
    completed = runner.run([sys.executable, "-c", "print('adapter-ok')"])
    assert completed.returncode == 0
    assert "adapter-ok" in completed.stdout

    detached_calls: list[tuple[list[str], dict[str, Any]]] = []

    class _FakeProcessRunner:
        def run(self, cmd: list[str], **kwargs: Any) -> Any:
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        def launch_detached(self, cmd: list[str], **kwargs: Any) -> Any:
            detached_calls.append((list(cmd), dict(kwargs)))
            return None

    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(tmp_path / "root" / "cache"))
    staging = finisher.launch_detached(
        [tmp_path / "root"],
        (tmp_path / "root",),
        process_runner=_FakeProcessRunner(),
    )
    assert len(detached_calls) == 1
    cmd_seen, kw_seen = detached_calls[0]
    assert cmd_seen
    assert kw_seen["cwd"] == str(staging)
    if os.name != "nt":
        assert kw_seen["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
        assert "PYTHONPYCACHEPREFIX" not in kw_seen["env"]

    lock_adapter = OSFileLockAdapter()
    assert isinstance(lock_adapter, FileLockPort)

    first = pl.ProfileLock(tmp_path / "locks" / "p.lock", lock_adapter=lock_adapter)
    second = pl.ProfileLock(tmp_path / "locks" / "p.lock", lock_adapter=lock_adapter)
    assert first.acquire() is True
    assert second.acquire() is False
    assert second.refusal == pl.HELD
    first.release()
    assert second.acquire() is True
    assert second.refusal is None
    second.release()

    (tmp_path / "file_not_dir").write_text("x", encoding="utf-8")
    broken = pl.ProfileLock(tmp_path / "file_not_dir" / "p.lock", lock_adapter=lock_adapter)
    assert broken.acquire() is False
    assert broken.refusal == pl.STORAGE

    class _UnsupportedLockAdapter:
        def is_supported(self) -> bool:
            return False

        def try_lock(self, fh: Any) -> None:
            raise AssertionError("should not be called")

        def unlock(self, fh: Any) -> None:
            pass

    unsupported = pl.ProfileLock(
        tmp_path / "locks" / "u.lock",
        lock_adapter=_UnsupportedLockAdapter(),
    )
    assert unsupported.acquire() is False
    assert unsupported.refusal == pl.UNSUPPORTED

    fake_onedrive = tmp_path / "OneDrive - Org"
    found = pl.detect_sync_root(
        fake_onedrive / "AA" / "journals",
        env={},
        home=tmp_path / "home",
        registry_roots_reader=lambda: [fake_onedrive],
    )
    assert found == f"OneDrive: {fake_onedrive}"


def test_guard_nlp_engine_port_preserves_blocklist_and_vetting_verdicts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GUARD: NLPEnginePort adapters preserve match_profile_blocklist, all five
    vetting logic filters, TextMatcher Tier-1/Tier-2 parity, and DiscoveryWorkflow
    pre-filtering without altering existing filter verdicts.
    """
    from difflib import SequenceMatcher

    from auto_apply.adapters.secondary.nlp.spacy_nlp_adapter import (
        RuleBasedNLPAdapter,
        SpacyNLPAdapter,
    )
    from auto_apply.application.services.text_matching import TextMatcher
    from auto_apply.application.workflows.discovery_workflow import DiscoveryWorkflow
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.models.session_plan import SessionPlan
    from auto_apply.domain.ports.nlp_engine_port import NLPEnginePort
    from auto_apply.domain.vetting.experience_filter import ExperienceFilter
    from auto_apply.domain.vetting.hard_skills_filter import HardSkillsFilter
    from auto_apply.domain.vetting.logic_filters import (
        CompanyBlacklistFilter,
        LocationLogicFilter,
        TitleLogicFilter,
        match_profile_blocklist,
    )

    rule_adapter = RuleBasedNLPAdapter()
    assert isinstance(rule_adapter, NLPEnginePort)
    matcher_basic = TextMatcher(nlp_engine=rule_adapter)
    assert matcher_basic.engine_type == "basic"
    assert matcher_basic.vectors_verified is False
    expected_ratio = SequenceMatcher(None, "backend engineer", "senior backend engineer").ratio()
    assert matcher_basic.get_similarity("Backend Engineer", "Senior Backend Engineer") == pytest.approx(
        expected_ratio
    )
    assert matcher_basic.split_sentences("Build APIs. Write tests!") == [
        "Build APIs.",
        "Write tests!",
    ]
    assert matcher_basic.extract_entities("Requires 5+ years of Python.")["experience_years"] == ["5+"]

    # Deterministic vector-bearing fake SpaCy module exercised through SpacyNLPAdapter
    class _FakeEnt:
        def __init__(self, text: str, label: str) -> None:
            self.text = text
            self.label_ = label

    class _FakeDoc:
        has_vector = True

        def __init__(self, text: str) -> None:
            self.text = text
            self.ents = [_FakeEnt("Chicago", "GPE"), _FakeEnt("Acme", "ORG")]
            self.sents = [SimpleNamespace(text=s) for s in text.split(".") if s.strip()]
            self._words = text.split()

        def similarity(self, other: "_FakeDoc") -> float:
            return 0.875 if self.text and other.text else 0.0

        def __getitem__(self, slc: slice) -> Any:
            return SimpleNamespace(text=" ".join(self._words[slc]))

    class _FakeModel:
        def __init__(self) -> None:
            self.vocab = SimpleNamespace(vectors=SimpleNamespace(n_keys=20_000))

        def __call__(self, text: str) -> _FakeDoc:
            return _FakeDoc(text)

        def make_doc(self, text: str) -> _FakeDoc:
            return _FakeDoc(text)

    class _FakePhraseMatcher:
        def __init__(self, _vocab: Any, attr: str = "LOWER") -> None:
            self._patterns: list[str] = []

        def add(self, _key: str, docs: list[_FakeDoc]) -> None:
            self._patterns = [d.text.lower() for d in docs]

        def __call__(self, doc: _FakeDoc) -> list[tuple[int, int, int]]:
            words = [w.strip(".,").lower() for w in doc.text.split()]
            hits: list[tuple[int, int, int]] = []
            for pat in self._patterns:
                if pat in words:
                    idx = words.index(pat)
                    hits.append((1, idx, idx + 1))
            return hits

    fake_spacy_mod = SimpleNamespace(
        load=lambda name: _FakeModel() if name == "en_core_web_lg" else (_ for _ in ()).throw(OSError(name)),
    )
    spacy_adapter = SpacyNLPAdapter(
        spacy_module=fake_spacy_mod,
        phrase_matcher_cls=_FakePhraseMatcher,
    )
    assert isinstance(spacy_adapter, NLPEnginePort)
    matcher_spacy = TextMatcher(nlp_engine=spacy_adapter)
    assert matcher_spacy.engine_type == "spacy_lg"
    assert matcher_spacy.vectors_verified is True
    assert matcher_spacy.get_similarity("Backend Engineer", "Platform Engineer") == pytest.approx(0.875)
    matcher_spacy.load_skills_vocabulary(["Python"])
    ents = matcher_spacy.extract_entities("Python role in Chicago at Acme requiring 3 years.")
    assert ents["skills"] == ["Python"]
    assert ents["locations"] == ["Chicago"]
    assert ents["organizations"] == ["Acme"]
    assert ents["experience_years"] == ["3"]

    profile = UserProfile.model_validate(_valid_profile_dict())
    blocked_company_job = Job(
        title="Backend Engineer",
        company="Globex",
        location="Chicago, IL",
        url="https://jobs.example/1",
        source="test",
    )
    blocked_title_job = Job(
        title="Sales Director",
        company="Initech",
        location="Chicago, IL",
        url="https://jobs.example/2",
        source="test",
    )
    allowed_job = Job(
        title="Backend Engineer",
        company="Initech",
        location="Chicago, IL",
        description="Python backend systems role.",
        url="https://jobs.example/3",
        source="test",
    )

    assert match_profile_blocklist(profile, blocked_company_job, emit_log=False) == (
        "blocked_companies",
        "Globex",
    )
    with caplog.at_level(logging.INFO):
        company_verdict = CompanyBlacklistFilter(profile).filter(blocked_company_job)
        title_verdict = TitleLogicFilter(profile).filter(blocked_title_job)
        loc_verdict = LocationLogicFilter(profile).filter(allowed_job)
        exp_verdict = ExperienceFilter(profile).filter(allowed_job)
        kw_verdict = HardSkillsFilter(profile).filter(allowed_job)

    assert company_verdict[0] is False
    assert "Blocked by profile blocklist | field=blocked_companies match=Globex" in caplog.text
    assert title_verdict[0] is False
    assert "Blocked by profile blocklist | field=blocked_job_titles match=Sales Director" in caplog.text
    assert loc_verdict[0] is True
    assert exp_verdict[0] is True
    assert kw_verdict[0] is True

    wf = DiscoveryWorkflow(
        profile=profile,
        providers=[],
        task_queue=MagicMock(),
        event_bus=MagicMock(),
        dedup=MagicMock(),
        text_matcher=matcher_basic,
        plan=SessionPlan(session_id="disc-nlp"),
    )
    kept = wf._prefilter_with_spacy([blocked_company_job, blocked_title_job, allowed_job])
    assert [j.url for j in kept] == ["https://jobs.example/3"]
