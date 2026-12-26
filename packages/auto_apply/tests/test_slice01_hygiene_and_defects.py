"""Slice 1 TEETH pins: CI browser cold-start recovery (B7), browser child-tree
reaping (L-6), --check-config resolved paths, F1 session vs DST-exact local-day
application caps and 0-cap semantics, F4 YAML key lookups, SpaCy-independent
profile blocklists, FSM IDLE->ERROR_RECOVERY (L-4), GUI onboarding & export
safeguards (L-2, L-3, L-10), and B5/A9/R12 truth-in-docs synchronization.

Every test in this module is a TEETH pin written before Slice 1 production or
documentation edits and verified to fail on commit 7e3f52d. Zero sockets, zero
network calls, zero real browser launches, and zero time.tzset calls are used.
"""

from __future__ import annotations

import importlib.util
import logging
import sqlite3
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_PKG_DIR = _TESTS_DIR.parent
_REPO_ROOT = _PKG_DIR.parent.parent
_SRC_DIR = _PKG_DIR / "src" / "auto_apply"


class _USPacificDSTZone(tzinfo):
    """Pure-stdlib PEP 495 US Pacific zone (-08:00 PST / -07:00 PDT).

    Used so DST pins run deterministically on Windows, macOS, and Linux with
    zero dependency on host OS timezone settings, time.tzset, or optional
    tzdata wheels.
    """

    _STD = timedelta(hours=-8)
    _DST = timedelta(hours=-7)

    @staticmethod
    def _transitions(year: int) -> tuple[datetime, datetime]:
        march_1 = date(year, 3, 1)
        second_sunday_march = 8 + (6 - march_1.weekday()) % 7
        nov_1 = date(year, 11, 1)
        first_sunday_nov = 1 + (6 - nov_1.weekday()) % 7
        return (
            datetime(year, 3, second_sunday_march, 2, 0, 0),
            datetime(year, 11, first_sunday_nov, 2, 0, 0),
        )

    def _is_dst(self, dt: datetime) -> bool:
        wall = dt.replace(tzinfo=None)
        start, end = self._transitions(wall.year)
        if start <= wall < end - timedelta(hours=1):
            return True
        if end - timedelta(hours=1) <= wall < end:
            return dt.fold == 0
        return False

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return self._STD
        return self._DST if self._is_dst(dt) else self._STD

    def dst(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(0)
        return timedelta(hours=1) if self._is_dst(dt) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        if dt is not None and self._is_dst(dt):
            return "PDT"
        return "PST"


def _load_result_lists_conftest() -> Any:
    target = _TESTS_DIR / "integration" / "result_lists" / "conftest.py"
    spec = importlib.util.spec_from_file_location("_slice01_rl_conftest", target)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _minimal_profile_dict() -> dict[str, Any]:
    return {
        "profile_name": "slice01_test",
        "personal_info": {
            "first_name": "Ada",
            "last_name": "Quill",
            "email": "ada.quill@example.org",
            "phone_number": "555-0100",
            "street_address": "10 Analytical Way",
            "city": "Seattle",
            "state": "WA",
            "zip_code": "98101",
            "country": "United States",
        },
        "links": {},
        "career_summary": (
            "Systems analyst with five years of reproducible data pipeline "
            "and local-first tooling experience."
        ),
        "search_preferences": {
            "desired_job_titles": ["Software Engineer"],
            "preferred_locations": ["Remote"],
        },
        "legal_info": {
            "has_work_authorization": True,
            "requires_sponsorship": False,
        },
    }


def _seed_applied_job(db_path: Path, job_url: str, applied_at_iso: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO applied_jobs (job_url, company, outcome, session_id, job_key, attempt_id, applied_at)
            VALUES (?, 'Acme', 'SUBMITTED', 'sess-prev', ?, 'att-1', ?)
            """,
            (job_url, f"key-{job_url}", applied_at_iso),
        )
        conn.commit()
    finally:
        conn.close()


# ── 1 & 2: B7 Managed Chrome Timeouts, Warm-Up & Hung First get() Recovery ──


def test_b7_managed_chrome_sets_timeouts_and_runs_warmup() -> None:
    """TEETH (B7a): _ManagedChrome sets 20s page-load & 30s executor timeouts and warms up."""
    mod = _load_result_lists_conftest()
    assert hasattr(mod, "_ManagedChrome"), "_ManagedChrome missing from result_lists/conftest.py"

    executor = SimpleNamespace(timeout=None)

    def _set_timeout(val: float) -> None:
        executor.timeout = val

    executor.set_timeout = _set_timeout

    page_timeouts: list[float] = []
    visited: list[str] = []

    class _FakeDriver:
        def __init__(self) -> None:
            self.command_executor = executor
            self.service = SimpleNamespace(process=None)
            self.title = "ready"

        def set_page_load_timeout(self, timeout_s: float) -> None:
            page_timeouts.append(timeout_s)

        def get(self, url: str) -> None:
            visited.append(url)

        def quit(self) -> None:
            pass

    managed = mod._ManagedChrome(_FakeDriver)
    assert page_timeouts == [20.0]
    assert executor.timeout == 30.0
    assert visited == ["data:text/html,<!doctype html><title>ready</title>"]
    managed.quit()


def test_b7_managed_chrome_restarts_once_on_hung_first_get_and_updates_adapter(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH (B7b): In-memory fake driver whose first real get() times out restarts
    once, logs the exact pinned message, updates SeleniumAdapter in place, and
    raises on a second timeout."""
    from selenium.common.exceptions import TimeoutException

    from auto_apply.adapters.secondary.browser.selenium_adapter import SeleniumAdapter

    mod = _load_result_lists_conftest()
    assert hasattr(mod, "_ManagedChrome"), "_ManagedChrome missing from result_lists/conftest.py"

    created: list[Any] = []

    class _HungFirstDriver:
        def __init__(self) -> None:
            self.command_executor = SimpleNamespace(set_timeout=lambda _v: None)
            self.service = SimpleNamespace(process=None)
            self.quitted = False
            self.urls: list[str] = []
            self.title = "hung-driver"

        def set_page_load_timeout(self, _t: float) -> None:
            pass

        def get(self, url: str) -> None:
            self.urls.append(url)
            if not url.startswith("data:"):
                raise TimeoutException("simulated cold-start renderer hang")

        def execute_script(self, _script: str, *_args: Any) -> str:
            return "from-hung"

        def quit(self) -> None:
            self.quitted = True

    class _HealthyReplacementDriver:
        def __init__(self) -> None:
            self.command_executor = SimpleNamespace(set_timeout=lambda _v: None)
            self.service = SimpleNamespace(process=None)
            self.quitted = False
            self.urls: list[str] = []
            self.title = "Recovered Fixture Page"
            self.fail_next = False

        def set_page_load_timeout(self, _t: float) -> None:
            pass

        def get(self, url: str) -> None:
            self.urls.append(url)
            if self.fail_next and not url.startswith("data:"):
                raise TimeoutException("second navigation hang")

        def execute_script(self, _script: str, *_args: Any) -> str:
            return "from-replacement"

        def quit(self) -> None:
            self.quitted = True

    def _factory() -> Any:
        drv = _HungFirstDriver() if not created else _HealthyReplacementDriver()
        created.append(drv)
        return drv

    managed = mod._ManagedChrome(_factory)
    adapter = SeleniumAdapter(managed)
    bound_js = managed.execute_script

    with caplog.at_level(logging.WARNING):
        adapter.get("http://127.0.0.1:9999/fixture.html")

    assert any(
        record.message
        == "Chrome navigation timed out; restarting module browser once and retrying"
        for record in caplog.records
    ), [r.message for r in caplog.records]
    assert len(created) == 2
    assert created[0].quitted is True
    assert "http://127.0.0.1:9999/fixture.html" in created[1].urls
    assert adapter.title == "Recovered Fixture Page"
    assert bound_js("return 1") == "from-replacement"

    # A second timeout after the single restart must surface immediately, never loop.
    created[1].fail_next = True
    with pytest.raises(TimeoutException):
        adapter.get("http://127.0.0.1:9999/second.html")
    assert len(created) == 2
    managed.quit()


# ── 3: L-6 Browser Child-Process Tree Reaping & Exact Log Line ──────────────


def test_l6_browser_teardown_reaps_child_processes_and_logs_exact_line(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH (L-6): SeleniumAdapter.close() reaps surviving child trees and logs
    'Browser teardown complete | surviving_child_processes=0'."""
    import psutil

    from auto_apply.adapters.secondary.browser import browser_lifecycle
    from auto_apply.adapters.secondary.browser.selenium_adapter import SeleniumAdapter

    terminated: list[int] = []

    class _FakeChildProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self._alive = True

        def children(self, recursive: bool = True) -> list[Any]:
            return []

        def is_running(self) -> bool:
            return self._alive

        def terminate(self) -> None:
            terminated.append(self.pid)
            self._alive = False

        def kill(self) -> None:
            self._alive = False

    child = _FakeChildProc(42421)

    class _FakeRootProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self._alive = True

        def children(self, recursive: bool = True) -> list[Any]:
            return [child]

        def is_running(self) -> bool:
            return self._alive

        def terminate(self) -> None:
            terminated.append(self.pid)
            self._alive = False

        def kill(self) -> None:
            self._alive = False

    root_proc = _FakeRootProc(42420)

    def _fake_psutil_process(pid: int) -> Any:
        if pid == 42420:
            return root_proc
        if pid == 42421:
            return child
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(psutil, "Process", _fake_psutil_process)
    monkeypatch.setattr(psutil, "wait_procs", lambda procs, timeout=None: (procs, []))

    raw_driver = SimpleNamespace(
        service=SimpleNamespace(process=SimpleNamespace(pid=42420)),
        quit=lambda: None,
    )
    adapter = SeleniumAdapter(raw_driver)  # type: ignore[arg-type]

    with caplog.at_level(logging.INFO, logger=browser_lifecycle.__name__):
        adapter.close()

    assert 42421 in terminated
    assert 42420 in terminated
    assert any(
        record.message == "Browser teardown complete | surviving_child_processes=0"
        for record in caplog.records
    ), [r.message for r in caplog.records]


# ── 4: --check-config Resolved Data & Log Path Output ───────────────────────


def test_check_config_prints_resolved_data_directory_and_log_file(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH: --check-config prints resolved Data directory and Log file lines."""
    from auto_apply import main as main_mod
    from auto_apply.domain.config import LOG_DIR, USER_DATA_DIR
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.ports.profile_repository_port import ProfileRepositoryPort

    profile = UserProfile.model_validate(_minimal_profile_dict())

    class _CheckConfigProfileRepo:
        storage_dir: Path = USER_DATA_DIR / "profiles"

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
    monkeypatch.setattr(
        "auto_apply.adapters.secondary.os.detectors.BrowserDetector.detect_installed_browsers",
        staticmethod(lambda: ["chrome"]),
    )
    monkeypatch.setattr(
        "auto_apply.adapters.secondary.os.detectors.ToolDetector.detect_optional_tools",
        staticmethod(lambda: ["selenium"]),
    )

    main_mod._print_check_config(fake_repo)
    out = capsys.readouterr().out.splitlines()

    expected_data = f" Data directory    : {USER_DATA_DIR.resolve()}"
    expected_log = f" Log file          : {(LOG_DIR / 'app.log').resolve()}"
    assert expected_data in out, out
    assert expected_log in out, out


# ── 5–10: F1 Decoupling, Defaults, DST-Exact Local Midnight & 0 Semantics ──


def test_f1_profile_settings_decouples_daily_limit_from_session_cap() -> None:
    """TEETH (F1a): ApplicationConfig, YAML, registry, and SettingsEditor separate
    max_applications_per_session (25 (default)) from daily_application_limit (50 (default))."""
    import yaml

    from auto_apply.adapters.primary.gui import settings_editor as se_mod
    from auto_apply.domain.models.effective_config import EffectiveConfig
    from auto_apply.domain.models.profile import ApplicationConfig, UserProfile
    from auto_apply.infrastructure import registry as reg_mod

    ac = ApplicationConfig()
    assert ac.daily_application_limit == 50
    assert ac.max_applications_per_session is None

    yaml_data = yaml.safe_load(reg_mod._DEFAULTS_YAML.read_text(encoding="utf-8"))
    assert yaml_data["max_applications_per_session"] == 25
    assert yaml_data["daily_application_limit"] == 50
    assert reg_mod._RUNTIME_DEFAULTS_FALLBACK["max_applications_per_session"] == 25
    assert reg_mod._RUNTIME_DEFAULTS_FALLBACK["daily_application_limit"] == 50

    profile = UserProfile.model_validate(_minimal_profile_dict())
    profile.app_config.daily_application_limit = 80
    assert profile.app_config.max_applications_per_session is None

    merged = reg_mod.CapabilitiesRegistry._merge_config(
        runtime_defaults=dict(reg_mod._RUNTIME_DEFAULTS),
        user_settings=profile.settings,
        admin_policy=None,
        is_low_resource=False,
    )
    eff = EffectiveConfig.from_mapping(merged)
    assert eff.daily_application_limit == 80
    assert eff.max_applications_per_session == 25

    se_src = Path(se_mod.__file__).read_text(encoding="utf-8")
    assert "50 (default)" in se_src
    assert "25 (default)" in se_src


def test_f1_local_midnight_normal_day_excludes_prior_local_evening_utc_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH (F1b — normal day): Injected clock + zone (-08:00 PST) computes
    2026-12-06T08:00:00Z, excluding a 23:30 prior-local-evening row (07:30Z)."""
    from auto_apply.adapters.secondary.persistence import database as db_mod
    from auto_apply.adapters.secondary.persistence.job_repository import JobRepository
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.vetting import throttling_filter as tf_mod

    assert hasattr(tf_mod, "local_midnight_utc"), "local_midnight_utc missing"

    zone = _USPacificDSTZone()
    now_utc = datetime(2026, 12, 6, 22, 0, 0, tzinfo=timezone.utc)  # 14:00 PST (-08:00)
    boundary = tf_mod.local_midnight_utc(clock=lambda: now_utc, local_zone=zone)
    assert boundary == datetime(2026, 12, 6, 8, 0, 0, tzinfo=timezone.utc)

    db_file = tmp_path / "normal_day.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod.DatabaseManager, "_instance", None)
    db = db_mod.DatabaseManager()
    repo = JobRepository(db)

    # Prior local night 23:30 PST = 2026-12-06T07:30:00+00:00 (same UTC date, prior local day!)
    _seed_applied_job(db_file, "https://example.com/job-prev-night", "2026-12-06T07:30:00+00:00")

    profile = UserProfile.model_validate(_minimal_profile_dict())
    filt = tf_mod.ThrottlingFilter(
        profile,
        repo,
        cooldown_days_default=180,
        daily_application_limit=1,
        max_applications_per_company=3,
        clock=lambda: now_utc,
        local_zone=zone,
    )
    job = Job(title="Engineer", company="OtherCo", url="https://example.com/j1", source="test")
    passed, _reason = filt.check(job)
    assert passed is True

    # Same local morning 00:15 PST = 2026-12-06T08:15:00+00:00 -> now hits limit=1
    _seed_applied_job(db_file, "https://example.com/job-this-morning", "2026-12-06T08:15:00+00:00")
    passed_after, _ = filt.check(job)
    assert passed_after is False
    monkeypatch.setattr(db_mod.DatabaseManager, "_instance", None)


def test_f1_local_midnight_spring_forward_day_uses_midnight_offset_not_current(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH (F1c — spring-forward DST day): At 2026-03-08 14:00 PDT (-07:00,
    21:00Z), midnight 2026-03-08 00:00 was still PST (-08:00 = 08:00Z, NOT 07:00Z).
    Reusing the current -07:00 offset would wrongly count 07:30Z (23:30 PST March 7)."""
    from auto_apply.adapters.secondary.persistence import database as db_mod
    from auto_apply.adapters.secondary.persistence.job_repository import JobRepository
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.vetting import throttling_filter as tf_mod

    assert hasattr(tf_mod, "local_midnight_utc"), "local_midnight_utc missing"

    zone = _USPacificDSTZone()
    # 2026-03-08 14:00 PDT (-07:00) == 2026-03-08T21:00:00Z
    now_utc = datetime(2026, 3, 8, 21, 0, 0, tzinfo=timezone.utc)
    assert now_utc.astimezone(zone).utcoffset() == timedelta(hours=-7)

    boundary = tf_mod.local_midnight_utc(clock=lambda: now_utc, local_zone=zone)
    assert boundary == datetime(2026, 3, 8, 8, 0, 0, tzinfo=timezone.utc), (
        f"Expected 08:00Z (00:00 PST), got {boundary.isoformat()} — current -07:00 offset was reused!"
    )

    db_file = tmp_path / "spring_forward.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod.DatabaseManager, "_instance", None)
    db = db_mod.DatabaseManager()
    repo = JobRepository(db)

    # 2026-03-07 23:30 PST == 2026-03-08T07:30:00+00:00 (30 min before local midnight!)
    _seed_applied_job(db_file, "https://example.com/mar7-late", "2026-03-08T07:30:00+00:00")

    profile = UserProfile.model_validate(_minimal_profile_dict())
    filt = tf_mod.ThrottlingFilter(
        profile,
        repo,
        cooldown_days_default=180,
        daily_application_limit=1,
        max_applications_per_company=3,
        clock=lambda: now_utc,
        local_zone=zone,
    )
    passed, reason = filt.check(
        Job(title="Engineer", company="SpringCo", url="https://example.com/s1", source="test")
    )
    assert passed is True, f"Falsely blocked by prior-night PST submission: {reason}"
    monkeypatch.setattr(db_mod.DatabaseManager, "_instance", None)


def test_f1_local_midnight_fall_back_day_uses_midnight_offset_not_current(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH (F1d — fall-back DST day): At 2026-11-01 14:00 PST (-08:00,
    22:00Z), midnight 2026-11-01 00:00 was still PDT (-07:00 = 07:00Z, NOT 08:00Z).
    Reusing the current -08:00 offset would miss 07:30Z (00:30 PDT Nov 1)."""
    from auto_apply.adapters.secondary.persistence import database as db_mod
    from auto_apply.adapters.secondary.persistence.job_repository import JobRepository
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.vetting import throttling_filter as tf_mod

    assert hasattr(tf_mod, "local_midnight_utc"), "local_midnight_utc missing"

    zone = _USPacificDSTZone()
    # 2026-11-01 14:00 PST (-08:00) == 2026-11-01T22:00:00Z
    now_utc = datetime(2026, 11, 1, 22, 0, 0, tzinfo=timezone.utc)
    assert now_utc.astimezone(zone).utcoffset() == timedelta(hours=-8)

    boundary = tf_mod.local_midnight_utc(clock=lambda: now_utc, local_zone=zone)
    assert boundary == datetime(2026, 11, 1, 7, 0, 0, tzinfo=timezone.utc), (
        f"Expected 07:00Z (00:00 PDT), got {boundary.isoformat()} — current -08:00 offset was reused!"
    )

    db_file = tmp_path / "fall_back.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod.DatabaseManager, "_instance", None)
    db = db_mod.DatabaseManager()
    repo = JobRepository(db)

    # 2026-11-01 00:30 PDT == 2026-11-01T07:30:00+00:00 (30 min AFTER local midnight!)
    _seed_applied_job(db_file, "https://example.com/nov1-early", "2026-11-01T07:30:00+00:00")

    profile = UserProfile.model_validate(_minimal_profile_dict())
    filt = tf_mod.ThrottlingFilter(
        profile,
        repo,
        cooldown_days_default=180,
        daily_application_limit=1,
        max_applications_per_company=3,
        clock=lambda: now_utc,
        local_zone=zone,
    )
    passed, _reason = filt.check(
        Job(title="Engineer", company="FallCo", url="https://example.com/f1", source="test")
    )
    assert passed is False, "Missed 00:30 PDT submission on fall-back day!"
    monkeypatch.setattr(db_mod.DatabaseManager, "_instance", None)


def test_f1_zero_daily_application_limit_blocks_and_logs_exact_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH (F1e): daily_application_limit=0 means zero allowed and logs the exact line."""
    from auto_apply.application.agent.orchestrator import AgentOrchestrator
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.models.session_plan import SessionExecutionMode, SessionPlan
    from auto_apply.domain.vetting import throttling_filter as tf_mod

    zone = _USPacificDSTZone()
    now_utc = datetime(2026, 12, 6, 22, 0, 0, tzinfo=timezone.utc)
    expected_iso = "2026-12-06T08:00:00+00:00"
    expected_msg = (
        f"Daily application limit reached | applied_today=0 "
        f"daily_application_limit=0 local_midnight_utc={expected_iso}"
    )

    fake_repo = SimpleNamespace(
        count_applications_since=lambda _since: 0,
        count_applications_for_company=lambda _c: 0,
        get_last_applied_date=lambda _c: None,
        get_company_mandate_cooldown=lambda _c: 0,
        was_applied=lambda _u: False,
        mark_applied=lambda _j, _s: None,
    )
    profile = UserProfile.model_validate(_minimal_profile_dict())
    filt = tf_mod.ThrottlingFilter(
        profile,
        fake_repo,  # type: ignore[arg-type]
        cooldown_days_default=180,
        daily_application_limit=0,
        max_applications_per_company=3,
        clock=lambda: now_utc,
        local_zone=zone,
    )

    with caplog.at_level(logging.INFO):
        passed, _ = filt.check(
            Job(title="SWE", company="ZeroCo", url="https://example.com/z1", source="test")
        )
    assert passed is False
    assert any(r.message == expected_msg for r in caplog.records), [
        r.message for r in caplog.records
    ]

    caplog.clear()
    orch = AgentOrchestrator.__new__(AgentOrchestrator)
    orch.session_plan = SessionPlan(
        session_id="zero-daily",
        execution_mode=SessionExecutionMode.FULL_PIPELINE,
        daily_application_limit=0,
        max_applications_per_session=25,
    )
    orch.db = fake_repo  # type: ignore[assignment]
    assert hasattr(orch, "_daily_cap_reached"), "_daily_cap_reached missing on AgentOrchestrator"
    with caplog.at_level(logging.INFO):
        blocked = orch._daily_cap_reached(clock=lambda: now_utc, local_zone=zone)
    assert blocked is True
    assert any(r.message == expected_msg for r in caplog.records), [
        r.message for r in caplog.records
    ]


def test_f1_zero_and_reached_session_cap_blocks_and_logs_exact_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH (F1f): max_applications_per_session=0 propagates through settings,
    halts _process_batch, and logs the exact pinned session-limit line."""
    from auto_apply.application.agent.orchestrator import AgentOrchestrator
    from auto_apply.application.agent.state_machine import AgentState, StateMachine
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.models.session_plan import SessionExecutionMode, SessionPlan
    from auto_apply.domain.models.timing import BehaviorParameters
    from auto_apply.infrastructure import registry as reg_mod

    profile = UserProfile.model_validate(_minimal_profile_dict())
    profile.app_config.max_applications_per_session = 0
    merged = reg_mod.CapabilitiesRegistry._merge_config(
        runtime_defaults=dict(reg_mod._RUNTIME_DEFAULTS),
        user_settings=profile.settings,
        admin_policy=None,
        is_low_resource=False,
    )
    plan = SessionPlan.from_config(
        session_id="zero-sess",
        config=merged,
        behavior=BehaviorParameters.from_config(merged),
    )
    assert plan.max_applications_per_session == 0

    wf = MagicMock()
    orch = AgentOrchestrator.__new__(AgentOrchestrator)
    orch.session_plan = plan
    orch.state_machine = StateMachine(initial_state=AgentState.RUNNING)
    orch._workflows = {"ApplicationsWorkflow": wf}
    orch.context = MagicMock()
    orch.context.stats.applications_submitted = 0
    orch.db = SimpleNamespace(count_applications_since=lambda _s: 0)  # type: ignore[assignment]
    orch.running = True

    job = Job(title="SWE", company="BatchCo", url="https://example.com/b1", source="test")
    with caplog.at_level(logging.INFO):
        orch._process_batch("batchco", [job], MagicMock())

    wf.run.assert_not_called()
    expected = "Session application limit reached | applied_this_session=0 max_applications_per_session=0"
    assert any(r.message == expected for r in caplog.records), [
        r.message for r in caplog.records
    ]


# ── 11 & 12: F4 Dead YAML Key Lookups ───────────────────────────────────────


def test_f4_applications_workflow_honours_company_batch_threshold() -> None:
    """TEETH (F4a): ApplicationsWorkflow reads top-level company_batch_threshold."""
    from auto_apply.application.services.data_processing.submit_intent_journal import (
        SubmitIntentJournal,
    )
    from auto_apply.application.workflows.applications_workflow import (
        ApplicationsWorkflow,
    )
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.models.session_plan import SessionPlan

    profile = UserProfile.model_validate(_minimal_profile_dict())
    journal = MagicMock(spec=SubmitIntentJournal)
    wf = ApplicationsWorkflow(
        profile=profile,
        browser=None,
        perception_port=None,
        interaction_port=None,
        webpage_analyzer=None,
        field_classifier=None,
        semantic_filler=None,
        text_matcher=None,
        file_handler=None,
        interruption_handler=None,
        dom_observer=None,
        ats_registry=None,
        job_repo=MagicMock(),
        task_queue=MagicMock(),
        event_bus=MagicMock(),
        interrupt_policy=MagicMock(),
        config={"company_batch_threshold": 7, "applications": {}},
        plan=SessionPlan(session_id="f4-test"),
        submit_journal=journal,
    )
    assert wf.batch_scheduler._batch_threshold == 7


def test_f4_page_action_context_honours_applications_micro_delay_peak_ms() -> None:
    """TEETH (F4b): PageActionContext reads applications.micro_delay_peak_ms."""
    from auto_apply.application.services.page_action.state import PageActionContext
    from auto_apply.infrastructure import registry as reg_mod

    default_ctx = PageActionContext(
        browser=MagicMock(),
        cfg=dict(reg_mod._RUNTIME_DEFAULTS),
        rng=None,
        pointer_rng=None,
        wheel_rng=None,
        readiness=None,
    )
    assert default_ctx.micro_peak_ms == 30.0

    custom_cfg = dict(reg_mod._RUNTIME_DEFAULTS)
    custom_apps = dict(custom_cfg["applications"])
    custom_apps["micro_delay_peak_ms"] = 42
    custom_cfg["applications"] = custom_apps
    custom_ctx = PageActionContext(
        browser=MagicMock(),
        cfg=custom_cfg,
        rng=None,
        pointer_rng=None,
        wheel_rng=None,
        readiness=None,
    )
    assert custom_ctx.micro_peak_ms == 42.0


# ── 13, 14 & 15: SpaCy-Independent Blocked Lists & Exact Log Lines ──────────


def _spacy_free_discovery_workflow(profile: Any) -> Any:
    from auto_apply.application.workflows.discovery_workflow import DiscoveryWorkflow

    no_spacy_matcher = SimpleNamespace(
        extract_entities=lambda _text: {
            "skills": [],
            "locations": [],
            "organizations": [],
            "experience_years": [],
        }
    )
    return DiscoveryWorkflow(
        profile=profile,
        providers=[],
        task_queue=MagicMock(),
        event_bus=MagicMock(),
        dedup=MagicMock(),
        text_matcher=no_spacy_matcher,
    )


def test_blocklist_companies_filters_without_spacy_and_logs_exact_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH: blocked_companies filters deterministically without SpaCy in both
    DiscoveryWorkflow and CompanyBlacklistFilter and logs the exact line."""
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.vetting.logic_filters import CompanyBlacklistFilter

    profile = UserProfile.model_validate(_minimal_profile_dict())
    profile.search_preferences.blocked_companies = ["AcmeBlockedTest"]
    job = Job(
        title="Software Engineer",
        company="AcmeBlockedTest",
        location="Remote",
        url="https://example.com/acme",
        source="bing",
    )

    wf = _spacy_free_discovery_workflow(profile)
    with caplog.at_level(logging.INFO):
        kept = wf._prefilter_with_spacy([job])
    assert kept == []
    expected = "Blocked by profile blocklist | field=blocked_companies match=AcmeBlockedTest"
    assert any(r.message == expected for r in caplog.records), [
        r.message for r in caplog.records
    ]

    caplog.clear()
    with caplog.at_level(logging.INFO):
        passed, _ = CompanyBlacklistFilter(profile).filter(job)
    assert passed is False
    assert any(r.message == expected for r in caplog.records), [
        r.message for r in caplog.records
    ]


def test_blocklist_locations_filters_without_spacy_and_logs_exact_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH: blocked_locations filters deterministically without SpaCy in both
    DiscoveryWorkflow and LocationLogicFilter and logs the exact line."""
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.vetting.logic_filters import LocationLogicFilter

    profile = UserProfile.model_validate(_minimal_profile_dict())
    profile.search_preferences.preferred_locations = []
    profile.search_preferences.blocked_locations = ["Atlantis, ZZ"]
    job = Job(
        title="Software Engineer",
        company="Oceanic Labs",
        location="Atlantis, ZZ",
        url="https://example.com/atlantis",
        source="bing",
    )

    wf = _spacy_free_discovery_workflow(profile)
    with caplog.at_level(logging.INFO):
        kept = wf._prefilter_with_spacy([job])
    assert kept == []
    expected = "Blocked by profile blocklist | field=blocked_locations match=Atlantis, ZZ"
    assert any(r.message == expected for r in caplog.records), [
        r.message for r in caplog.records
    ]

    caplog.clear()
    with caplog.at_level(logging.INFO):
        passed, _ = LocationLogicFilter(profile).filter(job)
    assert passed is False
    assert any(r.message == expected for r in caplog.records), [
        r.message for r in caplog.records
    ]


def test_blocklist_job_titles_filters_without_spacy_and_logs_exact_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH: blocked_job_titles filters deterministically without SpaCy in both
    DiscoveryWorkflow and TitleLogicFilter and logs the exact line."""
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.vetting.logic_filters import TitleLogicFilter

    profile = UserProfile.model_validate(_minimal_profile_dict())
    profile.search_preferences.desired_job_titles = ["Software Engineer"]
    profile.search_preferences.blocked_job_titles = ["Staff Software Engineer"]
    job = Job(
        title="Staff Software Engineer",
        company="ValidCo",
        location="Remote",
        url="https://example.com/staff",
        source="bing",
    )

    wf = _spacy_free_discovery_workflow(profile)
    with caplog.at_level(logging.INFO):
        kept = wf._prefilter_with_spacy([job])
    assert kept == []
    expected = (
        "Blocked by profile blocklist | field=blocked_job_titles match=Staff Software Engineer"
    )
    assert any(r.message == expected for r in caplog.records), [
        r.message for r in caplog.records
    ]

    caplog.clear()
    with caplog.at_level(logging.INFO):
        passed, _ = TitleLogicFilter(profile).filter(job)
    assert passed is False
    assert any(r.message == expected for r in caplog.records), [
        r.message for r in caplog.records
    ]


# ── 16–19: L-4, L-2, L-3 & L-10 UI / State Defects ──────────────────────────


def test_l4_state_machine_allows_idle_to_error_recovery() -> None:
    """TEETH (L-4): IDLE -> ERROR_RECOVERY is a valid FSM transition."""
    from auto_apply.application.agent.state_machine import AgentState, StateMachine

    sm = StateMachine(initial_state=AgentState.IDLE)
    assert sm.transition_to(AgentState.ERROR_RECOVERY, triggered_by="browser_unhealthy") is True
    assert sm.current_state == AgentState.ERROR_RECOVERY


def test_l2_onboarding_profile_builder_stores_portable_resume_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH (L-2): _build_profile_from_onboarding converts resume_path via make_portable_path."""
    from auto_apply.adapters.primary.gui.app import _build_profile_from_onboarding
    from auto_apply.domain import config as config_mod

    fake_profiles = tmp_path / "profiles"
    resume_file = fake_profiles / "docs" / "ada_cv.pdf"
    resume_file.parent.mkdir(parents=True)
    resume_file.write_bytes(b"%PDF-1.4\n")
    monkeypatch.setattr(config_mod, "PROFILES_DIR", fake_profiles)

    values = {
        "profile_name": "ada_portable",
        "personal_info.first_name": "Ada",
        "personal_info.last_name": "Quill",
        "personal_info.email": "ada@example.org",
        "personal_info.phone_number": "555-0100",
        "personal_info.street_address": "10 Way",
        "personal_info.city": "Seattle",
        "personal_info.state": "WA",
        "personal_info.zip_code": "98101",
        "personal_info.resume_path": str(resume_file),
        "career_summary": "Engineer building reliable local software systems.",
        "search_preferences.desired_job_titles": "Software Engineer",
    }
    profile = _build_profile_from_onboarding(
        values,
        {"has_work_authorization": True, "requires_sponsorship": False},
    )
    assert profile.personal_info.resume_path == "docs/ada_cv.pdf"


def test_l3_onboarding_warns_when_resume_path_is_blank() -> None:
    """TEETH (L-3): Blank onboarding resume triggers confirmation warning before save."""
    from auto_apply.adapters.primary.gui import app as app_mod

    assert hasattr(app_mod, "_confirm_onboarding_resume"), (
        "_confirm_onboarding_resume helper missing in gui/app.py"
    )
    prompts: list[tuple[str, str]] = []

    def _decline(title: str, message: str) -> bool:
        prompts.append((title, message))
        return False

    assert app_mod._confirm_onboarding_resume("", confirm_fn=_decline) is False
    assert len(prompts) == 1
    assert "resume" in prompts[0][1].lower() or "résumé" in prompts[0][1].lower()

    # Non-empty resume path never prompts.
    prompts.clear()
    assert app_mod._confirm_onboarding_resume("docs/cv.pdf", confirm_fn=_decline) is True
    assert prompts == []


def test_l10_profile_export_defaults_outside_repo_and_warns_plaintext(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH (L-10): _export_profile_dialog defaults initialdir to USER_DATA_DIR / 'exports'
    and warns plainly before writing unencrypted plaintext personal identity data."""
    from auto_apply.adapters.primary.gui import app as app_mod
    from auto_apply.domain.models.profile import UserProfile
    from auto_apply.domain.ports.profile_repository_port import ProfileRepositoryPort

    fake_data_dir = tmp_path / "dev_data"
    monkeypatch.setattr(app_mod, "USER_DATA_DIR", fake_data_dir, raising=False)

    askdir_kwargs: list[dict[str, Any]] = []
    warnings_shown: list[tuple[str, str]] = []
    infos_shown: list[tuple[str, str]] = []
    exported_to: list[Path] = []

    def _fake_askdirectory(**kwargs: Any) -> str:
        askdir_kwargs.append(kwargs)
        return str(fake_data_dir / "exports")

    def _decline_okcancel(title: str, msg: str, **_kw: Any) -> bool:
        warnings_shown.append((title, msg))
        return False

    def _accept_okcancel(title: str, msg: str, **_kw: Any) -> bool:
        warnings_shown.append((title, msg))
        return True

    def _fake_showinfo(title: str, msg: str, **_kw: Any) -> None:
        infos_shown.append((title, msg))

    def _fake_export_profile(_name: str, dest: Path) -> Path:
        exported_to.append(dest)
        return dest / "out.json"

    monkeypatch.setattr(app_mod.filedialog, "askdirectory", _fake_askdirectory)
    monkeypatch.setattr(app_mod.messagebox, "askokcancel", _decline_okcancel)
    monkeypatch.setattr(app_mod.messagebox, "showinfo", _fake_showinfo)

    profile = UserProfile.model_validate(_minimal_profile_dict())

    class _ExportStandInRepo:
        storage_dir: Path = fake_data_dir / "profiles"

        def list_profiles(self) -> list[str]:
            return [profile.profile_name]

        def load_profile(self, name_or_path: str) -> UserProfile | None:
            return profile if name_or_path == profile.profile_name else None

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
            return _fake_export_profile(name, destination_dir)

        def delete_profile(self, name: str) -> bool:
            _ = name
            return False

    fake_repo = _ExportStandInRepo()
    assert isinstance(fake_repo, ProfileRepositoryPort)

    app_instance = app_mod.AutoApplyApp.__new__(app_mod.AutoApplyApp)
    app_instance._repo = fake_repo
    app_instance.controller = None
    app_instance.profile = profile

    # 1. Declining the plaintext warning aborts before export_profile is called.
    app_instance._export_profile_dialog()
    assert askdir_kwargs and Path(askdir_kwargs[0].get("initialdir", "")) == fake_data_dir / "exports"
    assert len(warnings_shown) == 1
    assert "unencrypted plaintext" in warnings_shown[0][1].lower()
    assert "personal" in warnings_shown[0][1].lower()
    assert exported_to == []

    # 2. Confirming writes plaintext JSON and does NOT frame it as "no password needed".
    monkeypatch.setattr(app_mod.messagebox, "askokcancel", _accept_okcancel)
    app_instance._export_profile_dialog()
    assert exported_to == [fake_data_dir / "exports"]
    assert infos_shown
    assert "no password needed" not in infos_shown[0][1].lower()
    assert "unencrypted plaintext" in infos_shown[0][1].lower()


# ── 20: B5, A9 & R12 Truth-in-Docs Synchronization ──────────────────────────


def test_b5_a9_r12_vault_env_removed_and_docs_match_verified_status() -> None:
    """TEETH (B5, A9, R12): AA_VAULT_PASSWORD removed from main.py; CITATION.cff,
    DISCLAIMER.md, ETHICS.md, STATUS.md, and test_architecture.py match reality."""
    main_src = (_SRC_DIR / "main.py").read_text(encoding="utf-8")
    assert "AA_VAULT_PASSWORD" not in main_src

    citation_txt = (_REPO_ROOT / "CITATION.cff").read_text(encoding="utf-8")
    disclaimer_txt = (_REPO_ROOT / "DISCLAIMER.md").read_text(encoding="utf-8")
    ethics_txt = (_PKG_DIR / "docs" / "ETHICS.md").read_text(encoding="utf-8")
    status_txt = (_PKG_DIR / "docs" / "STATUS.md").read_text(encoding="utf-8")
    arch_test_txt = (_TESTS_DIR / "test_architecture.py").read_text(encoding="utf-8")

    assert "has not yet completed an end-to-end application" not in citation_txt
    assert "Workable" in citation_txt
    assert "never successfully" not in disclaimer_txt
    assert "Workable" in disclaimer_txt

    assert "https://github.com/Liebmann5/AA" in ethics_txt
    assert "https://codeberg.org/Liebmann5/AutoApply" in ethics_txt

    for defect_id in ("L-1", "L-2", "L-3", "L-4", "L-6", "L-10"):
        assert f"~~{defect_id}~~" in status_txt, f"{defect_id} not marked fixed in STATUS.md"

    assert "expected to FAIL" not in arch_test_txt
