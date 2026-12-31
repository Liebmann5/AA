"""Runtime environment registry — single source of truth for capabilities and config.

This module provides CapabilitiesRegistry: the single authoritative answer to
"what can AA do in the current environment?" Every component that needs to know
"what's available?", "what's allowed?", or "what's configured?" must ask the
registry. Nothing reads config files, OS state, or tool availability directly.

Three-Tier Configuration Hierarchy:
    1. AdminPolicy  (top)    — Set by device owner. OS-auth protected.
                               Overrides everything below it. Immutable
                               during a session once loaded.
    2. UserSettings (middle) — Set by the end user via the GUI/CLI wizard.
                               Overrides RuntimeDefaults. May be constrained
                               by AdminPolicy at load time (PolicyEnforcement).
    3. RuntimeDefaults (bottom) — Hardcoded fallback values. Used when
                               neither admin nor user has specified something.

Browser Selection Contract:
    CapabilitiesRegistry does NOT select browsers — that is BrowserCascade's job.
    The registry answers questions like "is Chrome available?", "is Firefox
    allowed by admin policy?", and "what is the user's preferred order?".
    BrowserCascade consumes those answers to build its ordered fallback list.

Example:
    >>> registry = CapabilitiesRegistry.build(user_profile=profile)
    >>> registry.is_browser_available("chrome")
    True
    >>> registry.get_effective_config("max_applications_per_session")
    100
    >>> plan = registry.get_session_plan()
    >>> plan.max_concurrency
    1
"""

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
import uuid
from typing import TYPE_CHECKING, Any, Mapping, Sequence

if TYPE_CHECKING:  # pragma: no cover - typing only
    from auto_apply.domain.models.capability_profile import (
        ResolvedCapabilityProfile,
    )

import auto_apply.domain.config as _domain_config
from auto_apply.adapters.secondary.os.detectors import BrowserDetector, ToolDetector
from auto_apply.adapters.secondary.os.hardware import HardwareInspector
from auto_apply.adapters.secondary.os.platform_inspector import PlatformInspector
from auto_apply.adapters.secondary.persistence.policy_manager import PolicyManager
from auto_apply.domain.models.environment import EnvironmentCapabilities
from auto_apply.domain.models.execution_context import InstallTrustTier
from auto_apply.domain.models.motion_profile import MotionConfig
from auto_apply.domain.models.policy import AdminPolicy
from auto_apply.domain.models.profile import ApplicationConfig, UserProfile
from auto_apply.domain.models.effective_config import EffectiveConfig
from auto_apply.domain.models.resources import RuntimeProfile
from auto_apply.domain.models.session_plan import SessionPlan
from auto_apply.domain.models.timing import BehaviorParameters
from auto_apply.domain.models.browser_candidates import (
    DEFAULT_FRAMEWORK_ORDER,
    AutomationCandidate,
    CANDIDATE_PRIORITY,
    build_filtered_candidates,
)
from auto_apply.domain.options.catalog import build_defaults_mapping
from auto_apply.domain.options.models import ResolvedOptionValue
from auto_apply.domain.options.requests import (
    CLIOptionRequest,
    extract_env_option_requests,
)
from auto_apply.infrastructure.policy_resolver import PolicyResolver, ResolvedConfig

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Low-resource hardware thresholds
# ─────────────────────────────────────────────────────────────────────────────

_LOW_RESOURCE_MIN_RAM_MB: int = 2048
_LOW_RESOURCE_MIN_CPU_CORES: int = 2
_LOW_RESOURCE_MIN_DISK_MB: int = 512

# Path to the runtime defaults YAML — loaded once at module import.
_DEFAULTS_YAML: Path = (
    Path(__file__).resolve().parent.parent  # infrastructure/  # auto_apply/
    / "resources"
    / "config"
    / "runtime_defaults.yaml"
)

# ─────────────────────────────────────────────────────────────────────────────
# _RUNTIME_DEFAULTS — populated from YAML; falls back to inline dict if
# pyyaml is not installed or the file is missing/malformed.
# ─────────────────────────────────────────────────────────────────────────────

def _new_session_id() -> str:
    """Mint the one identity for this run.

    Must be a UUID, not a clock reading. ``SessionPlan`` is frozen, so whatever
    is assigned here is permanent for the whole session, and CheckpointManager
    keys checkpoints by it — a collision restores another session's state.

    A wall-clock id collides for any two sessions inside the same second, and
    collides *permanently* on a machine with a dead RTC, which reports the same
    epoch on every boot. Those machines are AA's target hardware, not an edge
    case. uuid4 is also opaque, so it leaks no run time into research exports.
    """
    return str(uuid.uuid4())


_RUNTIME_DEFAULTS_FALLBACK: dict[str, Any] = build_defaults_mapping()


def _load_runtime_defaults() -> dict[str, Any]:
    """Loads runtime defaults from YAML; returns the inline fallback on any error."""
    try:
        import yaml  # noqa: PLC0415 — optional dep; lazy import intentional
    except ImportError:
        logger.debug("pyyaml not installed — using built-in runtime defaults")
        return dict(_RUNTIME_DEFAULTS_FALLBACK)

    if not _DEFAULTS_YAML.is_file():
        logger.warning(
            "runtime_defaults.yaml not found at %s — using built-in defaults",
            _DEFAULTS_YAML,
        )
        return dict(_RUNTIME_DEFAULTS_FALLBACK)

    try:
        with _DEFAULTS_YAML.open(encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        if not isinstance(data, dict):
            raise ValueError("top-level value is not a mapping")
        merged = dict(_RUNTIME_DEFAULTS_FALLBACK)
        merged.update(data)
        logger.debug("Loaded runtime defaults from %s", _DEFAULTS_YAML)
        return merged
    except Exception as exc:
        logger.warning(
            "Failed to load runtime_defaults.yaml (%s) — using built-in defaults", exc
        )
        return dict(_RUNTIME_DEFAULTS_FALLBACK)


_RUNTIME_DEFAULTS: dict[str, Any] = _load_runtime_defaults()


def _current_db_path() -> Path:
    override = globals().get("DB_PATH")
    if isinstance(override, Path):
        return override
    return _domain_config.DB_PATH


def _current_geo_db_path() -> Path:
    override = globals().get("_GEO_DB_PATH")
    if isinstance(override, Path):
        return override
    return _current_db_path().parent / "geo" / "cities.db"


def __getattr__(name: str) -> Any:
    if name == "DB_PATH":
        return _current_db_path()
    if name == "_GEO_DB_PATH":
        return _current_geo_db_path()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")




class CapabilitiesRegistry:
    """Single source of truth for AA's runtime capabilities and configuration.

    All components query the registry rather than reading configs, detecting
    tools, or checking OS state themselves. This enforces the single-source-
    of-truth principle across the entire codebase.

    The registry is read-only after construction. It is built once per session
    by SessionController (via build()) and injected into every component that
    needs it.

    Construction should always use CapabilitiesRegistry.build(), which runs
    all detectors, loads all config tiers, applies PolicyEnforcement, and
    returns a fully resolved instance.
    """

    def __init__(
        self,
        capabilities: EnvironmentCapabilities,
        admin_policy: AdminPolicy | None,
        user_profile: UserProfile,
        effective_config: dict[str, Any],
        session_plan: SessionPlan,
        option_provenance: Mapping[str, ResolvedOptionValue] | None = None,
        *,
        recommended_policy: AdminPolicy | None = None,
        trust_tier: InstallTrustTier | None = None,
    ) -> None:
        self._capabilities = capabilities
        self._admin_policy = (
            admin_policy if (admin_policy is not None and admin_policy.is_mandatory) else None
        )
        self._recommended_policy = (
            recommended_policy
            if recommended_policy is not None
            else (
                admin_policy
                if (admin_policy is not None and not admin_policy.is_mandatory)
                else None
            )
        )
        self._trust_tier = trust_tier
        self._profile = user_profile
        self._effective_config = effective_config
        self._plan = session_plan
        self._option_provenance: Mapping[str, ResolvedOptionValue] = (
            option_provenance if option_provenance is not None else MappingProxyType({})
        )

        logger.info(
            "CapabilitiesRegistry initialized | os=%s browsers=%s low_resource=%s",
            capabilities.os_name,
            capabilities.available_browsers,
            capabilities.is_low_resource,
        )

    # =========================================================================
    # CONSTRUCTION
    # =========================================================================

    @classmethod
    def build(
        cls,
        user_profile: "UserProfile",
        *,
        cli_requests: Sequence[CLIOptionRequest] = (),
    ) -> "CapabilitiesRegistry":
        """Builds a fully initialized registry for the current environment.

        This is the single correct way to create a CapabilitiesRegistry.
        It performs, in order:
            1. OS and hardware detection
            2. Browser and tool detection
            3. Low-resource override calculation
            4. AdminPolicy loading (if configured)
            5. Three-tier config merging (defaults → user → admin → hardware)
            6. PolicyEnforcement (reconciles user vs admin settings)
            7. Constructs a frozen SessionPlan from the resolved config.

        IMPORTANT: The UserProfile is injected, not loaded. Profile loading
        is the responsibility of the caller (e.g., SessionController or the
        ProfileRepository). The registry never performs file I/O for profile
        data.

        Args:
            user_profile: A pre-loaded, Pydantic-validated UserProfile.

        Returns:
            A fully initialized, read-only CapabilitiesRegistry.
        """
        logger.info("Building CapabilitiesRegistry...")

        hw = HardwareInspector.inspect(data_dir=_domain_config.USER_DATA_DIR)
        plat = PlatformInspector.inspect()

        mandatory_policy = PolicyManager.load_admin_policy()
        recommended_policy = PolicyManager.load_recommended_policy()

        from auto_apply.infrastructure.policy_bootstrap import (  # noqa: PLC0415
            get_active_trust_tier,
        )

        trust_tier = get_active_trust_tier()
        allow_env_default = trust_tier != InstallTrustTier.OS_ENFORCED
        allow_bins_default = trust_tier != InstallTrustTier.OS_ENFORCED
        eff_allow_env = (
            bool(mandatory_policy.allow_environment_overrides)
            if (mandatory_policy is not None and mandatory_policy.allow_environment_overrides is not None)
            else allow_env_default
        )
        eff_allow_bins = (
            bool(mandatory_policy.allow_custom_browser_binaries)
            if (mandatory_policy is not None and mandatory_policy.allow_custom_browser_binaries is not None)
            else allow_bins_default
        )
        allow_portable_browsers = eff_allow_env and eff_allow_bins

        available_browsers = (
            BrowserDetector.detect_installed_browsers()
            if allow_portable_browsers
            else BrowserDetector.detect_installed_browsers(allow_portable=False)
        )
        available_tools = ToolDetector.detect_optional_tools()

        is_low_resource = (
            hw.ram_mb < _LOW_RESOURCE_MIN_RAM_MB
            or hw.cpu_cores < _LOW_RESOURCE_MIN_CPU_CORES
            or hw.disk_free_mb < _LOW_RESOURCE_MIN_DISK_MB
        )

        capabilities = EnvironmentCapabilities(
            available_browsers=available_browsers,
            available_tools=available_tools,
            os_name=plat.os_name,
            os_version=plat.os_version,
            cpu_cores=hw.cpu_cores,
            ram_mb=hw.ram_mb,
            disk_free_mb=hw.disk_free_mb,
            is_low_resource=is_low_resource,
        )

        if is_low_resource:
            logger.warning(
                "Low-resource environment detected | ram_mb=%d cpu_cores=%d — "
                "applying conservative config overrides",
                hw.ram_mb,
                hw.cpu_cores,
            )

        user_settings = (
            user_profile.settings
            if hasattr(user_profile, "settings")
            else getattr(user_profile.app_config, "__dict__", {})
        )
        env_requests = extract_env_option_requests(os.environ)
        resolved: ResolvedConfig = PolicyResolver.resolve(
            runtime_defaults=_RUNTIME_DEFAULTS,
            user_settings=user_settings,
            admin_policy=mandatory_policy,
            recommended_policy=recommended_policy,
            trust_tier=trust_tier,
            is_low_resource=is_low_resource,
            cli_requests=cli_requests,
            env_requests=env_requests,
        )
        for notice in resolved.clamped_notices:
            logger.info("%s", notice.format_log_line())
        for env_notice in resolved.ignored_env_notices:
            logger.info(
                "Environment override ignored by policy | env_var=%s key=%s reason=%s",
                env_notice.env_var,
                env_notice.option_key,
                env_notice.reason,
            )
        for pol_notice in resolved.policy_notices:
            logger.info("%s", pol_notice)

        effective_config = resolved.effective_config

        # Construct BehaviorParameters from the merged config
        behavior_params = BehaviorParameters.from_config(effective_config)

        # Validate the motion configuration NOW, not at first click: a bad
        # profile name, unknown override key or out-of-range value is refused
        # here with the key, the value and the allowed range in the message.
        MotionConfig.from_mapping(effective_config)

        # Construct the SessionPlan using the canonical factory
        plan = SessionPlan.from_config(
            session_id=_new_session_id(),
            config=effective_config,
            behavior=behavior_params,
            nlp_tier=effective_config.get("nlp_tier", "basic"),
            browser_framework=effective_config.get("browser_framework", "selenium"),
        )

        registry = cls(
            capabilities=capabilities,
            admin_policy=mandatory_policy,
            user_profile=user_profile,
            effective_config=effective_config,
            session_plan=plan,
            option_provenance=resolved.provenance,
            recommended_policy=recommended_policy,
            trust_tier=trust_tier,
        )

        from auto_apply.adapters.secondary.security.policy_enforcement import (  # noqa: PLC0415
            PolicyEnforcement,
        )

        PolicyEnforcement(registry).enforce()

        logger.info(
            "CapabilitiesRegistry build complete | profile=%s",
            getattr(user_profile, "profile_name", "unknown"),
        )
        return registry

    @staticmethod
    def _merge_config(
        runtime_defaults: dict[str, Any],
        user_settings: dict[str, Any],
        admin_policy: AdminPolicy | None,
        is_low_resource: bool,
    ) -> dict[str, Any]:
        """Merges the config tiers via PolicyResolver into a single resolved dict."""
        resolved = PolicyResolver.resolve(
            runtime_defaults=runtime_defaults,
            user_settings=user_settings,
            admin_policy=admin_policy,
            is_low_resource=is_low_resource,
        )
        return resolved.effective_config

    # =========================================================================
    # BROWSER CAPABILITY QUERIES
    # =========================================================================

    def get_allowed_browsers(self) -> list[str]:
        """Returns the list of browsers allowed in the current environment."""
        available = set(self._capabilities.available_browsers)

        if (
            self._admin_policy
            and self._admin_policy.is_mandatory
            and self._admin_policy.allowed_browsers
        ):
            allowed_by_policy = {b.lower() for b in self._admin_policy.allowed_browsers}
            available = {b for b in available if b.lower() in allowed_by_policy}

        preferred_order: list[str] = self._effective_config.get(
            "preferred_browser_order", []
        )
        ordered = [b for b in preferred_order if b in available]
        ordered += [b for b in sorted(available) if b not in ordered]
        return ordered

    def is_browser_available(self, browser_name: str) -> bool:
        """Returns True if the named browser is installed and policy-allowed."""
        return browser_name.lower() in self.get_allowed_browsers()

    def is_tool_available(self, tool_name: str) -> bool:
        """Returns True if an optional tool is installed and policy-allowed."""
        if tool_name not in self._capabilities.available_tools:
            return False

        if self._admin_policy and self._admin_policy.is_tool_blocked(tool_name):
            return False

        return True

    def discovery_requires_live_browser(self) -> bool:
        """Returns True. The static-fetch discovery strategy is deleted
        (ruled 2026-09-08): a no-browser session is refused at startup, so
        discovery always requires a live browser.

        This method remains only because orchestrator._requires_browser and
        the RegistryPort declaration still reference it — a follow-up prompt
        owns collapsing those call sites. It must not regain a
        ``discovery_strategy`` branch.
        """
        return True

    # =========================================================================
    # NEW: FRAMEWORK NATIVE BROWSERS MAP
    # =========================================================================

    def get_framework_native_browsers(self) -> dict[str, list[str]]:
        """Returns a mapping of framework -> list of browsers it bundles internally.

        Selenium bundles no browsers, so its list is always empty.
        """
        return {
            "playwright": ["chromium", "firefox", "webkit"],
            "camoufox": ["firefox"],
            "selenium": [],
        }

    # =========================================================================
    # NEW: VIABLE CANDIDATES FOR BROWSER CASCADE
    # =========================================================================

    def get_viable_candidates(self) -> list[dict[str, str]]:
        """Returns the ordered list of viable automation candidates.

        Each candidate is a dict with keys:
            framework   - automation framework name
            browser_type - browser identifier (e.g. "chromium", "chrome")
            source       - "bundled", "os", or "none"

        The ordering is defined by a hardcoded priority; only candidates whose
        framework is installed and whose browser is not blocked are returned.
        The "static" fallback is always included as the last resort.
        """
        available_frameworks = [
            tool
            for tool in ("playwright", "selenium", "camoufox")
            if self.is_tool_available(tool)
        ]
        os_browsers = self.get_allowed_browsers()
        native_map = self.get_framework_native_browsers()

        framework_order = self._effective_config.get(
            "framework_order", DEFAULT_FRAMEWORK_ORDER
        )
        preferred_browser_order = self._effective_config.get(
            "preferred_browser_order", None
        )
        candidates = build_filtered_candidates(
            available_frameworks=available_frameworks,
            os_browsers=os_browsers,
            framework_native_map=native_map,
            admin_policy=self._admin_policy,
            framework_order=framework_order,
            preferred_browser_order=preferred_browser_order,
        )
        return [
            {
                "framework": c.framework,
                "browser_type": c.browser_type,
                "source": c.source,
            }
            for c in candidates
        ]

    # =========================================================================
    # CONFIGURATION QUERIES
    # =========================================================================

    def get_effective_config(self, key: str, default: Any = None) -> Any:
        """Returns the resolved effective value for a configuration key."""
        return self._effective_config.get(key, default)

    def get_all_effective_config(self) -> dict[str, Any]:
        """Returns a copy of the full resolved configuration dict."""
        return dict(self._effective_config)

    def apply_config_override(self, key: str, value: Any) -> None:
        """Applies a single enforcement override to the effective configuration.

        Used by PolicyEnforcement instead of mutating _effective_config directly.
        """
        self._effective_config[key] = value

    def get_effective_settings(self) -> EffectiveConfig:
        """Returns the resolved configuration as a typed, frozen object."""
        return EffectiveConfig.from_mapping(self._effective_config)

    def get_option_provenance(self, key: str) -> ResolvedOptionValue | None:
        """Return the provenance record for a catalog option key, if present."""
        return self._option_provenance.get(key)

    def get_all_option_provenance(self) -> Mapping[str, ResolvedOptionValue]:
        """Return the immutable provenance mapping across all catalog options."""
        return self._option_provenance

    # =========================================================================
    # PROFILE AND POLICY ACCESSORS
    # =========================================================================

    def get_active_profile(self) -> UserProfile:
        """Returns the active user profile."""
        return self._profile

    def get_runtime_profile(self) -> RuntimeProfile:
        """Returns a RuntimeProfile built from detected capabilities.

        The profile reflects hardware‑based resource scaling, capped by the
        session plan's explicitly configured limits so it never contradicts the
        user/admin‑controlled concurrency ceiling.

        NLP tier and AI flags are set by detecting optional tools (SpaCy,
        sentence‑transformers); behaviour‑humanisation and stealth‑driver
        flags are also factored in.
        """
        caps = self._capabilities
        plan = self.get_session_plan()
        config = self._effective_config

        # ── Browser identity ────────────────────────────────────────────────
        allowed_browsers = self.get_allowed_browsers()
        browser_name = (
            allowed_browsers[0]
            if allowed_browsers
            else (caps.available_browsers[0] if caps.available_browsers else "chrome")
        )

        # ── Max concurrency ──────────────────────────────────────────────────
        # Hardware‑derived, then capped by the session plan's safety ceiling.
        if caps.is_low_resource:
            hw_concurrency = 1
        else:
            if caps.cpu_cores >= 4:
                # Originally from SessionResourcesManager.negotiate():
                #   concurrency = min(4, int((ram_mb / 1024) / 2))
                hw_concurrency = max(1, min(4, int((caps.ram_mb / 1024.0) / 2.0)))
            else:
                hw_concurrency = 1
        concurrency = min(hw_concurrency, plan.max_concurrency)

        # ── NLP / AI availability ───────────────────────────────────────────
        nlp_engine = "basic"
        ai_enabled = False
        if not caps.is_low_resource:
            if self.is_tool_available("sentence_transformers"):
                nlp_engine = "transformer"
                ai_enabled = True
            elif self.is_tool_available("spacy"):
                nlp_engine = "spacy"
                ai_enabled = True

        # ── Stealth driver eligibility ──────────────────────────────────────
        enable_humanization = bool(config.get(
            "enable_behavior_humanization",
            ApplicationConfig.model_fields["enable_behavior_humanization"].default,
        ))
        use_stealth_driver = (
            not caps.is_low_resource
            and "undetected_chromedriver" in caps.available_tools
            and not (self._admin_policy and self._admin_policy.is_tool_blocked("undetected_chromedriver"))
            and enable_humanization
            and browser_name in ("chrome", "chromium")
        )

        return RuntimeProfile(
            browser_name=browser_name,
            browser_framework="unresolved",  # resolved later by BrowserCascade
            headless=bool(config.get("headless_mode", True)),
            use_stealth=bool(config.get("enable_fingerprint_spoofing", False)),
            use_stealth_driver=use_stealth_driver,
            max_concurrency=concurrency,
            ai_enabled=ai_enabled,
            nlp_engine=nlp_engine,
        )

    def get_admin_policy(self) -> AdminPolicy | None:
        """Returns the active mandatory AdminPolicy, or None if none is enforced."""
        return self._admin_policy

    def get_recommended_policy(self) -> AdminPolicy | None:
        """Returns the active recommended-tier policy defaults, or None."""
        return getattr(self, "_recommended_policy", None)

    def has_admin_policy(self) -> bool:
        """Returns True if a mandatory admin policy is active for this environment."""
        return self._admin_policy is not None

    # =========================================================================
    # ENVIRONMENT INFORMATION
    # =========================================================================

    def get_environment_capabilities(self) -> EnvironmentCapabilities:
        """Returns the detected environment capabilities snapshot."""
        return self._capabilities

    def is_low_resource_environment(self) -> bool:
        """Returns True if the host hardware is below the recommended minimum."""
        return self._capabilities.is_low_resource

    def get_os_name(self) -> str:
        """Returns the normalized OS name: "windows", "macos", "linux", or "unknown"."""
        return self._capabilities.os_name

    # =========================================================================
    # FEATURE FLAGS
    # =========================================================================

    def is_feature_enabled(self, feature_name: str) -> bool:
        """Returns True if a named feature flag is enabled."""
        key = (
            feature_name
            if feature_name.startswith("enable_")
            else f"enable_{feature_name}"
        )
        return bool(self._effective_config.get(key, False))

    def is_research_offered(self) -> bool:
        """Returns True if research is OFFERED on this device/build.

        This reads the ``enable_research_collection`` flag AFTER the
        three-tier merge and PolicyEnforcement, so an admin prohibition
        (which flips the flag off) is already reflected here. It says nothing
        about consent: collection additionally requires a granted, current
        consent record and an available salt — the conjunction is
        ResearchConsentManager.should_collect(), the only collection
        decision (FORK 1, ruled 2026-10-01).
        """
        return self.is_feature_enabled("research_collection")

    def is_research_enabled(self) -> bool:
        """Deprecated alias for is_research_offered().

        The old name lied: this method never measured consent (no user could
        grant it — the flag lived only in config), yet its docstring claimed
        it answered "has the user opted in". Kept for RegistryPort consumers
        written against the old name; new code uses is_research_offered()
        for the offer question and the consent service for everything else.
        """
        return self.is_research_offered()

    # =========================================================================
    # CAPABILITY PROFILE
    # =========================================================================

    def build_capability_profile(
        self,
        driver_available: bool,
        *,
        research_consent: bool = False,
        research_signals_active: bool = False,
    ) -> "ResolvedCapabilityProfile":
        """Build the frozen capability profile for this session.

        Called once in build_orchestrator() after the driver is (or isn't) created.
        The result is injected into the orchestrator and never changes.

        STATIC_ASSISTED is deleted (ruled 2026-09-08): when the cascade
        exhausts, build_orchestrator refuses before this method is reached, so
        ``driver_available=False`` is only ever seen by construction-time paths
        (tests). The profile it produces is honest about that: an empty
        ``allowed_task_types`` — the orchestrator requires a live browser for
        every task type, and the profile must say so rather than promise a
        static mode that does not exist.

        Args:
            driver_available: Whether a live browser driver was successfully created.
            research_consent: Whether the consent RECORD is granted and
                current. The registry cannot see the consent database —
                composition_root injects the value from the consent service.
                Defaults to False (honest absence), NOT to the offered flag:
                reporting a flag as consent is the M2 lie.
            research_signals_active: Whether a live research observer was
                constructed and started (observer.is_enabled), injected by
                composition_root for the same reason.

        Returns:
            A frozen ResolvedCapabilityProfile.
        """
        from auto_apply.domain.models.capability_profile import (
            ResolvedCapabilityProfile,
        )

        has_spacy = False
        if not (self._admin_policy and self._admin_policy.is_tool_blocked("spacy")):
            try:
                import spacy  # noqa: F401

                has_spacy = True
            except ImportError:
                pass

        has_gpt4all = False
        if not (self._admin_policy and self._admin_policy.is_tool_blocked("gpt4all")):
            try:
                from gpt4all import GPT4All  # noqa: F401

                has_gpt4all = True
            except ImportError:
                pass

        max_workers = self.get_effective_config("discovery.max_concurrent_sources", 1)

        return ResolvedCapabilityProfile(
            has_browser=driver_available,
            browser_framework="selenium" if driver_available else None,
            max_browser_workers=(
                max(1, int(max_workers)) if driver_available else 0
            ),
            has_spacy=has_spacy,
            has_gpt4all=has_gpt4all,
            has_research_consent=research_consent,
            research_signals_active=research_signals_active,
            is_low_resource=self.is_low_resource_environment(),
            max_applications_per_session=self.get_effective_config(
                "max_applications_per_session", None
            ),
            max_concurrent_sources=max(
                1, int(self.get_effective_config("discovery.max_concurrent_sources", 1))
            ),
        )

    # =========================================================================
    # SESSION PLAN ACCESSOR
    # =========================================================================

    def get_session_plan(self) -> SessionPlan:
        """Returns the frozen SessionPlan for the current session."""
        return self._plan

    # =========================================================================
    # REPR
    # =========================================================================

    def __repr__(self) -> str:
        return (
            f"CapabilitiesRegistry("
            f"os={self._capabilities.os_name}, "
            f"browsers={self._capabilities.available_browsers}, "
            f"low_resource={self._capabilities.is_low_resource}, "
            f"admin_policy={'yes' if self._admin_policy else 'no'}"
            f")"
        )
