"""Declarative option catalog and optional external-provider specifications.

Single pure standard-library source of truth for default configuration values,
safety rationales, policy lock metadata, and optional outside API definitions.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, Mapping

from auto_apply.domain.options.models import (
    ExternalProviderSpec,
    OptionSpec,
    ProviderComplianceMeta,
)

_RESOLVER_EP: str = "auto_apply.infrastructure.policy_resolver:PolicyResolver.resolve"
_RESOLVER_CLI_EP: str = (
    "auto_apply.infrastructure.policy_resolver:PolicyResolver.validate_cli_requests"
)
_ENFORCE_EP: str = (
    "auto_apply.adapters.secondary.security.policy_enforcement:PolicyEnforcement.enforce"
)
_GUARD_NAV_EP: str = (
    "auto_apply.application.services.policy_guard:RuntimePolicyGuard.check_navigation_url"
)
_GUARD_EXPORT_EP: str = (
    "auto_apply.application.services.policy_guard:RuntimePolicyGuard.check_profile_export"
)
_REPO_EXPORT_EP: str = (
    "auto_apply.adapters.secondary.persistence.profile_repository:"
    "ProfileRepository.check_plaintext_export_allowed"
)
_REG_BROWSERS_EP: str = (
    "auto_apply.infrastructure.registry:CapabilitiesRegistry.get_allowed_browsers"
)
_REG_TOOLS_EP: str = (
    "auto_apply.infrastructure.registry:CapabilitiesRegistry.get_viable_candidates"
)
_REG_RUNTIME_EP: str = (
    "auto_apply.infrastructure.registry:CapabilitiesRegistry.get_runtime_profile"
)
_REG_RESEARCH_EP: str = (
    "auto_apply.infrastructure.registry:CapabilitiesRegistry.is_research_offered"
)
_POLICY_TOOL_EP: str = (
    "auto_apply.domain.models.policy:AdminPolicy.is_tool_blocked"
)
_MOTION_MAP_EP: str = (
    "auto_apply.domain.models.motion_profile:MotionConfig.from_mapping"
)
_PLAN_CFG_EP: str = (
    "auto_apply.domain.models.session_plan:SessionPlan.from_config"
)
_THROTTLE_EP: str = (
    "auto_apply.domain.vetting.throttling_filter:ThrottlingFilter.check"
)
_PACING_SETTLE_EP: str = (
    "auto_apply.application.services.page_action.pacing:Pacing.settle_pause"
)
_TIMING_SEED_EP: str = (
    "auto_apply.domain.models.timing:BehaviorParameters.from_config"
)
_SYNCED_ENV_EP: str = (
    "auto_apply.application.services.profile_lock:synced_override"
)
_DETECT_BROWSERS_EP: str = (
    "auto_apply.adapters.secondary.os.detectors:BrowserDetector.detect_installed_browsers"
)
_SELENIUM_CREATE_EP: str = (
    "auto_apply.adapters.secondary.browser.selenium_provider:SeleniumProvider.create"
)
_CLI_VALIDATE_EP: str = (
    "auto_apply.infrastructure.policy_bootstrap:PolicyBootstrapService.bootstrap"
)
_SETUP_LOG_EP: str = (
    "auto_apply.infrastructure.logging_setup:setup_logging"
)
_AUDITOR_CFG_EP: str = (
    "auto_apply.application.services.auditing.discovery_math_auditor:"
    "DiscoveryMathAuditor.configure"
)

EXTERNAL_PROVIDER_CATALOG: tuple[ExternalProviderSpec, ...] = (
    ExternalProviderSpec(
        provider_id="ats_public_boards",
        display_name="Public ATS Job Board Feeds",
        tier="free_public",
        auth_scheme="none",
        enabled_by_default=False,
        spending_cap_usd_default=0.0,
        rate_ceiling_rpm_default=30,
        requires_vault_secret=False,
        compliance=ProviderComplianceMeta(
            endpoint_pattern="https://boards-api.greenhouse.io/v1/boards/*",
            intended_use="Read public employer-published job board listings without scraping HTML.",
            terms_review_required=False,
            sends_personal_data=False,
        ),
    ),
    ExternalProviderSpec(
        provider_id="external_llm",
        display_name="External Text Generation API",
        tier="paid_metered",
        auth_scheme="bearer",
        enabled_by_default=False,
        spending_cap_usd_default=0.0,
        rate_ceiling_rpm_default=20,
        requires_vault_secret=True,
        compliance=ProviderComplianceMeta(
            endpoint_pattern="https://*/v1/chat/completions",
            intended_use="Optional user-configured remote text generation when local models are unavailable.",
            terms_review_required=True,
            sends_personal_data=True,
        ),
    ),
    ExternalProviderSpec(
        provider_id="external_captcha_service",
        display_name="External Challenge Solver API",
        tier="paid_metered",
        auth_scheme="api_key_header",
        enabled_by_default=False,
        spending_cap_usd_default=0.0,
        rate_ceiling_rpm_default=10,
        requires_vault_secret=True,
        compliance=ProviderComplianceMeta(
            endpoint_pattern="https://*/*",
            intended_use="Placeholder entry kept disabled and policy-lockable at zero spend.",
            terms_review_required=True,
            sends_personal_data=False,
        ),
    ),
)

_DEFAULT_VETTING_WEIGHTS: Mapping[str, float] = MappingProxyType(
    {
        "ThrottlingFilter": 0.10,
        "SpatialLocationFilter": 0.15,
        "LogicFilters": 0.15,
        "ExperienceFilter": 0.15,
        "HardSkillsFilter": 0.20,
        "RoleAlignmentFilter": 0.25,
    }
)

_EMPTY_MAPPING: Mapping[str, Any] = MappingProxyType({})


def _provider_option_specs() -> tuple[OptionSpec, ...]:
    owner = "Unified network transport and external provider adapter layer"
    items: list[OptionSpec] = [
        OptionSpec(
            key="providers.max_spending_cap_usd",
            value_kind="float",
            default=0.0,
            default_safety_reason=(
                "Guarantees zero financial charges across all optional external APIs "
                "unless both the user and active policy explicitly raise the ceiling."
            ),
            scope="provider",
            audience="advanced",
            lockable=True,
            lock_kind="ceiling",
            policy_key="max_external_spending_cap_usd",
            enforcement_points=(_RESOLVER_EP,),
            min_value=0.0,
            unit="USD",
            status="planned",
            planned_owner=owner,
        ),
    ]
    for provider in EXTERNAL_PROVIDER_CATALOG:
        pid = provider.provider_id
        items.extend(
            (
                OptionSpec(
                    key=f"providers.{pid}.enabled",
                    value_kind="bool",
                    default=False,
                    default_safety_reason=(
                        f"Keeps optional outside provider {provider.display_name} disabled "
                        "until the user explicitly opts in after reviewing data handling."
                    ),
                    scope="provider",
                    audience="advanced",
                    status="planned",
                    planned_owner=owner,
                ),
                OptionSpec(
                    key=f"providers.{pid}.spending_cap_usd",
                    value_kind="float",
                    default=0.0,
                    default_safety_reason=(
                        f"Caps spend for {provider.display_name} at zero dollars by default "
                        "so enabling a provider cannot incur unexpected metered charges."
                    ),
                    scope="provider",
                    audience="advanced",
                    lockable=True,
                    lock_kind="ceiling",
                    policy_key="max_external_spending_cap_usd",
                    enforcement_points=(_RESOLVER_EP,),
                    min_value=0.0,
                    unit="USD",
                    status="planned",
                    planned_owner=owner,
                ),
                OptionSpec(
                    key=f"providers.{pid}.rate_ceiling_rpm",
                    value_kind="int",
                    default=provider.rate_ceiling_rpm_default,
                    default_safety_reason=(
                        f"Bounds request rate to {provider.rate_ceiling_rpm_default} requests "
                        "per minute to prevent accidental quota exhaustion or rate-limit bans."
                    ),
                    scope="provider",
                    audience="advanced",
                    min_value=1,
                    unit="rpm",
                    status="planned",
                    planned_owner=owner,
                ),
            )
        )
    return tuple(items)


OPTION_CATALOG: tuple[OptionSpec, ...] = (
    # ── Browser behaviour ────────────────────────────────────────────────────
    OptionSpec(
        key="headless_mode",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Shows the live browser window by default so the user can observe every "
            "navigation, inspect filled answers, and intervene on challenges."
        ),
        scope="profile",
        audience="basic",
        lockable=True,
        lock_kind="exact",
        policy_key="force_headless",
        enforcement_points=(_RESOLVER_EP, _ENFORCE_EP, _REG_RUNTIME_EP),
        research_manifest_field="headless",
    ),
    OptionSpec(
        key="browser_timeout_seconds",
        value_kind="int",
        default=120,
        default_safety_reason=(
            "Matches Selenium's 120-second driver command-socket timeout so slow "
            "startups and heavy DOM reads on low-resource hardware do not abort early."
        ),
        min_value=10,
        max_value=600,
        unit="s",
    ),
    OptionSpec(
        key="page_load_timeout_seconds",
        value_kind="int",
        default=20,
        default_safety_reason=(
            "Bounds stalled page navigations to 20 seconds so one unresponsive host "
            "cannot hang an entire session while allowing metered links to finish."
        ),
        min_value=5,
        max_value=300,
        unit="s",
        status="planned",
        planned_owner="Typed LaunchSpec browser timeout split",
    ),
    OptionSpec(
        key="js_handle_timeout_ms",
        value_kind="int",
        default=2000,
        default_safety_reason=(
            "Caps element handle resolution at 2 seconds so stale elements fail fast "
            "down the interaction ladder instead of blocking for 30 seconds per step."
        ),
        min_value=200,
        max_value=30000,
        unit="ms",
    ),
    OptionSpec(
        key="navigation_retries",
        value_kind="int",
        default=3,
        default_safety_reason=(
            "Limits transient navigation retries to 3 attempts so unstable connections "
            "recover cleanly without hammering unreachable servers."
        ),
        min_value=0,
        max_value=10,
    ),
    OptionSpec(
        key="occlusion_guard",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Refuses clicks that would strike an obscuring banner or modal overlay "
            "instead of firing unintended actions onto the wrong control."
        ),
    ),
    OptionSpec(
        key="force_analysis_tier",
        value_kind="str",
        default="",
        default_safety_reason=(
            "Leaves page-analysis tier routing automatic so each page uses the "
            "lightest accurate reader rather than forcing an expensive or brittle tier."
        ),
        audience="advanced",
    ),
    OptionSpec(
        key="infinite_scroll_settle_s",
        value_kind="float",
        default=2.0,
        default_safety_reason=(
            "Waits a bounded 2 seconds for lazy-loaded list items to render without "
            "stalling indefinitely on endlessly streaming feeds."
        ),
        min_value=0.1,
        max_value=30.0,
        unit="s",
    ),
    OptionSpec(
        key="scroll_settle_timeout_s",
        value_kind="float",
        default=0.6,
        default_safety_reason=(
            "Bounds smooth-scroll offset stabilization to 0.6 seconds so stuck "
            "scroll containers consume at most one short budget."
        ),
        min_value=0.1,
        max_value=10.0,
        unit="s",
    ),
    # ── Motion section ───────────────────────────────────────────────────────
    OptionSpec(
        key="motion.profile",
        value_kind="str",
        default="human",
        default_safety_reason=(
            "Uses natural human pointer and scroll pacing by default rather than "
            "instantaneous synthetic jumps that trigger anti-automation blocks."
        ),
        choices=("instant", "human", "careful"),
        lockable=True,
        lock_kind="exact",
        policy_key="motion_profile",
        enforcement_points=(_RESOLVER_EP, _MOTION_MAP_EP),
        research_manifest_field="motion_profile",
    ),
    OptionSpec(
        key="motion.allow_js_click",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Permits JavaScript click fallback only on non-submit controls when "
            "physical pointer dispatch is blocked, while never auto-clicking submit."
        ),
        audience="advanced",
    ),
    OptionSpec(
        key="motion.overrides",
        value_kind="mapping",
        default=_EMPTY_MAPPING,
        default_safety_reason=(
            "Applies zero custom motion-field overrides by default so validated "
            "built-in motion profile invariants remain intact."
        ),
        audience="advanced",
    ),
    OptionSpec(
        key="motion.profiles",
        value_kind="mapping",
        default=_EMPTY_MAPPING,
        default_safety_reason=(
            "Defines zero custom motion profile replacements by default so sessions "
            "run against audited built-in kinematics."
        ),
        audience="advanced",
    ),
    # ── Browser & framework ordering ─────────────────────────────────────────
    OptionSpec(
        key="preferred_browser_order",
        value_kind="list_str",
        default=("chrome", "firefox", "edge", "safari"),
        default_safety_reason=(
            "Orders mainstream browsers from widest ATS compatibility downward while "
            "allowing automatic fallback to whichever browser the host already has."
        ),
        lockable=True,
        lock_kind="allowlist",
        policy_key="allowed_browsers",
        enforcement_points=(_REG_BROWSERS_EP, _ENFORCE_EP),
    ),
    OptionSpec(
        key="framework_order",
        value_kind="list_str",
        default=("playwright", "selenium", "camoufox"),
        default_safety_reason=(
            "Prefers standard automation drivers in deterministic fallback order "
            "without requiring any non-default driver when unavailable."
        ),
        audience="advanced",
        lockable=True,
        lock_kind="blocklist",
        policy_key="blocked_tools",
        enforcement_points=(_REG_TOOLS_EP, _ENFORCE_EP, _POLICY_TOOL_EP),
    ),
    # ── Session limits ───────────────────────────────────────────────────────
    OptionSpec(
        key="max_applications_per_session",
        value_kind="int",
        default=25,
        default_safety_reason=(
            "Caps any single run at 25 applications so one unattended or misconfigured "
            "session cannot send bulk submissions across employers."
        ),
        scope="profile",
        lockable=True,
        lock_kind="ceiling",
        policy_key="max_applications_per_session",
        enforcement_points=(_RESOLVER_EP, _ENFORCE_EP, _PLAN_CFG_EP),
        min_value=0,
    ),
    OptionSpec(
        key="max_applications_per_company",
        value_kind="int",
        default=3,
        default_safety_reason=(
            "Limits applications per company to 3 so the user does not flood a single "
            "employer's recruiting team or trigger applicant-spam flags."
        ),
        min_value=1,
    ),
    OptionSpec(
        key="daily_application_limit",
        value_kind="int",
        default=50,
        default_safety_reason=(
            "Bounds total applications across all sessions in a local calendar day to "
            "50 to prevent account blocks and review fatigue."
        ),
        scope="profile",
        lockable=True,
        lock_kind="ceiling",
        policy_key="daily_application_limit",
        enforcement_points=(_RESOLVER_EP, _ENFORCE_EP, _THROTTLE_EP),
        min_value=0,
    ),
    OptionSpec(
        key="cooldown_days_default",
        value_kind="int",
        default=180,
        default_safety_reason=(
            "Prevents duplicate re-application to the same posting within 180 days "
            "so employers never receive repeated submissions for one role."
        ),
        min_value=1,
        unit="days",
    ),
    OptionSpec(
        key="max_discovery_results_per_query",
        value_kind="int",
        default=30,
        default_safety_reason=(
            "Caps harvested listings per search query at 30 (and 15 on low-resource "
            "machines) to bound memory usage and search-engine request volume."
        ),
        min_value=1,
    ),
    # ── Resilience ───────────────────────────────────────────────────────────
    OptionSpec(
        key="task_retry_limit",
        value_kind="int",
        default=3,
        default_safety_reason=(
            "Allows at most 3 retries after transient failure before marking a work "
            "unit permanently failed so broken pages never loop infinitely."
        ),
        min_value=0,
        max_value=20,
    ),
    OptionSpec(
        key="network_reconnect_timeout_seconds",
        value_kind="int",
        default=300,
        default_safety_reason=(
            "Waits up to 5 minutes for unstable Wi-Fi or tethered connections to "
            "recover before aborting the active session cleanly."
        ),
        min_value=5,
        unit="s",
    ),
    OptionSpec(
        key="checkpoint_interval_actions",
        value_kind="int",
        default=5,
        default_safety_reason=(
            "Persists session progress every 5 completed tasks to balance crash "
            "recovery durability against write wear on removable flash media."
        ),
        min_value=1,
    ),
    # ── Pacing & browser signals ─────────────────────────────────────────────
    OptionSpec(
        key="enable_human_timing",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Keeps realistic human pacing active by default so rapid-fire requests "
            "do not overload employer portals or flag the user's IP address."
        ),
        lockable=True,
        lock_kind="exact",
        policy_key="force_humanization",
        enforcement_points=(_RESOLVER_EP, _ENFORCE_EP, _PACING_SETTLE_EP),
        research_manifest_field="human_timing_enabled",
    ),
    OptionSpec(
        key="enable_behavior_humanization",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Permits standard browser-driver selection including optional stealth "
            "Chromium drivers on personal setups; administrators block the stealth "
            "driver via blocked_tools=['undetected_chromedriver']."
        ),
        scope="profile",
        include_in_runtime_defaults=False,
    ),
    OptionSpec(
        key="enable_fingerprint_spoofing",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Keeps synthetic fingerprint spoofing off by default so future browser "
            "launch builders preserve native browser signals; currently planned with "
            "no active runtime consumer today."
        ),
        audience="advanced",
        research_manifest_field="fingerprint_spoofing_enabled",
        status="planned",
        planned_owner="LaunchSpec and native browser fingerprint cleanup",
    ),
    OptionSpec(
        key="min_action_delay_ms",
        value_kind="int",
        default=500,
        default_safety_reason=(
            "Enforces at least a 500 ms pause (800 ms on low-resource hardware) "
            "between page actions to prevent UI race conditions and server bursts."
        ),
        lockable=True,
        lock_kind="floor",
        policy_key="min_action_delay_seconds",
        enforcement_points=(_RESOLVER_EP, _ENFORCE_EP, _PACING_SETTLE_EP),
        min_value=0,
        unit="ms",
    ),
    OptionSpec(
        key="max_action_delay_ms",
        value_kind="int",
        default=2000,
        default_safety_reason=(
            "Caps intra-task micro and settle action pacing at 2000 ms without "
            "shortening longer between-task reading pauses."
        ),
        min_value=100,
        unit="ms",
    ),
    OptionSpec(
        key="macro_pause_min_s",
        value_kind="float",
        default=1.2,
        default_safety_reason=(
            "Maintains at least 1.2 seconds of reading pause between major page "
            "transitions so portals settle and rate limits are respected."
        ),
        min_value=0.0,
        unit="s",
    ),
    OptionSpec(
        key="macro_pause_max_s",
        value_kind="float",
        default=2.5,
        default_safety_reason=(
            "Bounds between-task macro pauses at 2.5 seconds so respectful pacing "
            "remains responsive on time-limited shared computers."
        ),
        min_value=0.1,
        unit="s",
    ),
    OptionSpec(
        key="settle_min_s",
        value_kind="float",
        default=0.4,
        default_safety_reason=(
            "Waits at least 0.4 seconds after UI mutations so client-side form "
            "validators finish updating DOM state before the next read."
        ),
        min_value=0.0,
        unit="s",
    ),
    OptionSpec(
        key="settle_max_s",
        value_kind="float",
        default=0.8,
        default_safety_reason=(
            "Bounds post-action settle waits to 0.8 seconds so multi-field forms "
            "progress predictably without sluggish stalls."
        ),
        min_value=0.1,
        unit="s",
    ),
    # ── Features & politeness ────────────────────────────────────────────────
    OptionSpec(
        key="respect_robots_txt",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Honours site robots.txt directives by default once the unified robots "
            "gate lands; currently clamped in configuration and marked planned."
        ),
        scope="profile",
        lockable=True,
        lock_kind="exact",
        policy_key="force_respect_robots_txt",
        enforcement_points=(_RESOLVER_EP, _ENFORCE_EP),
        research_manifest_field="respect_robots_txt",
        status="planned",
        planned_owner="Unified four-mode RFC 9309 robots gate",
        include_in_runtime_defaults=False,
    ),
    OptionSpec(
        key="enable_research_collection",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Allows the local research consent prompt to be offered while keeping "
            "actual signal collection strictly off until explicit user consent is granted."
        ),
        audience="research",
        lockable=True,
        lock_kind="exact",
        policy_key="disable_research_collection",
        enforcement_points=(_RESOLVER_EP, _ENFORCE_EP, _REG_RESEARCH_EP),
    ),
    OptionSpec(
        key="enable_company_batching",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Groups vetted postings by employer so per-company application ceilings "
            "and spacing rules are enforced consistently."
        ),
    ),
    OptionSpec(
        key="company_batch_threshold",
        value_kind="int",
        default=3,
        default_safety_reason=(
            "Flushes queued applications for an employer once 3 roles accumulate "
            "so vetted work progresses promptly without unbounded buffering."
        ),
        min_value=1,
    ),
    OptionSpec(
        key="discovery_strategy",
        value_kind="str",
        default="live_browser",
        default_safety_reason=(
            "Uses a real browser for discovery so client-rendered job boards are "
            "observed accurately rather than failing on incomplete static HTML."
        ),
        choices=("live_browser", "static_fetch"),
    ),
    OptionSpec(
        key="perception_strategy",
        value_kind="str",
        default="math",
        default_safety_reason=(
            "Defaults to deterministic geometric and structural DOM perception with "
            "zero external API calls and predictable worst-case memory use."
        ),
        choices=("math", "dom", "auto"),
    ),
    OptionSpec(
        key="serp_reader",
        value_kind="str",
        default="pagecomp",
        default_safety_reason=(
            "Uses the bounded pierced-DOM page comprehension library first with "
            "automatic fallback to the geometric math reader."
        ),
        choices=("pagecomp", "legacy"),
    ),
    # ── Data handling ────────────────────────────────────────────────────────
    OptionSpec(
        key="store_session_logs",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Records PII-scrubbed local diagnostic logs so the user can audit every "
            "action taken during a session without sending telemetry off-device."
        ),
        status="planned",
        planned_owner="Session log lifecycle and vault footprint manager",
    ),
    OptionSpec(
        key="log_retention_days",
        value_kind="int",
        default=30,
        default_safety_reason=(
            "Expires local session logs after 30 days so historical diagnostic files "
            "do not accumulate indefinitely on disk."
        ),
        min_value=1,
        unit="days",
        status="planned",
        planned_owner="Session log retention sweeper",
    ),
    OptionSpec(
        key="page_copy_keep_days",
        value_kind="int",
        default=90,
        default_safety_reason=(
            "Deletes opt-in cleaned research page copies after 90 days to bound "
            "long-term local storage exposure."
        ),
        audience="research",
        min_value=1,
        unit="days",
    ),
    OptionSpec(
        key="page_copy_max_mb",
        value_kind="int",
        default=200,
        default_safety_reason=(
            "Caps opt-in research page archives at 200 MB so low-disk laptops and "
            "USB flash drives cannot be exhausted by saved page copies."
        ),
        audience="research",
        min_value=10,
        unit="MB",
    ),
    # ── Vetting workflow tuning ──────────────────────────────────────────────
    OptionSpec(
        key="vetting.hard_skills_min_overlap",
        value_kind="float",
        default=0.5,
        default_safety_reason=(
            "Requires at least half of explicitly listed required skills to match "
            "before advancing a role so clearly mismatched postings are skipped."
        ),
        min_value=0.0,
        max_value=1.0,
    ),
    OptionSpec(
        key="vetting.role_alignment_threshold",
        value_kind="float",
        default=0.6,
        default_safety_reason=(
            "Requires 0.60 title alignment similarity so unrelated job titles do "
            "not consume the user's daily application budget."
        ),
        min_value=0.0,
        max_value=1.0,
    ),
    OptionSpec(
        key="vetting.borderline_band",
        value_kind="list_float",
        default=(0.45, 0.65),
        default_safety_reason=(
            "Routes only genuinely ambiguous fit scores between 0.45 and 0.65 to "
            "secondary local review, keeping clear passes and rejects fast."
        ),
    ),
    OptionSpec(
        key="vetting.filter_weights",
        value_kind="mapping",
        default=_DEFAULT_VETTING_WEIGHTS,
        default_safety_reason=(
            "Balances role alignment, skills, experience, location, logic, and "
            "throttling filters with normalized weights summing to 1.0."
        ),
        audience="advanced",
    ),
    # ── Discovery workflow tuning ────────────────────────────────────────────
    OptionSpec(
        key="discovery.max_concurrent_sources",
        value_kind="int",
        default=1,
        default_safety_reason=(
            "Serializes browser discovery to 1 worker so a single shared live "
            "browser never suffers tab contention or high RAM spikes."
        ),
        min_value=1,
        max_value=8,
    ),
    OptionSpec(
        key="discovery.max_pages_per_query",
        value_kind="int",
        default=1,
        default_safety_reason=(
            "Reads a single search-results page per query by default to minimize "
            "automated search volume and rate-limit exposure."
        ),
        min_value=1,
        max_value=20,
    ),
    OptionSpec(
        key="discovery.degradation_collapse_ratio",
        value_kind="float",
        default=0.15,
        default_safety_reason=(
            "Benches a degraded search provider only when yield drops to 15% of "
            "baseline alongside byte collapse, avoiding false-positive benching."
        ),
        audience="advanced",
        min_value=0.01,
        max_value=1.0,
    ),
    OptionSpec(
        key="discovery.degradation_page_bytes_ratio",
        value_kind="float",
        default=0.25,
        default_safety_reason=(
            "Requires a simultaneous 75% page-size drop before benching a search "
            "provider so legitimate zero-result niche queries are not misdiagnosed."
        ),
        audience="advanced",
        min_value=0.01,
        max_value=1.0,
    ),
    OptionSpec(
        key="discovery.degradation_min_samples",
        value_kind="int",
        default=3,
        default_safety_reason=(
            "Collects at least 3 prior harvests before judging provider degradation "
            "so single-run variance does not disable a working provider."
        ),
        audience="advanced",
        min_value=1,
    ),
    OptionSpec(
        key="discovery.pagination_change_timeout_s",
        value_kind="float",
        default=4.0,
        default_safety_reason=(
            "Stops pagination after 4 seconds if page content fails to advance so "
            "the same results page is never re-mined in a loop."
        ),
        min_value=0.5,
        unit="s",
    ),
    OptionSpec(
        key="discovery.between_provider_pause_min",
        value_kind="float",
        default=1.0,
        default_safety_reason=(
            "Enforces at least a 1-second pause when switching search providers to "
            "avoid abrupt automated traffic spikes."
        ),
        min_value=0.0,
        unit="s",
    ),
    OptionSpec(
        key="discovery.between_provider_pause_max",
        value_kind="float",
        default=2.0,
        default_safety_reason=(
            "Caps inter-provider pauses at 2 seconds so multi-provider search "
            "stays responsive without excessive idle waiting."
        ),
        min_value=0.1,
        unit="s",
    ),
    OptionSpec(
        key="discovery.use_ats_site_search",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Keeps site-restricted ATS search off by default so standard general "
            "job search queries work without platform-specific configuration."
        ),
    ),
    OptionSpec(
        key="discovery.ats_platforms",
        value_kind="list_str",
        default=(),
        default_safety_reason=(
            "Targets zero site-restricted ATS platforms until the user or policy "
            "explicitly selects verified platforms."
        ),
        lockable=True,
        lock_kind="exact",
        policy_key="search_platforms",
        enforcement_points=(_RESOLVER_EP, _RESOLVER_CLI_EP, _PLAN_CFG_EP),
        research_manifest_field="ats_platforms",
    ),
    OptionSpec(
        key="discovery.site_search_strategy",
        value_kind="str",
        default="per_platform",
        default_safety_reason=(
            "Plans one clean query per verified ATS platform rather than complex "
            "boolean OR chains that search engines truncate unpredictably."
        ),
    ),
    # ── Accessibility ────────────────────────────────────────────────────────
    OptionSpec(
        key="accessibility.time_limits",
        value_kind="str",
        default="1x",
        default_safety_reason=(
            "Uses standard 1x human-assist timeouts by default so unattended hung "
            "sessions eventually release while allowing 3x/10x/20x/off extensions."
        ),
        audience="accessibility",
        choices=("1x", "3x", "10x", "20x", "off"),
    ),
    OptionSpec(
        key="accessibility.answer_in_aa",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Lets the user answer directly inside the employer's native webpage by "
            "default unless they prefer answering inside AutoApply's own prompt."
        ),
        audience="accessibility",
    ),
    OptionSpec(
        key="accessibility.focus_asked_field",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Moves keyboard focus directly to the unanswered form field without "
            "animation so keyboard and assistive-technology users locate it at once."
        ),
        audience="accessibility",
    ),
    OptionSpec(
        key="accessibility.screen_reader_mode",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Uses compact terminal output by default while activating linear "
            "no-redraw screen-reader output whenever enabled or hinted via AA_SCREEN_READER."
        ),
        audience="accessibility",
    ),
    OptionSpec(
        key="accessibility.reduced_motion",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Preserves standard UI feedback by default while allowing instant "
            "elimination of animations and screen redraws when requested."
        ),
        audience="accessibility",
    ),
    OptionSpec(
        key="accessibility.high_contrast",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Uses the standard theme palette by default while supporting high-contrast "
            "foreground/background rendering for low-vision users."
        ),
        audience="accessibility",
    ),
    OptionSpec(
        key="accessibility.font_scale",
        value_kind="float",
        default=1.0,
        default_safety_reason=(
            "Renders controls at 1.0x native system font sizing by default so windows "
            "fit low-resolution laptop displays without clipping."
        ),
        audience="accessibility",
        min_value=0.75,
        max_value=3.0,
    ),
    OptionSpec(
        key="accessibility.audio_challenge_hint",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Keeps challenge handoff prompts concise by default unless the user "
            "requests reminders about audio challenge alternatives."
        ),
        audience="accessibility",
    ),
    # ── Applications workflow tuning ─────────────────────────────────────────
    OptionSpec(
        key="applications.max_pages",
        value_kind="int",
        default=10,
        default_safety_reason=(
            "Aborts multi-page application Wizards after 10 steps so broken Next-button "
            "loops cannot trap the session indefinitely."
        ),
        min_value=1,
    ),
    OptionSpec(
        key="applications.form_reveal_max_scrolls",
        value_kind="int",
        default=8,
        default_safety_reason=(
            "Bounds pre-analysis lazy-section reveal scrolling to 8 steps before "
            "returning to the top of the form."
        ),
        min_value=0,
    ),
    OptionSpec(
        key="applications.max_steps_per_page",
        value_kind="int",
        default=15,
        default_safety_reason=(
            "Caps interaction actions per form page at 15 so cyclic dynamic widgets "
            "cannot trigger unbounded repeated clicks on one step."
        ),
        min_value=1,
    ),
    OptionSpec(
        key="applications.dom_stabilization_timeout_s",
        value_kind="float",
        default=3.0,
        default_safety_reason=(
            "Bounds DOM mutation stabilization waits at 3 seconds so noisy analytics "
            "timers on career portals cannot stall form filling."
        ),
        min_value=0.2,
        unit="s",
    ),
    OptionSpec(
        key="applications.dom_stabilization_poll_interval_s",
        value_kind="float",
        default=0.25,
        default_safety_reason=(
            "Polls DOM quietness at 250 ms intervals to keep CPU overhead low on "
            "2-core laptops while remaining responsive."
        ),
        min_value=0.05,
        unit="s",
    ),
    OptionSpec(
        key="applications.custom_answer_max_tokens",
        value_kind="int",
        default=150,
        default_safety_reason=(
            "Limits optional local LLM draft answers to 150 tokens so CPU inference "
            "completes in bounded time without verbose rambling."
        ),
        min_value=16,
    ),
    OptionSpec(
        key="applications.legacy_fallback",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Disables fallback to the legacy form filler because the legacy loop "
            "bypasses pre-submit answer review safeguards."
        ),
    ),
    OptionSpec(
        key="applications.outcome_poll_ms",
        value_kind="int",
        default=500,
        default_safety_reason=(
            "Polls post-submit confirmation state every 500 ms to detect arrival "
            "promptly without saturating the WebDriver socket."
        ),
        min_value=100,
        unit="ms",
    ),
    OptionSpec(
        key="applications.outcome_watch_s",
        value_kind="float",
        default=15.0,
        default_safety_reason=(
            "Watches up to 15 seconds for confirmation evidence after submit so slow "
            "ATS redirects are not misclassified as silent failures."
        ),
        min_value=1.0,
        unit="s",
    ),
    OptionSpec(
        key="applications.outcome_watch_max_s",
        value_kind="float",
        default=60.0,
        default_safety_reason=(
            "Hard-bounds learned post-submit confirmation watch windows at 60 seconds "
            "even on heavily delayed portals."
        ),
        min_value=5.0,
        unit="s",
    ),
    OptionSpec(
        key="applications.form_engine",
        value_kind="str",
        default="steps",
        default_safety_reason=(
            "Runs the verified read-decide-act-verify step engine by default so "
            "every filled value and review gate is checked before advancing."
        ),
        choices=("steps", "legacy"),
    ),
    OptionSpec(
        key="applications.assist_mode",
        value_kind="str",
        default="auto",
        default_safety_reason=(
            "Requests in-window human help only when the user is already reviewing "
            "the session so unattended runs fail safely on unknown required fields."
        ),
        choices=("auto", "always", "never"),
    ),
    OptionSpec(
        key="applications.assist_timeout_s",
        value_kind="int",
        default=900,
        default_safety_reason=(
            "Gives the user a full 15 minutes to complete manual assistance or sign-in "
            "before timing out cleanly."
        ),
        min_value=0,
        unit="s",
    ),
    OptionSpec(
        key="applications.max_assists_per_step",
        value_kind="int",
        default=2,
        default_safety_reason=(
            "Limits human-assist prompts to 2 per step so an unreadable form aborts "
            "cleanly instead of nagging the user repeatedly."
        ),
        min_value=0,
    ),
    OptionSpec(
        key="applications.review_each_step",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Concentrates mandatory human review before final submission rather than "
            "interrupting every intermediate wizard page by default."
        ),
    ),
    OptionSpec(
        key="applications.remember_answers",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Reuses user-supplied answers in memory only for the active session, "
            "writing nothing to disk and isolating employer-specific responses."
        ),
    ),
    OptionSpec(
        key="applications.answer_sources",
        value_kind="list_str",
        default=("session", "profile", "saved", "generated"),
        default_safety_reason=(
            "Prioritizes the user's explicit session and profile facts ahead of "
            "saved templates, placing model drafts last and gated off by default."
        ),
    ),
    OptionSpec(
        key="applications.generated_answers",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Disables AI-generated open-ended answers by default because language "
            "models can fabricate experience claims the applicant never made."
        ),
    ),
    OptionSpec(
        key="applications.legal_answers",
        value_kind="str",
        default="profile",
        default_safety_reason=(
            "Answers work-authorization questions strictly from explicit profile "
            "declarations and flags them for user review before submission."
        ),
        choices=("profile", "ask"),
    ),
    OptionSpec(
        key="applications.min_answer_confidence",
        value_kind="float",
        default=0.75,
        default_safety_reason=(
            "Refuses low-confidence field matches below 0.75 rather than risking "
            "entering inaccurate personal information into an application."
        ),
        min_value=0.0,
        max_value=1.0,
    ),
    OptionSpec(
        key="applications.answer_trust",
        value_kind="str",
        default="never",
        default_safety_reason=(
            "Requires human review for every sensitive, semantic-matched, or drafted "
            "answer before submission so nothing uncertain is sent unseen."
        ),
        choices=("never", "own_words", "matched", "drafts"),
    ),
    OptionSpec(
        key="applications.review_timing",
        value_kind="str",
        default="end",
        default_safety_reason=(
            "Presents all flagged answers together before final submission so the "
            "user reviews the complete application context in one place."
        ),
        choices=("each", "page", "end"),
    ),
    OptionSpec(
        key="applications.review_below_confidence",
        value_kind="float",
        default=0.8,
        default_safety_reason=(
            "Forces human review on any answer with confidence below 0.80 regardless "
            "of the selected answer-trust tier."
        ),
        min_value=0.0,
        max_value=1.0,
    ),
    OptionSpec(
        key="applications.overwrite_prefilled",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Preserves values already populated in the form by the user or resume "
            "parser rather than clobbering manual edits."
        ),
    ),
    OptionSpec(
        key="applications.acknowledge_required",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Ticks only mandatory application certification checkboxes while leaving "
            "all optional marketing and data-retention consents unticked."
        ),
    ),
    OptionSpec(
        key="applications.script_fill_fallback",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Allows recorded script assignment only when physical keystrokes cannot "
            "set masked widgets, logging the fallback for auditability."
        ),
    ),
    OptionSpec(
        key="applications.type_chunk_threshold",
        value_kind="int",
        default=240,
        default_safety_reason=(
            "Chunks long text entries above 240 characters into word groups so long "
            "cover-letter fields do not time out keystroke-by-keystroke."
        ),
        min_value=20,
    ),
    OptionSpec(
        key="applications.option_match_threshold",
        value_kind="float",
        default=0.6,
        default_safety_reason=(
            "Requires at least 0.60 similarity before selecting a dropdown choice "
            "so ambiguous select menus are left for human confirmation."
        ),
        min_value=0.0,
        max_value=1.0,
    ),
    OptionSpec(
        key="applications.upload_settle_s",
        value_kind="float",
        default=8.0,
        default_safety_reason=(
            "Allows up to 8 seconds for server-side resume upload scanning and "
            "autofill parsing to finish before reading form fields."
        ),
        min_value=0.5,
        unit="s",
    ),
    OptionSpec(
        key="applications.upload_quiet_min_s",
        value_kind="float",
        default=1.5,
        default_safety_reason=(
            "Waits at least 1.5 seconds of DOM quietness after file upload so "
            "asynchronous resume parsers do not race subsequent field fills."
        ),
        min_value=0.1,
        unit="s",
    ),
    OptionSpec(
        key="applications.reading_pause_ms_per_char",
        value_kind="int",
        default=18,
        default_safety_reason=(
            "Scales pre-answer reading pauses realistically at 18 ms per prompt "
            "character so form progression matches human reading cadence."
        ),
        min_value=0,
        unit="ms",
    ),
    OptionSpec(
        key="applications.reading_pause_max_s",
        value_kind="float",
        default=2.0,
        default_safety_reason=(
            "Caps per-question reading pauses at 2 seconds so lengthy legal "
            "disclaimers do not stall form completion."
        ),
        min_value=0.0,
        unit="s",
    ),
    OptionSpec(
        key="applications.max_questions_per_step",
        value_kind="int",
        default=80,
        default_safety_reason=(
            "Bounds processed questions per step at 80 to guard against pathological "
            "DOM trees with hundreds of hidden template inputs."
        ),
        min_value=1,
    ),
    OptionSpec(
        key="applications.max_apply_hops",
        value_kind="int",
        default=3,
        default_safety_reason=(
            "Limits external Apply-button redirect hops to 3 so circular aggregator "
            "links cannot send the browser onto arbitrary third-party chains."
        ),
        min_value=1,
    ),
    OptionSpec(
        key="applications.unidentified_pages_per_site",
        value_kind="int",
        default=2,
        default_safety_reason=(
            "Skips a domain for the session after 2 consecutive unrecognizable pages "
            "so unfamiliar portals fail closed rather than receiving blind clicks."
        ),
        min_value=0,
    ),
    OptionSpec(
        key="applications.inter_action_delay_ms",
        value_kind="int",
        default=400,
        default_safety_reason=(
            "Inserts a 400 ms baseline delay between form field interactions once "
            "connected to the unified form-engine pacing profile."
        ),
        min_value=0,
        unit="ms",
        status="planned",
        planned_owner="Unified form-engine action pacing",
    ),
    OptionSpec(
        key="applications.macro_pause_min_seconds",
        value_kind="float",
        default=0.4,
        default_safety_reason=(
            "Maintains at least a 0.4-second pause between form sections in the "
            "timing profile to let step transitions settle."
        ),
        min_value=0.0,
        unit="s",
        status="planned",
        planned_owner="Unified form-engine typing and section cadence",
    ),
    OptionSpec(
        key="applications.macro_pause_max_seconds",
        value_kind="float",
        default=1.2,
        default_safety_reason=(
            "Bounds form-section macro pauses at 1.2 seconds so multi-page wizards "
            "remain responsive."
        ),
        min_value=0.1,
        unit="s",
        status="planned",
        planned_owner="Unified form-engine typing and section cadence",
    ),
    OptionSpec(
        key="applications.micro_delay_peak_ms",
        value_kind="int",
        default=30,
        default_safety_reason=(
            "Centers per-keystroke jitter around 30 ms (~80 WPM) to avoid instant "
            "paste-like event floods on keystroke-monitored inputs."
        ),
        min_value=0,
        unit="ms",
    ),
    OptionSpec(
        key="applications.typing_wpm",
        value_kind="int",
        default=80,
        default_safety_reason=(
            "Simulates steady 80 WPM typing cadence so input handlers fire in order "
            "without dropping characters on sluggish JS frameworks."
        ),
        min_value=10,
        max_value=300,
        unit="wpm",
        status="planned",
        planned_owner="Unified form-engine typing and section cadence",
    ),
    OptionSpec(
        key="applications.typing_jitter_fraction",
        value_kind="float",
        default=0.15,
        default_safety_reason=(
            "Applies bounded 15% keystroke timing variation while keeping total "
            "field entry time predictable."
        ),
        min_value=0.0,
        max_value=1.0,
        status="planned",
        planned_owner="Unified form-engine typing and section cadence",
    ),
    OptionSpec(
        key="applications.thinking_pause_probability",
        value_kind="float",
        default=0.05,
        default_safety_reason=(
            "Inserts brief thinking pauses on 5% of characters to mirror natural "
            "typing rhythm without slowing long answers."
        ),
        min_value=0.0,
        max_value=1.0,
        status="planned",
        planned_owner="Unified form-engine typing and section cadence",
    ),
    OptionSpec(
        key="applications.thinking_pause_min",
        value_kind="float",
        default=0.2,
        default_safety_reason=(
            "Sets minimum brief thinking pause to 0.2 seconds so pauses remain "
            "subtle and non-disruptive."
        ),
        min_value=0.0,
        unit="s",
        status="planned",
        planned_owner="Unified form-engine typing and section cadence",
    ),
    OptionSpec(
        key="applications.thinking_pause_max",
        value_kind="float",
        default=0.6,
        default_safety_reason=(
            "Caps brief thinking pauses at 0.6 seconds so typing never appears "
            "hung to the user."
        ),
        min_value=0.0,
        unit="s",
        status="planned",
        planned_owner="Unified form-engine typing and section cadence",
    ),
    # ── Storage ──────────────────────────────────────────────────────────────
    OptionSpec(
        key="storage.allow_synced_profile",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Refuses live submissions from cloud-synced folders (OneDrive, Dropbox, "
            "Google Drive) by default to prevent split-brain duplicate applications."
        ),
    ),
    OptionSpec(
        key="storage.medium",
        value_kind="str",
        default="auto",
        default_safety_reason=(
            "Automatically selects crash-safe DELETE+EXTRA SQLite durability whenever "
            "removable or unknown media is detected."
        ),
        choices=("auto", "removable", "fixed"),
    ),
    # ── GPT4All local model ──────────────────────────────────────────────────
    OptionSpec(
        key="gpt4all.model",
        value_kind="str",
        default="Meta-Llama-3-8B-Instruct.Q4_0.gguf",
        default_safety_reason=(
            "Selects a quantized local 4-bit GGUF model that runs completely offline "
            "on CPU without sending personal resume data to any external server."
        ),
        audience="advanced",
    ),
    OptionSpec(
        key="gpt4all.max_tokens",
        value_kind="int",
        default=512,
        default_safety_reason=(
            "Caps local generation length at 512 tokens so CPU-only inference cannot "
            "monopolize memory or stall the session."
        ),
        audience="advanced",
        min_value=16,
    ),
    OptionSpec(
        key="gpt4all.temperature",
        value_kind="float",
        default=0.7,
        default_safety_reason=(
            "Uses moderate 0.7 sampling temperature for local borderline fit reasoning "
            "while keeping generation deterministic when seeded."
        ),
        audience="advanced",
        min_value=0.0,
        max_value=2.0,
    ),
    OptionSpec(
        key="gpt4all.device",
        value_kind="str",
        default="cpu",
        default_safety_reason=(
            "Defaults local model execution to CPU so machines without discrete GPUs "
            "or proprietary CUDA drivers never crash during initialization."
        ),
        audience="advanced",
    ),
    OptionSpec(
        key="gpt4all.models_dir",
        value_kind="str",
        default="",
        default_safety_reason=(
            "Stores optional local language-model weights inside the active data "
            "folder cache by default unless overridden to a shared offline directory."
        ),
        audience="advanced",
    ),
    # ── Page comprehension access & transitions ──────────────────────────────
    OptionSpec(
        key="comprehension_access.level",
        value_kind="str",
        default="dom",
        default_safety_reason=(
            "Observes the pierced DOM tree without expensive full-page layout boxes "
            "unless layout disambiguation is explicitly requested."
        ),
        audience="advanced",
        choices=("html", "dom", "layout"),
    ),
    OptionSpec(
        key="comprehension_access.max_nodes",
        value_kind="int",
        default=29000,
        default_safety_reason=(
            "Caps DOM observation at 29,000 nodes so even bloated career portals "
            "finish within a 3-second budget on a 2-CPU laptop."
        ),
        audience="advanced",
        min_value=500,
    ),
    OptionSpec(
        key="comprehension_access.max_bytes",
        value_kind="int",
        default=8000000,
        default_safety_reason=(
            "Bounds extracted text and attribute payload to 8 MB per observation to "
            "prevent out-of-memory crashes on low-RAM devices."
        ),
        audience="advanced",
        min_value=65536,
        unit="bytes",
    ),
    OptionSpec(
        key="comprehension_access.max_depth",
        value_kind="int",
        default=256,
        default_safety_reason=(
            "Bounds iterative tree traversal depth at 256 levels so pathological "
            "nested DOM wrappers are truncated cleanly."
        ),
        audience="advanced",
        min_value=16,
    ),
    OptionSpec(
        key="comprehension_access.max_frame_depth",
        value_kind="int",
        default=3,
        default_safety_reason=(
            "Limits nested iframe traversal to 3 levels to reach embedded ATS forms "
            "without descending into deep third-party ad frame chains."
        ),
        audience="advanced",
        min_value=0,
    ),
    OptionSpec(
        key="comprehension_access.frame_cap",
        value_kind="int",
        default=16,
        default_safety_reason=(
            "Caps total inspected frames per page at 16 so pages embedding dozens of "
            "tracking iframes cannot exhaust observation time."
        ),
        audience="advanced",
        min_value=1,
    ),
    OptionSpec(
        key="comprehension_access.script_deadline_ms",
        value_kind="int",
        default=10000,
        default_safety_reason=(
            "Bounds each in-page DOM inspection script call to 10 seconds so hung "
            "renderer threads fail cleanly."
        ),
        audience="advanced",
        min_value=500,
        unit="ms",
    ),
    OptionSpec(
        key="comprehension_access.wall_ms",
        value_kind="int",
        default=20000,
        default_safety_reason=(
            "Bounds total multi-frame observation wall time at 20 seconds per page "
            "read across all frames."
        ),
        audience="advanced",
        min_value=1000,
        unit="ms",
    ),
    OptionSpec(
        key="comprehension_access.prefer_cdp",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Uses read-only Chrome DevTools Protocol DOM snapshots first when available "
            "with automatic fallback to standard WebDriver script walks."
        ),
        audience="advanced",
    ),
    OptionSpec(
        key="comprehension_transitions.settle_quiet_reads",
        value_kind="int",
        default=2,
        default_safety_reason=(
            "Requires 2 consecutive identical page readings before declaring a "
            "transition settled so half-rendered views are not read prematurely."
        ),
        audience="advanced",
        min_value=1,
        status="planned",
        planned_owner="Pagecomp transition settle wiring",
    ),
    OptionSpec(
        key="comprehension_transitions.settle_t_max_s",
        value_kind="float",
        default=10.0,
        default_safety_reason=(
            "Caps transition settle waiting at 10 seconds so continuously mutating "
            "tickers cannot block page comprehension."
        ),
        audience="advanced",
        min_value=0.5,
        unit="s",
        status="planned",
        planned_owner="Pagecomp transition settle wiring",
    ),
    OptionSpec(
        key="comprehension_transitions.new_windows_per_action",
        value_kind="int",
        default=4,
        default_safety_reason=(
            "Classifies at most 4 newly opened popup windows per action and closes "
            "excess popups so tab bombs cannot overwhelm the host."
        ),
        audience="advanced",
        min_value=1,
        status="planned",
        planned_owner="Pagecomp popup budget wiring",
    ),
    OptionSpec(
        key="comprehension_transitions.error_skeleton_tau",
        value_kind="float",
        default=0.7,
        default_safety_reason=(
            "Requires 0.70 structural Ruzicka similarity before matching a learned "
            "validation-error template so normal copy is not misread as an error."
        ),
        audience="advanced",
        min_value=0.1,
        max_value=1.0,
        status="planned",
        planned_owner="Pagecomp error skeleton threshold wiring",
    ),
    # ── Developer diagnostics ────────────────────────────────────────────────
    OptionSpec(
        key="developer.audit_discovery",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Disables verbose per-query discovery math audit JSONL dumps by default "
            "so normal runs avoid extra disk writes and query-term artifacts."
        ),
        scope="session",
        audience="advanced",
        lockable=True,
        lock_kind="exact",
        policy_key="allow_audit_discovery",
        enforcement_points=(_RESOLVER_EP, _AUDITOR_CFG_EP),
    ),
    # ── Egress & robots compliance ───────────────────────────────────────────
    OptionSpec(
        key="egress.robots_mode",
        value_kind="str",
        default="compliant",
        default_safety_reason=(
            "Follows RFC 9309 robots.txt Disallow and Crawl-delay rules strictly by "
            "default so every visited site's automated-access rules are respected."
        ),
        choices=("compliant", "respectful", "user-directed", "custom"),
        lockable=True,
        lock_kind="exact",
        policy_key="robots_mode",
        enforcement_points=(_RESOLVER_EP, _ENFORCE_EP),
        research_manifest_field="robots_mode",
        status="planned",
        planned_owner="Unified four-mode RFC 9309 robots gate",
    ),
    # ── Policy & safety boundary controls ────────────────────────────────────
    OptionSpec(
        key="policy.allowed_domains",
        value_kind="list_str",
        default=(),
        default_safety_reason=(
            "Imposes no domain allowlist by default so general job discovery works "
            "out of the box while allowing policy to restrict visits to approved hosts."
        ),
        scope="device",
        audience="policy",
        lockable=True,
        lock_kind="allowlist",
        policy_key="allowed_domains",
        enforcement_points=(_RESOLVER_EP, _GUARD_NAV_EP),
    ),
    OptionSpec(
        key="policy.blocked_domains",
        value_kind="list_str",
        default=(),
        default_safety_reason=(
            "Blocks zero domains by default while allowing policy to forbid visits "
            "and redirect landings on prohibited hosts before any page is used."
        ),
        scope="device",
        audience="policy",
        lockable=True,
        lock_kind="blocklist",
        policy_key="blocked_domains",
        enforcement_points=(_RESOLVER_EP, _GUARD_NAV_EP),
    ),
    OptionSpec(
        key="policy.blocked_tools",
        value_kind="list_str",
        default=(),
        default_safety_reason=(
            "Blocks zero optional drivers or language tools by default while allowing "
            "mandatory OS policy to prohibit stealth drivers, frameworks, or local models."
        ),
        scope="device",
        audience="policy",
        lockable=True,
        lock_kind="blocklist",
        policy_key="blocked_tools",
        enforcement_points=(_RESOLVER_EP, _REG_TOOLS_EP, _ENFORCE_EP, _POLICY_TOOL_EP),
    ),
    OptionSpec(
        key="policy.allow_environment_overrides",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Allows standard AA_* environment overrides on personal and portable "
            "setups while enabling device policy to disable environment overrides."
        ),
        scope="device",
        audience="policy",
        lockable=True,
        lock_kind="exact",
        policy_key="allow_environment_overrides",
        enforcement_points=(_RESOLVER_EP, _TIMING_SEED_EP, _SYNCED_ENV_EP),
    ),
    OptionSpec(
        key="policy.allow_custom_browser_binaries",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Permits user-supplied portable browser binary paths on personal setups "
            "while enabling device policy to require system-installed browsers."
        ),
        scope="device",
        audience="policy",
        lockable=True,
        lock_kind="exact",
        policy_key="allow_custom_browser_binaries",
        enforcement_points=(_RESOLVER_EP, _DETECT_BROWSERS_EP, _SELENIUM_CREATE_EP),
    ),
    OptionSpec(
        key="policy.allow_debug_unredacted_console",
        value_kind="bool",
        default=False,
        default_safety_reason=(
            "Keeps personal-data redaction active on terminal console output by "
            "default so sensitive profile values are not exposed on screen."
        ),
        scope="device",
        audience="policy",
        lockable=True,
        lock_kind="exact",
        policy_key="allow_debug_unredacted_console",
        enforcement_points=(_RESOLVER_EP, _CLI_VALIDATE_EP, _SETUP_LOG_EP),
    ),
    OptionSpec(
        key="policy.allow_plaintext_export",
        value_kind="bool",
        default=True,
        default_safety_reason=(
            "Permits user-confirmed profile export with an explicit plaintext warning "
            "on personal devices while allowing shared-device policy to forbid plaintext."
        ),
        scope="device",
        audience="policy",
        lockable=True,
        lock_kind="exact",
        policy_key="allow_plaintext_export",
        enforcement_points=(_RESOLVER_EP, _GUARD_EXPORT_EP, _REPO_EXPORT_EP),
    ),
    # ── Optional external providers ($0.00 default cap) ──────────────────────
    *_provider_option_specs(),
)


def _index_catalog(specs: tuple[OptionSpec, ...]) -> Mapping[str, OptionSpec]:
    indexed: dict[str, OptionSpec] = {}
    for spec in specs:
        if spec.key in indexed:
            raise ValueError(f"Duplicate OptionSpec key in OPTION_CATALOG: {spec.key!r}")
        indexed[spec.key] = spec
    return MappingProxyType(indexed)


OPTION_CATALOG_BY_KEY: Mapping[str, OptionSpec] = _index_catalog(OPTION_CATALOG)

EXTERNAL_PROVIDERS_BY_ID: Mapping[str, ExternalProviderSpec] = MappingProxyType(
    {p.provider_id: p for p in EXTERNAL_PROVIDER_CATALOG}
)


def _thaw_default(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_thaw_default(v) for v in value]
    if isinstance(value, MappingProxyType):
        return {k: _thaw_default(v) for k, v in value.items()}
    return value


def build_defaults_mapping() -> dict[str, Any]:
    """Materialize a fresh mutable defaults dictionary matching the YAML schema."""
    root: dict[str, Any] = {}
    for spec in OPTION_CATALOG:
        if not spec.include_in_runtime_defaults:
            continue
        parts = spec.key.split(".")
        cursor = root
        for part in parts[:-1]:
            nxt = cursor.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                cursor[part] = nxt
            cursor = nxt
        cursor[parts[-1]] = _thaw_default(spec.default)
    return root


def build_policy_schema_keys() -> frozenset[str]:
    """Return the set of AdminPolicy lock field names referenced by OPTION_CATALOG."""
    return frozenset(
        spec.policy_key
        for spec in OPTION_CATALOG
        if spec.lockable and spec.policy_key is not None
    )


__all__ = (
    "EXTERNAL_PROVIDERS_BY_ID",
    "EXTERNAL_PROVIDER_CATALOG",
    "OPTION_CATALOG",
    "OPTION_CATALOG_BY_KEY",
    "build_defaults_mapping",
    "build_policy_schema_keys",
)
