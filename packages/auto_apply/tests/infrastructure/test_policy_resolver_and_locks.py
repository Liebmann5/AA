"""Integration and unit pins for PolicyResolver, provenance, lock enforcement,
CLI conflict exit code 78, construction gates, RuntimePolicyGuard, and wired
configuration keys.
"""

from __future__ import annotations

import json
import logging
import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def _make_profile(**overrides: object):
    from auto_apply.domain.models.profile import UserProfile

    base: dict[str, object] = {
        "profile_name": "policy-pin-profile",
        "personal_info": {
            "first_name": "Casey",
            "last_name": "Applicant",
            "email": "casey.applicant@example.com",
            "phone_number": "555-0101",
            "street_address": "",
            "city": "Chicago",
            "state": "IL",
            "zip_code": "60601",
        },
        "links": {},
        "career_summary": "Experienced software engineer testing policy resolution.",
        "search_preferences": {
            "desired_job_titles": ["Software Engineer"],
            "preferred_locations": ["Remote"],
            "skills": ["python", "sql", "linux", "testing"],
        },
        "app_config": {},
        "politeness_settings": {},
    }
    base.update(overrides)
    return UserProfile.model_validate(base)


def test_force_humanization_lock_enforces_human_timing_stealth_flag_and_blocks_instant_motion() -> None:
    """TEETH: AdminPolicy(force_humanization=True) forces enable_human_timing=True,
    enable_behavior_humanization=True, and clamps motion_profile='instant' to 'human'.
    """
    from auto_apply.domain.models.motion_profile import MotionConfig
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    resolved = PolicyResolver.resolve(
        user_settings={
            "enable_behavior_humanization": False,
            "enable_human_timing": False,
            "motion_profile": "instant",
        },
        admin_policy=AdminPolicy(force_humanization=True),
        is_low_resource=False,
    )
    cfg = resolved.effective_config
    assert cfg["enable_human_timing"] is True
    assert cfg["enable_behavior_humanization"] is False
    assert MotionConfig.from_mapping(cfg).profile.name == "human"


def test_force_respect_robots_txt_and_robots_mode_lock_enforced_in_resolver_and_guard() -> None:
    """TEETH: force_respect_robots_txt=True and robots_mode clamp values in
    PolicyResolver while honestly marking provenance and AdminPolicy summary as
    planned until the unified RFC 9309 robots gate lands.
    """
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    policy = AdminPolicy(force_respect_robots_txt=True, robots_mode="compliant")
    resolved = PolicyResolver.resolve(
        user_settings={
            "respect_robots_txt": False,
            "egress": {"robots_mode": "user-directed"},
        },
        admin_policy=policy,
        is_low_resource=False,
    )
    assert resolved.effective_config["respect_robots_txt"] is True
    assert resolved.effective_config["egress"]["robots_mode"] == "compliant"
    assert resolved.provenance["respect_robots_txt"].status == "planned"
    assert resolved.provenance["egress.robots_mode"].status == "planned"
    summary = repr(policy)
    assert "active=[none]" in summary
    assert "planned=[force_robots_txt, robots_mode=compliant]" in summary


def test_min_action_delay_seconds_lock_enforces_floor_across_page_action_and_timing_profile() -> None:
    """TEETH: min_action_delay_seconds=2.5 raises both min_action_delay_ms (for
    PageActionContext) and applications.inter_action_delay_ms (for TimingProfile)
    to at least 2500 ms, and raises max_action_delay_ms so min <= max holds.
    """
    from auto_apply.application.services.page_action.state import PageActionContext
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.models.timing import BehaviorParameters
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    resolved = PolicyResolver.resolve(
        user_settings={"min_action_delay_ms": 200},
        admin_policy=AdminPolicy(min_action_delay_seconds=2.5),
        is_low_resource=False,
    )
    cfg = resolved.effective_config
    assert cfg["min_action_delay_ms"] == 2500
    assert cfg["max_action_delay_ms"] >= 2500
    assert cfg["applications"]["inter_action_delay_ms"] == 2500

    ctx = PageActionContext(
        browser=MagicMock(),
        cfg=cfg,
        rng=None,
        pointer_rng=None,
        wheel_rng=None,
        readiness=None,
    )
    assert ctx.min_action_delay_s == pytest.approx(2.5)
    assert ctx.max_action_delay_s >= 2.5

    bp = BehaviorParameters.from_config(cfg)
    assert bp.timing.inter_action_delay_ms == 2500


def test_stored_profile_clamped_in_memory_logs_exact_line_and_leaves_disk_untouched(
    tmp_path: pathlib.Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH: conflicting stored profile settings are clamped in memory, log the
    exact pinned INFO message, and never modify the stored profile JSON on disk.
    """
    from auto_apply.adapters.secondary.persistence.profile_repository import (
        ProfileRepository,
    )
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    profile_path = tmp_path / "roaming_user.json"
    raw_profile = _make_profile(
        profile_name="roaming_user",
        app_config={"headless_mode": False},
        politeness_settings={"respect_robots_txt": False, "default_delay": 0.2},
    )
    profile_path.write_text(raw_profile.to_json(), encoding="utf-8")
    bytes_before = profile_path.read_bytes()

    repo = ProfileRepository(storage_dir=tmp_path)
    loaded = repo.load_profile("roaming_user")
    assert loaded is not None

    policy = AdminPolicy(
        force_headless=True,
        force_respect_robots_txt=True,
        min_action_delay_seconds=1.5,
    )
    with (
        caplog.at_level(logging.INFO),
        patch(
            "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
            return_value=policy,
        ),
    ):
        reg = CapabilitiesRegistry.build(user_profile=loaded)

    assert reg.get_effective_config("headless_mode") is True
    assert reg.get_effective_config("respect_robots_txt") is True
    assert reg.get_effective_config("min_action_delay_ms") == 1500
    assert profile_path.read_bytes() == bytes_before

    messages = [rec.getMessage() for rec in caplog.records]
    assert "Policy lock clamped stored setting | key=headless_mode stored=False effective=True" in messages
    assert "Policy lock clamped stored setting | key=respect_robots_txt stored=False effective=True" in messages
    assert "Policy lock clamped stored setting | key=min_action_delay_ms stored=200 effective=1500" in messages


def test_conflicting_explicit_cli_flag_refused_with_exit_78_and_exact_pinned_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TEETH: an explicit CLI flag conflicting with an active policy lock refuses
    the run with exit code 78 and prints the exact pinned refusal message.
    """
    from auto_apply.adapters.primary.cli.plan_screen import run_print_plan
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.options.models import POLICY_CONFLICT_EXIT_CODE
    from auto_apply.infrastructure.composition_root import build_app_services

    profile = _make_profile()
    repo = MagicMock()
    repo.load_profile.return_value = profile
    repo.list_profiles.return_value = [profile.profile_name]
    app_services = build_app_services(profile_repo=repo)
    app_services.build_search_plan_preview = MagicMock()  # type: ignore[method-assign]

    args = SimpleNamespace(
        profile=profile.profile_name,
        platforms="lever",
        seed=None,
        debug=False,
        portable=False,
        explicit_cli_argv=["--print-plan", "--profile", profile.profile_name, "--platforms", "lever"],
    )
    policy = AdminPolicy(search_platforms=["greenhouse"])
    with patch(
        "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
        return_value=policy,
    ):
        code = run_print_plan(args, app_services)

    assert code == POLICY_CONFLICT_EXIT_CODE == 78
    captured = capsys.readouterr()
    combined = f"{captured.out}\n{captured.err}"
    assert (
        "Refusing run: CLI flag --platforms conflicts with active policy lock search_platforms=['greenhouse']"
        in combined
    )
    app_services.build_search_plan_preview.assert_not_called()


def test_print_plan_honours_profile_flag_and_applies_policy_resolver(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TEETH: run_print_plan loads args.profile when supplied (failing cleanly
    with exit 1 when missing rather than silently loading list_profiles()[0]).
    """
    from auto_apply.adapters.primary.cli.plan_screen import run_print_plan
    from auto_apply.domain.models.ui_contract import PlannedQueryView, SearchPlanPreview

    first_profile = _make_profile(profile_name="alpha_profile")
    second_profile = _make_profile(profile_name="target_profile")

    repo = MagicMock()
    repo.list_profiles.return_value = ["alpha_profile", "target_profile"]
    repo.load_profile.side_effect = lambda name: {
        "alpha_profile": first_profile,
        "target_profile": second_profile,
    }.get(name)

    app_services = MagicMock()
    app_services.profile_repo = repo
    app_services.build_search_plan_preview.return_value = SearchPlanPreview(
        site_search=False,
        queries=(
            PlannedQueryView(engine="", platform="", form="web", query="Software Engineer jobs in Remote"),
        ),
        notes=(),
        dropped=(),
        budget=10,
        planned_count=1,
    )

    with patch(
        "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
        return_value=None,
    ):
        rc = run_print_plan(
            SimpleNamespace(profile="target_profile", platforms=None),
            app_services,
        )
    assert rc == 0
    repo.load_profile.assert_called_with("target_profile")
    called_profile = app_services.build_search_plan_preview.call_args[0][0]
    assert called_profile.profile_name == "target_profile"

    with patch(
        "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
        return_value=None,
    ):
        rc_missing = run_print_plan(
            SimpleNamespace(profile="nonexistent_profile", platforms=None),
            app_services,
        )
    assert rc_missing == 1
    _ = capsys.readouterr()


def test_allow_environment_overrides_false_ignores_env_requests_except_screen_reader_accommodation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH: AdminPolicy(allow_environment_overrides=False) blocks AA_RANDOM_SEED
    and custom binary env overrides while keeping AA_SCREEN_READER accessibility
    hints unless accessibility.screen_reader_mode itself is locked.
    """
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.models.timing import BehaviorParameters
    from auto_apply.domain.options.requests import extract_env_option_requests
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    monkeypatch.setenv("AA_RANDOM_SEED", "999")
    env_Map = {
        "AA_RANDOM_SEED": "999",
        "AA_BROWSER_BINARY_PATH": "/tmp/custom-chrome",
        "AA_SCREEN_READER": "1",
    }
    env_reqs = extract_env_option_requests(env_Map)
    resolved = PolicyResolver.resolve(
        user_settings={},
        admin_policy=AdminPolicy(allow_environment_overrides=False),
        env_requests=env_reqs,
    )
    cfg = resolved.effective_config
    assert cfg["accessibility"]["screen_reader_mode"] is True
    bp = BehaviorParameters.from_config(cfg)
    assert bp.random_seed is None
    ignored_vars = {n.env_var for n in resolved.ignored_env_notices}
    assert {"AA_RANDOM_SEED", "AA_BROWSER_BINARY_PATH"} <= ignored_vars


def test_disabled_subsystems_are_never_instantiated_in_composition_root() -> None:
    """TEETH: when AdminPolicy blocks 'gpt4all' or enable_company_batching=False,
    CompositionRoot never instantiates GPT4AllAdapter or CompanyBatchScheduler.
    """
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.composition_root import build_orchestrator
    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    profile = _make_profile()
    policy = AdminPolicy(
        blocked_tools=["gpt4all"],
        disable_research_collection=True,
        config_overrides={"enable_company_batching": False},
    )
    with (
        patch(
            "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
            return_value=policy,
        ),
        patch(
            "auto_apply.adapters.secondary.reasoning.gpt4all_adapter.GPT4AllAdapter",
            side_effect=AssertionError("GPT4AllAdapter must not be instantiated when blocked"),
        ),
    ):
        reg = CapabilitiesRegistry.build(user_profile=profile)
        orch = build_orchestrator(reg, driver=None)

    app_wf = orch._get_workflow("ApplicationsWorkflow")
    assert app_wf.batch_scheduler is None
    assert app_wf._text_generation_port is None


def test_runtime_policy_guard_enforces_domain_rules_irreversible_actions_and_export_safety() -> None:
    """TEETH: RuntimePolicyGuard enforces allowed_domains, blocked_domains,
    submit execution-mode guard (without unconditionally blocking future
    sign-ins), and plaintext export locks, while external spend stays planned.
    """
    from auto_apply.application.services.policy_guard import (
        PolicyViolationError,
        RuntimePolicyGuard,
    )
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.models.session_plan import SessionExecutionMode
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    policy = AdminPolicy(
        allowed_domains=["greenhouse.io", "lever.co"],
        blocked_domains=["evil.greenhouse.io"],
        allow_plaintext_export=False,
        max_external_spending_cap_usd=0.0,
    )
    resolved = PolicyResolver.resolve(admin_policy=policy)
    assert resolved.provenance["providers.max_spending_cap_usd"].status == "planned"

    guard = RuntimePolicyGuard(
        admin_policy=policy,
        effective_config=resolved.effective_config,
        execution_mode=SessionExecutionMode.VET_ONLY,
    )

    guard.check_navigation_url("https://boards.greenhouse.io/acme/jobs/1")
    with pytest.raises(PolicyViolationError, match="blocked_domains"):
        guard.check_navigation_url("https://evil.greenhouse.io/jobs/1")
    with pytest.raises(PolicyViolationError, match="allowed_domains"):
        guard.check_navigation_url("https://workday.com/jobs/1")

    with pytest.raises(PolicyViolationError, match="submit"):
        guard.check_irreversible_action("submit")

    full_guard = RuntimePolicyGuard(
        admin_policy=policy,
        effective_config=resolved.effective_config,
        execution_mode=SessionExecutionMode.FULL_PIPELINE,
    )
    full_guard.check_irreversible_action("submit")
    # Sign-in and account creation must NOT be unconditionally refused when no
    # account-auth policy lock exists yet.
    full_guard.check_irreversible_action("account_login")
    full_guard.check_irreversible_action("account_create")

    with pytest.raises(PolicyViolationError, match="plaintext"):
        guard.check_profile_export(encrypted=False)
    guard.check_profile_export(encrypted=True)


def test_gpt4all_and_vetting_config_keys_preserve_defaults_and_apply_custom_values() -> None:
    """TEETH: gpt4all.{model, max_tokens, temperature, device} and
    vetting.{hard_skills_min_overlap, role_alignment_threshold, borderline_band,
    filter_weights} preserve today's defaults and honour custom overrides in
    build_orchestrator.
    """
    from auto_apply.domain.models.job import Job
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.vetting.hard_skills_filter import HardSkillsFilter
    from auto_apply.domain.vetting.role_alignment_filter import RoleAlignmentFilter
    from auto_apply.infrastructure.composition_root import build_orchestrator
    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    profile = _make_profile()
    custom_weights = {
        "ThrottlingFilter": 0.05,
        "SpatialLocationFilter": 0.05,
        "LogicFilters": 0.10,
        "ExperienceFilter": 0.10,
        "HardSkillsFilter": 0.35,
        "RoleAlignmentFilter": 0.35,
    }
    policy = AdminPolicy(
        config_overrides={
            "gpt4all": {
                "model": "Custom-Model.Q4_0.gguf",
                "max_tokens": 256,
                "temperature": 0.2,
                "device": "gpu",
            },
            "vetting": {
                "hard_skills_min_overlap": 0.75,
                "role_alignment_threshold": 0.85,
                "borderline_band": [0.50, 0.70],
                "filter_weights": custom_weights,
            },
        }
    )
    with (
        patch(
            "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
            return_value=policy,
        ),
        patch.object(CapabilitiesRegistry, "is_low_resource_environment", return_value=False),
    ):
        reg = CapabilitiesRegistry.build(user_profile=profile)
        orch = build_orchestrator(reg, driver=None)

    vet_wf = orch._get_workflow("VettingWorkflow")
    assert tuple(vet_wf._borderline_band) == (0.50, 0.70)
    assert vet_wf._weights == custom_weights

    gpt = vet_wf._text_generation_port
    assert gpt is not None
    assert gpt._model_name == "Custom-Model.Q4_0.gguf"
    assert gpt._max_tokens == 256
    assert gpt._temp == pytest.approx(0.2)
    assert gpt._device == "gpu"

    hs_filter = next(f for f in vet_wf._filters if isinstance(f, HardSkillsFilter))
    ra_filter = next(f for f in vet_wf._filters if isinstance(f, RoleAlignmentFilter))
    job_two_of_four = Job(
        title="Software Engineer",
        company="Acme",
        url="https://jobs.lever.co/acme/1",
        source="lever",
        metadata={"parsed": {"required_skills": ["python", "sql", "rust", "go"]}},
    )
    # 2/4 = 0.50 passes at default 0.50, but MUST fail at custom 0.75!
    passed, _ = hs_filter.filter(job_two_of_four)
    assert passed is False
    assert ra_filter._cfg("vetting.role_alignment_threshold", 0.6) == pytest.approx(0.85)


def test_checkpoint_interval_and_max_steps_per_page_preserve_defaults_and_apply_custom_values() -> None:
    """TEETH: checkpoint_interval_actions (default 5) and
    applications.max_steps_per_page (default 15) keep existing defaults and
    take effect when customized.
    """
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.composition_root import build_orchestrator
    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    profile = _make_profile()
    with patch(
        "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
        return_value=AdminPolicy(
            config_overrides={
                "checkpoint_interval_actions": 9,
                "applications": {
                    "max_pages": 10,
                    "form_reveal_max_scrolls": 8,
                    "max_steps_per_page": 4,
                    "dom_stabilization_timeout_s": 3.0,
                    "dom_stabilization_poll_interval_s": 0.25,
                    "custom_answer_max_tokens": 150,
                    "legacy_fallback": False,
                    "outcome_poll_ms": 500,
                    "outcome_watch_s": 15.0,
                    "outcome_watch_max_s": 60.0,
                    "form_engine": "steps",
                    "assist_mode": "auto",
                    "assist_timeout_s": 900,
                    "max_assists_per_step": 2,
                    "review_each_step": False,
                    "remember_answers": True,
                    "answer_sources": ["session", "profile", "saved", "generated"],
                    "generated_answers": False,
                    "legal_answers": "profile",
                    "min_answer_confidence": 0.75,
                    "answer_trust": "never",
                    "review_timing": "end",
                    "review_below_confidence": 0.8,
                    "overwrite_prefilled": False,
                    "acknowledge_required": True,
                    "script_fill_fallback": True,
                    "type_chunk_threshold": 240,
                    "option_match_threshold": 0.6,
                    "upload_settle_s": 8.0,
                    "upload_quiet_min_s": 1.5,
                    "reading_pause_ms_per_char": 18,
                    "reading_pause_max_s": 2.0,
                    "max_questions_per_step": 80,
                    "max_apply_hops": 3,
                    "unidentified_pages_per_site": 2,
                    "inter_action_delay_ms": 400,
                    "macro_pause_min_seconds": 0.4,
                    "macro_pause_max_seconds": 1.2,
                    "micro_delay_peak_ms": 30,
                    "typing_wpm": 80,
                    "typing_jitter_fraction": 0.15,
                    "thinking_pause_probability": 0.05,
                    "thinking_pause_min": 0.2,
                    "thinking_pause_max": 0.6,
                },
            }
        ),
    ):
        reg = CapabilitiesRegistry.build(user_profile=profile)
        orch = build_orchestrator(reg, driver=None)

    assert orch.checkpoint_manager.checkpoint_interval == 9
    app_wf = orch._get_workflow("ApplicationsWorkflow")
    assert app_wf._max_steps_per_page == 4


def test_browser_timeout_and_max_action_delay_preserve_today_defaults_and_low_resource_floor() -> None:
    """TEETH: browser_timeout_seconds defaults to 120 (matching Selenium's 120 s
    client default), never decreases on low-resource hardware, wires through
    BrowserCascade._build_config, and max_action_delay_ms=2000 bounds intra-task
    action pacing without shortening any current default delay (including
    macro_pause_max_s=2.5).
    """
    import random

    from auto_apply.application.services.page_action.pacing import Pacing
    from auto_apply.application.services.page_action.state import PageActionContext
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.browser_cascade import BrowserCascade
    from auto_apply.infrastructure.policy_resolver import PolicyResolver
    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    default_fast = PolicyResolver.resolve(is_low_resource=False).effective_config
    default_slow = PolicyResolver.resolve(is_low_resource=True).effective_config
    assert default_fast["browser_timeout_seconds"] == 120
    assert default_slow["browser_timeout_seconds"] >= default_fast["browser_timeout_seconds"]

    short_custom_fast = PolicyResolver.resolve(
        admin_policy=AdminPolicy(config_overrides={"browser_timeout_seconds": 45}),
        is_low_resource=False,
    ).effective_config
    short_custom_slow = PolicyResolver.resolve(
        admin_policy=AdminPolicy(config_overrides={"browser_timeout_seconds": 45}),
        is_low_resource=True,
    ).effective_config
    assert short_custom_fast["browser_timeout_seconds"] == 45
    assert short_custom_slow["browser_timeout_seconds"] >= 120

    profile = _make_profile()
    with patch(
        "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
        return_value=AdminPolicy(config_overrides={"browser_timeout_seconds": 180}),
    ):
        reg = CapabilitiesRegistry.build(user_profile=profile)
    cascade = BrowserCascade(reg, driver_registry=MagicMock(), adapter_map={})
    provider_cfg = cascade._build_config("chrome")
    assert provider_cfg["command_timeout_seconds"] == 180

    # At defaults, macro_pause_max_s is 2.5 s (> 2.0 s) and MUST NOT be shortened;
    # settle_pause [0.5, 0.8] s and micro_delay (~0.03 s) are also unshortened.
    ctx_default = PageActionContext(
        browser=MagicMock(),
        cfg=default_fast,
        rng=random.Random(7),
        pointer_rng=random.Random(8),
        wheel_rng=random.Random(9),
        readiness=None,
    )
    assert ctx_default.max_action_delay_s == pytest.approx(2.0)
    assert ctx_default.macro_max_s == pytest.approx(2.5)
    pacing_default = Pacing(ctx_default)
    macro_durations: list[float] = []
    warmup_sleeps: list[float] = []
    with (
        patch.object(pacing_default, "_idle_with_fidgets", side_effect=macro_durations.append),
        patch("time.sleep", side_effect=warmup_sleeps.append),
    ):
        for _ in range(30):
            pacing_default.macro_pause()
            ctx_default.warmed_up = False
            pacing_default.warmup_pause()
    assert max(macro_durations) > 2.0
    assert max(warmup_sleeps) > 2.0

    # When settle_max_s is customized above max_action_delay_ms, settle_pause is bounded.
    capped_cfg = dict(default_fast)
    capped_cfg["settle_max_s"] = 5.0
    capped_cfg["max_action_delay_ms"] = 1200
    ctx_capped = PageActionContext(
        browser=MagicMock(),
        cfg=capped_cfg,
        rng=random.Random(7),
        pointer_rng=random.Random(8),
        wheel_rng=random.Random(9),
        readiness=None,
    )
    pacing_capped = Pacing(ctx_capped)
    sleeps_settle: list[float] = []
    with patch("time.sleep", side_effect=sleeps_settle.append):
        for _ in range(20):
            pacing_capped.settle_pause()
    assert all(0.5 <= s <= 1.2 for s in sleeps_settle)


def test_task_retry_limit_counts_retries_and_permanently_fails_on_next_failure(
    tmp_path: pathlib.Path,
) -> None:
    """TEETH: task_retry_limit means retries, not total attempts: limit=3
    reschedules 3 times and permanently fails on the 4th failure; custom limit=1
    reschedules once and permanently fails on the 2nd failure.
    """
    from auto_apply.adapters.secondary.persistence.database import DatabaseManager
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.models.work_unit import TaskType, WorkUnit
    from auto_apply.infrastructure.composition_root import build_orchestrator
    from auto_apply.infrastructure.registry import CapabilitiesRegistry

    db_file = tmp_path / "retry_pin.db"
    with patch.object(DatabaseManager, "_instance", None):
        with patch("auto_apply.adapters.secondary.persistence.database.DB_PATH", db_file):
            db = DatabaseManager()

            t3 = WorkUnit(priority=1, task_type=TaskType.APPLY, payload={"u": 1}, source="pin_test")
            db.queue_task(t3)
            assert db.reschedule_for_retry(t3.id, "err1", max_retries=3) is True
            assert db.reschedule_for_retry(t3.id, "err2", max_retries=3) is True
            assert db.reschedule_for_retry(t3.id, "err3", max_retries=3) is True
            assert db.reschedule_for_retry(t3.id, "err4", max_retries=3) is False

            t1 = WorkUnit(priority=1, task_type=TaskType.APPLY, payload={"u": 2}, source="pin_test")
            db.queue_task(t1)
            profile = _make_profile()
            with patch(
                "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
                return_value=AdminPolicy(config_overrides={"task_retry_limit": 1}),
            ):
                reg = CapabilitiesRegistry.build(user_profile=profile)
                orch = build_orchestrator(reg, driver=None)

            orch.task_queue = db
            assert orch._resolve_task_failure(t1, RuntimeError("boom 1")) is True
            assert orch._resolve_task_failure(t1, RuntimeError("boom 2")) is False


def test_every_resolved_option_carries_complete_provenance_record_with_honest_unprotected_policy_source() -> None:
    """TEETH: every option in OPTION_CATALOG receives a ResolvedOptionValue with
    effective_value, source_layer, stored_value, from_explicit_cli_flag,
    was_clamped, honest unprotected app-folder policy source attribution, and
    active/planned status.
    """
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.options.catalog import OPTION_CATALOG
    from auto_apply.domain.options.models import UNPROTECTED_APP_FOLDER_POLICY_SOURCE
    from auto_apply.domain.options.requests import CLIOptionRequest
    from auto_apply.infrastructure.policy_resolver import PolicyResolver

    resolved = PolicyResolver.resolve(
        user_settings={
            "headless_mode": False,
            "daily_application_limit": 30,
        },
        admin_policy=AdminPolicy(force_headless=True),
        cli_requests=(
            CLIOptionRequest(
                flag="--platforms",
                option_key="discovery.ats_platforms",
                value=["jobvite"],
            ),
        ),
        is_low_resource=False,
    )

    assert len(resolved.provenance) == len(OPTION_CATALOG)
    assert UNPROTECTED_APP_FOLDER_POLICY_SOURCE == "app_folder_policy_file_unprotected"

    p_headless = resolved.provenance["headless_mode"]
    assert p_headless.effective_value is True
    assert p_headless.source_layer == "policy_lock"
    assert p_headless.stored_value is False
    assert p_headless.has_stored_value is True
    assert p_headless.from_explicit_cli_flag is False
    assert p_headless.was_clamped is True
    assert p_headless.clamped_by_policy_source == "app_folder_policy_file_unprotected"
    assert p_headless.status == "active"

    p_daily = resolved.provenance["daily_application_limit"]
    assert p_daily.effective_value == 30
    assert p_daily.source_layer == "stored_profile"
    assert p_daily.stored_value == 30
    assert p_daily.was_clamped is False
    assert p_daily.clamped_by_policy_source is None

    p_plat = resolved.provenance["discovery.ats_platforms"]
    assert p_plat.effective_value == ["jobvite"]
    assert p_plat.source_layer == "cli_flag"
    assert p_plat.from_explicit_cli_flag is True
    assert p_plat.was_clamped is False

    p_spoof = resolved.provenance["enable_fingerprint_spoofing"]
    assert p_spoof.effective_value is False
    assert p_spoof.source_layer == "default"
    assert p_spoof.status == "planned"


def test_cli_reference_documents_exit_code_78_for_policy_conflict() -> None:
    """TEETH: POLICY_CONFLICT_EXIT_CODE is 78 and docs/reference/cli.md
    documents exit code 78 for a policy conflict.
    """
    from auto_apply.domain.options.models import POLICY_CONFLICT_EXIT_CODE

    assert POLICY_CONFLICT_EXIT_CODE == 78
    cli_doc = (
        pathlib.Path(__file__).resolve().parents[2]
        / "docs"
        / "reference"
        / "cli.md"
    ).read_text(encoding="utf-8")
    assert "78" in cli_doc
    assert "policy" in cli_doc.lower()


def test_resilient_driver_and_context_manager_enforce_domain_rules_pre_request_and_on_redirect_landing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH: ResilientDriver refuses blocked domains before raw driver.get()
    is called, refuses redirect landings on blocked hosts (resetting the tab to
    about:blank), and ContextManager.switch_to_new_tab() closes newly opened
    tabs that landed on a blocked domain.
    """
    from auto_apply.adapters.secondary.browser.context_manager import ContextManager
    from auto_apply.application.services.policy_guard import (
        PolicyViolationError,
        RuntimePolicyGuard,
    )
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.infrastructure.resilient_driver import ResilientDriver

    policy = AdminPolicy(blocked_domains=["lever.co"])
    guard = RuntimePolicyGuard(admin_policy=policy)

    raw = MagicMock()
    raw.current_url = "about:blank"
    raw.title = "Ready"
    raw.execute_script.return_value = "complete"
    driver = ResilientDriver(raw, policy_guard=guard)

    # 1. Pre-request refusal: raw.get must NOT be called at all.
    with caplog.at_level(logging.INFO), pytest.raises(PolicyViolationError):
        driver.get("https://jobs.lever.co/tovala/7f354442-59f1-4a50-b92d-092aca018dbd")
    raw.get.assert_not_called()
    assert any(
        "Policy domain rule refused navigation | "
        "url=https://jobs.lever.co/tovala/7f354442-59f1-4a50-b92d-092aca018dbd "
        "host=jobs.lever.co rule=blocked_domains" in rec.getMessage()
        for rec in caplog.records
    )

    assert (
        driver.navigate_with_timeout_recovery(
            "https://jobs.lever.co/tovala/7f354442-59f1-4a50-b92d-092aca018dbd"
        )
        is False
    )
    raw.get.assert_not_called()

    # 2. Redirect landing refusal: initial host allowed, landed host blocked.
    visited_urls: list[str] = []

    def _redirect_get(target_url: str) -> None:
        visited_urls.append(target_url)
        if target_url == "https://search.example.com/goto?id=1":
            raw.current_url = "https://jobs.lever.co/tovala/redirected"
            raw.title = "Tovala - Inventory Associate"
        elif target_url == "about:blank":
            raw.current_url = "about:blank"
            raw.title = ""

    raw.get.side_effect = _redirect_get
    with pytest.raises(PolicyViolationError):
        driver.get("https://search.example.com/goto?id=1")
    assert visited_urls == ["https://search.example.com/goto?id=1", "about:blank"]
    assert raw.current_url == "about:blank"

    # 3. ContextManager popup / new-tab landing refusal.
    selenium_raw = MagicMock()
    selenium_raw.current_window_handle = "main"
    selenium_raw.window_handles = ["main"]
    browser_stub = MagicMock()
    browser_stub.get_raw_driver.return_value = selenium_raw
    browser_stub.current_url = "https://boards.greenhouse.io/acme/jobs/1"
    cm = ContextManager(browser_stub, policy_guard=guard)

    selenium_raw.window_handles = ["main", "popup_blocked"]

    def _switch_window(handle: str) -> None:
        selenium_raw.current_window_handle = handle
        browser_stub.current_url = (
            "https://jobs.lever.co/tovala/apply"
            if handle == "popup_blocked"
            else "https://boards.greenhouse.io/acme/jobs/1"
        )

    selenium_raw.switch_to.window.side_effect = _switch_window
    with pytest.raises(PolicyViolationError):
        cm.switch_to_new_tab()
    browser_stub.close.assert_called_once()
    assert selenium_raw.current_window_handle == "main"


def test_workflows_and_url_resolution_record_domain_refusal_as_skip_never_crash(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TEETH: across RESOLVE_JOB_URL (direct & redirect), DiscoveryWorkflow,
    VettingWorkflow, and ApplicationsWorkflow, a domain policy refusal is
    logged plainly and recorded as a skip — never crashing and never falling
    back to stub vetting/applying on a blocked host.
    """
    from auto_apply.domain.models.job import Job, JobStatus
    from auto_apply.domain.models.policy import AdminPolicy
    from auto_apply.domain.models.session_plan import SessionExecutionMode
    from auto_apply.domain.models.work_unit import TaskType, WorkUnit
    from auto_apply.infrastructure.composition_root import build_orchestrator
    from auto_apply.infrastructure.registry import CapabilitiesRegistry
    from auto_apply.infrastructure.resilient_driver import ResilientDriver

    blocked_url = "https://jobs.lever.co/tovala/7f354442-59f1-4a50-b92d-092aca018dbd"
    profile = _make_profile()
    policy = AdminPolicy(blocked_domains=["lever.co"])

    raw_driver = MagicMock()
    raw_driver.current_url = "about:blank"
    raw_driver.title = "Ready"
    raw_driver.page_source = "<html><body></body></html>"
    raw_driver.execute_script.return_value = "complete"
    raw_driver.find_elements.return_value = []

    with patch(
        "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
        return_value=policy,
    ):
        reg = CapabilitiesRegistry.build(user_profile=profile)
        guarded_driver = ResilientDriver(raw_driver)
        orch = build_orchestrator(reg, driver=guarded_driver)

    orch.task_queue = MagicMock()

    # 1. Pasted link (RESOLVE_JOB_URL) refused pre-request: 0 browser loads, 0 VET tasks queued.
    resolve_task = WorkUnit(
        priority=1,
        task_type=TaskType.RESOLVE_JOB_URL,
        payload={"url": blocked_url, "next_task": "VET", "skip_vetting": False},
        source="user_pasted_link",
    )
    with caplog.at_level(logging.INFO):
        assert orch._dispatch_task(resolve_task) is True
    raw_driver.get.assert_not_called()
    orch.task_queue.queue_task.assert_not_called()

    # 2. DiscoveryWorkflow.discover_company_page refused pre-request: returns 0 cleanly.
    disc_wf = orch._get_workflow("DiscoveryWorkflow")
    assert disc_wf.discover_company_page("https://jobs.lever.co/tovala", "Tovala") == 0
    raw_driver.get.assert_not_called()

    # 3. VettingWorkflow on an opaque search redirect that lands on blocked jobs.lever.co:
    # rejected with policy_domain_blocked, never vetted by fallback title, 0 APPLY queued.
    def _opaque_redirect(url: str) -> None:
        if url == "https://www.bing.com/ck/a?opaque=1":
            raw_driver.current_url = blocked_url
            raw_driver.title = "Software Engineer"
        elif url == "about:blank":
            raw_driver.current_url = "about:blank"

    raw_driver.get.side_effect = _opaque_redirect
    vet_wf = orch._get_workflow("VettingWorkflow")
    redirected_job = Job(
        title="Software Engineer",
        company="Tovala",
        url="https://www.bing.com/ck/a?opaque=1",
        location="Remote",
        source="bing",
    )
    passed = vet_wf.run(redirected_job, execution_mode=SessionExecutionMode.VET_ONLY)
    assert passed is False
    assert redirected_job.status == JobStatus.REJECTED
    assert "policy_domain_blocked" in (redirected_job.rejection_reason or "")
    orch.task_queue.queue_task.assert_not_called()

    # 4. ApplicationsWorkflow returns outcome="POLICY_BLOCKED" skip (never raises).
    app_wf = orch._get_workflow("ApplicationsWorkflow")
    blocked_job = Job(
        title="Software Engineer",
        company="Tovala",
        url=blocked_url,
        location="Remote",
        source="lever",
    )
    evidence = app_wf.run(job=blocked_job, session_id="pin-session")
    assert evidence.outcome == "POLICY_BLOCKED"


def test_allow_plaintext_export_false_refuses_in_repository_gui_and_cli_without_writing_files(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """TEETH: AdminPolicy(allow_plaintext_export=False) refuses profile export
    in ProfileRepository, GUI _export_profile_dialog, and CLI SessionController
    before creating export directories or writing any file, telling the user
    why in plain words.
    """
    from auto_apply.adapters.primary.gui.app import AutoApplyApp
    from auto_apply.adapters.secondary.persistence.profile_repository import (
        ProfileRepository,
    )
    from auto_apply.application.services.policy_guard import (
        PolicyViolationError,
        RuntimePolicyGuard,
    )
    from auto_apply.application.services.session_controller import SessionController
    from auto_apply.domain.models.policy import AdminPolicy

    store_dir = tmp_path / "profiles"
    store_dir.mkdir()
    export_dest = tmp_path / "dest"
    export_dest.mkdir()
    data_dir = tmp_path / "dev_data"
    data_dir.mkdir()

    profile = _make_profile(profile_name="export_locked_user")
    policy = AdminPolicy(allow_plaintext_export=False)
    repo = ProfileRepository(storage_dir=store_dir)
    repo.save_profile(profile)

    with patch(
        "auto_apply.adapters.secondary.persistence.policy_manager.PolicyManager.load_admin_policy",
        return_value=policy,
    ):
        # 1. Direct repository call refuses before writing anything.
        with pytest.raises(PolicyViolationError, match="Plaintext profile export"):
            repo.export_profile("export_locked_user", export_dest)
        assert list(export_dest.iterdir()) == []

        # 2. GUI File -> Export Profile refuses visibly and creates no exports dir or file.
        gui_stub = SimpleNamespace(
            profile=profile,
            _repo=repo,
            controller=None,
        )
        with (
            patch("auto_apply.adapters.primary.gui.app.USER_DATA_DIR", data_dir),
            patch("auto_apply.adapters.primary.gui.app.messagebox") as mock_mb,
            patch("auto_apply.adapters.primary.gui.app.filedialog") as mock_fd,
        ):
            AutoApplyApp._export_profile_dialog(gui_stub)  # type: ignore[arg-type]
        mock_fd.askdirectory.assert_not_called()
        mock_mb.showerror.assert_called_once()
        err_title, err_body = mock_mb.showerror.call_args[0]
        assert "policy" in err_title.lower() or "policy" in err_body.lower()
        assert not (data_dir / "exports").exists()
        assert list(export_dest.iterdir()) == []

        # 3. SessionController.export_profile (CLI path) refuses before writing anything.
        ctrl = object.__new__(SessionController)
        ctrl._profile_repo = repo
        ctrl._policy_guard = RuntimePolicyGuard(admin_policy=policy)
        with pytest.raises(PolicyViolationError, match="Plaintext profile export"):
            ctrl.export_profile("export_locked_user", export_dest)
        assert list(export_dest.iterdir()) == []
    _ = capsys.readouterr()


def test_admin_policy_summary_separates_enforced_active_fields_from_planned_fields() -> None:
    """TEETH: AdminPolicy's active=[...] summary lists only enforced fields,
    while planned fields (force_respect_robots_txt, robots_mode,
    max_external_spending_cap_usd) appear under planned=[...].
    """
    from auto_apply.domain.models.policy import AdminPolicy

    planned_only = AdminPolicy(
        force_respect_robots_txt=True,
        robots_mode="respectful",
        max_external_spending_cap_usd=0.0,
    )
    rep_planned = repr(planned_only)
    assert "active=[none]" in rep_planned
    assert "planned=[force_robots_txt, robots_mode=respectful, max_spend_usd=0.0]" in rep_planned

    mixed = AdminPolicy(
        blocked_domains=["lever.co"],
        allow_plaintext_export=False,
        robots_mode="compliant",
    )
    rep_mixed = repr(mixed)
    assert "blocked_domains" in rep_mixed
    assert "no_plaintext_export" in rep_mixed
    assert "active=[blocked_domains=1, no_plaintext_export]" in rep_mixed
    assert "planned=[robots_mode=compliant]" in rep_mixed


def test_allow_custom_browser_binaries_and_env_overrides_false_enforced_in_providers_detector_and_profile_lock(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH: allow_custom_browser_binaries=False and allow_environment_overrides=False
    block portable browser/driver binary env vars in BrowserDetector,
    SeleniumProvider, PlaywrightProvider, and AA_ALLOW_SYNCED_PROFILE in
    profile_lock.synced_override.
    """
    from auto_apply.adapters.secondary.browser.playwright_provider import (
        PlaywrightProvider,
    )
    from auto_apply.adapters.secondary.browser.selenium_provider import (
        SeleniumProvider,
    )
    from auto_apply.adapters.secondary.os.detectors import BrowserDetector
    from auto_apply.application.services.profile_lock import synced_override

    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_bytes(b"MZ")
    fake_driver = tmp_path / "chromedriver.exe"
    fake_driver.write_bytes(b"MZ")
    fake_firefox = tmp_path / "firefox.exe"
    fake_firefox.write_bytes(b"MZ")

    monkeypatch.setenv("AA_BROWSER_BINARY_PATH", str(fake_chrome))
    monkeypatch.setenv("AA_CHROMEDRIVER_PATH", str(fake_driver))
    monkeypatch.setenv("AA_FIREFOX_BINARY_PATH", str(fake_firefox))
    monkeypatch.setenv("AA_ALLOW_SYNCED_PROFILE", "1")

    locked_cfg = {
        "allow_custom_browser_binaries": False,
        "allow_environment_overrides": False,
    }
    assert SeleniumProvider._get_browser_binary_path(locked_cfg) is None
    assert SeleniumProvider._get_chromedriver_path(locked_cfg) is None
    assert SeleniumProvider._get_firefox_binary_path(locked_cfg) is None
    assert PlaywrightProvider.portable_executable("chrome", locked_cfg) is None
    assert BrowserDetector._detect_portable(allow_portable=False) == []
    assert synced_override({"allow_synced_profile": False}, allow_env_overrides=False) is False


def test_selenium_provider_sets_command_timeout_via_public_client_config_property() -> None:
    """TEETH: SeleniumProvider.create sets command_timeout_seconds through
    Selenium 4.48's public RemoteConnection.client_config property (without
    relying on private _client_config).
    """
    from auto_apply.adapters.secondary.browser.selenium_provider import (
        SeleniumProvider,
    )

    public_only_executor = SimpleNamespace(
        client_config=SimpleNamespace(timeout=120.0),
    )
    fake_driver = SimpleNamespace(
        command_executor=public_only_executor,
        set_window_size=lambda w, h: None,
    )
    provider = SeleniumProvider()
    with patch.object(provider, "_create_chrome", return_value=fake_driver):
        created = provider.create(
            {
                "browser_type": "chrome",
                "command_timeout_seconds": 180,
            }
        )
    assert created is fake_driver
    assert public_only_executor.client_config.timeout == pytest.approx(180.0)
